"""Integridad de datos y disco: GFS, WPS, met_em, geo_em, espacio y retención.

Ninguno de estos tests usa red, WPS ni WRF: las respuestas HTTP, los ejecutables
y los NetCDF se construyen en directorios temporales.
"""

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path

import netCDF4
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.ingesta import gfs_downloader as gd  # noqa: E402

_spec = importlib.util.spec_from_file_location("pipeline_diario", ROOT / "scripts" / "pipeline_diario.py")
p = importlib.util.module_from_spec(_spec)
sys.modules["pipeline_diario"] = p
_spec.loader.exec_module(p)

TEMPLATE = ROOT / "wps_sanjuan" / "namelist.wps.template"


@pytest.fixture(autouse=True)
def esperas_reintento(monkeypatch):
    """Evita esperas reales en los tests y permite verificar los backoffs de GFS."""
    esperas = []
    monkeypatch.setattr(gd, "sleep", esperas.append)
    return esperas


def _grib(cuerpo=b"DATOS", bueno=True):
    return (b"GRIB" if bueno else b"XXXX") + cuerpo + (b"7777" if bueno else b"ZZZZ")


class _FakeResponse:
    def __init__(self, data=b"", content_length=None, status=200, al_leer=None):
        self.data = data
        cl = len(data) if content_length is None else content_length
        self.headers = {"Content-Length": str(cl)} if cl is not None else {}
        self.status_code = status
        self.al_leer = al_leer

    def raise_for_status(self):
        if self.status_code >= 400:
            raise IOError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1024 * 1024):
        if self.al_leer:
            self.al_leer()
        yield self.data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeRequests:
    def __init__(self, respuestas_get=None, content_length=None):
        self.respuestas_get = list(respuestas_get or [])
        self.content_length = content_length
        self.calls_get = 0
        self.calls_head = 0

    def head(self, url, **kwargs):
        self.calls_head += 1
        cl = len(self.respuestas_get[0].data) if self.content_length is None else self.content_length
        return _FakeResponse(b"", content_length=cl)

    def get(self, url, **kwargs):
        r = self.respuestas_get[min(self.calls_get, len(self.respuestas_get) - 1)]
        self.calls_get += 1
        return r


# --------------------------------------------------------------------------
# 1. gfs_downloader.py
# --------------------------------------------------------------------------
def test_grib_valido_comprueba_magic_trailer_y_content_length(tmp_path):
    data = _grib(b"payload")
    ok_file = tmp_path / "ok"
    ok_file.write_bytes(data)
    assert gd.es_grib_valido(ok_file, len(data), tamano_minimo=8) == (True, "OK")
    assert gd.es_grib_valido(ok_file, len(data) + 1, tamano_minimo=8)[0] is False
    assert "Content-Length" in gd.es_grib_valido(ok_file, len(data) + 1, tamano_minimo=8)[1]

    mal_magic = tmp_path / "mal_magic"
    mal_magic.write_bytes(b"XXXXpayload7777")
    assert "cabecera" in gd.es_grib_valido(mal_magic, tamano_minimo=8)[1]

    mal_trailer = tmp_path / "mal_trailer"
    mal_trailer.write_bytes(b"GRIBpayloadZZZZ")
    assert "trailer" in gd.es_grib_valido(mal_trailer, tamano_minimo=8)[1]

    corto = tmp_path / "corto"
    corto.write_bytes(b"GRIB")
    assert gd.es_grib_valido(corto, tamano_minimo=8)[0] is False


def test_descarga_usa_part_y_renombra_solo_si_es_valida(tmp_path, monkeypatch):
    data = _grib(b"grib2-completo")
    vistos = []

    def al_leer():
        vistos.append((sorted(f.name for f in tmp_path.iterdir()),
                       (tmp_path / "gfs.t06z.pgrb2.0p25.f000").exists()))

    fake = _FakeRequests([_FakeResponse(data, al_leer=al_leer)])
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)
    dst = dl.descargar_archivo("gfs.t06z.pgrb2.0p25.f000", "https://fake/f000")
    assert dst.read_bytes() == data
    assert not (tmp_path / "gfs.t06z.pgrb2.0p25.f000.part").exists()
    assert vistos == [(["gfs.t06z.pgrb2.0p25.f000.part"], False)]
    assert fake.calls_get == 1 and fake.calls_head == 1


def test_descarga_reintenta_tres_veces_y_falla_sin_renombrar(tmp_path, monkeypatch, esperas_reintento):
    # Truncado: el GET entrega menos bytes que el Content-Length declarado.
    fake = _FakeRequests([_FakeResponse(b"GRIBparcial", content_length=200)] * 5)
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)
    with pytest.raises(gd.GFSDescargaError, match="3 intentos"):
        dl.descargar_archivo("gfs.t06z.pgrb2.0p25.f000", "https://fake/f000")
    assert fake.calls_get == 3
    assert esperas_reintento == [10, 30]  # espera entre reintentos, no tras el último
    assert not (tmp_path / "gfs.t06z.pgrb2.0p25.f000").exists()
    assert not (tmp_path / "gfs.t06z.pgrb2.0p25.f000.part").exists()


def test_descarga_espera_entre_reintentos_y_no_espera_si_primero_va_bien(
        tmp_path, monkeypatch, esperas_reintento):
    data = _grib(b"bueno")
    fake = _FakeRequests([_FakeResponse(b"GRIBparcial", content_length=200),
                          _FakeResponse(b"GRIBparcial", content_length=200),
                          _FakeResponse(data)], content_length=len(data))
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)
    assert dl.descargar_archivo("gfs.t06z.pgrb2.0p25.f000", "https://fake/f000").read_bytes() == data
    assert esperas_reintento == [10, 30]

    esperas_reintento.clear()
    fake = _FakeRequests([_FakeResponse(data)])
    monkeypatch.setattr(gd, "requests", fake)
    dl.descargar_archivo("gfs.t06z.pgrb2.0p25.f003", "https://fake/f003")
    assert esperas_reintento == []


@pytest.mark.parametrize("cuerpo", [b"GRIBdatosZZZZ", b"XXXXdatos7777"])
def test_descarga_rechaza_grib_invalido(tmp_path, monkeypatch, cuerpo):
    fake = _FakeRequests([_FakeResponse(cuerpo)])
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)
    with pytest.raises(gd.GFSDescargaError):
        dl.descargar_archivo("gfs.t06z.pgrb2.0p25.f000", "https://fake/f000")
    assert not (tmp_path / "gfs.t06z.pgrb2.0p25.f000").exists()


def test_valida_archivos_existentes_y_redescarga_si_estan_corruptos(tmp_path, monkeypatch):
    data = _grib(b"bueno")
    nombre = "gfs.t06z.pgrb2.0p25.f000"
    bueno = tmp_path / nombre
    bueno.write_bytes(data)
    fake = _FakeRequests([_FakeResponse(data)], content_length=len(data))
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)

    assert dl.descargar_archivo(nombre, "https://fake/f000") == bueno
    assert fake.calls_get == 0  # existente válido: no se vuelve a descargar

    bueno.write_bytes(_grib(b"truncado")[:-1] + b"X")  # trailer inválido
    fake.calls_get = 0
    fake.content_length = len(data)
    assert dl.descargar_archivo(nombre, "https://fake/f000") == bueno
    assert fake.calls_get == 1
    assert bueno.read_bytes() == data


def test_descargar_ciclo_aborta_si_un_fhour_falla(tmp_path, monkeypatch):
    valido = _grib(b"f000")
    malo = _grib(b"f003")[:-1] + b"X"
    fake = _FakeRequests([_FakeResponse(valido), _FakeResponse(malo)])
    monkeypatch.setattr(gd, "requests", fake)
    dl = gd.GFSDownloader(str(tmp_path), reintentos=3, tamano_minimo=8)
    with pytest.raises(gd.GFSDescargaError, match="f003"):
        dl.descargar_ciclo("2026-12-16", "06", [0, 3], fuente="aws")
    assert (tmp_path / "gfs.t06z.pgrb2.0p25.f000").exists()
    assert not (tmp_path / "gfs.t06z.pgrb2.0p25.f003").exists()


# --------------------------------------------------------------------------
# 2. run_wps_diario.sh
# --------------------------------------------------------------------------
def _preparar_wps(tmp_path, ok_ungrib=True, ok_metgrid=True, sufijo_log=""):
    root = tmp_path
    (root / "scripts").mkdir()
    wps = root / "wps_sanjuan"
    (wps / "gfs_data" / "2026-12-16_06").mkdir(parents=True)
    (wps / "gfs_data" / "2026-12-16_06" / "dummy.grib").write_bytes(b"GRIB")
    shutil.copy(ROOT / "scripts" / "run_wps_diario.sh", root / "scripts" / "run_wps_diario.sh")
    shutil.copy(ROOT / "wps_sanjuan" / "namelist.wps.template", wps / "namelist.wps.template")
    for d in ("fake_wps", "fake_exes", "fake_geog"):
        (root / d).mkdir()

    def exe(nombre, cuerpo):
        f = wps / nombre
        f.write_text("#!/bin/bash\n" + cuerpo + "\n", encoding="utf-8")
        f.chmod(0o755)

    exe("geogrid.exe", f'echo "Successful completion of program geogrid.exe" > geogrid.log{sufijo_log}; '
        'touch geo_em.d01.nc')
    exe("link_grib.csh", "exit 0")
    exe("ungrib.exe", f'echo "Successful completion of program ungrib.exe" > ungrib.log{sufijo_log}'
        if ok_ungrib else f'echo "ERROR en ungrib" > ungrib.log{sufijo_log}; exit 1')
    exe("metgrid.exe", f'echo "Successful completion of program metgrid.exe" > metgrid.log{sufijo_log}; '
        'touch "met_em.d01.2026-12-16_06:00:00.nc"' if ok_metgrid
        else f'echo "ERROR en metgrid" > metgrid.log{sufijo_log}; exit 1')
    for tabla in ("GEOGRID.TBL", "METGRID.TBL", "Vtable"):
        (wps / tabla).write_text("", encoding="utf-8")

    # Salidas y logs viejos de otro ciclo (ambas variantes de nombre): deben borrarse.
    (wps / "met_em.d01.2020-01-01_00:00:00.nc").write_text("viejo", encoding="utf-8")
    for log in ("ungrib.log", "ungrib.log.0000", "metgrid.log", "metgrid.log.0000"):
        (wps / log).write_text("Successful completion (viejo)", encoding="utf-8")
    env = {**os.environ, "WRF_BASE": str(root / "fake_wps"), "WPS_DIR": str(root / "fake_wps"),
           "WRF_EJECUTABLES": str(root / "fake_exes"), "GEOG_DATA_PATH": str(root / "fake_geog")}
    return root, wps, env


@pytest.mark.parametrize("sufijo_log", ["", ".0000"])
def test_run_wps_borra_met_em_viejos_y_exige_completion(tmp_path, sufijo_log):
    root, wps, env = _preparar_wps(tmp_path, sufijo_log=sufijo_log)
    r = subprocess.run(["bash", str(root / "scripts" / "run_wps_diario.sh"), "2026-12-16", "06", "3"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WPS DIARIO COMPLETADO" in r.stdout
    assert sorted(f.name for f in wps.glob("met_em.d01.*.nc")) == ["met_em.d01.2026-12-16_06:00:00.nc"]
    assert "Successful completion" in (wps / f"ungrib.log{sufijo_log}").read_text(encoding="utf-8")
    assert "Successful completion" in (wps / f"metgrid.log{sufijo_log}").read_text(encoding="utf-8")
    for log in ("ungrib.log", "ungrib.log.0000", "metgrid.log", "metgrid.log.0000"):
        if log != f"ungrib.log{sufijo_log}" and log != f"metgrid.log{sufijo_log}":
            assert not (wps / log).exists()  # logs viejos de la otra variante también se limpian


@pytest.mark.parametrize("sufijo_log", ["", ".0000"])
@pytest.mark.parametrize("ok_ungrib, ok_metgrid, etiqueta", [
    (False, True, "ungrib"),
    (True, False, "metgrid"),
])
def test_run_wps_falla_si_ungrib_o_metgrid_no_informan_completion(
        tmp_path, ok_ungrib, ok_metgrid, etiqueta, sufijo_log):
    root, wps, env = _preparar_wps(tmp_path, ok_ungrib=ok_ungrib,
                                   ok_metgrid=ok_metgrid, sufijo_log=sufijo_log)
    r = subprocess.run(["bash", str(root / "scripts" / "run_wps_diario.sh"), "2026-12-16", "06", "3"],
                       env=env, capture_output=True, text=True)
    assert r.returncode != 0
    assert "WPS DIARIO COMPLETADO" not in r.stdout
    assert etiqueta in r.stdout
    assert not list(wps.glob("met_em.d01.*.nc"))


# --------------------------------------------------------------------------
# NetCDF sintéticos (geo_em / met_em)
# --------------------------------------------------------------------------
def _crear_geoem(path, dx=4000.0, dy=4000.0, nx=130, ny=140, map_proj=1,
                 truelat1=-31.5375, truelat2=-31.5375, stand_lon=-68.5364,
                 cen_lat=-31.5375, cen_lon=-68.5364):
    with netCDF4.Dataset(str(path), "w") as ds:
        ds.createDimension("west_east", nx - 1)
        ds.createDimension("south_north", ny - 1)
        ds.createDimension("west_east_stag", nx)
        ds.createDimension("south_north_stag", ny)
        for k, v in (("DX", dx), ("DY", dy), ("MAP_PROJ", map_proj),
                     ("WEST-EAST_GRID_DIMENSION", nx), ("SOUTH-NORTH_GRID_DIMENSION", ny),
                     ("TRUELAT1", truelat1), ("TRUELAT2", truelat2), ("STAND_LON", stand_lon),
                     ("CEN_LAT", cen_lat), ("CEN_LON", cen_lon)):
            ds.setncattr(k, v)


def _crear_metem(path, stamp, nx=130, ny=140, dx=4000.0, dy=4000.0, time_len=1):
    with netCDF4.Dataset(str(path), "w") as ds:
        ds.createDimension("Time", time_len)
        ds.createDimension("DateStrLen", 19)
        ds.createDimension("west_east", nx - 1)
        ds.createDimension("south_north", ny - 1)
        ds.createDimension("west_east_stag", nx)
        ds.createDimension("south_north_stag", ny)
        v = ds.createVariable("Times", "S1", ("Time", "DateStrLen"))
        filas = [[c.encode("ascii") for c in stamp] for _ in range(time_len)]
        v[:] = np.array(filas, dtype="S1")
        ds.setncattr("DX", dx)
        ds.setncattr("DY", dy)


def _nombre_metem(ts):
    return f"met_em.d01.{ts:%Y-%m-%d_%H:%M:%S}.nc"


# --------------------------------------------------------------------------
# 3. Validación de met_em antes de propagar / purgar GFS
# --------------------------------------------------------------------------
def test_validar_metem_fecha_y_dimensiones(tmp_path):
    ts = datetime(2026, 12, 16, 6)
    ok = tmp_path / "ok.nc"
    _crear_metem(ok, "2026-12-16_06:00:00")
    assert p.validar_metem(ok, ts, TEMPLATE) == (True, "OK")
    assert "fecha" in p.validar_metem(ok, datetime(2026, 12, 16, 9), TEMPLATE)[1]

    mal_dim = tmp_path / "dim.nc"
    _crear_metem(mal_dim, "2026-12-16_06:00:00", nx=100)
    assert "dimensión" in p.validar_metem(mal_dim, ts, TEMPLATE)[1]

    mal_dx = tmp_path / "dx.nc"
    _crear_metem(mal_dx, "2026-12-16_06:00:00", dx=15000.0)
    assert "DX" in p.validar_metem(mal_dx, ts, TEMPLATE)[1]


def test_propagar_metem_falla_antes_de_copiar_y_sin_purgar_gfs(tmp_path, monkeypatch):
    wps = tmp_path / "wps"
    run = tmp_path / "run"
    gfs = wps / "gfs_data" / "2026-12-16_06"
    for d in (wps, run, gfs):
        d.mkdir(parents=True)
    (gfs / "gfs.t06z.pgrb2.0p25.f000").write_bytes(b"GRIB")
    monkeypatch.setattr(p, "WPS_DIR", wps)
    monkeypatch.setattr(p, "RUN_DIR", run)
    monkeypatch.setattr(p, "KEEP_GFS", False)

    t0 = datetime(2026, 12, 16, 6)
    _crear_metem(wps / _nombre_metem(t0), f"{t0:%Y-%m-%d_%H:%M:%S}")
    # El segundo met_em tiene dimensiones de otro dominio (no válido).
    t1 = t0 + timedelta(hours=3)
    _crear_metem(wps / _nombre_metem(t1), f"{t1:%Y-%m-%d_%H:%M:%S}", nx=100)

    with pytest.raises(p.MetemError, match="dimensión"):
        p.propagar_metem("2026-12-16", "06", 3, template=TEMPLATE, wps_dir=wps, run_dir=run)
    assert list(run.iterdir()) == []  # ninguno propagado
    assert (gfs / "gfs.t06z.pgrb2.0p25.f000").exists()  # GFS intacto


def test_propagar_metem_copia_todos_cuando_son_validos(tmp_path):
    wps = tmp_path / "wps"
    run = tmp_path / "run"
    wps.mkdir()
    for k in range(2):
        ts = datetime(2026, 12, 16, 6) + timedelta(hours=3 * k)
        _crear_metem(wps / _nombre_metem(ts), f"{ts:%Y-%m-%d_%H:%M:%S}")
    assert p.propagar_metem("2026-12-16", "06", 3, template=TEMPLATE, wps_dir=wps, run_dir=run) == 2
    assert len(list(run.glob("met_em.d01.*.nc"))) == 2


# --------------------------------------------------------------------------
# 4. geo_em.d01.nc vs namelist.wps.template
# --------------------------------------------------------------------------
def test_verificar_geoem_detecta_dx_dimensiones_y_proyeccion(tmp_path):
    geo = tmp_path / "geo_em.d01.nc"
    _crear_geoem(geo)
    assert p.verificar_geoem(geo, TEMPLATE) == (True, "OK")

    for kwargs, clave in [({"dx": 15000.0}, "DX"),
                          ({"map_proj": 2}, "MAP_PROJ"),
                          ({"nx": 100}, "WEST-EAST_GRID_DIMENSION"),
                          ({"truelat1": -30.0}, "TRUELAT1")]:
        _crear_geoem(geo, **kwargs)
        ok, motivo = p.verificar_geoem(geo, TEMPLATE)
        assert not ok and clave in motivo


def test_asegurar_geoem_solo_verifica_y_respalda_sin_ejecutar_geogrid(tmp_path):
    """asegurar_geoem no ejecuta geogrid: solo verifica y respalda si no coincide."""
    geo = tmp_path / "geo_em.d01.nc"
    _crear_geoem(geo, dx=15000.0, map_proj=2)
    assert p.asegurar_geoem(tmp_path, TEMPLATE) is None  # sin geogrid.exe en el directorio
    assert not (tmp_path / "geogrid.exe").exists()
    assert not geo.exists()  # respaldado, no regenerado aquí
    respaldos = list(tmp_path.glob("geo_em.d01.nc.*.bak"))
    assert len(respaldos) == 1
    with netCDF4.Dataset(str(respaldos[0])) as ds:
        assert ds.DX == 15000.0 and ds.MAP_PROJ == 2

    _crear_geoem(geo)  # regenerado por run_wps_diario.sh
    assert p.asegurar_geoem(tmp_path, TEMPLATE) == geo
    assert len(list(tmp_path.glob("geo_em.d01.nc.*.bak"))) == 1  # no hay nuevo respaldo
    assert p.confirmar_geoem(tmp_path, TEMPLATE) == geo


def test_confirmar_geoem_falla_si_falta_o_sigue_invalido_tras_wps(tmp_path):
    with pytest.raises(p.GeoEmError, match="no existe"):
        p.confirmar_geoem(tmp_path, TEMPLATE)
    _crear_geoem(tmp_path / "geo_em.d01.nc", dx=15000.0)
    with pytest.raises(p.GeoEmError, match="DX"):
        p.confirmar_geoem(tmp_path, TEMPLATE)


@pytest.mark.parametrize("sufijo_log", ["", ".0000"])
def test_wps_limpio_sin_geogrid_previo_regenera_y_verifica_geoem(tmp_path, sufijo_log):
    """wps_sanjuan limpio (sin geo_em ni enlace a geogrid.exe): lo regenera el script."""
    root = tmp_path
    (root / "scripts").mkdir()
    wps = root / "wps_sanjuan"
    (wps / "gfs_data" / "2026-12-16_06").mkdir(parents=True)
    (wps / "gfs_data" / "2026-12-16_06" / "dummy.grib").write_bytes(b"GRIB")
    shutil.copy(ROOT / "scripts" / "run_wps_diario.sh", root / "scripts" / "run_wps_diario.sh")
    shutil.copy(ROOT / "wps_sanjuan" / "namelist.wps.template", wps / "namelist.wps.template")

    fake_wps, fake_exes, fake_geog = (root / d for d in ("fake_wps", "fake_exes", "fake_geog"))
    for d in (fake_wps, fake_exes, fake_geog):
        d.mkdir()
    (fake_exes / "env.bash").write_text("", encoding="utf-8")
    _crear_geoem(fake_wps / "geo_em.d01.nc")

    def exe(nombre, cuerpo):
        f = fake_wps / nombre
        f.write_text("#!/bin/bash\n" + cuerpo + "\n", encoding="utf-8")
        f.chmod(0o755)

    exe("geogrid.exe", f'cp "{fake_wps / "geo_em.d01.nc"}" geo_em.d01.nc; '
        f'echo "Successful completion of program geogrid.exe" > geogrid.log{sufijo_log}')
    exe("link_grib.csh", "exit 0")
    exe("ungrib.exe", f'echo "Successful completion of program ungrib.exe" > ungrib.log{sufijo_log}')
    exe("metgrid.exe", f'echo "Successful completion of program metgrid.exe" > metgrid.log{sufijo_log}; '
        'touch "met_em.d01.2026-12-16_06:00:00.nc"')

    # Antes de WPS: no hay geogrid.exe ni geo_em; Python solo verifica/respalda.
    assert p.asegurar_geoem(wps, TEMPLATE) is None
    assert not (wps / "geogrid.exe").exists()
    assert not (wps / "geo_em.d01.nc").exists()

    env = {**os.environ, "WRF_BASE": str(fake_wps), "WPS_DIR": str(fake_wps),
           "WRF_EJECUTABLES": str(fake_exes), "GEOG_DATA_PATH": str(fake_geog)}
    r = subprocess.run(["bash", str(root / "scripts" / "run_wps_diario.sh"), "2026-12-16", "06", "3"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    # El script creó los enlaces y ejecutó geogrid; tras WPS se verifica de nuevo.
    assert (wps / "geogrid.exe").is_symlink()
    assert "Successful completion" in (wps / f"geogrid.log{sufijo_log}").read_text(encoding="utf-8")
    assert p.confirmar_geoem(wps, TEMPLATE) == wps / "geo_em.d01.nc"
    assert p.verificar_geoem(wps / "geo_em.d01.nc", TEMPLATE) == (True, "OK")


# --------------------------------------------------------------------------
# 5. Espacio libre antes de GFS y retención configurable
# --------------------------------------------------------------------------
def test_verificar_espacio_libre_usa_preflight_config(tmp_path, monkeypatch):
    cfg = tmp_path / "preflight_config.json"
    cfg.write_text(json.dumps({"recursos": {"espacio_min_gb": 20.0}}), encoding="utf-8")
    Uso = namedtuple("Uso", "total used free")

    monkeypatch.setattr(p.shutil, "disk_usage", lambda _: Uso(100, 90, 10 * 1024 ** 3))
    ok, libre, minimo = p.verificar_espacio_libre(cfg, ruta=tmp_path)
    assert (ok, libre, minimo) == (False, 10.0, 20.0)

    monkeypatch.setattr(p.shutil, "disk_usage", lambda _: Uso(100, 60, 40 * 1024 ** 3))
    assert p.verificar_espacio_libre(cfg, ruta=tmp_path)[0] is True


def _args_pipeline(tmp_path, **overrides):
    base = argparse.Namespace(
        fecha="2026-12-16", ciclo="06", asim_hours=12, horizon_h=None, run_hours=None,
        dia_objetivo="2026-12-17", holdout=False, dry_run=False, force=False,
        continue_sin_obs=False, skip_wrf=False, skip_products=False,
        wps_timeout=7200, wrf_timeout=14400, reintentos=5,
    )
    for k, v in overrides.items():
        setattr(base, k, v)
    return base


def _stub_obs_y_rutas(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "OUT_BASE", tmp_path / "outputs")
    monkeypatch.setattr(p, "WPS_DIR", tmp_path / "wps")
    monkeypatch.setattr(p, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(p, "obtener_obs_ventana", lambda *a, **kw: tmp_path / "obs.csv")
    monkeypatch.setattr(p, "cobertura_obs", lambda *a, **kw: {
        "dia": 100, "ventana": 100, "estaciones": 5, "ventana_asim": 100, "estaciones_asim": 5,
        "por_estacion_asim": {}})
    monkeypatch.setattr(p, "seleccionar_estaciones", lambda *a, **kw: ({"A"}, {}, 72))
    monkeypatch.setattr(p, "generar_dataframe_validado",
                        lambda *a, **kw: pd.DataFrame({"estacion": ["A"], "fecha": ["2026-12-16"],
                                                       "hora": ["12:00"], "temp_c": [20.0]}))
    monkeypatch.setattr(p, "generar_obs_flat", lambda *a, **kw: [])
    monkeypatch.setattr(p, "generar_obsdomain", lambda *a, **kw: (tmp_path / "OBS_DOMAIN101", 10))


def test_pipeline_orden_obs_gfs_retencion_espacio(tmp_path, monkeypatch):
    """Retención: tras confirmar obs y GFS, antes de verificar_espacio_libre."""
    _stub_obs_y_rutas(tmp_path, monkeypatch)
    orden = []
    monkeypatch.setattr(p, "verificar_gfs_completo", lambda *a, **kw: (
        orden.append("gfs") or {"completo": True, "faltantes": [], "fuente": "aws", "fhoras": [0, 3]}))
    monkeypatch.setattr(p, "aplicar_retencion", lambda **kw: (
        orden.append("retencion") or {"wrfout": 0, "met_em": 0, "gfs_viejo": 0}))
    monkeypatch.setattr(p, "verificar_espacio_libre", lambda *a, **kw: (
        orden.append("espacio") or (False, 5.0, 40.0)))
    monkeypatch.setattr(p, "descargar_gfs", lambda *a, **kw: orden.append("descarga"))

    assert p._pipeline(_args_pipeline(tmp_path)) == 3
    assert orden == ["gfs", "retencion", "espacio"]
    estado = json.loads((tmp_path / "outputs" / "2026-12-16_06z" / "estado.json").read_text(encoding="utf-8"))
    assert estado["estado"] == "SIN_ESPACIO"


def test_pipeline_no_aplica_retencion_si_falta_gfs(tmp_path, monkeypatch):
    _stub_obs_y_rutas(tmp_path, monkeypatch)
    monkeypatch.setattr(p, "verificar_gfs_completo", lambda *a, **kw: {
        "completo": False, "faltantes": [6], "fuente": "aws", "fhoras": [0, 3, 6]})
    monkeypatch.setattr(p, "aplicar_retencion", lambda **kw: pytest.fail("No debe borrar sin GFS"))
    monkeypatch.setattr(p, "verificar_espacio_libre", lambda *a, **kw: pytest.fail("No debe chequear espacio"))
    assert p._pipeline(_args_pipeline(tmp_path)) == 3
    estado = json.loads((tmp_path / "outputs" / "2026-12-16_06z" / "estado.json").read_text(encoding="utf-8"))
    assert estado["estado"] == "SIN_GFS"


def test_config_espacio_min_gb_40():
    cfg = json.loads((ROOT / "config" / "preflight_config.json").read_text(encoding="utf-8"))
    assert cfg["recursos"]["espacio_min_gb"] == 40.0
    assert cfg["retencion"]["wrfout_horas"] == 72
    assert cfg["retencion"]["gfs_dias"] == 3


def _crear_archivo(path, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_retencion_exige_mtime_y_fecha_del_nombre_viejos(tmp_path):
    cfg = tmp_path / "preflight_config.json"
    cfg.write_text(json.dumps({"retencion": {"wrfout_horas": 72, "met_em_dias": 7, "gfs_dias": 3}}),
                   encoding="utf-8")
    run_dir, wps_dir = tmp_path / "run", tmp_path / "wps"
    ahora = datetime(2026, 12, 23, 12)
    viejo = (ahora - timedelta(days=10)).timestamp()
    reciente = (ahora - timedelta(hours=1)).timestamp()
    kw = dict(config_path=cfg, ahora=ahora, run_dir=run_dir, wps_dir=wps_dir,
              out_base=tmp_path / "outputs", keep_gfs=True)

    archivos = [
        # Ambos viejos → se borra
        (run_dir / "wrfout_d01_2026-12-01_06:00:00", viejo, True),
        # mtime viejo pero nombre reciente (recopiado) → conservar
        (run_dir / "wrfout_d01_2026-12-23_06:00:00", viejo, False),
        # nombre viejo pero mtime reciente (touch) → conservar
        (run_dir / "wrfout_d01_2026-12-01_09:00:00", reciente, False),
        # nombre sin fecha parseable → conservar
        (run_dir / "wrfout_d01_sin_fecha", viejo, False),
        (wps_dir / "met_em.d01.2026-01-01_00:00:00.nc", viejo, True),
        (wps_dir / "met_em.d01.2026-12-23_12:00:00.nc", reciente, False),
        (wps_dir / "met_em.d01.2026-01-01_00:00:00.nc.bak", viejo, False),
        # Copias de met_em en RUN_DIR (no symlinks) también entran en la retención.
        (run_dir / "met_em.d01.2026-01-01_00:00:00.nc", viejo, True),
        (run_dir / "met_em.d01.2026-12-23_12:00:00.nc", reciente, False),
    ]
    for path, mtime, _ in archivos:
        _crear_archivo(path, mtime)
    assert p.aplicar_retencion(**kw) == {"wrfout": 1, "met_em": 2, "gfs_viejo": 0}
    for path, _, debe_borrarse in archivos:
        assert path.exists() is (not debe_borrarse), path


def test_retencion_protege_csv_informes_mapas_corrida_y_rutas_fuera(tmp_path):
    cfg = tmp_path / "preflight_config.json"
    cfg.write_text(json.dumps({"retencion": {"wrfout_horas": 72, "met_em_dias": 7, "gfs_dias": 3}}),
                   encoding="utf-8")
    run_dir = tmp_path / "run"
    wps_dir = tmp_path / "wps"
    caso = tmp_path / "outputs" / "2026-12-16_06z"
    referencia = tmp_path / "outputs" / "2026-12-16" / "corrida_06z" / "nudged"
    fuera = tmp_path / "afuera"
    ahora = datetime(2026, 12, 23, 12)
    viejo = (ahora - timedelta(days=10)).timestamp()

    archivos = [
        (run_dir / "wrfout_d01_2026-12-01_06:00:00", viejo, True),
        (caso / "nudged" / "wrfout_d01_2026-12-01_06:00:00", viejo, True),
        # corrida_* excluida explícitamente
        (referencia / "wrfout_d01_2026-12-01_06:00:00", viejo, False),
        (caso / "valores.csv", viejo, False),
        (caso / "informe.md", viejo, False),
        (caso / "productos" / "mapa.png", viejo, False),
    ]
    for path, mtime, _ in archivos:
        _crear_archivo(path, mtime)
    # symlink que apunta fuera del proyecto: nunca borrar el destino
    destino_fuera = fuera / "wrfout_d01_2026-12-01_12:00:00"
    _crear_archivo(destino_fuera, viejo)
    (run_dir / "wrfout_d01_2026-12-01_12:00:00").symlink_to(destino_fuera)
    destino_fuera_met = fuera / "met_em.d01.2026-01-01_00:00:00.nc"
    _crear_archivo(destino_fuera_met, viejo)
    (run_dir / "met_em.d01.2026-01-01_00:00:00.nc").symlink_to(destino_fuera_met)

    kw = dict(config_path=cfg, ahora=ahora, run_dir=run_dir, wps_dir=wps_dir,
              out_base=tmp_path / "outputs", keep_gfs=True)
    seco = p.aplicar_retencion(dry_run=True, **kw)
    assert seco == {"wrfout": 2, "met_em": 0, "gfs_viejo": 0}
    assert all(path.exists() for path, _, _ in archivos)  # --dry-run no borra nada
    assert destino_fuera.exists() and destino_fuera_met.exists()

    real = p.aplicar_retencion(**kw)
    assert real == seco
    for path, _, debe_borrarse in archivos:
        assert path.exists() is (not debe_borrarse), path
    # Los symlinks se omitieron, los archivos externos siguen intactos.
    assert destino_fuera.exists() and destino_fuera_met.exists()


def test_retencion_gfs_viejo_salvo_keep_gfs(tmp_path):
    cfg = tmp_path / "preflight_config.json"
    cfg.write_text(json.dumps({"retencion": {"gfs_dias": 3}}), encoding="utf-8")
    wps_dir = tmp_path / "wps"
    ahora = datetime(2026, 12, 23, 12)
    viejo = (ahora - timedelta(days=5)).timestamp()
    reciente = (ahora - timedelta(hours=2)).timestamp()
    viejo_dir = wps_dir / "gfs_data" / "2026-12-10_06"
    reciente_dir = wps_dir / "gfs_data" / "2026-12-23_06"
    for d, mtime in ((viejo_dir, viejo), (reciente_dir, reciente)):
        d.mkdir(parents=True)
        os.utime(d, (mtime, mtime))
    kw = dict(config_path=cfg, ahora=ahora, run_dir=tmp_path / "run", wps_dir=wps_dir,
              out_base=tmp_path / "outputs")

    assert p.aplicar_retencion(dry_run=True, keep_gfs=False, **kw) == {
        "wrfout": 0, "met_em": 0, "gfs_viejo": 1}
    assert viejo_dir.exists()
    assert p.aplicar_retencion(keep_gfs=True, **kw) == {"wrfout": 0, "met_em": 0, "gfs_viejo": 0}
    assert viejo_dir.exists()
    assert p.aplicar_retencion(keep_gfs=False, **kw) == {"wrfout": 0, "met_em": 0, "gfs_viejo": 1}
    assert not viejo_dir.exists() and reciente_dir.exists()


def test_limpiar_intermedios_wps_borra_file_y_gribfile_sin_tocar_destino(tmp_path):
    wps = tmp_path / "wps"
    gfs = wps / "gfs_data" / "2026-12-16_06" / "gfs.t06z.pgrb2.0p25.f000"
    _crear_archivo(gfs, 0)
    _crear_archivo(wps / "FILE:2026-12-16_06", 0)
    _crear_archivo(wps / "FILE:2026-12-16_09", 0)
    (wps / "GRIBFILE.AAA").symlink_to(gfs)
    _crear_archivo(wps / "geo_em.d01.nc", 0)
    _crear_archivo(wps / "namelist.wps", 0)

    assert p.limpiar_intermedios_wps(wps, dry_run=True) == 0
    assert (wps / "FILE:2026-12-16_06").exists() and (wps / "GRIBFILE.AAA").exists()
    assert p.limpiar_intermedios_wps(wps) == 3
    assert not (wps / "FILE:2026-12-16_06").exists()
    assert not (wps / "FILE:2026-12-16_09").exists()
    assert not (wps / "GRIBFILE.AAA").exists()
    assert gfs.exists()  # el symlink no arrastra el GFS
    assert (wps / "geo_em.d01.nc").exists() and (wps / "namelist.wps").exists()


def test_pipeline_limpia_intermedios_solo_tras_validar_met_em(tmp_path, monkeypatch):
    """Si algún met_em falla, no se limpian FILE:* / GRIBFILE.* ni se purga el GFS."""
    _stub_obs_y_rutas(tmp_path, monkeypatch)
    wps, run = tmp_path / "wps", tmp_path / "run"
    monkeypatch.setattr(p, "WPS_DIR", wps)
    monkeypatch.setattr(p, "RUN_DIR", run)
    monkeypatch.setattr(p, "aplicar_retencion", lambda **kw: {"wrfout": 0, "met_em": 0, "gfs_viejo": 0})
    monkeypatch.setattr(p, "verificar_gfs_completo", lambda *a, **kw: {
        "completo": True, "faltantes": [], "fuente": "aws", "fhoras": [0, 3]})
    monkeypatch.setattr(p, "verificar_espacio_libre", lambda *a, **kw: (True, 100.0, 40.0))
    monkeypatch.setattr(p, "descargar_gfs", lambda *a, **kw: 2)
    monkeypatch.setattr(p, "asegurar_geoem", lambda *a, **kw: wps / "geo_em.d01.nc")
    monkeypatch.setattr(p, "confirmar_geoem", lambda *a, **kw: wps / "geo_em.d01.nc")
    monkeypatch.setattr(p, "ejecutar_wps", lambda *a, **kw: (True, "log"))
    def fallar_metem(*a, **kw):
        raise p.MetemError("met_em inválido: no limpiar")

    monkeypatch.setattr(p, "propagar_metem", fallar_metem)

    _crear_archivo(wps / "FILE:2026-12-16_06", 0)
    _crear_archivo(wps / "gfs_data" / "2026-12-16_06" / "gfs.t06z.pgrb2.0p25.f000", 0)
    assert p._pipeline(_args_pipeline(tmp_path)) == 1
    assert (wps / "FILE:2026-12-16_06").exists()
    assert (wps / "gfs_data" / "2026-12-16_06").exists()
    estado = json.loads((tmp_path / "outputs" / "2026-12-16_06z" / "estado.json").read_text(encoding="utf-8"))
    assert estado["estado"] == "FALLIDO"


def test_pipeline_limpia_intermedios_tras_validar_met_em(tmp_path, monkeypatch):
    """Con met_em válidos se borran FILE:*, GRIBFILE.* y el GFS del ciclo."""
    _stub_obs_y_rutas(tmp_path, monkeypatch)
    wps = tmp_path / "wps"
    monkeypatch.setattr(p, "WPS_DIR", wps)
    monkeypatch.setattr(p, "KEEP_GFS", False)
    monkeypatch.setattr(p, "aplicar_retencion", lambda **kw: {"wrfout": 0, "met_em": 0, "gfs_viejo": 0})
    monkeypatch.setattr(p, "verificar_gfs_completo", lambda *a, **kw: {
        "completo": True, "faltantes": [], "fuente": "aws", "fhoras": [0, 3]})
    monkeypatch.setattr(p, "verificar_espacio_libre", lambda *a, **kw: (True, 100.0, 40.0))
    monkeypatch.setattr(p, "descargar_gfs", lambda *a, **kw: 16)
    monkeypatch.setattr(p, "asegurar_geoem", lambda *a, **kw: wps / "geo_em.d01.nc")
    monkeypatch.setattr(p, "confirmar_geoem", lambda *a, **kw: wps / "geo_em.d01.nc")
    monkeypatch.setattr(p, "ejecutar_wps", lambda *a, **kw: (True, "log"))
    monkeypatch.setattr(p, "propagar_metem", lambda *a, **kw: 16)

    class _AltoTrasLimpieza(Exception):
        pass

    # Se detiene apenas empieza la etapa posterior a la limpieza, sin WRF.
    monkeypatch.setattr(p, "check_run_dir", lambda *a, **kw: (_ for _ in ()).throw(_AltoTrasLimpieza()))

    gfs = wps / "gfs_data" / "2026-12-16_06" / "gfs.t06z.pgrb2.0p25.f000"
    _crear_archivo(gfs, 0)
    _crear_archivo(wps / "FILE:2026-12-16_06", 0)
    (wps / "GRIBFILE.AAA").symlink_to(gfs)

    with pytest.raises(_AltoTrasLimpieza):
        p._pipeline(_args_pipeline(tmp_path))
    assert not (wps / "FILE:2026-12-16_06").exists()
    assert not (wps / "GRIBFILE.AAA").exists()
    assert not (wps / "gfs_data" / "2026-12-16_06").exists()


def test_pipeline_verifica_geoem_antes_y_despues_de_wps(tmp_path, monkeypatch):
    """asegurar_geoem (solo verifica/respalda) → WPS regenera → confirmar_geoem."""
    _stub_obs_y_rutas(tmp_path, monkeypatch)
    orden = []
    monkeypatch.setattr(p, "verificar_gfs_completo", lambda *a, **kw: {
        "completo": True, "faltantes": [], "fuente": "aws", "fhoras": [0, 3]})
    monkeypatch.setattr(p, "aplicar_retencion", lambda **kw: {"wrfout": 0, "met_em": 0, "gfs_viejo": 0})
    monkeypatch.setattr(p, "verificar_espacio_libre", lambda *a, **kw: (True, 100.0, 40.0))
    monkeypatch.setattr(p, "descargar_gfs", lambda *a, **kw: 16)
    monkeypatch.setattr(p, "asegurar_geoem", lambda *a, **kw: orden.append("asegurar"))
    monkeypatch.setattr(p, "ejecutar_wps", lambda *a, **kw: (orden.append("wps") or (True, "log")))
    monkeypatch.setattr(p, "propagar_metem", lambda *a, **kw: (orden.append("propagar") or 16))
    monkeypatch.setattr(p, "check_run_dir", lambda *a, **kw: (_ for _ in ()).throw(_Alto()))

    class _Alto(Exception):
        pass

    monkeypatch.setattr(p, "confirmar_geoem", lambda *a, **kw: orden.append("confirmar"))
    with pytest.raises(_Alto):
        p._pipeline(_args_pipeline(tmp_path))
    assert orden == ["asegurar", "wps", "confirmar", "propagar"]

    # Si tras WPS geo_em sigue inválido, se aborta sin propagar met_em.
    orden.clear()
    monkeypatch.setattr(p, "confirmar_geoem", lambda *a, **kw: (
        orden.append("confirmar") or (_ for _ in ()).throw(p.GeoEmError("DX != 4000"))))
    assert p._pipeline(_args_pipeline(tmp_path)) == 1
    assert orden == ["asegurar", "wps", "confirmar"]
    estado = json.loads((tmp_path / "outputs" / "2026-12-16_06z" / "estado.json").read_text(encoding="utf-8"))
    assert estado["estado"] == "FALLIDO" and "DX" in estado["detalle"]
