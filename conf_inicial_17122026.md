# Configuración inicial del proyecto (prueba 17/12/2026)

Instantánea de la configuración del proyecto `wrf-modular-diario` usada para la prueba del pronóstico del **17/12/2026** (corrida `2026-12-16_12z`). Se documenta la configuración completa desde WRF hacia afuera. No se incluyen secretos (`.env` contiene credenciales; aquí se redactan).

- Repositorio: `wrf-modular-diario-V-` (master)
- Snapshot: 2026-12-17
- Corrida de referencia: `outputs/2026-12-16_12z` (estado `EJECUTADO`, nudging `OK`)

---

## 1. WRF — `namelist.input` (base)

Archivo base: `namelist.input`. En cada corrida `scripts/pipeline_diario.py` (`preparar_namelist`) reescribe `start/end/run_hours`, `obs_nudge_opt` y `fdda_end`; los coeficientes `obs_coef_*`/`obs_twindo` se toman de este base salvo override por CLI.

```ini
&time_control
 run_days                            = 0,
 run_hours                           = 36,
 run_minutes                         = 0,
 run_seconds                         = 0,
 start_year                          = 2026,
 start_month                         = 07,
 start_day                           = 05,
 start_hour                          = 12,
 end_year                            = 2026,
 end_month                           = 07,
 end_day                             = 06,
 end_hour                            = 00,
 interval_seconds                    = 10800
 input_from_file                     = .true.,
 history_interval                    = 60,
 frames_per_outfile                  = 1,
 restart                             = .false.,
 restart_interval                    = 7200,
 io_form_history                     = 2
 io_form_restart                     = 2
 io_form_input                       = 2
 io_form_boundary                    = 2
 auxinput11_interval_m               = 30,
 auxinput11_inname                   = "OBS_DOMAIN101",
 /

 &domains
 time_step                           = 90,
 time_step_fract_num                 = 0,
 time_step_fract_den                 = 1,
 use_adaptive_time_step              = .true.,
 step_to_output_time                 = .true.,
 target_cfl                          = 0.8,
 target_hcfl                         = 1.0,
 max_step_increase_pct               = 5,
 starting_time_step                  = 90,
 max_time_step                       = 120,
 min_time_step                       = 5,
 max_dom                             = 1,
 e_we                                = 130,
 e_sn                                = 140,
 e_vert                              = 35,
 dzstretch_s                         = 1.5
 p_top_requested                     = 5000,
 num_metgrid_levels                  = 34,
 num_metgrid_soil_levels             = 4,
 dx                                  = 4000,
 dy                                  = 4000,
 grid_id                             = 1,
 parent_id                           = 0,
 i_parent_start                      = 1,
 j_parent_start                      = 1,
 parent_grid_ratio                   = 1,
 parent_time_step_ratio              = 1,
 feedback                            = 1,
 smooth_option                       = 0
 /

 &physics
 physics_suite                       = 'CONUS'
 mp_physics                          = -1,
 cu_physics                          = -1,
 ra_lw_physics                       = -1,
 ra_sw_physics                       = -1,
 bl_pbl_physics                      = -1,
 sf_sfclay_physics                   = -1,
 sf_surface_physics                  = -1,
 radt                                = 15,
 bldt                                = 0,
 cudt                                = 0,
 icloud                              = 1,
 num_land_cat                        = 21,
 sf_urban_physics                    = 0,
 fractional_seaice                   = 1,
 /

 &fdda
 grid_fdda                           = 0,
 obs_nudge_opt                       = 1,
 obs_nudge_wind                      = 1,
 obs_nudge_temp                      = 1,
 obs_nudge_mois                      = 1,
 obs_no_pbl_nudge_uv                 = 0,
 obs_no_pbl_nudge_t                  = 0,
 obs_no_pbl_nudge_q                  = 0,
  obs_coef_wind                       = 0.0002,
  obs_coef_temp                       = 0.0002,
  obs_coef_mois                       = 0.0002,
 obs_rinxy                           = 50.0,
 obs_sfcfacr                         = 2.0,
 obs_twindo                          = 1.0,
 obs_sfcfact                         = 1.0,
 obs_ionf                            = 1,
 obs_npfi                            = 30,
 obs_ipf_in4dob                      = .true.,
 max_obs                             = 10000,
 obs_prt_max                         = 100,
  fdda_end                            = 720,
  gfdda_inname                        = "wrffdda_d<domain>",
 gfdda_interval_m                    = 360,
 gfdda_end_h                         = 12,
 io_form_gfdda                       = 2,
 fgdt                                = 0,
 /

 &dynamics
 hybrid_opt                          = 2,
 w_damping                           = 0,
 diff_opt                            = 2,
 km_opt                              = 4,
 diff_6th_opt                        = 2,
 diff_6th_factor                     = 0.5,
 base_temp                           = 290.
 damp_opt                            = 3,
 zdamp                               = 5000.,
 dampcoef                            = 0.2,
 khdif                               = 0,
 kvdif                               = 0,
 non_hydrostatic                     = .true.,
 moist_adv_opt                       = 1,
 scalar_adv_opt                      = 1,
 gwd_opt                             = 1,
 /

 &bdy_control
 spec_bdy_width                      = 5,
 specified                           = .true.
 /

 &grib2
 /

 &namelist_quilt
 nio_tasks_per_group = 0,
 nio_groups = 1,
 /
```

### Claves de la configuración WRF
- **Dominio**: 1 dominio, 130×140 puntos, 35 niveles, 4 km (`dx=dy=4000`), tope 50 hPa, suelo 4 niveles, 34 niveles metgrid, centrado en San Juan.
- **Paso de tiempo**: 90 s, adaptativo (CFL 0.8, máx 120 s, mín 5 s).
- **Física**: suite `CONUS` (los `*_physics = -1` los resuelve el suite); `num_land_cat=21`.
- **Asimilación (obs nudging)**: `obs_nudge_opt=1` (viento/T/HR), coeficientes 0.0002, `obs_rinxy=50`, ventana temporal `obs_twindo=1.0` h, `obs_sfcfact=1.0`. `fdda_end` = minutos con nudging activo (se fija a `asim_hours*60` = corte en `t0`, sin rampa `obs_idynin`/`obs_dtramp`).
- **Entrada obs**: `auxinput11_inname="OBS_DOMAIN101"`, intervalo 30 min.
- **Dinámica**: no hidrostática, difusiona 6to orden 0.5, amortiguamiento superior `zdamp=5000`, `dampcoef=0.2`.
- **Bordes**: especificados, ancho 5.

---

## 2. WPS — `wps_sanjuan/`

### 2.1 Plantilla (`wps_sanjuan/namelist.wps.template`)

`run_wps_diario.sh` genera `namelist.wps` reemplazando `START_DATE`, `END_DATE` y `GEOG_DATA_PATH`.

```ini
&share
 wrf_core = 'ARW',
 max_dom = 1,
 start_date = 'START_DATE',
 end_date   = 'END_DATE',
 interval_seconds = 10800,
 io_form_geogrid = 2,
/

&geogrid
 parent_id         =   1,
 parent_grid_ratio =   1,
 i_parent_start    =   1,
 j_parent_start    =   1,
 e_we              =  130,
 e_sn              =  140,
 geog_data_res     = 'default',
 dx = 4000,
 dy = 4000,
 map_proj  = 'lambert',
 ref_lat   = -31.5375,
 ref_lon   = -68.5364,
 truelat1  = -31.5375,
 truelat2  = -31.5375,
 stand_lon = -68.5364,
 geog_data_path = 'GEOG_DATA_PATH',  ! reemplazado por run_wps_sanjuan.sh segun la PC
 opt_geogrid_tbl_path = './',  ! geogrid busca GEOGRID.TBL en el dir de trabajo
/

&ungrib
 out_format = 'WPS',
 prefix = 'FILE',
/

&metgrid
 fg_name = 'FILE',
 io_form_metgrid = 2,
 opt_metgrid_tbl_path = './',  ! metgrid busca METGRID.TBL en el dir de trabajo
/
```

### 2.2 Dominio (geogrid)
- Proyección Lambert Conforme, centro `ref_lat=-31.5375`, `ref_lon=-68.5364`, `truelat1=truelat2=-31.5375`, `stand_lon=-68.5364` (San Juan).
- Malla 130 (E-W) × 140 (N-S), 4 km.
- `geog_data_res=default`, `geo_em.d01.nc` estático (se reutiliza; geogrid solo si falta). **Nota:** al cambiar resolución/proyección hay que regenerar `geo_em.d01.nc`.

### 2.3 Ejecución WPS (`scripts/run_wps_diario.sh`)
- Uso: `./scripts/run_wps_diario.sh YYYY-MM-DD HH [HORAS]`.
- Enlaza ejecutables/tablas desde `WPS_DIR` (`geogrid.exe`, `metgrid.exe`, `ungrib.exe`, `link_grib.csh`, `GEOGRID/METGRID.TBL`, `Vtable.GFS`).
- `geogrid` solo si no existe `geo_em.d01.nc`.
- Limpia `FILE:*` y `GRIBFILE.*`, enlaza GFS de `wps_sanjuan/gfs_data/<FECHA>_<HH>/`, corre `ungrib` y `metgrid`.
- Salida: `wps_sanjuan/met_em.d01.*.nc` (forzante para `real.exe`).

---

## 3. Protocolo temporal y operación (`pipeline_diario.py` / `run_diario.sh`)

```
 start = <fecha> <ciclo>Z      t0 = start + asim_hours      end = start + run_hours
   |======= nudging activo ======|------- pronóstico libre -------|
```

| Parámetro | Valor por defecto | Origen / override |
|---|---:|---|
| Ciclo GFS (inicio) | `06` | `CICLO_GFS` / `--ciclo` |
| Asimilación | `12 h` (t0 = inicio+12 h) | `ASIM_HOURS` / `--asim-hours` |
| Horizonte libre | hasta fin del día local siguiente (múltiplo de 3 h) | `--horizon-h` / `--run-hours` / `--dia-objetivo` |
| Huso día objetivo | `UTC-3` (San Juan) | `HUSO_LOCAL_H` |
| Paso borde GFS | `3 h` (`interval_seconds=10800`) | fijo |
| GFS resolución | `0p25` (0.25°) | `GFS_RES` |
| GFS fuente | AWS (`noaa-gfs-bdp-pds`), fallback NOMADS | código |
| GFS retención | se purga tras `met_em` | `KEEP_GFS=0` |
| Umbral obs ventana | `OBS_MIN_REGISTROS=60`, `OBS_MIN_ESTACIONES=3` | env |
| Cobertura mínima por estación | `OBS_MIN_COBERTURA_ESTACION=0.5` de lo esperable (cadencia `OBS_CADENCIA_MIN=5` min) | env |
| Hold-out | off por defecto; `--holdout` excluye `rol=evaluacion` | CLI (`run_ciclo.sh` lo usa) |
| WRF procesos | `WRF_NP=1` | `WRF_NP` |
| Timeout WPS / WRF | 7200 s / 14400 s | `--wps-timeout` / `--wrf-timeout` |
| Reintentos `wrf.exe` | 5 | `--reintentos` |
| Bloqueo concurrencia | `logs/corrida.lock` (obsoleto si PID muerto o >6 h) | código |
| Corrida degradada | `--continue-sin-obs` permite GFS puro (`obs_nudge_opt=0`) | CLI |

- `run_diario.sh` carga `.env`, fija `TZ` (default UTC), registra log en `logs/` y ejecuta `scripts/pipeline_diario.py`.
- `scripts/run_ciclo.sh <HH>` (00/06/12/18): calcula fecha GFS (si el ciclo no ocurrió hoy usa ayer), fija `--dia-objetivo fecha+1`, `--asim-hours 12`, `--holdout`.
- Preflight bloqueante (2.2.0–2.2.7) antes de `real.exe`/`wrf.exe`. Verificación post-corrida del apagado del nudging en `wrf_nudged.log` (`IN4DOB` en `XTIME` vs `fdda_end`).

---

## 4. Estaciones (`config/estaciones.json`)

9 estaciones EcoWitt. Rol `asimilacion` entra al nudging; rol `evaluacion` se excluye con `--holdout` (verificación independiente).

| Estación | Lat | Lon | Elev (m) | MAC | Rol |
|---|---:|---:|---:|---|---|
| INTA_POCITO | -31.6500 | -68.5833 | 615 | 30:83:98:A7:43:1B | asimilacion |
| ULLUM_EMBALSE | -31.4667 | -68.6667 | 768 | 30:83:98:A5:CB:17 | evaluacion |
| ECOHUMUS | -31.6500 | -68.3000 | 600 | BC:FF:4D:F7:DF:DA | asimilacion |
| PUNTA_NEGRA | -31.5192 | -68.8178 | 800 | 30:83:98:A6:BB:72 | asimilacion |
| INTA_SANMARTIN | -31.5000 | -68.2500 | 600 | 30:83:98:A6:B3:AA | evaluacion |
| VALLE_FERTIL | -30.6335 | -67.4682 | 900 | 30:83:98:A7:1E:10 | asimilacion |
| LOS_PIONEROS | -32.1234 | -67.1234 | 890 | 30:83:98:A7:09:CD | asimilacion |
| CUESTA_Viento | -30.1833 | -69.0667 | 1530 | 30:83:98:A5:52:40 | asimilacion |
| CARACOLES | -31.5194 | -68.9851 | 942 | 30:83:98:A7:47:39 | evaluacion |

Nota: ECOHUMUS usa credenciales EcoWitt separadas (`ECOWITT_*_ECOHUMUS`).

---

## 5. Preflight (`config/preflight_config.json`)

```json
{
  "formato_obs": {
    "pares_formato105": 9,
    "pares_formato104": 6,
    "plataforma_esperada": "SYNOP",
    "timestamp_segundos_permitidos": [0],
    "intervalo_ts_min": 5
  },
  "cobertura_temporal": {
    "n_tercios": 3,
    "obs_min_por_tercio": 5
  },
  "namelist": {
    "rango_coef_nudge": [0.0001, 0.0005],
    "max_obs_min": 1
  },
  "gfs": {
    "viento_extremo_ms": 80.0,
    "run_hours_max": 12
  },
  "recursos": {
    "espacio_min_gb": 20.0
  }
}
```

Chequeos (bloqueantes salvo indicación): 2.2.0 TZ del host = UTC; 2.2.1 existencia JSON obs; 2.2.2 formato superficie (FORMAT 105, 9 pares); 2.2.3 plataforma `SYNOP`; 2.2.4 timestamps (orden, cadencia 5 min, segundos en `[0]`); 2.2.5 cantidad obs vs `max_obs`; 2.2.6 cobertura temporal por tercios; 2.2.7 **separación temporal** (sin obs fuera de `[start,t0]` y `fdda_end == asim_hours*60`).

> Nota: `gfs.run_hours_max=12` es un umbral heredado; el protocolo actual opera con corridas de 39–57 h según el ciclo.

---

## 6. Entorno y rutas (`.env` / `.env.template`)

Las credenciales reales están en `.env` (no versionado) y se **redactan** aquí.

```ini
# ---- Credenciales EcoWitt (API v3) ----
ECOWITT_APP_KEY=<REDACTADO>
ECOWITT_API_KEY=<REDACTADO>
ECOWITT_APP_KEY_ECOHUMUS=<REDACTADO>
ECOWITT_API_KEY_ECOHUMUS=<REDACTADO>

# ---- Rutas WRF local (PC pgich) ----
LOCAL_WRF_DIR=/home/pgich/wrf-modular-diario-V-/run_wrf
WRF_ENV_BASH=/home/pgich/wrf-operativo/ejecutables/env.bash
WRF_BASE=/home/pgich/Build_WRF
WPS_DIR=/home/pgich/Build_WRF/WPS
WRF_EJECUTABLES=/home/pgich/wrf-operativo/ejecutables
GEOG_DATA_PATH=/home/pgich/wrf-operativo/datos/WPS_GEOG
MPIRUN=/home/pgich/Build_WRF/libraries/MPICH/bin/mpirun
WRF_NP=1
VALIDATION_PYTHON=/home/pgich/anaconda3/envs/wrf-operativo-p3/bin/python

# ---- Protocolo temporal (opcionales; defaults) ----
# CICLO_GFS=06
# ASIM_HOURS=12
# HUSO_LOCAL_H=-3

# ---- Observaciones (opcionales; defaults) ----
# OBS_MIN_COBERTURA_ESTACION=0.5
# OBS_CADENCIA_MIN=5

# ---- GFS y disco ----
GFS_RES=0p25
KEEP_GFS=0
```

- `TZ` se fuerza a `UTC` en ejecución (`run_diario.sh` / `run_ciclo.sh`).
- Dependencias Python: `xarray`, `netCDF4`, `pandas`, `python-dotenv`, `requests`, `matplotlib` (entorno `wrf-operativo-p3`).

---

## 7. Automatización systemd (`deploy/systemd/`, no instalada por defecto)

### 7.1 Servicio (`wrf-diario@.service`)
```ini
[Unit]
Description=WRF diario San Juan - ciclo %i UTC (asimilación 12 h + pronóstico libre)
Documentation=file:///home/pgich/wrf-modular-diario-V-/PLAN.md
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=pgich
Group=pgich
WorkingDirectory=/home/pgich/wrf-modular-diario-V-
ExecStart=/home/pgich/wrf-modular-diario-V-/scripts/run_ciclo.sh %i
Environment=TZ=UTC
TimeoutStartSec=7200
Nice=10
StandardOutput=journal
StandardError=journal
```

### 7.2 Timers (1.5 h después de cada t0, `Persistent=true`)

| Timer | OnCalendar (UTC) | Referencia local | Nota |
|---|---|---|---|
| `wrf-diario-ciclo-00.timer` | `*-*-* 13:30:00 UTC` | 10:30 ART | ciclo 00Z, mismo día |
| `wrf-diario-ciclo-06.timer` | `*-*-* 19:30:00 UTC` | 16:30 ART | ciclo 06Z, mismo día |
| `wrf-diario-ciclo-12.timer` | `*-*-* 01:30:00 UTC` | 22:30 ART | ciclo 12Z de la fecha anterior (`run_ciclo.sh` lo resuelve) |
| `wrf-diario-ciclo-18.timer` | `*-*-* 07:30:00 UTC` | 04:30 ART | ciclo 18Z de la fecha anterior |

`wrf-diario.timer` (19:30 UTC, ciclo 06Z único) queda como alternativa legacy.

---

## 8. Flujo de ejecución (resumen)

1. **Obs**: descarga histórico EcoWitt de la ventana `[start,t0]` (fusiona días si cruza medianoche UTC) → QC → selección de estaciones con cobertura suficiente → `obs_flat.json` + `littler_*.txt` + `OBS_DOMAIN101`.
2. **GFS**: verifica/disponibilidad y descarga `gfs.t{ciclo}z.pgrb2.0p25.f000..f{run_hours}` (cada 3 h, GFS 0.25°).
3. **WPS**: `geogrid` (si falta) → `ungrib` → `metgrid` → copia `met_em` al run dir; purga GFS.
4. **Namelist**: genera `namelist_diario.input` (fechas, `run_hours`, `fdda_end=asim_hours*60`, `obs_nudge_opt`).
5. **Preflight** bloqueante → **real.exe** → **wrf.exe** (reintentos) → copia wrfout.
6. **Post**: chequeo apagado nudging (log `IN4DOB`) → `extraer_valores.py` (CSV) → `generar_producto.py` (mapas) → `informe.md` + `estado.json`.

Salidas por corrida: `outputs/YYYY-MM-DD_HHz/{input,nudged,productos,logs,estado.json,informe.md,preflight_diario.json,valores_*.csv}`.

---

## 9. Configuración efectiva de la prueba 17/12/2026

- Comando: `./run_diario.sh --fecha 2026-12-16 --ciclo 12 --asim-hours 12 --dia-objetivo 2026-12-17 --holdout`
- Ciclo GFS 16/12 12Z, t0 = 17/12 00:00 UTC, `run_hours=39` (asim 12 h + libre 27 h), día objetivo local 17/12.
- Obs asimiladas: `CUESTA_Viento, ECOHUMUS, PUNTA_NEGRA, VALLE_FERTIL` (566 reg); excluidas por cobertura: `INTA_POCITO (0)`, `LOS_PIONEROS (23)`; hold-out excluyó `ULLUM_EMBALSE, INTA_SANMARTIN, CARACOLES`.
- Resultado: `EJECUTADO`, preflight 8/8, nudging `OK` (apagado en t0 = 720 min). Informe: `pro_17122026.md`. Datos JSON: `pro_17122026.json`.
