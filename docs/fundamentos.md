# Fundamentos: cómo lo hace el software comercial y qué adoptar en topo-mcp

Este documento resume los modelos, la analítica y la IA aplicada que usan los programas comerciales de nubes de puntos y topografía (TerraScan, LAStools, Global Mapper, ArcGIS Pro, Metashape, Pix4D, Cyclone 3DR, Trimble Business Center), los compara con lo que hace `topo-mcp` hoy y propone una hoja de ruta priorizada. Al final hay tablas de parámetros por tipo de terreno para usar como *presets*.

> **Nivel de evidencia.** Las fuentes se citan entre corchetes, por ejemplo [T1], y están listadas en la sección 10. Los parámetros de las tablas son puntos de partida justificados por la documentación de los fabricantes y por la literatura. **No están validados** en terreno colombiano. Las cifras de "impacto esperado" de la hoja de ruta son **estimaciones**: hay que medirlas con la validación PNOA.

**Punto de partida (línea base oficial anclada, `bench/results/20261016_201040_actual.json`; PNOA, Pirineo, montaña con bosque, teselas de 1 km):** en la tesela de prueba 4515, kappa 0,867, tipo I 13,5 % (suelo rechazado), tipo II 2,0 % (no-suelo aceptado); MDT interior con p95 de 0,37 m, RMSE de 0,78 m y máximo de 30,7 m. En 4512, kappa 0,833 y p95 de 0,31 m. Los errores grandes están en los **escarpes** (pendiente > 100 %), no en los bordes de la tesela: con un búfer de 50 m el borde iguala al procesamiento completo (H2). Es concordancia con el CNIG, no exactitud con puntos de control.

---

## 1. Clasificación del suelo

### 1.1 TerraScan: densificación progresiva de TIN (Axelsson)

El *Ground* de TerraScan implementa la densificación progresiva de TIN (PTD) de Axelsson (2000) [T1, A1]:

1. **Semillas.** Se divide el área en celdas de tamaño ≈ *Max building size* y se toma el punto más bajo de cada una. Ese tamaño debe ser "cercano a la arista del edificio más grande" (ejemplo de la guía: 60 m) [T1]. Con él se construye un TIN inicial que queda casi entero por debajo del terreno.
2. **Filtro de pendiente de semillas.** Se descartan las semillas que forman facetas más inclinadas que *Terrain angle*: 88–90° si hay obras humanas, y "pendiente máxima estimada + 10–15°" en terreno natural [T1].
3. **Densificación iterativa.** Para cada punto candidato *P* sobre una faceta con vértices *V₁, V₂, V₃*:
   - *d* = distancia de *P* al plano de la faceta;
   - αᵢ = arcsen(*d* / |*P* − *Vᵢ*|), el ángulo entre *P*, su proyección y cada vértice.

   *P* se acepta como suelo si *d* ≤ *Iteration distance* y max(αᵢ) ≤ *Iteration angle*. Después se re-triangula y se repite hasta que no se añaden puntos. En términos prácticos, la tolerancia vertical efectiva es *d*ₘₐₓ(*L*) ≈ *L*·tan(α), donde *L* es la distancia al vértice más cercano: crece con el tamaño del triángulo y se vuelve estricta donde ya hay mucho suelo. Axelsson también "refleja" (*mirror*) los puntos respecto al vértice más cercano para aceptar suelo en escalones y cerca de líneas de quiebre [A1].
4. **Control por arista.** Con *Reduce iteration angle when edge length < X*, el ángulo se reduce en triángulos pequeños. Con *Stop triangulation when edge length < X*, se deja de densificar. Ambas opciones evitan aceptar ruido o matorral donde ya hay suelo denso [T1].

**Mapeo a tipos de terreno** [T1, A2]:

| Parámetro | Llano | Montaña | Urbano | Comentario |
|---|---|---|---|---|
| Max building size | 20–30 m | 20–30 m | 60–100 m | Tamaño del mayor hueco sin suelo (edificio, mancha de bosque cerrado) |
| Terrain angle | pendiente máx. + 10–15° | pendiente máx. + 10–15° (Andes: 70–88°) | 88–90° | |
| Iteration angle | ≈ 4° | ≈ 10° | 6–8° | Es el control principal |
| Iteration distance | 0,5–1,0 m | 1,0–1,5 m | 0,5–1,5 m | Más bajo evita vegetación baja y edificios bajos |

`lidR::ptd` [A2] expresa lo mismo con otros nombres: `res` (semillas, 10 m en bosque y 50 m en ciudad), `angle` (20° llano, 40° montaña), `distance` 2 m y `spacing` (arista mínima, 0,25 m).

**Lectura para topo-mcp.** Nuestro refinamiento (semilla = punto más bajo por celda de 2 m y TIN de semillas) **es el paso 1 de Axelsson sin los pasos 3 y 4**. Aplica un único criterio de distancia (0,15 m) y no densifica. En una ladera plana no importa: el TIN de semillas en su posición real reproduce el plano. Pero en una cresta o un espolón con pendiente *s*, las semillas de celda *c* quedan en los flancos. La cuerda del TIN pasa entonces ≈ *s*·*c*/2 por debajo de la cima: 1,0 m con *s* = 1 y *c* = 2 m. Todo el suelo de la cresta queda "por encima de la envolvente" y se rechaza. **Esta es la explicación más probable de buena parte del error tipo I en pendiente** (H9: el refinado pasa el tipo I de 2,8 % a 9,5 % en 4515, el 70 % con pendiente > 150 %), y también de que las crestas, los bordes de terraplén y los bloques salgan aplanados.

### 1.2 LAStools: lasground / lasground_new

LAStools también usa una variante de TIN progresivo [L1, L2]:

- `-step`: celda de búsqueda de semillas. Por defecto es 5 m; en `lasground_new` la prosa dice 25 m.
- Presets de `step`: `-archeology` 1, `-wilderness` 3, `-nature` 5, `-town` 10, `-city` 25 y `-metro` 50 m.
- `-offset`: altura que se tolera sobre el TIN "abombado" (por defecto 0,05 m).
- `-spike`: elimina picos hacia arriba y hacia abajo del TIN más grueso (por defecto 1 m).
- `-bulge`: cuánto puede abombarse el TIN al refinar (*step*/10, acotado a 1–2 m en `lasground_new`).
- Subpasos de refinamiento:
  - `-coarse` (4) y `-extra_coarse` (3) para terreno llano;
  - `-fine` (6), `-extra_fine` (7), `-ultra_fine` (8) y `-hyper_fine` (9) para laderas cada vez más empinadas.
- `lasground_new` está pensado para "montañas empinadas cerca de zonas urbanas con muchos edificios" [L2].

Dos ideas para copiar:

- **Separar la escala de las semillas (`step`) de la finura del refinamiento (`-fine…`).** En los Andes conviene una `step` pequeña (3–5 m) con refinamiento `ultra_fine`.
- **El `offset` es pequeño (5 cm), pero el TIN se deja "abombar" (`bulge`) antes de compararlo.** Así se acepta la convexidad sin aceptar matorral. Es lo que le falta a nuestro refinamiento en las crestas.

### 1.3 Global Mapper Pro

Su filtro de suelo trabaja en dos etapas sobre bins [G1, G2]:

- *Base bin size*: por defecto 2 m, o 3 espaciados si la densidad es < 1,5 pts/m². Se recomienda que cada bin tenga al menos 3 puntos.
- *Maximum deviation*: antes se llamaba *Minimum height departure from local mean*. Es el "espesor de la capa de suelo" y se mide con un perfil. En un foro se cita un valor por defecto de 0,3 m.
- *Expected terrain slope*.
- *Max width of non-ground features*.

El fabricante recomienda medir el espesor y la pendiente con perfiles, procesar por sectores en terreno empinado y seguir este orden: ruido → suelo → edificios/vegetación → líneas eléctricas → postes [G2]. Las versiones recientes añaden clasificación por segmentación y aprendizaje automático, pero no se encontró documentación técnica pública de sus modelos.

### 1.4 Metashape, Pix4D y Trimble Business Center (fotogrametría y nubes mixtas)

- **Metashape** (`ClassifyGroundPoints`) [M1, M2] divide la nube en celdas (*Cell size*), toma el mínimo de cada una como TIN inicial y añade puntos con dos condiciones: distancia al TIN < *Max distance* y ángulo < *Max angle*. Es un PTD simplificado. La celda debe ser "del tamaño de la mayor zona sin suelo (edificio, bosque cerrado)". Si las piedras o los arbustos salen como suelo, se reducen *Max angle* y *Max distance*. Las versiones 1.x usaban por defecto 15°, 1 m y 50 m; conviene verificarlo en la versión instalada.
- **Pix4D** [P1] clasifica con un modelo entrenado que usa geometría y color. Las clases son suelo, vía, vegetación alta, edificio y objeto artificial. El propio fabricante advierte que "montañas, canteras y edificios de hormigón pueden requerir edición".
- **Trimble Business Center** [TB1, TB2] ofrece un clasificador "aéreo" de aprendizaje profundo y un filtrado avanzado por celdas: tamaño de celda, celda dinámica y distancia mínima significativa. Hay usuarios que reportan que pierde suelo en laderas empinadas con vegetación densa.
- **Klápště et al. (2020)** [R3] compararon seis filtros (Metashape, ArcGIS, CloudCompare-CSF, LAStools, PDAL). En nubes fotogramétricas el comportamiento fue inestable, sobre todo en pendientes fuertes, salvo el PTD de LAStools. Los parámetros más influyentes fueron siempre **los de selección de las semillas mínimas iniciales**.

### 1.5 ArcGIS Pro, Cyclone 3DR y Bentley (aprendizaje profundo)

- **ArcGIS Pro** tiene dos vías.
  - Filtro geométrico (`Classify LAS Ground`) con modos *Conservative*, *Standard* y *Aggressive* [E1]. *Aggressive* sirve para recuperar crestas y cimas en una **segunda pasada** reutilizando el suelo existente, y no se recomienda en zonas urbanas o llanas. También hay un modo *Recover ridges*.
  - Aprendizaje profundo con **PointCNN, RandLA-Net y SQN** [E2]. Admite entrenar en CPU, y recomienda RandLA-Net para eso porque consume menos memoria. Los bloques se calculan para unos 8 000 puntos. Hay modelos preentrenados (por ejemplo, edificios con RandLA-Net) que piden una GPU de 8 GB [E3].
- **Leica Cyclone 3DR** [LC1] usa modelos por entorno (interior, obra, "Heavy Construction UAV"…) que se ejecutan en GPU NVIDIA/CUDA.
- **Bentley.** TerraScan corre sobre MicroStation y es el motor LiDAR habitual en ese ecosistema. No se encontró documentación pública de parámetros de suelo propios de Bentley.

**Conclusión del panorama comercial:** el suelo se sigue resolviendo con **PTD o morfología bien parametrizada**. El aprendizaje profundo se usa para las clases sobre el suelo (edificio, vegetación, cables) y normalmente exige GPU.

### 1.6 Las matemáticas de SMRF y CSF (lo que ya usamos)

**SMRF** (Pingel et al. 2013) [S1, S2] funciona en tres pasos:

1. Construye una superficie mínima en una rejilla de `cell`.
2. Le aplica aperturas morfológicas con un disco de radio *r* = 1…`window`/`cell`. Una celda es objeto si la apertura la baja más de `slope`·*r*·`cell`.
3. Interpola una superficie provisional *Z*ₚ con las celdas que no son objeto. Un punto es suelo si |*z* − *Z*ₚ| ≤ `threshold` + `scalar`·*S*(*x*,*y*), donde *S* es la pendiente local de *Z*ₚ.

Consecuencia: con *S* = 1 (100 %) y los valores por defecto, la banda aceptada mide 0,5 + 1,25 = **1,75 m**, lo bastante gruesa para aceptar sotobosque. Por eso nuestro refinamiento posterior aporta tanto en montaña.

**CSF** (Zhang et al. 2016) [S3, S4] invierte la nube y deja caer una "tela" de partículas.

- Cada partícula sigue *X*(*t*+Δ*t*) = 2*X*(*t*) − *X*(*t*−Δ*t*) + (*G*/*m*)Δ*t*², con `step` Δ*t* = 0,65.
- Ninguna partícula puede atravesar la nube invertida.
- La rigidez (`rigidness` 1/2/3) fija cuántas veces se propaga el desplazamiento entre vecinas: 1 en montaña, 2 en relieve y 3 en llano.
- Es suelo lo que está a menos de `threshold` (0,5 m) de la tela.
- El *slope post-processing* (`smooth=true` en PDAL; también `hdiff` = 0,3) corrige terrenos empinados, en los que la tela "puentea" las laderas.
- La resolución suele fijarse cerca del espaciado medio de los puntos [S4].

---

## 2. Ruido (puntos aislados y puntos bajos)

| Herramienta | Método | Parámetros típicos |
|---|---|---|
| TerraScan *Low points* [T2] | Punto **o grupo** más bajo que sus vecinos en 2D | *More than* 0,3–1,0 m, *Within* 2–8 m, *Max count* (tamaño de grupo); se ejecuta **2 o más veces** a distintos niveles |
| TerraScan *Below surface* [T3] | Plano (o superficie curva) ajustado a 25 vecinos; clasifica si queda más de *Limit* × desviación media por debajo y más de *Z tolerance* | Se aplica **después** del suelo, para depurar puntos ligeramente bajos |
| LAStools `lasnoise` [L3] | Cuenta los vecinos en 3×3×3 vóxeles de `step`; es ruido si hay < `isolated` | Por defecto `step` 4, `isolated` 5; ejemplos de la documentación: `-step_xy 2 -step_z 0.5 -isolated 10`, `-step_xy 1 -step_z 0.2 -isolated 5` |
| PDAL `filters.elm` [S5] | En cada celda, marca el punto más bajo mientras el siguiente esté más de `threshold` por encima | Por defecto `cell` 10 m, `threshold` 1,0 m |

**Diagnóstico de nuestros pozos residuales.** ELM se detiene en cuanto encuentra un vecino a menos de `threshold`. Un **grupo** de 2 o más puntos bajos próximos entre sí (multitrayectoria, agujeros reales, fosos) sobrevive. TerraScan lo resuelve con el modo *groups* y varias pasadas.

Nuestra prueba de pozos sobre las semillas compara con la mediana de 5×5 celdas, y tiene un problema adicional en valles en V: con celdas de 2 m y flancos al 100 %, la mediana de la ventana queda **2 m por encima** del fondo. La semilla del thalweg se descarta como pozo, y los puntos del cauce pasan a clase 7. La solución es **un plano robusto local, como *Below surface*, en lugar de la mediana**.

---

## 3. Edificios, vegetación y líneas eléctricas

- **TerraScan *Buildings*** [T4] parte de los huecos del suelo y busca superficies planas encima. Usa:
  - tamaño mínimo (área de la huella);
  - *Z tolerance* al plano del techo, que se fija según el ruido;
  - información de ecos: los techos dan casi siempre *only echo* y la vegetación *first of many* o intermedios;
  - normales (*dimension*);
  - índice de vegetación (si hay color).
- **Rasgos de covarianza.** Sean λ₁ ≥ λ₂ ≥ λ₃ los autovalores de la covarianza de los vecinos [R5, R6]:
  - linealidad (λ₁−λ₂)/λ₁;
  - planaridad (λ₂−λ₃)/λ₁;
  - dispersión λ₃/λ₁;
  - verticalidad 1−|*n*ᵤ|;
  - omnivarianza, anisotropía, entropía y cambio de curvatura λ₃/Σλ.

  Weinmann et al. (2015) [R5] mostraron que la **vecindad óptima por punto** (mínima eigenentropía) y una selección de rasgos mejoran la clasificación y reducen el coste. **PDAL ya trae `filters.covariancefeatures` y `filters.optimalneighborhood`** [S6], así que no hace falta implementarlos.
- **Altura sobre el terreno (HAG), retornos e intensidad** son los rasgos más importantes en LiDAR aéreo urbano: con *random forest* se llega a un 94 % de exactitud global [R4].
- **Líneas eléctricas:** linealidad alta, HAG > 5 m, columna vertical vacía bajo el punto y ajuste RANSAC de rectas y catenarias. Es lo que hacen las rutinas *wire* de TerraScan y el *powerline* de Global Mapper [G2].
- **Nuestro estado actual.** Planaridad > 0,7 y |*N*ᵤ| > 0,8 fijos, con área del **rectángulo envolvente**. Falta usar los ecos (*only echo*), el índice de vegetación y el área real de la huella.

---

## 4. Generación del MDT y control de calidad

### 4.1 Interpolación, líneas de quiebre e hidroaplanado

- **TIN e interpolación lineal** es el estándar de producción: LAStools `las2dem` y `blast2dem` [L4], y los informes de control de TerraScan contra el TIN de suelo.
- **Kriging** solo mejora de forma marginal a densidades bajas (< 1 pt/m²) y cuesta mucho más. Con LiDAR denso, el error lo domina la **clasificación**, no el interpolador.
- **Hidroaplanado (USGS LBS)** [U3]:
  - se aplanan los cuerpos de agua de 0,8 ha (2 acres) o más y los ríos de 30 m de ancho o más;
  - el agua se deja a una cota única por debajo de las orillas;
  - se delimitan las islas de 0,4 ha o más;
  - los puntos de suelo a menos de 2 × ANPS de la línea de quiebre pasan a clase 20 (*ignored ground*);
  - los puentes se eliminan del suelo desnudo.

  Las líneas de quiebre son entregables obligatorios.

### 4.2 Exactitud (ASPRS / USGS)

| QL (USGS) | Densidad | RMSEz (no vegetado) | NVA (95 %) | VVA (percentil 95) | Celda del MDT |
|---|---|---|---|---|---|
| QL1 | ≥ 8 pts/m² | ≤ 0,10 m | ≤ 0,196 m | ≤ 0,30 m | 0,5 m |
| QL2 | ≥ 2 pts/m² | ≤ 0,10 m | ≤ 0,196 m | ≤ 0,30 m | 1 m |
| QL3 | ≥ 0,5 pts/m² | ≤ 0,20 m | ≤ 0,392 m | ≤ 0,60 m | 2 m |

Fuentes: [U1, U2]. NVA = 1,96 × RMSEz (supone errores normales en terreno abierto). VVA es el percentil 95 del valor absoluto del error en vegetación, porque ahí los errores no son normales.

**Edición 2 de ASPRS (2023–2024)** [U2, U5]:

- elimina el "95 % de confianza" como medida;
- usa RMSEᵥ, que incluye el error del levantamiento de control;
- el VVA se **reporta**, pero ya no hace fallar un proyecto;
- exige como mínimo **30 puntos de control** (máximo 120).

Los puntos NVA deben estar en zonas abiertas con pendiente < 10° y homogeneidad de (5 × ANPS)². El NVA y el VVA se evalúan **tanto en la nube (contra el TIN de suelo) como en el MDT** [U4].

**Métricas que reportan las herramientas comerciales:**

- TerraScan *Output control report* y `lascontrol` [L5]: Δz por punto de control contra el TIN de clases 2 y 8, media, mínimo, máximo, RMS y desviación típica, con opción de corregir el sesgo.
- `lasoverlap`: diferencias entre pasadas.
- La USGS exige además *smooth surface precision* y consistencia entre pasadas (Δz ≤ 8 cm aceptable y > 16 cm sistemático inaceptable) [U4].
- Para la clasificación se usan los errores tipo I, tipo II y total, y kappa, según Sithole y Vosselman (2004) [R1].

---

## 5. Procesamiento por teselas con búfer

- **LAStools** [L4, L6] tesela con `lastile -buffer 20…25` y procesa cada tesela con su búfer, o con `-buffered 20` sobre la marcha. Raster con `-use_tile_bb` o `-use_orig_bb` para recortar al borde original, y `-remove_buffer` al final. Motivo: el suelo, la altura, el ruido y el TIN dependen de los vecinos. Sin búfer, el TIN no cubre las esquinas y deja triángulos astilla mal interpolados.
- **TerraScan/GeoCue** [T5]: los puntos "vecinos" (*overedge*) se cargan pero **no se reclasifican**. El mínimo es un **10 % de vecinos**, más en terreno rugoso. Para el suelo, el búfer se guía por *Max building size*.
- **Recomendación para topo-mcp:** búfer *B* = max(30 m, 1,5 × `window` de SMRF, 2 × celda de semillas).

  | Terreno | Búfer |
  |---|---|
  | Natural (`window` ≤ 18) | 30 m |
  | Urbano (`window` 30–40) | 50–60 m |

  Si no hay teselas vecinas, como en nuestra validación de 1 km aislada, quedan dos alternativas:
  - **reflejar** (*mirror*) una franja de *B* metros respecto a cada borde, como en el *mirroring* de Axelsson [A1];
  - **declarar** una banda de borde con métricas separadas.

  La USGS exige teselas entregadas sin solape y que empalmen sin huecos [U4]. El búfer es solo de proceso.

- **Limitación L-H33 (topo-mcp, 2026-10-19):** «SMRF de PDAL depende del tamaño de la imagen: ≤ 0,23 % de puntos cambia a más de 100 m del borde con recortes de 0,25–1,3 m; F3d tiene un núcleo al 0,23 %».
  - Nuestras rejillas (envolvente, ruido; SMRF, PMF y ELM mediante centinelas) están ancladas a una red fija, y nuestro código da 0 cambios a más de 4,9 m del borde.
  - El residuo viene de SMRF de PDAL. Las pruebas: trasladar la nube un múltiplo de la celda da clasificación idéntica, y una caja fija de centinelas da los mismos conteos.
  - En el MDT de PNOA 4512, el 0,15–0,16 % de las celdas medidas del núcleo cambia más de 0,15 m, con p99 ≤ 2 cm. Eso supera el disparador del 0,1 %.
  - **Corrección (ii-b):** SMRF se ejecuta siempre por teselas canónicas de 500 m (red absoluta, buffer máx(50 m, 2·window)) y el TIN usa una perturbación determinista de 1 µm.
    - Fuera de una franja de 10 m junto a las teselas que cambian, el resultado es exacto: 0 puntos y 0 mm.
    - **Radio de contexto de 10 m (alcance de la invariancia):** el refinado por envolvente (semillas cada 2 m, mediana 5×5 y TIN de semillas) y el TIN del MDT son operadores GLOBALES. Si la entrada cambia en una zona, su efecto se propaga, como es correcto, hasta su radio de contexto, que medimos en ≤ 10 m. La propiedad garantizada es: **sin cambio en la entrada, sin cambio fuera del radio de contexto**. En 9 recortes de PNOA 4512 se cumple exacta (0 puntos y 0 mm más allá de 10 m).
    - **L-H33: RESUELTO** (2026-10-20), con este alcance. Línea base oficial: `bench/results/20261020_120850_actual.json`.
    - F3d es idéntico a procesar la nube entera en todo el interior. **H38 (2026-10-22, previo a H37):** en el borde EXTERIOR de la nube no siempre. En nubes sintéticas, de 0 a 3 puntos a ≤ 0,03 m del borde y como mucho 1 celda del MDT (≤ 8 mm), también con la red de 500 m. En DJI densa (1150 pts/m²), hasta 431 puntos en el metro del borde. El mismo mecanismo aparece al recortar: recortar el sur cambió 11 puntos y 2 celdas (≤ 10,8 mm) a ≤ 0,22 m del borde este. **Alcance (DT, 2026-10-22):** «invariancia exacta excepto ≤ 1 m del borde exterior (H38)». Mejora posible, de baja prioridad: casco del TIN de semillas con relleno o anclado a la red. Causa probable: el TIN de semillas del refinado depende del casco de los puntos de cada tesela. La prueba exige igualdad exacta a más de 1 m del borde exterior.
  - **Red canónica fina para nubes densas (H37, 2026-10-22):** con nubes DJI (~1000–1500 pts/m²), la tesela canónica de 500 m con su buffer reunía ~10⁸ puntos y no cabía en memoria, ni siquiera con F3d (la tesela de F3d no puede ser menor que la canónica).
    - El lado se elige **antes de leer, solo con la densidad de cabecera** (puntos / área del rectángulo envolvente), con umbrales fijos: 500 m hasta 100 pts/m², 250 m hasta 300, 125 m hasta 750 y 62,5 m por encima. Son divisores de 500 m y dejan la tesela con el buffer mínimo de 50 m en ≲ 38 M de puntos. No depende de la RAM de la máquina: dos equipos dan el mismo resultado.
    - LiDAR aéreo habitual (PNOA, USGS 3DEP; < 100 pts/m²) sigue en 500 m: su resultado no cambia.
    - **Alcance de la invariancia (condición de la dirección técnica, 2026-10-22):** la invariancia es la misma (sin cambio fuera del radio de contexto) **solo entre nubes con la misma red**. La densidad de cabecera depende del rectángulo envolvente: al recortar la misma nube cambia, y cerca de un umbral (100, 300 o 750 pts/m²) dos recortes del mismo levantamiento pueden caer en redes distintas y clasificar distinto en TODA la nube. F3d frente a la nube entera no se ve afectado, porque usa la misma cabecera; sí las entregas parciales o por lotes. Por eso:
      - `canonical_tile_m` (por defecto `auto`) fija la red para todo un proyecto en `classify_ground`, `process_terrain` y `process_batch`. Con `auto`, `process_batch` elige una sola red con la densidad conjunta del lote;
      - la red usada se registra siempre: `canonical` en el resultado y en `jobs.jsonl`, y las etiquetas `TOPO_MCP_CANONICAL_TILE_M` y `TOPO_MCP_CANONICAL_SOURCE` del MDT;
      - si la densidad de cabecera está a menos de ±15 % de un umbral, se avisa: «la red elegida es sensible al recorte; para entregas por partes fije canonical_tile_m»;
      - el rectángulo subestima la densidad de las nubes de forma irregular (en Sander, la unión de cuadrados ocupa el 80 % del rectángulo). La red puede quedar un nivel por encima de lo que pediría la densidad real; si entonces la tesela no cabe, lo para la guardia de tesela mínima con su error claro.
    - **Coste:** cada tesela canónica clasifica también su buffer. SMRF procesa ((t + 2·b)/t)² veces los puntos: 1,4× con 500 m y b = 50; con 62,5 m, 6,8× con b = 50 y 4,6× con el buffer fino de 36 m (H39, palanca 5).
    - **Tamaño de las teselas de F3d (H39):** el plan usa el mayor múltiplo de la red canónica que cabe en la RAM disponible (`tiling.tile_side` con `TILE_BYTES_PER_POINT_PEAK`). Con DJI a ~1200 pts/m² y ~11 GB libres, eso es 62,5 m (una tesela de 125 m reuniría ~49 M de puntos, ~13 GB). Con más RAM el lado sube solo, y el sobrecoste por buffer de F3d baja, sin cambiar el resultado (la red canónica es la misma).
    - **Teselas canónicas en hilos (H39):** son independientes: cada una lee la clase de ENTRADA de sus vecinas, y todas se escriben al final. Por eso se procesan hasta 2 a la vez (`CANONICAL_THREADS_MAX`), con el mismo resultado al bit.
      - Antes de lanzar cada una, la guardia comprueba que lo estimado para las que están en vuelo (`TILE_BYTES_PER_POINT_PEAK` por punto, más el margen) cabe en la RAM disponible. Si no cabe, espera a que termine otra; la primera se lanza siempre.
      - `TOPO_MCP_CANONICAL_THREADS=1` fija 1 hilo.
      - En `process_batch` con más de 1 proceso, cada proceso usa 1 hilo: `plan_workers` reparte la RAM sin el pico del segundo hilo y la guardia de un proceso no ve lo que reservan los demás.
      - Con 4 hilos no se gana: hay contención dentro de PDAL y el pico de memoria sube mucho.

---

## 6. IA aplicada viable sin GPU y sin conexión

| Opción | CPU | Licencia | Encaje con topo-mcp |
|---|---|---|---|
| **Gradient boosting / RF sobre rasgos por punto** (scikit-learn `HistGradientBoostingClassifier`, LightGBM) | Sí: entrena millones de muestras en minutos y predice muy rápido | BSD / MIT, en conda-forge | **Alto.** Los rasgos salen de PDAL ([S6], `filters.hag_delaunay`) y de numpy |
| **Myria3D + modelo FRACTAL RandLA-Net (IGN)** [D1, D2] | Posible, pero lento; requiere PyTorch y PyTorch-Geometric (instalación en Windows delicada; IGN documenta Linux y WSL2) | BSD-3 (código) y Etalab 2.0 (modelo) | Medio. Siete clases (suelo 91,9 % IoU), entrenado con **≈ 40 pts/m²** con RGB, NIR y NDVI en el sur de Francia. PNOA tiene 0,5–4 pts/m² [N1], así que habrá un desplazamiento de dominio importante |
| **Open3D-ML (RandLA-Net, KPConv)** [D3] | No se documenta Windows | Pesos para Toronto3D, SemanticKITTI, Semantic3D… (escenas terrestres o móviles) | Bajo: no hay pesos aéreos tipo DALES [D4] |
| **ArcGIS / Cyclone / TBC** | GPU recomendada (8 GB) | Propietario | No aplica |

**Ruta recomendada: un clasificador de *gradient boosting* como "árbitro" de suelo.**

1. **Candidatos.** Todos los puntos de último retorno a menos de ±1,5 m de la superficie SMRF o CSF.
2. **Rasgos.** Para cada candidato:
   - residuo a la envolvente inferior y a la superficie provisional;
   - pendiente y curvatura locales;
   - rasgos de covarianza a 2–3 escalas (radio 1, 2 y 4 m);
   - densidad local y verticalidad;
   - `ReturnNumber`, `NumberOfReturns` y si es retorno único;
   - intensidad normalizada por pasada;
   - **NDVI**, si hay infrarrojo.

   La PNOA publica nubes coloreadas en RGB y en infrarrojo color (IRC/NIRRG) [N2]. En la versión IRC, el canal rojo es NIR y el verde es R, así que NDVI = (*R*ᵢᵣ꜀ − *G*ᵢᵣ꜀)/(*R*ᵢᵣ꜀ + *G*ᵢᵣ꜀). Hay que verificar el orden en los metadatos.
3. **Etiquetas.** Teselas PNOA ya clasificadas (clase 2 frente al resto), de varios biomas.
   - Son etiquetas **semiautomáticas y con ruido**. Conviene descartar los puntos ambiguos cerca del umbral.
   - La validación cruzada tiene que ser **por bloques espaciales**, no aleatoria.
4. **Uso.** La probabilidad de suelo sustituye al umbral fijo de 0,15 m. Después se reconstruye el TIN.
5. **Límites.** El modelo aprende el estilo de clasificación de la PNOA, incluidos sus errores. Para Colombia habrá que reentrenarlo con unas pocas teselas corregidas a mano.

---

## 7. Geografías colombianas

| Ambiente | Problema dominante | Qué recomiendan las herramientas o la literatura |
|---|---|---|
| **Andes empinados** (> 100 %) | Crestas y espolones recortados (tipo I) y banda SMRF demasiado ancha (tipo II) | PTD con *Terrain angle* alto (pendiente + 10–15°) e *Iteration angle* ≈ 10° [T1]; `lasground -wilderness -ultra_fine` [L1, L2]; CSF con rigidez 1 y `smooth` [S3, S4]; segunda pasada "agresiva" para recuperar crestas [E1]; procesar por sectores [G2]. Las pendientes > 15° y el matorral con troncos caídos son los casos más problemáticos en bosque con datos PNOA [R2] |
| **Selva densa** (< 1 pt de suelo/m²) | Faltan retornos; sesgo positivo del sotobosque | En selva atlántica montañosa, el MDT se degrada de forma progresiva por debajo de unos 4–8 retornos/m² [R7]. Hay que subir la celda (2–5 m), aceptar huecos (`mask_large`) y publicar la confianza. Es un problema de **datos**, no de parámetros |
| **Páramo** (pajonal y frailejón) | Capa densa de 0,3–1,5 m con retornos únicos | `threshold` bajo y refinamiento estricto; el NDVI separa la gramínea del suelo desnudo o la roca; lagunas como agua (clase 9) |
| **Llanos** (pastos altos) | Sesgo positivo de la hierba sobre un terreno casi plano | *Iteration angle* ≈ 4° [T1], `-coarse` [L1], rigidez 3. En marismas, el LiDAR sobreestima la cota y se corrige con regresión por NDVI y cobertura (LEAN; mejora media del 46 % en Florida [U6]) |
| **Manglar y costa** | Raíces aéreas densas, lodo, agua y mareas | Errores iniciales de unos 34 cm de media en humedales de Florida [U6]. Hay que hidroaplanar [U3], enmascarar el agua sin retornos y corregir el sesgo con puntos GNSS |
| **Fotogrametría de dron** | No hay retornos y no hay suelo bajo el dosel; el ruido de la correlación densa (MVS) es de unos cm | La celda de semillas debe ser del tamaño de la mayor zona sin suelo [M2]; *Follow surface trend* desactivado si los bordes son imprecisos [T1]; ajustar `-bulge` [L1]; un índice RGB (ExG = 2*G*−*R*−*B*) sustituye al NDVI. El PTD es el filtro más estable en nubes fotogramétricas empinadas [R3] |

Normativa nacional: las especificaciones de referencia para los MDT oficiales son las **Resoluciones IGAC 471 y 529 de 2020** [N3]. Hay que consultarlas para la exactitud exigida a cada escala.

**Alturas en Colombia durante la transición (H34):**
- **Marco oficial: la Resolución IGAC 0515 de 2026** (expedida el 5 de mayo de 2026). En paráfrasis de su texto:
  - **art. 1:** adopta QGeoidCOL2023, asociado a MAGNA-SIRGAS, como superficie de conversión de alturas elipsoidales a alturas físicas, y reemplaza a GEOCOL 2004. Es un **cuasigeoide**: da la anomalía de altura ζ y, con ella, **alturas normales** (H = h − ζ);
  - **art. 3:** se aplica a la captura y el procesamiento de datos geodésicos y a la generación de productos espaciales, por el Gobierno, las entidades públicas o privadas y la ciudadanía en general;
  - **art. 4:** el IGAC publica el modelo, gratis y con licencia **CC BY 4.0**, dentro de un año contado desde la publicación de la resolución;
  - **art. 5 y 7:** rige desde el día siguiente a su publicación en el Diario Oficial. Vencido ese año, la información **oficial** de alturas físicas se genera, procesa y valida solo con QGeoidCOL2023; mientras tanto, GEOCOL 2004 sigue siendo válido. La fecha de publicación no está leída aquí, así que no se da ninguna fecha de fin **[NV]**;
  - «COLGVD2023» es el nombre que le da EPSG (11513 / 11895); la resolución no lo usa.
- **Exactitud del modelo, bien dicha:**
  - **consistencia con GNSS/nivelación** en 3025 puntos (considerandos y anexo técnico, tabla 2): desviación estándar de las diferencias de **21,27 cm** sin corrección (media 19,21 cm) y de **15,76 cm** con la superficie de corrección de 7 parámetros. Mide cómo concuerda el modelo con la red; no es la σ de ζ en un punto;
  - la norma anuncia que el modelo se entregará con las desviaciones estándar de ζ, pero el archivo público del IGAC solo trae latitud, longitud y ζ: **σζ no está publicada** (revisado el 2026-11-11);
  - el **0,04 m** que muestra PROJ es el campo `accuracy` de EPSG para la operación 11896 («MAGNA-SIRGAS 2018 to COLGVD2023 height (1)»): un metadato del catálogo, no la exactitud absoluta del modelo;
  - **topo-mcp no aplica σζ** y no usa ninguna de estas cifras en un cálculo (ni en U, ni en LoD, ni en RMSEV): solo las informa.
- **Licencia y atribución:** un producto hecho con la rejilla cita el modelo, al IGAC y la licencia: «Modelo de alturas QGeoidCOL2023 del Instituto Geográfico Agustín Codazzi (IGAC), publicado con licencia CC BY 4.0 (Res. IGAC 0515 de 2026)».
- **Datos oficiales del IGAC:** la red de nivelación y los MDT oficiales están en **datum Buenaventura**; el instructivo **IGAC IN-CAR-PC03-03** lo fija como sistema vertical.
- **Diferencia entre marcos:** en Chía y Sopó (dato indicativo, una sola zona), h − ζ(QGeoidCOL2023) queda **+0,3 a +0,4 m** por encima de la H nivelada en Buenaventura. Una «altura sobre el nivel del mar» puede diferir varios decímetros según el marco.
- **A escala nacional** (análisis de la dirección técnica del 2026-10-22, indicativo). Se calcula D = (h − ζ_QGeoidCOL2023) − H_nivelada (Buenaventura, ajuste «2024») en los **6.116 vértices** de la red de control vertical del IGAC que tienen coordenada calculada y altura elipsoidal. ζ se interpola en bilineal en `co_igac_QGeoidCOL2023.tif`. Fuente: servicio REST `redcontrolverticaldeprecision` del IGAC. Los datos por punto no se incluyen en el repositorio: el portal los publica como CC BY 4.0, pero no está confirmado capa por capa. Aquí va solo el resumen.

  | Altura nivelada | n | Mediana de D | NMAD |
  |---|---|---|---|
  | < 200 m | 1688 | +0,04 m | 0,16 |
  | 200–500 m | 887 | +0,18 m | 0,21 |
  | 500–1000 m | 855 | +0,22 m | 0,17 |
  | 1000–1500 m | 738 | +0,26 m | 0,19 |
  | 1500–2000 m | 519 | +0,30 m | 0,18 |
  | 2000–2500 m | 307 | +0,32 m | 0,17 |
  | 2500–3000 m | 842 | +0,43 m | 0,17 |
  | > 3000 m | 140 | +0,43 m | 0,17 |

  - En todo el país, la mediana es +0,21 m y el NMAD 0,26 m; 124 vértices (2 %) difieren más de 2 m y se tratan como atípicos de la red.
  - En la costa Caribe la diferencia es cercana a 0 (de −0,04 a +0,04 m por departamento). En los Andes es de +0,29 a +0,46 m (Bogotá +0,46).
  - D crece con la altura, unos +0,08 m por km. Encaja con alturas niveladas sin una reducción gravimétrica completa, pero eso no está verificado con la documentación del ajuste del IGAC **[NV]**.
- **Cómo lo trata topo-mcp:**
  - cuando una nube o un MDT tienen H en QGeoidCOL2023, `inspect_cloud` y `reproject` avisan: «H en el marco de QGeoidCOL2023 (Res. IGAC 0515/2026); puede diferir varios decímetros de las cotas niveladas IGAC (datum Buenaventura) y de los MDT oficiales; no los mezcle. Diferencia típica frente a cotas niveladas IGAC: ≈ 0 m en la costa, +0,2 a +0,45 m en zona andina (mediana nacional +0,21 m; análisis DT 2026-10-22 con 6.116 vértices IGAC; indicativo)»;
  - además dan la **diferencia esperada** a la altura media de la nube (`diferencia_esperada_frente_a_nivelacion_IGAC`). Sale de interpolar linealmente las medianas de la tabla entre los centros de tramo, con el rótulo «indicativo, no es una transformación» (`vertical.H34_TABLE`, `vertical.h34_expected`);
  - **NUNCA se aplica como corrección:** no hay una transformación oficial entre ambos marcos;
  - con COLGVD2023 en juego, `inspect_cloud` (`heights`), `reproject` (`vertical`, en las dos direcciones) y `check_accuracy` dan el bloque **`modelo_alturas`** (H62): modelo, tipo, norma, nombre de EPSG, licencia y atribución, consistencia con GNSS/nivelación, `sigma_zeta = null` con su nota, `exactitud_epsg_m` con su rótulo y el plazo de transición. Son solo metadatos: los productos no cambian;
  - con un cambio de tipo de altura, `reproject` exige que la caja de la nube quede dentro del área de uso de la operación de PROJ («Colombia - mainland onshore» para QGeoidCOL2023): fuera de ella, PROJ deja Z sin cambiar y sin error, y una nube en parte fuera quedaría convertida a medias (H62, criterio 11);
  - el informe de exactitud declara **siempre** el marco vertical de la comparación, que es el del MDT (H62 paso 2): campo `marco_vertical` en el JSON (MDT, puntos, comparación y operación de PROJ) y línea «Marco vertical: …» en el informe. Con COLGVD2023 en el MDT, la línea es «alturas normales, cuasigeoide QGeoidCOL2023, Res. IGAC 0515/2026»; con un geoide global, añade que no es el datum vertical oficial de Colombia. Si los puntos se transformaron, otra línea da la operación;
  - si el MDT o los puntos están en COLGVD2023, el informe añade la atribución CC BY 4.0. Las cifras de consistencia van solo en el JSON, como información, y nunca entran en RMSEV;
  - con un cambio de tipo de altura, `check_accuracy` exige que **cada punto de chequeo** caiga dentro del área de uso de la operación: fuera, PROJ deja Z sin convertir y el punto saldría como un error grosero falso, que culparía al levantamiento de un fallo de software. Si alguno queda fuera, se detiene antes de evaluar y lista sus id para quitarlos del CSV; no se excluyen solos (§7.2: se listan, no se eliminan).
- **NUNCA se calcula H = h − `Ondula` con el campo de la red pasiva GNSS del IGAC.** Ese campo no es una separación absoluta: difiere −2,96 ± 0,11 m de la ζ de QGeoidCOL2023 en Chía y Sopó, lo que es compatible con un GEOCOL2004 relativo. La anomalía de altura ζ sale de la rejilla `co_igac_QGeoidCOL2023.tif`, mediante PROJ.

---

## 8. Parámetros por perfil de terreno (*presets*)

Convenciones:

- `slope` es la pendiente de SMRF en m/m; *s* es la pendiente dominante del terreno.
- `refine_*` son los parámetros de nuestro refinamiento.
- *k* es el factor de umbral adaptativo propuesto en el punto R2 de la hoja de ruta: umbral efectivo = `refine_threshold` + *k*·*s*·`refine_cell`, con un tope de 0,5 m.

**LiDAR o fotogrametría (H36, 2026-10-23).** El perfil `fotogrametria` se elige solo si la nube no tiene NINGUNA evidencia de LiDAR (`profiles.LIDAR_EVIDENCE`, umbrales fijos):
- ≥ 0,1 % de puntos con varios retornos;
- GpsTime con un rango de más de 0,01 s;
- ≥ 1 % de ángulos de escaneo distintos de 0;
- intensidad no constante y que no sea la luminancia del RGB (|r| < 0,95), porque algunos programas de fotogrametría rellenan la intensidad con el gris de la imagen.

Antes bastaba con tener menos de un 2 % de varios retornos, y así el LiDAR de terreno abierto salía como fotogrametría (19 de 128 ventanas USGS de Grand Teton). Con la regla nueva, 0 de 185 ventanas USGS y todas las nubes DJI LiDAR probadas salen como LiDAR. **H40, limitación abierta (2026-10-23):** posible sesgo positivo NUESTRO en terreno abierto con el perfil `llano`. En D5 (USGS Hawái, n = 29 NVA), nuestra NVA da +2,76 cm, frente a +1,0 de LAZz y +1,2 de DEMz. En B, pasar 19 ventanas de `fotogrametria` a `llano`/`ondulado` (H36) empeoró la NVA de 6,23 a 6,38 cm. Hipótesis: semillas o refinado algo altos sobre pasto bajo. **No se investiga con A, B ni D**, ya vistos. Candidatos para cuando haya datos nuevos: otro proyecto USGS con ≥ 30 NVA en llano, o Sander C.

**Probada con nubes reales (2026-10-23, OpenTopography; datos de prueba de la regla, sin evaluar exactitud):** dos SfM de dron (rancho en Guatemala, 495 k puntos; falla de Elk Lake, 21 M) salen como `fotogrametria`, sin ninguna evidencia. Ambas traen GpsTime con un único valor, intensidad constante a 0, ángulo 0 y un solo retorno. La nube LiDAR de dron del MISMO sitio de Elk Lake sale como LiDAR (`llano`), con las cuatro evidencias: 11,4 % de varios retornos, 673 s de GpsTime, 98,9 % de ángulos ≠ 0 e intensidad variable. **[NV] Queda sin probar una SfM que rellene GpsTime con el tiempo de cada imagen o la intensidad con algo distinto de la luminancia:** con la regla actual saldría como LiDAR.

### 8.1 SMRF

| Perfil | `cell` | `slope` | `window` | `threshold` | `scalar` |
|---|---|---|---|---|---|
| Llano (< 5 %) | 1,0 | 0,05–0,10 | 12–18 | 0,25–0,35 | 1,0 |
| Ondulado (5–20 %) | 1,0 | 0,15 | 18 | 0,4–0,5 | 1,25 |
| Montaña (20–60 %) | 1,0 | 0,3–0,6 | 12–16 | 0,4–0,5 | 1,25 |
| Alta montaña / Andes (> 60 %) | 1,0–1,5 | 0,8–1,2 | 8–12 | 0,4–0,5 | 1,0 |
| Selva densa | 2,0–3,0 | según el relieve | 18–25 | 0,5 | 1,0–1,25 |
| Urbano | 1,0 | 0,15–0,2 | 30–40 | 0,3–0,5 | 1,25 |
| Fotogrametría | 0,5–1,0 | según el relieve | 10–20 | 0,15–0,3 | 1,0 |

Notas a la tabla:

- **Andes:** el `scalar` se baja porque *S* ≈ 1 ya ensancha la banda; con 1,0 la banda queda en unos 1,5 m.
- **Selva densa:** la `cell` debe ser ≥ 1,5 × el espaciado de suelo.
- **Urbano:** el `window` debe ser > la mitad del edificio mayor.
- **Fotogrametría:** submuestrear antes a vóxel de 0,1–0,2 m.

### 8.2 CSF

| Perfil | `resolution` | `rigidness` | `threshold` | `smooth` |
|---|---|---|---|---|
| Llano | 0,5–1,0 | 3 | 0,3 | no |
| Ondulado | 1,0 | 2 | 0,5 | sí |
| Montaña | 0,5–1,0 | 1 | 0,5 | sí |
| Alta montaña / Andes | 0,5 | 1 | 0,5–0,7 | sí |
| Selva densa | 1,5–2,0 | 1–2 | 0,5 | sí |
| Urbano | 0,5–1,0 | 3 | 0,3–0,5 | no |
| Fotogrametría | 0,3–0,5 | 2–3 | 0,2–0,3 | según el relieve |

### 8.3 Refinamiento de topo-mcp

| Perfil | `refine_cell` | `refine_threshold` | *k* | `pit_threshold` |
|---|---|---|---|---|
| Llano | 1,5–2,0 | 0,10–0,15 | 0 | 0,5 |
| Ondulado | 2,0 | 0,15 | 0,1 | 1,0 |
| Montaña | 1,5–2,0 | 0,15 | 0,15–0,25 | 1,0–1,5 (con plano local) |
| Alta montaña / Andes | 1,5 | 0,15–0,2 | 0,25 | 2,0 (con plano local) |
| Selva densa | 3,0–4,0 | 0,25–0,3 | 0,15 | 1,5 |
| Urbano | 2,0 | 0,10–0,15 | 0 | 0,5 |
| Fotogrametría | 1,0 | 0,10 | 0,1 | 0,3–0,5 |

Notas a la tabla:

- La `refine_cell` debe contener 2–3 puntos de suelo: ≈ 1,7/√(densidad de suelo).
- En terreno empinado el umbral sube con la pendiente (*k* > 0), pero el arreglo de fondo es la densificación del punto R3 de la hoja de ruta.
- El valor de `pit_threshold` en montaña y alta montaña supone sustituir la mediana 5×5 por el plano local (punto R2). Con la mediana actual, mantener ≥ *s*·2·`refine_cell` en valles.

### 8.4 Equivalencias comerciales, para comparar

| Perfil | TerraScan (MBS / TA / IA / ID) | lasground | Metashape (ángulo / distancia / celda) |
|---|---|---|---|
| Llano | 30 m / 20–25° / 4° / 0,5 m | `-nature -coarse` | 10° / 0,3 m / 20 m |
| Ondulado | 30 m / 40° / 6° / 1,0 m | `-nature` | 15° / 0,5 m / 30 m |
| Montaña | 30 m / 60–70° / 10° / 1,2 m | `-wilderness -extra_fine` | 20° / 1,0 m / 20 m |
| Alta montaña / Andes | 20–30 m / 75–88° / 10–12° / 1,5 m | `-wilderness -ultra_fine` | 25° / 1,0 m / 15 m |
| Selva densa | 40 m / según el relieve / 6–10° / 1,0 m | `-nature` o `-town` | 15° / 1,0 m / 50 m |
| Urbano | 60–100 m / 88–90° / 6° / 1,0 m | `-city` o `-metro` | 15° / 0,5 m / 50–100 m |
| Fotogrametría | 30 m / según el relieve / 6° / 0,3 m | `-step` 3–5 `-bulge` 0,1–0,3 | 15° / 0,3 m / 30 m |

MBS = *Max building size*, TA = *Terrain angle*, IA = *Iteration angle*, ID = *Iteration distance*. Los valores derivan de las reglas de [T1, L1, L2, M2, A2], no de valores publicados por perfil.

**Otros ajustes por perfil:**

- **Ruido:** ELM con `cell` 5 m y `threshold` 0,5–1,0 en montaña; en urbano y llano se mantiene el valor por defecto.
- **Búfer:** 30 m, o 50–60 m en urbano.
- **Celda del MDT:** según la densidad de suelo, como en [parametros.md](parametros.md).

---

## 9. Comparación con topo-mcp y hoja de ruta priorizada

### 9.1 Dónde estamos

| Capacidad | Comercial | topo-mcp hoy |
|---|---|---|
| Filtro de suelo | PTD iterativo (TerraScan, LAStools, Metashape), morfológico, ML | SMRF, CSF o PMF + envolvente inferior en un solo paso, **sin densificar**. Densificación tipo Axelsson: **EXPERIMENTAL**, vetada en el arnés (R3) |
| Recuperar crestas | *Aggressive* / *Recover ridges* (ArcGIS), `bulge`, ángulos | No: el refinamiento recorta las convexidades |
| Puntos bajos | *Low points* por grupos y en varias pasadas, *Below surface* | ELM con sus valores por defecto + mediana 5×5 en las semillas |
| Teselas y búfer | `lastile -buffer`, *neighbours* | `neighbors`/`buffer_m` **EXPERIMENTAL**: en cuadrantes PNOA, con 50 m el borde iguala al procesamiento completo; sin probar con teselas reales adyacentes |
| Rasgos y ML | Ecos, normales, NDVI, DL en GPU | Planaridad y normales fijas, solo para edificios |
| Agua y puentes | Hidroaplanado, clases 9, 17 y 20 | No hay |
| Control de calidad | RMSE/NVA/VVA contra puntos de control, pasadas, kappa | Huecos, confianza y validación externa PNOA |
| Presets | Escenarios (ArcGIS, CSF, lasground) | Tabla orientativa en `parametros.md` |

### 9.2 Hoja de ruta

Las dependencias marcadas con † no están en el entorno actual (`scikit-learn` y `lightgbm` no se encontraron instalados), pero están disponibles en conda-forge.

**R1. Búfer y reflejo en los bordes, y métricas de banda de borde.**
- **Qué:**
  - leer teselas vecinas (`readers.las` + `filters.crop`) con un búfer *B* (sección 5), procesar y recortar;
  - sin vecinas, reflejar una franja de *B* m en cada borde, marcarla como sintética y descartarla;
  - informar las métricas del interior y del borde por separado.
- **Por qué:** es la causa directa de los errores grandes en los bordes [L4, L6, T5].
- **Impacto esperado:** los errores de borde bajan a nivel del interior. Mejoran el RMSE global y el tipo I en la banda de 30 m; el interior no cambia.
- **Esfuerzo:** S–M.
- **Dependencias:** PDAL, numpy.
- **Riesgos:** memoria (×1,3 por tesela de 1 km con 30 m); el reflejo inventa simetría en laderas con cambio de pendiente justo en el borde. Hay que preferir las vecinas reales.

**R2. Refinamiento robusto: plano local para los pozos y umbral adaptativo a la pendiente.**
- **Qué:**
  - sustituir la mediana 5×5 por un plano robusto, ajustado por mínimos cuadrados con pesos o con la mediana de residuos, sobre las semillas vecinas. Es el criterio de *Below surface* [T3];
  - aplicar el umbral efectivo = `threshold` + *k*·*s*·`cell`, con un tope;
  - exponer *k* y el tipo de prueba de pozos.
- **Por qué:** la mediana marca los thalwegs como pozos, y el umbral fijo rechaza el suelo convexo.
- **Impacto esperado:** tipo I de 12 % a ≈ 8–10 %; tipo II de 3 % a ≈ 3–4 %; menos clase 7 falsa en los cauces.
- **Esfuerzo:** S.
- **Dependencias:** numpy, scipy.
- **Riesgos:** con *k* alto se acepta matorral en ladera, así que hay que calibrar *k* con la PNOA.

**R3. Densificación progresiva tipo Axelsson sobre la envolvente.**
- **Qué:**
  - tras el TIN de semillas, iterar de 3 a 5 veces: aceptar los puntos con *d* ≤ *d*ₘₐₓ y max(αᵢ) ≤ α (α = 4–12° según el perfil), re-triangular, y detenerse cuando la arista sea < `spacing`;
  - reutilizar `scipy.spatial.Delaunay` (`find_simplex`).
- **Por qué:** es el mecanismo que usan TerraScan, LAStools y Metashape [T1, L1, M2, A1]; recupera las crestas sin abrir el umbral.
- **Impacto esperado:** tipo I a ≈ 5–7 %; kappa de 0,86 a ≈ 0,89–0,91; RMSE interior de 0,15 a ≈ 0,12–0,13 m.
- **Medido (2026-10-16):** implementado como `refine_algorithm="axelsson"` (EXPERIMENTAL). Kappa 0,841 / 0,891 en 4512 / 4515, p95 interior 0,270 / 0,255 m, tipo I 11,4 / 7,7 %, pero el suelo falso a más de 1 m se multiplica por 3,8 / 3,5 (veto del arnés). **Sin ganador**: ninguna de las 12 configuraciones del barrido pasa el veto (`bench/README.md`).
- **Esfuerzo:** M.
- **Dependencias:** scipy.
- **Riesgos:** coste: Delaunay de 1–5 M puntos por iteración, unos segundos cada vez. Se puede re-triangular por celdas o en lotes.

**R4. Puntos bajos por grupos (estilo TerraScan *Low points*).**
- **Qué:**
  - detectar grupos de ≤ *N* puntos (*N* = 5–20) que estén más de 0,3–1,0 m por debajo del entorno en un radio de 2–8 m [T2];
  - hacer dos pasadas antes del suelo y una prueba *Below surface* después;
  - ajustar ELM (`cell` 5 m).
- **Por qué:** quedan pozos residuales porque ELM no ve los grupos.
- **Impacto esperado:** desaparecen la mayoría de los pozos y baja la cola del error (p95 y máximo); el efecto en kappa es pequeño.
- **Esfuerzo:** S.
- **Dependencias:** scipy (`cKDTree`).
- **Riesgos:** se pueden marcar fosos, cunetas o bocas de alcantarilla reales. Conviene limitar *N* y revisarlo con vistas.

**R5. Presets por perfil y `auto_ground`.**
- **Qué:**
  - parámetro `terrain_profile` con las tablas de la sección 8;
  - `auto_ground`, que prueba de 3 a 5 configuraciones en una muestra de 200 × 200 m y puntúa por rugosidad del MDT, % de suelo, % de huecos y residuos a la envolvente.
- **Por qué:** los fabricantes resuelven la parametrización con escenarios (ArcGIS, CSF, lasground).
- **Impacto esperado:** robustez entre biomas, más que mejoras en la PNOA.
- **Esfuerzo:** S–M.
- **Dependencias:** ninguna nueva.
- **Riesgos:** una puntuación sin referencia puede premiar el exceso de suavizado.

**R6. Informe de calidad ASPRS/USGS.**
- **Qué:**
  - `validate_dtm` contra puntos de control (≥ 30) o contra un MDT de referencia;
  - sobre la superficie: RMSEz/RMSEᵥ, NVA (1,96·RMSE), VVA (p95 absoluto), sesgo, por clase de pendiente y cobertura, e interior frente a borde;
  - sobre la clasificación: tipo I, II y total, kappa y MCC [R1, U1, U2, U4];
  - Δz contra el TIN de clases 2 y 8, como `lascontrol` [L5].
- **Por qué:** es lo que exige un entregable y lo que permite medir R1 a R4.
- **Esfuerzo:** S.
- **Dependencias:** numpy, scipy, rasterio.
- **Riesgos:** ninguno técnico.

**R7. Árbitro de suelo con *gradient boosting* (sección 6).**
- **Qué:** rasgos de PDAL y numpy + NDVI de la PNOA IRC; modelo entrenado offline con teselas PNOA y guardado con el paquete (unos pocos MB).
- **Por qué:** es la vía de "IA aplicada" viable en CPU. El RF con HAG, ecos y rasgos geométricos es una base sólida en la literatura [R4, R5, R6].
- **Impacto esperado:** kappa ≈ 0,90–0,93 si las etiquetas PNOA son coherentes (a verificar), y sobre todo menos tipo II en el matorral.
- **Esfuerzo:** M–L.
- **Dependencias:** `scikit-learn`† o `lightgbm`†, PDAL `filters.covariancefeatures`.
- **Riesgos:**
  - el ruido de las etiquetas;
  - el desplazamiento de dominio a Colombia (densidad, especies), que exige reentrenar con unas pocas teselas corregidas;
  - el NDVI solo existe si la nube trae NIR.

**R8. Edificios y líneas eléctricas mejorados.**
- **Qué:**
  - en edificios: área real de la huella (casco cóncavo con `shapely`), ecos *only*, NDVI y *Z tolerance* configurable [T4];
  - en líneas eléctricas: linealidad + HAG + RANSAC.
- **Impacto:** la calidad sobre el suelo; afecta poco a la validación del MDT.
- **Esfuerzo:** M.
- **Dependencias:** shapely, PDAL.
- **Riesgos:** con baja densidad los techos se fragmentan.

**R9. Agua, hidroaplanado y puentes.**
- **Qué:**
  - agua (clase 9): huecos sin retornos o con intensidad muy baja dentro de la huella, y NDVI;
  - hidroaplanado con líneas de quiebre: cuerpos de 0,8 ha o más y ríos de 30 m o más, y clase 20 cerca de las orillas [U3].
- **Impacto:** cumplimiento del USGS LBS y llanuras inundables y manglares realistas.
- **Esfuerzo:** M–L.
- **Dependencias:** GDAL, shapely.
- **Riesgos:** la delimitación automática del agua bajo vegetación.

**R10 (exploratorio). Aprendizaje profundo con Myria3D/FRACTAL.**
- **Qué:** probar la inferencia en CPU sobre la PNOA y medir el tiempo y el IoU.
- **Esfuerzo:** L.
- **Dependencias:** PyTorch y PyG, con instalación en Windows incierta.
- **Riesgos:** el modelo se entrenó con 40 pts/m² frente a 0,5–4 de la PNOA [D2, N1]; la licencia Etalab 2.0 (compatible, con atribución).
- **Cuándo:** solo después de R7.

**Orden sugerido:** R6 → R1 → R2 → R4 → R3 → R5 → R7 → R8 → R9 → R10. R6 va primero porque sin él no se puede medir el resto. R1 y R2 son las mejoras de menor esfuerzo y mayor efecto en las métricas actuales.

---

## 10. Fuentes

**Terrasolid y GeoCue**
- [T1] Terrasolid, *TerraScan User Guide – Ground*. https://terrasolid.com/guides/tscan/crground.html
- [T2] Terrasolid, *TerraScan – Low points*. https://terrasolid.com/guides/tscan/crlowpoints.html
- [T3] Terrasolid, *TerraScan – Below surface*. https://terrasolid.com/guides/tscan/crbelowsurface.html
- [T4] Terrasolid, *TerraScan – Buildings*. https://terrasolid.com/guides/tscan/crbuildings.html
- [T5] GeoCue, *Using Neighbours when Running Macros*. https://support.geocue.com/using-neighbours-when-running-macros/

**Algoritmos PTD**
- [A1] Axelsson, P. (2000). *DEM generation from laser scanner data using adaptive TIN models*. IAPRS XXXIII-B4, 110–117. https://www.isprs.org/proceedings/xxxiii/congress/part4/111_xxxiii-part4.pdf
- [A2] lidR, *ptd: Progressive TIN Densification*. https://www.rdocumentation.org/packages/lidR/versions/4.3.0/topics/ptd

**LAStools (rapidlasso)**
- [L1] *lasground README*. https://raw.githubusercontent.com/LAStools/LAStools/master/bin/lasground_README.md
- [L2] *lasground_new README*. https://raw.githubusercontent.com/LAStools/LAStools/master/bin/lasground_new_README.md
- [L3] *lasnoise README*. https://raw.githubusercontent.com/LAStools/LAStools/master/bin/lasnoise_README.md
- [L4] rapidlasso, *Use buffers when processing LiDAR in tiles*. https://rapidlasso.de/use-buffers-when-processing-lidar-in-tiles/
- [L5] *lascontrol README*. https://raw.githubusercontent.com/LAStools/LAStools/master/bin/lascontrol_README.md
- [L6] *lastile README*. https://raw.githubusercontent.com/LAStools/LAStools/master/bin/lastile_README.md

**Otros fabricantes**
- [G1] Blue Marble, *Automatic Ground Classification* (Global Mapper Pro). https://www.bluemarblegeo.com/knowledgebase/global-mapper/Pro/AutoClassification_Ground.htm
- [G2] Blue Marble, *Troubleshooting lidar ground classification*. https://www.bluemarblegeo.com/troubleshooting-lidar-ground-classification/
- [M1] Agisoft, *Metashape Java API – ClassifyGroundPoints*. https://download.agisoft.com/metashape-java-api/latest/com/agisoft/metashape/tasks/ClassifyGroundPoints.html
- [M2] Agisoft, *PhotoScan Tutorial: Classification and DTM*. https://faculty.wallin.wwu.edu/esci497_uas/readings/agisoft/PS_1.1%20-Tutorial%20(IL)%20-%20Classification%20and%20DTM.pdf
- [P1] Pix4D, *Point cloud classification* (support). https://support.pix4d.com/hc/en-us/articles/115004864586
- [TB1] Trimble, *TBC Does That: Extract ground surface from point clouds*. https://geospatialresources.trimble.com/blog/tbc-does-that-1-extract-ground-surface-from-point-clouds
- [TB2] Trimble Community, *Point cloud classification and extraction tools advancements*. https://community.trimble.com/discussion/point-cloud-classification-and-extraction-tools-advancements
- [E1] Esri, *Classify LAS Ground (3D Analyst)*. https://doc.esri.com/en/arcgis-pro/latest/tool-reference/3d-analyst/classify-las-ground.html
- [E2] Esri, *Train a deep learning model for point cloud classification*. https://doc.esri.com/en/arcgis-pro/latest/help/data/las-dataset/train-a-point-cloud-model-with-deep-learning.html
- [E3] Esri, *Introduction to Building Point Classification* (pretrained model). https://doc.arcgis.com/en/pretrained-models/latest/point-cloud/introduction-to-building-point-classification.htm
- [LC1] Leica, *Cyclone 3DR – Auto-Classification Workflows*. https://rcdocs.leica-geosystems.com/cyclone-3dr/2026.1/cyclone-3dr-auto-classification-workflows

**PDAL, SMRF y CSF**
- [S1] PDAL, *filters.smrf*. https://pdal.io/en/stable/stages/filters.smrf.html
- [S2] Pingel, T., Clarke, K., McBride, W. (2013). *An improved simple morphological filter for the terrain classification of airborne LIDAR data*. ISPRS J. 77:21–30. https://doi.org/10.1016/j.isprsjprs.2012.12.002
- [S3] Zhang, W. et al. (2016). *An Easy-to-Use Airborne LiDAR Data Filtering Method Based on Cloth Simulation*. Remote Sensing 8(6):501. https://www.mdpi.com/2072-4292/8/6/501; PDAL *filters.csf*: https://pdal.io/en/stable/stages/filters.csf.html
- [S4] CloudCompare, *CSF (plugin)*. https://cloudcompare.org/doc/wiki/index.php/CSF_(plugin)
- [S5] PDAL, *filters.elm* (Chen et al. 2012). https://pdal.io/en/stable/stages/filters.elm.html
- [S6] PDAL, *filters.covariancefeatures*. https://pdal.io/en/stable/stages/filters.covariancefeatures.html

**USGS y ASPRS**
- [U1] USGS, *Topographic Data Quality Levels (QLs)*. https://www.usgs.gov/3d-elevation-program/topographic-data-quality-levels-qls
- [U2] USGS, *Adopt Updated Accuracy Standards*. https://www.usgs.gov/ngp-standards-and-specifications/adopt-updated-accuracy-standards
- [U3] USGS, *Lidar Base Specification – Digital Elevation Model Surface (hydro-flattening)*. https://www.usgs.gov/ngp-standards-and-specifications/lidar-base-specification-digital-elevation-model-surface
- [U4] USGS, *Lidar Base Specification – Data Processing and Handling Requirements*. https://www.usgs.gov/core-science-systems/ngp/ss/lidar-base-specification-data-processing-and-handling-requirements
- [U5] LIDAR Magazine, *The ASPRS Positional Accuracy Standards, Edition 2*. https://lidarmag.com/2023/10/06/the-asprs-positional-accuracy-standards-edition-2/
- [U6] USGS, *Bias-Corrected Topobathymetric Elevation Model for South Florida, 2018* (LEAN). https://www.sciencebase.gov/catalog/item/64236d0cd34e370832fd38e1; Collier County: https://data.usgs.gov/datacatalog/data/USGS:5d8a4c14e4b0c4f70d0ae668

**Literatura de filtrado y clasificación**
- [R1] Sithole, G., Vosselman, G. (2004). *Experimental comparison of filter algorithms for bare-Earth extraction from airborne laser scanning point clouds*. ISPRS J. 59:85–101. https://doi.org/10.1016/j.isprsjprs.2004.05.004
- [R2] Montealegre, A., Lamelas, M., de la Riva, J. (2015). *A comparison of open-source LiDAR filtering algorithms in a Mediterranean forest environment*. IEEE JSTARS 8:4072–4085. https://zaguan.unizar.es/record/65619
- [R3] Klápště, P. et al. (2020). *Sensitivity analysis of parameters and contrasting performance of ground filtering algorithms with UAV photogrammetry-based and LiDAR point clouds*. IJDE 13(12). https://www.fzp.czu.cz/en/r-9409-science-research/r-9674-leading-research-groups/r-12318-spatial-science-in-ecology-and-environment/r-12302-team-news/publication-on-sensitivity-analysis-of-parameters-and-contra.html
- [R4] Chehata, N., Guo, L., Mallet, C. (2009). *Airborne Lidar Feature Selection for Urban Classification Using Random Forests*. IAPRS XXXVIII-3/W8. https://www.isprs.org/proceedings/XXXVIII/3-W8/papers/207_laserscanning09.pdf
- [R5] Weinmann, M. et al. (2015). *Semantic point cloud interpretation based on optimal neighborhoods, relevant features and efficient classifiers*. ISPRS J. 105:286–304. https://portal.fis.tum.de/en/publications/semantic-point-cloud-interpretation-based-on-optimal-neighborhood/
- [R6] Hackel, T., Wegner, J., Schindler, K. (2016). *Fast semantic segmentation of 3D point clouds with strongly varying density*. ISPRS Annals III-3:177–184. https://isprs-annals.copernicus.org/articles/III-3/177/2016/
- [R7] Leitold, V. et al. (2015). *Airborne lidar-based estimates of tropical forest structure in complex terrain: opportunities and trade-offs for REDD+*. Carbon Balance Manag. 10:3. https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4320300/

**Aprendizaje profundo y conjuntos de datos**
- [D1] IGNF, *Myria3D*. https://github.com/IGNF/myria3d
- [D2] IGNF, *FRACTAL-LidarHD_7cl_randlanet* (model card) y *FRACTAL* (arXiv 2405.04634). https://huggingface.co/IGNF/FRACTAL-LidarHD_7cl_randlanet; https://arxiv.org/abs/2405.04634
- [D3] isl-org, *Open3D-ML*. https://github.com/isl-org/Open3D-ML
- [D4] Varney, N. et al. (2020). *DALES: A Large-scale Aerial LiDAR Data Set for Semantic Segmentation*. https://arxiv.org/abs/2004.11985

**PNOA e IGAC**
- [N1] IGN, *Estado actual del Proyecto PNOA LiDAR y proyectos futuros* (2020). https://www.fedo.org/web/ficheros/cartografia/escuela/clinics/2020/01-IGN-Estado-actual-del-Proyecto-PNOA-LIDAR-y-proyectos-futuros.pdf
- [N2] IGN, *Estado actual y futuras actuaciones del programa PNOA LiDAR*. https://geogra.uah.es/tallergtif/wp-content/uploads/2018/11/Estado-actual-y-futuras-actuaciones-del-programa-PNOA-LIDAR.pdf
- [N3] IGAC, *Resolución No. 529 de 2020* (y 471 de 2020). https://www.igac.gov.co/transparencia-y-acceso-a-la-informacion-publica/normograma/resolucion-no-529-de-2020
