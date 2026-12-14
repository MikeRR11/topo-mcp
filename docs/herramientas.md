# Referencia de herramientas

> Archivo generado con `python scripts/gen_tool_docs.py`. No editar a mano.

El servidor expone **36 herramientas**. No hace falta llamarlas directamente: se describe la tarea en lenguaje natural y Claude elige la herramienta y sus parámetros. Esta referencia sirve para saber qué se puede pedir y qué controla cada parámetro.

Unidades: distancias, resoluciones e intervalos en las unidades del CRS (normalmente metros).

## Formatos de nube

| Formato | Extensión | Lector |
|---|---|---|
| LAS / LAZ | `.las`, `.laz` | `readers.las` (lazrs en paralelo cuando se puede) |
| COPC | `.copc.laz` | `readers.copc` |
| E57 (escaneo terrestre) | `.e57` | `readers.e57` |
| Leica PTS | `.pts` | `readers.pts` (1.ª línea con el conteo; x y z intensidad r g b) |
| Leica PTX | `.ptx` | `readers.ptx` |
| BPF | `.bpf` | `readers.bpf` |
| PLY, PCD | `.ply`, `.pcd` | `readers.ply`, `readers.pcd` |
| Texto con cabecera de nombres | `.xyz`, `.txt`, `.csv` | `readers.text` |

**RCP/RCS (Autodesk ReCap) no se puede leer.** RCP/RCS es un formato propietario de Autodesk ReCap. Exporta desde ReCap Pro a E57 (escaneo terrestre: conserva estaciones e intensidad) o a LAS/LAZ, y abre ese archivo.

## Índice

- **Inspección**: [`inspect_cloud`](#inspect_cloud), [`inspect_raster`](#inspect_raster)
- **Preparación de la nube**: [`reproject`](#reproject), [`clean_noise`](#clean_noise), [`thin`](#thin), [`clip`](#clip), [`merge_clouds`](#merge_clouds), [`convert_format`](#convert_format)
- **Clasificación**: [`classify_ground`](#classify_ground), [`classify_above_ground`](#classify_above_ground)
- **Superficies y productos**: [`create_surface`](#create_surface), [`make_contours`](#make_contours), [`export_surface`](#export_surface), [`extract_profile`](#extract_profile), [`cross_sections`](#cross_sections)
- **Calidad del MDT**: [`analyze_gaps`](#analyze_gaps), [`refine_dtm`](#refine_dtm)
- **Cálculos**: [`compute_volume`](#compute_volume), [`compare_surfaces`](#compare_surfaces)
- **Visualización**: [`view`](#view), [`open_in_viewer`](#open_in_viewer)
- **Flujo completo**: [`process_terrain`](#process_terrain)
- **Avanzado y trazabilidad**: [`run_pipeline`](#run_pipeline), [`list_pdal_stages`](#list_pdal_stages), [`job_history`](#job_history)
- **Otras**: [`check_accuracy`](#check_accuracy), [`cross_validate_dtm`](#cross_validate_dtm), [`hydrology`](#hydrology), [`make_report`](#make_report), [`open_dashboard`](#open_dashboard), [`process_batch`](#process_batch), [`qc_delivery`](#qc_delivery), [`register_surfaces`](#register_surfaces), [`spot_heights`](#spot_heights), [`suggest_profile`](#suggest_profile), [`terrain_derivatives`](#terrain_derivatives)

## Inspección

### `inspect_cloud`

Metadatos de una nube de puntos: número de puntos, extensión, CRS, densidad,
dimensiones disponibles y (con full_stats=True, lee todo el archivo) conteo por clase ASPRS.
heights: tipo de altura (elipsoidal, normal_COLGVD2023, geoide_global, otra_gravedad o
no_declarado) con su evidencia y un aviso. Con DJI Terra y sin vertical declarada añade
tipo_probable=elipsoidal (Geoid=Default ⇒ elipsoidal, heurístico); si la cabecera declara la
vertical, manda la cabecera. Con normal_COLGVD2023, heights.modelo_alturas da los metadatos de
QGeoidCOL2023 (Res. IGAC 0515/2026; CC BY 4.0; sigma_zeta = null: no publicada). Solo informa: nunca
asigna ni convierte el tipo de altura; si falta, pregúntalo al usuario.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `full_stats` | sí/no | `False` |

### `inspect_raster`

Estadísticas de un ráster (MDT/MDS): tamaño, resolución, CRS, rango de cotas y celdas sin dato.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |

## Preparación de la nube

### `reproject`

Asigna y/o transforma el sistema de coordenadas.
- assign_crs: declara el CRS real de un archivo que no lo tiene o lo tiene mal (no mueve los puntos).
- target_crs: transforma las coordenadas a otro CRS. Ejemplos: 'EPSG:9377' (MAGNA-SIRGAS Origen
  Nacional), 'EPSG:32618' (WGS84 UTM 18N).
Alturas: 'EPSG:9377+11513' = Origen Nacional + alturas normales COLGVD2023 (cuasigeoide oficial
QGeoidCOL2023, Res. IGAC 0515/2026); requiere la rejilla co_igac_QGeoidCOL2023.tif (ver docs/instalacion.md). Usa un
compuesto solo si conoces el tipo de altura real de la nube. Si cambia el tipo de altura
(elipsoidal <-> normal/ortométrica) y falta la rejilla, falla en vez de dejar Z igual; si la nube
no declara su tipo de altura (CRS 2D), declara primero assign_crs con un CRS 3D (p. ej.
EPSG:4979/20045 para alturas elipsoidales) o compuesto. Con cambio de tipo de altura, antes de
escribir exige que la caja de la nube (en geográficas) quede dentro del área de uso de la operación
de PROJ: fuera de ella PROJ deja Z sin cambiar y sin error (con QGeoidCOL2023, «Colombia - mainland
onshore», lon −79,1 a −66,87 y lat −4,23 a 12,52: San Andrés queda fuera). Tras transformar comprueba que Z cambió.
Si el origen o el destino está en COLGVD2023, vertical.modelo_alturas da los metadatos del modelo
(norma, licencia CC BY 4.0 y atribución, consistencia con GNSS/nivelación, sigma_zeta = null: no publicada).
Plazo de la Res. IGAC 0515/2026: un año contado desde su publicación; vencido, la información oficial de
alturas físicas usa solo QGeoidCOL2023 (mientras tanto, GEOCOL 2004 sigue siendo válido).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `target_crs` | texto (opcional) | — |
| `assign_crs` | texto (opcional) | — |
| `output_format` | `laz` \| `las` \| `copc` | `laz` |

### `clean_noise`

Detecta ruido y lo marca: clase 18 (ruido alto) y 7 (ruido bajo).
- statistical: distancia media a mean_k vecinos > media + multiplier·σ (mismo criterio que
  PDAL, calculado en paralelo con todos los núcleos). Los atípicos por encima de sus vecinos
  van a 18 (aves, nubes, reflejos) y los de abajo a 7 (multitrayectoria).
- radius: menos de min_k vecinos dentro de 'radius' (PDAL, todo a 7).
- low_points: además aplica ELM para puntos aislados por debajo del terreno (7).
- remove=True elimina el ruido en vez de solo marcarlo.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `method` | `statistical` \| `radius` | `statistical` |
| `mean_k` | entero | `8` |
| `multiplier` | número | `2.5` |
| `radius` | número | `1.0` |
| `min_k` | entero | `2` |
| `low_points` | sí/no | `True` |
| `remove` | sí/no | `False` |
| `output_format` | `laz` \| `las` | `laz` |
| `allow_large` | sí/no | `False` |

### `thin`

Submuestrea la nube.
- voxel_nearest: conserva el punto real más cercano al centro de cada vóxel de tamaño 'cell' (recomendado).
- voxel_centroid: idem al centroide.
- poisson: distancia mínima 'cell' entre puntos.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `cell` | número | **obligatorio** |
| `method` | `voxel_nearest` \| `voxel_centroid` \| `poisson` | `voxel_nearest` |
| `output_format` | `laz` \| `las` \| `copc` | `laz` |

### `clip`

Recorta la nube por rectángulo [minx, miny, maxx, maxy] o por polígono WKT (en el CRS de la nube),
y opcionalmente por rango de cotas. outside=True conserva lo de fuera del polígono.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `bounds` | lista de número (opcional) | — |
| `polygon_wkt` | texto (opcional) | — |
| `z_min` | número (opcional) | — |
| `z_max` | número (opcional) | — |
| `outside` | sí/no | `False` |
| `output_format` | `laz` \| `las` \| `copc` | `laz` |

### `merge_clouds`

Une varias nubes en un solo archivo. Todas deben estar en el mismo CRS.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `paths` | lista de texto | **obligatorio** |
| `output_name` | texto | `union` |
| `output_format` | `laz` \| `las` \| `copc` | `laz` |

### `convert_format`

Convierte entre formatos. COPC (LAZ optimizado en la nube) es ideal para QGIS y visores web.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `output_format` | `laz` \| `las` \| `copc` \| `csv` \| `ply` | **obligatorio** |

## Clasificación

### `classify_ground`

Clasifica puntos de suelo (clase 2). Ignora los puntos marcados como ruido (7 y 18).
- profile: 'auto' (por defecto) mide la nube (pendiente, dosel, retornos) y elige el perfil de
  terreno y sus parámetros; también se puede fijar un perfil o 'manual' (valores base).
  Cualquier parámetro indicado explícitamente manda sobre el perfil; los demás (None) salen de él.
  Usa suggest_profile para ver el análisis antes de procesar.
- neighbors / buffer_m (EXPERIMENTAL, desactivado por defecto): con 'auto' se buscan en la
  misma carpeta teselas vecinas que toquen la tesela ampliada buffer_m metros; sus puntos se
  usan como contexto para clasificar el borde y luego se descartan. También admite una lista
  explícita de archivos. En cuadrantes recortados de PNOA, con 50 m de buffer el borde iguala
  al procesamiento completo (0,8 % de discrepancia); falta probarlo con teselas reales
  adyacentes.
- refine_ground (por defecto): tras el filtro, compara cada punto de suelo con la envolvente
  inferior (mínimos por celda de refine_cell m). Los que quedan más de refine_threshold m por
  encima (matorral, hierba densa) pasan a clase 1; los pozos más de pit_threshold m por debajo
  del entorno pasan a ruido (7). En PNOA 4515 (montaña con bosque) quita vegetación baja (tipo
  II de 8,7 % a 2,3 %) pero rechaza suelo en laderas (tipo I de 2,8 % a 9,5 %; el 70 % con
  pendiente > 150 %): revisa los escarpes (diagnostico_H1_4515.md). Usa refine_threshold mayor
  (0,25-0,3) si el suelo real es muy rugoso (pedregales, cultivos en surco).
  En llano con taludes (perfil llano, refine_threshold 0,10), refine_threshold=0,15 recupera
  la mitad del suelo perdido en los taludes (tipo I con pendiente 15-100 %: -7 a -9 pp en PNOA
  Huesca/Zaragoza) a cambio de más vegetación aceptada y peores celdas interpoladas (> 1 m:
  1,46 -> 1,67 %). No es el valor por defecto (bench/results/20261019_llano_barrido.json).
- refine_algorithm (EXPERIMENTAL, no recomendado para entregables): None/'envelope' = el
  refinamiento descrito arriba (por defecto). 'axelsson' = grupos de puntos bajos, prueba de
  pozos con plano local (respeta vaguadas), densificación progresiva del TIN y salvaguarda de
  pendiente. En PNOA (montaña con bosque) baja el p95 del MDT (0,32 -> 0,27 m y 0,37 -> 0,26 m)
  pero triplica el suelo falso a más de 1 m sobre el terreno (vegetación), y es ~7 veces más
  lento. Ver ground.py y bench/README.md.
- last_returns_only (por defecto): solo el último retorno de cada pulso puede ser suelo.
  Es una salvaguarda: en datos PNOA no cambió el resultado (los filtros ya elegían últimos
  retornos), y no resuelve el matorral denso, que suele dar retornos únicos. No afecta a nubes
  de un solo retorno (fotogrametría).
- smrf (recomendado general): cell, slope (pendiente, m/m), window (m), threshold (m), scalar.
  Terreno montañoso: slope 0.3-0.5; urbano con edificios grandes: window 30-40 (window es un radio: cubre
  edificios aislados, en terreno llano, de hasta ~2 × window de ancho).
- csf (Cloth Simulation): csf_resolution (m), csf_rigidness 1=montaña, 2=ondulado, 3=llano; threshold.
- pmf: usa los mismos argumentos que SMRF: cell (cell_size), slope, window (max_window_size)
  y threshold (max_distance). Con los valores por defecto de esta herramienta (0.15, 18, 0.5)
  PMF es mucho más estricto que con los propios de PDAL (slope 1.0, max_window_size 33,
  max_distance 2.5): ajústalos explícitamente y compara con SMRF.
Reproducibilidad (H33): las rejillas de SMRF, PMF, ELM y del refinado se anclan a una red fija
(floor(min/celda)·celda), así que el resultado no depende de dónde empiece el recorte de la nube
salvo un residuo propio de SMRF de PDAL (desempates internos según el tamaño de la imagen; ver
bench/README.md). CSF no se ancla (invierte la nube y simula una tela): no es invariante al recorte.
- canonical_tile_m (H37): lado de la red canónica de SMRF/PMF. 'auto' lo elige con la densidad de
  cabecera (500 m hasta 100 pts/m², 250 hasta 300, 125 hasta 750 y 62,5 m por encima). Recortes o
  teselas de un mismo proyecto cerca de un umbral pueden caer en redes distintas y clasificar distinto:
  para entregas por partes, fíjalo (500, 250, 125 o 62.5) en todas. La red usada se informa siempre.
Aviso W7 (H55): si la entrada trae >= 5 % de clase 2, se compara el MDT
de nuestro suelo con el del suelo de la ENTRADA (TIN, malla de 1 m): las zonas con |diferencia| > 1 m y
>= 100 m² salen en <salida>_discrepancia_suelo.gpkg y en input_ground_check. Dice dónde se contradicen,
no cuál tiene razón. No actúa con neighbors. Solo salida: las clases no cambian.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `profile` | `auto` \| `llano` \| `ondulado` \| `montana` \| `alta_montana` \| `selva_densa` \| `urbano` \| `fotogrametria` \| `manual` | `auto` |
| `method` | `smrf` \| `csf` \| `pmf` (opcional) | — |
| `cell` | número (opcional) | — |
| `slope` | número (opcional) | — |
| `window` | número (opcional) | — |
| `threshold` | número (opcional) | — |
| `scalar` | número (opcional) | — |
| `csf_resolution` | número (opcional) | — |
| `csf_rigidness` | entero (opcional) | — |
| `reset_classes` | sí/no | `True` |
| `last_returns_only` | sí/no | `True` |
| `refine_ground` | sí/no | `True` |
| `refine_cell` | número (opcional) | — |
| `refine_threshold` | número (opcional) | — |
| `pit_threshold` | número (opcional) | — |
| `refine_algorithm` | `envelope` \| `axelsson` (opcional) | — |
| `neighbors` | lista de texto o `auto` \| `none` | `none` |
| `buffer_m` | número | `50.0` |
| `allow_unknown_crs` | sí/no | `False` |
| `output_format` | `laz` \| `las` | `laz` |
| `allow_large` | sí/no | `False` |
| `canonical_tile_m` | número o `auto` | `auto` |

### `classify_above_ground`

Clasifica lo que no es suelo según la altura sobre el terreno (requiere suelo clase 2):
vegetación baja (3), media (4), alta (5) y, opcionalmente, edificaciones (6).
Solo reclasifica los puntos sin clasificar (0, 1) o de pasadas anteriores (3-6); conserva el
suelo, el ruido y cualquier otra clase (agua 9, puentes 17...).
Los puntos más de 0,3 m por debajo del suelo quedan como no clasificados (1) y se informan en
below_ground_points para revisarlos (posible ruido bajo o suelo mal clasificado).
Edificaciones: se agrupan los puntos elevados en objetos y se marcan los que tienen al menos
building_min_planar de puntos planos y horizontales y una huella >= building_min_area m².
Es una clasificación geométrica orientativa: revisa el resultado con view(color_by='classification').

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `low_veg_max` | número | `0.5` |
| `medium_veg_max` | número | `2.0` |
| `detect_buildings` | sí/no | `True` |
| `building_min_height` | número | `2.5` |
| `building_min_area` | número | `20.0` |
| `building_min_planar` | número | `0.5` |
| `output_format` | `laz` \| `las` | `laz` |
| `allow_large` | sí/no | `False` |

## Superficies y productos

### `create_surface`

Genera un ráster GeoTIFF.
- dtm (MDT): solo puntos de suelo (clase 2). method 'tin' (triangulación, recomendado) o 'idw'/'mean'/'min'.
- dsm (MDS): todos los puntos salvo ruido, normalmente method='max'.
- chm: altura de vegetación/objetos sobre el suelo (requiere clase 2).
- intensity: imagen de intensidad.
fill_gaps rellena huecos internos: max_fill_px es la DISTANCIA DE BÚSQUEDA del relleno (en celdas),
no el tamaño máximo del hueco. Fuera de la huella de los datos nunca se rellena (MDS, CHM,
intensidad y MDT con gap_control=False): se entrega *_confianza.tif con la distancia de cada
celda al dato (al suelo en MDT y CHM) y footprint_control con las celdas enmascaradas y rellenas.

Control de huecos del MDT (gap_control=True):
- Clasifica cada hueco sin suelo: ocluido_edificacion, ocluido_vegetacion, sin_datos u
  ocluido_sin_clasificar (sin clases 3-6: ejecuta antes classify_above_ground).
- void_policy 'mask_large' (por defecto): interpola huecos pequeños (<= fill_max_area_m2 o
  con distancia al suelo <= max_interp_dist_m) y bajo edificaciones (convención de MDT de
  suelo desnudo); deja sin dato los vacíos grandes sin datos, bajo vegetación densa o sin clasificar.
  'interpolate_all' lo interpola todo; 'mask_all' deja sin dato cualquier hueco.
- Fuera de la huella de datos siempre queda sin dato (el TIN no extrapola bordes cóncavos).
- tin_max_edge_m: no triangula a través de huecos mayores que esto (m).
- Todo hueco con acción 'interpolado' recibe cota aunque supere max_fill_px (se rellena con
  la distancia necesaria); el resultado lo informa en gap_control.filled_interpolated_cells.
Productos extra: *_confianza.tif (banda 1: distancia en m al punto de suelo más cercano; banda 2,
MDT TIN: 1 = celda inestable, H31) y *_huecos.gpkg (polígonos con área, causa, distancia máxima y
acción tomada; capa escarpe_revision con las zonas de escarpe y las de TIN inestable).
TIN inestable (H31): celdas cuyo valor cambia > 0,1 m si una perturbación de 0,5 mm invierte la
diagonal de un cuadrilátero casi cocircular (paredes). Se detectan de forma exhaustiva sobre la
misma triangulación y se marcan para revisión; el MDT no se modifica.
Líneas de quiebre (H59, solo MDT TIN): breaklines es un archivo de líneas 3D medidas en campo (bordes de vía,
cunetas, crestas, pies de talud), en DXF, GPKG, SHP o GeoJSON, en el CRS del MDT (sin CRS declarado se asume
el del MDT y se avisa). Cada línea se densifica cada breakline_spacing_m (por defecto 0,5 × resolución), se
quitan los puntos de suelo a menos de breakline_clearance_m (por defecto el paso) y los puntos de la línea
entran en la triangulación: cada tramo queda como arista del TIN y el MDT reproduce el pliegue. Los cruces
deben tener la misma cota (|ΔZ| <= 1 cm); dos líneas a menos del paso en planta se densifican más fino; una cara
vertical (< 1 cm en planta con > 1 cm de desnivel), dos tramos de un vértice a menos de 5° y los tramos cortos
plegados en ángulo agudo son errores con su ubicación (así toda entrada aceptada deja cada tramo como arista del
TIN, comprobado en exacto). Salvaguarda del datum: si la mediana de
|línea - TIN de la nube| en los vértices supera 0,25 m se detiene (allow_breakline_offset=True para seguir);
los vértices a más de 0,30 m van a la capa quiebres_discrepancia de *_huecos.gpkg. Las líneas cuentan como
dato medido en la banda 1 de *_confianza.tif. El resultado informa todo en breaklines.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `kind` | `dtm` \| `dsm` \| `chm` \| `intensity` | `dtm` |
| `resolution` | número | `0.5` |
| `method` | `tin` \| `idw` \| `mean` \| `min` \| `max` | `tin` |
| `fill_gaps` | sí/no | `True` |
| `max_fill_px` | entero | `20` |
| `gap_control` | sí/no | `True` |
| `void_policy` | `mask_large` \| `interpolate_all` \| `mask_all` | `mask_large` |
| `fill_max_area_m2` | número | `100.0` |
| `max_interp_dist_m` | número | `5.0` |
| `tin_max_edge_m` | número (opcional) | — |
| `breaklines` | texto (opcional) | — |
| `breakline_spacing_m` | número (opcional) | — |
| `breakline_clearance_m` | número (opcional) | — |
| `allow_breakline_offset` | sí/no | `False` |
| `allow_unknown_crs` | sí/no | `False` |
| `allow_large` | sí/no | `False` |

### `make_contours`

Curvas de nivel 3D desde un MDT. index_every marca cada N curvas como maestras
(en DXF van en las capas CURVA_MAESTRA / CURVA_INTERMEDIA).
dxf_style (H49-2, solo con output_format='dxf'): 'simple' es el DXF de siempre. 'civil3d' lo deja listo para
Civil 3D (verificado con el lector CAD de ArcGIS Pro 3.2; sin probar todavía en Civil 3D): capas CURVA_MAESTRA
(color 30, 0,35 mm), CURVA_INTERMEDIA (31, 0,18 mm) y COTA_CURVA (30, 0,18 mm), con
las entidades «por capa» (convención editable en CAD, no una norma); curvas LWPOLYLINE con su cota (código 38)
y los bucles marcados como cerrados; rótulos TEXT de la cota sobre las maestras, centrados en la curva, uno cada
~label_spacing_m (por defecto 250 m) y ninguno en las maestras más cortas que 3 × el rótulo. Cada rótulo se
coloca, dentro de ± label_spacing_m / 4 de su posición nominal, donde la curva es más recta a lo largo del texto,
y se gira con la cuerda que cubre el texto, sin quedar nunca al revés. Altura label_height_m (2,0 m = 2 mm a
1:1000; escala en docs/parametros.md), con los decimales de la equidistancia y el separador label_decimal_sep;
cabecera en metros y métrica ($INSUNITS = 6, $MEASUREMENT = 1). El resultado informa labels,
labels_not_straight (rótulos donde la curva se aparta del texto más de 0,25 × altura) y closed_contours.
Generalización cartográfica (el MDT en disco no se modifica):
- smooth_sigma_px: suavizado gaussiano en celdas antes de trazar (0 = curvas sin suavizar).
- min_closed_length: descarta bucles cerrados más cortos que esto (m). Por defecto 10 × tamaño
  de celda; 0 conserva todos (útil si interesan micro-relieves reales como montículos).
- max_change (m): tope de lo que el suavizado puede apartar una celda del MDT entregado (por
  defecto 0,5 × interval), para que las curvas no contradigan el MDT. El resultado informa
  smooth_max_dev_m y el % de celdas recortadas por el tope.
- simplify_tolerance_m (H49): quita vértices con Douglas-Peucker (0 = sin simplificar). Se conservan
  vértices de la curva original, con su cota exacta, y ninguno se aparta más de la tolerancia en planta;
  los bucles siguen cerrados. Tope vertical por tramo: ningún tramo se aparta del MDT entregado más que
  max(0,5 × interval, lo que ya se apartaba la curva sin simplificar), medido cada 0,1 × celda; el que se
  pasa conserva más vértices originales. Una curva que tocaría a otra o a sí misma se deja sin simplificar.
  Con 0,5 × celda (0,5 m en un MDT de 1 m, curvas de 1 m, tesela PNOA de 1 km²): −91 % de vértices y
  −88/−90 % de archivo GPKG/DXF; |MDT − cota| a lo largo de las curvas: p95 de 0,16 a 0,24 m, máximo igual
  (0,65 m). El resultado informa vertices_before / vertices_after, file_bytes, unsimplified_by_contact,
  segments_split_by_dtm y dtm_misfit_before / dtm_misfit_after (p95, máximo y % > media equidistancia).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `raster` | texto | **obligatorio** |
| `interval` | número | `1.0` |
| `base` | número | `0.0` |
| `index_every` | entero | `5` |
| `smooth_sigma_px` | número | `1.0` |
| `min_closed_length` | número (opcional) | — |
| `max_change` | número (opcional) | — |
| `simplify_tolerance_m` | número | `0.0` |
| `output_format` | `gpkg` \| `dxf` \| `shp` \| `geojson` | `gpkg` |
| `dxf_style` | `simple` \| `civil3d` | `simple` |
| `label_height_m` | número | `2.0` |
| `label_spacing_m` | número | `250.0` |
| `label_decimal_sep` | `,` \| `.` | `,` |
| `allow_unknown_crs` | sí/no | `False` |

### `export_surface`

Superficie TIN del MDT en LandXML 1.2 (H58), para Civil 3D, 12d, TBC, Carlson o InfraWorks. Escribe
<mdt>_superficie.xml. Verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a <= la tolerancia; ArcGIS no
toma el CRS del archivo); sin probar todavía en Civil 3D.
- Nodos en el centro de las celdas con dato, P = norte este cota (Y X Z), cotas a mm; CoordinateSystem con el
  EPSG del CRS horizontal (también si es compuesto) y el datum vertical.
- tin_tolerance_m = 0: TIN0, la malla completa del MDT (un nodo por celda con dato que use alguna cara, diagonal
  NO-SE, unas 2 caras por celda: ~450 MB por km² a 0,5 m).
- tin_tolerance_m > 0 (por defecto 0,05 m): simplificada por inserción voraz, con |TIN - TIN0| <= tolerancia en
  todo punto (exacto: nodos y cruces de aristas), el mismo contorno y los mismos huecos que el MDT (ninguna cara
  sobre celdas sin dato; área igual). Con 0,05 m en una tesela de 1 km² a 0,5 m: 2,7 M de caras (0,34 × TIN0),
  ~147 MB, ~12 s; RMS de la simplificación 1,6 cm. Ver docs/parametros.md para elegir la tolerancia.
- Los nodos con dato que no usa ninguna cara (aislados) no se escriben; el resultado los cuenta.
El resultado y el desc de la superficie informan el error máximo, el RMS y la media con signo (TIN - MDT, en
los nodos). Necesita el núcleo compilado (python scripts/build_core.py).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `raster` | texto | **obligatorio** |
| `output_format` | `landxml` | `landxml` |
| `tin_tolerance_m` | número | `0.05` |
| `surface_name` | texto (opcional) | — |
| `allow_unknown_crs` | sí/no | `False` |
| `allow_large` | sí/no | `False` |

### `extract_profile`

Perfil longitudinal sobre un MDT. 'line' es una lista de vértices [[x1,y1],[x2,y2],...]
o un LINESTRING en WKT. Devuelve CSV, gráfico PNG y resumen.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `raster` | texto | **obligatorio** |
| `line` | lista de lista de número o texto | **obligatorio** |
| `step` | número | `1.0` |
| `allow_unknown_crs` | sí/no | `False` |

### `cross_sections`

Eje con abscisado (K0+000), perfil longitudinal y secciones transversales sobre un MDT (H52).
- axis: archivo con UNA línea (DXF, GPKG, SHP o GeoJSON; si hay varias, error que las nombra), WKT LINESTRING o
  lista de vértices [[x, y], ...]. La Z del eje se ignora. En el CRS del MDT (un archivo sin CRS se asume y se avisa).
- Abscisa = start_station_m + distancia a lo largo del eje en el sentido digitalizado (reverse=True lo invierte).
- Secciones en las abscisas múltiplos de interval_m (K0+020, K0+040…, aunque el inicio no sea redondo), en el inicio,
  en el fin y, con at_vertices, en los vértices del eje que giran al menos vertex_min_deflection_deg (5°; con 0, en
  todos): los puntos singulares (PI), no los vértices densos de una curva exportada como polilínea.
  Perpendiculares a la tangente; en un vértice, a la bisectriz de los dos tramos. Convención (la de Civil 3D):
  desplazamiento NEGATIVO a la izquierda y positivo a la derecha, mirando en el sentido del abscisado.
- Muestras de -left_m a +right_m cada step_m (por defecto 0,5 × celda), con el mismo bilineal que extract_profile;
  fuera del dato, sin cota. Confianza por muestra: la distancia al dato de *_confianza.tif, si existe.
- interval_m, left_m y right_m por defecto (20 m) son valores de la herramienta, no de una norma: ponlos según el
  proyecto. vertical_exaggeration solo afecta al dibujo de las secciones en el DXF.
Salidas: perfil longitudinal (CSV y PNG, con las abscisas de las secciones); con output_formats (por defecto los
tres): CSV de muestras y resumen por sección; GPKG con capas eje, secciones y abscisas; DXF con la planta (EJE,
SECCION_PLANTA, ABSCISA_TEXTO) y las secciones en una cuadrícula de hojas (SECCION_PERFIL, con su abscisa, la marca
del eje y su origen), cabecera métrica. El resultado avisa de las secciones que se cruzan dentro de su ancho.
Rasante, áreas y volúmenes (H52 paso 2; sin grade_line no cambia nada):
- grade_line: PIV [[abscisa_m, cota], …] o [[abscisa_m, cota, Lv_m], …], o CSV (abscisa_m, cota, lv_m opcional).
  Pendiente recta entre PIV; con Lv > 0, curva vertical parabólica simétrica (PCV = PIV − Lv/2, PTV = PIV + Lv/2).
  Debe cubrir el eje; sin Lv en el primer ni en el último PIV; curvas sin solaparse. Solo con grade_line, la rasante
  va en el perfil y en las secciones.
- template: sección típica simétrica, con las cuatro claves obligatorias y sin valores por defecto: half_width_m
  (semiancho de la corona), crossfall_pct (bombeo hacia abajo desde el eje), cut_slope_h y fill_slope_h (taludes en
  H:V, horizontal por 1 de vertical). La rasante es la cota del eje de la corona. El talud de cada lado lo decide el
  terreno en el borde de la corona (por encima o igual: corte); el chaflán es la PRIMERA intersección hacia afuera.
- Áreas de corte y relleno exactas entre chaflanes (terreno lineal entre muestras) y volumen por áreas extremas,
  (A_i + A_{i+1})/2·Δs, con acumulados y sin factores. Una sección con el chaflán fuera del ancho o con un hueco sin
  dato es un error, salvo allow_partial (se excluye y sus tramos quedan sin volumen).
- Incertidumbre (con template; reglas de H51): sigma_z_m (cota conservadora) o accuracy_json del MDT
  (accuracy_cover, correlation_length_m). Áreas linealizadas; la rasante y la sección típica son exactas.
Salidas nuevas: *_areas.csv, *_volumenes.csv, rasante en el perfil, capa chaflanes del GPKG y SECCION_DISENO con el
rótulo de áreas en el DXF.
K y pendientes de la rasante (H52 paso 3; se informan, no se comparan con el Manual del INVÍAS, pendiente para H64):
- Pendientes g en %, positivas en subida en el sentido del abscisado. Por PIV interior, en grade_line.piv: A = g₂ − g₁
  (a_pct; A < 0 convexa o cresta, A > 0 cóncava o columpio), tipo (también «quiebre sin curva vertical» con Lv = 0 y
  «sin cambio de pendiente» con A = 0), K = Lv/|A| en m por % (0 en un quiebre, null con A = 0), externa
  E = |A|·Lv/800, cotas del PCV y del PTV, y punto alto o bajo (solo si está dentro de la curva; si no, null).
- grade_line.tangentes: tramos de pendiente constante, de PTV a PCV, con longitud, pendiente y cotas.
- *_rasante.csv (siempre con grade_line): tangentes y PIV en orden de abscisa, toda la rasante dada, con en_eje.
- Perfil: columna pendiente_rasante_pct (derivada analítica; en un PIV sin curva, la del tramo que empieza ahí). PNG:
  A, K y Lv sobre cada curva, la pendiente de cada tangente y el punto alto o bajo.
- Avisos, no errores: un quiebre sin curva vertical y una curva con A = 0.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `raster` | texto | **obligatorio** |
| `axis` | lista de lista de número o texto | **obligatorio** |
| `interval_m` | número | `20.0` |
| `left_m` | número | `20.0` |
| `right_m` | número | `20.0` |
| `step_m` | número (opcional) | — |
| `start_station_m` | número | `0.0` |
| `at_vertices` | sí/no | `True` |
| `vertex_min_deflection_deg` | número | `5.0` |
| `reverse` | sí/no | `False` |
| `output_formats` | lista de `csv` \| `gpkg` \| `dxf` (opcional) | — |
| `label_height_m` | número | `2.0` |
| `label_decimal_sep` | `,` \| `.` | `,` |
| `vertical_exaggeration` | número | `1.0` |
| `allow_unknown_crs` | sí/no | `False` |
| `grade_line` | lista de lista de número o texto (opcional) | — |
| `template` | objeto (opcional) | — |
| `allow_partial` | sí/no | `False` |
| `sigma_z_m` | número (opcional) | — |
| `accuracy_json` | texto (opcional) | — |
| `accuracy_cover` | `NVA` \| `VVA` | `NVA` |
| `correlation_length_m` | número (opcional) | — |

## Calidad del MDT

### `analyze_gaps`

Diagnóstico de huecos ANTES de generar el MDT (requiere suelo clasificado).
Muestra qué porcentaje del área tiene suelo medido, dónde habrá que interpolar y por qué
(edificación, vegetación densa o ausencia de datos), y qué se enmascararía con la política dada.
Sirve para decidir resolución, parámetros de suelo o zonas a revisar en CloudCompare.
Ejecuta antes classify_above_ground: sin clases 3-6 las oclusiones salen como
ocluido_sin_clasificar y, con mask_large, no se interpolan.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `resolution` | número | `1.0` |
| `void_policy` | `mask_large` \| `interpolate_all` \| `mask_all` | `mask_large` |
| `fill_max_area_m2` | número | `100.0` |
| `max_interp_dist_m` | número | `5.0` |
| `allow_unknown_crs` | sí/no | `False` |
| `allow_large` | sí/no | `False` |

### `refine_dtm`

Refina un MDT existente y genera uno nuevo (el original no cambia):
- Despike (desactivado por defecto; actívalo con despike_threshold > 0, p. ej. 0,3 m): corrige
  con la mediana local los picos y pozos AISLADOS, es decir, grupos de hasta 4 celdas que sobresalen
  más de despike_threshold sobre todas sus vecinas: arbustos tomados como suelo, pozos por
  multitrayectoria. Conserva talwegs, cunetas, crestas y esquinas de plataformas, que son relieve
  real. Revisa el mapa de cambios. Las correcciones de más de 1 m se listan con su posición
  (despike.corrections_gt_1m_list): revísalas antes de entregar; pueden ser sumideros o pozos reales.
- Suavizado: gaussian (sigma en celdas) o median (ventana = sigma) para reducir rugosidad.
- max_change (m): tope de cambio vertical por celda del suavizado, para no salirse de la
  tolerancia del levantamiento. None = sin tope.
Devuelve mapa de cambios y estadísticas (celdas modificadas, RMS y cambio máximo).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `dtm` | texto | **obligatorio** |
| `despike_threshold` | número | `0.0` |
| `despike_window` | entero | `3` |
| `smooth` | `none` \| `gaussian` \| `median` | `none` |
| `sigma` | número | `1.0` |
| `max_change` | número (opcional) | `0.1` |
| `allow_unknown_crs` | sí/no | `False` |

## Cálculos

### `compute_volume`

Volúmenes de corte y relleno de una superficie (MDT/MDS) respecto a una cota fija
o a otra superficie (p. ej. terreno original), opcionalmente dentro de un polígono WKT.
Útil para acopios, explanaciones y movimientos de tierra.
Acopio sin levantamiento previo (H68): base_perimeter='tin' o 'plano' toma la base del pie del acopio, polygon_wkt
(un POLYGON sin agujeros; exige polygon_wkt y excluye base_elevation y base_surface). El perímetro se densifica cada
perimeter_step_m (por defecto, la celda), conservando sus vértices; la cota de cada muestra es la bilineal de
check_accuracy, y una muestra sin dato es un error. 'tin': triangulación restringida del perímetro (sigue la forma del
polígono, también cóncavo); 'plano': plano por mínimos cuadrados de las muestras. Celdas del borde con el centro fuera:
con 'plano', el plano; con 'tin', la cota del perímetro en su punto más cercano. El resultado (base_perimetro) da las
muestras, la cota mínima, media y máxima, la pendiente y el azimut del plano, el RMS del perímetro respecto a su plano y
la caída media hacia fuera (δ = 2 celdas; 0 en un plano). LA BASE ES UNA HIPÓTESIS, NO UNA MEDIDA: dibuja el pie con
margen fuera del material (un perímetro justo en el pie ya pierde ~2,6 %). Avisos (umbrales de la DT): caída media
> 0,25 m/m (perímetro por el flanco) y relleno > 1 % del corte. Incertidumbre: el sesgo común se cancela; parte aleatoria
de la superficie más u_base = A·σ_r, en cuadratura (sigma_z_m se trata como aleatoria; sigma_z_base_m y
accuracy_json_base no se admiten). Salidas: *_base_perimetro.tif y *_perimetro.gpkg (muestras 3D).
Cobertura: las celdas sin dato (huecos enmascarados del MDT, base que no cubre, polígono fuera
del ráster) no tienen volumen. Si dejan sin datos más del 1 % del área de cálculo (el polígono
o, sin él, la huella de datos de la superficie con sus huecos interiores), falla en vez de subestimar el volumen: usa un polígono dentro del
área con datos, fill_nodata=True (interpola antes los huecos y lo declara) o allow_partial=True
(volumen parcial, declarado). El resultado informa coverage (área, sin dato, cobertura_pct).
Con polígono (H50), cada celda del borde cuenta por la fracción de su área dentro del polígono, en el volumen
y en la cobertura; coverage informa aoi_area_m2 (área exacta del polígono) y aoi_area_ponderada_m2 (la suma
de las fracciones de las celdas del ráster; menor si el polígono sale del ráster).
Incertidumbre (H51; sin σ no cambia nada y incertidumbre = «sin incertidumbre»):
- sigma_z_m: σ vertical total de la superficie (p. ej. su RMSEV). Cota conservadora, todo correlacionado: u = A·σz.
- accuracy_json: el JSON de check_accuracy (bloque accuracy_cover, NVA por defecto): u_b = √(ME² + SD²/n) sistemática
  y σ_r = SD aleatoria. correlation_length_m (L, solo con JSON) aplica a la parte aleatoria una correlación esférica de
  alcance L; sin L, se toma totalmente correlacionada. Se informan también las cotas L = 0 y L = ∞.
- Con base_surface, da también la σ de la base (sigma_z_base_m o accuracy_json_base; 0 si es de diseño). Con
  base_elevation la base es exacta. Una sola fuente por superficie.
- Entrega u (k = 1) y U95 = 1,96·u del corte, el relleno y el neto, y la zona ambigua (|d| < 1,96·σ_celda); con
  base_perimeter no hay zona ambigua (la base no tiene σ propia por celda: su error es común a toda la base).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `surface` | texto | **obligatorio** |
| `base_elevation` | número (opcional) | — |
| `base_surface` | texto (opcional) | — |
| `polygon_wkt` | texto (opcional) | — |
| `allow_partial` | sí/no | `False` |
| `fill_nodata` | sí/no | `False` |
| `allow_unknown_crs` | sí/no | `False` |
| `sigma_z_m` | número (opcional) | — |
| `sigma_z_base_m` | número (opcional) | — |
| `accuracy_json` | texto (opcional) | — |
| `accuracy_json_base` | texto (opcional) | — |
| `accuracy_cover` | `NVA` \| `VVA` | `NVA` |
| `correlation_length_m` | número (opcional) | — |
| `base_perimeter` | `tin` \| `plano` (opcional) | — |
| `perimeter_step_m` | número (opcional) | — |

### `compare_surfaces`

Diferencia entre dos superficies (nueva - antigua): mapa de cambios GeoTIFF, estadísticas,
volúmenes ganados/perdidos e imagen. threshold es el nivel de detección: la DoD se entrega completa,
las celdas con |cambio| >= threshold se marcan en *_significativo.tif y solo ellas cuentan en los
volúmenes; las estadísticas (cambio medio, RMSE, subida/bajada máximas) usan todas las celdas comunes.
Incertidumbre (H51; sin σ no cambia nada): σ de cada superficie con sigma_z_*_m (cota conservadora) o con el JSON de
check_accuracy (accuracy_json_*, bloque accuracy_cover; correlation_length_m como en compute_volume); hay que dar las
dos. LoD95 = 1,96·√(σ²_nueva + σ²_antigua) por celda. threshold="lod95" lo usa como umbral; con un umbral numérico
se respeta y se informa lod95_m al lado. Entrega u y U95 = 1,96·u de la ganancia, la pérdida y el neto, sobre las
celdas significativas (sin el sesgo que introduce el propio umbral).
Tras register_surfaces (H69): registration_json es el *_registro.json; surface_new tiene que ser su *_alineada.tif y
surface_old la antigua del registro (se comprueba por sha256; si no, error). threshold="lod95_estable" usa entonces
su lod95_estable_m (P95 de |r| en las zonas estables), y el resultado incluye el registro.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `surface_new` | texto | **obligatorio** |
| `surface_old` | texto | **obligatorio** |
| `threshold` | número o `lod95` \| `lod95_estable` | `0.0` |
| `allow_unknown_crs` | sí/no | `False` |
| `sigma_z_new_m` | número (opcional) | — |
| `sigma_z_old_m` | número (opcional) | — |
| `accuracy_json_new` | texto (opcional) | — |
| `accuracy_json_old` | texto (opcional) | — |
| `accuracy_cover` | `NVA` \| `VVA` | `NVA` |
| `correlation_length_m` | número (opcional) | — |
| `registration_json` | texto (opcional) | — |

## Visualización

### `view`

Genera una vista PNG de una nube (planta, frontal o lateral) o de un ráster con sombreado.
Úsala para verificar los resultados. contours_overlay dibuja curvas sobre un ráster.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `color_by` | `elevation` \| `classification` \| `intensity` \| `rgb` | `elevation` |
| `orientation` | `top` \| `front` \| `side` | `top` |
| `contours_overlay` | texto (opcional) | — |
| `max_points` | entero | `1500000` |

### `open_in_viewer`

Abre archivos en QGIS (rásters, curvas, COPC) o CloudCompare (nubes) en el equipo del usuario.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `paths` | lista de texto | **obligatorio** |
| `app` | `qgis` \| `cloudcompare` | `qgis` |

## Flujo completo

### `process_terrain`

Flujo topográfico completo en una llamada, con parámetros automáticos por perfil (puntos de
partida, no validados salvo montana: revisa el resultado):
análisis del terreno -> ruido -> suelo -> MDT (TIN, control de huecos) -> curvas -> vista.
- profile 'auto': detecta el tipo de terreno y elige los parámetros de suelo.
- resolution / contour_interval: si no se indican, se usan los recomendados para la densidad
  de suelo y el desnivel de la nube (y se informan).
- ground 'auto': si la nube ya trae suelo clasificado (>= 5 % de clase 2, p. ej. datos
  oficiales PNOA/IGAC) se usa tal cual; si no, se clasifica. 'reclassify' fuerza la
  clasificación propia; 'existing' exige la existente.
- Aviso W7 (H55): al reclasificar una entrada con >= 5 % de clase 2, se compara el MDT con el del suelo
  de la entrada en la misma malla: las zonas con |diferencia| > 1 m y >= 100 m² van a la capa
  discrepancia_suelo_entrada de *_huecos.gpkg y al aviso W7 (input_ground_check dice por qué no actúa,
  si no actúa). Dice dónde se contradicen los dos suelos, no cuál tiene razón. Solo salida.
contour_smooth_px, min_closed_length y simplify_tolerance_m controlan la generalización de curvas (ver
make_contours). dxf_style='civil3d' (con contour_format='dxf'), label_height_m, label_spacing_m y
label_decimal_sep: DXF listo para Civil 3D, con capas, cierre y rótulos (H49-2; ver make_contours).
Verificado con el lector CAD de ArcGIS Pro 3.2; sin probar todavía en Civil 3D.
surface_format='landxml' (H58) añade la superficie TIN del MDT en LandXML 1.2, simplificada con
surface_tolerance_m (0,05 m; 0 = malla completa); ver export_surface. Por defecto 'none': no se escribe.
breaklines, breakline_spacing_m, breakline_clearance_m y allow_breakline_offset (H59): líneas de quiebre 3D
impuestas en el MDT, también por teselas (ver create_surface). Se validan antes de procesar la nube.
No ejecuta classify_above_ground: con mask_large, las oclusiones grandes sin clasificar quedan
sin dato. Para interpolar bajo edificios, usa el flujo paso a paso.
La nube se lee una sola vez y pasa en memoria por ruido, suelo y MDT: solo se escribe la nube
clasificada (<nombre>_suelo_<método>.laz; la de ruido no queda en disco). El resultado es
idéntico al flujo paso a paso, y el ruido se informa en noise.
Teselado (F3d): con tiling='auto', si la nube no cabe en la RAM disponible se procesa por
teselas automáticamente (el plan se decide al principio, con margen), con un buffer de contexto que luego
se descarta: el de las teselas canónicas de SMRF (máx(50 m, 2·window); con la red fina de ≤ 125 m,
máx(20 m, 2·window), H39) o tile_buffer_m si es mayor; tile_size_m fuerza el teselado con ese
lado. Se entregan los mismos productos que sin teselar (una nube y un MDT continuos), y el
plan se informa en tiling. tiling='none' exige que quepa entera.
canonical_tile_m (H37): red canónica de SMRF ('auto' = por la densidad de cabecera; ver classify_ground).
Se elige una vez para todo el flujo y todas sus teselas, se informa en 'canonical' y queda en jobs.jsonl
y en las etiquetas del MDT (TOPO_MCP_CANONICAL_TILE_M). Para entregas por partes de un mismo proyecto,
fíjala igual en todas.
Devuelve la imagen del MDT con curvas y la lista de productos.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |
| `resolution` | número (opcional) | — |
| `contour_interval` | número (opcional) | — |
| `profile` | `auto` \| `llano` \| `ondulado` \| `montana` \| `alta_montana` \| `selva_densa` \| `urbano` \| `fotogrametria` \| `manual` | `auto` |
| `ground` | `auto` \| `reclassify` \| `existing` | `auto` |
| `remove_noise` | sí/no | `True` |
| `ground_method` | `smrf` \| `csf` (opcional) | — |
| `slope` | número (opcional) | — |
| `window` | número (opcional) | — |
| `contour_format` | `gpkg` \| `dxf` \| `shp` | `gpkg` |
| `contour_smooth_px` | número | `1.0` |
| `min_closed_length` | número (opcional) | — |
| `simplify_tolerance_m` | número | `0.0` |
| `dxf_style` | `simple` \| `civil3d` | `simple` |
| `label_height_m` | número | `2.0` |
| `label_spacing_m` | número | `250.0` |
| `label_decimal_sep` | `,` \| `.` | `,` |
| `surface_format` | `none` \| `landxml` | `none` |
| `surface_tolerance_m` | número | `0.05` |
| `breaklines` | texto (opcional) | — |
| `breakline_spacing_m` | número (opcional) | — |
| `breakline_clearance_m` | número (opcional) | — |
| `allow_breakline_offset` | sí/no | `False` |
| `tiling` | `auto` \| `none` | `auto` |
| `tile_size_m` | número (opcional) | — |
| `tile_buffer_m` | número (opcional) | — |
| `allow_unknown_crs` | sí/no | `False` |
| `allow_large` | sí/no | `False` |
| `canonical_tile_m` | número o `auto` | `auto` |

## Avanzado y trazabilidad

### `run_pipeline`

Ejecuta un pipeline PDAL personalizado (lista de etapas JSON) para casos fuera del catálogo.
Se valida antes de ejecutar: etapas existentes, sin código arbitrario, entradas existentes y
salidas nuevas dentro de topo_out de la primera entrada. Las rutas relativas de los escritores
se resuelven dentro de esa carpeta topo_out.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `stages` | lista de objeto | **obligatorio** |

### `list_pdal_stages`

Lista las etapas PDAL disponibles (filtra por texto, p. ej. 'filters.' o 'hag').

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `contains` | texto | `` |

### `job_history`

Últimas operaciones registradas en <folder>/topo_out/jobs.jsonl (trazabilidad del trabajo). Una línea dañada (p. ej.
truncada por un corte a mitad de escritura) se omite y se avisa con su número de línea en un último elemento
{"warnings": [...]}; sin líneas dañadas, la lista es solo de entradas.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `folder` | texto | **obligatorio** |
| `last` | entero | `20` |

## Otras

### `check_accuracy`

Exactitud vertical ABSOLUTA de un MDT contra puntos de chequeo GNSS independientes, según ASPRS
Positional Accuracy Standards, 2.ª ed. (2023). Es exactitud, no concordancia.
- checkpoints_csv: columnas id, X/E, Y/N, Z, cobertura (NVA = terreno abierto, VVA = vegetación),
  sigma_z opcional y fuera_de_norma opcional (el topógrafo marca los puntos que no cumplen la §7.12). points_crs: CRS de los puntos con su VERTICAL declarado (compuesto, p. ej.
  «EPSG:9377+11513» para MAGNA-SIRGAS 2018 / Origen Nacional + COLGVD2023). Si el MDT no declara su
  vertical, indícalo en dtm_crs. Nunca se supone el tipo de altura; sin la rejilla del geoide se detiene (H17).
- accuracy_class_cm: clase objetivo X (RMSEV en cm). rmsev2_cm (OBLIGATORIO): error vertical del
  levantamiento de los puntos (informe del topógrafo); RMSEV = √(RMSEV1² + RMSEV2²) (§7.11.4). Solo si
  no consta, decláralo explícitamente como "desconocido": se informa RMSEV1, la NVA queda «no
  certificable» y no se emite la frase de cumplimiento (nunca se supone un valor).
- Cota del MDT por interpolación bilineal; por punto: celda medida / interpolada / tin_inestable
  (con *_confianza.tif; «auto» lo busca junto al MDT) y pendiente local (plano en 5 m). La estadística
  PRINCIPAL usa todos los puntos salvo los que marca el topógrafo (la §7.12 es diseño del levantamiento);
  una pendiente > 10 % según el MDT evaluado solo da un AVISO y una estadística secundaria informativa
  (excluir por ella sería optimista: un artefacto del MDT crea pendiente justo donde está el error).
- NVA: aprobado o rechazado frente a X; VVA: «tal como resulta» (§7.4). Sesgo si |error medio| ≥ 25 % de X;
  errores groseros si |e| > 3·X (§7.2): se LISTAN y nunca se eliminan solos. Para excluir alguno,
  exclude_ids = {"id": "motivo"} (motivo obligatorio; queda en el informe). Con menos de 30 puntos en NVA
  o VVA se usa la frase especial de la §7.15.1 (§7.13).
Entrega JSON, CSV por punto e informe de texto con la frase de la §7.15.1.
- Marco vertical, siempre declarado: el resultado lleva marco_vertical (MDT, puntos, marco de la comparación, que es
  el del MDT, y la operación de PROJ o null) y el informe, la línea «Marco vertical: …»; con puntos transformados, una
  línea con la operación. Si el MDT o los puntos están en COLGVD2023, además modelo_alturas (metadatos de
  QGeoidCOL2023; no entra en RMSEV) y la línea de atribución CC BY 4.0.
- Con un cambio de tipo de altura, cada punto debe caer dentro del área de uso de la operación de PROJ (fuera, PROJ
  deja Z sin convertir y saldría como error grosero falso): si alguno queda fuera, se detiene y lista sus id para
  quitarlos del CSV; no se excluyen solos.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `dtm` | texto | **obligatorio** |
| `checkpoints_csv` | texto | **obligatorio** |
| `points_crs` | texto | **obligatorio** |
| `accuracy_class_cm` | número | **obligatorio** |
| `rmsev2_cm` | número o `desconocido` (opcional) | — |
| `confidence` | texto (opcional) | `auto` |
| `dtm_crs` | texto (opcional) | — |
| `exclude_ids` | objeto (opcional) | — |

### `cross_validate_dtm`

Validación cruzada del MDT por bloques (H60 paso 2): cuánto se equivoca el MDT según la distancia al suelo medido.
*_confianza.tif da la distancia de cada celda al suelo; esto mide el error que cabe esperar a esa distancia, con los
datos de la propia entrega. Error de predicción del MDT frente a puntos de suelo retenidos: incluye el ruido de los
propios puntos; NO es exactitud absoluta (eso es check_accuracy con puntos de control): un sesgo común a todos los
puntos (datum, desplazamiento del vuelo) no se ve.
- paths: un archivo, una lista o una carpeta de LAS/LAZ adyacentes (como qc_delivery); aoi: polígono WKT o archivo.
  Se usan los puntos de clase 2 que no son withheld (dentro del aoi), leídos por bloques.
- Misma cadena que create_surface(kind='dtm', method='tin', fill_gaps=False, gap_control=False): tin_points,
  filters.delaunay y filters.faceraster en la rejilla anclada de resolution, con la huella de los datos; sin retener
  nada, ese MDT es idéntico al bit. La predicción es la bilineal de check_accuracy. No se aplican el control de huecos
  ni las líneas de quiebre. tin_max_edge_m como en create_surface. Solo method='tin'; otro método o breaklines: error.
- Retención: siempre al azar (referencia, «optimista: casi no mide lejos de los datos») y por bloques cuadrados de
  lado B (block_sizes_m, por defecto [5, 10, 20, 40]; múltiplos de resolution) anclados a múltiplos de B. Cada punto
  (al azar) o cada bloque se retiene con probabilidad holdout_fraction (0 < f ≤ 0,5), con todos sus puntos de suelo;
  repeats repeticiones; con la misma seed el resultado es idéntico.
- e = MDT − punto (positivo: el MDT queda arriba). d = distancia horizontal del punto retenido al punto de suelo
  conservado más cercano. Un punto sin predicción (fuera de la triangulación, en un triángulo excluido por
  tin_max_edge_m o en una celda sin dato) se cuenta aparte: retenidos = con predicción + sin predicción.
- Por configuración: retenidos, con y sin predicción, bloques retenidos, RMSE, sesgo, mediana y P95 de |e|, P50 y
  máximo de d, y mínimo y máximo de RMSE y sesgo entre repeticiones. Tabla por distancia, intervalos fijos
  [0, 0,5, 1, 2, 3, 5, 7,5, 10, 15, 20, 30, ∞) m: n y RMSE solo con n ≥ 30 (con menos, «insuficiente»).
- Área del MDT por distancia: fracción del área (aoi o huella) en cada intervalo, con todos los puntos de suelo; la
  misma magnitud que la banda 1 de *_confianza.tif, de centro de celda a centro de celda con suelo: toma valores
  discretos (0, res, res·√2, 2·res…) y un valor justo en un límite cae en el intervalo superior (a 0,5 m, las vecinas
  de una celda con suelo caen en [0,5, 1)). La d de la tabla de error es de punto a punto y continua; las dos pueden
  diferir hasta res·√2/2. El error a una distancia depende del tamaño del vacío (un modelo
  universal de error por distancia no existe): se lee por tamaño de bloque, junto a esa fracción de área.
- Sin veredicto ni umbral. Salidas en topo_out: *_xval.json, *_xval_tabla.csv (configuración × intervalo) y
  *_xval_rmse.png (RMSE frente a distancia; una curva por B y la de azar punteada).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `paths` | lista de texto o texto | **obligatorio** |
| `aoi` | texto (opcional) | — |
| `resolution` | número | `0.5` |
| `block_sizes_m` | lista de número (opcional) | — |
| `holdout_fraction` | número | `0.1` |
| `repeats` | entero | `3` |
| `seed` | entero | `0` |
| `tin_max_edge_m` | número (opcional) | — |
| `method` | texto | `tin` |
| `breaklines` | texto (opcional) | — |
| `allow_unknown_crs` | sí/no | `False` |

### `hydrology`

Hidrología del MDT (H61 paso 3): relleno de depresiones, dirección de flujo D8, acumulación, cauces con orden de
Strahler y cuencas, para drenaje superficial (diseño vial, obras de arte, urbanismo, riesgo).
- Relleno por inundación con prioridad: las salidas son el borde del ráster y las celdas que lindan con sin dato. En
  orden de cota creciente, cada vecino sin visitar toma max(su cota, cota actual + ε·distancia), ε = 1e-5 m/m: las
  zonas llanas y las rellenas drenan hacia la salida y ninguna celda queda sin dirección.
- D8 sobre la superficie rellena: el vecino de máxima pendiente (distancia √2·res en diagonal). Códigos de ESRI:
  1 = E, 2 = SE, 4 = S, 8 = SO, 16 = O, 32 = NO, 64 = N, 128 = NE; 0 = salida; 255 = sin dato.
- Acumulación: área aportante en m², incluida la propia celda. Se comprueba la conservación: lo que sale por las
  salidas es el área con dato.
- Depresiones rellenadas (*_depresiones.gpkg): un polígono por depresión conexa en 8, con área, profundidad máxima,
  volumen y cota de derrame (sin el ε). Casi todas son microdepresiones de ruido (su número crece al afinar la celda);
  las grandes, sobre todo en vías, hay que revisarlas: un terraplén sin alcantarilla en el MDT represa el flujo. Aviso
  con las mayores de 100 m².
- stream_threshold_m2 (sin valor por defecto: depende del uso y de la escala): cauces = celdas con acumulación ≥ el
  umbral, en m². Tramos entre confluencias siguiendo D8 (*_cauces.gpkg), con orden de Strahler (sube en 1 solo cuando
  confluyen dos de igual orden), longitud y área aportante al final del tramo.
- pour_points: puntos de desagüe (POINT o MULTIPOINT en WKT, o archivo GPKG, SHP o GeoJSON en el CRS del MDT). Cada
  punto se ajusta a la celda de mayor acumulación con el centro a ≤ snap_distance_m (0 por defecto: sin ajuste, la
  celda que contiene el punto). La cuenca es el conjunto de celdas que drenan a él (*_cuencas.gpkg, con su área y el
  punto ajustado); las de puntos anidados se solapan.
- polygon_wkt: se analizan solo las celdas con el centro dentro; el contorno del polígono actúa como salida.
- No hace: apertura de terraplenes (breaching), alcantarillas ni puentes, D∞ ni flujo múltiple, ni escorrentía.
- Memoria: ~150 B por celda del MDT (pico medido en PNOA 4512: 116 B a 0,5 m y 135 B a 1 m) más el margen común; si
  no cabe en la memoria disponible, error antes de leer, con la cifra (allow_large=True salta la comprobación).
Salidas en topo_out: *_relleno.tif (float32; el ε queda por debajo de la precisión de float32, la dirección se calcula
en float64), *_d8.tif (uint8), *_acumulacion.tif (float32, m²), *_depresiones.gpkg y, si se piden, *_cauces.gpkg y
*_cuencas.gpkg.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `dtm` | texto | **obligatorio** |
| `stream_threshold_m2` | número (opcional) | — |
| `pour_points` | texto (opcional) | — |
| `snap_distance_m` | número (opcional) | — |
| `polygon_wkt` | texto (opcional) | — |
| `allow_large` | sí/no | `False` |
| `allow_unknown_crs` | sí/no | `False` |

### `make_report`

Informe técnico de entrega (H53) desde <folder>/topo_out/jobs.jsonl: un HTML autocontenido, imprimible en A4
(el PDF, con «Imprimir → Guardar como PDF» del navegador), y un manifiesto CSV con la huella de cada producto.
- products: los archivos que se entregan (rutas relativas a folder o absolutas). Por defecto, las salidas que ningún
  trabajo posterior usa como entrada. Por cada uno, el linaje hacia atrás hasta los datos originales. El productor
  de un archivo es el PRIMER trabajo que lo lista como salida; las compuestas que lo vuelven a listar salen como
  «resumen de» su hija.
- Nada se recalcula: toda cifra sale del registro, con todos sus decimales (solo cambian decimal_sep y la agrupación
  de miles). De los archivos solo se lee la cabecera (CRS) y el sha256, y la cabecera solo si la huella coincide.
- Secciones: 1 identificación; 2 datos originales; 3 sistema de referencia (horizontal y vertical de cada producto;
  «marco vertical no declarado» si falta; atribución de QGeoidCOL2023 si se usó COLGVD2023); 4 cadena de
  procesamiento (parámetros, resultados y TODOS los avisos; varias ejecuciones sobre las mismas entradas salen
  todas, «ejecución i de N»); 5 productos con su estado de integridad («coincide», «modificado después de
  registrarse», «no encontrado», o «sha256 no registrado» en registros antiguos); 6 exactitud (frase literal de
  check_accuracy, o «sin control de exactitud absoluta»); 7 volúmenes con su base e incertidumbre; 8 limitaciones y
  avisos.
- include_paths=False (por defecto): ninguna ruta absoluta; los archivos, relativos a la carpeta del proyecto.
- exclude_job_ids: evaluaciones (compute_volume, check_accuracy, compare_surfaces, cross_sections) que el usuario
  deja fuera a propósito; se declaran en «Limitaciones».
Salidas en topo_out: <carpeta>_informe.html y <carpeta>_manifiesto.csv. El informe se registra en jobs.jsonl.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `folder` | texto | **obligatorio** |
| `products` | lista de texto (opcional) | — |
| `title` | texto (opcional) | — |
| `project` | texto (opcional) | — |
| `client` | texto (opcional) | — |
| `author` | texto (opcional) | — |
| `decimal_sep` | `,` \| `.` | `,` |
| `include_paths` | sí/no | `False` |
| `exclude_job_ids` | lista de texto (opcional) | — |

### `open_dashboard`

Abre el panel de seguimiento en el navegador (estados de procesamiento, historial,
productos y mapa). Se abre solo al iniciar un procesamiento; esta herramienta lo fuerza.

### `process_batch`

Ejecuta process_terrain sobre varias nubes EN PARALELO (un proceso por archivo).
'paths' es una lista de archivos o una carpeta (se toman sus .las/.laz). El número de procesos
se ajusta a los núcleos y a la RAM libre (workers lo limita); los hilos de las etapas ya
paralelas se reparten entre procesos. Un archivo con error no detiene el lote.
canonical_tile_m (H37): con 'auto' se elige UNA red canónica para todo el lote (densidad de cabecera
conjunta: puntos totales / suma de las áreas de los rectángulos), no una por archivo, para que teselas
del mismo proyecto no caigan en redes distintas. Se informa en 'canonical'.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `paths` | lista de texto o texto | **obligatorio** |
| `workers` | entero (opcional) | — |
| `resolution` | número (opcional) | — |
| `contour_interval` | número (opcional) | — |
| `profile` | `auto` \| `llano` \| `ondulado` \| `montana` \| `alta_montana` \| `selva_densa` \| `urbano` \| `fotogrametria` \| `manual` | `auto` |
| `ground` | `auto` \| `reclassify` \| `existing` | `auto` |
| `contour_format` | `gpkg` \| `dxf` \| `shp` | `gpkg` |
| `breaklines` | texto (opcional) | — |
| `breakline_spacing_m` | número (opcional) | — |
| `breakline_clearance_m` | número (opcional) | — |
| `allow_breakline_offset` | sí/no | `False` |
| `allow_unknown_crs` | sí/no | `False` |
| `canonical_tile_m` | número o `auto` | `auto` |

### `qc_delivery`

Control de calidad de una entrega LiDAR tal como se entrega (H60): ¿la nube cumple lo que dice el contrato?
- paths: un archivo, una lista o una carpeta de LAS/LAZ; se tratan como una sola entrega. Los archivos no se modifican
  y se leen por bloques (una entrega mayor que la RAM no se carga entera).
- Inventario por archivo: versión, formato, CRS, puntos, extensión, escalas, tiempo GPS, clases, retornos, franjas
  (PointSourceId), withheld, synthetic, overlap y validez (retornos incoherentes o en 0, clase 0, PointSourceId 0, puntos
  fuera de la extensión, puntos por retorno de la cabecera, duplicados de posición y de posición y tiempo). Los defectos
  se informan sin detener la entrega. CRS distintos o geográficos son un error; si ningún archivo declara CRS también,
  salvo allow_unknown_crs; un archivo sin CRS lejos de los demás, también.
- Densidad: primeros retornos por m² y celda (density_cell_m), sin withheld, sin solape (bit overlap u overlap_classes,
  por defecto [12]) y sin ruido (noise_classes, por defecto [7, 18]). Se informan siempre tres lecturas: primeros
  retornos, suelo (clase 2) y todos los puntos.
- aoi: polígono del contrato (WKT o archivo). Sin él, el área es la huella con datos y los huecos exteriores no se
  pueden evaluar.
- Huecos: componentes conexas (8 vecinos) de celdas del área sin primeros retornos (sin withheld ni ruido; el solape sí
  cuenta, porque son medidas de la otra franja). void_cell_m por defecto:
  max(1 m, 2/√densidad media), redondeado hacia arriba a múltiplos de 0,5 m. void_exclusions: polígonos (WKT o archivos:
  agua, zonas pactadas) que no cuentan como hueco; se declaran su número y su área.
- Desajuste entre franjas: en celdas (swath_cell_m) con exactamente dos franjas, un plano por franja con retornos únicos
  y ≥ 4 puntos, solo en celdas lisas (swath_max_slope_pct, swath_max_roughness_m). d = franja de PointSourceId
  menor − mayor. Con una sola franja, «no evaluable».
- ANPS y regularidad por franja: primeros retornos en el 95 % central de la franja; ANPS = 1/√ANPD (celdas de 1 m);
  regularidad = % de celdas de 2 × ANPS con al menos un punto. El eje de vuelo se estima del tiempo GPS (puede
  sesgarse en teselas recortadas); flight_azimuth_deg = {PointSourceId: grados desde el norte} lo fija y se declara.
- Retornos por pulso: indicador sin veredicto, porque el filtrado del proveedor y los sensores multihaz lo alteran.
- spec: requisitos del contrato, todos opcionales: min_density_pts_m2 con density_basis OBLIGATORIA ('primeros_retornos',
  'suelo' o 'todos'), min_density_pass_pct (porcentaje de celdas que deben cumplir; sin él se evalúa la media),
  max_void_area_m2, max_swath_rmsd_m, max_swath_abs_mean_m, min_regularity_pct, required_classes, allowed_classes,
  required_crs, min_las_version, required_point_formats. Una clave desconocida es un error.
  NO HAY UMBRALES NORMATIVOS POR DEFECTO: sin spec, solo se mide («sin especificación: solo mediciones»).
- Veredicto: cada requisito da CUMPLE, NO CUMPLE o NO EVALUABLE, con el valor medido, el exigido y el motivo; el valor igual
  al exigido cumple. Global: NO CUMPLE si alguno falla; NO EVALUABLE si ninguno falla y alguno no se pudo evaluar; CUMPLE
  solo si todos cumplen.
Salidas en topo_out: *_qc.json, *_qc.txt, *_qc_archivos.csv, *_qc_densidad.tif, *_qc_huecos.gpkg y *_qc_franjas.tif.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `paths` | lista de texto o texto | **obligatorio** |
| `spec` | objeto (opcional) | — |
| `aoi` | texto (opcional) | — |
| `void_exclusions` | lista de texto o texto (opcional) | — |
| `density_cell_m` | número | `10.0` |
| `void_cell_m` | número (opcional) | — |
| `swath_cell_m` | número | `2.0` |
| `overlap_classes` | lista de entero (opcional) | — |
| `noise_classes` | lista de entero (opcional) | — |
| `swath_max_slope_pct` | número | `10.0` |
| `swath_max_roughness_m` | número | `0.05` |
| `allow_unknown_crs` | sí/no | `False` |
| `flight_azimuth_deg` | objeto (opcional) | — |

### `register_surfaces`

Registro entre épocas sobre zonas estables (H69): alinea la superficie nueva con la antigua antes de compararlas.
Dos levantamientos de la misma zona nunca coinciden del todo (otro vuelo, otra georreferenciación, otra época del
marco); sin registro, compare_surfaces atribuye ese desajuste al cambio del terreno.
- stable_zones (obligatorio): polígonos en WKT o archivo (GPKG, SHP, GeoJSON), en el CRS de las superficies, de lo que
  NO cambió: vías, roca, losas, bases de edificios. Con variedad de pendientes y alejados del cambio. Sin ellos, o si no
  cubren celdas con dato en las dos superficies, error: sin zonas estables no se alinea. Mismo CRS; las rejillas pueden
  ser distintas (la nueva se muestrea por coordenadas).
- Modelo: la nueva se desplaza t = (Δx, Δy) y se baja Δz; en las celdas estables se minimiza
  r(x) = nueva(x + t) − Δz − antigua(x), con la bilineal y pesos de Huber (k = 1,5, escala MAD).
  model='traslacion' (Δx, Δy, Δz; Gauss-Newton con el gradiente de la antigua por diferencias centrales; converge con
  |δ| < 1e-4 m o error al llegar a max_iter, 300 por defecto: con ruido y celdas finas converge lento) o 'vertical'
  (solo Δz = mediana de r; si hubo desplazamiento horizontal en terreno inclinado, Δz queda sesgado y se avisa). Si no
  converge, no subas max_iter: suele indicar que las zonas no fijan el horizontal o que dentro hay cambios.
- Observabilidad: λ_min de la covarianza del gradiente de la antigua, suavizada con una gaussiana de
  σ_s = máx(0,5 m, 1 celda) (en metros: con celdas finas, el ruido no cuenta como relieve), en las zonas estables. En
  una zona casi plana el desplazamiento horizontal se confunde con Δz y el residuo no lo delata: con 'traslacion' y
  λ_min < 3e-4 (umbral de la DT), error; nunca se pasa a 'vertical' en silencio.
- Estabilidad (opcional): con la σ de las dos superficies, como en compare_surfaces (sigma_z_new_m/sigma_z_old_m o el
  JSON de check_accuracy, accuracy_json_new/accuracy_json_old, bloque accuracy_cover, con su σ aleatoria), aviso si
  σ_MAD del residuo > 2·√(σ²_nueva + σ²_antigua) (umbral de la DT): las zonas estables no parecen estables, o las σ
  son optimistas, y el registro puede estar sesgado. Un cambio extendido en todas las zonas estables solo se ve así.
  Sin σ, «sin comprobación de estabilidad». Con las dos σ declaradas a 0 (superficies exactas), σ_esperado = 0 y
  cualquier σ_MAD > 0 da el aviso.
- Memoria: antes de leer, ~350 B por celda de la antigua + 8 B por celda de la nueva, contra la memoria disponible; si
  no cabe, error (agrega el MDT a 0,5 m o recórtalo). allow_large=True salta la comprobación.
- Resultado: Δ, iteraciones, λ_min, área estable y el residuo en lo estable (mediana, σ_MAD, RMS, P95 de |r|, fracción
  con |r| > 3·σ_MAD y > 6·σ_MAD; aviso de zonas que cambiaron si la de 6·σ_MAD supera el 3 %, umbral de la DT) y
  lod95_estable_m = P95 de |r| (cuantil empírico), el nivel de detección medido para compare_surfaces
  (threshold="lod95_estable" con registration_json); también lod95_normal_m = 1,96·σ_MAD, que solo coincide con el
  P95 si el residuo es gaussiano (en terreno real las colas son pesadas). Probado en dos pares reales de dron sin
  zonas duras; falta validación con zonas duras y control en las dos fechas.
Salidas en topo_out: *_alineada.tif (nueva(x + t) − Δz en la rejilla de la antigua; sin dato donde falte un vecino de la
bilineal), *_residuo_estable.tif (r en las celdas estables) y *_registro.json (para compare_surfaces).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `surface_new` | texto | **obligatorio** |
| `surface_old` | texto | **obligatorio** |
| `stable_zones` | texto (opcional) | — |
| `model` | `traslacion` \| `vertical` | `traslacion` |
| `max_iter` | entero | `300` |
| `allow_unknown_crs` | sí/no | `False` |
| `sigma_z_new_m` | número (opcional) | — |
| `sigma_z_old_m` | número (opcional) | — |
| `accuracy_json_new` | texto (opcional) | — |
| `accuracy_json_old` | texto (opcional) | — |
| `accuracy_cover` | `NVA` \| `VVA` | `NVA` |
| `allow_large` | sí/no | `False` |

### `spot_heights`

Cotas puntuales del MDT en rejilla y en los puntos característicos (cumbres y fondos), para el plano y Civil 3D (H61
paso 2). Ninguna cota se rotula donde el MDT es una interpolación lejos del suelo medido.
- Hace falta spacing_m (rejilla), o la pareja extreme_radius_m y extreme_min_relief_m (extremos), o las dos cosas.
- Rejilla: puntos (i·s, j·s), múltiplos exactos de spacing_m en el CRS, dentro de polygon_wkt (estrictamente) o, sin él,
  en las celdas con dato. La cota es la bilineal de check_accuracy.
- Confianza: confidence_raster, o el *_confianza.tif hermano del MDT (create_surface) si existe. d = banda 1 (distancia
  al suelo medido) en la celda del punto. Con d > max_ground_dist_m (2 m por defecto: en PNOA quita el 0,22 % de una
  rejilla de 10 m, solo sobre vacíos claros) el punto se excluye, se cuenta y va a la capa «excluidas». Sin confianza
  no se excluye nada, con aviso.
- Extremos (SIN valores por defecto: el número depende por completo de la escala, que da el usuario): una celda es
  cumbre si es el máximo ESTRICTO en el disco de radio R = extreme_radius_m, el disco está entero dentro del dato y la
  celda supera en al menos Δh = extreme_min_relief_m la media del anillo de radio R (una celda de ancho). El fondo, al
  revés. Una meseta de techo plano no da cumbre. Se filtran por la confianza igual que la rejilla. Con sigma_z_m y
  Δh < 10·σ, aviso: Δh no separa los extremos del ruido.
- Rótulos con decimals decimales y label_decimal_sep.
Salidas en topo_out: *_cotas.gpkg (capas «cotas», PointZ con z, tipo, d_suelo_m y etiqueta, y «excluidas»),
*_cotas.csv en PNEZD para Civil 3D (número, NORTE, ESTE, cota con 3 decimales, descripción; sin cabecera) y
*_cotas.dxf métrico (POINT con Z y TEXT con la cota en las capas COTA_REJILLA, COTA_CUMBRE y COTA_FONDO).

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `dtm` | texto | **obligatorio** |
| `spacing_m` | número (opcional) | — |
| `polygon_wkt` | texto (opcional) | — |
| `confidence_raster` | texto (opcional) | — |
| `max_ground_dist_m` | número | `2.0` |
| `extreme_radius_m` | número (opcional) | — |
| `extreme_min_relief_m` | número (opcional) | — |
| `sigma_z_m` | número (opcional) | — |
| `decimals` | entero | `2` |
| `label_height_m` | número | `2.0` |
| `label_decimal_sep` | `,` \| `.` | `,` |
| `allow_unknown_crs` | sí/no | `False` |

### `suggest_profile`

Analiza la nube (muestra rápida) y recomienda perfil de terreno, parámetros de suelo,
resolución del MDT e intervalo de curvas, con las razones. Úsalo para explicar al usuario
qué se va a hacer antes de procesar. Perfiles: llano, ondulado, montana, alta_montana,
selva_densa, urbano, fotogrametria. Solo montana está calibrado (PNOA); los demás son valores
de partida no validados. "urbano" solo se elige si la nube ya trae más de un 3 % de clase 6
(H13): sobre una nube en bruto no se detecta.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `path` | texto | **obligatorio** |

### `terrain_derivatives`

Derivadas del MDT (H61 paso 1): pendiente, orientación y sombreado, clases de pendiente con su área y el suelo de ruido.
- products: lista de "pendiente", "orientacion" y "sombreado" (por defecto, las tres).
- Algoritmo: gdal.DEMProcessing con Horn, sin computeEdges: el borde y las celdas con algún vecino sin dato quedan sin
  dato. El resultado es el de gdaldem al bit. slope_units: "pct" o "deg".
- Orientación (convención de gdaldem): azimut de la máxima pendiente DESCENDENTE, desde el norte, horario, en [0, 360);
  un plano que sube hacia el este da 270°. Con pendiente por debajo del umbral de llano (el P95 del suelo de ruido si hay
  σ; 0 si no), orientación indefinida (sin dato).
- Suelo de ruido (sigma_z_m o la σ aleatoria del JSON de check_accuracy): con ruido iid σ, un terreno llano parece
  inclinado: σ_g = 0,433·σ/res, media σ_g·√(π/2), P95 2,448·σ_g (con 3 cm a 0,5 m, un llano sale al 3,3 % de media y P95
  6,4 %). Aviso si un corte de slope_classes queda por debajo del P95. Sin σ, «suelo de ruido desconocido».
- analysis_cell_m (múltiplo entero de la resolución): el MDT se agrega antes por la media de bloques k×k (un bloque
  incompleto queda sin dato), en una rejilla alineada con la original; baja el suelo de ruido (σ/k, res·k). El área de
  cada clase depende de la resolución: se declara siempre.
- slope_classes: cortes crecientes > 0 en las unidades pedidas, SIN clases normativas por defecto (las da el usuario
  según su norma o su estudio). Intervalos [0, c₁), [c₁, c₂), …, [cₙ, ∞). Ráster uint8 (0 = sin dato), tabla de área y %
  por clase dentro de polygon_wkt (fracciones de H50) o de la huella con dato, área sin dato aparte, y polígonos en GPKG.
- Sombreado: gdaldem hillshade (hillshade_azimuth 315°, hillshade_altitude 45°): producto visual, sin valor métrico.
Salidas en topo_out: *_pendiente.tif, *_orientacion.tif, *_sombreado.tif y, con clases, *_clases_pendiente.tif, .gpkg y .csv.

| Parámetro | Tipo | Por defecto |
|---|---|---|
| `dtm` | texto | **obligatorio** |
| `products` | lista de texto (opcional) | — |
| `slope_units` | `pct` \| `deg` | `pct` |
| `slope_classes` | lista de número (opcional) | — |
| `polygon_wkt` | texto (opcional) | — |
| `analysis_cell_m` | número (opcional) | — |
| `sigma_z_m` | número (opcional) | — |
| `accuracy_json` | texto (opcional) | — |
| `hillshade_azimuth` | número | `315.0` |
| `hillshade_altitude` | número | `45.0` |
| `allow_unknown_crs` | sí/no | `False` |
