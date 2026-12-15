# Guía de parámetros

Esta guía explica cómo elegir los parámetros según el terreno, la densidad de la nube y el producto que se busca. Los nombres, tipos y valores por defecto de cada herramienta están en la [referencia de herramientas](herramientas.md). El orden de los pasos y los momentos en que decide el usuario están en el [flujo de trabajo](flujo-de-trabajo.md).

> **Alcance de los valores.** Los valores por defecto del servidor son los indicados en esta guía y en la referencia. Las pruebas automáticas (`tests/`) se hacen solo con nubes **sintéticas**: terreno ondulado de 200 × 200 m, unos 4 pts/m² de suelo, árboles, arbustos y una edificación de techo plano. Fuera de ese caso, las recomendaciones por tipo de terreno son **orientativas**: sirven como punto de partida y no están validadas con levantamientos reales ni con puntos de control. Revisa siempre el resultado con `view`, perfiles y `analyze_gaps` antes de entregarlo.

Unidades: todas las distancias, resoluciones, áreas e intervalos están en las unidades del CRS, normalmente metros. Las operaciones métricas exigen un CRS proyectado (ver [Arquitectura](arquitectura.md#diseño-de-seguridad)).

## 1. Resolución del MDT según la densidad

### Regla básica

> **Tamaño de celda ≥ 2–3 veces el espaciado medio de los puntos de suelo.**

Con una celda de *k* veces el espaciado caen, en promedio, unos *k²* puntos de suelo por celda: unos 4 con *k* = 2 y unos 9 con *k* = 3. Con celdas más pequeñas, muchas quedan sin punto propio y el MDT pasa a ser una interpolación del TIN con apariencia de detalle que no existe.

### Cómo estimar el espaciado de suelo

1. `inspect_cloud` devuelve `approx_density_pts_per_unit2` y `approx_spacing` para **todos** los puntos, calculados sobre el **rectángulo envolvente**. Si la huella real es irregular (un corredor o un polígono en L), la densidad sale subestimada y el espaciado sobrestimado.
2. Después de `classify_ground`, usa el porcentaje de suelo para corregir:

   espaciado de suelo ≈ espaciado total / √(fracción de suelo)

   Ejemplo: 8 pts/m² en total (espaciado 0,35 m) con 50 % de suelo → 4 pts/m² de suelo → espaciado ≈ 0,5 m → **celda de 1,0 a 1,5 m**.
3. Comprueba con `analyze_gaps` a la resolución candidata. El campo `mean_ground_pts_per_cell` indica cuántos puntos de suelo tiene en promedio cada celda medida, y `measured_pct` qué parte de la huella tiene al menos uno.

| Densidad de suelo | Espaciado de suelo | Celda de MDT orientativa |
|---|---|---|
| ≥ 16 pts/m² | ≤ 0,25 m | 0,5 m |
| 4–16 pts/m² | 0,25–0,5 m | 0,5–1,0 m |
| 1–4 pts/m² | 0,5–1,0 m | 1,0–2,0 m |
| < 1 pt/m² | > 1 m | ≥ 2–3 m |

### Valores por defecto y límites

| Herramienta | Parámetro | Por defecto |
|---|---|---|
| `create_surface` | `resolution` | `0.5` |
| `process_terrain` | `resolution` | `0.5` |
| `analyze_gaps` | `resolution` | `1.0` |

- `0.5` m supone una nube densa, del orden de 16 pts/m² de suelo o más. Con densidades menores, sube la resolución.
- Usa **la misma resolución** en `analyze_gaps` y en `create_surface`. Así el diagnóstico coincide con el MDT que se genera.
- `create_surface` rechaza la petición si saldrían más de 400 millones de celdas.

## 2. Clasificación del suelo

`classify_ground` ofrece tres algoritmos de PDAL. Por defecto, antes de clasificar reinicia a clase 1 todo lo que no es ruido (`reset_classes=True`) y nunca toca los puntos de clase 7 y 18. Por eso conviene ejecutar `clean_noise` antes.

| Método | Cuándo usarlo | Parámetros que usa |
|---|---|---|
| `smrf` (por defecto) | Uso general; terreno mixto, urbano y rural | `cell`, `slope`, `window`, `threshold`, `scalar` |
| `csf` | Terreno con poca estructura urbana; ajuste sencillo por tipo de relieve | `csf_resolution`, `csf_rigidness`, `threshold` |
| `pmf` | Comparación o casos puntuales | `cell`, `slope`, `window`, `threshold` |

Los parámetros que un método no usa se ignoran. Por ejemplo, `slope` y `window` no afectan a CSF.

### Perfiles (`profile`) y refinado

Con `profile="auto"` (por defecto), `classify_ground` y `process_terrain` miden la nube con una muestra: pendiente, suelo visible, dosel y retornos. Con esa medida eligen un perfil, y sus valores sustituyen a los de las tablas de abajo. **Las tablas de SMRF, CSF y PMF de esta sección describen `profile="manual"`.** Cualquier parámetro que indiques explícitamente manda sobre el perfil. `suggest_profile` muestra el análisis y la elección antes de procesar.

| Perfil | Filtro | Refinado (celda / umbral / pozo) | Estado |
|---|---|---|---|
| `llano` | SMRF slope 0.1, window 25.0, threshold 0.3, cell 1.0 | 2.0 m / 0.1 m / 0.8 m | **no validado** |
| `ondulado` | SMRF slope 0.2, window 18.0, threshold 0.3, cell 1.0 | 2.0 m / 0.15 m / 1.0 m | **no validado** |
| `montana` | SMRF slope 0.35, window 16.0, threshold 0.25, cell 1.0 | 2.0 m / 0.15 m / 1.0 m | calibrado (PNOA, 2 teselas) |
| `alta_montana` | CSF resolución 0.5, rigidez 1, threshold 0.3 | 2.0 m / 0.2 m / 1.5 m | **no validado** |
| `selva_densa` | CSF resolución 1.0, rigidez 2, threshold 0.35 | 3.0 m / 0.25 m / 1.5 m | **no validado** |
| `urbano` | SMRF slope 0.15, window 35.0, threshold 0.3, cell 1.0 | 2.0 m / 0.15 m / 1.0 m | **no validado** |
| `fotogrametria` | SMRF slope 0.25, window 15.0, threshold 0.35, cell 0.5 | 1.0 m / 0.25 m / 0.8 m | **no validado** |

- **Orden de elección:**
  1. nube no LiDAR → `fotogrametria`;
  2. más de un 3 % de clase 6 ya clasificada → `urbano` (sobre una nube en bruto nunca se elige; H13);
  3. poco suelo visible bajo dosel → `selva_densa`;
  4. según la pendiente mediana: > 60 % `alta_montana`, > 25 % `montana`, > 8 % `ondulado`; si no, `llano`.
- **Refinado** (`refine_ground=True` por defecto): compara cada punto de suelo con la envolvente inferior. Los que quedan más de `refine_threshold` por encima pasan a 1, y los pozos más de `pit_threshold` por debajo, a 7. En PNOA 4515 quita vegetación baja: el tipo II baja del 8,7 % al 2,3 %. Pero rechaza suelo en laderas: el tipo I sube del 2,8 % al 9,5 %, y el 70 % de ese suelo perdido tiene pendiente > 150 %. Revisa siempre los escarpes.
- **Llano con taludes (H26, limitación documentada).** Con el perfil `llano` (`refine_threshold` 0,10), el MDT pierde suelo en taludes y terraplenes: el tipo I con pendiente del 15–100 % es del 35–40 % en PNOA Huesca y Zaragoza. `refine_threshold=0.15` recupera la mitad: −7 a −9 pp en ese tramo, y el tipo I total baja de 5,5 a 3,2 % y de 10,6 a 7,0 %. A cambio, acepta más vegetación (tipo II de 1 a 4–5 %, picos de más de 1 m: +13 y +22 puntos por km²) y empeora las celdas interpoladas (> 1 m: de 1,46 a 1,67 % y de 1,43 a 1,70 %). Las celdas medidas quedan iguales o un poco peores. **No es el valor por defecto.** Úsalo si los taludes importan más que la vegetación baja. Subir el `slope` de SMRF no ayuda: mete bordes de edificios como suelo. Barrido completo en `bench/results/20261019_llano_barrido.json`.
- `refine_algorithm="axelsson"` es **EXPERIMENTAL**, sin perfil asignado: falló el veto de picos del arnés (`bench/README.md`).

### SMRF

Valores de `profile="manual"`, que coinciden con los de `filters.smrf` de PDAL (con `profile="auto"` mandan los del perfil):

| Parámetro | Por defecto | Qué controla | Si se sube | Si se baja |
|---|---|---|---|---|
| `cell` | `1.0` m | Celda de la superficie mínima inicial | Menos detalle, más robusto en nubes poco densas | Más detalle; necesita más densidad |
| `slope` | `0.15` (m/m) | Pendiente máxima que se acepta como terreno | Conserva taludes y crestas; puede aceptar bordes de objetos bajos | Corta las pendientes fuertes |
| `window` | `18.0` m | Radio máximo de la ventana morfológica: cubre edificios aislados, en terreno llano, de hasta ~2 × `window` de ancho | Elimina objetos más grandes, como techos amplios; puede recortar cimas y lomas pequeñas | Conserva relieve fino; los edificios aislados de más de ~2 × `window` de ancho quedan como suelo; en ladera, un edificio escalonado puede quedar como suelo aunque sea más estrecho (H54b) |
| `threshold` | `0.5` m | Distancia vertical máxima a la superficie provisional | Acepta más puntos como suelo, incluida vegetación baja | Más estricto; en terreno rugoso se pierde suelo |
| `scalar` | `1.25` | Aumenta el umbral en función de la pendiente local | Más tolerancia en laderas | Menos tolerancia en laderas |

`cell`, `slope`, `window` y `threshold` deben ser mayores que 0. Si no lo son, la herramienta devuelve un error.

### CSF (Cloth Simulation)

| Parámetro | Por defecto | Qué controla |
|---|---|---|
| `csf_resolution` | `1.0` m | Tamaño de la malla de la "tela". Más pequeño da más detalle y necesita más densidad. |
| `csf_rigidness` | `3` | Rigidez de la tela: `1` = montañoso, `2` = ondulado, `3` = llano. |
| `threshold` | `0.5` m | Distancia máxima a la tela para considerar un punto como suelo. |

Los demás parámetros de `filters.csf` (iteraciones, paso, suavizado de pendientes) quedan con los valores por defecto de PDAL y no se exponen.

### PMF

`classify_ground(method="pmf")` pasa `cell` como `cell_size`, `slope` como `slope`, `window` como `max_window_size` y `threshold` como `max_distance`. Ten en cuenta que, con los valores por defecto de la herramienta (`slope=0.15`, `window=18`, `threshold=0.5`), PMF trabaja bastante más estricto que con los valores por defecto propios de PDAL. Si usas PMF, ajusta los parámetros explícitamente y compara con SMRF.

### Punto de partida por tipo de terreno

Valores **orientativos** para una primera pasada con `profile="manual"`. Con `profile="auto"`, los valores salen del perfil elegido (tabla de perfiles, arriba). Ajusta después con la tabla de síntomas.

| Terreno | SMRF | CSF | Comentario |
|---|---|---|---|
| **Llano** (agrícola, sabana) | `slope=0.10–0.15`, `window=18`, `threshold=0.3–0.5` | `csf_rigidness=3`, `threshold=0.3–0.5` | Bajar `threshold` ayuda contra cultivos y pasto alto clasificados como suelo. |
| **Ondulado** | Valores por defecto (`0.15`, `18`, `0.5`, `1.25`) | `csf_rigidness=2` | Es el caso para el que están pensados los valores por defecto. |
| **Montañoso** | `slope=0.3–0.5`, `window=10–18`, `scalar=1.25–2.0` | `csf_rigidness=1` | Con ventanas grandes se pueden recortar crestas: valida con vistas frontales. |
| **Urbano** | `slope=0.15–0.2`, `window=30–40`, `threshold=0.3–0.5` | Menos recomendado | `window` debe superar la mitad del ancho del edificio más grande. |
| **Bosque denso** | `slope` según el relieve, `threshold=0.3–0.5`, `cell=1.0–2.0` | `csf_rigidness` según el relieve, `csf_resolution=1.0–2.0` | El problema suele ser la falta de retornos de suelo, no los parámetros: revisa `analyze_gaps`. |

Las sugerencias para montaña (`slope` 0,3–0,5) y urbano (`window` 30–40) son las mismas que da la descripción de la herramienta.

### Síntomas y corrección

Revisa siempre la clasificación con `view(color_by="classification", orientation="front")` y `orientation="side"`, y con un perfil sobre un MDT preliminar.

| Síntoma | Causa probable | Corrección |
|---|---|---|
| Crestas de taludes, bordes de terraplén o cimas cortados (quedan como no suelo) | `slope` demasiado bajo para el relieve | SMRF: subir `slope` (0,3–0,5) y, si hace falta, `scalar`. CSF: bajar `csf_rigidness` a 1 o 2. |
| Lomas o cimas pequeñas aplanadas | `window` grande en relieve abrupto | Bajar `window` (10–15) y validar que los edificios sigan saliendo. |
| Techos o naves clasificados como suelo | `window` menor que el tamaño del edificio | SMRF/PMF: subir `window` por encima de la mitad del ancho del edificio (30–40 en zonas urbanas). |
| Vegetación baja o arbustos como suelo | `threshold` demasiado permisivo | Bajar `threshold` (0,2–0,3). Lo que quede como picos aislados se corrige con `refine_dtm` (despike). |
| Muy poco suelo en terreno llano | `threshold` demasiado estricto, o mucho ruido sin marcar | Subir `threshold` (0,5–0,7) y comprobar que se ejecutó `clean_noise`. |
| Pozos puntuales en el MDT | Puntos bajos por multitrayectoria no marcados | `clean_noise` con `low_points=True` (por defecto) y, después, `refine_dtm`. |
| Bordes de vía, bordillos o muros bajos suavizados | `slope` bajo o `threshold` alto | Subir ligeramente `slope`; no suavizar el MDT después. |
| Suelo con "escalones" o huecos regulares en nubes poco densas | `cell` o `csf_resolution` menores que el espaciado | Subir `cell` o `csf_resolution` a 1,5–2 veces el espaciado de suelo. |

Cambia un parámetro cada vez y compara el porcentaje de suelo (`classes` en el resultado) y las vistas. Cada intento queda registrado en `jobs.jsonl` con un archivo de salida distinto, así que se pueden comparar.

## 3. Limpieza de ruido

`clean_noise` marca el ruido como clase 7. Por defecto **no lo borra** (`remove=False`).

| Parámetro | Por defecto | Uso |
|---|---|---|
| `method` | `statistical` | `statistical`: distancia media a `mean_k` vecinos mayor que media + `multiplier`·σ. `radius`: menos de `min_k` vecinos dentro de `radius`. |
| `mean_k` | `8` | Vecinos para el método estadístico. Subirlo (12–16) estabiliza el resultado en nubes densas. |
| `multiplier` | `2.5` | Más bajo es más agresivo. El valor por defecto es algo más conservador que el de PDAL (2,0). |
| `radius` | `1.0` | Método `radius`: unas 2–3 veces el espaciado de la nube. |
| `min_k` | `2` | Método `radius`: vecinos mínimos para no ser ruido. |
| `low_points` | `True` | Aplica además `filters.elm` (Extended Local Minimum) con sus valores por defecto de PDAL, para los puntos aislados por debajo del terreno. |

Recomendaciones:

- Empieza con los valores por defecto y revisa la vista con `color_by="classification"`. El ruido aparece en magenta.
- Si la nube tiene **cables o torres**, el método estadístico puede marcarlos como ruido. Revisa esas zonas antes de usar `remove=True`.
- Con densidad muy irregular (bordes de pasada, solapes), un `multiplier` bajo marca como ruido los puntos legítimos de los bordes. Mantén 2,5 o súbelo a 3,0.
- `remove=True` produce `*_limpia.*`. Úsalo solo cuando la limpieza esté validada.

## 4. Control de huecos del MDT

`create_surface(kind="dtm")` aplica por defecto el control de huecos (`gap_control=True`). `analyze_gaps` hace el mismo cálculo **antes** de generar el MDT y devuelve un mapa, para decidir la política.

### Cómo se decide cada hueco

1. Un **hueco** es un grupo conectado de celdas sin puntos de suelo dentro de la huella de datos.
2. Su **causa** se asigna así:
   - si al menos la mitad de sus celdas tienen algún punto (no de suelo), es una oclusión: `ocluido_edificacion` si hay puntos de clase 6 y al menos tantos como de clases 3–5; `ocluido_vegetacion` si hay puntos de clases 3–5 (y menos de clase 6); `ocluido_sin_clasificar` si no hay ningún punto de clases 3–6 (la nube no pasó por `classify_above_ground`);
   - si no, es `sin_datos` (agua, sombra de escaneo, pérdida de señal).
3. Su **acción** depende de `void_policy` (tabla siguiente).
4. Fuera de la huella de datos el MDT siempre queda sin dato.

> **Importante: ejecuta `classify_above_ground` antes de `analyze_gaps` o `create_surface`.** La causa de una oclusión se decide con las clases 3–6. Si la nube solo tiene suelo y clase 1, todas las oclusiones (bosque denso, pero también techos) se etiquetan como `ocluido_sin_clasificar` y, con `mask_large`, se tratan como vegetación: se interpolan solo si son pequeñas o estrechas y, si no, **quedan sin dato**, también bajo los edificios grandes. `process_terrain` no ejecuta `classify_above_ground`.

### Políticas (`void_policy`)

| Política | Qué hace | Cuándo elegirla |
|---|---|---|
| `mask_large` (por defecto) | Interpola un hueco si su área es ≤ `fill_max_area_m2`, **o** si su celda más lejana está a ≤ `max_interp_dist_m` del suelo, **o** si está bajo una edificación (`ocluido_edificacion`). Los demás (`ocluido_vegetacion`, `ocluido_sin_clasificar`, `sin_datos`) quedan sin dato. | Entregables en general: MDT de suelo desnudo que no inventa cotas en lagunas ni en bosques sin retornos. |
| `interpolate_all` | Interpola todos los huecos dentro de la huella. | Cuando se necesita una superficie continua (modelación hidrológica, software que no acepta sin-dato) y se declara la interpolación con `*_confianza.tif`. |
| `mask_all` | Deja sin dato todo hueco, incluso bajo edificaciones. | Control de calidad estricto, o MDT que se van a comparar con `compare_surfaces`: evita que las zonas interpoladas aparezcan como cambios. |

### Umbrales

| Parámetro | Por defecto | Criterio |
|---|---|---|
| `fill_max_area_m2` | `100.0` | Área máxima de un hueco que se interpola sin más. 100 m² equivale a 100 celdas de 1 m o a 400 de 0,5 m. Bájalo (25–50) para entregables exigentes; súbelo en terreno llano y homogéneo. |
| `max_interp_dist_m` | `5.0` | Distancia máxima al suelo medido que se acepta interpolar. Un hueco se interpola si **todas** sus celdas están a esta distancia o menos, aunque su área sea grande: una franja de hasta unos 10 m de ancho se interpola con cualquier longitud. Bájalo (2–3) en relieve abrupto, donde la cota cambia mucho en pocos metros. |
| `tin_max_edge_m` | sin límite | Longitud máxima de arista del TIN (`filters.faceraster`). Evita triángulos largos sobre vacíos. Un valor orientativo es 3–5 veces el espaciado de suelo. |
| `fill_gaps` / `max_fill_px` | `True` / `20` | Relleno previo de celdas sin dato con `gdal.FillNodata`, hasta 20 celdas de distancia. Se aplica **antes** del control de huecos, que después vuelve a enmascarar lo que corresponda. |

Si limitas el TIN con `tin_max_edge_m`, usas `method` distinto de `tin` o el hueco supera `max_fill_px`, el relleno previo no alcanza a cubrir los huecos grandes. Por eso, con `gap_control`, después de enmascarar se rellena con `gdal.FillNodata` cada hueco marcado como "interpolado" que siga sin dato, con una distancia de búsqueda acorde a su celda más lejana al suelo. El resultado informa `filled_interpolated_cells` y `interpolated_cells_left_empty` (debería ser 0).

### Productos de control

- `*_confianza.tif`: distancia en metros de cada celda a la celda con suelo más cercana (0 en celdas medidas). Útil para decidir dónde no fiarse de la cota.
- `*_huecos.gpkg`: polígonos con `area_m2`, `causa`, `dist_max_m` y `accion`. Son las zonas que conviene revisar en CloudCompare. Solo se crea si hay huecos.
- Si ya existe un archivo con ese nombre (por ejemplo, de un MDT anterior que se borró), estos productos reciben el sufijo `_2`, `_3`…, igual que el resto de salidas: nunca se sobrescriben.
- `analyze_gaps` admite `allow_unknown_crs=True`, como `create_surface`, para nubes sin CRS cuyas coordenadas ya están en metros.

## 5. Generalización de curvas de nivel

`make_contours` genera las curvas sobre una copia suavizada en memoria; **el MDT en disco no cambia**.

Para una guía práctica de cuándo suavizar las curvas y cuándo refinar el MDT, con ejemplos de petición, ver [Refinar después](flujo-de-trabajo.md#refinar-después-suavizar-curvas-como-en-global-mapper).

| Parámetro | Por defecto | Criterio |
|---|---|---|
| `interval` | `1.0` | Equidistancia. No debe ser menor que la incertidumbre vertical del MDT; como orientación, al menos el doble. |
| `base` | `0.0` | Cota de referencia de la serie de curvas. |
| `index_every` | `5` | Cada cuántas curvas hay una maestra: con `interval=1` hay maestras cada 5 m. Las maestras se identifican redondeando `(cota − base) / interval`. `0` desactiva las maestras. |
| `smooth_sigma_px` | `1.0` | Sigma del suavizado gaussiano, **en celdas**. `0` = curvas sin suavizar. |
| `min_closed_length` | 10 × celda | Descarta los bucles **cerrados** más cortos que esto (m). Las curvas abiertas, que tocan un borde o un vacío, nunca se descartan. `0` conserva todos. |
| `simplify_tolerance_m` | `0` | Douglas-Peucker sobre los vértices de cada curva, después del filtro de bucles (m, en planta). Solo quita vértices: los que quedan son de la curva original, con su cota exacta, y ninguno se aparta más de la tolerancia. Los bucles siguen cerrados. Ningún tramo se aparta del MDT entregado más que max(0,5 × `interval`, lo que ya se apartaba la curva sin simplificar), medido cada 0,1 × celda: el que se pasa conserva más vértices (`segments_split_by_dtm`). Una curva que tocaría a otra o a sí misma se deja entera (`unsimplified_by_contact`). `0` = sin simplificar. |
| `dxf_style` | `simple` | Solo con salida DXF. `simple`: el DXF de siempre (dos capas sin color propio). `civil3d`: listo para Civil 3D, con capas `CURVA_MAESTRA` (color 30, 0,35 mm), `CURVA_INTERMEDIA` (31, 0,18 mm) y `COTA_CURVA` (30, 0,18 mm), entidades «por capa», bucles marcados como cerrados, rótulos `TEXT` de la cota sobre las maestras y cabecera métrica. Los colores son una convención (tonos sepia), editable en CAD; no siguen ninguna norma. Verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas); sin probar todavía en Civil 3D. |
| `label_height_m` | `2.0` | Altura de los rótulos en unidades del terreno: altura en el plano (mm) × denominador de la escala / 1000. Con 2 mm en el plano: 1 m a 1:500, 2 m a 1:1000, 4 m a 1:2000, 10 m a 1:5000. |
| `label_spacing_m` | `250.0` | Distancia entre rótulos a lo largo de cada maestra: salen máx(1, redondeo(longitud / `label_spacing_m`)) rótulos, con su posición nominal centrada en su tramo. Cada uno se mueve, dentro de ± `label_spacing_m` / 4 y en pasos de 0,5 m, a donde la curva se aparta menos de la recta del texto, y se gira con esa recta (la cuerda entre los puntos de la curva a ± media longitud del texto). Nunca sobresale de los extremos de la curva; en un bucle, la búsqueda no da la vuelta por el punto de inicio. El resultado cuenta en `labels_not_straight` los rótulos donde la curva se aparta más de 0,25 × altura. Las maestras más cortas que 3 × el rótulo (n.º de caracteres × 0,6 × altura) no llevan ninguno. A 1:1000, 250 m son 25 cm de plano. |
| `label_decimal_sep` | `,` | Separador decimal de los rótulos (`,` o `.`). Los decimales son los de la equidistancia y la base: 1 → `2345`, 0,5 → `2345,5`, 0,25 → `2345,25`. |

Recomendaciones:

- **Cartografía general:** `smooth_sigma_px=1–2` y `min_closed_length` por defecto. Con la nube sintética de las pruebas, la generalización deja menos de la mitad de las curvas que sin generalizar.
- **Ingeniería o replanteo:** `smooth_sigma_px=0` o `0.5` y `min_closed_length=0`, para no desplazar las curvas respecto a los datos.
- **Micro-relieve real** (montículos, hoyos, acopios pequeños): `min_closed_length=0`, porque estos bucles son información.
- Como `smooth_sigma_px` se expresa en celdas, el suavizado real es `smooth_sigma_px × resolución`. Si cambias la resolución del MDT, revisa este valor.
- Con un intervalo pequeño sobre una celda grande en terreno llano, las curvas salen dentadas. Sube el intervalo o la resolución, en lugar de compensar solo con más suavizado.
- **Archivos para CAD (DXF):** `simplify_tolerance_m` de 0,5 × celda quita los vértices de más del trazado celda a celda sin cambiar la forma a la escala del MDT. En una tesela PNOA de 1 km² (MDT de 1 m, curvas de 1 m) con 0,5 m:
  - de 374 991 a 35 037 vértices (−91 %) y de 12,9 a 1,3 MB en DXF;
  - **efecto vertical:** |MDT − cota| a lo largo de las curvas pasa de un p95 de 0,16 a 0,24 m. El máximo no cambia (0,65 m), y lo que supera media equidistancia pasa del 0,02 al 0,04 % de la longitud. El resultado lo informa en `dtm_misfit_before` y `dtm_misfit_after`.
- **Entrega en Civil 3D:** `output_format='dxf'` con `dxf_style='civil3d'`. Los rótulos giran con la curva y nunca quedan al revés (rotación entre −90° y 90°). Ajusta `label_height_m` a la escala del plano y combínalo con `simplify_tolerance_m` para aligerar el archivo. Verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas); sin probar todavía en Civil 3D.
- `process_terrain` expone los mismos controles como `contour_smooth_px`, `min_closed_length` y `simplify_tolerance_m`, y `dxf_style`, `label_height_m`, `label_spacing_m` y `label_decimal_sep` con el mismo nombre (con `contour_format='dxf'`).

## 6. Refinamiento del MDT (`refine_dtm`)

`refine_dtm` escribe un MDT nuevo (`*_refinado.tif`) y un mapa de cambios. Tiene dos etapas independientes.

### Despike (picos y pozos)

| Parámetro | Por defecto | Criterio |
|---|---|---|
| `despike_threshold` | `0.3` m | Una celda que se aparta más que esto de la mediana de su ventana se sustituye por esa mediana. `0` desactiva el despike. |
| `despike_window` | `3` celdas | Ventana de la mediana; se redondea a impar y como mínimo es 3. `3` elimina picos de una celda; `5` elimina grupos de unas 2 × 2 celdas. |

- El umbral debe ser **mayor que el micro-relieve real** a la escala de la celda: bordillos (≈ 0,15 m), cunetas, bordes de talud. Con un umbral demasiado bajo se borran líneas de quiebre. Orientación: 0,2–0,3 m en terreno llano urbano; 0,5–1,0 m en terreno rugoso.
- Ventanas grandes eliminan también rasgos reales. No pases de 5 sin revisar el mapa de cambios.
- **El despike no está limitado por `max_change`.** Una celda corregida puede moverse lo que haga falta para llegar a la mediana local. Revisa `max_raise_m` y `max_lower_m` en el resultado.

### Suavizado

| Parámetro | Por defecto | Criterio |
|---|---|---|
| `smooth` | `none` | `gaussian` (sigma en celdas) o `median` (ventana = `sigma`, redondeada a impar ≥ 3). |
| `sigma` | `1.0` | Debe ser mayor que 0 aunque no se suavice. |
| `max_change` | `0.10` m | Tope de cambio vertical por celda **del suavizado**. `None` = sin tope. |

- Fija `max_change` a partir de la **tolerancia vertical del levantamiento** y nunca por encima de ella. Una práctica prudente es usar como mucho la mitad: con una tolerancia de ±10 cm, `max_change=0.05`.
- Si no conoces la tolerancia, pregúntala antes de suavizar. Así lo indican las instrucciones del servidor.
- `gaussian` reduce la rugosidad general; `median` respeta mejor los bordes.
- Usa el resultado (`cells_changed_pct`, `rms_change_m`, `max_raise_m`, `max_lower_m`) y el mapa `*_refinado_cambios.png` para decidir si el cambio es aceptable.

## 7. Clasificación sobre el suelo (`classify_above_ground`)

Clasifica según la altura sobre el terreno (`filters.hag_nn`). Requiere puntos de suelo (clase 2). Solo reclasifica los puntos sin clasificar (clases 0 y 1) y los de clases 3–6 de una pasada anterior; conserva el suelo (2), el ruido (7, 18), el agua (9), los puentes (17) y cualquier otra clase asignada antes.

Los puntos reclasificables que quedan más de 0,3 m **por debajo** del suelo no se marcan como vegetación: quedan como no clasificados (1) y el resultado los cuenta en `below_ground_points`. Suelen ser ruido bajo no detectado o suelo que `classify_ground` no reconoció; conviene revisarlos.

| Parámetro | Por defecto | Efecto |
|---|---|---|
| `low_veg_max` | `0.5` m | Hasta esta altura → clase 3 (vegetación baja). Incluye los puntos a ras del terreno (hasta 0,3 m por debajo). |
| `medium_veg_max` | `2.0` m | Hasta esta altura → clase 4; por encima → clase 5. |
| `detect_buildings` | `True` | Activa la detección de edificaciones (clase 6). |
| `building_min_height` | `2.5` m | Solo los puntos más altos que esto se consideran para edificaciones. |
| `building_min_area` | `20.0` m² | Área mínima del **rectángulo envolvente** del objeto. |
| `building_min_planar` | `0.5` | Fracción mínima de puntos planos y horizontales del objeto. |

Cómo se detectan las edificaciones: los puntos altos se agrupan en objetos (puntos a menos de 1 m entre sí, mínimo 30 puntos). Un punto es "plano y horizontal" si su planaridad es > 0,7 y su normal tiene |Nz| > 0,8, es decir, una inclinación menor de unos 37°. Estos valores internos son fijos.

Ajustes orientativos:

- **Techos a dos aguas o inclinados:** bajar `building_min_planar` a 0,3–0,4. Los techos de más de unos 37° de inclinación no cuentan como planos.
- **Bosque denso o árboles pegados a casas:** subir `building_min_planar` a 0,6–0,7. Cuando un árbol toca un techo, ambos forman un solo objeto y la fracción plana baja.
- **Vehículos o contenedores detectados como edificios:** subir `building_min_area` a 40–50 m² y `building_min_height` a 3 m.
- **Casetas o construcciones bajas no detectadas:** bajar `building_min_height` a 2,0 m y `building_min_area` a 10 m².
- **Nubes poco densas** (espaciado ≥ 1 m entre puntos de techo): los techos se fragmentan en objetos pequeños o no llegan a 30 puntos, y se pierden. En ese caso la detección es poco fiable.
- El área es la del rectángulo envolvente, así que un edificio en L o girado respecto a los ejes aparece más grande de lo que es.

La clasificación es geométrica y orientativa. Para entregables, revisa el resultado con `view(color_by="classification")` y corrige en CloudCompare.

## 8. Superficie TIN en LandXML (`export_surface`)

`export_surface` escribe la superficie TIN del MDT en LandXML 1.2, para Civil 3D, 12d, TBC, Carlson o InfraWorks. `process_terrain` la añade con `surface_format='landxml'`. **Verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a ≤ la tolerancia; ArcGIS no toma el CRS del archivo); sin probar todavía en Civil 3D.**

| Parámetro | Por defecto | Qué hace |
|---|---|---|
| `tin_tolerance_m` | `0.05` | Diferencia vertical máxima entre la superficie y la malla completa del MDT (TIN₀), en todo punto. `0` = TIN₀: un nodo por celda con dato y unas 2 caras por celda. |
| `surface_name` | nombre del MDT | Nombre de la superficie dentro del archivo. |
| `surface_tolerance_m` | `0.05` | El mismo control en `process_terrain` (con `surface_format='landxml'`). |

**Qué garantiza:**
- **Cota en todo punto:** |TIN − TIN₀| ≤ `tin_tolerance_m` en los nodos y entre ellos. Se comprueba de forma exacta: en los nodos del MDT y en los cruces de cada arista con la malla. Las cotas se escriben a mm, y ese redondeo ya va descontado.
- **Contorno y huecos:** los mismos que los del MDT. Ninguna cara cae sobre una celda sin dato, y el área es la misma.
- **Nodos aislados:** las celdas con dato que no forman ningún triángulo no se escriben; el resultado las cuenta en `isolated_nodes_omitted`.
- **CRS:** EPSG del CRS horizontal, también si el MDT tiene un CRS compuesto, y nombre del datum vertical («no declarado» si no lo tiene).
- **Determinismo:** la misma entrada da los mismos bytes. La fecha del archivo es la del MDT.

El resultado y la descripción de la superficie (`desc`) informan el error máximo, el RMS y la media con signo (TIN − MDT), medidos en los nodos del MDT.

**Cifras medidas:**
- **Tesela de 1 km², MDT de 0,5 m (4 M de celdas):**

  | `tin_tolerance_m` | Caras | Tamaño | Tiempo | Pico de RAM | RMS | Media con signo |
  |---|---|---|---|---|---|---|
  | 0 (TIN₀) | 7,99 M | 448 MB | 1,2 s | 174 MB | 0 | 0 |
  | 0,02 | 5,66 M (0,71 × TIN₀) | 315 MB | 20 s | 530 MB | 4,4 mm | −0,01 mm |
  | **0,05** | **2,72 M (0,34 ×)** | **147 MB** | **12 s** | **337 MB** | **15,6 mm** | **−0,01 mm** |
  | 0,10 | 1,08 M (0,13 ×) | 57 MB | 7 s | 233 MB | 33,2 mm | −0,11 mm |

- **Recorte de dron de ~0,9 ha, MDT de 0,125 m, con huecos:** con 0,05 m quedan 0,10 M de caras (0,09 × TIN₀), 5,2 MB y RMS de 15,1 mm.

**Cómo elegir la tolerancia.** La simplificación suma su error al del MDT. Los dos se suman en cuadratura, así que una tolerancia pequeña frente a la exactitud del MDT apenas se nota.
- **Regla de presupuesto:** que la simplificación no añada más de un 10 % a la NVA del mejor MDT medido en las pruebas de exactitud (3,77 cm, conjunto H de la tabla de exactitud del README). Es decir, RMS ≤ 1,73 cm.
- **Con 0,05 m:** el RMS es de 1,56 cm, y √(3,77² + 1,56²) = 4,08 cm (+8 %): cumple, y por eso es el valor por defecto. El sesgo (−0,01 mm) es despreciable en volúmenes.
- **Para un MDT más exacto o un uso más exigente** (replanteo, volúmenes pequeños): baja la tolerancia o usa `0`. Compara el RMS que informa el resultado con la exactitud de tu levantamiento (`check_accuracy`).
- **Para visualización o anteproyecto:** 0,10 m da archivos 2,5 veces más pequeños.

**Notas:**
- Necesita el núcleo compilado: `python scripts/build_core.py` (Rust, destino GNU). Sin él, solo falla `export_surface`, con la orden para compilarlo.
- El MDT debe estar en un CRS proyectado en metros, norte arriba y sin rotación.
- Antes de leer el MDT se estima la RAM (con `tin_tolerance_m > 0`, en el peor caso, unos 160 B por celda). Si no cabe, se para; `allow_large=True` salta esta comprobación.

## 9. Líneas de quiebre (`breaklines`)

Un MDT hecho solo con LiDAR **redondea los pliegues**: en un borde de vía, una cuneta, una cresta o un pie de talud, la celda queda a medias entre los dos planos, con un error de hasta pendiente × espaciado / 2. Una línea de quiebre medida en campo (GNSS o estación total) **manda sobre la nube en su entorno**, y el MDT reproduce el pliegue. Se pasa con `breaklines` en `create_surface` (solo MDT TIN), `process_terrain` (también por teselas) y `process_batch`.

**Cómo se impone.**
1. Cada línea se densifica cada `breakline_spacing_m`, con la cota interpolada entre los vértices medidos.
2. Se quitan los puntos de suelo a menos de `breakline_clearance_m` de la línea (el pasillo).
3. Los puntos de la línea entran en la triangulación como datos.

Así cada tramo queda como **arista del TIN**: el círculo que tiene el tramo como diámetro no contiene ningún otro punto. Se comprueba siempre, de forma exacta, y no hace falta una triangulación restringida. Las clases de la nube no cambian.

| Parámetro | Por defecto | Qué hace |
|---|---|---|
| `breaklines` | — | Archivo de líneas 3D: DXF (`POLYLINE` 3D, `LWPOLYLINE` con elevación, `LINE`), GPKG, SHP o GeoJSON. |
| `breakline_spacing_m` | 0,5 × celda | Paso de densificación. |
| `breakline_clearance_m` | el paso | Pasillo sin suelo a cada lado de la línea. Debe ser ≥ paso / 2. |
| `allow_breakline_offset` | `False` | Sigue aunque las líneas no casen en cota con la nube (ver la salvaguarda). |

**Reglas de entrada.** Cada una da un error claro con la ubicación; ninguna se salta con un parámetro.
- **Z obligatoria.** Una línea 2D no sirve.
- **El CRS de las líneas es el del MDT.** Si el archivo no declara CRS (un DXF), se asume el del MDT y se avisa.
- **Menos de 2 vértices** y **autointersecciones**: error.
- **Cruces:** dos líneas que se cruzan deben tener la misma cota en el cruce. Con |ΔZ| ≤ 1 cm se aceptan: el cruce pasa a ser un vértice común, con la media de las dos cotas, y se informa. Con más, error. Dos líneas superpuestas también dan error.
- **Líneas cercanas:** si dos tramos que no comparten vértice están a menos del paso en planta, como la parte alta y la baja de un bordillo, se densifican más fino (paso ≤ distancia / 2) y se informa.
- **Caras verticales:** a menos de 1 cm en planta con más de 1 cm de desnivel (un bordillo dibujado a plomo), error. Un MDT 2,5D no las representa: separa las dos líneas al menos 2 cm.
- **Ángulo mínimo:** dos tramos de un mismo vértice que forman menos de 5° dan error. Ábrelo o separa las líneas.
- **Tramos cortos plegados:** una polilínea doblada sobre sí misma en ángulo agudo, en menos de 1 m, da error con su ubicación: simplifícala o separa sus tramos. Casi siempre es ruido de digitalización.
- **Fuera del MDT:** lo que cae fuera se recorta antes de cualquier comprobación y antes de densificar. Se deja un margen de unos pocos metros (el pasillo, más lo que necesitan los vértices de ángulo cerrado), así que un archivo regional de líneas o un vértice erróneo lejano no encarecen el cálculo. El resultado informa cuánto se recortó.
- **Tope:** más de 20 millones de puntos densificados dentro del MDT es un error. Revisa el CRS de las líneas o recorta el archivo.

Junto a vértices y cruces, la densificación pone los primeros puntos de todos los tramos a las mismas distancias del vértice (capas concéntricas). Así la garantía vale con cualquier ángulo a partir de 5°.

**Salvaguarda del datum vertical.** En cada vértice medido se calcula el residuo entre la línea y el TIN de la nube sin líneas.
- **Si la mediana de |residuo| supera 0,25 m, se detiene.** El error nombra la causa probable: alturas elipsoidales frente al datum vertical del MDT (decenas de metros), otro datum vertical (decímetros), o líneas de otro proyecto o de otra fecha.
- **`allow_breakline_offset=True`** sigue igualmente y lo deja escrito en el resultado. Úsalo solo si la diferencia es real, por ejemplo una obra nueva.
- **Los vértices con |residuo| > 0,30 m** salen en la capa `quiebres_discrepancia` de `*_huecos.gpkg`, con su residuo.
- El resultado informa la mediana, el p95 y el máximo.

**Confianza.** En la banda 1 de `*_confianza.tif`, los puntos de la línea cuentan como dato medido: la distancia al dato es 0 sobre la línea.

**Efecto y coste medidos.** En una tesela PNOA de 1 km² con 10 km de líneas trazadas sobre su propio MDT de 0,5 m:
- **Celdas que cambian:** el 1,7 %. Fuera de la franja de 1 m del borde exterior del MDT, todas están a menos de 10 m de una línea (p99 a 2,4 m).
- **Borde exterior:** donde una línea llega al borde del MDT, cambia los triángulos del casco del TIN. En la franja de 1 m del borde (la misma que acota «por teselas = entero», H38), las celdas cambian hasta a 27 m de la línea y, lejos de ella, hasta ~0,2 m. Esos triángulos de borde ya son poco fiables sin líneas.

  | En la franja, distancia a la línea | Celdas | \|Δz\| máximo | p95 |
  |---|---|---|---|
  | 0–1 m | 139 | 1,04 m | 0,30 m |
  | 1–2 m | 95 | 0,43 m | 0,29 m |
  | 2–5 m | 138 | 0,37 m | 0,31 m |
  | 5–10 m | 103 | 0,34 m | 0,24 m |
  | 10–30 m | 91 | 0,17 m | 0,16 m |

  Junto a la línea, el cambio es el propio pliegue que impone. Las líneas de esta medición van rectas entre vértices cada 10 m, así que se apartan del relieve entre ellos.
- **Coste:** `create_surface` tarda un 5 % más; la RAM no cambia.

**Cómo preparar las líneas.**
- **Civil 3D:** exporta las líneas características o las polilíneas 3D a DXF (polilínea 3D, con una cota por vértice) o, desde Map 3D, a SHP o GPKG con Z. Una `LWPOLYLINE` solo tiene una cota para toda la línea: sirve para bordes horizontales, no para una cuneta con pendiente. Exporta en el mismo sistema de coordenadas y con el mismo datum vertical que la nube.
- **QGIS:** guarda las líneas en una capa `LineStringZ` (GPKG). Si vienen de puntos GNSS, une los puntos en el orden del levantamiento (Procesamiento → «Puntos a ruta») conservando la Z. Revisa el CRS de la capa antes de exportar.
- **En los dos casos:** mide los cruces con una sola cota, no dupliques un tramo en dos líneas y no digitalices a mano zigzags de pocos centímetros.

**Lo que no hace todavía.**
- No extrae las líneas de la nube: eso es el paso 2.
- No escribe las líneas como `Breaklines` en el LandXML. La superficie de `export_surface` sale del MDT, que ya lleva el pliegue a la resolución de la celda.
- La exactitud con datos reales no está validada con líneas de campo independientes; las pruebas son analíticas (ver el README).

## 10. Eje, abscisado y secciones transversales (`cross_sections`)

`cross_sections` toma un **eje en planta** y un MDT, y entrega el abscisado, el perfil longitudinal y las secciones transversales. El eje puede ser un archivo con una sola línea (DXF, GPKG, SHP o GeoJSON), un WKT `LINESTRING` o una lista de vértices. La Z del eje se ignora. Sin rasante, la herramienta solo muestrea el MDT. Con `grade_line` y `template` añade la sección de diseño, las áreas de corte y relleno y los volúmenes (ver abajo).

**Abscisado.** Abscisa = `start_station_m` + distancia a lo largo del eje, en el sentido en que se digitalizó (`reverse=True` lo invierte). Las secciones redondas llevan los decimales del intervalo (K1+240; K0+012,5 con 2,5 m). Las demás (inicio, fin y vértices) van siempre al centímetro (K1+234,57), así que un rótulo nunca redondea una abscisa que no es redonda. El separador es `label_decimal_sep`. La abscisa numérica (`abscisa_m`) va completa en los CSV y en el GPKG.

**Dónde hay secciones.**
- En las abscisas múltiplos de `interval_m` (K0+020, K0+040…), aunque el inicio no sea redondo.
- En el inicio y en el fin del eje.
- Con `at_vertices`, en los vértices que giran al menos `vertex_min_deflection_deg` (5° por defecto; con 0, en todos).
- Dos candidatas a menos de 1 mm son una sola sección. El tipo (`inicio`, `fin`, `vertice`, `redonda`, o varios unidos con «+») va en el resumen.

**Por qué el umbral de deflexión.** Un eje exportado de CAD como polilínea densa aproxima cada curva con muchos vértices que giran 1° o menos. Una sección en cada uno de ellos va perpendicular a la bisectriz, y la redonda vecina, perpendicular a su tramo. Dos secciones a d metros a lo largo del eje, con un ángulo Δθ entre ellas, se cortan a d/Δθ del eje. Una redonda a 0,1 m de un vértice que gira 1° corta la del vértice a unos 11 m del eje, dentro de un ancho normal. Por eso solo se pone sección en los vértices que son puntos singulares (los PI de tangentes). El valor de 5° es de la herramienta, no de una norma.

**Dirección y lados.**
- La sección va perpendicular a la tangente del eje. En un vértice, va perpendicular a la bisectriz de los dos tramos (en un polígono regular, radial). En un eje cerrado, el inicio y el fin usan la bisectriz del último tramo y el primero.
- **Convención de lados (la de Civil 3D):** desplazamiento **negativo a la izquierda** y positivo a la derecha, mirando en el sentido del abscisado. El resultado la repite en `side_convention`, y el resumen da la dirección de la derecha de cada sección (`dir_derecha_x`, `dir_derecha_y`).

**Muestreo.**
- Cada sección se muestrea de −`left_m` a +`right_m` cada `step_m` (por defecto 0,5 × celda). Usa el mismo bilineal que `extract_profile`, exacto sobre un plano cuando las cuatro celdas vecinas tienen dato.
- Junto a un borde o a un hueco del MDT toma la celda más cercana. Fuera del dato, la muestra queda sin cota (vacía en el CSV): no hay error.
- El perfil longitudinal pasa exactamente por la abscisa de cada sección. Así, la muestra de desplazamiento 0 tiene la misma cota que el perfil.

**Valores por defecto.** `interval_m=20`, `left_m=20` y `right_m=20` son **valores de la herramienta, no de una norma**: ajústalos según el proyecto (tipo de vía, etapa del estudio, ancho del corredor). `vertical_exaggeration` solo cambia el dibujo de las secciones en el DXF, nunca las cotas de los CSV ni del GPKG.

**Cruces.** Si el eje gira más de lo que permite el ancho, dos secciones se cruzan dentro de su ancho. El resultado da los pares (`crossing_pairs`) y las secciones afectadas, con un aviso. En el GPKG, el campo `cruza` cuenta los cruces de cada sección. Para resolverlo, reduce `left_m` o `right_m` en la curva o aumenta `interval_m`.

**Confianza.** Si junto al MDT está su `*_confianza.tif`, cada muestra lleva la distancia al dato medido (`dist_dato_m`). El resumen de cada sección da la fracción con cota (`frac_medida`) y la que está a ≤ 1 celda del dato (`frac_a_1_celda`).

**Salidas.**
- `perfil_eje.csv` y `.png`: el perfil longitudinal, con las abscisas redondas rotuladas.
- `secciones.csv`: una fila por muestra, con abscisa, desplazamiento, X, Y, Z y distancia al dato. `secciones_resumen.csv`: una fila por sección.
- `secciones.gpkg`: capas `eje`, `secciones` y `abscisas`.
- `secciones.dxf`:
  - la planta en coordenadas reales (capas `EJE`, `SECCION_PLANTA` y `ABSCISA_TEXTO`);
  - a la derecha, las secciones en una cuadrícula (`SECCION_PERFIL`, con la marca del eje en `SECCION_EJE`, el origen en `SECCION_ORIGEN` y la abscisa y la cota base en `SECCION_TEXTO`).
  - En la cuadrícula, cada vértice va en (x_origen + desplazamiento, y_origen + (z − cota_base) × exageración). El origen y la cota base de cada sección están en el resumen (`dxf_origen_x`, `dxf_origen_y`, `dxf_cota_base`).
  - Cabecera métrica y rótulos `TEXT`, como el DXF `civil3d` de curvas. Sin probar todavía en Civil 3D.

### Rasante, sección típica, áreas y volúmenes

Con `grade_line` y `template`, `cross_sections` cuelga en cada sección una **sección típica de diseño** de la rasante y entrega sus **chaflanes**, las **áreas de corte y relleno** y el **volumen por áreas extremas**, con el acumulado. Sin `grade_line` no cambia nada. Con `grade_line` y sin `template`, solo se dibuja e informa la rasante (en el perfil y en las secciones).

**La sección típica la da entera el usuario.** No hay valores por defecto ni valores «normativos»: el ancho de la corona, el bombeo y los taludes dependen del proyecto y de su norma, y la herramienta no los fija.

**Rasante (`grade_line`).** PIV como lista `[[abscisa_m, cota], …]` o `[[abscisa_m, cota, Lv_m], …]`, o un CSV con las columnas `abscisa_m`, `cota` y `lv_m` (opcional).
- Entre PIV, la pendiente es recta.
- En un PIV con Lv > 0 hay una **curva vertical parabólica simétrica** del PCV = PIV − Lv/2 al PTV = PIV + Lv/2: y(s) = z_PCV + g₁·(s − s_PCV) + (g₂ − g₁)/(2·Lv)·(s − s_PCV)². En el PIV, la cota es z_PIV + (g₂ − g₁)·Lv/8.
- Errores: abscisas no crecientes, Lv en el primer o el último PIV, curvas que se solapan, o una rasante que no cubre el eje.
- El perfil y las secciones usan la misma rasante en la misma abscisa.

**Convenciones de la sección típica (`template`)**, con las cuatro claves obligatorias:
- `half_width_m` (b): semiancho de la corona. La **rasante es la cota del eje de la corona**.
- `crossfall_pct`: bombeo, **hacia abajo desde el eje hacia los bordes**: la corona tiene cota z_r − (bombeo/100)·|x|.
- `cut_slope_h` y `fill_slope_h`: taludes en **H:V, horizontal por 1 de vertical**. Un talud 1,5 baja 1 m cada 1,5 m (Δz = Δx/m), no 1,5 m por metro.
- El talud de cada lado lo decide el terreno **en el borde de la corona**: si está por encima o a la misma cota, es corte; si no, relleno. No lo decide el terreno en el eje.
- El **chaflán** es la **primera** intersección del talud con el terreno hacia afuera. Si el terreno vuelve a cortar el talud más lejos (un cerro, una vaguada), esa intersección no cuenta.

**Áreas.** Integral exacta de (terreno − diseño) entre los chaflanes, con el terreno lineal entre las muestras. La parte positiva es corte y la negativa relleno, cortando en los cruces. El CSV de áreas da, por sección, la cota de rasante, la del terreno en el eje, las áreas, los chaflanes (desplazamiento y cota), el talud de cada lado, los anchos de corte y de relleno, y si está completa.

**Secciones incompletas.** Si el chaflán no cae dentro de −`left_m`…+`right_m`, o hay una muestra sin cota entre los chaflanes, la sección es incompleta y la herramienta se detiene con las abscisas y el motivo. Amplía el ancho o, con `allow_partial=True`, exclúyelas: sus tramos quedan sin volumen y se informan.

**Volumen por áreas extremas.** V = (A_i + A_{i+1})/2·Δs entre secciones consecutivas, para el corte y el relleno, con los acumulados de corte, de relleno y neto (diagrama de masas). El método tiene un error conocido: frente a la integral exacta, la diferencia en un tramo es Δs³/12·A''. Con A = h·(10 + h) y h lineal (1 a 3 m en 100 m, secciones cada 20 m), da 2436,0 m³ frente a 2433,3 m³ exactos. Para reducirlo, acorta `interval_m` donde el área cambia de forma no lineal. **No hay factores de esponjamiento ni de compactación**: son volúmenes geométricos en banco.

**En curva horizontal** las secciones van perpendiculares al eje y Δs se mide sobre el eje. No se corrige la excentricidad del centroide de las áreas (teorema de Pappus): con secciones asimétricas en curvas cerradas, el volumen real difiere del calculado.

**Incertidumbre.** Con `sigma_z_m` o `accuracy_json` (las reglas de la sección 11), las áreas se **linealizan** en las cotas del terreno, con los chaflanes y los cruces fijos (ahí el integrando vale 0).
- El peso de cada muestra es su peso trapecial dentro del corte (o del relleno), por Δs̄, la mitad de los tramos que tocan la sección (la mitad en los extremos). Se reparte en las celdas de su bilineal, y con el ráster de pesos se aplica la fórmula de la sección 11.
- Con `sigma_z_m`, la cota conservadora es u_corte = σz·Σ Δs̄·ancho de corte.
- La rasante y la sección típica son de diseño y se toman exactas.
- Se informan u y U95 del corte, el relleno y el neto totales. El CSV de volúmenes da también la u de cada tramo, como información: los tramos están correlacionados y sus u no se suman.

**Salidas nuevas:** `*_areas.csv`, `*_volumenes.csv`; la rasante con sus PIV y la columna terreno − rasante en el perfil (CSV y PNG); la capa `chaflanes` del GPKG (las líneas de chaflán izquierda y derecha, el límite del movimiento de tierras); y en el DXF, la sección de diseño en `SECCION_DISENO` (con la exageración) y el rótulo «C = 24,91 m2  R = 0,00 m2» en `SECCION_TEXTO`.

### K y pendientes de la rasante (H52 paso 3)

Con `grade_line`, `cross_sections` informa la rasante como elemento de diseño: la pendiente de cada tangente y, en cada PIV, el cambio de pendiente, el tipo de curva, K, la externa y el punto alto o bajo. **La herramienta informa K, pendientes y longitudes; no las compara con el Manual del INVÍAS (pendiente, H64).** No hay K mínimo, pendiente máxima ni longitud mínima, y ningún aviso depende de esos valores.

**Convenciones.**
- **Pendientes** g en %, positivas en subida en el sentido del abscisado.
- **A = g₂ − g₁**, en %. Con A < 0 la curva es **convexa (cresta)**; con A > 0, **cóncava (columpio)**.
- **K = Lv / |A|**, en **m por %**: los metros de curva por cada 1 % de cambio de pendiente. Una curva de 120 m con A = −5 % tiene K = 24.
- **Externa E = |A|·Lv / 800**, en m: la distancia vertical entre el PIV y la curva en la abscisa del PIV.
- **Punto alto o bajo:** el vértice de la parábola, en t = −g₁·Lv/(g₂ − g₁) desde el PCV. Se informa solo si hay parábola (Lv > 0 y A ≠ 0) y el vértice cae dentro de la curva (0 ≤ t ≤ Lv). Si no, es `null`: con pendientes del mismo signo, la curva no tiene extremo.
- **Tangente:** el tramo de pendiente constante entre el PTV de una curva (o un PIV sin curva, o el inicio) y el PCV de la siguiente (o un PIV sin curva, o el final). Su longitud es la horizontal, en abscisa.

**Qué se informa.**
- En `grade_line.piv`, por PIV interior, además de lo anterior: `a_pct`, `tipo`, `k_m_por_pct`, `externa_m`, `cota_pcv`, `cota_ptv` y `punto_alto_bajo` ({`abscisa_m`, `cota`} o `null`).
  - En un PIV sin curva (Lv = 0) con cambio de pendiente, el tipo es «quiebre sin curva vertical» y K = 0.
  - Sin cambio de pendiente (A = 0), el tipo es «sin cambio de pendiente» y K es `null`.
- En `grade_line.tangentes`: abscisa de inicio y de fin, longitud, pendiente y cotas de inicio y de fin.
- `*_rasante.csv`, siempre que hay `grade_line`, con o sin `template` y con cualquier `output_formats`.
  - Tiene una fila por elemento en orden de abscisa: tangentes, curvas y PIV sin curva.
  - Cada fila da las abscisas (en número y en texto K0+000) y la longitud, las pendientes de entrada y de salida y las cotas.
  - En los PIV, además, la abscisa y la cota del PIV, A, tipo, K, E y el punto alto o bajo.
  - Cubre toda la rasante dada, aunque exceda el eje. La columna `en_eje` dice si el elemento cae dentro del eje: `sí`, `parcial` o `no`.
- En el perfil:
  - columna `pendiente_rasante_pct`, la derivada analítica de la rasante: g en las tangentes, g₁ + A·t/Lv dentro de la curva. En un PIV sin curva es la del tramo que empieza ahí, la misma convención que la cota;
  - en el PNG, sobre cada curva, el rótulo «A = −5,00 %  K = 24,0  Lv = 120 m»; sobre cada tangente, su pendiente; y el punto alto o bajo, marcado.

**Avisos, no errores.** Son entradas legítimas y la geometría es correcta, pero el topógrafo debe verlas:
- un **quiebre sin curva vertical** (Lv = 0 con cambio de pendiente): «PIV en K0+500: cambio de pendiente de −4,00 % sin curva vertical (Lv = 0)»;
- una **curva sin cambio de pendiente** (Lv > 0 con A = 0): «PIV en K0+500: Lv = 100 m sin cambio de pendiente (A = 0); la curva no hace nada».

**Fuera de este paso:** comprobar K, pendientes y longitudes contra el Manual del INVÍAS (H64); distancias de visibilidad de parada y de adelantamiento; curvas verticales asimétricas; coordinación planta–perfil; rasante en LandXML.

**Fuera de H52 paso 2:** peralte y sobreancho; cunetas, bermas y taludes en terrazas; secciones asimétricas o variables por abscisa; descapote; esponjamiento, compactación y distancias de acarreo; correcciones prismoidal y de curvatura; alineamientos y corredores en LandXML; la superficie de diseño del corredor.

## 11. Incertidumbre de los volúmenes y nivel de detección (`compute_volume`, `compare_surfaces`)

Un volumen sin incertidumbre no se puede cobrar ni certificar. Con la σ de cada superficie, `compute_volume` entrega el corte, el relleno y el neto **± su incertidumbre**, y `compare_surfaces` el **nivel de detección** de un cambio (LoD95). Sin σ, nada cambia: el resultado lleva `incertidumbre` = «sin incertidumbre: no se dio sigma_z ni accuracy_json».

**Modelo (de la herramienta, no de una norma).** El error de cota de una superficie en la celda i es eᵢ = b + εᵢ:
- **b**, sistemático y común a toda la superficie, con incertidumbre típica u_b;
- **εᵢ**, aleatorio, con desviación σ_r y **correlación espacial esférica** de alcance L entre centros de celda: ρ(d) = 1 − 1,5·(d/L) + 0,5·(d/L)³ si d < L, y 0 si no.

Para V = a·Σ wᵢ·dᵢ (a, área de la celda; w, el peso de cada celda: 1 sin polígono y, con polígono, la fracción de la celda que queda dentro), la ley de propagación de la GUM da:

u_V² = (A_w·u_b)² + a²·σ_r²·Σᵢ Σⱼ wᵢ wⱼ ρ(dᵢⱼ), con A_w = a·Σ wᵢ

La parte sistemática no se promedia: un sesgo de 5 cm en 2000 m² son 100 m³, haya 10 o 10 000 celdas. La suma doble se calcula por convolución FFT y es exacta: el núcleo cubre todos los pares de celdas del ráster.

**De dónde sale σ.** Una sola fuente por superficie:
- **`sigma_z_m`** (o `sigma_z_base_m`, `sigma_z_new_m`, `sigma_z_old_m`): la σ vertical total, p. ej. el RMSEV del levantamiento. Como no se sabe qué parte es sistemática, se usa la **cota conservadora**: todo correlacionado, u = A_w·σz. Es la mayor posible, porque ρ ≤ 1. Con solo `sigma_z_m`, `correlation_length_m` es un error.
- **`accuracy_json`** (o `accuracy_json_base`, `_new`, `_old`): el JSON de `check_accuracy`. Del bloque `accuracy_cover` (NVA por defecto) se toman los puntos usados: n, el error medio ME y la desviación típica SD.
  - u_b = √(ME² + SD²/n): el sesgo y la incertidumbre de estimarlo.
  - σ_r = SD. Es conservador: SD incluye también el ruido de los puntos de chequeo.
  - **Sin `correlation_length_m`**, la parte aleatoria se toma totalmente correlacionada (conservador). **Con L**, se usa el modelo esférico. En los dos casos se informan las **cotas** con L = 0 (ruido independiente por celda) y L = ∞.
  - El JSON debe tener el bloque pedido con n ≥ 2. Si es de otro MDT o su veredicto es RECHAZADO, hay un aviso.

**Dos superficies.** Con `base_surface` (o en `compare_surfaces`) hay que dar la σ de las dos; una superficie de diseño se declara con σ = 0. Se suman las varianzas: **se suponen levantamientos independientes**. Con `base_elevation`, la base es una cota fija y exacta.

**Qué se entrega** (bloque `incertidumbre`):
- u (k = 1) y **U95 = 1,96·u** (distribución normal) del corte (pesos w·[d > 0]), el relleno (w·[d < 0]) y el neto (w), con sus partes sistemática y aleatoria, y las cotas L = 0 y L = ∞ cuando hay JSON;
- la fuente de cada σ y el modelo;
- la **zona ambigua**: celdas con |d| < 1,96·σ_celda, con σ_celda² = σ²_superficie + σ²_base. Ahí no se sabe si hay corte o relleno, y la incertidumbre de cada uno es una **linealización**: solo es aproximada. Su área va por separado en el corte y en el relleno, y hay un aviso si pasa del 10 % de alguno de los dos (valor de la herramienta).
- avisos: volumen parcial (el área sin dato no entra en u) y `fill_nodata` (las celdas interpoladas usan la misma σ que las medidas: es optimista).

**El volumen no se corrige por el sesgo.** Si el JSON tiene un error medio de 4 cm, el volumen se entrega tal cual y su incertidumbre lo incluye. Para corregirlo, corrige antes la superficie.

**Nivel de detección (LoD95) en `compare_surfaces`.** LoD95 = 1,96·√(σ²_nueva + σ²_antigua) por celda, con σ² = u_b² + σ_r² (o σz²). Con dos superficies sin cambio real, el 5 % de las celdas lo supera por azar, pero **solo en promedio y sin sesgo entre las dos fechas**: vale cuando el error de cada celda es aleatorio e independiente.
- **Un sesgo entre los levantamientos desplaza toda la DoD.** El sesgo de cada fecha es una sola realización (b₁ − b₂ es el mismo en todas las celdas), así que la fracción marcada puede ir de casi el 0 % a casi el 100 % aunque el LoD lo incluya a través de u_b.
- **Comprueba el sesgo antes de leer la DoD:** con `check_accuracy` en las dos fechas (error medio de cada una) o con la diferencia media en zonas estables conocidas (pavimento, edificaciones, roca).
- `threshold="lod95"`: el umbral es el LoD95.
- Un umbral numérico se respeta, y el resultado da `lod95_m` al lado (con un aviso si es menor).
- La ganancia, la pérdida y el neto llevan su u y U95, con el mismo modelo, sobre las celdas significativas. **No incluyen el sesgo que introduce el propio umbral**: los cambios menores que él quedan fuera de los volúmenes.

**Fuera de este paso:** estimar L (el variograma) desde los datos o los puntos de chequeo; una σ distinta por celda (p. ej. mayor en las interpoladas, desde `*_confianza.tif`); un Monte Carlo no lineal del corte y el relleno; corregir el volumen por el sesgo; la incertidumbre de las secciones transversales.

## 12. Informe técnico de entrega (`make_report`)

`make_report(folder)` escribe, en `topo_out`, `<carpeta>_informe.html` y `<carpeta>_manifiesto.csv` a partir de `topo_out/jobs.jsonl`. El HTML es un solo archivo, sin recursos externos, con estilos de impresión A4. Para el PDF, ábrelo en el navegador y usa «Imprimir → Guardar como PDF». El informe se registra a su vez en `jobs.jsonl`.

**Qué sale del registro y qué del archivo.**
- **Del registro (`jobs.jsonl`), todas las cifras:** parámetros, resultados, avisos, versiones y huellas. El informe no recalcula nada. Si el registro dice que el corte es 166 432,299 m³, eso es lo que aparece, con todos los decimales registrados. Solo cambian el separador decimal (`decimal_sep`) y la agrupación de miles con un espacio fino, a partir de cinco cifras.
- **Del archivo, solo dos cosas:**
  - la cabecera (el CRS de un ráster, una nube o un vector), rotulada «leído del archivo al generar el informe»;
  - su huella sha256.

  La cabecera solo se usa si la huella del archivo coincide con la registrada; si no, sale «no verificable». Nunca se leen píxeles ni puntos.

**Productos y linaje.**
- `products`: los archivos que se entregan. Por defecto, las salidas que ningún trabajo posterior usa como entrada (los productos finales). Para entregar el MDT aunque otros trabajos lo usen, nómbralo en `products`.
- Por cada producto, el informe reconstruye su linaje hacia atrás hasta los datos originales: los archivos que ningún trabajo produjo.
- El **productor** de un archivo es el primer trabajo que lo lista como salida. Las herramientas compuestas (`process_terrain`, `process_batch`) que vuelven a listar los productos de sus pasos aparecen como «resumen de» esos pasos.
- La cadena incluye también las evaluaciones sobre el linaje: `compute_volume`, `check_accuracy`, `compare_surfaces` y `cross_sections`. Si una herramienta se ejecutó varias veces sobre las mismas entradas (p. ej., tres volúmenes con bases distintas), salen todas, rotuladas «ejecución i de N». El informe no elige cuál es la buena. Para dejar alguna fuera a propósito, `exclude_job_ids`; lo excluido se declara en «Limitaciones».

**Estados de integridad** de cada producto, comparando su sha256 actual con la huella vigente (la del último trabajo que lo registró como salida):
- **coincide**: el archivo es el que se registró;
- **modificado después de registrarse**: alguien lo cambió fuera de topo-mcp;
- **no encontrado**: se borró o se movió;
- **sha256 no registrado: integridad no verificable**: registro anterior a H53, sin huellas.

**Carpeta copiada o movida.** Si la carpeta del proyecto se copió (p. ej., al disco del cliente) o se movió, el registro conserva las rutas de donde se escribió. El informe resuelve lo que el registro sitúa en su `topo_out` o en su carpeta de proyecto **en la carpeta que se informa**, y nunca lee un producto fuera de ella. «Limitaciones» lo declara: «el registro se escribió en otra ubicación; los productos se resolvieron en la carpeta actual». Los datos originales que estaban fuera del proyecto se citan como siempre, sin verificar su huella.

Si un trabajo posterior actualizó el producto de forma registrada, la fila lo dice: «actualizado por process_terrain (job_id …) después de create_surface: cambio registrado, no externo». Es el caso del MDT de `process_terrain`, que guarda en sus etiquetas la red canónica después de crearse.

**Privacidad.** Con `include_paths=False` (por defecto), el informe no lleva rutas absolutas: cada archivo se nombra relativo a la carpeta del proyecto, o solo por su nombre si está fuera. Así, el informe no muestra el usuario de Windows ni la unidad. El saneado se aplica a todo el texto, avisos incluidos, y no toca lo que no es una ruta (K0+500, 1:2, H:V, m/%). Con `include_paths=True` las rutas van completas, para uso interno.

**Secciones.**
1. Identificación: título, proyecto, cliente, autor, fecha y versiones.
2. Datos originales.
3. Sistema de referencia de cada producto: horizontal y vertical.
   - Si la cabecera no trae vertical (un GeoTIFF guarda solo el horizontal), se usa la declaración del registro para ese producto o para su MDT de origen, rotulada: «declarado en check_accuracy (job_id …): COLGVD2023 height (EPSG:11513)». Las fuentes son el `dtm_crs` y el `marco_vertical` de `check_accuracy`, y el CRS destino de `reproject`.
   - Si dos declaraciones se contradicen, salen las dos, con un aviso. «Marco vertical no declarado» queda solo si no hay ninguna.
   - Si se usó COLGVD2023, la atribución de QGeoidCOL2023 copiada del registro.
4. Cadena de procesamiento, en orden cronológico, con parámetros, resultados y **todos** los avisos.
5. Productos entregables, con su huella y su estado.
6. Exactitud: la frase de `check_accuracy` literal, o «Sin control de exactitud absoluta».
7. Volúmenes, siempre con su base (cota o superficie de referencia) y su incertidumbre, o «sin incertidumbre».
8. Limitaciones y avisos.

**Registros anteriores.** Con un `jobs.jsonl` anterior a H53, el informe se genera igual. El linaje se reconstruye por las rutas, y donde falte la versión, la huella o el padre sale «no registrado». Una línea dañada del registro (p. ej., cortada por un corte de luz) se omite y se avisa con su número de línea.

**Fuera de este paso:** el PDF nativo (necesita una biblioteca que hoy no está en el entorno); plantillas con logotipos; firma digital; comprobación normativa de los resultados.

## 13. Control de calidad de una entrega LiDAR (`qc_delivery`)

`qc_delivery` revisa una entrega tal como llega del proveedor (uno o varios LAS/LAZ, o una carpeta) y responde a una pregunta: **¿cumple lo que dice el contrato?** Los archivos entregados no se modifican. La nube se lee por bloques, así que una entrega mayor que la RAM no se carga entera.

**Sin umbrales normativos.** La herramienta no trae valores por defecto de ninguna norma: los requisitos los pone el contrato, en `spec`. Sin `spec`, solo mide («sin especificación: solo mediciones»).

### Qué se mide

- **Inventario por archivo** (`*_qc_archivos.csv`):
  - versión LAS, formato de punto, CRS, puntos de cabecera y leídos, extensión de cabecera y real, escalas, tipo de tiempo GPS y bits de GPS ajustado y WKT;
  - clases, retornos máximos y franjas distintas (`PointSourceId`);
  - puntos `withheld`, `synthetic` y `overlap`.
- **Validez por archivo:**
  - puntos con `return_number` mayor que `number_of_returns`, o con alguno de los dos en 0;
  - clase 0 y `PointSourceId` 0;
  - puntos fuera de la extensión de la cabecera, y si los puntos por retorno de la cabecera coinciden con los contados;
  - duplicados de posición (mismo X, Y, Z) y de posición y tiempo.
- **Defectos que se informan sin detener la entrega:** cabecera que no coincide con los puntos, archivo sin CRS, ilegible o truncado. De un archivo truncado se usan los puntos legibles y se dice cuántos: en un LAS, los registros completos; en un LAZ, los bloques que se pueden descomprimir en secuencia hasta el primer fallo.
- **Densidad**, por celda de `density_cell_m` (10 m por defecto), en tres lecturas que se informan siempre:
  - **primeros retornos:** `return_number == 1`, sin `withheld`, sin solape (bit `overlap` o `overlap_classes`, por defecto [12]) y sin ruido (`noise_classes`, por defecto [7, 18]);
  - **suelo:** puntos de clase 2, sin `withheld` ni solape;
  - **todos:** todos los puntos.

  Se informan también la media de primeros retornos sin excluir nada y los percentiles P05, P50 y P95. El solape infla la densidad si no se excluye: en una tesela de 1 km² con dos franjas, la media de primeros retornos pasa de 5,58 a 8,27 pts/m².
- **Huecos:** componentes conexas (8 vecinos) de celdas del área sin ningún primer retorno que no sea `withheld` ni ruido.
  - **El solape sí cuenta** (bit `overlap` o `overlap_classes`): son medidas reales de la otra franja, y una zona que una franja no cubre y la otra sí no es un hueco. Solo la densidad excluye el solape, para no inflarla.
  - La celda es `void_cell_m`; por defecto, max(1 m, 2/√densidad media), redondeado hacia arriba a múltiplos de 0,5 m.
  - **El área** es el `aoi` del contrato (celdas con el centro dentro). Sin `aoi`, es la huella con datos con sus agujeros interiores rellenos: solo cuentan los huecos rodeados de datos, y lo que conecta con el borde de la huella no se puede evaluar. El resultado lo dice, y la cobertura se rotula como relativa a esa huella.
  - **`void_exclusions`:** polígonos (agua, zonas pactadas) que no cuentan como hueco; se declaran su número y su área.
- **Desajuste entre franjas**, en celdas de `swath_cell_m` (2 m) con exactamente dos franjas:
  - un plano por mínimos cuadrados por franja, con retornos únicos (`number_of_returns == 1`), sin ruido ni `withheld`, `overlap_classes` incluidas y al menos 4 puntos por franja, evaluado en el centro de la celda;
  - **d = franja de `PointSourceId` menor − mayor**;
  - **solo en celdas lisas:** la mayor pendiente de los dos planos menor que `swath_max_slope_pct` (10 %) y la mayor desviación típica de sus residuos menor que `swath_max_roughness_m` (0,05 m). Sin ese filtro, la vegetación produce desajustes falsos de metros;
  - por par de franjas: media, RMSD, P95 de |d| y la tendencia (un plano de d, en m por cada 100 m, con su componente transversal al vuelo);
  - con una sola franja, o sin celdas lisas, **«no evaluable»**, nunca «cumple».
- **ANPS y regularidad por franja:** primeros retornos sin ruido ni `withheld`, en el 95 % central de la coordenada transversal. ANPD = puntos / área ocupada en celdas de 1 m; ANPS = 1/√ANPD. La regularidad es el % de celdas de 2 × ANPS con al menos un punto; una banda vacía a lo largo de la franja cuenta.
  - **Eje de vuelo:** se estima del ajuste lineal de x e y contra el tiempo GPS, y el resultado da su azimut (`azimut_vuelo_deg`, grados desde el norte en el sentido del vuelo).
  - **La estimación puede sesgarse en teselas recortadas:** si la tesela corta la franja en diagonal, el tiempo no recorre la franja de forma uniforme. En una tesela de prueba, una franja cuyo borde corre a unos 5° del norte salió a 16°. El resultado lo avisa.
  - Con `flight_azimuth_deg` = {PointSourceId: grados} se fija el eje de las franjas que se conocen (del plan de vuelo); el resultado dice de dónde sale cada eje. Se usa también en la componente transversal de la tendencia entre franjas.
- **Retornos por pulso:** grupos (franja, tiempo GPS): pulsos, completos, con retornos que faltan, repetidos o con `number_of_returns` distinto. **Es un indicador, nunca un veredicto:** el filtrado del proveedor y los sensores multihaz lo alteran, y una entrega válida puede tener muchos incompletos.

### Cómo se escribe la `spec`

Todas las claves son opcionales; una clave desconocida es un error que nombra las válidas.

| Clave | Requisito |
|---|---|
| `min_density_pts_m2` + `density_basis` | Densidad mínima. **La base es obligatoria:** `primeros_retornos`, `suelo` o `todos`. La misma nube puede cumplir en una lectura y no en otra |
| `min_density_pass_pct` | % de celdas que deben cumplir la densidad mínima; sin él, se evalúa la media |
| `max_void_area_m2` | Área máxima del mayor hueco. Sin `aoi`, nunca da CUMPLE: el exterior no se pudo medir |
| `max_swath_rmsd_m`, `max_swath_abs_mean_m` | RMSD y \|media\| máximos del desajuste entre franjas |
| `min_regularity_pct` | Regularidad mínima de cada franja |
| `required_classes`, `allowed_classes` | Clases que deben estar; clases permitidas |
| `required_crs`, `min_las_version`, `required_point_formats` | CRS, versión LAS mínima y formatos de punto |

Ejemplo: `{"min_density_pts_m2": 5, "density_basis": "primeros_retornos", "min_density_pass_pct": 90, "max_swath_rmsd_m": 0.05, "required_crs": "EPSG:9377"}`.

**Veredicto.** Cada requisito da **CUMPLE**, **NO CUMPLE** o **NO EVALUABLE**, con el valor medido, el exigido y el motivo. El valor igual al exigido cumple. El global es NO CUMPLE si alguno no cumple; NO EVALUABLE si ninguno falla y alguno no se pudo evaluar; CUMPLE solo si todos cumplen. **Lo no evaluable nunca cuenta como cumplido.** Con un archivo truncado o ilegible, lo medido sobre puntos que cumpliría pasa a NO EVALUABLE (el motivo nombra el archivo), lo que falla sigue fallando, y lo que sale de la cabecera se evalúa normalmente.

**CRS.** CRS distintos entre archivos, o geográficos, son un error. Si ningún archivo declara CRS, también, salvo `allow_unknown_crs`. Un archivo sin CRS junto a otros que lo declaran es un defecto, y la entrega sigue solo si queda cerca de ellos; lejos, es un error, porque puede estar en otro sistema.

**Salidas** en `topo_out`: `*_qc.json` (todo, con el inventario completo), `*_qc.txt` (resumen legible), `*_qc_archivos.csv`, `*_qc_densidad.tif`, `*_qc_huecos.gpkg` y `*_qc_franjas.tif` (d en las celdas lisas), con el CRS de la entrega. `make_report` incluye el control con sus veredictos y avisos.

**Lo que no hace:** validación cruzada del MDT (eso es `cross_validate_dtm`, sección 14); exactitud absoluta (`check_accuracy`); exactitud de la clasificación; ajuste o corrección de franjas; desajuste horizontal entre franjas; precisión en superficies lisas elegidas; umbrales normativos.

## 14. Validación cruzada del MDT por bloques (`cross_validate_dtm`)

`*_confianza.tif` dice a qué distancia del suelo medido está cada celda del MDT, pero no cuánto error cabe esperar ahí. `cross_validate_dtm` lo mide con los datos de la propia entrega:
- retiene una parte de los puntos de suelo;
- rehace el MDT con los que quedan;
- compara ese MDT con cada punto retenido.

Así el informe puede decir, por ejemplo: «el 2 % del área está a más de 5 m del suelo, y ahí el error de predicción medido es de 45 a 48 cm».

**Qué es y qué no es.** Es el **error de predicción del MDT frente a puntos de suelo retenidos: incluye el ruido de los propios puntos; no es exactitud absoluta**. La exactitud absoluta se mide con `check_accuracy` y puntos de control. Un sesgo común a todos los puntos, como un error de datum o un desplazamiento del vuelo, no se ve aquí. **No hay veredicto ni umbral.**

### Qué se calcula

- **Entrada**, como en `qc_delivery`: un archivo, varios adyacentes o una carpeta (`paths`), y un `aoi` opcional (WKT o archivo). Se usan los puntos de clase 2 que no son `withheld` (dentro del `aoi`), leídos por bloques.
  - Si hay suelo `withheld`, se excluye y se avisa. `create_surface` sí lo triangula, así que en ese caso este MDT no es el suyo al bit.
- **La misma cadena que el producto:** `tin_points`, `filters.delaunay` y `filters.faceraster` en la rejilla anclada de `resolution` (0,5 m), con la huella de los datos. Es lo que entrega `create_surface(kind="dtm", method="tin", fill_gaps=False, gap_control=False)`: sin retener nada, el MDT es idéntico al bit.
  - **La huella se calcula siempre con la entrega completa.** Retener puntos simula un vacío de suelo dentro de la entrega, no un borde nuevo.
  - La predicción en cada punto es la bilineal de `check_accuracy`. Si a uno de los cuatro centros de celda vecinos le falta dato (en el borde del MDT), se toma la celda más cercana, igual que allí.
  - **No se aplican el control de huecos ni las líneas de quiebre.** `tin_max_edge_m` funciona como en `create_surface`. Solo `method="tin"`: otro método, o `breaklines`, es un error.
- **Retención:**
  - **al azar**, siempre, como referencia, rotulada **«optimista: casi no mide lejos de los datos»**. En una tesela PNOA, el 94 % de los puntos retenidos al azar queda a menos de 0,5 m del suelo conservado.
  - **por bloques** cuadrados de lado B (`block_sizes_m`, por defecto [5, 10, 20, 40]). Cada B debe ser múltiplo de la resolución, y los bloques se anclan a múltiplos de B: el bloque (i, j) = (floor(X/B), floor(Y/B)), con X e Y leídas del archivo, cae en la rejilla anclada del MDT.
  - Cada punto (al azar) o cada bloque se retiene con probabilidad `holdout_fraction` (0,10; 0 < f ≤ 0,5), con todos sus puntos de suelo.
  - Se hacen `repeats` repeticiones (3). La elección es un hash de (bloque o punto, `seed`, repetición, B): con la misma `seed` el JSON es idéntico al byte, sea cual sea la extensión leída; con otra, cambia.
- **e = MDT − punto:** positivo cuando el MDT queda por encima. **d** es la distancia horizontal de cada punto retenido al punto de suelo **conservado** más cercano, no a todos.
- **Puntos sin predicción:** los que caen fuera de la triangulación, en un triángulo excluido por `tin_max_edge_m` o en una celda sin dato. Se cuentan aparte, nunca se descartan en silencio: retenidos = con predicción + sin predicción.
  - La rejilla anclada cubre [mínimo, máximo) en X; los puntos justo en el máximo de X o en el mínimo de Y quedan fuera del ráster, como en `create_surface`, y salen sin predicción.

### Resultado

Por configuración (azar y cada B):
- retenidos, con predicción, sin predicción y bloques retenidos;
- RMSE, sesgo, mediana y P95 de |e|, todo con los puntos de las repeticiones juntos;
- P50 y máximo de d;
- el RMSE y el sesgo de cada repetición, con su mínimo, su máximo y el CV del RMSE (desviación típica muestral / media);
- la lista de bloques retenidos (i, j) de cada repetición, solo en el JSON, para que cualquiera pueda rehacer la máscara con su propia cadena.

**Tabla por distancia** (JSON y `*_xval_tabla.csv`): intervalos fijos [0, 0,5, 1, 2, 3, 5, 7,5, 10, 15, 20, 30, ∞) m. Para cada uno: n con predicción, sin predicción, y RMSE y sesgo **solo con n ≥ 30**. Con menos, «insuficiente», no una cifra.

**Área del MDT por distancia:** con todos los puntos de suelo, la fracción del área (el `aoi`, o la huella sin él) con MDT en cada intervalo. Es la misma magnitud que la banda 1 de `*_confianza.tif`: la distancia de cada celda a la celda con suelo más cercana, medida **de centro de celda a centro de celda**.
- Por eso toma valores discretos: 0, res, res·√2, 2·res…
- Un valor justo en un límite cae en el intervalo superior. A 0,5 m, las celdas vecinas de una celda con suelo están a 0,5 m y caen en [0,5, 1), no en [0, 0,5). En la tesela PNOA completa: 46,4 % del área en 0–0,5 m (celdas con suelo) y 46,4 % en 0,5–1 m.

**Cómo leerlo junto a `*_confianza.tif`.** La banda 1 de la confianza dice dónde está cada celda en la tabla de distancias. El área por distancia dice cuánto pesa cada intervalo, y la tabla dice cuánto se equivoca el MDT en ese intervalo.

Las dos distancias no son exactamente la misma:
- la d de la tabla de error es de punto a punto y continua;
- la del área va de centro de celda a centro de celda, en saltos.

Pueden diferir hasta res·√2/2 (0,35 m a 0,5 m), así que en los primeros intervalos (0–0,5 y 0,5–1 m) el área y el error se emparejan solo de forma aproximada. Desde 2–3 m, la diferencia es pequeña frente al ancho del intervalo. **No existe un modelo universal de error por distancia:** a la misma distancia, el error depende del tamaño del vacío. En PNOA, de 3 a 5 m el RMSE va de 26,8 cm con bloques de 10 m a 44,9 cm con bloques de 40 m. Por eso la tabla se lee por tamaño de bloque, y se cita el B que se parece a los vacíos reales: los de `*_huecos.gpkg` o los de `analyze_gaps`.

### Estabilidad entre repeticiones

Con bloques grandes en áreas pequeñas hay pocos bloques por repetición, y la cifra varía mucho de un sorteo a otro. En una ventana de 600 × 600 m de PNOA, con bloques de 40 m y 16 sorteos, el RMSE fue de 50 a 134 cm, con un CV del 32 % y un sesgo de −30 a +20 cm. Una sola repetición no basta para citarlo.

La herramienta avisa **«estimación inestable»** si alguna repetición retiene menos de 30 bloques o si la razón máx./mín. del RMSE entre repeticiones supera 1,5. **Los dos umbrales son una elección de la dirección técnica, no una norma**, y el JSON los declara. Con el aviso, conviene:
- subir `repeats`, o usar un área mayor, antes de citar la cifra;
- preferir la mediana y el P95 de |e|, más estables que el RMSE.

### Ejemplo medido (PNOA, tesela de 1 km², calibración)

Valores por defecto. La ventana se pidió con `aoi`. Las cifras son informativas, no un criterio de aprobación.

| Configuración | Ventana 600 × 600 m: RMSE (repeticiones) | Tesela completa: RMSE (repeticiones) |
|---|---|---|
| Azar (optimista) | 6,35 cm (6,18–6,64) | 7,32 cm (6,97–7,66) |
| Bloques de 5 m | 14,81 cm (12,41–17,45) | 16,15 cm (15,54–17,08) |
| Bloques de 10 m | 18,74 cm (18,45–19,09) | 23,13 cm (21,65–25,27) |
| Bloques de 20 m | 38,99 cm (37,40–41,83) | 43,13 cm (42,86–43,44) |
| Bloques de 40 m | 89,26 cm (63,19–123,65), **estimación inestable** | 87,56 cm (74,99–102,09) |

La tesela completa (2,6 millones de puntos de suelo) tardó 82 s, con 1,3 GB de memoria pico.

**Salidas** en `topo_out`:
- `*_xval.json`: todo, con la declaración de resolución, bloques, fracción, semilla, repeticiones y rótulos, y las listas de bloques;
- `*_xval_tabla.csv`: configuración × intervalo, con la fracción del área;
- `*_xval_rmse.png`: RMSE frente a distancia, con una curva por B y la de azar punteada.

`make_report` incluye un resumen por configuración.

**Lo que no hace:**
- otros métodos (IDW, media, mínimo) ni líneas de quiebre;
- la política de enmascarado de huecos;
- un ráster de «error esperado» por celda: la distancia sola no lo sostiene;
- un veredicto contra un umbral de contrato;
- la exactitud absoluta o la horizontal;
- MDS y CHM.

## 15. Volumen de un acopio con la base tomada del perímetro (`compute_volume`, `base_perimeter`)

`compute_volume` necesita una referencia por debajo del material. En un acopio (material de cantera, tierra, carbón) casi nunca hay levantamiento del suelo previo. Lo habitual es dibujar el pie del acopio y suponer que el suelo bajo el material se apoya en ese perímetro. `base_perimeter` construye esa base, la declara y da indicadores de cuánto fiarse de ella.

**La base bajo el acopio es una hipótesis, no una medida.** Su error no entra en la incertidumbre: se indica con la rugosidad del perímetro, y el resultado siempre lo rotula así.

### Cómo se construye

- `polygon_wkt` es el pie del acopio: un `POLYGON` sin agujeros, un acopio por llamada. `base_perimeter` excluye `base_elevation` y `base_surface`; MultiPolygon, agujeros o falta de `polygon_wkt` son un error con el motivo.
- El perímetro se densifica cada `perimeter_step_m` (por defecto, la celda), conservando los vértices del polígono.
- La cota de cada muestra es la bilineal de `check_accuracy` sobre la superficie. **Una muestra sin dato o fuera del ráster es un error que dice cuántas y dónde; nunca se descarta.**
- Dos modelos, sobre las mismas muestras:
  - **`"tin"`:** triangulación restringida del perímetro densificado, con todos los triángulos dentro del polígono, también si es cóncavo.
  - **`"plano"`:** plano por mínimos cuadrados.
- **Celdas del borde:** el volumen usa las fracciones de celda de H50 y la cobertura de H18. A las celdas con el centro fuera del polígono pero con parte dentro:
  - con `"plano"`, se les da el plano;
  - con `"tin"`, la cota del perímetro en su punto más cercano.

**TIN restringido o convexo.** Con el paso por defecto, en polígonos razonables, el triangulado restringido y un Delaunay convexo de las mismas muestras coinciden dentro del polígono: el perímetro densificado a la celda ya es conforme. En una L cóncava, ningún triángulo convexo la cruza, ni con un paso de 25 m. La restricción importa con pasos gruesos o brazos estrechos. En un peine de brazos de 1 m con `perimeter_step_m = 4`, un Delaunay convexo pone triángulos a través de las ranuras y cambia la base.

### Cómo dibujar el pie

**Con margen fuera del material, sobre suelo.** Si el perímetro va por el flanco, la bilineal recoge material y la base queda alta.

Ensayo de la DT con un cono de R = 10 m y h = 7 m sobre un plano inclinado (3 % y −1 %), V = 733,04 m³; error del volumen por modelo (P = plano, T = TIN, L = membrana):

| Perímetro | P | T | L | Caída media hacia fuera (m/m) |
|---|---|---|---|---|
| Círculo R = 12 m, fuera del pie | 0,000 % | 0,000 % | 0,000 % | 0,000 |
| Círculo R = 10 m, justo en el pie | −2,57 % | −2,55 % | 0,00 % | 0,060 |
| Círculo R = 9 m, dentro del pie | −27,0 % | −27,0 % | −22,3 % | 0,640 |

Con el perímetro sobre suelo plano, las bases son exactas, también con un polígono cóncavo. **Un perímetro justo en el pie ya pierde un 2,6 %.**

### Indicadores (en `base_perimetro`)

- modelo, número de muestras y paso; cota mínima, media y máxima del perímetro;
- pendiente (%) y azimut (dirección de máxima pendiente descendente) del plano ajustado;
- **RMS del perímetro respecto a su plano:** cuánto se aparta el suelo del perímetro de un plano;
- **caída media hacia fuera,** ∮(z(p) − z(p + δ·n))/δ ds / longitud, con δ = 2 celdas y n la normal exterior, y la fracción del perímetro con caída > 0,3 m/m. **Es 0 en cualquier plano** (∮n ds = 0), y se dispara cuando el perímetro va por el flanco del acopio o por un terreno convexo.

**Avisos.** Los umbrales son una elección de la dirección técnica, no una norma:
- caída media hacia fuera > 0,25 m/m: el perímetro parece ir por el flanco o por un terreno convexo; la base queda alta y el volumen bajo;
- relleno > 1 % del corte: hay material por debajo de la base; revisa el perímetro;
- siempre, el rótulo de que la base es una hipótesis.

### Cuánto se equivoca la base: la tabla de PNOA

En terreno natural sin acopio, el volumen verdadero es 0 y lo medido es el error de la base. La DT lo midió en una tesela PNOA (1 km², calibración) con 120 a 150 círculos al azar por radio, como espesor equivalente V/A:

| Radio | Plano: RMS (P95 de \|t\|) | TIN: RMS (P95) | Membrana: RMS (P95) |
|---|---|---|---|
| 10 m | 23,7 cm (44,1) | 26,2 cm (51,9) | 25,1 cm (46,4) |
| 20 m | 51,1 cm (106,3) | 48,7 cm (98,2) | 52,8 cm (108,8) |
| 40 m | 143,1 cm (309,9) | 157,1 cm (314,0) | 145,3 cm (314,3) |

- **Ningún modelo domina.** En terreno accidentado, la base desde el perímetro se equivoca decímetros. En un patio preparado y plano, el error baja mucho.
- **El RMS del perímetro es el mejor indicador** (ρ de Spearman 0,56–0,61 con el error, radios de 10 y 20 m). El error típico es del orden de la mitad de ese RMS: |t|/RMS tiene P50 = 0,5 y P95 = 1,1. La caída media hacia fuera también indica (ρ = 0,51–0,53); en el terreno natural de PNOA llega a P95 0,16–0,24 m/m y a un máximo de 0,34.
- Una vaguada sin acopio (z = 100 + 0,002·(x − 50)², círculo de 15 m) da −79,57 m³ con el plano, frente a la solución cerrada −c·π·r⁴/4 = −79,52 m³: la base plana corta la curvatura.
- **La diferencia entre los dos modelos no es una incertidumbre** (ρ = 0,13–0,21 con el error). No la uses como tal.

### Incertidumbre

La base sale de la misma superficie, así que **un sesgo común se cancela**: la parte sistemática no se suma, y el resultado lo declara.
- Parte aleatoria de la superficie, como en la sección 11.
- Parte de la base: u_base = A·σ_r, aleatoria en el perímetro y correlacionada en toda la base (cota conservadora).
- Las dos se combinan en cuadratura, sin correlación entre ellas, lo que también es conservador.
- Con `sigma_z_m` (σ total sin separar), σ se trata como aleatoria. Sin σ, «sin incertidumbre». `sigma_z_base_m` y `accuracy_json_base` no se admiten.
- Las celdas con diferencia casi nula (en una base plana, ±10⁻¹⁴ por redondeo) caen al corte o al relleno según el signo del ruido: la u del neto es la estable, como en la sección 11.
- **No se da la zona ambigua** de la sección 11 (|d| < 1,96·σ_celda). La base no tiene una σ propia en cada celda: sale de las mismas muestras del perímetro, y su error es común a toda la base, no independiente celda a celda. Un umbral por celda con σ_celda² = σ²_superficie + σ²_base no tendría lectura.

**Salidas** en `topo_out`:
- `*_base_perimetro.tif`: la base, en la rejilla de la superficie, solo en las celdas con fracción > 0;
- `*_perimetro.gpkg`: las muestras 3D (x, y, z, orden) y, con `"plano"`, el residuo de cada una.

Se registran en `jobs.jsonl`, y `make_report` resume la base y sus indicadores.

**Lo que no hace:**
- varias pilas por llamada ni polígonos con agujeros;
- detección automática del pie;
- bases curvas (membrana u otras): la tabla de PNOA no muestra ventaja;
- densidad del material ni toneladas;
- comparación entre épocas de un mismo acopio.

## 16. Registro entre épocas sobre zonas estables (`register_surfaces`)

Dos levantamientos de una misma zona hechos en fechas distintas nunca coinciden del todo: puede haber otro vuelo, otra georreferenciación u otra época del marco. Sin registro, `compare_surfaces` atribuye ese desajuste al cambio del terreno. `register_surfaces` alinea la época nueva con la antigua usando solo las **zonas estables que declara el usuario**. Mide el error que queda, y ese error se usa como umbral de detección.

**Probado en dos pares reales de dron LiDAR, sin zonas estables duras.** En el par con control GNSS en las dos fechas, el Δz del registro difirió 3–4 cm del control porque las zonas tenían vegetación. El resto de lo medido aquí es sintético. En la tesela PNOA de calibración, la segunda franja va en la clase 12, y solo 3557 celdas tienen suelo de las dos. Falta validarlo con zonas duras (losas, vías asfaltadas, roca) y con control en las dos fechas.

### Modelo

La época nueva se desplaza t = (Δx, Δy) y se baja Δz. En las celdas estables (centros de la rejilla de la antigua) se minimiza

r(x) = nueva(x + t) − Δz − antigua(x)

- **`model="traslacion"`** (por defecto) ajusta (Δx, Δy, Δz) por Gauss-Newton.
  - En cada iteración, la nueva se remuestrea con la bilineal en x + t y se resuelve −∇antigua·δt + δΔz = r por mínimos cuadrados.
  - ∇antigua se calcula por diferencias centrales.
  - Los pesos son de Huber (k = 1,5, escala MAD): un cambio dentro de las zonas estables apenas mueve el registro.
  - Converge cuando |δ| < 10⁻⁴ m; si no lo hace en `max_iter` (300 por defecto), es un error. Con ruido y celdas finas converge lento: entre 90 y 269 iteraciones en casos válidos a 0,1 m (hecho 1 de H69 paso 2).
  - **Si no converge, no subas `max_iter`:** suele indicar que las zonas estables no fijan el desplazamiento horizontal o que dentro de ellas hay cambios. Revisa las zonas o usa `"vertical"`.
- **`model="vertical"`** ajusta solo Δz, como la mediana de r. **No basta si hubo desplazamiento horizontal en terreno inclinado:** Δz queda sesgado. En el ensayo de la DT salió 0,19–0,26 m frente a 0,15 m, y el resultado siempre lo avisa.
- Las rejillas pueden ser distintas: la nueva se muestrea por coordenadas. Mismo CRS.

### Cómo elegir las zonas estables

`stable_zones` es obligatorio: polígonos en WKT o en un archivo (GPKG, SHP, GeoJSON), en el CRS de las superficies. Sin zonas estables no se alinea.
- **Nada que cambie:** vías, roca, losas, bases de edificios. Sin vegetación, acopios ni obra.
- **Variedad de pendientes:** taludes, cunetas, bordes y escalones en varias orientaciones.
- **Alejadas del cambio** y repartidas por la zona.

**Observabilidad.** En una zona casi plana, el desplazamiento horizontal se confunde con Δz, **y el residuo no lo delata**. Ensayo de la DT con una zona de 30 × 30 m: plano del 3 % más un relieve de desviación s, ruido de 1 cm.

| s | λ_min | Error horizontal | MAD del residuo |
|---|---|---|---|
| 0 a 2 cm | 0,9–1,6·10⁻⁵ | 31 a 100 cm | 1,1–1,2 cm |
| 10 cm | 0,9–1,7·10⁻⁴ | 0,4 a 5,2 cm | 1,1–1,2 cm |
| 20 cm | 3,2–6,4·10⁻⁴ | 0,3 a 1,4 cm | 1,1–1,2 cm |
| 50 cm | 2–4·10⁻³ | 0,2 a 0,5 cm | 1,1–1,2 cm |

El indicador es λ_min, el menor valor propio de la covarianza centrada del gradiente de la antigua (suavizada con una gaussiana de σ_s = máx(0,5 m, 1 celda), que se declara en `suavizado_m`) en las celdas estables. Con `"traslacion"` y λ_min < 3·10⁻⁴, la herramienta da un error: hay que añadir zonas con relieve o pasar a `"vertical"`. Nunca cambia de modelo en silencio. **El umbral es una elección de la dirección técnica**: con λ_min ≥ 3·10⁻⁴, el error horizontal fue ≤ 1,4 cm.

**Suavizado en metros (H69 paso 2).** Con σ_s = 1 celda fija, en celdas finas el ruido contaba como relieve y un plano pasaba el control. Zona de 40 × 40 m, plano del 3 % con ruido iid σ:

| Celda | Caso | σ | λ_min con 1 celda | λ_min con máx(0,5 m, 1 celda) | Error horizontal (300 it.) |
|---|---|---|---|---|---|
| 0,1 m | plano | 1,5 cm | 5,6·10⁻⁴, pasaba | 1,3·10⁻⁶, error | no converge |
| 0,25 m | plano | 3 cm | 3,6·10⁻⁴, pasaba | 3,2·10⁻⁵, error | 76 cm |
| 0,1 m | relieve de 20 cm | 3 cm | 3,1·10⁻³ | 8,6·10⁻⁴, pasa | 0,34 cm |

- Con el suavizado en metros, λ mide el relieve y no el ruido: a 0,1 m vuelve al valor sin ruido.
- Donde el control deja pasar, el error horizontal fue ≤ 3,9 cm.
- Con celdas ≥ 0,5 m, σ_s = 1 celda: el resultado es el mismo, al bit.

### Resultado y nivel de detección

- Δ, iteraciones, λ_min con su umbral, y las celdas y el área estables.
- Residuo en lo estable: mediana, σ_MAD (1,4826·MAD), RMS, P95 de |r|, y fracciones con |r| > 3·σ_MAD y > 6·σ_MAD.
- **Estabilidad** (bloque `estabilidad`, H69 paso 2), con la σ de las dos superficies o de ninguna:
  - las fuentes son las de `compare_surfaces`: `sigma_z_new_m` y `sigma_z_old_m`, o `accuracy_json_new` y `accuracy_json_old` (bloque `accuracy_cover`, NVA por defecto), de los que se usa la σ aleatoria;
  - σ_esperado = √(σ²_nueva + σ²_antigua), y **aviso si σ_MAD > 2·σ_esperado** (umbral de la DT): «las zonas estables no parecen estables (o las σ declaradas son optimistas): el registro puede estar sesgado»;
  - par real de dron con 2 cm de exactitud en cada fecha (esperado 2,8 cm): razón 2,8 con discos en el GNSS y 9 con toda la zona; con ruido gaussiano, 0,82;
  - ensayo sintético con +15 cm en el 40 % de las celdas estables, en manchas: razón 3,8, con el horizontal sesgado 52 cm; el aviso de 6·σ_MAD no salta;
  - sin σ, «sin comprobación de estabilidad» y se informa σ_MAD. Con las dos σ declaradas a 0, cualquier σ_MAD > 0 da el aviso.
- **`lod95_estable_m` = P95 de |r| en las celdas estables:** el nivel de detección medido para la diferencia tras el registro. Es el cuantil empírico, no supone ninguna distribución: el 5 % de lo estable queda por encima por definición.
- **`lod95_normal_m` = 1,96·σ_MAD** y **`razon_p95_normal`** se informan al lado. Si el residuo fuera gaussiano coincidirían; con ruido gaussiano de 1 cm salen 2,282 y 2,276 cm.
  - **En terreno real las colas son pesadas:** las triangulaciones de las dos épocas difieren en los quiebres. Por eso el P95 es mayor que 1,96·σ_MAD; en PNOA la razón es de 1,65 a 1,90 (hecho 5). 1,96·σ_MAD marcaría como cambio entre el 15 y el 17 % de lo estable: no es un nivel del 95 %.
  - **Un cambio extendido en todas las zonas estables no lo ve el aviso de contaminación** (lo vigila el de estabilidad, con las σ declaradas). El aviso de contaminación detecta un cambio local dentro de lo estable; si todo cambia (por ejemplo, vegetación que crece en todas las zonas), σ_MAD crece y nada destaca. El síntoma es un σ_MAD grande frente a la exactitud del MDT: en un par real de dron, con toda la zona tomada como estable, σ_MAD fue de 25 cm frente a una exactitud de 2 cm, y el Δz quedó 30 cm alto.
  - **El P95 se infla si las zonas estables cambiaron.** Lo vigila un aviso: si más del 3 % de las celdas estables tiene |r| > 6·σ_MAD (umbral de la DT; sin cambio, entre 0,75 y 1,31 % en PNOA), parte de las zonas estables cambió o no es estable, y el LoD queda inflado.
  - **La escala del residuo es robusta (MAD), no el RMS:** en el ensayo de la DT, un acopio dentro de las zonas estables apenas movió el registro (0,7010, −0,3982, 0,1505), pero subió el RMS a 14,6 cm con un MAD de 0,86 cm.
  - **Es menor que 1,96·√2·σ** porque la bilineal de la nueva promedia cuatro celdas y suaviza su ruido. Con ruido iid de σ en cada época, el residuo tiene σ·√(1 + w), con w = ((1 − fx)² + fx²)·((1 − fy)² + fy²) y fx, fy la parte fraccionaria del desplazamiento en celdas.
  - Ensayo de la DT con σ = 1 cm: LoD95 empírico 2,275 cm; la fórmula con w da 2,280 cm, y la ingenua 2,772 cm.

**Hecho 5, colas pesadas (DT, PNOA realista: la nueva es el TIN de los puntos desplazados, sin ningún cambio en las zonas estables).**

| Zonas estables | σ_MAD | 1,96·σ_MAD | P95 de \|r\| | Celdas sobre 1,96·σ_MAD | > 3σ | > 6σ |
|---|---|---|---|---|---|---|
| 4 cuadrados de 30 m | 0,795 cm | 1,558 cm | 2,568 cm | 14,7 % | 6,0 % | 0,75 % |
| Todo menos el cambio | 0,840 cm | 1,646 cm | 3,125 cm | 17,1 % | 8,1 % | 1,31 % |
| Analítico con ruido gaussiano | 1,161 cm | 2,276 cm | 2,282 cm | 5,1 % | 0,3 % | — |

**Ensayo de la DT (PNOA, ventana de 600 × 600 m, épocas sintéticas con un acopio de 3 m).** Error del volumen del acopio con 4 cuadrados estables de 30 m:

| Registro | Error del volumen | RMS de la DoD en lo estable |
|---|---|---|
| Sin registro | +31,1 % | 30,8 cm |
| Solo vertical | −0,96 % | 20,7 cm |
| Traslación | −0,04 % | 1,98 cm |

**Coste:** en la tesela completa de 1 km² a 0,5 m (4·10⁶ celdas, casi todas estables), unos 11 s y 1,5 GB.

**Memoria (H69 paso 2).** Antes de leer, la herramienta estima 350 B por celda de la antigua + 8 B por celda de la nueva, más el margen común de 1 GiB, y lo compara con la memoria disponible (la misma función que las demás herramientas). Si no cabe, error: agrega el MDT a 0,5 m o recórtalo a las zonas estables y al área de interés. `allow_large=True` salta la comprobación.
- Pico medido sobre la base del proceso, en B/celda: 185–207 con zonas pequeñas; con todo el ráster estable, 258–279 en vertical y 291–317 en traslación.
- 350 cubre el máximo con un 10 % de holgura, sin contar con el margen (Enmienda 1 de H69 paso 2).
- Un MDT de dron de 0,1 m (50–100·10⁶ celdas) pediría de 18 a 36 GB: agrégalo a 0,5 m, que el registro no gana con celdas más finas.

### Comparar después del registro

`compare_surfaces(surface_new=<*_alineada.tif>, surface_old=<antigua>, threshold="lod95_estable", registration_json=<*_registro.json>)`.
- **La nueva tiene que ser la alineada de ese registro y la antigua, la suya**: se comprueba por sha256 y, si no, es un error.
- El umbral es `lod95_estable_m`, y el resultado incluye el registro.
- Con las σ de la sección 11, `lod95_m` se informa al lado.
- Sin `registration_json`, `compare_surfaces` no cambia.

**Salidas** en `topo_out`:
- `*_alineada.tif`: nueva(x + t) − Δz en la rejilla de la antigua, sin dato donde falte un vecino de la bilineal;
- `*_residuo_estable.tif`: r en las celdas estables;
- `*_registro.json`: el resultado, con la huella sha256 de las tres superficies.

**Lo que no hace:**
- rotación, escala ni inclinación (solo traslación 3D);
- registro de nubes de puntos (ICP) ni M3C2;
- detección automática de zonas estables;
- un LoD por celda que dependa de la pendiente;
- una estimación de memoria según el modelo y la fracción de celdas estables (se usa la del peor caso medido);
- validación con zonas estables duras y control en las dos fechas.

## 17. Derivadas del MDT y clases de pendiente (`terrain_derivatives`)

Pendientes, orientaciones y sombreado son productos de uso diario: estudios de suelo, diseño, licencias y riesgo. `terrain_derivatives` los calcula sobre un MDT proyectado en metros. También da clases de pendiente con su área y el **suelo de ruido** de la pendiente: la pendiente aparente que producen solo los errores de cota.

**No hay clases de pendiente por defecto.** Los cortes los da el usuario, según su norma o su estudio.

### Algoritmo y convenciones

- **`gdal.DEMProcessing` con Horn, sin `computeEdges`.** Pendiente, orientación y sombreado salen idénticos al bit a los de `gdaldem` con esas opciones. El borde del ráster y las celdas con algún vecino sin dato quedan sin dato: en una rejilla de 200 × 200, 796 celdas de borde.
- **`gdal.DEMProcessing` calcula en float32, y el redondeo de las cotas crece con la cota.** Es un efecto del redondeo, no del algoritmo:
  - con cotas de ~130 m, ~0,002 % de pendiente (DT: Horn de GDAL frente a un Horn propio, dentro de 0,002 %);
  - en MDT de alta montaña (por ejemplo, entre 2600 y 4000 m), el redondeo de float32 es de ~10⁻⁴ m. Los mismos planos a cota 1500, con el MDT en float32, dan hasta 0,025 % de pendiente y 0,76° de orientación en el plano del 2 %;
  - en planos más empinados la orientación se ve menos afectada: 0,07° al 15 % y 0,02° al 60 %;
  - queda muy por debajo del suelo de ruido de cualquier levantamiento real (sección siguiente). Donde importa es en la orientación de terrenos casi llanos, que el umbral de llano ya deja indefinida si se da σ.
- **Pendiente** en `slope_units` = `"pct"` (por defecto) o `"deg"`.
- **Orientación** con la convención de `gdaldem`: el azimut de la máxima pendiente **descendente**, desde el norte, en sentido horario, en [0, 360). Un plano que sube hacia el este da 270°; uno que sube hacia el norte, 180°.
  - Donde la pendiente queda por debajo del umbral de llano, la orientación es **indefinida** (sin dato). El umbral es el P95 del suelo de ruido si hay σ, y 0 si no la hay.
- **Sombreado:** `gdaldem hillshade` con azimut 315° y altura 45° (`hillshade_azimuth`, `hillshade_altitude`). **Es un producto visual, sin valor métrico.**

### Suelo de ruido de la pendiente

Con ruido iid σ en las cotas, Horn da en cada componente del gradiente σ_g = √12/8·σ/res = 0,433·σ/res. Un terreno llano parece inclinado, con una pendiente media de σ_g·√(π/2) y un P95 de 2,448·σ_g (distribución de Rayleigh). Medido por la DT:

| σ | res | σ_g teórico | Llano: media medida (teórica) | Llano: P95 | Plano del 2 %: media |
|---|---|---|---|---|---|
| 1 cm | 0,5 m | 0,87 % | 1,09 % (1,09) | 2,13 % | 2,20 % |
| 3 cm | 0,5 m | 2,60 % | 3,26 % (3,26) | 6,38 % | 3,71 % |
| 3 cm | 1 m | 1,30 % | 1,63 % (1,63) | 3,19 % | 2,47 % |
| 5 cm | 0,5 m | 4,33 % | 5,44 % (5,43) | 10,63 % | 5,70 % |
| 5 cm | 2 m | 1,08 % | 1,36 % (1,36) | 2,66 % | 2,32 % |

**Con 3 cm de ruido y celdas de 0,5 m, un terreno llano sale con un 3,3 % de pendiente media y un P95 del 6,4 %, y un plano del 2 % sale al 3,7 %.** Una clase «llano < 3 %» no se distingue del ruido a esa resolución.
- σ sale de `sigma_z_m` o de la desviación típica del JSON de `check_accuracy` (`accuracy_json`).
- El resultado da σ_g, la media y el P95 en llano, en las unidades pedidas.
- Supone ruido iid; con ruido correlacionado, el suelo es menor, así que es una cota conservadora.
- **Aviso** si un corte de clase queda por debajo del P95: esas clases no se distinguen del ruido a esa resolución, y conviene usar `analysis_cell_m`.
- Sin σ, «suelo de ruido desconocido».

### Resolución de análisis

`analysis_cell_m` (múltiplo entero de la resolución) agrega antes el MDT por la **media** de bloques k×k.
- La rejilla queda alineada con la original.
- Un bloque sin todos sus valores (con huecos o fuera del ráster) queda sin dato.
- El suelo de ruido baja: σ/k sobre res·k, es decir, k² veces menos.

**El área de cada clase depende de la resolución**, y por eso la resolución se declara siempre. En la tesela PNOA de calibración (MDT de suelo, montaña):

| res | Mediana | P90 | < 3 % | 3–12 % | > 30 % | > 100 % |
|---|---|---|---|---|---|---|
| 0,5 m | 28,2 % | 54,3 % | 1,00 % | 12,2 % | 45,9 % | 0,78 % |
| 1 m | 27,8 % | 51,5 % | 0,94 % | 11,8 % | 44,7 % | 0,56 % |
| 2 m | 27,5 % | 48,9 % | 0,77 % | 10,7 % | 43,3 % | 0,39 % |
| 5 m | 27,2 % | 46,4 % | 0,55 % | 9,1 % | 41,5 % | 0,14 % |

La clase de más del 30 % baja 4,4 puntos de 0,5 a 5 m, y las colas se suavizan. La herramienta reproduce la fila de 0,5 m (mediana 28,22 %, P90 54,32 %), y en la tesela completa tarda unos 13 s con 0,6 GB.

### Clases de pendiente

- `slope_classes`: cortes crecientes, mayores que 0 y en las unidades pedidas. Los intervalos son [0, c₁), [c₁, c₂), …, [cₙ, ∞): cerrados abajo y abiertos arriba.
- **Ráster de clases** (uint8, 0 = sin dato).
- **Tabla** (en el resultado y en `*_clases_pendiente.csv`) con el área en m² y el porcentaje por clase, y el área sin dato aparte. Se calcula dentro de `polygon_wkt`, con las fracciones de celda de la sección 11 (H50), o, sin polígono, en la huella con dato (las celdas con cota y sus huecos interiores).
- **Polígonos de clase** en GPKG (`gdal.Polygonize`), con la clase, el intervalo y las unidades.

**Salidas** en `topo_out`, según lo pedido en `products`:
- `*_pendiente.tif` (float32), `*_orientacion.tif` y `*_sombreado.tif`;
- con clases, `*_clases_pendiente.tif`, `.gpkg` y `.csv`.

`make_report` resume la resolución de análisis, el suelo de ruido y la tabla de clases.

**Lo que no hace (paso 1):**
- cotas puntuales ni extremos (paso 2);
- hidrología (paso 3);
- curvatura, rugosidad ni TPI;
- clases normativas;
- algoritmos distintos de Horn.

## 18. Cotas puntuales y extremos (`spot_heights`)

El plano topográfico lleva cotas puntuales, en rejilla y en los puntos característicos (cumbres y fondos), y Civil 3D las importa como puntos. `spot_heights` las calcula sobre el MDT. **Ninguna cota se rotula donde el MDT es una interpolación lejos del suelo medido.** Hace falta `spacing_m` (rejilla), o `extreme_radius_m` con `extreme_min_relief_m` (extremos), o las dos cosas.

### Rejilla

- Puntos en (i·s, j·s): **múltiplos exactos de `spacing_m` en el CRS**, no del borde del polígono. Así, dos planos de la misma zona comparten la rejilla.
- Se toman los puntos estrictamente dentro de `polygon_wkt` (el contorno no cuenta) o, sin polígono, en las celdas con dato del MDT.
- La cota es la bilineal de `check_accuracy`.

### Confianza: qué cotas se excluyen

- La distancia al suelo medido d es la banda 1 de `*_confianza.tif`, en la celda del punto. Se toma de `confidence_raster` o, si no se da, del `*_confianza.tif` hermano que deja `create_surface`.
- Con d > `max_ground_dist_m` (2 m por defecto), el punto se excluye. Se cuenta y va a la capa `excluidas` del GPKG con su motivo, para revisarlo. También se excluyen los puntos sin cota o sin dato de confianza.
- **Por qué 2 m** (DT, tesela PNOA de calibración, suelo TIN):

  | Paso | Puntos | d P50 | d P99 | d máx. | Excluidos con d > 1 m | > 2 m | > 3 m |
  |---|---|---|---|---|---|---|---|
  | 10 m | 9801 | 0,31 m | 1,49 m | 3,69 m | 4,37 % | 0,22 % | 0,02 % |
  | 20 m | 2401 | 0,31 m | 1,49 m | 2,14 m | 4,16 % | 0,13 % | 0 % |

  Con un máximo de 2 m se quitan solo las cotas sobre vacíos claros. Ahí el error de predicción del MDT ya pasa de los 25–45 cm (sección 14).
- **Sin confianza no se excluye nada**, y el resultado avisa: sin `*_confianza.tif` no se sabe qué cotas están interpoladas.

### Cumbres y fondos

**Definición.** Una celda del MDT es **cumbre** si se cumplen las tres condiciones:
- es el **máximo estricto** dentro del disco de radio R (`extreme_radius_m`), con las celdas cuyo centro está a ≤ R;
- el disco entero está dentro del dato;
- supera en al menos Δh (`extreme_min_relief_m`) la **media del anillo** de radio R: las celdas con el centro a una distancia en (R − res, R], una celda de ancho.

El **fondo** se define al revés. Los extremos se filtran por la confianza igual que la rejilla.
- **Una meseta de techo plano no da cumbre** (no hay máximo estricto), ni un fondo plano da fondo.
- El GPKG guarda en `relieve_m` el Δh de cada extremo.

**Escala.** El número de extremos depende por completo de R y Δh, y **no hay valores por defecto**: los da el usuario según la escala de su plano. DT, tesela PNOA (montaña con bosque, 1 km²):

| R | Δh | Cumbres | Fondos |
|---|---|---|---|
| 5 m | 0,5 m | 340 | 17 |
| 10 m | 0,5 m | 79 | 5 |
| 10 m | 1,0 m | 56 | 2 |

**Ruido.** En un llano con ruido de σ = 3 cm y R = 5 m, Δh = 0,1 m (3,3σ) da 61 cumbres y 57 fondos falsos en 4 ha; Δh = 0,5 m (16,7σ) no da ninguno. Con `sigma_z_m` y Δh < 10·σ (umbral de la DT), el resultado avisa: Δh no separa los extremos del ruido.

**Cálculo.** Un máximo estricto del disco es también máximo del cuadrado inscrito en él. Ese filtro, separable y rápido, da los candidatos, y en cada candidato se comprueba la definición exacta sobre el disco. La tesela de 1 km² a 0,5 m, con rejilla de 10 m y extremos con R = 25 m, tarda unos 15 s con 0,5 GB.

### Salidas

En `topo_out`:
- `*_cotas.gpkg`:
  - capa `cotas`, PointZ con `z`, `tipo` (rejilla, cumbre o fondo), `d_suelo_m`, `etiqueta` y `relieve_m`;
  - capa `excluidas`, con su `motivo`.
- `*_cotas.csv` en **PNEZD** para Civil 3D, sin cabecera: número, **norte (y)**, **este (x)**, cota con 3 decimales y descripción (el tipo). **El norte va antes que el este**: el formato «PNEZD (delimitado por comas)» de Civil 3D lee así las columnas.
- `*_cotas.dxf` métrico, con la misma cabecera que el DXF de curvas para Civil 3D: un POINT con Z y un TEXT con la cota (`decimals`, `label_decimal_sep`, `label_height_m`). Las capas son `COTA_REJILLA`, `COTA_CUMBRE` y `COTA_FONDO`.

Se registra en `jobs.jsonl`, y `make_report` resume la rejilla, los extremos y las exclusiones.

**Lo que no hace:**
- hidrología (es `hydrology`, sección 19);
- prominencia topográfica;
- puntos de quiebre de vías;
- rotulado con anticolisión.

## 19. Hidrología (`hydrology`)

Drenaje superficial sobre el MDT para diseño vial, obras de arte, urbanismo y riesgo: relleno de depresiones, dirección de flujo D8, acumulación, cauces con orden de Strahler y cuencas. La implementación es propia, con NumPy y SciPy: en el entorno no hay bibliotecas hidrológicas y no se instala nada.

Siempre entrega el relleno, la dirección D8, la acumulación y las depresiones. Los cauces salen solo con `stream_threshold_m2`, y las cuencas solo con `pour_points`.

### Definiciones y convenciones

- **Relleno por inundación con prioridad.**
  - Las **salidas** son las celdas del borde del ráster y las que lindan (en 8) con sin dato.
  - Desde ellas, en orden de cota creciente (cola de prioridad), cada vecino sin visitar toma max(su cota, cota actual + ε·distancia), con **ε = 10⁻⁵ m por metro** y distancia res o √2·res.
  - Así ninguna celda queda sin salida: las zonas llanas y las rellenas drenan hacia la salida.
- **D8.** Cada celda drena al vecino con dato de máxima pendiente (z − z_vecino)/distancia, con √2·res en diagonal, sobre la superficie rellena. Se calcula en float64.
  - **Códigos de ESRI:** 1 = E, 2 = SE, 4 = S, 8 = SO, 16 = O, 32 = NO, 64 = N y 128 = NE; 0 = salida (sin vecino más bajo); 255 = sin dato.
  - Empate: gana el primero en ese orden.
- **Acumulación:** área aportante en m², incluida la propia celda. Se cuenta en celdas enteras y se multiplica por el área de celda.
  - **Conservación:** lo que sale por las salidas es exactamente el área con dato. El resultado lo comprueba en `conservacion`.
- **Cauces:** celdas con acumulación ≥ `stream_threshold_m2`. El umbral va en **m²**, no en celdas, y **no tiene valor por defecto**: depende del uso y de la escala.
  - Se vectorizan siguiendo D8 en tramos entre confluencias. La confluencia es el último vértice del tramo que llega, y ahí empieza el siguiente.
  - **Los tramos de longitud 0 no se escriben ni se cuentan.** Son los de una sola celda: una cabecera o una confluencia situada en una celda de salida (el borde, o lo que linda con sin dato). No son una línea, y el recuento, `por_orden` y la longitud del resultado salen de los tramos que se escriben.
  - **Orden de Strahler:** 1 en las cabeceras. Aguas abajo de una confluencia, el orden es el mayor de los que llegan, y sube en 1 **solo cuando llegan dos o más tramos con ese mayor orden**: un afluente de orden 1 no sube un cauce de orden 2.
- **Cuencas:** cada punto de desagüe se ajusta a la celda de mayor acumulación con el centro a ≤ `snap_distance_m` (empate: la más cercana).
  - `snap_distance_m` vale **0 por defecto: sin ajuste**, la celda que contiene el punto. Un punto marcado a mano rara vez cae sobre la celda del cauce: con 0 m, un punto a 1,5 m del eje de un valle da la cuenca de una franja de ladera.
  - La cuenca es el conjunto de celdas que drenan a esa celda. Las de puntos anidados se solapan: cada una es su área aportante completa.
- **`polygon_wkt`:** solo se analizan las celdas con el centro dentro. **El contorno del polígono actúa como salida**, así que el polígono debe contener la cuenca completa de lo que interesa.

### Depresiones

Las depresiones son las celdas que el relleno sube, sin contar el ε: se toma el nivel sin ε, max(su cota, nivel del padre), que se arrastra en la misma pasada. Cada depresión conexa en 8 va a `*_depresiones.gpkg` con su área, profundidad máxima, volumen y **cota de derrame**.

**Casi todas son microdepresiones de ruido:** su número crece mucho al afinar la celda. Tesela PNOA (montaña con bosque, 1 km²): las filas de 2 m y 1 m son del prototipo de la DT sobre un MDT TIN de suelo; la de 0,5 m, de `hydrology` sobre el MDT de `create_surface`:

| res | Celdas | Área rellenada | Depresiones | Prof. máx. | Volumen | Mayor | > 100 m² | Acumulación máx. |
|---|---|---|---|---|---|---|---|---|
| 2 m | 0,25 M | 0,29 % | 363 | 0,66 m | 273 m³ | 228 m² | 3 | 0,277 km² |
| 1 m | 1 M | 0,54 % | 2398 | 0,85 m | 354 m³ | 254 m² | 4 | 0,275 km² |
| 0,5 m | 4 M | 0,94 % | 12 102 | 1,11 m | 626 m³ | 255 m² | 3 | 0,277 km² |

**Las grandes son las que hay que revisar, sobre todo en vías.** Un terraplén sin alcantarilla en el MDT represa el flujo: el relleno lo convierte en una laguna que desborda por otro sitio. El resultado avisa con el número de depresiones mayores de 100 m², para revisar si son alcantarillas o puentes que el MDT no ve.

**Un hoyo solo se rellena hasta su nivel de derrame.** En un plano inclinado, un hoyo cónico de 10 m de radio y 2 m de profundidad se rellena con 179,5 m³, frente a los 209,4 m³ del hoyo: el agua sale por el lado bajo del borde. La cota de derrame del GPKG es ese nivel.

### Cuidado con la rejilla

Un valle en V con el eje justo entre dos columnas da **dos cauces paralelos** de la mitad de área cada uno, en vez de uno: las dos columnas del fondo tienen la misma cota y ninguna drena a la otra (DT: 1800 celdas cada uno, en vez de 3600). En un MDT real es raro, pero en un canal recto alineado con la rejilla puede pasar. Las pruebas ponen el eje en el centro de una celda.

### Salidas

En `topo_out`:
- `*_relleno.tif` (float32): la superficie rellena con ε. **El ε (10⁻⁵ m/m) queda por debajo de la precisión de float32** a cotas de cientos de metros; la dirección se calcula en float64 y va en `*_d8.tif`.
- `*_d8.tif` (uint8, códigos de ESRI).
- `*_acumulacion.tif` (float32, m²).
- `*_depresiones.gpkg`: un polígono por depresión, con `area_m2`, `prof_max_m`, `volumen_m3` y `cota_derrame_m`.
- `*_cauces.gpkg`, con `stream_threshold_m2`: líneas con `orden` (Strahler), `longitud_m` y `area_aportante_m2` al final del tramo (en su última celda propia).
- `*_cuencas.gpkg`, con `pour_points`: capa `cuencas` (un polígono por punto, con su área, el punto dado, el ajustado y la distancia de ajuste) y capa `puntos_ajustados`.

Se registra en `jobs.jsonl`, y `make_report` resume el relleno, las depresiones, los cauces y las cuencas.

### Coste y memoria

La tesela PNOA de 1 km² a 0,5 m (4 M celdas), con cauces y la cuenca mayor, tarda unos 14 s con 0,85 GB de pico; a 1 m, unos 4 s.

Antes de leer, la herramienta estima la memoria: **150 B por celda del MDT** más el margen común. El pico medido sobre la base del proceso es de 116 B por celda a 0,5 m y 135 B a 1 m, con el MDT generado en otro proceso. Si no cabe en la memoria disponible, error con la cifra; `allow_large=True` salta la comprobación.

**Lo que no hace:**
- apertura de terraplenes (breaching): el relleno es la única forma de dar salida a una depresión;
- alcantarillas ni puentes: hay que meterlos en el MDT antes (más adelante, con H70 y H71);
- D∞ ni flujo múltiple: cada celda drena entera a un solo vecino;
- índice topográfico de humedad;
- escorrentía: la acumulación es área, no caudal.

## Resumen rápido

| Situación | Ajuste principal |
|---|---|
| Nube poco densa | Subir `resolution` del MDT y `cell` / `csf_resolution` |
| Terreno montañoso | `slope` 0,3–0,5 o `csf_rigidness=1`; `max_interp_dist_m` 2–3 |
| Ciudad con edificios grandes | `window` 30–40; ejecutar `classify_above_ground` antes del MDT |
| Bosque denso | Revisar `analyze_gaps`; mantener `mask_large` |
| MDT para comparar fechas | `void_policy="mask_all"` y `threshold` en `compare_surfaces` |
| Curvas para planos | `smooth_sigma_px` 1–2, `min_closed_length` por defecto |
| Curvas para ingeniería | `smooth_sigma_px=0`, `min_closed_length=0` |
| Picos aislados en el MDT | `refine_dtm` con `despike_threshold` por encima del micro-relieve |
| Bordes de vía, cunetas o taludes medidos en campo | `breaklines` en `create_surface` o `process_terrain` (sección 9) |
| Drenaje superficial | `hydrology` con `stream_threshold_m2` según la escala; revisar las depresiones > 100 m² (sección 19) |
| Superficie para Civil 3D u otro CAD | `export_surface` con `tin_tolerance_m` 0,05 (o 0 para la malla completa) |
| Perfil y secciones sobre un eje de vía | `cross_sections` con `interval_m`, `left_m` y `right_m` del proyecto (sección 10) |
| Áreas y volúmenes de corte y relleno de una vía | `grade_line` y `template` (ancho, bombeo y taludes del proyecto) en `cross_sections` (sección 10) |
| Entregar los productos con su trazabilidad | `make_report` al final, con `products` si hay que incluir el MDT (sección 12) |
| Recibir una entrega LiDAR de un proveedor | `qc_delivery` con la `spec` del contrato y su `aoi` (sección 13) |
| Cotas puntuales para el plano o para Civil 3D | `spot_heights` con `spacing_m` y, si se quieren cumbres y fondos, `extreme_radius_m` y `extreme_min_relief_m` según la escala; junto al `*_confianza.tif` del MDT (sección 18) |
| Pendientes y clases de pendiente para un estudio | `terrain_derivatives` con los cortes de la norma en `slope_classes`, `sigma_z_m` para el suelo de ruido y `analysis_cell_m` si las clases bajas no se distinguen del ruido (sección 17) |
| Comparar dos épocas de distintos levantamientos | `register_surfaces` con `stable_zones` (vías, roca, losas con variedad de pendientes) y después `compare_surfaces` sobre la alineada con `threshold="lod95_estable"` (sección 16) |
| Volumen de un acopio sin levantamiento previo del suelo | `compute_volume` con `polygon_wkt` = pie con margen fuera y `base_perimeter` ("tin" o "plano"); leer el RMS del perímetro y la caída hacia fuera (sección 15) |
| Cuánto error cabe esperar en las zonas lejos del suelo medido | `cross_validate_dtm`, leído por tamaño de bloque junto a `*_confianza.tif`; subir `repeats` si avisa «estimación inestable» (sección 14) |
| Volumen con su incertidumbre, o cambios reales entre fechas | `sigma_z_m` o `accuracy_json` en `compute_volume`; `threshold="lod95"` en `compare_surfaces` (sección 11) |
| Rugosidad general | `refine_dtm(smooth="gaussian", max_change=…)` según la tolerancia |
