# wrf-modular-diario

Repositorio: [rmolina2014/wrf-modular-diario-V-](https://github.com/rmolina2014/wrf-modular-diario-V-) (rama `master`).

Pronóstico diario operativo WRF con asimilación de observaciones EcoWitt (obs nudging) para la provincia de San Juan, Argentina. **v1: ejecución manual** por el operador; el repositorio incluye cuatro ciclos diarios y unidades systemd, que no se instalan por defecto.

## Objetivo

Cada ciclo ejecuta el proceso completo para pronosticar las variables meteorológicas del **día local siguiente** (hora de San Juan, UTC-3):

- **Asimilación** por *observational nudging* (`obs_nudge_opt=1`) con las observaciones EcoWitt, **hasta t0**.
- **Pronóstico libre** desde t0: el modelo corre solo, sin observaciones, hasta el fin del día objetivo.
- Solo corrida **nudged** (sin control).
- Variables del producto: **T2 (C), RH (%), PSFC (hPa), viento a 10 m**.

## Protocolo temporal (asimilación + pronóstico libre)

Mismo esquema que `wrf-modular-V1`. Las observaciones solo existen hasta el momento de la corrida, así que el nudging solo puede corregir el pasado; lo que viene después es pronóstico libre.

```
 06Z (start)                   18Z (t0)                           03Z día+2
   |========= nudging ==========|----------- pronóstico libre -----------|
        asim-hours = 12 h                     horizon-h = 33 h
                                      día objetivo local: 03Z día+1 .. 03Z día+2
```

| Parámetro | Default | Cómo cambiarlo |
|---|---|---|
| Ciclo GFS / inicio del modelo | 06Z | `--ciclo` o `CICLO_GFS` en `.env` |
| Horas de asimilación | 12 h (t0 = 18Z) | `--asim-hours` o `ASIM_HOURS` |
| Horizonte libre | el necesario para llegar al fin del día local siguiente | `--horizon-h` o `--run-hours` (total) |
| Huso del día objetivo | UTC-3 | `HUSO_LOCAL_H` |

Con `scripts/run_ciclo.sh <HH>` (12 h de asimilación y día objetivo = fecha del ciclo + 1):

| Ciclo | t0 | Pronóstico libre | Duración total |
|---|---|---:|---:|
| 00Z | 12Z del mismo día | 39 h | 51 h |
| 06Z (default) | 18Z del mismo día | 33 h | 45 h |
| 12Z | 00Z del día siguiente | 27 h | 39 h |
| 18Z | 06Z del día siguiente | 21 h | 33 h |

El ciclo 18Z no cubre la madrugada del día objetivo: sus primeras 3 h locales (00–03 ART) caen dentro de la ventana de asimilación. Si se llama a `run_diario.sh` sin `--dia-objetivo`, el objetivo es el día local siguiente al de `t0` (equivalente a los ciclos 00/06/12; para 18Z usar `run_ciclo.sh`).

- `fdda_end = asim_hours × 60` min: el nudging se apaga en t0.
- Solo entran a `OBS_DOMAIN101` las observaciones de `[start, t0]`; ninguna posterior a t0. Por defecto se asimilan todas las estaciones con datos; con `--holdout` se excluyen las de evaluación.
- `run_hours` debe ser múltiplo de 3 h (las condiciones de borde llegan cada 3 h).
- Los productos (mapas y CSV) cubren el día objetivo; en el CSV cada fila lleva `lead_h` y `fase` (`asimilacion` / `pronostico_libre`).

## Modelo WRF y configuración inicial

- **Versión:** WRF-ARW **V4.5** (el log de cada corrida, `outputs/<caso>/logs/wrf_nudged.log`, imprime `WRF V4.5 MODEL`). Compilación local en `/home/pgich/Build_WRF`; WPS y ejecutables se indican en `.env` (`WPS_DIR`, `WRF_EJECUTABLES`, `WRF_ENV_BASH`). Por defecto se usa 1 proceso (`WRF_NP=1`).
- **Dominio:** un dominio sobre San Juan, proyección Lambert Conforme centrada en 31.5375° S / 68.5364° O, malla **130 × 140** puntos, **4 km** de resolución (`dx=dy=4000`), **35 niveles verticales** y tope en **50 hPa** (`p_top_requested=5000` Pa); 34 niveles metgrid y 4 niveles de suelo.
- **Integración y salida:** paso base de 90 s con paso adaptativo (CFL objetivo 0.8, máximo 120 s, mínimo 5 s), dinámica no hidrostática, difusión de 6.º orden y bordes especificados (ancho 5). La salida histórica es horaria (`history_interval=60`, un frame por archivo).
- **Física:** suite `CONUS` (`physics_suite='CONUS'`; los `*_physics=-1` se resuelven desde la suite), `num_land_cat=21`, sin esquema urbano (`sf_urban_physics=0`).
- **Asimilación:** `obs_nudge_opt=1` para viento, temperatura y humedad; coeficientes `obs_coef_wind/temp/mois=0.0002`, `obs_rinxy=50`, `obs_twindo=1.0` h y entrada `OBS_DOMAIN101` cada 30 min. `fdda_end = asim_hours × 60` min: apagado escalonado en `t0`, sin rampa (`obs_idynin`/`obs_dtramp`).
- **Condiciones de borde:** GFS 0.5° del ciclo, cada 3 h (`interval_seconds=10800`), procesado con WPS (`geogrid` → `ungrib` → `metgrid`). El `geo_em.d01.nc` estático se reutiliza; `geogrid` solo corre si falta.

El archivo base es `namelist.input`: en cada corrida el pipeline reescribe fechas, `run_hours` y `fdda_end`, y guarda la versión efectiva como `<caso>/input/namelist_diario.input`. La configuración completa de la prueba del 17/12/2026 (namelist, plantilla WPS, estaciones, preflight, rutas, systemd y comando ejecutado) está en [`conf_inicial_17122026.md`](conf_inicial_17122026.md).

## Estructura

```
wrf-modular-diario/
├── run_diario.sh                 # Wrapper manual (carga .env + log)
├── scripts/
│   ├── pipeline_diario.py        # Orquestador del flujo diario
│   ├── run_ciclo.sh              # Wrapper de los ciclos 00/06/12/18 (hold-out)
│   ├── run_wps_diario.sh         # WPS: ungrib + metgrid (start -> start+run_hours)
│   ├── extraer_valores.py        # CSV de valores del pronóstico (estaciones y dominio)
│   ├── generar_producto.py       # Mapas de pronóstico por tiempo válido
│   ├── verificar_diario.py       # Verificación diferida (métricas e informes)
│   └── verificar_nudging.py      # Diagnóstico del apagado del nudging
├── app/streamlit_app.py          # Interfaz web local
├── config/
│   ├── estaciones.json           # Catálogo de estaciones EcoWitt
│   └── preflight_config.json     # Umbrales de chequeos previos a WRF
├── src/                          # Flujo modular
│   ├── ingesta/                  # EcoWitt y GFS
│   ├── calidad/                  # QC de observaciones
│   ├── asimilacion/              # Little_R y OBS_DOMAIN101
│   ├── modelo/                   # namelist, WPS, WRF y chequeo de nudging
│   ├── preflight/                # Chequeos bloqueantes
│   ├── verificacion/             # Pares modelo-obs, métricas y líneas base
│   └── ui/                       # Lectura de valores y tabla HTML
├── tests/                        # Tests de ventana, selección, preflight, interfaz y verificación
├── docs/
│   ├── informe_ejecucion_2026-11-25_00z.md  # Postmortem: GFS f018 incompleto
│   └── archify/                  # Diagramas HTML interactivos
├── PLAN.md                       # Plan de trabajo, decisiones y brecha vs SMN
├── pro_17122026.md / .json       # Informe y datos horarios del pronóstico 17/12
├── conf_inicial_17122026.md      # Snapshot de configuración de esa prueba
├── namelist.input                # Base (fechas, run_hours y fdda_end se reescriben cada día)
├── wps_sanjuan/                  # Trabajo WPS (geo_em estático + gfs_data + met_em)
├── data/raw/                     # Históricos EcoWitt del día (versionado)
├── logs/                         # Logs de cada corrida (NO versionado)
├── outputs/                      # Productos
│   └── YYYY-MM-DD_<ciclo>z/
│       ├── input/                # obs_flat, littler, OBS_DOMAIN101, namelist_diario
│       ├── nudged/               # wrfouts (NO versionado)
│       ├── productos/            # mapas + indice.html
│       ├── valores_pronostico_estaciones.csv
│       ├── valores_pronostico_dominio.csv
│       ├── preflight_diario.json
│       ├── informe_diario.md
│       └── estado.json
└── deploy/systemd/               # service + timers (no instalados por defecto)
```

## Configuración inicial

1. Copiar `.env.template` a `.env` y completar:
   - `ECOWITT_APP_KEY` / `ECOWITT_API_KEY` (y las de ECOHUMUS si corresponde).
   - Rutas WRF locales (`LOCAL_WRF_DIR`, `WRF_ENV_BASH`, `WRF_BASE`, `WPS_DIR`, `WRF_EJECUTABLES`, `GEOG_DATA_PATH`, `MPIRUN`, `WRF_NP`, `VALIDATION_PYTHON`).
   - Opcional: `CICLO_GFS`, `ASIM_HOURS`, `HUSO_LOCAL_H` (ver Protocolo temporal), `GFS_RES` (`0p25` por defecto, 0.25°; `0p50` como opción liviana), `KEEP_GFS`, `OBS_MIN_COBERTURA_ESTACION` y `OBS_CADENCIA_MIN`.

El `.env` **no se sube al repositorio**. El host debe operar en **UTC** (`TZ=UTC`, fijado por `run_diario.sh` y `run_ciclo.sh` si no hay otro valor): WRF y las observaciones trabajan en UTC.

2. Verificar que exista el entorno Python con las dependencias de `pyproject.toml` (`numpy>=2`, `pandas`, `xarray`, `netCDF4`, `matplotlib`, `python-dotenv`, `requests`, `streamlit`, etc.). En esta PC: `/home/pgich/anaconda3/envs/wrf-operativo-p3/bin/python` (es el intérprete al que se refiere `python` en los ejemplos).

## Uso manual (v1)

```bash
cd /home/pgich/wrf-modular-diario-V-

# 1) Comprobar disponibilidad (obs de la ventana + GFS del ciclo, sin correr nada pesado)
./run_diario.sh --dry-run

# 2) Corrida completa de hoy (ciclo 06Z, asimila hasta 18Z, pronostica mañana)
./run_diario.sh

# 3) Otras opciones
./run_diario.sh --fecha 2026-10-13            # fecha específica
./run_diario.sh --asim-hours 6 --ciclo 12     # otra ventana de asimilación / ciclo
./run_diario.sh --horizon-h 24                # horizonte libre fijo
./run_diario.sh --dia-objetivo 2026-12-17 --holdout   # fijar día local y excluir evaluación
./run_diario.sh --continue-sin-obs            # GFS puro si faltan obs (degradado)
./run_diario.sh --skip-wrf                    # solo preparar material hasta OBS_DOMAIN101
./scripts/run_ciclo.sh 12                     # ciclo 12Z: día objetivo = mañana, con hold-out
```

Las opciones `--force` (re-descargar observaciones), `--skip-products` (sin mapas) y `--reintentos` también están disponibles; la lista completa está en `python scripts/pipeline_diario.py --help` con el intérprete del entorno del proyecto.

### Horario recomendado

La corrida necesita las observaciones hasta **t0 (18Z con los defaults)**, así que debe lanzarse **después de las 18Z**; el timer de las 19:30 UTC (16:30 ART) deja margen. Si el CSV de observaciones ya descargado no llega hasta t0 (por ejemplo, de una corrida manual temprana), se vuelve a descargar solo. Si se lanza antes de t0 el pipeline avisa y asimila menos observaciones.

## Flujo del orquestador (`pipeline_diario.py`)

1. **Observaciones:** histórico EcoWitt de la ventana `[start, t0]` → QC → `obs_flat.json`, `littler`, `OBS_DOMAIN101`.
   - Solo se asimilan las estaciones que **aportan datos suficientes** en la ventana `[start, t0]`: al menos el 50 % de los registros esperables (`OBS_MIN_COBERTURA_ESTACION=0.5`, cadencia `OBS_CADENCIA_MIN=5` min; 72 de 144 con 12 h). Las que no llegan (o no traen ningún dato) quedan fuera de `obs_flat.json`, Little_R y `OBS_DOMAIN101`, y se listan en el log, en `estado.json` (`estaciones_excluidas`) y en `informe.md`.
   - Entre las que sí aportan datos se asimilan **todas** (incluidas las de `rol=evaluacion`, que también se registran en `estado.json` con `holdout=false`). Con `--holdout` se excluyen las de `rol=evaluacion` para verificación independiente; los ciclos automáticos **no** lo usan.
   - Si la cobertura en la ventana no alcanza los umbrales (`OBS_MIN_REGISTROS=60`, `OBS_MIN_ESTACIONES=3`), se bloquea con estado `SIN_OBS` salvo `--continue-sin-obs`. Sin ningún registro en la ventana se bloquea siempre.
2. **Disco y retención:** confirmadas las observaciones y la disponibilidad del GFS (antes de exigir espacio o descargar), se aplica la retención de `config/preflight_config.json` (`retencion.wrfout_horas=72`, `met_em_dias=7`, `gfs_dias=3`): solo se borra si *mtime y fecha del nombre* son viejos, dentro de `run_wrf`, `wps_sanjuan` u `outputs` (nunca `outputs/*/corrida_*`, CSV, informes ni mapas, ni symlinks), y los restos de `gfs_data` de >3 días salvo `KEEP_GFS=1`. `--dry-run` no borra nada. Después se exige `recursos.espacio_min_gb=40` → estado `SIN_ESPACIO` antes de descargar GFS.
3. **GFS:** verifica los horarios `f000..f<run_hours>` cada 3 h del ciclo y los descarga (`GFS_RES=0p25` por defecto, GFS 0.25°; ~2–3 GB por ciclo). Cada archivo baja a `<archivo>.part`, se valida por `Content-Length`, cabecera `GRIB` y trailer `7777` (3 reintentos; también se validan los existentes) y recién se renombra; si falta o falla, aborta con `SIN_GFS`. Tras validar todos los `met_em` se borran `FILE:*`, `GRIBFILE.*` y el GFS del ciclo salvo `KEEP_GFS=1`.
4. **WPS:** `geo_em.d01.nc` se compara con `namelist.wps.template` (DX, DY, dimensiones y proyección); si no coincide se respalda como `.bak` (Python no ejecuta `geogrid`), `run_wps_diario.sh` lo regenera y se vuelve a verificar. `run_wps_diario.sh` borra los `met_em` anteriores y exige `Successful completion` de `geogrid`/`ungrib`/`metgrid` en `<prog>.log` o `<prog>.log.0000`; antes de propagarlos al run dir se abre cada `met_em` con netCDF4 para verificar fecha y dimensiones.
5. **Namelist diario:** `start=<fecha> <ciclo>Z`, `run_hours`, `obs_nudge_opt=1`, `fdda_end=asim_hours*60`.
6. **Preflight** (bloqueante, sección 2.2) → **real.exe** → **wrf.exe nudged** (reintentos 5). El chequeo **2.2.7** bloquea la corrida si hay observaciones fuera de `[start, t0]` o si `fdda_end` no coincide con la ventana de asimilación.
7. **Producto:** CSV de valores + mapas T2/RH/PSFC/viento del día objetivo + `indice.html` + `informe_diario.md` + `estado.json`.

- **Chequeo del apagado del nudging.** Tras `wrf.exe` se lee `wrf_nudged.log` (queda copiado en `<caso>/logs/`): WRF imprime una línea `CALL IN4DOB ... XTIME = x` en cada paso mientras el nudging está activo. Si la última aparece después de `fdda_end` (+ un paso de tiempo), `estado.json` marca `nudging_estado = VIOLADO` y el informe lo advierte. `OK` = el nudging se apagó en t0; `SIN_DIAGNOSTICO` = no hay líneas (revisar `obs_ipf_in4dob = .true.`). Es evidencia indirecta; la prueba definitiva es reiniciar desde un `wrfrst` en t0 con `obs_nudge_opt = 0` y comparar. Para corridas ya hechas: `python scripts/verificar_nudging.py --caso outputs/<ciclo>`.
- El apagado en `fdda_end` es un corte en escalón: no se usa `obs_idynin`/`obs_dtramp` (rampa de apagado), que dejaría el nudging activo, atenuado, después de t0.

## Estados posibles (`estado.json`)

`EJECUTADO`, `DRY_RUN`, `PREPARADO`, `SIN_OBS` (bloqueado), `SIN_ESPACIO` (bloqueado), `SIN_GFS` (bloqueado), `BLOQUEADO` (preflight o corrida concurrente), `FALLIDO`.

El pipeline toma un **bloqueo** (`logs/corrida.lock`) para no pisar el run dir WRF: si ya hay una corrida en curso, la segunda sale con código 2 y estado `BLOQUEADO`. Un bloqueo obsoleto (proceso muerto o > 6 h) se elimina automáticamente.

## Tests

```bash
/home/pgich/anaconda3/envs/wrf-operativo-p3/bin/python -I -m pytest tests/
```

Cubren el cálculo de la ventana, los cuatro ciclos, el filtrado de observaciones, el preflight 2.2.7, el chequeo de nudging, la integridad de GFS/WPS/met_em/geo_em, el espacio en disco y la retención, la interfaz y la verificación. No ejecutan WRF ni usan la red. Usar el entorno del proyecto: con el Python base del sistema el test de Streamlit falla por incompatibilidad entre `pyarrow` y `numpy` 1.26.

## Casos de referencia y documentación

- `pro_17122026.md` y `pro_17122026.json`: informe horario y datos para consumo web del pronóstico del 17/12/2026 (corrida `2026-12-16_12z`, `EJECUTADO`, nudging `OK`).
- `conf_inicial_17122026.md`: instantánea de la configuración WRF/namelist, rutas y parámetros de esa prueba (sin secretos).
- `docs/informe_ejecucion_2026-11-25_00z.md`: análisis de una corrida fallida por descarga incompleta de GFS (`f018`) y `met_em` truncado; allí están las acciones correctivas pendientes.
- `PLAN.md`: decisiones de los cuatro ciclos, hold-out, verificación diferida, reforecast y brecha frente al SMN.
- `docs/archify/`: diagramas HTML interactivos de la arquitectura (generados, no editar a mano).
- Los productos de cada corrida quedan en `outputs/YYYY-MM-DD_<ciclo>z/`; el informe, el CSV de valores, `estado.json` y los mapas se versionan, los `wrfout` no.

## Cuatro ciclos diarios (00/06/12/18 UTC)

Cada ciclo arranca en el GFS de su hora, asimila 12 h hasta `t0` y pronostica libre el resto
del día objetivo local (siempre el día siguiente a la fecha del ciclo):

```bash
./scripts/run_ciclo.sh 12       # ciclo 12Z: t0 00Z del día siguiente, objetivo día+1
./scripts/run_ciclo.sh 18       # ciclo 18Z: t0 06Z del día siguiente, objetivo día+1
```

`run_ciclo.sh` deduce la fecha GFS (si el ciclo aún no ocurrió hoy, usa ayer) y pasa
`--dia-objetivo fecha+1` y `--asim-hours 12`, sin `--holdout` (todas las estaciones con
datos suficientes). Para una corrida de evaluación con hold-out:
`./scripts/run_ciclo.sh 06 --holdout`.

Timers systemd (no instalados por defecto):

```bash
sudo cp deploy/systemd/wrf-diario@.service deploy/systemd/wrf-diario-ciclo-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wrf-diario-ciclo-00.timer wrf-diario-ciclo-06.timer \
    wrf-diario-ciclo-12.timer wrf-diario-ciclo-18.timer
```

Disparan a las 13:30, 19:30, 01:30 y 07:30 UTC (1,5 h después de cada `t0`). `Persistent=true`
recupera corridas perdidas. El timer viejo `wrf-diario.timer` (una corrida diaria a las 19:30)
queda como alternativa manual.

## Interfaz gráfica

**App web (Streamlit)** — inicia corridas y muestra los resultados:

```
pip install streamlit        # si el entorno no lo tiene
streamlit run app/streamlit_app.py
```

- **Barra lateral:** fecha, ciclo (00/06/12/18), horas de asimilación, hold-out, dry-run y «continuar sin observaciones». La corrida se lanza con `run_diario.sh` como proceso desacoplado (sigue aunque se cierre la pestaña) y se bloquea si ya hay otra en curso (`logs/corrida.lock`). Las opciones se validan; nunca se pasa texto libre al shell.
- **Pronóstico:** tabla con una fila por hora local y una columna por variable (T2, HR, PSFC, viento, dirección, lluvia 1 h y acumulada), por estación o resumen del dominio, con filtro del día objetivo y descarga a CSV. Las filas de asimilación van en gris y los valores fuera de rango físico (p. ej. viento > 150 km/h) en rojo.
- **Estado y log:** estado del ciclo, estaciones asimiladas/excluidas y cola del log (se refresca sola cada 10 s).
- **Mapas:** los PNG del ciclo.

Por defecto escucha en `localhost`. Para abrirla a otras máquinas hay que agregar autenticación antes: lanzar una corrida usa la CPU del servidor durante ~25 min.

**Índice estático** — `outputs/<ciclo>/productos/indice.html` se genera solo en cada corrida: un archivo autocontenido con la misma tabla (lista desplegable de estaciones) y los mapas. No necesita servidor: se abre en el navegador. GitHub muestra el código del `.html`, no la página; para verlo hay que descargarlo o publicarlo con GitHub Pages.

## Verificación

La verificación es **diferida**: las observaciones del día objetivo todavía no existen cuando
termina la corrida. El verificador se ejecuta cuando el histórico EcoWitt ya cubre el período
(día siguiente, D+2 en UTC) y usa el CSV `valores_pronostico_estaciones.csv` (`lead_h`, `fase`).
Lee `estado.json` para respetar cómo se hizo la corrida: con `holdout=true` verifica las 3
estaciones de `rol=evaluacion` (rótulo `holdout`); con `holdout=false` verifica todas las
disponibles (rótulo `asimilado`). En corridas viejas sin ese campo se usa `--sin-holdout`
cuando corresponda:

```bash
python scripts/verificar_diario.py --caso outputs/2026-10-22_06z          # holdout=false → 8 estaciones, "asimilado"
python scripts/verificar_diario.py --caso outputs/2026-10-21_12z --t0 2026-10-21_12:00:00 --sin-holdout
```

Escribe en `<caso>/verificacion/`:

- `metricas.csv`: n, bias, MAE, RMSE y r por variable, plazo, estación y conjunto.
- `resumen.json`: metadatos del caso y métricas globales.
- `informe.md`: tablas globales, T2m por plazo, extremos SMN 00–12Z/12–00Z y lluvia
  24 h (si hay cobertura ≥90 %), y líneas base de persistencia/climatología.
- `extremos.csv`, `lluvia.csv` y `figuras/rmse_t2_por_lead.png`.

Si el CSV no trae `lead_h` (corridas viejas), pasar `--t0`. Con `--t0` de una corrida
previa al protocolo de spin-up se verifica el pronóstico completo desde el inicio. La
climatología requiere al menos 3 días de histórico previo en `data/raw`; si no está,
se omite.
