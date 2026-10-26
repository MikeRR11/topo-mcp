# Arnés de validación

Mide la **concordancia** de topo-mcp con una clasificación de referencia (PNOA-LiDAR del CNIG). **No mide exactitud absoluta**: para eso hacen falta puntos de control GNSS independientes (ASPRS 2.ª ed., mínimo 30).

## Uso

```bash
cp bench/datasets.example.json bench/datasets.json   # ajustar rutas a las teselas
python bench/run_bench.py --list
python bench/run_bench.py --config actual            # todas las teselas
python bench/run_bench.py --config montana_axelsson --tiles 4515
python bench/run_bench.py --rescore bench/results/<archivo>.json   # recalcular métricas sin reprocesar
```

Cada tesela se procesa **desde la nube con todas las clases a 1** (el ruido de la referencia no se filtra hacia el resultado), y luego pasa por `clean_noise` → `classify_ground` (configuración de `configs.json`) → MDT TIN a 1 m. La referencia es el MDT TIN a 1 m del suelo del CNIG, generado con el mismo proceso. La nube en bruto, el ruido y el MDT de referencia se guardan en la caché (`cache_dir`).

## Métricas

- **Clasificación**, punto a punto con emparejamiento por (GpsTime, X, Y):
  - tipo I, tipo II, kappa y MCC, en total y por tramo de pendiente: 0–15, 15–50, 50–100, 100–150 y >150 %. La pendiente de cada punto sale del MDT de referencia.
  - porcentaje de cada clase de referencia que acabó como suelo.
  - ruido de la referencia (7/18) tomado como suelo, con su altura sobre el MDT de referencia.
  - altura del tipo II sobre el MDT de referencia (`tipo_II_altura`), en tramos ≤ 0,3 / 0,3–1 / > 1 m, global y por pendiente, con la clase de origen en la referencia. El tramo ≤ 0,3 m es mayormente hierba, dentro del ruido entre pasadas; lo que produce picos en el MDT es el tramo > 1 m.
- **MDT**:
  - sesgo, mediana, RMSE, NMAD, p95 |dz|, máximo, y porcentaje de área con |dz| > 0,5 m y > 1 m.
  - desgloses: total, interior (sin 25 m de borde), borde, por pendiente y por cobertura (abierto o bosque).
  - en pendientes de más del 100 %, el error horizontal equivalente |dz|/tan α.
  - las 15 peores celdas.

## Línea base oficial

**Vigente desde H28: `results/20261019_101343_actual.json`** (commit `12cf3a8`, árbol limpio). Antes de H28, la nube clasificada se escribía con otro offset y desplazaba todas las X −0,5 mm.

Comparada con la base anterior (211331, que sigue en la tabla de abajo):
- la clasificación es idéntica;
- los agregados del MDT interior cambian ≤ 0,2 mm (sesgo, NMAD, p95), y como mucho 1,3 mm en un tramo de pendiente (RMSE con > 150 % en 4515);
- 4512 gana 18 celdas válidas;
- por celda, el 0,2 % (4512) y el 0,8 % (4515) de las celdas cambian más de 1 mm, con un máximo de 0,36 m y 4,9 m en paredones: medio milímetro cambia la triangulación del TIN.

Como algún valor supera 1 mm, la base se reemitió. Para las vecinas de Axelsson, E0 y la prueba de Zaragoza vale la base anterior, 211331.

### Base anterior a H28: `results/20261016_211331_actual.json`

Commit `537eab1`, árbol limpio. Es la referencia de las vecinas de Axelsson, E0 y la prueba de Zaragoza.

| Tesela | Kappa | Interior: p95 | > 1 m | Cobertura | Medidas: celdas / p95 | Interpoladas: celdas / p95 / > 1 m | Tipo II h > 1 m (bilineal) |
|---|---|---|---|---|---|---|---|
| 4512 | 0,833 | 0,335 m | 0,56 % | 98,0 % | 659 653 / 0,170 m | 224 785 / 0,616 m / 1,54 % | 734 |
| 4515 | 0,867 | 0,368 m | 1,75 % | 99,9 % | 741 389 / 0,167 m | 160 645 / 1,303 m / 6,61 % | 2 601 |

Frente a la anterior (201040), H20 deja idénticas la clasificación y las celdas medidas. Interpola 24 435 celdas de muestreo (4512) que la fusión de componentes enmascaraba: la cobertura sube de 95,3 a 98,0 % y el p95 interior total, de 0,312 a 0,335 m. **Las métricas del MDT se leen junto con la cobertura y la división medidas / interpoladas.**

### Línea base desde H11 (anterior a H20)

`results/20261016_201040_actual.json` (rejilla anclada, commit `6e05676`, árbol limpio). Coincide campo por campo con `20261016_193324_actual.json`. Clasificación idéntica a la anterior:

| Tesela | Kappa | Tipo I | Tipo II | Interior: sesgo | NMAD | RMSE | p95 | > 1 m | Máx. | Tipo II h > 1 m |
|---|---|---|---|---|---|---|---|---|---|---|
| 4512 | 0,833 | 16,1 % | 2,8 % | −0,030 m | 0,030 m | 0,186 m | 0,312 m | 0,45 % | 10,0 m | 810 |
| 4515 | 0,867 | 13,5 % | 2,0 % | −0,075 m | 0,021 m | 0,779 m | 0,365 m | 1,73 % | 30,7 m | 2 910 |

Rendimiento de referencia (3b, `results/20261016_195932_perf.json` y `20261016_200549_perf.json`): ruido + suelo + MDT en 129–131 s por tesela de 1 km², con 2,1–2,3 núcleos de 16 en promedio y 4,0–4,6 GB de RAM pico.

### Línea base anterior (sin rejilla anclada)

**`results/20261016_152637_actual_rescored.json`**, aceptada por la dirección técnica el 2026-10-16 (sin campo `commit`). Configuración `actual`: perfil automático, que es `montana` en ambas teselas, con el detector de ruido anterior (PDAL `filters.outlier` + ELM).

| Tesela | Kappa | Tipo I | Tipo II | Interior: sesgo | NMAD | RMSE | p95 | > 1 m | Máx. |
|---|---|---|---|---|---|---|---|---|---|
| 4512 (calibración) | 0,833 | 16,1 % | 2,8 % | −0,031 m | 0,031 m | 0,19 m | 0,32 m | 0,51 % | 8,4 m |
| 4515 (prueba) | 0,867 | 13,5 % | 2,0 % | −0,074 m | 0,022 m | 0,78 m | 0,37 m | 1,73 % | 30,1 m |

Criterios de la fase 2 en 4515, interior:
- \|sesgo\| ≤ 0,05 m
- NMAD ≤ 0,15 m (es el único que se cumple)
- p95 ≤ 0,30 m
- área con > 1 m ≤ 0,1 %
- máximo ≤ 3 m fuera de escarpes documentados
- kappa ≥ 0,90
- en pendientes de más del 100 %, error horizontal p95 ≤ 1,0 m

### Rejilla anclada (H11)

Desde H11, todos los rásteres de una nube usan una rejilla anclada a múltiplos de la resolución: con 1 m, la esquina queda en 260000,0 y los centros de celda en 260000,5. Antes la rejilla salía de la extensión de los puntos: tenía 1001 × 1001 celdas, esquina en 259999,5 y medio píxel de diferencia entre el TIN y `writers.gdal`.

El arnés falla si el MDT propio y el de referencia no tienen la misma transformación y el mismo tamaño. El MDT de referencia se cachea como `<tesela>_ref_dtm_1m_anclado.tif`. Para re-puntuar resultados anteriores a H11 hay que pasar `--allow-grid-mismatch`.

Efecto, con la misma configuración `actual` (`results/20261016_193324_actual.json` frente a la línea base):

| Tesela | Clasificación | Interior: p95 | RMSE | > 1 m | Máx. | Tipo II h > 1 m | Pozos h < −1 m |
|---|---|---|---|---|---|---|---|
| 4512 | idéntica | 0,322 → 0,312 | 0,193 → 0,186 | 0,51 → 0,45 % | 8,4 → 10,0 | 1 064 → 810 | 1 187 → 1 218 |
| 4515 | idéntica | 0,368 → 0,365 | 0,782 → 0,779 | 1,73 → 1,73 % | 30,1 → 30,7 | 3 812 → 2 910 | 2 397 → 2 497 |

Las métricas que miden la altura de cada punto sobre el MDT de referencia, como el tipo II con h > 1 m y los pozos, toman la celda más cercana. Por eso cambian hasta un 24 % solo por desplazar la rejilla medio píxel: en un escarpe del 200 %, 0,5 m en planta equivalen a 1 m en altura. **Toda comparación con estas métricas debe hacerse con la misma rejilla**, y conviene pasar a interpolación bilineal.

## Decisiones respaldadas por mediciones

- **La clase 12 del PNOA (solape) se conserva como candidata a suelo**, una vez limpia de ruido (decisión H6). Se midió el desfase vertical entre las pasadas 341 y 342 sobre suelo llano (pendiente < 10 %, celdas de 1 m con ≥ 3 puntos por pasada): mediana −0,8 cm en 4512 y −1,0 cm en 4515; NMAD 1,8 y 1,6 cm; RMSDz 2,5 y 2,2 cm; p95 5,0 y 4,4 cm (7 881 y 15 550 celdas). Queda por debajo del límite de 5 cm. El CNIG manda la segunda pasada a la clase 12, sin depurar.
- **No hay filtro por intensidad** (decisión H10). El ruido del CNIG que aceptamos como suelo son, en su mayoría, retornos débiles bajo vegetación: entre el 83 y el 89 % está a ±0,3 m del MDT del CNIG. Para atrapar el 38 % de esos puntos con la intensidad se perdía un 2,8 % de suelo bueno. Solo los pozos de más de 1 m (`pozos_bajo_1m`) deben tender a 0.

## Refinamiento Axelsson: EXPERIMENTAL, vetado (vía cerrada)

`refine_algorithm="axelsson"` (densificación progresiva del TIN) queda como opción **experimental y vetada**: no se asigna a ningún perfil, no se recomienda para entregables, y `AXELSSON_DEFAULTS` no cambia. Cerrado por la dirección técnica el 2026-10-16.

**Regla de elección** (declarada antes de ver los datos):
- **Veto:** se descarta toda configuración cuyo tipo II con h > 1 m sobre el MDT de referencia (interpolación bilineal, H16) supere 1,05 × el de la línea base en cualquiera de las dos teselas.
- **Minimax sobre el MDT:** entre las que pasan el veto, gana la que tenga el mejor peor caso de las dos teselas en p95 interior y % de celdas > 1 m.

### Barrido y vecinas

- **Barrido offline:** `threshold` {0,15; 0,25; 0,35} × `slope_k` {0; 0,25; 0,5; 0,75} (`results/20261016_190545_axelsson_barrido.json`). Todas las configuraciones vetadas; la malla fue monótona.
- **Vecinas de la mejor (0,15 / k 0)** con el arnés oficial, frente a la base `20261016_211331_actual.json` (`results/20261016_axelsson_vecinas.json`).

Tipo II con h > 1 m, 4512 / 4515:

| Configuración | Total | Pendiente ≤ 100 % | Pendiente > 100 % |
|---|---|---|---|
| base | 734 / 2601 | 494 / 345 | 240 / 2256 |
| 0,15 / k 0 | 2790 / 9172 (+280 / +253 %) | 1728 / 1270 | 1062 / 7902 |
| 0,15 / k 0,25 | 3268 / 11072 (+345 / +326 %) | 1962 / 1491 | 1306 / 9581 |
| 0,25 / k 0 | 3447 / 10381 (+370 / +299 %) | 2183 / 1501 | 1264 / 8880 |
| 0,15 / k 0,5 | 3715 / 12159 (+406 / +367 %) | 2227 / 1708 | 1488 / 10451 |

MDT interior, base → 0,15/k0:
- p95 total: 0,335 → 0,281 m / 0,368 → 0,257 m;
- celdas medidas: p95 0,170 → 0,186 / 0,167 → 0,164;
- celdas interpoladas: p95 0,616 → 0,516 / 1,303 → 1,651.

La mejora del p95 total viene sobre todo de interpolar menos celdas (44 000 menos en 4512), no de mejores cotas. En 4512 las celdas medidas empeoran, porque entra suelo falso; en 4515 empeoran las interpoladas que quedan. El refinado pasa de unos 6 s a unos 42–46 s.

### Desglose por componente

`results/20261016_axelsson_desglose.json`, arnés oficial. Tipo II con h > 1 m, 4512 / 4515:

| Corrida | Total | Pendiente ≤ 100 % | Pendiente > 100 % |
|---|---|---|---|
| 0,15 / k 0 completo | 2790 / 9172 | 1728 / 1270 | 1062 / 7902 |
| D1: sin densificar | 3215 / 10855 | 1956 / 1482 | 1259 / 9373 |
| D2: D1 con la semilla en el mínimo de la celda (`seed_rank = 0`) | 2145 / 9399 | 1018 / 914 | 1127 / 8485 |
| D3: 0,15 / k 0 con el mismo ángulo en ladera que en llano (6°) | 2770 / 9206 | 1729 / 1278 | 1041 / 7928 |

### Conclusiones

1. **La densificación no genera los picos:** sin ella (D1) hay más. El ángulo de 20° en ladera tampoco (D3 = completo).
2. **`seed_rank = 1` aporta la mitad del exceso en terreno con pendiente ≤ 100 %.** `seed_rank = 0` lo reduce a la mitad (D2), pero la configuración sigue vetada (×2,9 / ×3,6 en total).
3. **El resto sale del TIN de semillas y de su evaluación**, que sin densificar ya acepta como suelo más vegetación que la envolvente. En los paredones (pendiente > 100 %) manda la regla de varios modelos: un punto solo se degrada si todos los modelos lo ven alto.
4. **Hay picos reales también en terreno normal:** con pendiente ≤ 100 %, ×2–3,5 incluso en la mejor variante. El veto no es un artefacto de los paredones.

Los valores de `AXELSSON_DEFAULTS` se ajustaron con estas mismas dos teselas; `results/20261016_190545_axelsson_barrido.json` detalla cada cambio frente a la especificación.

## E0: salvaguarda de escarpes en la envolvente — EXPERIMENTAL, vetado

`ground.ENVELOPE_DEFAULTS["steep_keep"]` (o `refine(envelope_steep_keep=s)`): donde la pendiente local de las semillas supera *s*, el refinado por defecto no degrada el suelo que aceptó SMRF. La pendiente local es la media 3×3 del |gradiente| de la rejilla de semillas, no la faceta del TIN: en un talweg, la faceta que cruza la V sale casi horizontal. Queda **desactivada**.

Criterios, declarados antes de correr:
- tipo I con pendiente > 100 %: al menos −15 pp en las dos teselas;
- veto: tipo II con h > 1 m a no más de +5 % sobre la base;
- error horizontal p95 (pendiente > 100 %), % de celdas > 1 m y celdas medidas: que no empeoren;
- tiempo: como mucho +15 s.

Resultados en `results/20261016_e0.json`, frente a la base 211331 (4512 / 4515):

| | Base | *s* = 1,0 | *s* = 1,5 |
|---|---|---|---|
| Tipo I, pendiente 100–150 % | 44,6 / 42,0 % | 36,7 / 25,6 % | 43,6 / 35,0 % |
| Tipo I, pendiente > 150 % | 65,7 / 73,6 % | 47,2 / 44,6 % | 60,5 / 52,7 % |
| Tipo II con h > 1 m | 734 / 2601 | 2952 / 17 126 (+302 / +558 %) | 856 / 10 758 (+17 / +314 %) |
| Celdas medidas con > 1 m | 0,22 / 0,70 % | 0,32 / 1,17 % | 0,23 / 0,97 % |
| Error horizontal p95 (pendiente > 100 %) | 1,14 / 1,83 m | 1,32 / 1,82 m | 1,16 / 1,76 m |

Recupera suelo en los paredones, pero conserva la vegetación que SMRF aceptó allí: en 4515 con 1,0, el tipo II con h > 1 m es de 11 863 puntos de clase 4 y 4121 de clase 5, frente a 2018 y 433 en la base. **En los paredones, la geometría sola no separa el suelo de la vegetación.**

## Prueba independiente 2: Lleida, PNOA Cataluña 2022, tesela 299-4610

Llano, 8,7 pts/m², 2,4 % de clase 6, con un puente (clase 17). Las variantes se declararon antes de procesar (`bench/datasets_holdout.json`). V2 y V2-ag no aplican, porque el barrido de llano no dio ganadora.

El intento 1 se abortó sin métricas por H28: la nube clasificada desplazaba las X −0,5 mm y la rejilla salía con una columna de más. El intento 2 se corrió una sola vez, con el código de la base reemitida.

| | V1: llano actual | V1-ag: con `classify_above_ground` (flujo real) |
|---|---|---|
| Kappa / tipo I / tipo II | 0,666 / 18,0 % / 1,6 % | igual |
| Tipo I por pendiente (0–15 / 15–50 / 50–100 %) | 15,8 / 34,8 / 34,5 % | igual |
| Tipo II con h > 1 m | 148 (0,8 % del tipo II) | igual |
| Clase 6 tomada como suelo | 6,4 % | igual |
| Edificios, tipo I / tipo II dentro (fuera) | 23,0 / 5,6 % (17,9 / 1,6 %) | igual |
| MDT interior: p95 / > 1 m / máx. | 0,218 m / 0,63 % / 10,2 m | 0,224 m / 0,70 % / 10,2 m |
| Celdas medidas: p95 / > 1 m | 0,091 m / 0,38 % | igual |
| Celdas interpoladas: n / p95 / > 1 m | 139 044 / 0,638 m / 2,0 % | 151 436 / 0,651 m / 2,3 % |
| Cobertura interior / sin dato bajo edificios | 98,3 % / 36 % | 99,7 % / 2,9 % |
| Tiempo | 48 s | 198 s (`classify_above_ground`: 150 s) |

Lectura:
- **El perfil `llano` pierde mucho suelo en esta tesela:** el tipo I es del 15,8 % incluso con pendiente < 15 %, frente al 8,3 % de Zaragoza y el 5,5 % de Huesca. Confirma H26 en datos independientes.
- **Las celdas medidas siguen siendo buenas:** p95 de 9 cm.
- **El 6,4 % de la clase 6 entra como suelo**, frente al 1,2 % de Zaragoza.
- **Con `classify_above_ground`**, bajo los edificios se interpola (sin dato: del 36 % al 2,9 %) a costa de unas 12 000 celdas interpoladas más, con p95 de 0,65 m. Pero es lento: 150 s en 8,7 M de puntos.

## E-seed (H30): semilla robusta en la envolvente — vetado

H30: el ruido bajo sin marcar hunde la envolvente, porque su semilla es el mínimo de la celda, y el refinado recorta suelo bueno en llano. E-seed usa como semilla el 2.º punto más bajo (`ENVELOPE_DEFAULTS["seed_rank"] = 1`) y no cambia nada más. Bases con el código posterior a H28: `results/20261019_101343_actual.json` (4512 y 4515) y `results/20261019_103654_actual.json` (4614 y 4667). Resultado: `results/20261019_104253_eseed_rank1.json`. Veto con la regla nueva (base × 1,05 + 20 por km²):

| Tesela | Veto (tipo II con h > 1 m) | Kappa | Tipo I | Tipo I, pendiente 0–15 % | Suelo de SMRF que quita el refinado |
|---|---|---|---|---|---|
| 4512 | 734 → 1441 (límite 791) | 0,833 → 0,842 | 16,1 → 12,8 % | 14,2 → 10,7 % | 30,5 → 25,8 % |
| 4515 | 2601 → 3726 (límite 2751) | 0,867 → 0,889 | 13,5 → 9,5 % | 8,8 → 5,4 % | 21,5 → 16,5 % |
| 4667 | 56 → 132 (límite 79) | 0,767 → 0,802 | 5,5 → 4,3 % | 4,0 → 3,0 % | 8,7 → 7,3 % |
| 4614 | 136 → 210 (límite 163) | 0,787 → 0,818 | 10,6 → 8,5 % | 8,3 → 6,3 % | 13,7 → 10,8 % |

**Vetado en las 4 teselas.** Recupera suelo en todas, pero acepta más vegetación de más de 1 m. Además, en cada tesela empeora algo del MDT: las celdas medidas en 4512, las interpoladas en 4515 y las dos en 4614 y 4667. La opción queda EXPERIMENTAL y desactivada.

## Datos DJI reales (OpenTopography): T1–T4

Resumen en `results/20261019_dji_validacion.json`. Es concordancia con los productos de los autores, no exactitud: no hay puntos GNSS independientes.

- **T1, escala.** Con la nube L1 completa (134 M de puntos, ~45 GB estimados frente a 16,2 GB disponibles), la guardia de RAM se niega en 0,1 s sin leer los puntos. La densidad del centro es mayor que la media (938–1536 pts/m² frente a 563 de media). Recorte de 160 × 160 m (39,3 M de puntos): `process_terrain` en 335 s, 3 núcleos de media, **RAM pico de 11,6 GB = 318 B/punto**. Elige el perfil `llano`, con un 11,9 % de multirretorno: no lo confunde con fotogrametría (H27).
  - Con 190 m, la guardia de `process_terrain` pasó por poco, pero tras la limpieza de ruido `classify_ground` se negó y se perdió un paso. Requisito para F3d: decidir el teselado al principio, con margen.
- **T2, clasificación frente a la de los autores.** Tipo I del **62 %** y tipo II prácticamente nulo con las clases 5/6 (0,1 %). El 14,8 % de su clase 1 lo tomamos como suelo, pero el 99,9 % de esos puntos está a ≤ 0,3 m de su MDT. Causa (**H31**): SMRF acepta 21,9 M puntos y el refinado de 0,10 m quita 17,1 M (el 78 %). A ~1500 pts/m², el mínimo de una celda de 2 m es el extremo de ~1200 puntos y hunde la envolvente: es H30 amplificado por la densidad.
- **T3, MDT de 2024 con hojas frente al MDT de 2026 sin hojas de los autores**, en terreno estable: 22 297 celdas de 0,5 m con suelo de los autores, sin cauce y con |2024 − 2026| < 5 cm. En las celdas medidas: sesgo −0,8 mm, NMAD 3,9 cm, p95 8,0 cm y 0 % > 0,3 m. En las interpoladas: sesgo −9,7 cm, p95 22 cm y 0,7 % > 0,3 m. Pese al tipo I del 62 %, quedan unos 84 puntos de suelo por celda y el MDT a 0,5 m no se resiente. La máscara de estabilidad quita el 48 % de las celdas: hay sesgo de selección hacia el terreno abierto.
- **T4, Eaton (Zenmuse L2, sin clasificar, ladera quemada).** `heights` = `otra_gravedad` (NAVD88, cabecera de WhiteboxTools); perfil `montana` (pendiente mediana del 34 %); `process_terrain` en 119 s; 77 % de celdas medidas, 20 % interpoladas y 3 % enmascaradas; `escarpe_revision` marca 46 zonas (6,6 % del área).

## Indicador escarpe_revision (H15, limitación conocida)

`create_surface` marca en la capa `escarpe_revision` del GPKG de huecos las zonas que cumplen todo esto:
- pendiente > 1, tomando la mayor entre la del MDT y la de la superficie de mínimos de los últimos retornos con mediana 3×3;
- densidad de suelo propia por debajo de 0,5 veces la mediana;
- 25 m² o más;
- **desnivel del MDT ≥ 3 m** dentro de la zona;
- fuera de la huella de la clase 6 más 2 m, si la nube trae edificios clasificados.

El desnivel separa los paredones de los bordes de tejado. La anchura no sirve: con pendiente > 1 solo se marca la cara, una banda de 1–2 m en los dos casos.

**El umbral de 3 m se eligió mirando las tres teselas, 4512, 4515 y Zaragoza:** es un indicador de revisión, no una métrica de exactitud. Con las salidas de la línea base:

| Tesela | Zonas | Área | Celdas con error > 1 m cubiertas | Celdas con error > 2 m cubiertas |
|---|---|---|---|---|
| 4512 | 101 | 0,54 % | 15 % | 48 % |
| 4515 | 277 | 3,0 % | 52 % | 71 % |
| Zaragoza (sin clase 6 en el arnés) | 37 | 0,55 % | 9 % | 17 % |

Sin el filtro de desnivel, Zaragoza daba 357 zonas, casi todas bordes de tejado. El indicador **no marca todos los errores grandes**: el resto son vegetación tomada como suelo o huecos interpolados, que declara `*_confianza.tif`.

## Prueba independiente (holdout): Zaragoza, PNOA Aragón 2023, tesela 671-4614

Llano periurbano, 6 M puntos, 8,5 % de edificios, una sola pasada. Variantes declaradas antes de procesar (`bench/datasets_holdout.json`, fuera de git). Se ejecutó **una sola vez** (commit `bc2b30b`, árbol limpio) y no se reajusta nada a partir del resultado. V2 y V4 **no aplican**: ninguna variante pasó los criterios (Axelsson y E0 vetados; H15 cerrado).

| | V1: perfil automático («llano») | V3: perfil urbano elegido a mano |
|---|---|---|
| Kappa / tipo I / tipo II | 0,787 / 10,6 % / 1,0 % | 0,830 / 6,9 % / 4,7 % |
| Tipo I por pendiente (0–15 / 15–50 / 50–100 %) | 8,3 / 34,5 / 38,8 % | 4,9 / 26,6 / 32,3 % |
| Tipo II con h > 1 m | 136 | 298 |
| MDT interior: p95 / > 1 m / máx. | 0,151 m / 0,21 % / 4,7 m | 0,122 m / 0,33 % / 6,9 m |
| Celdas medidas / interpoladas: p95 | 0,044 / 0,638 m | 0,053 / 0,665 m |
| Cobertura interior | 93,9 % | 94,1 % |
| Edificios (clase 6 + 2 m): tipo I / tipo II dentro | 12,7 / 1,1 % (fuera: 10,5 / 1,0 %) | 7,6 / 2,0 % (fuera: 6,8 / 4,9 %) |
| Clase 6 tomada como suelo | 1,2 % | 2,0 % |
| MDT sin dato bajo edificios (propio / referencia) | 73 / 0 % | 70 / 0 % |
| Error horizontal p95 (pendiente > 100 %) | 1,09 m | 1,06 m |
| Refinado: suelo de SMRF quitado | 590 k de 4,33 M (13,6 %) | 362 k de 4,36 M (8,3 %) |

Lectura:
- **Las celdas medidas son muy buenas** (p95 de 4–5 cm). El tipo I se concentra en los taludes y terraplenes del periurbano (pendiente del 15–100 %). En el perfil `llano`, SMRF usa slope 0,10, y el refinado, un umbral de 0,10 m, que recortan esos taludes.
- **El perfil `urbano`, elegido a mano, concuerda más** (kappa 0,83 frente a 0,79) y pierde menos suelo, a cambio de más tipo II. El 96 % de ese tipo II está a ≤ 0,3 m.
- **Los edificios no se toman como suelo** en ninguno de los dos perfiles (1–2 % de la clase 6). El MDT deja sin dato el 70–73 % de la huella de los edificios, porque el arnés no ejecuta `classify_above_ground`: sin clases 3–6, esas oclusiones son `ocluido_sin_clasificar` y se enmascaran con `mask_large`. El CNIG interpola bajo los edificios.
- **H13 queda confirmado:** con la nube en bruto, la elección automática da `llano`, no `urbano`.
- **H7 queda confirmado:** `inspect_cloud` informa `crs.vertical = null`, pero no avisa de que el tipo de altura no está declarado.

## Barrido de llano (H26): vetado, limitación documentada

Barrido de `slope` {0,10; 0,15; 0,20} × `refine_threshold` {0,10; 0,15; 0,25} con el perfil `llano`, en 4667 (Huesca) y 4614 (Zaragoza, ya usada como prueba y pasada a calibración). Resultados en `results/20261019_llano_barrido.json`.

**Las 8 alternativas quedan vetadas.** La más cercana, `refine_threshold` 0,15, queda en +23 / +16 % (13 y 22 puntos más sobre bases de 56 y 136). Mejora el tipo I (5,5 → 3,2 % y 10,6 → 7,0 %), pero empeora las celdas interpoladas (> 1 m: 1,46 → 1,67 % y 1,43 → 1,70 %). No es una victoria clara aunque el veto se relajara. Subir el `slope` de SMRF mete bordes de edificios como suelo: el veto sube entre +87 % y +2486 %.

H26 se cierra como limitación documentada, con la opción `refine_threshold=0.15` para el usuario (`docs/parametros.md`). La prueba independiente de Lleida se corre solo con V1 y V1-ag; V2 y V2-ag no aplican.

## Regla de veto para barridos futuros (declarada el 2026-10-19)

Desde ahora, en barridos nuevos (no en los ya hechos ni en Lleida), una configuración queda vetada si

> conteo de tipo II con h > 1 m > base × 1,05 + 20 × área en km²

**Motivo:** en teselas llanas la base es pequeña (56 y 136 puntos por km² en el barrido de llano), y el +5 % equivale a 3–7 puntos, por debajo del ruido de la métrica. El término absoluto de 20 puntos/km² absorbe ese ruido. En montaña, con bases de miles de puntos, apenas cambia nada.

## E-dens (H32) y E-below (H30): EXPERIMENTALES, vetadas (fase de calidad 2, paso 1)

- **E-dens:** semilla de la envolvente = mínimo de una submuestra determinista de 10 puntos por celda (`ENVELOPE_DEFAULTS["seed_cap"] = 10`; hash splitmix64 de GpsTime/X/Y).
- **E-below:** limpieza de semillas al estilo *Below surface* de TerraScan (`below_surface`: k = 25, limit 3, ztol 0,05 m, 2 pasadas).

Protocolo declarado por la dirección técnica el 2026-10-19:
- **eficacia** en 300-4610 (calibración de H30, Cataluña 2022, vecina de Lleida);
- **no regresión** en 4512, 4515, 4614 y 4667;
- gana la variante que pase el veto (regla nueva, `compare_configs.py --veto-abs 20`) en las 5 teselas y más reduzca el tipo I en 300-4610.

Bases: `20261019_101343_actual` (4512 y 4515), `20261019_103654_actual` (4614 y 4667) y `20261019_125254_actual` (300-4610).

| Variante | Veto (conteo / límite) en 4512 · 4515 · 4667 · 4614 · 300-4610 | 300-4610: tipo I total / en 0–15 % | Quita el refinado | MDT medidas p95 · interpoladas p95 / > 1 m |
|---|---|---|---|---|
| actual | 734 · 2601 · 56 · 136 · 159 | 15,72 / 13,66 % | 25,4 % | 0,0836 · 0,528 m / 1,59 % |
| E-dens (`20261019_114753`, `125410`) | **806/791** · **3093/2751** · 70/79 · 157/163 · 171/187 | 9,93 / 7,72 % | 17,4 % | 0,0791 · 0,558 m / 1,80 % |
| E-below (`20261019_115339`, `125524`) | 749/791 · 2675/2751 · 64/79 · **168/163** · 159/187 | 14,59 / 12,44 % | 24,2 % | 0,0814 · 0,538 m / 1,68 % |
| E-dens + E-below (`20261019_131502`) | **833/791** · **3151/2751** · **80/79** · **189/163** · 180/187 | 9,15 / 6,89 % | 16,5 % | 0,0782 · 0,573 m / 1,94 % |

**Veredicto: ninguna gana** (ninguna pasa el veto en las 5).

- E-dens es la más eficaz en 300-4610: reduce el tipo I en llano un 43 %. Pero en las teselas de no regresión añade picos y empeora las celdas interpoladas.
- **E-below no corrige H30 en 300-4610.** El ruido del CNIG (clase 7) tomado como suelo sigue en unos 14 800–15 100 puntos (17,9–18,2 % del ruido de referencia) en las cuatro corridas. Ese ruido está muy cerca del terreno: p50 de −0,14 m y 13 900 puntos a ≤ 0,3 m del MDT de referencia. *Below surface* (ztol 0,05 m, limit 3) no lo distingue del suelo. Es otra forma de H30, no la de pozos profundos.
- El sesgo de población del criterio «interpoladas sin empeorar» (aviso de método a la dirección) sigue sin cambios: el criterio declarado no se ha tocado.

## Árbitro LightGBM (fase de calidad 2, paso 2): EXPERIMENTAL, vetado en la primera corrida

`bench/arbiter.py` (`prepare` → `features` → `ceiling` → `cv`) aplica la especificación de la dirección técnica (docstring del módulo). Validación cruzada dejando fuera un grupo de teselas adyacentes (`datasets.json["pliegues_ml"]`): se entrena con 8 teselas y se puntúa la principal del pliegue. LightGBM es determinista (semilla fija), con 400 rondas, umbral 0,5 y un máximo de 1,5 M de candidatos por tesela.

**Techo (suelo del CNIG dentro de los candidatos, umbral ≥ 99 %): NO se cumple en montaña.**

| Tesela | Techo | Candidatos |
|---|---|---|
| 4512 | 98,45 % | 50 % |
| 262-4512 | 97,44 % | 37 % |
| 4515 | 98,30 % | 39 % |
| 261-4514 | 98,17 % | 33 % |
| 672-4614 · 4614 | 99,15 · 99,68 % | 57 · 80 % |
| 4667 · 715-4667 | 99,84 · 99,77 % | 93 · 86 % |
| 300-4610 · 4610 | 99,45 · 99,55 % | 71 · 84 % |

En montaña, el suelo que falta está sobre todo **por encima** de la superficie de SMRF (p50 2,8–5,3 m; p90 5,7–28 m): son escarpes que SMRF no capta (H15). Alrededor de un tercio está por debajo de −0,5 m. Ni con la banda −1…+5 m se pasa de ~99,1 %. Por eso la corrida es **informativa**.

**Resultado** (`results/20261019_134522_arbitro_lgbm.json`; bases como en el paso 1):

| Tesela | Tipo I | Tipo I en 0–15 % | Tipo I en 100–150 % | Kappa | Veto (límite) | MDT medidas p95 | MDT interpoladas p95 |
|---|---|---|---|---|---|---|---|
| 4512 | 16,1 → 6,11 % | 14,19 → 2,87 % | 44,6 → 34,8 % | 0,833 → 0,913 | **999** (791) | 0,170 → 0,157 m | 0,616 → 0,471 m |
| 4515 | 13,5 → 6,36 % | 8,77 → 1,46 % | 42,0 → 31,6 % | 0,867 → 0,926 | **4811** (2751) | 0,167 → 0,145 m | 1,303 → 1,095 m |
| 4614 | 10,6 → 1,53 % | 8,25 → 0,75 % | 50,7 → 37,1 % | 0,787 → 0,943 | **527** (163) | 0,0441 → 0,0441 m | 0,638 → 0,505 m |
| 4667 | 5,5 → 0,94 % | 4,03 → 0,50 % | 56,2 → 32,1 % | 0,767 → 0,915 | **351** (79) | 0,0321 → 0,0326 m | 0,539 → 0,502 m |
| 300-4610 | 15,7 → 1,56 % | 13,66 → 0,90 % | 41,5 → 26,5 % | 0,766 → 0,928 | **1013** (187) | 0,0836 → 0,0916 m | 0,528 → 0,440 m |

Criterios declarados:

| Criterio | Resultado |
|---|---|
| Veto en todas | NO (en las 5) |
| Tipo I en > 100 % de pendiente ≤ 15 % o −20 pp | NO (−10…−15 pp; solo 4667, −24 pp) |
| Llano de 300-4610 −50 % | SÍ (−93 %) |
| MDT medidas sin empeorar | NO en 300-4610 ni 4667 |
| MDT interpoladas sin empeorar | p95 mejora en todas; > 1 m empeora en 4667 |
| Inferencia < 60 s | NO (84–125 s, casi todo en los rasgos) |

- **Diagnóstico del veto.** Los puntos nuevos de comisión a > 1 m son **vegetación media del CNIG (clase 4) promovida a suelo**, con h sobre la envolvente de p50 1,0–1,25 m.
- Una restricción física, «solo se promueve con h_env ≤ 0,2 m», dejaría el veto en 63 (4667), 147 (300-4610) y 332 (4512) y conservaría el 81–87 % del suelo recuperado. Está deducida **a posteriori** con estos pliegues: no se aplica sin declararla y confirmarla en una evaluación nueva.
- **Importancias** (ganancia media):

  | Rasgo | Ganancia |
  |---|---|
  | h_env | 0,58 |
  | h_smrf | 0,23 |
  | rugosidad | 0,06 |
  | z − zmin a 1 m | 0,02 |
  | Resto | ≤ 0,016 cada uno; NDVI 0,011 |

  El modelo se apoya casi por completo en las alturas sobre las dos superficies. Hay que vigilar el riesgo de que aprenda el estilo de etiquetado del CNIG.
- **Mapas de desacuerdo:** `<caché>/arbitro/<tesela>_desacuerdo.tif`, a 5 m, con dos bandas: tipo I y tipo II en %.

## Exactitud absoluta con datos abiertos (`opendata.py`, preparado, SIN descargar)

Protocolo de la dirección técnica, declarado antes de descargar (`validacion_datos_abiertos.md`, fuera del repo). Pasos: `stage` copia los puntos al destino, `fetch` descarga ventanas de 250 m, `run` reclasifica desde cero, ejecuta `process_terrain` por defecto y `check_accuracy` con todos los puntos.

| Proyecto | Puntos independientes | Ventanas (unidas las solapadas) | Notas |
|---|---|---|---|
| A, Cameron Peak (USGS 3DEP) | 55 NVA + 45 VVA (`va.psv`, pies US → m) | 57 | Referencias LAZz y DEMz del proveedor |
| B, Grand Teton (USGS 3DEP) | 94 NVA + 71 VVA (`usgs_va.gpkg`) | 128 | Referencias LAZz y DEMz |
| C, Sander Farm (DJI L2) | 13 (sin la base DRTK2-BS) | 1 | Informativo (n < 30) |
| D, Hawái (USGS 3DEP `HI_NOAAMauiOahu_2020_B20`) | 148 NVA + 114 VVA (`…_6634.gpkg` y `…_6635.gpkg`; subproyectos D4 y D5 solo por el huso UTM) | 256 de 150 m (regla: un EPT por ventana, el de más puntos) | Prueba independiente de un solo uso, corrida con el código candidato `8f14646`. Se evalúa como un solo proyecto |

- `fetch` mide las 3 primeras ventanas y PARA si la extrapolación pasa de 3 GB por proyecto.
- Los archivos GCP / Control / SurveyControl nunca son puntos de chequeo.
- RMSEV2 se declara «desconocido» mientras no conste en el informe del levantamiento. En ese caso el resultado no es certificable.
- La prueba con un COPC sintético local está en `tests/test_opendata.py`.
- La carpeta de datos es OBLIGATORIA en la variable de entorno `TOPO_MCP_OPENDATA` (no hay ruta por defecto); los datos no van al repositorio.

## F3: rendimiento oficial (2026-10-20): CUMPLE

`process_terrain` (ruido → suelo → MDT 1 m con control de huecos y H31 → curvas → vista), una pasada por tesela, sin otra carga en el equipo, con el código de la base oficial más los arreglos posteriores (`e71deb6`). Resultado: `results/20261020_f3_rendimiento.json`.

| Tesela | Puntos | s/km² | Ruido | Suelo | MDT | Curvas + vista | Resto |
|---|---|---|---|---|---|---|---|
| 4512 (montaña) | 12,7 M | **61,8** | 16,1 | 21,4 | 18,2 | 1,5 | 4,6 |
| 4515 (montaña) | 14,6 M | **67,7** | 18,7 | 21,3 | 21,5 | 1,2 | 5,0 |
| 4667 (llano) | 7,8 M | **60,8** | 7,4 | 19,3 | 27,4 | 3,9 | 2,8 |
| 4614 (llano) | 6,0 M | **44,2** | 5,7 | 16,0 | 15,9 | 3,5 | 3,1 |
| 300-4610 (llano) | 9,0 M | **60,3** | 10,3 | 21,1 | 22,9 | 2,5 | 3,5 |

- **Meta F3, ≤ 90 s/km² con métricas idénticas: CUMPLE** (44–68 s/km²).
- La referencia anterior (`20261016_195932_perf.json`, solo ruido + suelo + MDT) era de 129–131 s.
- Las métricas son las de la base oficial: mismo código y flujo; `process_terrain` en memoria es idéntico al flujo paso a paso (prueba de F3b).

## Estado de F2 al cerrar la fase de calidad 2 (2026-10-20)

Metas de F2 (criterios internos del proyecto para 4515, montaña con bosque a densidad PNOA; no son una norma), frente a la base oficial `20261020_120850`, MDT interior:

| Meta F2 (4515) | Valor | ¿Se alcanza? |
|---|---|---|
| \|sesgo\| ≤ 0,05 m | −0,075 m | NO |
| NMAD ≤ 0,15 m | 0,021 m | SÍ |
| p95 ≤ 0,30 m | 0,368 m | NO |
| Área con \|dz\| > 1 m ≤ 0,1 % | 1,75 % | NO |
| máx. ≤ 3 m fuera de escarpes documentados | 30,7 m (en paredones de `escarpe_revision`) | parcial |
| **kappa ≥ 0,90** | **0,867** | **NO** |

- **La meta F2 no se alcanza con ningún método seguro por defecto.** Lo que se probó y quedó vetado:
  - Axelsson, E0, E-seed, E-below y E-dens, por el veto de picos o por empeorar el MDT;
  - el árbitro LightGBM (kappa 0,91 en validación cruzada y 0,92 en la prueba 3), por el veto y el tipo II en la prueba independiente 3.
- **Los errores que quedan son**, sobre todo:
  - suelo perdido en paredones (H15: techo de candidatos < 99 % en montaña, señalado con `escarpe_revision`);
  - celdas interpoladas bajo bosque denso.
- 4512 no empeora respecto a las bases anteriores.

## Prueba independiente 3: Mollerussa, PNOA Cataluña 2022, tesela 324-4611 (GASTADA el 2026-10-20)

**Una sola corrida**, código `d957b29` con el árbol limpio.
- **V2:** árbitro LightGBM en «modo calidad», con modelo congelado antes de abrir la tesela (SHA256 `e442ff18…5e35`), entrenado con las 10 teselas de los pliegues y τ = 0,15 m.
- **Criterios a–f** declarados por la dirección técnica antes de la prueba.
- Resultado: `results/20261020_134345_prueba3_324-4611.json`.

| Variante | Kappa | Tipo I | Tipo II | Veto | Medidas p95 | Clase 6 como suelo |
|---|---|---|---|---|---|---|
| V1 (actual, perfil llano) | 0,792 | 12,95 % | 0,39 % | 190 | 0,107 m | 1,777 % |
| V2 (árbitro) | **0,920** | **4,20 %** | 1,34 % | 224 | **0,085 m** | 1,764 % |

| Criterio | Resultado |
|---|---|
| a) Veto ≤ 219,5 | **NO** (224) |
| b) Kappa ≥ V1 + 0,03 | SÍ |
| c) Tipo I ≤ V1 − 3 pp | SÍ |
| c) Tipo II ≤ V1 + 0,5 pp | **NO** (+0,95 pp) |
| d) Tipo I en > 100 % ≤ V1 + 2 pp | SÍ (60,4 → 56,8 %) |
| e) Medidas p95 ≤ V1 + 0,5 cm | SÍ |
| e) Interpoladas en las mismas celdas ≤ V1 + 1 cm | SÍ (0,833 → 0,798 m) |
| f) Clase 6 como suelo ≤ V1 + 0,2 pp | SÍ |

- **Veredicto: el árbitro queda VETADO DEFINITIVAMENTE en PNOA** (regla de la dirección técnica). No habrá más intentos sin una prueba independiente nueva y un criterio nuevo declarado antes.
- **Datos de la prueba:** techo de candidatos 98,8 %; inferencia 96 s.
- V1-ag y V2-ag (informativas): la clasificación de suelo es la misma; la cobertura del MDT pasa del 67 al 98 %, porque bajo los edificios se interpola.
- **Corrección de medición:** el desglose `pct_marked_ground_by_ref_class` del arnés no incluía la clase 6, así que el criterio f se recalculó sobre las nubes; desde ahora el arnés la incluye.

## E-dens «auto» en DJI StREAM Lab 2026 (sin hojas): NO APROBADO, queda desactivado

**Protocolo de la dirección técnica** (declarado antes de procesar), con validación «débil» porque es el mismo sitio, sensor y autores:
- recorte de la misma ventana de 160 m de T2 sobre la nube 2026: 43,2 M de puntos, 1 688 pts/m²;
- «actual» frente a E-dens auto;
- referencia: la clasificación 2026 de los autores y su `SL_Spring2026_DTM_final.tif`.

Resultado: `results/20261020_edens_stream2026.json`.

| Criterio | «actual» | E-dens auto | ¿Cumple? |
|---|---|---|---|
| 1. Tipo I reducido ≥ 50 % relativo | 58,4 % | 6,2 % (−89 %) | SÍ |
| 2. Veto (h > 1 m sobre el MDT de los autores) | 0 | 0 (límite 0,5) | SÍ |
| 3. Suelo nuevo a ±0,3 m del MDT 2026 | — | 99,98 % (20,2 M de puntos), 0 % a > 1 m | SÍ |
| 4. p95 de celdas medidas ≤ +1 cm | 0,0855 m | 0,1035 m (+1,8 cm) | **NO** |
| Informativo: interpoladas en las mismas celdas | 0,391 m | 0,236 m | — |

- **Veredicto: no aprobado.** `seed_cap` sigue en None por defecto. El modo «auto» queda disponible como opción EXPERIMENTAL.
- El tipo II, que pasa del 6 al 51 %, no es un error: los autores dejaron como clase 1 unos 20 M de puntos a ras de suelo.
- **Diagnóstico a posteriori, INFORMATIVO (no cambia el veredicto):**
  - El criterio 4 comparó conjuntos de celdas distintos. En las MISMAS 82 908 celdas que ya eran medidas en «actual», el p95 pasa de 0,0855 a 0,1031 m, y el **sesgo con signo, de −0,4 cm a +4,3 cm** (mediana de +0,2 a +4,1 cm). Las 6 878 celdas nuevas tienen un p95 de 0,116 m y un sesgo de −0,7 cm.
  - El empeoramiento NO es un efecto de población: el suelo extra que acepta E-dens queda, de media, ~4 cm por encima de la superficie de los autores (hojarasca o vegetación rasante).
  - Volver a E-dens solo tendría sentido con otra nube DJI clasificada y un criterio y una prueba nuevos, por ejemplo con una corrección de ese sesgo.

## Árbitro LightGBM con τ = 0,15 m (2.ª y ÚLTIMA corrida, 2026-10-20): VETADO por un criterio

Declarado por la dirección técnica: τ = refine_threshold del perfil (0,15 m); un punto que «actual» no tenía como suelo solo se promueve si h_env ≤ τ. Una sola validación cruzada con el código anclado (`647bfce` + `df83108`), frente a la base `20261020_120850`, sin segunda oportunidad. Resultado: `results/20261020_125716_arbitro_lgbm.json`.

| Tesela | Kappa | Tipo I | Tipo I en 0–15 % | Tipo I en 100–150 % | Veto (límite) | Medidas p95 | Interpoladas p95 (mismas celdas) |
|---|---|---|---|---|---|---|---|
| 4512 | 0,833 → 0,898 | 16,1 → 9,3 % | 14,2 → 6,1 % | 44,3 → 43,8 % | 315 (789) | 0,170 → 0,144 m | 0,618 → 0,547 m |
| 4515 | 0,867 → 0,910 | 13,5 → 9,3 % | 8,8 → 3,2 % | 42,1 → 42,4 % | 1702 (2760) | 0,167 → 0,141 m | 1,305 → 1,288 m |
| 4614 | 0,787 → 0,909 | 10,6 → 3,7 % | 8,3 → 1,7 % | 50,4 → 51,6 % | 100 (152) | 0,044 → 0,043 m | 0,638 → 0,617 m |
| 4667 | 0,768 → 0,879 | 5,4 → 2,3 % | 4,0 → 1,3 % | 55,3 → 56,8 % | 57 (81) | 0,032 → 0,030 m | 0,538 → 0,503 m |
| 300-4610 | 0,766 → 0,904 | 15,7 → 4,5 % | 13,6 → 2,6 % | 41,2 → 38,4 % | 143 (192) | 0,084 → 0,081 m | 0,533 → 0,496 m |

Criterios declarados:

| Criterio | Resultado |
|---|---|
| Veto en todas | **SÍ** (además reduce los picos entre −2 y −57 %) |
| Llano de 300-4610 reducido ≥ 50 % | **SÍ** (−81 %) |
| MDT medidas sin empeorar | **SÍ** (mejora en las 5) |
| MDT interpoladas en las mismas celdas sin empeorar | **SÍ** (mejora en las 5) |
| Desviación entre pliegues < 5 pp | **SÍ** |
| **Tipo I en > 100 % de pendiente ≤ 15 % o −20 pp** | **NO** (−2,7…+1,5 pp) |
| Inferencia < 60 s | **NO** (73–108 s, casi todo en los rasgos) |

**Veredicto, según la regla declarada: VETADO.**

- El criterio que falla está ligado por construcción a la limitación H15, ya aceptada: en montaña el techo de candidatos es del 97,4–98,5 %. El suelo de los paredones queda fuera de la banda −0,5…+1,5 m sobre SMRF, y ningún árbitro de esa banda puede recuperarlo.
- Importancias: h_env 0,58, h_smrf 0,23, rugosidad 0,06.

## (ii-b): SMRF por teselas canónicas y TIN con posición general (resuelve L-H33)

**Línea base OFICIAL (desde el candidato v0.4.1, 2026-10-26):** `results/20261026_095616_actual.json`, código `4ea1417` con el árbol limpio, SHA256 `f2071bbc2d00336e6d940d90ec80451f6d168509062308a98570ebc93dfc4651`. Frente a la anterior (`20261020_120850`): 4515, 4667, 4614 y 300-4610 al bit; en 4512, H42-c marca 11 puntos de ruido bajo del CNIG y, por la sensibilidad de SMRF a la entrada de su tesela canónica (H44), cambian 9314 clases en 3 teselas canónicas, sin empeorar ninguna métrica de suelo más de 0,05 pp (tipo I 16,06 → 16,05 %; RMSE del MDT 0,1994 → 0,1989 m).

**Línea base anterior:** `results/20261020_120850_actual.json`, código `647bfce` con el árbol limpio, SHA256 `61a6b3b7c03925b14feeec4adb71d72c2c4240016bf88986fa5bc11e45918257`. Deltas frente a `153724` (el criterio 2 se reevaluó sobre esta base y CUMPLE):

| Tesela | Tipo I | Tipo II | Kappa | Veto (límite) | Medidas p95 | Interpoladas p95 (mismas celdas) |
|---|---|---|---|---|---|---|
| 4512 | 16,05 → 16,06 % | 2,84 → 2,84 % | 0,8334 → 0,8333 | 737 → 732 (794) | 0,1703 → 0,1704 m | 0,6157 → 0,6152 m |
| 4515 | 13,46 → 13,46 % | 2,00 → 2,00 % | 0,8673 → 0,8673 | 2586 → 2610 (2735) | 0,1667 → 0,1670 m | 1,2929 → 1,2984 m |
| 4667 | 5,44 → 5,44 % | 1,08 → 1,08 % | 0,7676 → 0,7677 | 56 → 58 (79) | 0,0321 → 0,0321 m | 0,5383 → 0,5383 m |
| 4614 | 10,57 → 10,57 % | 1,00 → 1,00 % | 0,7872 → 0,7871 | 135 → 126 (162) | 0,0440 → 0,0440 m | 0,6378 → 0,6375 m |
| 300-4610 | 15,70 → 15,70 % | 1,04 → 1,04 % | 0,7659 → 0,7659 | 158 → 164 (186) | 0,0836 → 0,0836 m | 0,5289 → 0,5316 m |

**H31 revalidado con la perturbación de 1 µm:** 0 celdas sin marcar cambian más de 0,1 m en 4515, 4512 y 300-4610. Se marca el 0,128, 0,093 y 0,037 % de las celdas.

**Criterio 1, reformulado por la dirección técnica:** «sin cambio en la entrada, sin cambio fuera del radio de contexto (10 m) del refinado y del TIN». Se cumple exacto. **L-H33: RESUELTO.**


- **SMRF y PMF:** siempre por teselas de una red ABSOLUTA (múltiplos en el CRS), con buffer B = máx(50 m, 2·window). La red es de 500 m hasta 100 pts/m²; desde H37 (2026-10-22), con nubes densas baja a 250, 125 o 62,5 m según la densidad de cabecera. Cada punto toma la clase de la tesela cuyo núcleo lo contiene (`eng.run_canonical`).
- **F3d:** agrupa teselas canónicas. Lado múltiplo de la red, bordes en múltiplos absolutos y buffer ≥ B.
- **TIN del MDT** (y su detección de H31): perturbación determinista de ±1 µm por punto (`ground.tin_points`). Con coordenadas cuantizadas a 1 cm hay cuadriláteros exactamente cocirculares, y el Delaunay de PDAL los resolvía según el orden de inserción: quitar puntos cambiaba celdas a cientos de metros.
- **Criterios de la dirección técnica** (declarados antes de medir):
  1. **Invariancia en 4512** (recortes W y S de 0,25, 0,5 y 1,3 m; perfiles montaña y fotogrametría; teselas cuyo núcleo + buffer no toca el recorte):
     - **fuera de una franja de 10 m junto a las teselas tocadas, 0 puntos con clase distinta y 0 mm de ΔMDT en los 9 recortes;**
     - dentro de esa franja, como mucho 3 puntos y 14 celdas (máx. 0,46 m). Es el alcance del refinado y del TIN globales desde la tesela que el recorte sí cambió. No depende del buffer de SMRF.
     - Al pie de la letra («0 en toda tesela no tocada»), **no se cumple**; lo decide la dirección técnica.
     - F3d frente a la nube entera: **idénticos** (clase y MDT), con prueba automática y una nube que cruza una frontera canónica. Corrección del 2026-10-22 (H38): idénticos en el interior. En el borde EXTERIOR de la nube pueden cambiar de 0 a 3 puntos a ≤ 0,03 m del borde y 1 celda, también con 500 m; la prueba con la semilla 4 pasaba por casualidad.
  2. **Calidad frente al CNIG, en las 5 teselas de la base: cumple.**
     - kappa ±0,0001; tipo I y II ±0,01 pp; pasa el veto; p95 medido ±0,1 mm;
     - interpoladas en las mismas celdas: p95 de −0,5 a +5,5 mm.
  3. **Costuras: cumple.** Tasa de celdas medidas con más de 0,15 m de diferencia en la franja de ±5 m de las fronteras canónicas, frente al interior: cociente de 0 a 1,76 (máximo admitido, 2). Sin costura visible en el MDT sombreado de 4512 (`iib_costura_4512.png`, fuera del repositorio).
  4. **Tiempo: cumple.** `classify_ground` en 4512 pasa de 24,2 a 25,5 s (+5 %). `create_surface` baja de 36,2 a 32,2 s.
  5. **Pruebas: cumple.** B según la ventana del perfil; cada punto en un único núcleo; determinismo; nube mixta (candidatos, 7 y 18) idéntica a la referencia; orden comprobado tras cada tesela.

## H31: TIN inestable marcado (commit propio, tras H33)

**Criterio de la dirección técnica:** con una perturbación de 0,5 mm, el MDT cambia menos de 0,1 m en las celdas NO marcadas. La base no empeora más de 1 mm en los agregados.

- **Primer diseño, (a) + (b): RECHAZADO por las mediciones.**
  - (a) Mediana de la Z de la celda en pendientes > 100 % con suelo propio: empeora las celdas medidas de 4515 (p95 de 0,1667 a 0,1777 m; > 1 m de 0,698 a 0,792 %), porque en pendiente la mediana está sesgada respecto al centro de la celda.
  - (b) Dos TIN con perturbaciones opuestas: se escapan celdas; quedan 64 en 4515 y 33 en 4512 sin marcar que cambian más de 0,1 m.
- **Diseño final: detección geométrica exhaustiva** (`quality.tin_ambiguous_cells`):
  - se recorren todas las aristas interiores del Delaunay de PDAL, que es la misma triangulación del ráster;
  - un cuadrilátero es ambiguo si |incírculo| < k·δ·L³ (δ = 0,5 mm);
  - en los ambiguos se compara la Z de las dos diagonales en los centros de celda, y se marca la celda si difieren más de 0,1 m;
  - k = 4 se fijó en 4515 (k = 4, 8, 16 y 32 cubrían todas las inestables; k = 4 es el que menos marca) y se verificó sin cambios en 4512 y 300-4610.
- **Resultado** (`create_surface` completo con la perturbación de prueba, sobre la base `20261019_153724`):

  | Tesela | Celdas marcadas | Sin marcar con cambio > 0,1 m | Agregados del MDT |
  |---|---|---|---|
  | 4515 | 1 262 (0,126 %) | **0** (máx. 0,100 m) | idénticos |
  | 4512 | 931 (0,093 %) | **0** (máx. 0,099 m) | idénticos |
  | 300-4610 | 355 (0,036 %) | **0** (máx. 0,098 m) | idénticos |

- **Variante «mediana solo en las celdas ambiguas con suelo»** (`H31["median_in_ambiguous"]`): queda **desactivada**. Rompe el criterio: 60 celdas sin marcar cambian más de 0,1 m (hasta 5,1 m), porque el conjunto estabilizado no es el mismo en las dos corridas.
- **Coste** (unos +10 % en `process_terrain`): `create_surface` en 4512 pasa de 23 a 36 s (detección 9 s y relectura 3 s; en `process_terrain` la nube ya está en memoria). Con Qhull eran 63 s; la malla de PDAL es 7 veces más rápida.

## H33: rejillas ancladas a una red fija (commits `e175585` y siguiente)

- **Qué se ancló:**
  - **SMRF, PMF y ELM de PDAL:** dos centinelas en floor(min/celda)·celda, en la misma celda que el punto más al oeste y que el más al sur, con Z = máx + 1000. Nunca son suelo (se comprueba), se quitan y no se escriben (`eng.run_anchored`).
  - **Envolvente y rejilla de 5 m del ruido:** origen floor(min/celda)·celda.
  - **Axelsson:** también anclado, aunque está vetado.
  - **`profiles.choose`:** sigue atado al mínimo de la muestra. Solo alimenta métricas agregadas para elegir el perfil.
  - **CSF no se ancla:** invierte la nube, así que un centinela alto sería el punto más bajo. **CSF no es invariante al recorte.**
- **TIN de semillas de la envolvente:** en coordenadas locales y con una perturbación determinista de 1 µm. Con UTM, Qhull cambiaba ~14 000 puntos en toda la tesela al quitar 0,5 m del borde (precisión). Ahora el refinado cambia **0 puntos a más de 4,9 m** del borde.
- **Limitación aceptada L-H33** (decisión de la dirección técnica: opción (i); los criterios 1 y 2 constan como NO cumplidos): «SMRF de PDAL depende del tamaño de la imagen: ≤ 0,23 % de puntos cambia a más de 100 m del borde con recortes de 0,25–1,3 m; F3d tiene un núcleo al 0,23 %».
  - **Medición del MDT en 4512** (celdas medidas del núcleo; nube entera frente a cada caso):

    | Caso | \|ΔMDT\| p99 | máx. | > 0,15 m |
    |---|---|---|---|
    | (A) recorte W de 1,3 m | 0,020 m | 1,99 m | 0,152 % |
    | (B) F3d | 0,018 m | 2,04 m | 0,163 % |

    No son celdas `tin_inestable`: 0 de 697 en (A) y 9 de 941 en (B).
  - **Se activa el disparador** de la reimplementación de SMRF (> 0,1 % de las celdas medidas del núcleo con más de 0,15 m). Su lugar en la cola lo decide la dirección técnica.
- **Línea base nueva (OFICIAL):** `results/20261019_153724_actual.json`, código `e175585`, SHA256 `8debdf4a53805ed187ad63846600af168a63fb67f9de51c436a24e62d5cb171d`. Contiene las teselas de la base anterior (4512 y 4515) y además 4667, 4614 y 300-4610. Deltas frente a las bases anteriores, sin reajustar ningún parámetro:

  | Tesela | Tipo I | Tipo II | Kappa | Veto (h > 1 m) | MDT medidas p95 | interpoladas p95 |
  |---|---|---|---|---|---|---|
  | 4512 | 16,06 → 16,05 % | 2,83 → 2,84 % | 0,8334 → 0,8334 | 734 → 737 | 0,1704 → 0,1703 m | 0,6163 → 0,6163 m |
  | 4515 | 13,47 → 13,46 % | 2,00 → 2,00 % | 0,8672 → 0,8673 | 2601 → 2586 | 0,1667 → 0,1667 m | 1,3025 → 1,2929 m |
  | 4667 | 5,45 → 5,44 % | 1,07 → 1,08 % | 0,7674 → 0,7676 | 56 → 56 | 0,0321 → 0,0321 m | 0,5385 → 0,5384 m |
  | 4614 | 10,57 → 10,57 % | 1,00 → 1,00 % | 0,7871 → 0,7872 | 136 → 135 | 0,0441 → 0,0440 m | 0,6378 → 0,6378 m |
  | 300-4610 | 15,72 → 15,70 % | 1,04 → 1,04 % | 0,7657 → 0,7659 | 159 → 158 | 0,0836 → 0,0836 m | 0,5276 → 0,5289 m |

- **Criterios de aceptación de la dirección técnica (declarados antes de ver los resultados):**
  1. **Invariancia en 4512: NO SE CUMPLE el «0 a más de 100 m».** Puntos que cambian a más de 100 m de todo borde:

     | Perfil | Recorte | Puntos (%) |
     |---|---|---|
     | montaña | W 0,5 m | 2 599 (0,030 %) |
     | montaña | W 1,3 m | 19 343 (0,226 %) |
     | montaña | S 0,5 m | 4 447 (0,052 %) |
     | montaña | S 1,3 m | 16 375 (0,191 %) |
     | fotogrametría | W 0,25 m | 8 395 (0,098 %) |
     | fotogrametría | S 0,25 m | 12 774 (0,149 %) |

     **Causa: SMRF de PDAL.** Nuestro código da 0. Lo prueban tres cosas:
     - trasladar la nube un múltiplo de la celda da clasificación idéntica (prueba automática);
     - recortar cambia puntos lejanos aunque el origen esté anclado, y algo más cuando el recorte cambia el número de celdas de la imagen;
     - con una caja fija de 4 centinelas o con coordenadas centradas el residuo es exactamente el mismo.

     Es decir: SMRF de PDAL depende del **tamaño de la imagen**. Lo más probable es que sea el desempate entre celdas equidistantes de su relleno por k vecinos, sobre una rejilla regular. Con celda de 0,5 m se comporta igual.
  2. **F3d frente a la nube entera, en 4512:** discrepancia del 0,26 % (antes, 0,37 %). **En el núcleo (a más de 2·ventana = 32 m de la frontera de tesela), 0,225 %: NO SE CUMPLE el < 0,05 %.** La causa es la misma: cada tesela es una imagen de SMRF de distinto tamaño. En la franja, 0,476 %.
  3. **Centinelas: SE CUMPLE, con pruebas automáticas.** Nunca son suelo, nunca salen en la nube y la salida tiene los mismos puntos y los mismos GpsTime. La máscara de candidatos cuenta lo mismo que el `where` de PDAL, incluso con clases 7 y 18, multirretorno y NumberOfReturns=0.
  4. **Rendimiento: SE CUMPLE.** `classify_ground` en 4512 tarda 25,1 s antes y 24,4–25,0 s después. Para ello solo se pasan a PDAL las dimensiones que usa el filtro, y la lectura es con lazrs. La clasificación es idéntica a la de `e175585`, así que la base sigue valiendo.
  5. **Base reemitida una sola vez:** ver la tabla de arriba.


- **Teselado F3d** (`process_terrain`, `tile_size_m=500`, `tile_buffer_m=50`, 4 teselas) frente a la nube entera, en PNOA 4512:
  - mismos 12 683 830 puntos con los mismos enteros;
  - **la clase discrepa en el 0,37 % de los puntos** (suelo↔1, simétrico): 0,55–0,61 % a menos de 50 m de una frontera y 0,15–0,30 % más lejos;
  - frente al CNIG: tipo I 16,06 → 16,07 %, kappa 0,8334 → 0,8334, MDT interior p95 0,3347 → 0,3363 m y cobertura 98,00 → 98,09 %;
  - tiempo: 62 s entera frente a 89 s teselada (pasada del umbral de ruido y reparto).
  - **Corregido durante la verificación:** con un umbral de ruido por tesela, la discrepancia era del 1,5 %. El umbral (media + 2,5σ) y el origen de la rejilla de 5 m son globales en la nube completa, y ahora se calculan así en una primera pasada.
- **H33 (hallazgo): SMRF de PDAL no es invariante a la traslación.**
  - Su rejilla se ancla al mínimo (x, y) de los candidatos: últimos retornos que no son ruido. Un punto de ruido o un retorno que no es el último no lo cambia.
  - Quitar una franja de 0,5 m del borde inferior o izquierdo de 4512 cambia la clase de suelo del **~5 % de los puntos** a más de 100 m del borde. Quitarla del borde superior o derecho, solo el 0,05–0,16 %.
  - El refinado por envolvente también ancla su rejilla de 2 m al mínimo del suelo.
  - Por eso la discrepancia del teselado (0,37 %) está muy por debajo de la inestabilidad propia de SMRF.
  - La equivalencia exacta exige anclar ambas rejillas a una red fija (H11), y eso cambia la línea base: lo decide la dirección técnica.
  - **Ojo, en los diagnósticos:** con `where`, PDAL no conserva el orden de los puntos. Para comparar puntos hay que emparejarlos por (GpsTime, X, Y).

- **Optimización F3a** (ruido paralelo + etiquetas 7/18 + E/S con lazrs + GDAL multihilo), comprobada con `compare_runs.py` entre `20261016_152637_actual_rescored.json` y `20261016_153835_actual.json`: 0 puntos de suelo distintos y 0 diferencias en la unión 7∪18, en las dos teselas. La única diferencia es la nueva etiqueta 18 para el ruido alto. Tiempo de ruido + suelo + MDT por tesela: 4512 de 486 a 172 s; 4515 de 559 a 145 s. La línea base se midió con carga concurrente.

- `check_noise_equivalence.py`: comprueba que el detector de ruido paralelo marca los mismos puntos que PDAL. En 4512 marcaron 661 502 puntos los dos, sin ninguna diferencia, en 12,1 s frente a 222,6 s.
- `check_io_equivalence.py`: comprueba que la E/S con lazrs da datos idénticos a PDAL en todas las dimensiones y conserva el CRS. Lectura de 10,3 a 6,1 s; escritura de 31,0 a 11,5 s.
