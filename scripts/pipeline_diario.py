#!/usr/bin/env python3
"""Pronóstico diario WRF con asimilación de observaciones EcoWitt (obs nudging).

v1: ejecución manual por el operador (la automatización systemd es etapa 2).

Protocolo temporal (mismo esquema que wrf-modular-V1): asimilación hasta t0 y
pronóstico libre desde t0.

    start = <fecha> <ciclo>Z        t0 = start + asim_hours        end = start + run_hours
      |======= nudging activo ======|------- pronóstico libre -------|

Las observaciones solo existen hasta "ahora", así que el nudging solo puede corregir
el tramo [start, t0]; después el modelo corre solo. El horizonte se calcula para
cubrir el día local siguiente al de t0 (por defecto: ciclo 06Z, 12 h de asimilación
hasta 18Z y 33 h de pronóstico libre = 45 h en total).

Flujo del día:
  1. Observaciones EcoWitt de la ventana [start, t0]  -> cobertura -> CSV/JSON
  2. QC + Little_R + OBS_DOMAIN101 (ninguna obs posterior a t0)
  3. GFS <ciclo>Z (0..run_hours) -> WPS -> met_em -> run dir WRF
  4. namelist diario (start, run_hours, obs_nudge_opt=1, fdda_end = asim_hours*60)
  5. Preflight (bloqueante; incluye la separación temporal)
  6. real.exe -> wrf.exe nudged (reintentos)
  7. Valores del pronóstico (CSV) + mapas T2/RH/PSFC/viento + informe diario

Salidas: outputs/<fecha>_<ciclo>z/  {input, nudged, productos}
Logs:    logs/run_<fecha>_<ciclo>z.log

Uso:
    ./run_diario.sh                              # corrida de hoy: ciclo 06Z, 12 h de asimilación
    ./run_diario.sh --fecha 2026-10-13           # otra fecha
    ./run_diario.sh --dry-run                    # solo disponibilidad (obs + GFS)
    ./run_diario.sh --asim-hours 6 --ciclo 12    # otra ventana de asimilación / ciclo
    ./run_diario.sh --horizon-h 24               # fija el horizonte libre en vez de cubrir el día local
    ./run_diario.sh --continue-sin-obs           # pronóstico GFS puro si faltan obs
    ./run_diario.sh --skip-wrf                   # solo preparar material hasta OBS_DOMAIN101
"""

import argparse
import errno
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("pipeline_diario")

from src.ingesta.gfs_downloader import GFSDescargaError  # noqa: E402

# --- Rutas del proyecto ---
DATA_RAW = ROOT / "data" / "raw"
WPS_DIR = ROOT / "wps_sanjuan"
WPS_SH = ROOT / "scripts" / "run_wps_diario.sh"
ESTACIONES_JSON = ROOT / "config" / "estaciones.json"
OUT_BASE = ROOT / "outputs"
NAMLIST_BASE = ROOT / "namelist.input"

# --- Entorno WRF (override via .env) ---
RUN_DIR = Path(os.environ.get("LOCAL_WRF_DIR", "/home/pgich/wrf-modular-diario-V-/run_wrf"))
WRF_ENV_BASH = os.environ.get("WRF_ENV_BASH", "/home/pgich/wrf-operativo/ejecutables/env.bash")
MPIRUN = os.environ.get("MPIRUN", "/usr/bin/mpirun")
WRF_NP = os.environ.get("WRF_NP", "1")
VALIDATION_PYTHON = os.environ.get("VALIDATION_PYTHON", "/usr/bin/python3")

# --- Protocolo temporal: asimilación hasta t0 + pronóstico libre (override via .env) ---
# Ciclo GFS en que arranca el modelo; con 06Z y 12 h de asimilación, t0 = 18Z y la
# corrida de las 19:30 UTC ya dispone de las observaciones hasta t0.
CICLO_DEFAULT = os.environ.get("CICLO_GFS", "06")
ASIM_HOURS_DEFAULT = int(os.environ.get("ASIM_HOURS", "12"))
# Huso del "día objetivo" del pronóstico (San Juan, UTC-3, sin horario de verano).
HUSO_LOCAL_H = float(os.environ.get("HUSO_LOCAL_H", "-3"))
# Paso de las condiciones de borde (interval_seconds = 10800 en el namelist).
PASO_HORAS = 3

# --- Umbrales de cobertura observacional ---
OBS_MIN_REGISTROS = int(os.environ.get("OBS_MIN_REGISTROS", "60"))
OBS_MIN_ESTACIONES = int(os.environ.get("OBS_MIN_ESTACIONES", "3"))
# Una estación solo se asimila si aporta datos suficientes en la ventana [start, t0]:
# al menos OBS_MIN_COBERTURA_ESTACION (fracción) de los registros esperables con la
# cadencia de EcoWitt (OBS_CADENCIA_MIN minutos). Las que no llegan se excluyen.
OBS_CADENCIA_MIN = int(os.environ.get("OBS_CADENCIA_MIN", "5"))
OBS_MIN_COBERTURA_ESTACION = float(os.environ.get("OBS_MIN_COBERTURA_ESTACION", "0.5"))

GFS_URLS = {
    "aws": "https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{fecha}/{ciclo}/atmos/{file}",
    "nomads": "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/gfs.{fecha}/{ciclo}/atmos/{file}",
}

# Resolución GFS: 0p25 (0.25°) para forzar el dominio 4 km; 0p50 queda como opción liviana.
GFS_RES = os.environ.get("GFS_RES", "0p25")
# Con 4 ciclos/día el GFS ocupa ~2-3 GB por ciclo: se borra tras generar met_em salvo KEEP_GFS=1.
KEEP_GFS = os.environ.get("KEEP_GFS", "0") == "1"

# --- Integridad de datos y disco ---
PREFLIGHT_CONFIG = ROOT / "config" / "preflight_config.json"
NAMLIST_WPS_TEMPLATE = WPS_DIR / "namelist.wps.template"
MAP_PROJ_CODES = {"lambert": 1, "mercator": 2, "polar": 3, "lat-lon": 6}
FECHA_WRFOUT_RE = re.compile(r"^wrfout_d01_(\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2})(?:$|\.)")
FECHA_METEM_RE = re.compile(r"^met_em\.d01\.(\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2})\.nc$")
FECHA_GFS_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2})$")


class IntegridadError(RuntimeError):
    """Fallo de integridad de datos o recursos (sin física ni namelist modificados)."""


class GeoEmError(IntegridadError):
    """geo_em.d01.nc no coincide con namelist.wps.template."""


class MetemError(IntegridadError):
    """Uno o más met_em faltan o no son válidos."""


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------
def _num(v: Any) -> Optional[float]:
    if v is None or pd.isna(v):
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _leer_namelist_valor(namelist: Path, clave: str) -> Optional[float]:
    """Extrae el valor numérico de una clave del namelist (p. ej. max_obs, run_hours)."""
    if not namelist or not Path(namelist).exists():
        return None
    texto = Path(namelist).read_text(encoding="utf-8")
    m = re.search(rf"^\s*{clave}\s*=\s*([0-9.]+)\s*,?\s*$", texto, re.MULTILINE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


# --------------------------------------------------------------------------
# Ventana temporal (asimilación hasta t0 + pronóstico libre)
# --------------------------------------------------------------------------
def calcular_ventana(fecha: str, ciclo: str, asim_hours: int,
                     horizon_h: Optional[int] = None,
                     run_hours: Optional[int] = None,
                     dia_objetivo: Optional[str] = None) -> Dict[str, Any]:
    """Ventana temporal de la corrida. Todos los datetime son UTC naive.

        start = <fecha> <ciclo>Z       t0 = start + asim_hours       end = start + run_hours
          |====== nudging activo ======|------ pronóstico libre ------|

    - Hasta t0 se asimilan observaciones; desde t0 el modelo corre solo.
    - run_hours = asim_hours + horizonte.
    - Sin ``dia_objetivo``, el día objetivo es el día local siguiente al de t0. Con
      ``dia_objetivo`` (fecha local YYYY-MM-DD) se ancla explícitamente, lo que permite
      que los 4 ciclos pronostiquen el mismo día local.
    - Si no se fija el horizonte (--horizon-h / --run-hours), se calcula el necesario para
      llegar al fin del día objetivo, redondeado hacia arriba al paso de las condiciones
      de borde (3 h).
    """
    if asim_hours <= 0:
        raise ValueError(f"--asim-hours debe ser > 0 (recibido {asim_hours})")
    start = datetime.strptime(f"{fecha} {int(ciclo):02d}", "%Y-%m-%d %H")
    t0 = start + timedelta(hours=asim_hours)

    huso = timedelta(hours=HUSO_LOCAL_H)
    if dia_objetivo:
        dia_obj = datetime.strptime(dia_objetivo, "%Y-%m-%d").date()
    else:
        dia_obj = ((t0 + huso) + timedelta(days=1)).date()
    obj_ini = datetime.combine(dia_obj, datetime.min.time()) - huso
    obj_fin = obj_ini + timedelta(days=1)
    if t0 >= obj_fin:
        raise ValueError(f"el día objetivo {dia_obj} termina antes de t0 ({t0:%Y-%m-%d %H}Z)")

    if run_hours is not None:
        horizon = int(run_hours) - asim_hours
        if horizon_h is not None and int(horizon_h) != horizon:
            raise ValueError(f"--run-hours ({run_hours}) y --horizon-h ({horizon_h}) no son "
                             f"coherentes con --asim-hours ({asim_hours})")
    elif horizon_h is not None:
        horizon = int(horizon_h)
    else:
        horas_hasta_fin = (obj_fin - t0).total_seconds() / 3600.0
        horizon = int(math.ceil(horas_hasta_fin / PASO_HORAS) * PASO_HORAS)
    if horizon <= 0:
        raise ValueError(f"el horizonte de pronóstico libre debe ser > 0 h (resultó {horizon} h)")

    run = asim_hours + horizon
    if run % PASO_HORAS:
        raise ValueError(f"run_hours={run} (asimilación {asim_hours} h + horizonte {horizon} h) debe ser "
                         f"múltiplo de {PASO_HORAS} h: las condiciones de borde llegan cada {PASO_HORAS} h")
    end = start + timedelta(hours=run)

    # Tiempos válidos del día objetivo (cada 3 h) que caen en el pronóstico libre.
    valid_times: List[str] = []
    t = max(obj_ini, t0)
    while t <= obj_fin and t <= end:
        valid_times.append(t.strftime("%Y-%m-%d_%H:%M:%S"))
        t += timedelta(hours=PASO_HORAS)

    return {
        "start": start, "t0": t0, "end": end,
        "asim_hours": asim_hours, "horizon_h": horizon, "run_hours": run,
        "dia_objetivo": dia_obj, "objetivo_ini": obj_ini, "objetivo_fin": obj_fin,
        "cubre_dia_objetivo": end >= obj_fin,
        "valid_times": valid_times,
    }


# --------------------------------------------------------------------------
# Observaciones EcoWitt
# --------------------------------------------------------------------------
def _csv_cubre(csv_path: Path, hasta_ts: int, tolerancia_s: int = 900) -> bool:
    """True si el CSV tiene registros hasta ``hasta_ts`` (epoch UTC, con tolerancia)."""
    try:
        ts = pd.to_numeric(pd.read_csv(csv_path, usecols=["hora_unix"])["hora_unix"], errors="coerce")
        return bool(ts.max() >= hasta_ts - tolerancia_s)
    except Exception as e:
        logger.warning(f"No se pudo comprobar la cobertura de {csv_path.name}: {e}")
        return False


def descargar_obs(fecha: str, fuerza: bool = False, hasta_ts: Optional[int] = None) -> Path:
    """Descarga el histórico diario si no existe (o no llega a ``hasta_ts``) y devuelve el CSV.

    Un CSV bajado temprano (p. ej. por una corrida manual previa) queda incompleto; con
    ``hasta_ts`` se detecta y se vuelve a descargar en vez de reutilizarlo.
    """
    css = DATA_RAW / f"ecowitt_historico_{fecha.replace('-', '')}.csv"
    if not fuerza and css.exists() and css.stat().st_size > 100:
        if hasta_ts is None or _csv_cubre(css, hasta_ts):
            logger.info(f"Histórico ya descargado: {css.name}")
            return css
        logger.info(f"Histórico {css.name} no llega hasta t0: se vuelve a descargar.")
    from src.ingesta.ecowitt_client import EcowittIngestor

    logger.info(f"Descargando histórico EcoWitt de {fecha} ...")
    ing = EcowittIngestor()
    placeholder = ("TU_APPLICATION_KEY" in (ing.app_key or "")) or ("TU_API_KEY" in (ing.api_key or ""))
    if not ing.tiene_credenciales() or placeholder:
        raise RuntimeError(
            "No hay credenciales EcoWitt configuradas. Completá ECOWITT_APP_KEY/ECOWITT_API_KEY en .env"
        )
    ing.descargar_historico(fecha, output_dir=str(DATA_RAW))
    if not css.exists() or css.stat().st_size <= 100:
        raise RuntimeError(f"No se generó el CSV histórico para {fecha}. Revisar credenciales/API.")
    return css


def obtener_obs_ventana(start: datetime, t0: datetime, fuerza: bool = False) -> Path:
    """Devuelve el CSV de observaciones que cubre la ventana de asimilación [start, t0].

    Descarga los días que toca la ventana. Se incluye el día de (start - 3 h) porque el
    histórico diario de EcoWitt parece estar referido al día local de la estación (el CSV
    del 21/10 arranca a las 03:00 UTC); esto no está verificado contra la API. Si la
    ventana toca más de un día, se fusionan en ``ecowitt_historico_<fecha>_ventana.csv``.
    """
    ts_t0 = int(t0.replace(tzinfo=timezone.utc).timestamp())
    dia = (start - timedelta(hours=3)).date()
    fechas: List[str] = []
    while dia <= t0.date():
        fechas.append(dia.isoformat())
        dia += timedelta(days=1)

    csvs = [descargar_obs(f, fuerza, hasta_ts=ts_t0 if f == fechas[-1] else None) for f in fechas]
    if len(csvs) == 1:
        return csvs[0]

    df = pd.concat([pd.read_csv(c) for c in csvs], ignore_index=True)
    df = df.drop_duplicates(subset=["estacion", "hora_unix"]).sort_values(["estacion", "hora_unix"])
    destino = DATA_RAW / f"ecowitt_historico_{start.strftime('%Y%m%d')}_ventana.csv"
    df.to_csv(destino, index=False)
    logger.info(f"Ventana {fechas[0]}..{fechas[-1]} fusionada en {destino.name} ({len(df)} filas).")
    return destino


def cobertura_obs(csv_path: Path, start: datetime, t0: datetime,
                  asimilables: Optional[set] = None) -> Dict[str, Any]:
    """Mide la cobertura de observaciones válidas (temperatura) del CSV y en la ventana.

    Devuelve métricas del CSV completo, de la ventana de asimilación [start, t0] (la única
    parte que el nudging puede usar) y de esa ventana restringida a ``asimilables`` (las
    estaciones que entran a OBS_DOMAIN101 cuando hay hold-out). Sin ``asimilables`` se
    asimilan todas las estaciones con datos.
    """
    df = pd.read_csv(csv_path)
    vacio = {"dia": 0, "ventana": 0, "estaciones": 0, "por_estacion": {},
             "ventana_asim": 0, "estaciones_asim": 0, "por_estacion_asim": {}}
    if df.empty or "temp_c" not in df.columns:
        return vacio

    # La ventana de asimilación [start, t0] se interpreta en UTC (WRF trabaja en UTC).
    ts_ini = int(start.replace(tzinfo=timezone.utc).timestamp())
    ts_fin = int(t0.replace(tzinfo=timezone.utc).timestamp())
    df["ts"] = pd.to_numeric(df["hora_unix"], errors="coerce")
    df["temp_ok"] = df["temp_c"].apply(lambda v: _num(v) is not None)

    en_ventana = df[df["temp_ok"] & df["ts"].between(ts_ini, ts_fin)]
    dia = int(df["temp_ok"].sum())
    ventana = int(len(en_ventana))
    por_estacion = en_ventana.groupby("estacion")["temp_ok"].sum().astype(int).to_dict()

    asim = en_ventana if asimilables is None else en_ventana[en_ventana["estacion"].isin(asimilables)]
    por_estacion_asim = asim.groupby("estacion")["temp_ok"].sum().astype(int).to_dict()

    return {"dia": dia, "ventana": ventana, "estaciones": len(por_estacion),
            "por_estacion": por_estacion,
            "ventana_asim": int(len(asim)), "estaciones_asim": len(por_estacion_asim),
            "por_estacion_asim": por_estacion_asim}


def seleccionar_estaciones(por_estacion: Dict[str, int], start: datetime, t0: datetime,
                           candidatas: Optional[set] = None) -> Tuple[set, Dict[str, int], int]:
    """Decide qué estaciones aportan datos suficientes para asimilarse.

    ``por_estacion`` son los registros válidos de cada estación en [start, t0]. Una estación
    entra solo si llega a ``OBS_MIN_COBERTURA_ESTACION`` de los registros esperables
    (ventana / ``OBS_CADENCIA_MIN``). ``candidatas`` (catálogo, o catálogo sin las de
    evaluación con hold-out) permite informar también las que no trajeron ningún dato.

    Devuelve (estaciones a asimilar, {estación excluida: registros en la ventana},
    mínimo de registros exigido por estación).
    """
    esperados = max(1, int((t0 - start).total_seconds() // 60) // max(1, OBS_CADENCIA_MIN))
    minimo = max(1, math.ceil(OBS_MIN_COBERTURA_ESTACION * esperados))
    validas = {e for e, n in por_estacion.items() if n >= minimo}
    todas = set(por_estacion) | set(candidatas or ())
    excluidas = {e: int(por_estacion.get(e, 0)) for e in sorted(todas - validas)}
    return validas, excluidas, minimo


def _nombres_catalogo() -> set:
    try:
        return set(json.loads(ESTACIONES_JSON.read_text(encoding="utf-8")))
    except Exception as e:
        logger.warning(f"No se pudo leer {ESTACIONES_JSON.name}: {e}")
        return set()


def _estaciones_asimilables() -> Optional[set]:
    """Nombres con rol != evaluacion (las que entran a OBS_DOMAIN101 con --holdout)."""
    try:
        catalogo = json.loads(ESTACIONES_JSON.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"No se pudo leer {ESTACIONES_JSON.name} para el hold-out: {e}")
        return None
    return {n for n, meta in catalogo.items() if (meta or {}).get("rol") != "evaluacion"}


def generar_dataframe_validado(csv_path: Path, start: Optional[datetime] = None,
                               t0: Optional[datetime] = None) -> pd.DataFrame:
    """Aplica QC al CSV histórico y devuelve el DataFrame normalizado.

    Con ``start`` y ``t0`` se conservan solo los registros de [start, t0]: es el corazón del
    protocolo temporal (nada posterior a t0 llega a OBS_DOMAIN101, y lo anterior al inicio
    del modelo no se puede asimilar).
    """
    from src.calidad.cleaner import ObservacionesCleaner

    cleaner = ObservacionesCleaner(str(DATA_RAW))
    df = cleaner.procesar_csv_historico(str(csv_path))
    logger.info(f"QC: {len(df)} registros válidos tras la limpieza.")
    if start is not None and t0 is not None:
        ts = pd.to_datetime(df["timestamp"], errors="coerce")
        dentro = (ts >= pd.Timestamp(start)) & (ts <= pd.Timestamp(t0))
        logger.info(f"Ventana de asimilación [{start:%Y-%m-%d %H:%M}, {t0:%Y-%m-%d %H:%M}] UTC: "
                    f"{int(dentro.sum())} registros dentro, {int((~dentro).sum())} descartados.")
        df = df[dentro].reset_index(drop=True)
    return df


def generar_obs_flat(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """Serializa el DataFrame validado como lista plana de registros (usada por preflight)."""
    filas = []
    for _, r in df.iterrows():
        horas = str(r.get("hora", "")).split(":")
        if len(horas) < 2:
            continue
        try:
            hora = f"{int(horas[0]):02d}:{int(horas[1]):02d}:00"
        except (ValueError, TypeError):
            continue
        filas.append({
            "estacion": str(r.get("estacion")),
            "time_unix": int(pd.to_datetime(r.get("timestamp"), utc=True).timestamp()),
            "fecha": str(r.get("fecha")),
            "hora": hora,
            "temp": _num(r.get("temp")),
            "humedad": _num(r.get("humedad")),
            "viento": _num(r.get("viento")),
            "viento_rafaga": _num(r.get("viento_rafaga")),
            "direcc": _num(r.get("direcc")),
            "presion_relativa": _num(r.get("presion_relativa")),
            "presion_absoluta": _num(r.get("presion_absoluta")),
            "rain_daily": _num(r.get("rain_daily")),
            "solar": _num(r.get("solar")),
        })
    return filas


# --------------------------------------------------------------------------
# GFS
# --------------------------------------------------------------------------
def gfs_disponible(fecha: str, ciclo: str, fhour: int) -> Optional[str]:
    """Verifica disponibilidad del archivo pgrb2 en AWS/NOMADS. Devuelve fuente o None."""
    fstr = f"{fhour:03d}"
    file = f"gfs.t{ciclo}z.pgrb2.{GFS_RES}.f{fstr}"
    fecha_nodash = fecha.replace("-", "")
    for fuente, tpl in GFS_URLS.items():
        url = tpl.format(fecha=fecha_nodash, ciclo=ciclo, file=file)
        try:
            r = requests_head(url)
            if r == 200:
                return fuente
        except Exception as e:
            logger.debug(f"HEAD {fuente} f{fstr} fallo: {e}")
    return None


def requests_head(url: str, timeout: int = 30) -> int:
    import requests

    r = requests.head(url, timeout=timeout, allow_redirects=True)
    return r.status_code


def verificar_gfs_completo(fecha: str, ciclo: str, run_hours: int) -> Dict[str, Any]:
    """Comprueba que estén disponibles todos los fhoras 0..run_hours del ciclo."""
    horas = list(range(0, run_hours + 1, 3))
    faltantes = []
    fuente = None
    for fh in horas:
        src = gfs_disponible(fecha, ciclo, fh)
        if src is None:
            faltantes.append(fh)
        elif fuente is None:
            fuente = src
    return {"completo": not faltantes, "faltantes": faltantes, "fuente": fuente, "fhoras": horas}


def descargar_gfs(fecha: str, ciclo: str, run_hours: int, fuente: str = "aws") -> int:
    """Descarga y valida el ciclo GFS 0..run_hours hacia wps_sanjuan/gfs_data/<fecha>_<ciclo>.

    Lanza ``GFSDescargaError`` si algún fichero falla tras los reintentos; el pipeline
    aborta con ``SIN_GFS`` en vez de propagar datos incompletos. Cuenta los ficheros
    por nombre exacto (no con glob) para no contabilizar fhoras de corridas previas.
    """
    from src.ingesta.gfs_downloader import GFSDownloader

    out = WPS_DIR / "gfs_data" / f"{fecha}_{ciclo}"
    horas = list(range(0, run_hours + 1, 3))
    GFSDownloader(str(out), res=GFS_RES).descargar_ciclo(
        fecha, ciclo_hora=ciclo, horas_pronostico=horas, fuente=fuente
    )
    return sum(1 for fh in horas if (out / f"gfs.t{ciclo}z.pgrb2.{GFS_RES}.f{fh:03d}").exists())


# --------------------------------------------------------------------------
# WPS
# --------------------------------------------------------------------------
def ejecutar_wps(fecha: str, ciclo: str, run_hours: int, timeout: int = 7200) -> Tuple[bool, str]:
    if not WPS_SH.exists():
        logger.error(f"No existe el script de WPS: {WPS_SH}")
        return False, str(WPS_SH)
    log = ROOT / "logs" / f"wps_{fecha.replace('-', '')}_{ciclo}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    try:
        with open(log, "w", encoding="utf-8") as f:
            r = subprocess.run(
                ["bash", str(WPS_SH), fecha, ciclo, str(run_hours)],
                env=env, cwd=str(ROOT), stdout=f, stderr=subprocess.STDOUT, timeout=timeout,
            )
        return r.returncode == 0, str(log)
    except subprocess.TimeoutExpired:
        logger.error(f"WPS excedió el timeout ({timeout}s)")
        return False, str(log)


# --------------------------------------------------------------------------
# Integridad de datos (geo_em / met_em) y disco
# --------------------------------------------------------------------------
def _cargar_preflight_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    src = Path(config_path or PREFLIGHT_CONFIG)
    try:
        return json.loads(src.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"No se pudo leer {src}: {e}; se usan valores default.")
        return {}


def leer_namelist_wps(template: Path = NAMLIST_WPS_TEMPLATE) -> Dict[str, Any]:
    """Lee los parámetros de dominio de namelist.wps.template (no modifica el namelist)."""
    texto = Path(template).read_text(encoding="utf-8")

    def valor(clave: str, tipo):
        m = re.search(rf"^\s*{clave}\s*=\s*('[^']*'|[+-]?[0-9]+(?:\.[0-9]*)?)", texto, re.MULTILINE)
        if not m:
            raise ValueError(f"Falta {clave} en {template}")
        s = m.group(1)
        return s.strip("'") if tipo is str else float(s)

    return {
        "e_we": int(valor("e_we", float)),
        "e_sn": int(valor("e_sn", float)),
        "dx": valor("dx", float),
        "dy": valor("dy", float),
        "map_proj": valor("map_proj", str),
        "ref_lat": valor("ref_lat", float),
        "ref_lon": valor("ref_lon", float),
        "truelat1": valor("truelat1", float),
        "truelat2": valor("truelat2", float),
        "stand_lon": valor("stand_lon", float),
    }


def verificar_geoem(geo_em: Path, template: Path = NAMLIST_WPS_TEMPLATE) -> Tuple[bool, str]:
    """Compara DX, DY, dimensiones y proyección de geo_em con namelist.wps.template."""
    import netCDF4

    cfg = leer_namelist_wps(template)
    errores = []
    with netCDF4.Dataset(str(geo_em), "r") as ds:
        def num_attr(nombre: str, esperado: float, tol: float = 1e-3) -> None:
            v = getattr(ds, nombre, None)
            if v is None:
                errores.append(f"falta atributo {nombre}")
            elif abs(float(v) - float(esperado)) > tol:
                errores.append(f"{nombre}={float(v)} != {esperado}")

        num_attr("DX", cfg["dx"])
        num_attr("DY", cfg["dy"])
        num_attr("TRUELAT1", cfg["truelat1"])
        num_attr("TRUELAT2", cfg["truelat2"])
        num_attr("STAND_LON", cfg["stand_lon"])
        # geogrid calcula CEN_LAT/CEN_LON a partir del centro de celdas: tolerancia amplia.
        num_attr("CEN_LAT", cfg["ref_lat"], tol=0.1)
        num_attr("CEN_LON", cfg["ref_lon"], tol=0.1)

        for nombre, esperado in (("WEST-EAST_GRID_DIMENSION", cfg["e_we"]),
                                 ("SOUTH-NORTH_GRID_DIMENSION", cfg["e_sn"])):
            v = getattr(ds, nombre, None)
            if v is None or int(v) != esperado:
                errores.append(f"{nombre}={v} != {esperado}")

        mp = getattr(ds, "MAP_PROJ", None)
        mp_esperado = MAP_PROJ_CODES.get(cfg["map_proj"].lower())
        if mp is None or mp_esperado is None or int(mp) != mp_esperado:
            errores.append(f"MAP_PROJ={mp} != {mp_esperado} ({cfg['map_proj']})")

        for nombre, esperado in (("west_east", cfg["e_we"] - 1),
                                 ("south_north", cfg["e_sn"] - 1),
                                 ("west_east_stag", cfg["e_we"]),
                                 ("south_north_stag", cfg["e_sn"])):
            n = len(ds.dimensions[nombre]) if nombre in ds.dimensions else None
            if n != esperado:
                errores.append(f"dimensión {nombre}={n} != {esperado}")

    return (not errores, "; ".join(errores) if errores else "OK")


def asegurar_geoem(wps_dir: Optional[Path] = None,
                   template: Optional[Path] = None) -> Optional[Path]:
    """Verifica geo_em.d01.nc contra namelist.wps.template; si no coincide, lo respalda.

    No ejecuta geogrid desde Python: la regeneración la hace ``run_wps_diario.sh``,
    que crea los enlaces a los ejecutables y carga env.bash. Después de WPS se
    vuelve a verificar con ``confirmar_geoem``.
    """
    wps_dir = Path(wps_dir or WPS_DIR)
    template = Path(template or NAMLIST_WPS_TEMPLATE)
    geo = wps_dir / "geo_em.d01.nc"

    if not geo.exists():
        logger.info("geo_em.d01.nc no existe: run_wps_diario.sh lo generará con geogrid")
        return None
    ok, motivo = verificar_geoem(geo, template)
    if ok:
        logger.info(f"geo_em.d01.nc válido ({motivo})")
        return geo

    marca = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = geo.with_name(f"geo_em.d01.nc.{marca}.bak")
    i = 1
    while bak.exists():
        bak = geo.with_name(f"geo_em.d01.nc.{marca}_{i}.bak")
        i += 1
    logger.warning(f"geo_em.d01.nc no coincide con el template ({motivo}): "
                   f"respaldado como {bak.name}; run_wps_diario.sh lo regenerará")
    geo.rename(bak)
    return None


def confirmar_geoem(wps_dir: Optional[Path] = None,
                    template: Optional[Path] = None) -> Path:
    """Verifica de nuevo geo_em.d01.nc tras ejecutar run_wps_diario.sh."""
    wps_dir = Path(wps_dir or WPS_DIR)
    template = Path(template or NAMLIST_WPS_TEMPLATE)
    geo = wps_dir / "geo_em.d01.nc"
    if not geo.exists():
        raise GeoEmError("geo_em.d01.nc no existe tras ejecutar WPS")
    ok, motivo = verificar_geoem(geo, template)
    if not ok:
        raise GeoEmError(f"geo_em.d01.nc tras WPS no coincide con el template: {motivo}")
    logger.info(f"geo_em.d01.nc verificado tras WPS ({motivo})")
    return geo


def _decodificar_times(raw) -> str:
    """Decodifica la variable Times de netCDF4 (bytes, str o arreglo de caracteres)."""
    if isinstance(raw, str):
        return raw.strip("\x00")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("ascii", errors="replace").strip("\x00")
    try:
        return b"".join(bytes(c) if isinstance(c, (bytes, bytearray)) else bytes([int(c)])
                        for c in raw).decode("ascii", errors="replace").strip("\x00")
    except Exception:
        return ""


def validar_metem(path: Path, esperado: datetime,
                  template: Path = NAMLIST_WPS_TEMPLATE) -> Tuple[bool, str]:
    """Abre un met_em con netCDF4 y verifica fecha (Times) y dimensiones del dominio."""
    import netCDF4

    cfg = leer_namelist_wps(template)
    with netCDF4.Dataset(str(path), "r") as ds:
        if "Times" not in ds.variables:
            return False, "falta variable Times"
        times = ds.variables["Times"][:]
        if len(times) != 1:
            return False, f"Times tiene {len(times)} registros (esperado 1)"
        stamp = _decodificar_times(times[0])
        try:
            ts = datetime.strptime(stamp, "%Y-%m-%d_%H:%M:%S")
        except ValueError:
            return False, f"Times no parseable: {stamp!r}"
        if ts != esperado:
            return False, f"fecha {ts:%Y-%m-%d_%H:%M:%S} != esperada {esperado:%Y-%m-%d_%H:%M:%S}"
        for nombre, n in (("Time", 1),
                          ("west_east", cfg["e_we"] - 1),
                          ("south_north", cfg["e_sn"] - 1),
                          ("west_east_stag", cfg["e_we"]),
                          ("south_north_stag", cfg["e_sn"])):
            actual = len(ds.dimensions[nombre]) if nombre in ds.dimensions else None
            if actual != n:
                return False, f"dimensión {nombre}={actual} != {n}"
        for attr, clave in (("DX", "dx"), ("DY", "dy")):
            v = getattr(ds, attr, None)
            if v is None or abs(float(v) - cfg[clave]) > 1e-3:
                return False, f"{attr}={v} != {cfg[clave]}"
    return True, "OK"


def propagar_metem(fecha: str, ciclo: str, run_hours: int,
                   template: Optional[Path] = None,
                   wps_dir: Optional[Path] = None,
                   run_dir: Optional[Path] = None) -> int:
    """Valida todos los met_em del ciclo con netCDF4 antes de copiarlos a real.exe.

    Si falta o es inválido cualquiera de los archivos esperados, lanza ``MetemError``
    sin copiar ninguno: el GFS no se purga hasta que todos pasen la validación.
    """
    template = Path(template or NAMLIST_WPS_TEMPLATE)
    wps_dir = Path(wps_dir or WPS_DIR)
    run_dir = Path(run_dir or RUN_DIR)
    start_dt = datetime.strptime(f"{fecha} {ciclo}", "%Y-%m-%d %H")
    end_dt = start_dt + timedelta(hours=run_hours)
    intervalo_s = _leer_namelist_valor(NAMLIST_BASE, "interval_seconds") or 10800
    n_esperados = int(round(run_hours * 3600 / intervalo_s)) + 1
    esperados = [start_dt + timedelta(seconds=k * intervalo_s) for k in range(n_esperados)
                 if start_dt + timedelta(seconds=k * intervalo_s) <= end_dt]

    errores = []
    validos = []
    for ts in esperados:
        src = wps_dir / f"met_em.d01.{ts:%Y-%m-%d_%H:%M:%S}.nc"
        if not src.exists():
            errores.append(f"{src.name}: no existe")
            continue
        ok, motivo = validar_metem(src, ts, template)
        if not ok:
            errores.append(f"{src.name}: {motivo}")
        else:
            validos.append(src)
    if errores:
        raise MetemError("met_em inválidos o faltantes: " + "; ".join(errores))

    run_dir.mkdir(parents=True, exist_ok=True)
    for src in validos:
        shutil.copy2(src, run_dir / src.name)
    logger.info(f"Met_em validados y propagados: {len(validos)}/{len(esperados)}")
    return len(validos)


def verificar_espacio_libre(config_path: Optional[Path] = None,
                            ruta: Optional[Path] = None,
                            min_gb: Optional[float] = None) -> Tuple[bool, float, float]:
    """Exige espacio libre según recursos.espacio_min_gb antes de descargar GFS."""
    cfg = _cargar_preflight_config(config_path)
    minimo = float(min_gb if min_gb is not None
                   else cfg.get("recursos", {}).get("espacio_min_gb", 20.0))
    libre_gb = shutil.disk_usage(str(ruta or ROOT)).free / (1024 ** 3)
    return libre_gb >= minimo, libre_gb, minimo


def _fecha_nombre_es_vieja(path: Path, patron: re.Pattern, corte: float) -> bool:
    """Exige que la fecha del nombre sea anterior al corte; nombre no parseable → conservar."""
    m = patron.match(path.name)
    if not m:
        return False
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d_%H:%M:%S").timestamp() < corte
    except ValueError:
        return False


def aplicar_retencion(config_path: Optional[Path] = None, ahora: Optional[datetime] = None,
                      dry_run: bool = False, run_dir: Optional[Path] = None,
                      wps_dir: Optional[Path] = None,
                      out_base: Optional[Path] = None, keep_gfs: Optional[bool] = None) -> Dict[str, int]:
    """Borra solo wrfout, met_em y gfs_data viejos según preflight_config.json.

    Seguridad: se borra únicamente si *tanto* el mtime *como* la fecha del nombre son
    anteriores al corte, la ruta resuelta queda dentro de RUN_DIR, WPS_DIR u OUT_BASE,
    y no es un symlink. No toca CSV, informes, mapas ni ``outputs/*/corrida_*``.
    Con ``dry_run=True`` no elimina nada y devuelve cuántos archivos serían alcanzados.
    """
    cfg = _cargar_preflight_config(config_path)
    ret = cfg.get("retencion", {})
    horas_wrfout = float(ret.get("wrfout_horas", 72))
    dias_metem = float(ret.get("met_em_dias", 7))
    dias_gfs = float(ret.get("gfs_dias", 3))
    ahora = ahora or datetime.now()
    corte_wrf = ahora.timestamp() - horas_wrfout * 3600
    corte_met = ahora.timestamp() - dias_metem * 86400
    corte_gfs = ahora.timestamp() - dias_gfs * 86400

    run_dir = Path(run_dir or RUN_DIR)
    wps_dir = Path(wps_dir or WPS_DIR)
    out_base = Path(out_base or OUT_BASE)
    raices = [r.resolve() for r in (run_dir, wps_dir, out_base)]

    def contenido(path: Path) -> bool:
        rp = path.resolve()
        return any(rp.is_relative_to(r) for r in raices)

    candidatos = []

    def recolectar(directorio: Path, patron: str, corte: float, fecha_re: re.Pattern,
                   tipo: str) -> None:
        if not directorio.is_dir() or directorio.is_symlink() or not contenido(directorio):
            return
        for p in directorio.glob(patron):
            if not p.is_file() or p.is_symlink() or not contenido(p):
                continue
            try:
                if p.stat().st_mtime >= corte:
                    continue
            except OSError:
                continue
            if _fecha_nombre_es_vieja(p, fecha_re, corte):
                candidatos.append((p, tipo))

    recolectar(run_dir, "wrfout*", corte_wrf, FECHA_WRFOUT_RE, "wrfout")
    if out_base.is_dir() and not out_base.is_symlink():
        for caso in out_base.iterdir():
            if caso.name.startswith("corrida_"):
                continue  # corridas de referencia / especiales, nunca borrar
            if caso.is_dir() and not caso.is_symlink():
                recolectar(caso / "nudged", "wrfout*", corte_wrf, FECHA_WRFOUT_RE, "wrfout")
    # Los met_em de RUN_DIR son copias (no symlinks): se incluyen en la retención.
    recolectar(wps_dir, "met_em.d01.*.nc", corte_met, FECHA_METEM_RE, "met_em")
    recolectar(run_dir, "met_em.d01.*.nc", corte_met, FECHA_METEM_RE, "met_em")

    # Restos de gfs_data de corridas fallidas (>3 días), salvo KEEP_GFS=1.
    conservar_gfs = KEEP_GFS if keep_gfs is None else bool(keep_gfs)
    dirs_gfs = []
    gfs_root = wps_dir / "gfs_data"
    if not conservar_gfs and gfs_root.is_dir() and not gfs_root.is_symlink() and contenido(gfs_root):
        for d in gfs_root.iterdir():
            m = FECHA_GFS_DIR_RE.match(d.name)
            if not m or not d.is_dir() or d.is_symlink() or not contenido(d):
                continue
            try:
                ts = datetime.strptime(m.group(1), "%Y-%m-%d").timestamp()
                if ts >= corte_gfs or d.stat().st_mtime >= corte_gfs:
                    continue
            except (ValueError, OSError):
                continue
            dirs_gfs.append(d)

    conteo = {"wrfout": 0, "met_em": 0, "gfs_viejo": 0}
    for p, tipo in sorted(set(candidatos)):
        if dry_run:
            logger.info(f"[DRY] retención: no se borra {p}")
            conteo[tipo] += 1
            continue
        try:
            p.unlink()
            conteo[tipo] += 1
        except OSError as e:
            logger.warning(f"No se pudo aplicar retención sobre {p}: {e}")
    for d in sorted(set(dirs_gfs)):
        if dry_run:
            logger.info(f"[DRY] retención: no se borra directorio GFS viejo {d}")
            conteo["gfs_viejo"] += 1
            continue
        try:
            shutil.rmtree(d)
            conteo["gfs_viejo"] += 1
        except OSError as e:
            logger.warning(f"No se pudo aplicar retención sobre {d}: {e}")
    logger.info(f"Retención {'[DRY] ' if dry_run else ''}: "
                f"{conteo['wrfout']} wrfout ({horas_wrfout:g} h), "
                f"{conteo['met_em']} met_em ({dias_metem:g} días), "
                f"{conteo['gfs_viejo']} gfs_data ({dias_gfs:g} días)")
    return conteo


def limpiar_intermedios_wps(wps_dir: Optional[Path] = None, dry_run: bool = False) -> int:
    """Borra FILE:* y GRIBFILE.* dentro de WPS_DIR tras validar todos los met_em."""
    wps_dir = Path(wps_dir or WPS_DIR)
    if not wps_dir.is_dir() or wps_dir.is_symlink():
        return 0
    base = wps_dir.resolve()
    eliminados = 0
    for patron in ("FILE:*", "GRIBFILE.*"):
        for p in wps_dir.glob(patron):
            if p.is_dir():
                continue
            # Los GRIBFILE.* son symlinks: se elimina el enlace, nunca el destino.
            if not p.is_symlink() and not p.resolve().is_relative_to(base):
                continue
            if dry_run:
                logger.info(f"[DRY] no se borra intermedio WPS: {p}")
                continue
            try:
                p.unlink()
                eliminados += 1
            except OSError as e:
                logger.warning(f"No se pudo borrar intermedio WPS {p}: {e}")
    if eliminados or dry_run:
        logger.info(f"Intermedios WPS {'[DRY] ' if dry_run else ''}eliminados: {eliminados}")
    return eliminados


# --------------------------------------------------------------------------
# Namelist y OBS_DOMAIN101
# --------------------------------------------------------------------------
def preparar_namelist(namelist_src: Path, obs_nudge_opt: int, output_path: Path,
                      start_dt: datetime, run_hours: int, coefs: Dict[str, float],
                      asim_hours: Optional[int] = None) -> Path:
    from src.modelo.namelist_manager import NamelistManager

    mgr = NamelistManager(template_path=str(namelist_src))
    end_dt = start_dt + timedelta(hours=run_hours)
    mgr.actualizar_fechas(
        start_year=start_dt.year, start_month=start_dt.month, start_day=start_dt.day,
        start_hour=start_dt.hour,
        end_year=end_dt.year, end_month=end_dt.month, end_day=end_dt.day, end_hour=end_dt.hour,
        run_hours=run_hours,
    )
    # fdda_end = minutos con nudging activo. Con el protocolo temporal el nudging corre solo
    # durante la ventana de asimilación (start -> t0); después el pronóstico es libre.
    fdda_end_min = (asim_hours if asim_hours is not None else run_hours) * 60
    mgr.contenido = re.sub(r"fdda_end\s*=\s*\d+", f"fdda_end = {fdda_end_min}", mgr.contenido)
    mgr.configurar_fdda(obs_nudge_opt=obs_nudge_opt, **coefs)
    mgr.guardar(str(output_path))
    logger.info(f"Namelist diario: {output_path.name} (start {start_dt}, run_hours={run_hours}, "
                f"obs_nudge_opt={obs_nudge_opt}, fdda_end={fdda_end_min} min)")
    return output_path


def leer_coefs_base(namelist_src: Path, args) -> Dict[str, float]:
    """Coeficientes efectivos: los del namelist base salvo override por CLI."""
    coefs: Dict[str, float] = {}
    for p, arg_name in [
        ("obs_coef_wind", "obs_coef_wind"),
        ("obs_coef_temp", "obs_coef_temp"),
        ("obs_coef_mois", "obs_coef_mois"),
        ("obs_twindo", "obs_twindo"),
    ]:
        val = getattr(args, arg_name, None)
        if val is None:
            base = _leer_namelist_valor(namelist_src, p)
            if base is not None:
                coefs[p] = float(base)
        else:
            coefs[p] = float(val)
    return coefs


def _contar_obsdomain(path: Path) -> int:
    """Cuenta las observaciones de OBS_DOMAIN101 (FORMAT 105: 5 líneas por observación)."""
    if not path.exists():
        return 0
    lineas = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return len(lineas) // 5


def generar_obsdomain(df: pd.DataFrame, out_dir: Path, holdout: bool = False) -> Tuple[Path, int]:
    from src.asimilacion.littler_writer import LittleRWriter
    from src.asimilacion.obsnud_writer import ObsNudWriter

    out_dir.mkdir(parents=True, exist_ok=True)
    ts = df["fecha"].iloc[0].replace("-", "") + "_" + str(df["hora"].iloc[0]).replace(":", "")
    littler_path, num_littler = LittleRWriter(config_estaciones_path=str(ESTACIONES_JSON)).generar_littler(
        df, output_path=str(out_dir / f"littler_{ts}.txt")
    )
    obsdomain = ObsNudWriter(config_estaciones_path=str(ESTACIONES_JSON)).generar_desde_dataframe(
        df, output_path=str(out_dir / "OBS_DOMAIN101"), usar_roles=holdout
    )
    # num_obs mide el archivo que efectivamente se asimila (OBS_DOMAIN101).
    num_obs = _contar_obsdomain(Path(obsdomain))
    logger.info(f"Little_R: {littler_path.name} ({num_littler} obs). "
                f"OBS_DOMAIN101: {obsdomain.name} ({num_obs} obs asimilables).")
    return Path(obsdomain), num_obs


# --------------------------------------------------------------------------
# Ejecución WRF
# --------------------------------------------------------------------------
def check_run_dir(run_dir: Path) -> bool:
    if not run_dir.exists():
        logger.error(f"Directorio de corrida no existe: {run_dir}")
        return False
    for exe in ("wrf.exe", "real.exe"):
        if not (run_dir / exe).exists():
            logger.error(f"No se encuentra {exe} en {run_dir}")
            return False
    # Tablas de física y datos estáticos que wrf.exe lee del CWD (LANDUSE.TBL, etc.)
    fuente = Path(os.environ.get("WRF_RUN_TPL", "/home/pgich/Build_WRF/WRF/run"))
    if fuente.is_dir():
        for item in fuente.iterdir():
            if item.is_dir() or item.name.endswith(".exe") or item.name.startswith("namelist"):
                continue
            destino = run_dir / item.name
            if not destino.exists() and not destino.is_symlink():
                destino.symlink_to(item.resolve())
    # ghg_input=1 (Registry) exige CAMtr_volume_mixing_ratio en el CWD de wrf.exe
    if not (run_dir / "CAMtr_volume_mixing_ratio").exists():
        camtr = Path(os.environ.get(
            "WRF_CAMTR_FILE",
            "/home/pgich/Build_WRF/WRF/test/em_real/CAMtr_volume_mixing_ratio",
        ))
        if camtr.exists():
            (run_dir / "CAMtr_volume_mixing_ratio").symlink_to(camtr.resolve())
            logger.info(f"CAMtr_volume_mixing_ratio enlazado en {run_dir}")
        else:
            logger.error("Falta CAMtr_volume_mixing_ratio y no se encontró la fuente "
                         f"({camtr}); ghg_input=1 abortará wrf.exe")
            return False
    return True


def ejecutar_real(run_dir: Path, timeout: int = 7200) -> bool:
    from src.modelo.wrf_runner import WRFRunner

    runner = WRFRunner(run_dir=str(run_dir), env_bash=WRF_ENV_BASH, mpirun=MPIRUN,
                       np=WRF_NP, timeout=timeout)
    return runner.ejecutar_real()


def ejecutar_wrf(run_dir: Path, timeout: int = 7200, reintentos: int = 5) -> bool:
    from src.modelo.wrf_runner import WRFRunner

    runner = WRFRunner(run_dir=str(run_dir), env_bash=WRF_ENV_BASH, mpirun=MPIRUN,
                       np=WRF_NP, timeout=timeout, reintentos=reintentos)
    return runner.ejecutar_wrf(nudged=True, run_label="nudged")


def copiar_wrfout(run_dir: Path, dest_dir: Path) -> int:
    dest_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for src in sorted(run_dir.glob("wrfout_d01_*")):
        shutil.copy2(src, dest_dir / src.name)
        n += 1
    logger.info(f"Copiados {n} wrfout a {dest_dir}")
    return n


# --------------------------------------------------------------------------
# Producto e informe
# --------------------------------------------------------------------------
def generar_producto(nudged_dir: Path, productos_dir: Path, obs_json: Optional[Path],
                     valid_times: Optional[List[str]] = None) -> Tuple[int, str]:
    cmd = [sys.executable, str(ROOT / "scripts" / "generar_producto.py"),
           "--nudged-dir", str(nudged_dir),
           "--output", str(productos_dir),
           "--huso-local", str(HUSO_LOCAL_H)]
    if obs_json:
        cmd += ["--obs-json", str(obs_json), "--estaciones-json", str(ESTACIONES_JSON)]
    for t in (valid_times or []):
        cmd += ["--valid-time", t]
    logger.info(f"Producto: {' '.join(cmd)}")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        det = r.stderr.strip() or r.stdout.strip()
        logger.error(f"  Error en generación de producto: {det[-800:]}")
        return r.returncode, det[-800:]
    for line in r.stdout.splitlines()[-20:]:
        logger.info(f"  {line}")
    return 0, ""


def extraer_valores(nudged_dir: Path, caso_dir: Path, t0: datetime) -> Tuple[int, str]:
    """CSV con los valores del pronóstico, marcando qué filas son asimilación y cuáles pronóstico libre."""
    cmd = [sys.executable, str(ROOT / "scripts" / "extraer_valores.py"),
           "--nudged-dir", str(nudged_dir),
           "--estaciones-json", str(ESTACIONES_JSON),
           "--output", str(caso_dir),
           "--t0", t0.strftime("%Y-%m-%d_%H:%M:%S"),
           "--huso-local", str(HUSO_LOCAL_H)]
    logger.info(f"Valores: {' '.join(cmd)}")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        det = r.stderr.strip() or r.stdout.strip()
        logger.error(f"  Error al extraer valores: {det[-800:]}")
        return r.returncode, det[-800:]
    for line in r.stdout.splitlines()[-3:]:
        logger.info(f"  {line}")
    return 0, ""


def escribir_informe(caso_dir: Path, estado: Dict[str, Any], sufijo: str = ""):
    nombre = f"_{sufijo}" if sufijo else ""
    md = caso_dir / f"informe{nombre}.md"
    lines = [f"# Pronóstico diario WRF - {estado['fecha']} {estado['ciclo']}Z",
             "",
             f"**Generado:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (local)",
             f"**Estado:** {estado['estado']}",
             f"**Detalle:** {estado.get('detalle', '')}",
             "",
             "## Configuración",
             "| Parámetro | Valor |",
             "|-----------|-------|",
             f"| Inicio del modelo | {estado['fecha']} {estado['ciclo']}Z |",
             f"| Fin de asimilación (t0) | {estado.get('t0', '-')} UTC |",
             f"| Asimilación | {estado.get('asim_hours', '-')} h |",
             f"| Pronóstico libre | {estado.get('horizon_h', '-')} h |",
             f"| Duración total | {estado.get('run_hours', '-')} h |",
             f"| Día objetivo (local) | {estado.get('dia_objetivo_local', '-')} |",
             f"| Obs nudging | obs_nudge_opt={estado.get('obs_nudge_opt', 1)} |",
             f"| Hold-out | {'sí (rol=evaluacion excluido)' if estado.get('holdout') else 'no'} |",
             f"| Fuente GFS | {estado.get('fuente_gfs', '-')} |",
             f"| wrfout | {estado.get('n_wrfout', 0)} |",
             "",
             "## Observaciones",
             "",
             f"- Registros válidos del día: **{estado.get('obs_dia', 0)}**",
             f"- En la ventana [inicio, t0]: **{estado.get('obs_ventana', 0)}** registros en "
             f"**{estado.get('obs_estaciones', 0)}** estaciones",
             f"- Asimiladas en OBS_DOMAIN101: **{estado.get('obs_ventana_asim', 0)}** registros en "
             f"**{estado.get('obs_estaciones_asim', 0)}** estaciones",
             f"- Estaciones asimiladas: {', '.join(estado.get('estaciones_asimiladas') or []) or 'ninguna'}",
             "- Estaciones NO asimiladas (registros en la ventana, mínimo "
             f"{estado.get('min_registros_estacion', 0)}): "
             + (", ".join(f"{e} ({n})" for e, n in (estado.get('estaciones_excluidas') or {}).items())
                or "ninguna"),
             "",
             "## Nudging",
             "",
             f"- Apagado en t0 (fdda_end = {estado.get('nudging_fdda_end_min', '-')} min): "
             f"**{estado.get('nudging_estado', '-')}**",
             f"- Última llamada a IN4DOB: XTIME = {estado.get('nudging_ultimo_xtime_min', '-')} min",
             "",
             f"## Resultados",
             f"`{caso_dir}`",
             ""]
    md.write_text("\n".join(lines), encoding="utf-8")

    with open(caso_dir / f"estado{nombre}.json", "w", encoding="utf-8") as f:
        json.dump(estado, f, indent=2, ensure_ascii=False, default=str)
    logger.info(f"Informe diario escrito: {md.name}")


# --------------------------------------------------------------------------
# Orquestación principal
# --------------------------------------------------------------------------
class BloqueoCorrida:
    """Bloqueo por fichero para impedir corridas simultáneas sobre el run dir WRF.

    El run dir de WRF es compartido: dos corridas concurrentes (p. ej. el timer y
    una ejecución manual) se pisarían namelist.input/OBS_DOMAIN101 y los wrfout.
    """

    def __init__(self, path: Path, stale_horas: float = 6.0):
        self.path = Path(path)
        self.stale_horas = stale_horas
        self.tomado = False

    def _es_obsoleto(self) -> bool:
        try:
            edad_h = (time.time() - self.path.stat().st_mtime) / 3600.0
        except OSError:
            return False
        return edad_h > self.stale_horas

    def _pid_vivo(self) -> bool:
        try:
            pid = int(self.path.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError as e:
            # EPERM: el proceso existe pero es de otro usuario -> sigue vivo.
            return e.errno == errno.EPERM

    def adquirir(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}\n".encode())
                os.close(fd)
                self.tomado = True
                return True
            except FileExistsError:
                if self._es_obsoleto() or not self._pid_vivo():
                    logger.warning(f"Bloqueo obsoleto en {self.path}: se elimina y se reintenta.")
                    try:
                        self.path.unlink()
                    except OSError:
                        return False
                    continue
                return False
        return False

    def liberar(self) -> None:
        if self.tomado:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.tomado = False


def pipeline(args) -> int:
    """Envuelve la corrida real: bloqueo de concurrencia y registro de fallos no controlados."""
    fecha = args.fecha
    ciclo = f"{int(args.ciclo):02d}"
    caso_dir = OUT_BASE / f"{fecha}_{ciclo}z"
    lock = BloqueoCorrida(ROOT / "logs" / "corrida.lock")

    # El modo --dry-run no toca el run dir WRF: no necesita el bloqueo.
    if not args.dry_run and not lock.adquirir():
        det = (f"otra corrida parece estar en curso (bloqueo {lock.path}). "
               "Si es un bloqueo obsoleto, borrá el archivo y reintentá.")
        logger.error(det)
        escribir_informe(caso_dir, {"fecha": fecha, "ciclo": ciclo, "estado": "BLOQUEADO", "detalle": det})
        return 2

    try:
        return _pipeline(args)
    except KeyboardInterrupt:
        logger.error("Corrida interrumpida por el operador.")
        return 130
    except Exception as e:
        logger.exception("Fallo no controlado en el pipeline")
        escribir_informe(caso_dir, {
            "fecha": fecha, "ciclo": ciclo, "estado": "FALLIDO",
            "detalle": f"excepción no controlada: {type(e).__name__}: {e}",
        })
        return 1
    finally:
        lock.liberar()


def _pipeline(args) -> int:
    fecha = args.fecha
    ciclo = f"{int(args.ciclo):02d}"
    vent = calcular_ventana(fecha, ciclo, args.asim_hours, args.horizon_h, args.run_hours,
                            dia_objetivo=args.dia_objetivo)
    start_dt, t0, run_hours = vent["start"], vent["t0"], vent["run_hours"]
    logger.info(f"Protocolo temporal: start {start_dt:%Y-%m-%d %H}Z | t0 {t0:%Y-%m-%d %H}Z "
                f"(asimilación {vent['asim_hours']} h) | pronóstico libre {vent['horizon_h']} h "
                f"hasta {vent['end']:%Y-%m-%d %H}Z | día objetivo local {vent['dia_objetivo']}")
    if not vent["cubre_dia_objetivo"]:
        logger.warning(f"El horizonte no llega al fin del día objetivo ({vent['objetivo_fin']:%Y-%m-%d %H}Z): "
                       "el producto cubrirá solo parte del día.")
    if datetime.now(timezone.utc).replace(tzinfo=None) < t0:
        logger.warning(f"t0 ({t0:%Y-%m-%d %H}Z) todavía no ocurrió: la asimilación usará menos "
                       "observaciones de las previstas.")

    caso_name = f"{fecha}_{ciclo}z"
    caso_dir = OUT_BASE / caso_name
    nudged_dir = caso_dir / "nudged"
    input_dir = caso_dir / "input"
    productos_dir = caso_dir / "productos"
    caso_dir.mkdir(parents=True, exist_ok=True)

    estado: Dict[str, Any] = {
        "fecha": fecha, "ciclo": ciclo, "run_hours": run_hours,
        "t0": t0.strftime("%Y-%m-%d %H:%M"), "asim_hours": vent["asim_hours"],
        "horizon_h": vent["horizon_h"], "dia_objetivo_local": str(vent["dia_objetivo"]),
        "estado": "EJECUTANDO", "detalle": "", "obs_nudge_opt": 1,
        "fuente_gfs": "-", "obs_dia": 0, "obs_ventana": 0, "obs_estaciones": 0,
        "obs_ventana_asim": 0, "obs_estaciones_asim": 0, "holdout": bool(args.holdout),
        "estaciones_asimiladas": [], "estaciones_excluidas": {}, "min_registros_estacion": 0,
        "nudging_estado": "-", "nudging_ultimo_xtime_min": None, "nudging_fdda_end_min": None,
        "n_wrfout": 0, "ts_inicio": datetime.now().isoformat(timespec="seconds"),
    }

    # ---- 1. Observaciones ----
    try:
        csv = obtener_obs_ventana(start_dt, t0, args.force)
        asimilables = _estaciones_asimilables() if args.holdout else None
        cov = cobertura_obs(csv, start_dt, t0, asimilables=asimilables)
        # Solo se asimilan las estaciones que aportan datos suficientes en la ventana.
        validas, excluidas, min_reg_est = seleccionar_estaciones(
            cov["por_estacion_asim"], start_dt, t0,
            candidatas=asimilables if asimilables is not None else _nombres_catalogo())
        cov = cobertura_obs(csv, start_dt, t0, asimilables=validas)
        estado.update(estaciones_asimiladas=sorted(validas), estaciones_excluidas=excluidas,
                      min_registros_estacion=min_reg_est)
        if excluidas:
            logger.warning(f"Estaciones NO asimiladas por falta de datos (mínimo {min_reg_est} registros "
                           f"en la ventana): " + ", ".join(f"{e} ({n})" for e, n in excluidas.items()))
        logger.info(f"Estaciones a asimilar ({len(validas)}): {', '.join(sorted(validas)) or 'ninguna'}")
        estado.update(obs_dia=cov["dia"], obs_ventana=cov["ventana"], obs_estaciones=cov["estaciones"],
                      obs_ventana_asim=cov["ventana_asim"], obs_estaciones_asim=cov["estaciones_asim"])
    except Exception as e:
        logger.exception("Fallo al obtener observaciones")
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": f"obs: {e}"})
        return 1

    if args.dry_run:
        aplicar_retencion(dry_run=True)  # informativo: --dry-run nunca borra nada
        gfs = verificar_gfs_completo(fecha, ciclo, run_hours)
        logger.info(f"[DRY] {fecha} {ciclo}Z (t0 {t0:%H}Z, total {run_hours} h): "
                    f"obs csv={cov['dia']} ventana={cov['ventana']} reg / {cov['estaciones']} est "
                    f"(asim {cov['ventana_asim']} reg / {cov['estaciones_asim']} est) | "
                    f"GFS {('completo (' + str(gfs['fuente']) + ')') if gfs['completo'] else 'INCOMPLETO: faltan f' + str(gfs['faltantes'])}")
        previo = {}
        try:
            previo = json.loads((caso_dir / "estado.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        sufijo = "dry_run" if previo.get("estado") == "EJECUTADO" else ""
        escribir_informe(caso_dir, {**estado, "estado": "DRY_RUN",
                                    "detalle": f"GFS {'ok' if gfs['completo'] else 'incompleto'}"},
                         sufijo=sufijo)
        return 0

    # Los umbrales se evalúan sobre las estaciones que realmente entran a OBS_DOMAIN101:
    # con --holdout se excluyen las de rol=evaluacion; sin él se asimilan todas.
    if (cov["ventana_asim"] < OBS_MIN_REGISTROS or cov["estaciones_asim"] < OBS_MIN_ESTACIONES) \
            and not args.continue_sin_obs:
        det = (f"cobertura insuficiente en la ventana de asimilación ({cov['ventana_asim']} registros, "
               f"{cov['estaciones_asim']} estaciones asimilables; holdout={bool(args.holdout)}). "
               "Usá --continue-sin-obs para pronóstico GFS puro.")
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "SIN_OBS", "detalle": det})
        return 3

    obs_nudge_opt = 1 if cov["estaciones_asim"] > 0 else 0
    if args.continue_sin_obs and obs_nudge_opt == 0:
        logger.warning("Sin observaciones: corrida degradada a pronóstico GFS puro (obs_nudge_opt=0).")
    estado["obs_nudge_opt"] = obs_nudge_opt

    # ---- 2. QC + Little_R + OBS_DOMAIN101 ----
    try:
        df = generar_dataframe_validado(csv, start_dt, t0)
        # Las estaciones sin datos suficientes no llegan a obs_flat, Little_R ni OBS_DOMAIN101.
        df = df[df["estacion"].isin(validas)].reset_index(drop=True)
        if df.empty:
            det = (f"sin observaciones válidas dentro de la ventana de asimilación "
                   f"[{start_dt:%Y-%m-%d %H:%M}, {t0:%Y-%m-%d %H:%M}] UTC.")
            logger.error(det)
            escribir_informe(caso_dir, {**estado, "estado": "SIN_OBS", "detalle": det})
            return 3
        obs_flat = generar_obs_flat(df)
        obs_flat_path = caso_dir / "input" / "obs_flat.json"
        obs_flat_path.parent.mkdir(parents=True, exist_ok=True)
        obs_flat_path.write_text(json.dumps(obs_flat, indent=1), encoding="utf-8")
        obsdomain, num_obs = generar_obsdomain(df, input_dir, holdout=bool(args.holdout))
    except Exception as e:
        logger.exception("Fallo en QC/Little_R/OBS_DOMAIN101")
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": f"obsdomain: {e}"})
        return 1

    if num_obs == 0:
        if not args.continue_sin_obs:
            det = "OBS_DOMAIN101 sin observaciones (revisar el QC de las estaciones con datos)."
            logger.error(det)
            escribir_informe(caso_dir, {**estado, "estado": "SIN_OBS", "detalle": det})
            return 3
        logger.warning("OBS_DOMAIN101 vacío: corrida degradada a pronóstico GFS puro (obs_nudge_opt=0).")
        obs_nudge_opt = 0
        estado["obs_nudge_opt"] = 0

    # ---- 3. Retención, espacio y GFS ----
    # Confirmadas las observaciones, se verifica disponibilidad de GFS y solo entonces
    # se aplica retención (antes de exigir espacio / descargar): si la corrida va a
    # abortar por SIN_GFS o SIN_OBS no se borra nada.
    gfs_state = verificar_gfs_completo(fecha, ciclo, run_hours)
    if not gfs_state["completo"]:
        det = f"GFS {ciclo}Z incompleto en {fecha}: faltan f{'/f'.join(str(x) for x in gfs_state['faltantes'])}"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "SIN_GFS", "detalle": det})
        return 3
    aplicar_retencion(dry_run=args.dry_run)
    hay_espacio, libre_gb, min_gb = verificar_espacio_libre()
    if not hay_espacio:
        det = (f"espacio libre insuficiente antes de descargar GFS: {libre_gb:.1f} GB "
               f"< {min_gb:.1f} GB (recursos.espacio_min_gb)")
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "SIN_ESPACIO", "detalle": det})
        return 3
    estado["fuente_gfs"] = gfs_state["fuente"] or "aws"
    if not args.skip_wrf:
        try:
            n_gfs = descargar_gfs(fecha, ciclo, run_hours, fuente=estado["fuente_gfs"])
        except GFSDescargaError as e:
            det = f"GFS inválido o incompleto tras los reintentos: {e}"
            logger.error(det)
            escribir_informe(caso_dir, {**estado, "estado": "SIN_GFS", "detalle": det})
            return 3
        esperados = len(gfs_state["fhoras"])
        if n_gfs < esperados:
            det = f"se descargaron {n_gfs}/{esperados} ficheros GFS válidos"
            logger.error(det)
            escribir_informe(caso_dir, {**estado, "estado": "SIN_GFS", "detalle": det})
            return 3

    if args.skip_wrf:
        estado["estado"] = "PREPARADO"
        estado["detalle"] = "material listo en input/ (--skip-wrf)"
        escribir_informe(caso_dir, estado)
        logger.info(f"Modo --skip-wrf: fin. Material en {caso_dir}")
        return 0

    # ---- 4. WPS ----
    try:
        asegurar_geoem(WPS_DIR, NAMLIST_WPS_TEMPLATE)
        ok_wps, log_wps = ejecutar_wps(fecha, ciclo, run_hours, timeout=args.wps_timeout)
        if not ok_wps:
            det = f"WPS falló (ver {log_wps})"
            logger.error(det)
            escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
            return 1
        confirmar_geoem(WPS_DIR, NAMLIST_WPS_TEMPLATE)
        n_metem = propagar_metem(fecha, ciclo, run_hours)
    except (GeoEmError, MetemError) as e:
        det = f"integridad WPS: {e}"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
        return 1
    intervalo_s = _leer_namelist_valor(NAMLIST_BASE, "interval_seconds") or 10800
    esperados = int(round(run_hours * 3600 / intervalo_s)) + 1
    if n_metem < esperados:
        det = f"met_em incompletos: {n_metem}/{esperados} archivos propagados al run dir"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
        return 1
    # Intermedios de ungrib y el GFS solo se purgan cuando todos los met_em pasaron la validación.
    limpiar_intermedios_wps(WPS_DIR, dry_run=args.dry_run)
    if not KEEP_GFS:
        gfs_dir = WPS_DIR / "gfs_data" / f"{fecha}_{ciclo}"
        if gfs_dir.exists():
            shutil.rmtree(gfs_dir, ignore_errors=True)
            logger.info(f"GFS purgado tras WPS: {gfs_dir}")

    # ---- 5. Verificar run dir + namelist ----
    if not check_run_dir(RUN_DIR):
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": "run dir WRF no disponible"})
        return 1
    coefs = leer_coefs_base(NAMLIST_BASE, args)
    namelist_diario = preparar_namelist(NAMLIST_BASE, obs_nudge_opt, input_dir / "namelist_diario.input",
                                        start_dt, run_hours, coefs, asim_hours=vent["asim_hours"])
    copiar_archivo(obsdomain, RUN_DIR / "OBS_DOMAIN101")
    copiar_archivo(namelist_diario, RUN_DIR / "namelist.input")

    # ---- 6. Preflight ----
    from src.preflight.preflight import correr_preflight_observaciones

    informe_preflight = correr_preflight_observaciones(
        obs_json=obs_flat_path, obsdomain=Path(obsdomain), namelist=namelist_diario,
        start_dt=start_dt, caso="diario", config_path=ROOT / "config" / "preflight_config.json",
        t0=t0,
    )
    logger.info("=== PREFLIGHT ===")
    for line in informe_preflight.resumen_log().splitlines():
        logger.info(f"  {line}")
    informe_preflight.guardar(caso_dir / "preflight_diario.json")
    if not informe_preflight.puede_ejecutar:
        det = "PREFLIGHT BLOQUEANTE: no se ejecuta wrf.exe. Corregir chequeos."
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "BLOQUEADO", "detalle": det})
        return 1

    # ---- 7. real.exe + wrf.exe ----
    if not ejecutar_real(RUN_DIR, args.wrf_timeout):
        det = "real.exe falló"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
        return 1
    if not ejecutar_wrf(RUN_DIR, args.wrf_timeout, reintentos=args.reintentos):
        det = "wrf.exe nudged falló"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
        return 1
    n_wrfout = copiar_wrfout(RUN_DIR, nudged_dir)
    if n_wrfout == 0:
        det = "No se encontraron wrfout tras la corrida"
        logger.error(det)
        escribir_informe(caso_dir, {**estado, "estado": "FALLIDO", "detalle": det})
        return 1
    estado["n_wrfout"] = n_wrfout

    # ---- 7b. Chequeo: el nudging debe haberse apagado en fdda_end (= t0) ----
    from src.modelo.nudging_check import analizar_log, VIOLADO, SIN_DIAGNOSTICO

    log_wrf = RUN_DIR / "wrf_nudged.log"
    (caso_dir / "logs").mkdir(parents=True, exist_ok=True)
    if log_wrf.exists():
        shutil.copy2(log_wrf, caso_dir / "logs" / "wrf_nudged.log")  # queda junto al caso, re-verificable
    chk = analizar_log(log_wrf, vent["asim_hours"] * 60, esperaba_nudging=obs_nudge_opt == 1)
    estado.update(nudging_estado=chk["estado"], nudging_ultimo_xtime_min=chk["ultimo_xtime_min"],
                  nudging_fdda_end_min=chk["fdda_end_min"])
    if chk["estado"] == VIOLADO:
        logger.error(f"NUDGING: {chk['detalle']} La separación asimilación/pronóstico libre NO es limpia.")
    elif chk["estado"] == SIN_DIAGNOSTICO:
        logger.warning(f"NUDGING: {chk['detalle']}")
    else:
        logger.info(f"NUDGING: {chk['estado']} - {chk['detalle']}")

    # ---- 8. Producto de pronóstico ----
    # CSV con los valores del pronóstico; cada fila va marcada como asimilación o pronóstico libre.
    rc_v, det_v = extraer_valores(nudged_dir, caso_dir, t0)
    if rc_v != 0:
        logger.warning(f"Extracción de valores con errores: {det_v}")

    if not args.skip_products:
        # Mapas del día objetivo (día local siguiente al de t0), cada 3 h, dentro del pronóstico libre.
        valid_times = vent["valid_times"]
        rc, det = generar_producto(nudged_dir, productos_dir, None, valid_times)
        if rc != 0:
            logger.warning(f"Generación de producto con errores parciales: {det}")

    estado["estado"] = "EJECUTADO"
    estado["detalle"] = (f"asimilación {vent['asim_hours']} h hasta t0 + pronóstico libre "
                         f"{vent['horizon_h']} h (obs_nudge_opt={obs_nudge_opt})")
    if estado.get("nudging_estado") == VIOLADO:
        estado["detalle"] += " | ADVERTENCIA: el nudging actuó después de t0 (ver sección Nudging)."
    estado["ts_fin"] = datetime.now().isoformat(timespec="seconds")
    escribir_informe(caso_dir, estado)
    logger.info(f"Pronóstico diario completo: {caso_dir}")
    return 0


def copiar_archivo(src: Path, dst: Path) -> bool:
    src, dst = Path(src), Path(dst)
    if not src.exists():
        logger.error(f"No existe: {src}")
        return False
    shutil.copy2(src, dst)
    logger.info(f"  Copiado {src.name} -> {dst}")
    return True


def main():
    p = argparse.ArgumentParser(description="Pronóstico diario WRF con obs nudging (v1 manual).",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fecha", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                   help="Fecha del ciclo (default: hoy UTC).")
    p.add_argument("--ciclo", default=CICLO_DEFAULT,
                   help=f"Ciclo GFS UTC en que arranca el modelo (default: {CICLO_DEFAULT}).")
    p.add_argument("--asim-hours", type=int, default=ASIM_HOURS_DEFAULT,
                   help=f"Horas de asimilación desde el inicio; t0 = inicio + asim-hours (default: {ASIM_HOURS_DEFAULT}).")
    p.add_argument("--horizon-h", type=int, default=None,
                   help="Horas de pronóstico libre desde t0 (default: las que hagan falta para "
                        "cubrir el día objetivo).")
    p.add_argument("--dia-objetivo", default=None,
                   help="Día objetivo local YYYY-MM-DD (default: día local siguiente al de t0). "
                        "Con los 4 ciclos se usa la fecha del ciclo + 1 día.")
    p.add_argument("--holdout", action="store_true",
                   help="No asimilar estaciones con rol=evaluacion (verificación independiente).")
    p.add_argument("--run-hours", type=int, default=None,
                   help="Duración total (asimilación + libre). Alternativa a --horizon-h.")
    p.add_argument("--dry-run", action="store_true", help="Solo disponibilidad (obs + GFS), sin ejecutar nada pesado.")
    p.add_argument("--skip-wrf", action="store_true", help="Preparar material hasta OBS_DOMAIN101 sin WRF.")
    p.add_argument("--skip-products", action="store_true", help="No generar mapas del producto de pronóstico.")
    p.add_argument("--continue-sin-obs", action="store_true",
                   help="Si faltan obs, correr igual el pronóstico (GFS puro, degradado).")
    p.add_argument("--force", action="store_true", help="Re-descargar observaciones aunque exista el CSV.")
    p.add_argument("--obs-coef-wind", type=float, default=None)
    p.add_argument("--obs-coef-temp", type=float, default=None)
    p.add_argument("--obs-coef-mois", type=float, default=None)
    p.add_argument("--obs-twindo", type=float, default=None)
    p.add_argument("--wrf-timeout", type=int, default=14400, help="Timeout de real/wrf.exe en segundos (default 4h).")
    p.add_argument("--wps-timeout", type=int, default=7200, help="Timeout para WPS en segundos.")
    p.add_argument("--reintentos", type=int, default=5, help="Reintentos de wrf.exe si aborta (SIGSEGV intermitente).")
    args = p.parse_args()
    try:
        calcular_ventana(args.fecha, args.ciclo, args.asim_hours, args.horizon_h, args.run_hours,
                         dia_objetivo=args.dia_objetivo)
    except ValueError as e:
        p.error(str(e))
    return pipeline(args)


if __name__ == "__main__":
    sys.exit(main())