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

**Vigente desde H20: `results/20261016_211331_actual.json`** (commit `537eab1`, árbol limpio). Es la referencia para las vecinas de Axelsson, E1/E2 y el holdout.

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

## Refinamiento Axelsson (experimental, sin ganador)

`refine_algorithm="axelsson"` se evaluó con un barrido de `threshold` {0,15; 0,25; 0,35} × `slope_k` {0; 0,25; 0,5; 0,75} en 4512 y 4515 (`results/20261016_190545_axelsson_barrido.json`).

Regla de elección:
- **Veto:** queda descartada la configuración cuyo conteo de tipo II con h > 1 m sobre el MDT de referencia supere 1,05 × el de la línea base en cualquier tesela.
- **Minimax sobre el MDT:** de las que pasan el veto, gana la que tenga el mejor peor caso de las dos teselas en p95 interior y % de celdas > 1 m.

**Ninguna configuración pasa el veto.** La menos vetada (0,15 / k 0) se midió con el arnés oficial (`results/20261016_190337_montana_axelsson.json`):

| Tesela | Kappa | p95 interior | > 1 m | Tipo II con h > 1 m | Refinado |
|---|---|---|---|---|---|
| 4512 | 0,833 → 0,841 | 0,322 → 0,274 m | 0,51 → 0,36 % | 1 064 → 3 742 | ~6 → 41 s |
| 4515 | 0,867 → 0,891 | 0,368 → 0,256 m | 1,73 → 1,54 % | 3 812 → 11 622 | ~7 → 45 s |

- Mejora el MDT en casi todo: p95, sesgo, pozos y roca.
- A cambio, el TIN sube a la vegetación: el tipo II adicional por encima de 1 m es, sobre todo, de las clases 4 y 5 del CNIG.
- Los valores por defecto de `AXELSSON_DEFAULTS` se ajustaron con estas mismas dos teselas; el JSON detalla cada cambio frente a la especificación.
- Queda como opción experimental, sin asignar a ningún perfil.

## Verificaciones de equivalencia

- **Optimización F3a** (ruido paralelo + etiquetas 7/18 + E/S con lazrs + GDAL multihilo), comprobada con `compare_runs.py` entre `20261016_152637_actual_rescored.json` y `20261016_153835_actual.json`: 0 puntos de suelo distintos y 0 diferencias en la unión 7∪18, en las dos teselas. La única diferencia es la nueva etiqueta 18 para el ruido alto. Tiempo de ruido + suelo + MDT por tesela: 4512 de 486 a 172 s; 4515 de 559 a 145 s. La línea base se midió con carga concurrente.

- `check_noise_equivalence.py`: comprueba que el detector de ruido paralelo marca los mismos puntos que PDAL. En 4512 marcaron 661 502 puntos los dos, sin ninguna diferencia, en 12,1 s frente a 222,6 s.
- `check_io_equivalence.py`: comprueba que la E/S con lazrs da datos idénticos a PDAL en todas las dimensiones y conserva el CRS. Lectura de 10,3 a 6,1 s; escritura de 31,0 a 11,5 s.
