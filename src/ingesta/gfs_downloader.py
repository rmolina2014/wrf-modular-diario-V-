"""Descargador de datos de pronóstico global GFS 0.25° (NOMADS / AWS S3).

Cada fichero se descarga a ``<nombre>.part`` y solo se renombra al destino final
después de verificar Content-Length, cabecera ``GRIB`` y trailer ``7777``.
Los ficheros ya existentes se validan con el mismo criterio antes de reutilizarlos.
"""

import logging
from pathlib import Path
from time import sleep
from typing import List, Optional, Sequence
import requests

logger = logging.getLogger("ingesta.gfs")

GRIB_MAGIC = b"GRIB"
GRIB_TRAILER = b"7777"
TAMANO_MINIMO = 10_000_000  # un fichero GRIB2 GFS completo pesa cientos de MB
ESPERAS_REINTENTO = (10, 30)  # espera entre intentos fallidos: 10 s y 30 s


class GFSDescargaError(RuntimeError):
    """Fallo al descargar o validar uno o más ficheros GFS."""


def es_grib_valido(path, content_length: Optional[int] = None,
                   tamano_minimo: int = TAMANO_MINIMO) -> tuple[bool, str]:
    """Verifica tamaño (Content-Length), cabecera GRIB y trailer 7777.

    Devuelve ``(ok, motivo)``; ``motivo`` es ``"OK"`` cuando el fichero es válido.
    """
    p = Path(path)
    if not p.exists() or not p.is_file():
        return False, "no existe"
    size = p.stat().st_size
    if size < tamano_minimo:
        return False, f"demasiado pequeño ({size} B < {tamano_minimo} B)"
    if content_length is not None and size != content_length:
        return False, f"tamaño {size} B != Content-Length {content_length} B"
    with open(p, "rb") as f:
        inicio = f.read(4)
        if inicio != GRIB_MAGIC:
            return False, f"cabecera inválida ({inicio!r}, esperado {GRIB_MAGIC!r})"
        f.seek(-4, 2)
        fin = f.read(4)
        if fin != GRIB_TRAILER:
            return False, f"trailer inválido ({fin!r}, esperado {GRIB_TRAILER!r})"
    return True, "OK"


class GFSDownloader:
    """Descargador de archivos GRIB2 GFS para inicialización WPS."""

    def __init__(self, output_dir: str = "data/gfs", res: str = "0p25",
                 reintentos: int = 3, timeout: int = 60,
                 tamano_minimo: int = TAMANO_MINIMO,
                 esperas: Optional[Sequence[float]] = None):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # 0p25 (~500 MB/archivo) para forzar dominio 4 km; 0p50 (~150 MB) opción liviana.
        self.res = res
        self.reintentos = reintentos
        self.timeout = timeout
        self.tamano_minimo = tamano_minimo
        self.esperas = tuple(ESPERAS_REINTENTO if esperas is None else esperas)

    def _url(self, filename: str, fecha: str, ciclo_hora: str, fuente: str) -> str:
        fecha_nodash = fecha.replace("-", "")
        if fuente == "aws":
            return f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{fecha_nodash}/{ciclo_hora}/atmos/{filename}"
        return f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/gfs.{fecha_nodash}/{ciclo_hora}/atmos/{filename}"

    def content_length(self, url: str) -> Optional[int]:
        """Consulta Content-Length por HEAD; devuelve None si no está disponible."""
        try:
            r = requests.head(url, timeout=self.timeout, allow_redirects=True)
            r.raise_for_status()
            valor = r.headers.get("Content-Length")
            return int(valor) if valor is not None else None
        except Exception as e:
            logger.warning(f"No se pudo obtener Content-Length de {url}: {e}")
            return None

    def descargar_archivo(self, filename: str, url: str,
                          content_length: Optional[int] = None) -> Path:
        """Valida el archivo existente o lo descarga a .part y lo renombra si es válido."""
        dst = self.output_dir / filename
        part = self.output_dir / f"{filename}.part"
        esperado = content_length if content_length is not None else self.content_length(url)

        if dst.exists():
            ok, motivo = es_grib_valido(dst, esperado, self.tamano_minimo)
            if ok:
                logger.info(f"Archivo GFS válido (reutilizado): {dst.name}")
                return dst
            logger.warning(f"GFS existente inválido ({motivo}): re-descargando {filename}")
            try:
                dst.unlink()
            except OSError:
                pass

        ultimo = "sin intentos"
        for intento in range(1, self.reintentos + 1):
            try:
                with requests.get(url, stream=True, timeout=self.timeout) as r:
                    r.raise_for_status()
                    cl_get = r.headers.get("Content-Length")
                    cl_get = int(cl_get) if cl_get is not None else None
                    if esperado is None:
                        esperado = cl_get
                    elif cl_get is not None and cl_get != esperado:
                        raise IOError(f"Content-Length del GET ({cl_get}) != esperado ({esperado})")
                    with open(part, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                f.write(chunk)
                ok, motivo = es_grib_valido(part, esperado, self.tamano_minimo)
                if not ok:
                    raise IOError(f"validación del .part falló: {motivo}")
                part.replace(dst)
                logger.info(f"Completado: {filename} ({dst.stat().st_size / 1e6:.1f} MB)")
                return dst
            except Exception as e:
                ultimo = str(e)
                logger.warning(f"Intento {intento}/{self.reintentos} falló para {filename}: {e}")
                try:
                    part.unlink()
                except OSError:
                    pass
                if intento < self.reintentos and self.esperas:
                    espera = self.esperas[min(intento - 1, len(self.esperas) - 1)]
                    logger.info(f"Esperando {espera:g} s antes del siguiente intento de {filename}")
                    sleep(espera)

        raise GFSDescargaError(f"{filename}: {self.reintentos} intentos fallidos ({ultimo})")

    def descargar_ciclo(
        self,
        fecha: str,  # YYYY-MM-DD
        ciclo_hora: str = "00",  # "00", "06", "12", "18"
        horas_pronostico: Optional[List[int]] = None,  # [0, 3, 6, 9, 12]
        fuente: str = "aws",  # "aws" o "nomads"
    ) -> List[Path]:
        """Descarga y valida todos los archivos GRIB2 de un ciclo.

        Si alguno falla tras los reintentos, lanza ``GFSDescargaError`` (el pipeline
        aborta con estado ``SIN_GFS`` en vez de continuar con un ciclo incompleto).
        """
        if horas_pronostico is None:
            horas_pronostico = list(range(0, 13, 3))  # 0h a 12h cada 3h

        descargados: List[Path] = []
        fallidos: List[str] = []
        for fhour in horas_pronostico:
            fstr = f"{fhour:03d}"
            filename = f"gfs.t{ciclo_hora}z.pgrb2.{self.res}.f{fstr}"
            url = self._url(filename, fecha, ciclo_hora, fuente)
            logger.info(f"Descargando/validando {filename} desde {fuente.upper()}...")
            try:
                descargados.append(self.descargar_archivo(filename, url))
            except GFSDescargaError as e:
                logger.error(str(e))
                fallidos.append(filename)

        if fallidos:
            raise GFSDescargaError(
                f"No se pudieron obtener {len(fallidos)}/{len(horas_pronostico)} ficheros GFS: "
                + ", ".join(fallidos)
            )
        return descargados
