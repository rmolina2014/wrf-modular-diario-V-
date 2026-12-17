# Pronóstico diario WRF - 2026-12-16 12Z

**Generado:** 2026-12-17 14:36:02 (local)
**Estado:** EJECUTADO
**Detalle:** asimilación 12 h hasta t0 + pronóstico libre 27 h (obs_nudge_opt=1)

## Configuración
| Parámetro | Valor |
|-----------|-------|
| Inicio del modelo | 2026-12-16 12Z |
| Fin de asimilación (t0) | 2026-12-17 00:00 UTC |
| Asimilación | 12 h |
| Pronóstico libre | 27 h |
| Duración total | 39 h |
| Día objetivo (local) | 2026-12-17 |
| Obs nudging | obs_nudge_opt=1 |
| Hold-out | sí (rol=evaluacion excluido) |
| Fuente GFS | aws |
| wrfout | 40 |

## Observaciones

- Registros válidos del día: **2875**
- En la ventana [inicio, t0]: **964** registros en **8** estaciones
- Asimiladas en OBS_DOMAIN101: **566** registros en **4** estaciones
- Estaciones asimiladas: CUESTA_Viento, ECOHUMUS, PUNTA_NEGRA, VALLE_FERTIL
- Estaciones NO asimiladas (registros en la ventana, mínimo 72): INTA_POCITO (0), LOS_PIONEROS (23)

## Nudging

- Apagado en t0 (fdda_end = 720.0 min): **OK**
- Última llamada a IN4DOB: XTIME = 720.0 min

## Resultados
`/home/pgich/wrf-modular-diario-V-/outputs/2026-12-16_12z`
