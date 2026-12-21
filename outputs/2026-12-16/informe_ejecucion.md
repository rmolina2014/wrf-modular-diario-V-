# Informe de ejecución — WRF San Juan (nueva configuración 4 km)

## Caso
- **Fecha objetivo (día local):** 2026-12-17 (hora San Juan, UTC-3)
- **Ciclo / arranque modelo:** 2026-12-16 06:00 UTC (ciclo 06Z)
- **Asimilación (obs nudging):** 12 h → ventana [2026-12-16 06:00, 2026-12-16 18:00] UTC (t0 = 2026-12-16 18:00 UTC)
- **Pronóstico libre:** 33 h (hasta 2026-12-18 03:00 UTC) — cubre el día local 2026-12-17 completo
- **Fin de corrida (modelo):** 2026-12-18 03:00 UTC
- **Total simulado:** 45 h

## Configuración (nueva)
- **Malla:** 1 dominio, 130 × 140 puntos, dx=dy=4000 m (4 km), 35 niveles verticales, p_top=50 hPa.
- **Proyección:** Lambert Conforme centrada en San Juan (AR): ref_lat=-31.5375, ref_lon=-68.5364, truelat1=truelat2=-31.5375, stand_lon=-68.5364.
- **Forzante:** GFS 0.25° (GFS_RES=0p25), ciclo 06Z, f000–f045 (cada 3 h), 16 ficheros.
- **Física:** suite CONUS (WRF 4.5); time_step adaptativo (ini 24 s, max 30 s, min 2 s).
- **Asimilación:** obs_nudge_opt=1 (T/Q/viento), 7 estaciones asimiladas (947 obs en OBS_DOMAIN101). Excluidas por cobertura <50%: INTA_POCITO (0), INTA_SANMARTIN (24/72).
- **Estaciones asimiladas (7):** CARACOLES, CUESTA_Viento, ECOHUMUS, LOS_PIONEROS, PUNTA_NEGRA, ULLUM_EMBALLE, VALLE_FERTIL.

## Datos usados
- Observaciones: `data/raw/ecowitt_historico_20261216.csv` / ventana `ecowitt_historico_20261216_ventana.csv` (1962 registros; 983 dentro de la ventana de asimilación).
- GFS: `gfs.t06z.pgrb2.0p25.f000..f045` (AWS noaa-gfs-bdp-pds), resolución 0.25°.
- Geografía estática: `wps_sanjuan/geo_em.d01.nc` regenerado para la nueva malla 4 km Lambert (geogrid exitoso).

## Tiempos de ejecución (sistema completo)
- **Inicio:** 2026-12-21T14:36:57+00:00 (2026-12-21 11:36:57 -03)
- **Fin:** 2026-12-21T16:54:15+00:00 (2026-12-21 13:54:15 -03)
- **Tiempo total (pared):** 137 min 28 s (8248 s) ≈ 2.29 h

### Desglose por etapa (según log)
| Etapa | Duración |
|---|---:|
| Descarga GFS 0.25° (16 archivos, ~0.5 GB c/u) | 18 min 46 s |
| WPS (geogrid+ungrib+metgrid) + real.exe | 4 min 14 s |
| (real.exe incluido arriba) | — |
| wrf.exe (45 h simuladas, 4 km, 1 dominio) | 112 min 44 s (6764 s) |
| Post-proceso (productos) | 0 min 12 s |
| **Total (inicio → fin, pared)** | **137 min 16 s (~2.29 h)** |

> Nota: las marcas de tiempo del log están en UTC. El GFS se descargó desde AWS (0p25). WPS incluyó geogrid (nuevo dominio) + ungrib + metgrid.

## Resultado
- **real.exe:** SUCCESS COMPLETE REAL_EM INIT
- **wrf.exe:** SUCCESS COMPLETE WRF (rc pipeline: 0)
- **wrfout generados:** 46 archivos (`outputs/2026-12-16_06z/nudged/`)
- **Productos (mapas):** 9 PNG (`outputs/2026-12-16_06z/productos/`)
- **Informe diario pipeline:** `outputs/2026-12-16_06z/informe_diario.md`
- **Log completo:** `outputs/2026-12-16/ejecucion.log`

## Observaciones
- Corrida con la nueva configuración 4 km Lambert centrada en San Juan, forzada con GFS 0.25°.
- Nudging activado (7 estaciones, 947 obs). INTA_POCITO e INTA_SANMARTIN excluidas por cobertura insuficiente en la ventana.
- Este informe fue generado automáticamente al finalizar la ejecución.
