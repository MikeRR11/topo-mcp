# topo-mcp

[![Pruebas](https://github.com/MikeRR11/topo-mcp/actions/workflows/pruebas.yml/badge.svg)](https://github.com/MikeRR11/topo-mcp/actions/workflows/pruebas.yml)
[![Licencia: GPL v3+](https://img.shields.io/badge/licencia-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**Procesamiento topográfico de nubes de puntos con lenguaje natural.**

*[Read the summary in English](README.en.md).*

**Versión actual: 0.5.0** (2026-12-14). Lee sus [salvedades](#salvedades-de-la-versión-050) antes de usar los entregables para CAD.

`topo-mcp` es un servidor [MCP (Model Context Protocol)](https://modelcontextprotocol.io) que permite a Claude limpiar, clasificar y medir nubes LiDAR o fotogramétricas, y generar con ellas MDT y curvas de nivel. Trabaja sobre motores open source probados: **PDAL**, **GDAL**, rasterio y SciPy.

En lugar de recorrer menús, se describe la tarea:

> "Limpia el ruido de `levantamiento.laz`, clasifica el suelo, revisa los huecos y genera un MDT a 0,5 m con curvas cada metro en DXF."

Claude elige las herramientas, ajusta los parámetros al terreno, revisa los resultados con imágenes y métricas, e itera hasta que el producto es aceptable. Todo queda registrado y es reproducible.

<p align="center">
  <img src="docs/img/mdt_curvas.png" width="48%" alt="MDT con curvas de nivel generalizadas">
  <img src="docs/img/mapa_huecos.png" width="48%" alt="Mapa de huecos por causa">
</p>
<p align="center"><em>Izquierda: MDT con curvas generalizadas. Derecha: diagnóstico de huecos (lago, bosque denso, edificación).</em></p>

---

## Qué hace

| Etapa | Capacidades |
|---|---|
| **Exploración** | Metadatos, CRS, densidad y espaciado, conteo por clase ASPRS, vistas en planta, frontal y lateral |
| **Preparación** | Asignar o transformar el CRS (incluso compuestos con geoide: requiere la rejilla de PROJ y, si falta, se detiene; el tipo de altura de la nube no se detecta, hay que declararlo), limpiar ruido (estadístico, radio, ELM), submuestrear, recortar por rectángulo, polígono o cota, unir, convertir a LAZ/LAS/COPC/CSV/PLY |
| **Clasificación** | Suelo con SMRF, CSF o PMF; vegetación baja, media y alta por altura sobre el terreno; edificaciones por planaridad y agrupamiento de objetos |
| **Superficies** | MDT por TIN o IDW, MDS, modelo de alturas (CHM), imagen de intensidad; líneas de quiebre 3D medidas en campo (bordes de vía, cunetas, crestas, pies de talud) impuestas en el MDT TIN, con salvaguarda del datum vertical (`breaklines`) |
| **Calidad del MDT** | Diagnóstico de huecos por causa, máscara de vacíos grandes, ráster de confianza, despike y suavizado con tope de cambio vertical; al reclasificar una nube que ya trae suelo, aviso W7 donde nuestro suelo contradice al de la entrada |
| **Exactitud** | `check_accuracy`: exactitud vertical absoluta del MDT contra puntos de chequeo GNSS según ASPRS 2.ª ed. (2023): NVA con aprobado o rechazo, VVA tal como resulta, RMSEV con el error del levantamiento, sesgo, errores groseros listados (no eliminados), pendiente ≤ 10 % y frase de informe de la §7.15.1 |
| **Productos** | Curvas 3D maestras e intermedias generalizadas (GPKG, DXF, SHP); con `dxf_style='civil3d'`, el DXF va listo para Civil 3D (capas con color y grosor, bucles cerrados, rótulos de cota sobre las maestras, cabecera métrica), verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas) y sin probar todavía en Civil 3D; superficie TIN en LandXML 1.2 (`export_surface`, o `surface_format='landxml'` en `process_terrain`), simplificada con tolerancia vertical garantizada en todo punto (0,05 m por defecto) y con el contorno y los huecos del MDT, verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a ≤ la tolerancia; ArcGIS no toma el CRS del archivo); sin probar todavía en Civil 3D; perfiles longitudinales; eje con abscisado (K0+000), perfil y secciones transversales (`cross_sections`: CSV, GPKG y DXF con la planta y las secciones, sin probar todavía en Civil 3D); con rasante y sección típica, chaflanes, áreas de corte y relleno y volumen por áreas extremas, con su incertidumbre; volúmenes de corte y relleno (`compute_volume`: con polígono, cada celda del borde cuenta por la fracción de su área dentro, y se informan el área exacta del polígono y la ponderada; con la σ de cada superficie, ± su incertidumbre, u y U95), diferencias entre superficies (con nivel de detección LoD95) |
| **Trazabilidad** | Registro de cada operación (parámetros, pipeline PDAL, insumos, productos, tiempo) |

Hay 36 herramientas en total; la referencia completa está en [docs/herramientas.md](docs/herramientas.md).

## Principios

- **Los originales no se tocan.** Los productos se escriben en `<carpeta del insumo>/topo_out/` y nunca se sobrescriben.
- **El CRS no se supone.** Si falta o está en coordenadas geográficas, las operaciones métricas se detienen y se pregunta.
- **Nada se inventa en silencio.** Los vacíos grandes del MDT se enmascaran o se declaran; cada celda tiene su distancia al dato real.
- **Se verifica antes de entregar.** Las herramientas devuelven imágenes y métricas para que Claude y el usuario validen cada paso.
- **Es reproducible.** `topo_out/jobs.jsonl` guarda exactamente qué se hizo y con qué parámetros.

## Inicio rápido

Requisitos: [Miniforge](https://github.com/conda-forge/miniforge) (en Windows: `winget install CondaForge.Miniforge3`) y Claude Code o Claude Desktop.

```bash
git clone https://github.com/MikeRR11/topo-mcp.git
cd topo-mcp
conda env create -f environment.yml      # PDAL, GDAL, etc. e instala topo-mcp
conda activate nubes
topo-mcp-setup check                     # verifica dependencias y que el servidor arranca
topo-mcp-setup code                      # registra en Claude Code
topo-mcp-setup desktop --wait --relaunch # registra en Claude Desktop (ciérralo desde la bandeja)
```

Después abre un chat nuevo y pide, por ejemplo:

> "Inspecciona `sample_data/terreno.laz` y ejecuta el flujo completo con MDT a 1 m y curvas cada 2 m."

Otros sistemas operativos y la solución de problemas están en [docs/instalacion.md](docs/instalacion.md).

**Skill para Claude Code.** El repositorio trae la skill [`topografia-nubes`](.claude/skills/topografia-nubes/SKILL.md), con el flujo recomendado y sus reglas (no suponer el CRS ni el datum vertical, declarar lo interpolado). Claude Code la carga sola dentro de esta carpeta; para usarla en las carpetas de tus proyectos, copia la carpeta `topografia-nubes` a `~/.claude/skills/`.

**Entorno exacto de la versión 0.5.0** (Windows): en lugar de `environment.yml`, que no fija versiones, puedes recrear el entorno con el que se validó:

```bash
conda env create -n nubes -f entorno/nubes-0.5.0.yml
conda activate nubes
pip install -e .
```

## Salvedades de la versión 0.5.0

Están en detalle al principio de la sección 0.5.0 del [CHANGELOG](CHANGELOG.md). En resumen:
- **Formatos para Civil 3D sin probar en Civil 3D real.** El DXF de curvas, el LandXML, el DXF de secciones y el DXF y el PNEZD de cotas solo se han leído con ArcGIS Pro 3.2 y OGR.
- **Licencia GPL-3.0-or-later** (ver [LICENSE](LICENSE) y [CITATION.cff](CITATION.cff)).
- **Integración continua** en `.github/workflows/pruebas.yml`; esta nota no garantiza su estado.
- **La DLL de Rust hay que compilarla** para el LandXML ([docs/instalacion.md](docs/instalacion.md)).
- **Sin validación de exactitud absoluta con datos colombianos.**
- **Registro entre épocas (H69):** probado en dos pares reales de dron LiDAR sin zonas estables duras. En el par con control GNSS en las dos fechas, el Δz del registro difirió 3–4 cm del control porque las zonas tenían vegetación. El aviso de contaminación no detecta un cambio extendido en todas las zonas estables: lo revela un σ_MAD grande frente a la exactitud del MDT. Falta validarlo con zonas duras (losas, vías asfaltadas, roca) y con control en las dos fechas.
- **Limitaciones conocidas sin corregir:** H45/H46, H54 y H30 (ver [Limitaciones conocidas](#limitaciones-conocidas)).
- Las ramas locales `v0.5` y `v0.5-zonas` no tienen relación con esta versión.

## Ejemplos de uso

```text
Inspecciona sample_data/terreno.laz y dime si sirve para un MDT a 0,5 m.
Clasifica el suelo; es terreno montañoso con vegetación densa.
Analiza los huecos de suelo antes de generar el MDT.
Genera el MDT a 1 m, enmascara los vacíos grandes y saca curvas cada 2 m en DXF.
Quita los picos del MDT sin mover ninguna celda más de 5 cm.
Calcula el volumen del acopio dentro de este polígono respecto a la cota 1502.
Compara el MDT de enero con el de marzo e ignora cambios menores a 10 cm.
```

El flujo guiado recomendado, con los puntos en que el usuario decide, está en [docs/flujo-de-trabajo.md](docs/flujo-de-trabajo.md).

## Documentación

| Documento | Contenido |
|---|---|
| [Instalación](docs/instalacion.md) | Entorno conda, conexión con Claude Code y Desktop, variables, problemas frecuentes |
| [Flujo de trabajo](docs/flujo-de-trabajo.md) | Proceso guiado de principio a fin, modos de trabajo y combinación con CloudCompare/QGIS |
| [Guía de parámetros](docs/parametros.md) | Cómo elegir parámetros según terreno, densidad y producto |
| [Referencia de herramientas](docs/herramientas.md) | Las 36 herramientas con sus parámetros y valores por defecto (generada desde el código) |
| [Arquitectura](docs/arquitectura.md) | Módulos, diseño de seguridad, cómo agregar herramientas y pruebas |
| [Cambios](CHANGELOG.md) | Historial de versiones |

## Estructura

```text
topo-mcp/
├── topo_mcp/
│   ├── server.py        # Herramientas MCP (punto de entrada)
│   ├── pdal_engine.py   # Validación y ejecución de pipelines PDAL, CRS, metadatos
│   ├── terrain.py       # Curvas, perfiles, volúmenes, diferencias
│   ├── landxml.py       # Superficie TIN en LandXML 1.2 (export_surface)
│   ├── sections.py      # Eje, abscisado, perfil y secciones transversales (cross_sections)
│   ├── core.py          # Carga del núcleo Rust topo_core (ctypes)
│   ├── quality.py       # Huecos, confianza, despike y suavizado
│   ├── render.py        # Vistas PNG de nubes, rásters, huecos y perfiles
│   ├── viewers.py       # Apertura en QGIS / CloudCompare
│   ├── workspace.py     # Rutas de salida, no sobrescritura, registro de trabajos
│   ├── setup_claude.py  # Comando topo-mcp-setup: comprobación y registro en Claude
│   └── env.py           # Variables GDAL/PROJ/PDAL sin activar conda
├── rust/topo_core/      # Núcleo de cálculo en Rust (interfaz C, sin crates): TIN y su verificación
├── tests/               # Pruebas de extremo a extremo y generador de datos sintéticos
├── scripts/             # Utilidades (referencia de herramientas, compilación del núcleo)
├── sample_data/         # Nubes sintéticas de ejemplo (EPSG:9377)
├── docs/                # Documentación
├── environment.yml      # Entorno conda completo
└── pyproject.toml       # Paquete y comandos (topo-mcp, topo-mcp-setup)
```

## Validación

> **Concordancia con la clasificación del CNIG o de los autores, NO exactitud absoluta.** Sin certificación ASPRS hasta tener ≥ 30 puntos GNSS de chequeo independientes. La herramienta para medirla, `check_accuracy`, ya está disponible y probada con datos sintéticos.

Clasificación de suelo y MDT a 1 m frente a la referencia, con el flujo por defecto (`clean_noise` → `classify_ground` → `create_surface`). Detalle y método en [`bench/README.md`](bench/README.md).

**Calibración** (línea base oficial `bench/results/20261026_095616_actual.json`, candidato v0.4.1; en 4512 cambia por H42-c y H44, el resto al bit frente a `20261020_120850`):

| Tesela PNOA | Terreno (perfil) | Kappa | Tipo I | Tipo II | MDT, celdas medidas p95 | MDT, celdas interpoladas p95 |
|---|---|---|---|---|---|---|
| 260-4512 (Cataluña 2021) | montaña con bosque (`montana`) | 0,834 | 16,1 % | 2,8 % | 0,170 m | 0,619 m |
| 260-4515 (Cataluña 2021) | montaña con bosque (`montana`) | 0,867 | 13,5 % | 2,0 % | 0,167 m | 1,306 m |
| 714-4667 (Aragón 2023) | periurbano llano (`llano`) | 0,768 | 5,4 % | 1,1 % | 0,032 m | 0,538 m |
| 671-4614 (Aragón 2023) | periurbano llano (`llano`) | 0,787 | 10,6 % | 1,0 % | 0,044 m | 0,638 m |
| 300-4610 (Cataluña 2022) | llano (`llano`) | 0,766 | 15,7 % | 1,0 % | 0,084 m | 0,533 m |

**Pruebas independientes** (cada una se corrió una sola vez, con variantes declaradas de antemano; V1 = flujo por defecto):

| Tesela | Terreno | Kappa | Tipo I | Tipo II | Medidas p95 | Interpoladas p95 |
|---|---|---|---|---|---|---|
| 671-4614, Zaragoza (2026-10-16) | periurbano llano | 0,787 | 10,6 % | 1,0 % | 0,044 m | 0,638 m |
| 299-4610, Lleida (2026-10-19) | llano agrícola | 0,666 | 18,0 % | 1,6 % | 0,091 m | 0,638 m |
| 324-4611, Mollerussa (2026-10-20) | urbano (24,7 % de edificios) | 0,792 | 13,0 % | 0,4 % | 0,107 m | 0,833 m |

*Zaragoza pasó después a ser tesela de calibración de llano.*

**Datos de dron DJI** (OpenTopography; concordancia con la clasificación y los MDT de los autores, sin GNSS independiente):

| Prueba | Resultado |
|---|---|
| T1, StREAM Lab L1 2024 (escala) | La guardia de RAM se niega en 0,1 s con la nube completa (134 M de puntos); un recorte de 39 M de puntos se procesa con 318 B/punto |
| T2, clasificación frente a los autores | Tipo I del 62 % (el mínimo por celda se hunde con ~1500 pts/m², H32); el suelo extra está al 99,9 % a ≤ 0,3 m de su MDT |
| T3, MDT 2024 (con hojas) frente al MDT 2026 de los autores (sin hojas) | Celdas medidas: sesgo −0,8 mm, NMAD 3,9 cm, p95 8,0 cm |
| T4, Eaton L2 (ladera quemada) | Perfil `montana`; 77 % de celdas medidas, 46 zonas `escarpe_revision` |
| StREAM Lab L1 2026 (sin hojas) | Tipo I del 58 %; celdas medidas p95 8,6 cm frente al MDT 2026 de los autores |

**Proyecto colombiano** (LiDAR aerotransportado entregado por un proveedor; publicado sin nombres por decisión del usuario; prueba independiente de un solo uso con el código `2516e10`, `process_terrain` con `ground='reclassify'` y MDT a 1 m):

| Proyecto | Resultado |
|---|---|
| Proyecto andino colombiano S (LiDAR aerotransportado de ~6 pts/m², 2.550–3.170 m; 20 teselas de prueba, 13,9 km²) | Kappa **0,943**, tipo I 3,8 %, tipo II 1,3 % (no suelo = clases 3–5). MDT por bloques de 10 m: celdas medidas p95 **0,20 m** (mediana +2,6 cm, NMAD 5,3 cm); interpoladas p95 3,19 m; **9,3 % de los bloques > 1 m (23,3 % de los interpolados)**. **0 bloques > 20 m.** De 750 bloques > 5 m (máximo 11,0 m), 744 tienen aviso espacial (`escarpe_revision` o hueco interpolado en `*_huecos.gpkg`) y **6 SIN aviso** (5,5–11,0 m, interpolados; H54). El aviso W7, posterior (H55), marca los 6 |

- **Es CONCORDANCIA, no exactitud.** La referencia es el MDT de 10 m del proveedor, derivado de la misma nube, y no hay puntos de chequeo GNSS. Las alturas no son elipsoidales: son sobre el nivel del mar, con el marco vertical sin determinar.
- **Kappa < 0,70 en 5 teselas de terreno abierto** (de 0,25 a 0,67). Es un efecto de prevalencia: la referencia casi no tiene vegetación clasificada (clases 3–5) en ellas. Su tipo I (1,9–7,4 %) y su tipo II (≤ 0,45 %) son como los del resto.
- **Salvedad de la clase 1:** el proveedor deja sin clasificar (clase 1) entre el 31 y el 67 % de los puntos de cada tesela, y nosotros marcamos como suelo entre el 40 y el 89 % de ellos. Si la clase 1 cuenta como no suelo, el tipo II sube al **45,7 %** y kappa baja a **0,38**.
- El +2,6 cm de mediana frente al MDT del proveedor es coherente con H47, pero no es una prueba de sesgo: no hay puntos NVA.

## Exactitud absoluta con datos abiertos

> Primeras medidas de exactitud **ABSOLUTA** (ASPRS 2.ª ed., `check_accuracy`) frente a puntos GNSS de chequeo publicados con los datos. **No son certificables:** el error del propio levantamiento de chequeo (RMSEV2) no consta, así que se informa RMSEV1. Las NVA están, por norma (§7.12), en pendiente ≤ 10 %: **no dicen nada de escarpes** (H15). Son proyectos de EE. UU. y Noruega: **no certifican Colombia**. Protocolo, criterios declarados antes de correr y detalle en [`bench/README.md`](bench/README.md).

**USGS 3DEP, LiDAR aéreo.** El MDT de topo-mcp sale de la nube reclasificada desde cero, a 0,5 m, en ventanas alrededor de los puntos. Se compara con el DEM oficial del USGS en los mismos puntos:

| Proyecto | NVA: n, RMSEV1 nuestro / DEM USGS | VVA: n, RMSEV1 nuestro / DEM USGS | Observaciones |
|---|---|---|---|
| A, `CO_CameronPeakWildfire_2021_D21` (Colorado) | 55; **4,37** / 4,94 cm | 45; **5,73** / 6,08 cm | Sin errores groseros; «no certificable (RMSEV2 desconocido)» |
| B, `WY_GrandTetonNP_D22` (Wyoming); resultado oficial de `63725bd` | 94; **6,23** / 6,10 cm | 71; **9,03** / 9,45 cm | Un error grosero (+33 cm) que también tienen la nube y el DEM del USGS: indeterminado, se mantiene. El sesgo de la VVA (+6 cm) está en los datos. «No certificable». Con la regla de perfil H36, la NVA da 6,38 cm (informativo) |
| **D**, `HI_NOAAMauiOahu_2020_B20` (Hawái, tropical; prueba independiente de un solo uso con el código candidato `8f14646`) | 148; **6,98** / 7,15 cm (sesgo +0,56) | 114; **14,33** / 15,89 cm | Tres errores groseros en la VVA (+34 a +46 cm), también en la nube y el DEM del USGS: listados, no eliminados. El sesgo de la VVA (+9,3 cm) está en los datos. «No certificable» |
| **E**, `IA_NorthCentral_2020_D20` (Iowa, llano agrícola; prueba independiente de un solo uso con la v0.4.0 publicada, `4d62cb7`) | 357; **703,91** / 3,74 cm: **NO CUMPLE** por 1 error grosero de la herramienta (NVA355, −133 m, H42). Sin NVA355: 3,54 cm (solo diagnóstico) | 250; **6,21** / 6,92 cm, sin alarma | **3/610 puntos no evaluables (H41).** Un error grosero en la VVA (+45 cm), también en la nube y el DEM del USGS. H40 rechazado. «No certificable» |
| **F**, `IA_WesternIA_2020_D21` (Iowa occidental, dos husos UTM; prueba independiente de un solo uso con el código `cd7b297`, v0.4.1) | 232; **3,97** / 4,54 cm (sesgo −0,04) | 162; **7,90** / 8,63 cm (sesgo +2,50), sin alarma | 394 puntos; VVA1515 no evaluable (sin nube). Un error grosero en la VVA (VVA1410, +48 cm), de los datos: la nube del USGS da +65 y su DEM +59. «No certificable» |
| **H**, `WA_KingCounty_2021_B21` (King County, Washington; bosque templado de coníferas de la llanura de Puget; prueba independiente de un solo uso con la v0.4.1 tal cual) | 58; **3,77** / 3,29 cm (sesgo +2,21, IC 95 % +1,40 a +3,02; DEM +0,35) | 39; **11,15** / 10,99 cm en los mismos 39 puntos (12,02 con TG010), sin alarma (TG010 sin cota nuestra: hueco enmascarado) | Un error grosero en la VVA (TG001, +38,1 cm): listado, no eliminado. 52 puntos sin nube (ver abajo). «No certificable» |

- Nuestro MDT está al nivel de la nube publicada (RMSEV1 de la propia nube del USGS: 4,98 cm en A, 6,28 en B, 7,07 en D). No «mejora» la medición: la limita la nube.
- **D se evalúa como un solo proyecto** (148 NVA y 114 VVA, como estaba declarado antes de la corrida). Por huso UTM, solo por el CRS:
  - D4 (UTM 4N, 119 NVA): NVA 7,21 / 7,48 cm, sesgo +0,03; VVA 14,83 / 16,40 cm.
  - **D5 (UTM 5N, n = 29 < 30): sesgo de la NVA +2,76 cm, ≥ 25 % de X; LAZz +1,0 y DEMz +1,2.** NVA 5,95 / 5,55 cm; VVA 12,30 / 13,81 cm. Por sí sola no es una prueba válida (§7.13), pero ese sesgo es en parte nuestro: ver H47 en las limitaciones.
- Perfiles elegidos en D con la regla H36: llano, ondulado y montaña; ninguna ventana como fotogrametría.
- **F, con la v0.4.1** (390 ventanas de 150 m; criterios declarados antes de abrir):
  - **H41b validado con datos naturales:** las 9 ventanas en las que la v0.4.0 elegía `alta_montana` (CSF) por ruido bajo pasan a llano u ondulado, y 10 de las 11 ventanas con perfil discrepante coinciden con el de la nube sin ruido.
  - 0 abortos. H41a (retornos inválidos) no aparece en F: solo está validado de forma sintética.
  - Criterio de ruido (e'): 28 celdas en 12 ventanas con ruido bajo somero tomado como suelo (H30, ver las limitaciones), idéntico a la v0.4.0. Se dispensó por decisión del usuario.
- **E, tal como resulta:** la NVA no cumple los criterios 1 y 2 por un solo punto. NVA355 no se elimina; la cifra sin él (3,54 cm frente a 3,74 del DEM) es solo diagnóstico.
  - **Causa, nuestra (H42):** la ventana 302 trae 1915 puntos de ruido bajo, entre ~100 y 180 m bajo el suelo, que el USGS ya marcó como clases 7 y 18. Reclasificada desde cero, el perfil automático la toma por `alta_montana`, CSF toma ese ruido como suelo y el MDT queda 133 m por debajo, **sin aviso**. Otras 6 ventanas de Iowa salieron `alta_montana` por la misma causa, sin error grosero en sus puntos.
  - **3/610 puntos no evaluables (H41):** en 3 ventanas con más del 50 % de ruido alto y retornos inválidos, la v0.4.0 elige `selva_densa` y CSF aborta. Se excluyeron antes de abrir E, por declaración, y se informan.
  - **H40 rechazado:** en 212 NVA de celda medida con perfil `llano`, nuestro MDT queda +0,17 cm sobre la nube del USGS (IC 95 % [+0,06, +0,30], mediana +0,05). Su explicación está en H47 (limitaciones).
- **H, con la v0.4.1** (82 ventanas de 150 m; NAD83(2011) / UTM 10N + NAVD88; MDT a 0,5 m):
  - **El sesgo de la NVA (+2,2 cm) cumple el criterio (< 2,5 cm), pero es mayor que el del DEM del proveedor; la causa está en las limitaciones (H47).** El IC 95 % es una t de Student sobre los 58 NVA.
  - **El relieve abrupto no está representado:** 31 puntos de las Cascadas quedan fuera de la nube de 2021 y otros 21 caen en ventanas vacías. Se informan «sin nube» y no se evalúan.
  - No hay gargantas con dosel (0 celdas con más de 20 m de error frente al suelo del proveedor): H no mide H45.

**DJI Zenmuse L2, Sander (DroneLab, Universidad de Oslo), 2025-06-25. Informativo** (n = 17 < 30; cobertura no declarada; la independencia de los puntos la declara DroneLab y no está verificada para la nube nadir):

| Referencia en los mismos 17 puntos | Sesgo | RMSE |
|---|---|---|
| MDT de topo-mcp | +5,2 cm | 7,2 cm |
| MDT de DJI Terra | +6,3 cm | 6,6 cm |
| TIN del suelo clasificado por los autores | +7,0 cm | 7,3 cm |

- **El sesgo está en los datos:** lo tienen las tres referencias. Es compatible con suelo bajo pasto o cultivo en junio (índice de verde positivo en todos los puntos).
- **En celdas MEDIDAS, nuestro MDT equivale al de DJI Terra:** de −0,3 a +0,9 cm en los 14 puntos medidos. Frente a DJI, RMSE de 3,3 cm cerca de los puntos y 6,4 cm en toda la nube; en los cultivos hay franjas de −5 a −10 cm que siguen los surcos, una diferencia de definición de superficie.
- **El punto débil es nuestra interpolación en nube densa:** en celdas interpoladas, frente a DJI Terra, sesgo de −7,5 cm y RMSE de 34 cm. Medimos el 74 % de las celdas en que los autores tienen suelo. Es H32: el refinado pierde suelo por encima de ~500 pts/m².
- La fecha 2024-12-09 queda pendiente: su tesela más densa no cabe en la memoria de la máquina de pruebas (H37).

## Limitaciones conocidas

- **Gargantas y cañadas con dosel denso (H45/H46, SIN aviso; sin corrección):** en gargantas y cañadas con dosel denso, la limpieza de ruido y el refinado pueden borrar el poco suelo que penetra, y el MDT puede seguir el dosel **20–40 m por encima, SIN aviso**. Las celdas aparecen como «medidas» en `*_confianza.tif`.
  - **Medido en G** (USGS Hawái 2017, garganta del Wailuku en Hilo, G5): 7327 celdas con más de 20 m de error sin ningún aviso, mediana +24,3 m frente al MDT de suelo del proveedor.
  - **Cómo se pierde el suelo:** en las celdas de G5 con error > 5 m, de 598 puntos de suelo del proveedor, la limpieza estadística de ruido marca 211 (sobre todo como ruido alto), el test de pozos del refinado pasa 288 a ruido bajo, 89 quedan sin clasificar y solo 10 acaban como suelo. La v0.4.0 tiene el mismo error.
  - **Mitigación:** en esos relieves no confíes en el MDT sin revisar perfiles o la clase de suelo del proveedor (`ground='existing'` si la trae); compáralo con un MDT oficial.
  - El umbral de la prueba G («ningún error > 20 m sin aviso») **se dispensó por decisión del usuario** para esta limitación, que queda declarada aquí. Un aviso de solo salida (W5) no cumplió los criterios declarados.
  - **Sin corrección.** Se probaron zonas de perfil asistidas (experimentales, no publicadas). En una validación independiente (H) empeoraron la exactitud donde no hacía falta y crearon errores de borde sin aviso. H no tenía gargantas con dosel (0 celdas con más de 20 m de error), así que no midió H45.
- **Errores de 5–11 m sin aviso en celdas interpoladas (H54, abierto):** en el proyecto colombiano de la validación, 6 de 53 280 bloques interpolados de 10 m tienen un error de 5,5 a 11,0 m sin ningún aviso (14 si se exige que el aviso solape el bloque, no solo que lo toque). **Desde H55, el aviso W7 los marca** cuando se reclasifica una nube que trae suelo (ver abajo); sin suelo en la entrada siguen sin aviso.
  - En los 6, nuestro MDT queda más alto que la referencia. Hay dos mecanismos, diagnosticados sin cambiar código.
  - **H54a, dosel denso en ladera (4 bloques, 5,5–6,5 m):**
    - el suelo del proveedor es escaso (de 2 a 12 puntos en 100 m²) y queda 5–7 m por debajo del nuestro;
    - tomamos como suelo parte de su vegetación (clase 5), y la limpieza de ruido marca como atípico parte de su suelo escaso.
    - Es la misma familia que H45/H46.
    - **Alcance, medido después con W7 (H55):** al reclasificar en el proyecto S, nuestro MDT queda 2–4 m por encima del suelo del proveedor (mediana por tesela de 2,1 a 3,7 m), sobre vegetación de ladera, en el **5,5–26 % del área de 6 de 20 teselas de desarrollo**. Es error nuestro, demostrado físicamente: en el 94–99 % de los bloques de 10 m marcados hay ≥ 2 retornos no ruido más de 1 m **por debajo** de nuestro MDT, cosa imposible para un terreno; bajo el suelo del proveedor, en el 0–0,4 %.
    - **Mitigación:** con una clasificación del proveedor fiable, usa `ground='existing'`, o el valor por defecto `ground='auto'`, que ya usa el suelo del proveedor cuando trae ≥ 5 % de clase 2. Si reclasificas, W7 marca esas zonas; revísalas con perfiles (`extract_profile`).
  - **H54b, edificio escalonado en ladera tomado como suelo (2 bloques, 9,6–11,0 m):**
    - **Regla general (verificada en sintético):** el `window` de SMRF es un **radio**, así que un objeto **aislado** de más de ~2 × `window` de ancho queda como suelo (70 m con el perfil `urbano`, que usa 35 m). Con 35 m, un techo plano aislado de 50 × 50 m desaparece y uno de 100 × 100 m queda. **Mitigación:** `window` ≥ la mitad del ancho del edificio más ancho.
    - **Caso observado:** un edificio de 55 × 96 m (el mayor círculo inscrito en su huella mide 41 m, menos que esos 70 m) escalonado en ladera, con partes del tejado a la cota del terreno de ladera arriba: SMRF sigue el suelo a través de él.
    - **Mitigación del caso observado:** la clase 6 del proveedor (`ground='existing'`), el aviso W7 (H55) y perfiles. **No está demostrado que subir `window` lo arregle.**
  - **Por qué no había aviso:** el suelo falso es denso, así que no deja huecos, y la banda 1 de `*_confianza.tif` (distancia al suelo propio) vale ≤ 2 m, o 0 en el tejado. **La banda 1 no sirve para encontrar estos casos.** W7 sí, porque compara con el suelo que traía la entrada.
- **Aviso W7, discrepancia con el suelo de la entrada (H55):** al reclasificar una nube que ya trae suelo (≥ 5 % de clase 2, con `ground='reclassify'` o con `classify_ground`), se hace un TIN del suelo de la ENTRADA en la misma malla y con el mismo método que nuestro MDT. Las zonas conexas donde difieren más de **1 m**, de **100 m²** o más, salen en la capa `discrepancia_suelo_entrada` de `*_huecos.gpkg` (signo, |diferencia| máxima y área de cada zona) y en el aviso W7 del resultado (`input_ground_check`: zonas, área, |diferencia| máxima).
  - **Solo es salida:** no cambia clases ni MDT (idénticos al bit con y sin W7).
  - **Qué es:** dónde nuestro suelo contradice al del proveedor. **Qué no es:** no dice quién tiene razón ni es una medida de exactitud, porque no hay puntos de chequeo. En el proyecto S, las zonas marcadas resultaron ser error nuestro (H54a), pero eso se demostró con otra prueba, no con W7.
  - **Cuándo no actúa** (el resultado dice por qué): si no se reclasifica (`existing`, o `auto` con ≥ 5 % de clase 2), si la entrada trae < 5 % de clase 2, y en `classify_ground` con `neighbors`.
  - **Límite de recuerdo:** las zonas de menos de 100 m² no se marcan. En el proyecto S, hasta el 11 % de los bloques de 10 m sin marcar de una tesela tienen error nuestro.
  - **Área marcada:** en PNOA (5 teselas) de 0,01 a 0,42 %; en A, 0,62 %; en B, 0,02 %; en las 20 teselas de desarrollo de S, de 0 a 26 % (es H54a).
- **Ruido bajo somero (H30):** el ruido bajo somero (1–3 m bajo el suelo) puede entrar como suelo y dejar pozos de 1–4 m. En F: 28 celdas en 12 de 390 ventanas, idéntico a la v0.4.0 (son puntos que el USGS etiqueta como ruido alto, clase 18, aunque están bajo el suelo). El criterio (e') de F se dispensó por decisión del usuario.
- **Ruido abundante sin clasificar (H41, H42; corregidos en la v0.4.1).** En la **v0.4.0** el perfil automático se elegía con ese ruido: podía elegir `alta_montana` o `selva_densa` en terreno llano, y su filtro CSF producía un MDT **decenas de metros por debajo del suelo, sin aviso** (E: −133 m en un punto); con retornos inválidos (NumberOfReturns = 0), CSF abortaba. Con la v0.4.0, pasa `clean_noise` antes de clasificar o fija el perfil (`profile=...`), y revisa `*_confianza.tif` y la vista.
  - **Desde la v0.4.1:** el perfil se elige tras limpiar el ruido (H41b, validado con datos naturales en F); CSF no aborta (H41a, validado de forma sintética); el ruido bajo grosero se detecta por componentes juzgados por su anillo exterior (H42-c), y todo lo marcado o dudoso se avisa (W1-W4, capas en `*_huecos.gpkg` y banda «revisión H42» en `*_confianza.tif`).
  - **Residuos informados:**
    - capa fantasma densa más ancha que el ancho decidible (40 m; 10 m con la red fina de DJI): aviso W2, **MDT no corregido**;
    - depresión real sin ningún punto en sus paredes (pozo, tajo): **se marca como ruido**, con aviso W3 y su capa: hay que revisarla;
    - ruido volumétrico masivo (> 50 %) sin clasificar: **el suelo no se recupera**; avisa W4 (H43, sin corrección). Usa la clasificación de ruido del proveedor o fija el perfil.
    - el ruido volumétrico puede ocupar las alturas intermedias y hacerse pasar por las paredes de una depresión real: no se marca nada, pero toda depresión de más de 20 m juzgada real sale en la capa `depresiones_profundas` del GPKG de huecos, con su línea en el resultado (número, profundidad y fracción de paredes). Revísala si no esperabas una depresión ahí.
- **Memoria:** la limpieza, la clasificación y el MDT cargan la nube completa (unos 330 B por punto: 1 km² de PNOA son 4–5 GB, pero una nube de dron a 200 pts/m² serían unos 60 GB). Antes de leer, estas herramientas estiman la RAM con la cabecera y, si no cabe en la disponible, se niegan con las cifras y un tamaño de tesela sugerido: recorta (`clip`), reduce (`thin`) o usa `process_terrain`, que procesa **el mismo archivo por teselas automáticamente** cuando no cabe (`tiling='auto'`; el plan se decide al principio, con 50 m de buffer de contexto; `tile_size_m` fija el lado). Entrega una nube y un MDT continuos, como sin teselar. `allow_large=True` salta la comprobación.
- **Clasificación sobre el suelo:** es geométrica y orientativa. Para entregables, revisa las edificaciones y la vegetación en CloudCompare.
- **Curvas de nivel:** se suavizan regenerándolas desde el MDT; no se puede suavizar un archivo de curvas ya existente. Ver [Refinar después](docs/flujo-de-trabajo.md#refinar-después-suavizar-curvas-como-en-global-mapper).
- **Vistas PNG:** muestrean hasta 1,5 M puntos. Para inspección detallada usa `open_in_viewer`.
- **Concordancia, no exactitud.** Las cifras de [Validación](#validación) miden la concordancia con la clasificación del CNIG o de los autores; no son exactitud según ASPRS, que exige al menos 30 puntos de control GNSS independientes. Que el levantamiento sea RTK/PPK no valida el MDT.
- **Escarpes:** con pendiente > 100 % el MDT pierde suelo: el tipo I es del 43–74 % en PNOA, el error horizontal equivalente p95 es de 1,1–1,8 m y en algunos paredones el error llega a 30 m. Ni SMRF ni el refinado, ni las alternativas probadas (Axelsson, salvaguarda de escarpes, NDVI), separan ahí el suelo de la vegetación. Estas zonas se marcan como `escarpe_revision` en el GPKG de huecos, con un aviso en el resultado: revísalas a mano en CloudCompare o con líneas de quiebre. Es un indicador de revisión, no una métrica de exactitud: sus umbrales se eligieron con las tres teselas PNOA (4512, 4515 y Zaragoza). Cubre el 48 % (4512) y el 71 % (4515) de las celdas con error > 2 m, en el 0,5 % y el 3 % del área. **No marca todos los errores grandes:** el resto son vegetación tomada como suelo o huecos interpolados, y esos los declara `*_confianza.tif`.
- **Paredones y techo en montaña (H15):** en montaña, el 1,5–2,6 % del suelo del CNIG queda fuera del alcance de la clasificación (paredones por encima de la superficie de SMRF); ningún método probado lo recupera sin añadir picos.
- **Llano no validado (H26):** con el perfil `llano` se pierde suelo en taludes y terraplenes (tipo I del 35–40 % con pendiente 15–100 %; en Lleida, 15,8 % incluso por debajo del 15 %). `refine_threshold=0.15` recupera la mitad, a cambio de más vegetación y peores celdas interpoladas ([parámetros](docs/parametros.md)).
- **Ruido bajo somero (H30):** el ruido del CNIG a pocos centímetros bajo el terreno (p50 −0,14 m) se toma como suelo y hunde la envolvente; la limpieza tipo *Below surface* no lo distingue.
- **Reproducibilidad ante el recorte (L-H33, resuelto):** SMRF se ejecuta por teselas canónicas y el TIN usa una perturbación determinista de 1 µm. Recortar la nube no cambia nada fuera de un radio de contexto de 10 m alrededor de lo que cambió. **CSF no es invariante al recorte.**
  - **Sensibilidad de SMRF a la entrada (H44, abierto):** el radio de 10 m vale para recortar, no para cambiar puntos. Cambios mínimos de la entrada pueden cambiar el MDT de toda la tesela canónica que los contiene (núcleo + buffer): en PNOA 4512, marcar 11 puntos de ruido bajo de 3,1 M cambió la clase de 9314 en 3 teselas canónicas; MDT en celdas medidas: mediana 3 cm, máx 2,8 m. Las métricas frente al CNIG no empeoraron.
  - El lado de la red es de 500 m hasta 100 pts/m²; en nubes densas baja a 250, 125 o 62,5 m, según la densidad de cabecera y con umbrales fijos (H37). Una nube y un recorte suyo en clases de densidad distintas usan redes distintas.
  - F3d es idéntico a la nube entera salvo a menos de 1 m del borde EXTERIOR de la nube (TIN de semillas del refinado, H38); en DJI densa, hasta unos 400 puntos en ese metro. La invariancia al recorte es exacta salvo en ese mismo metro del borde exterior.
  - **Entregas por partes de un mismo proyecto:** con `canonical_tile_m='auto'`, cada archivo elige su red por su densidad de cabecera. Cerca de un umbral, dos partes pueden caer en redes distintas, y la herramienta lo avisa. Fija `canonical_tile_m` igual en todas; `process_batch` ya elige una sola red para todo el lote.
- **Memoria con nubes DJI densas (H37):** a 1450 pts/m², cada tesela de F3d (62,5 m + 50 m de buffer a cada lado) reúne unos 38 M de puntos y necesita unos 13 GB. Con menos RAM, la herramienta se niega antes de escribir nada.
- **TIN inestable (H31):** en paredones, unas pocas celdas (< 0,2 % del MDT) tienen una cota arbitraria entre dos triangulaciones igual de válidas, hasta varios metros. La banda 2 de `*_confianza.tif` y la capa `escarpe_revision` las marcan.
- **Perfiles:** `montana` está calibrado con PNOA y `llano` se probó con PNOA pero no está validado (H26). Los demás (`ondulado`, `alta_montana`, `selva_densa`, `urbano` y **`fotogrametria`, NO VALIDADO**) son valores de partida. `urbano` solo se elige automáticamente si la nube ya trae edificios clasificados (> 3 % de clase 6).
- **Sesgo positivo en terreno abierto (H47, incluye H40; sin corrección):** donde sobre el terreno hay una capa densa de retornos únicos de unos pocos centímetros, nuestra clasificación toma casi toda la capa como suelo y el MDT queda en su medio, no en su borde inferior.
  - **Frente al suelo del proveedor:** de +0,9 a +1,9 cm en A, D4, D5 y H, donde el proveedor tomó el borde inferior. Donde la capa es escasa o se reparte a los dos lados del suelo (B, E, F), la diferencia queda entre −0,5 y +0,2 cm. Por eso el sesgo de D5 no apareció en E (H40).
  - **Frente a los puntos de control, el signo no lo fija el método:** sesgo de la NVA +2,2 cm en H y +2,8 en D5, pero +0,0 en D4 y −1,4 en A, donde el suelo del proveedor queda por debajo del control.
  - **No se corrige por defecto:** tomar el borde inferior acercaría el MDT al control en H y D5, pero lo alejaría en D4 y A. La nube no permite distinguir un caso del otro.
  - **La naturaleza física de la capa no está determinada:** pasto o rastrojo corto sobre el suelo, o ruido de distancia del sensor. En ambos casos la capa tiene retorno único y la misma intensidad que el suelo.
  - El análisis entre proyectos es exploratorio (datos ya usados). Se declara como predicción para la prueba de campo en Colombia (F4).
- **Dron muy denso:** a más de ~500 pts/m² el refinado pierde suelo (H32; tipo I del 58–62 % en DJI L1). La opción experimental E-dens lo corrige, pero sube el MDT unos 4 cm: está desactivada.
- **Tipo de altura:** `inspect_cloud` informa en `heights` lo que declara la cabecera (elipsoidal, normal COLGVD2023, geoide global, otro o no declarado) y avisa cuando no está declarado o es elipsoidal. Si el software es DJI, lo añade como pista, pero no lo verifica. Con DJI Terra sin vertical declarada da `tipo_probable: elipsoidal`: **con Geoid=Default, DJI Terra exporta alturas elipsoidales**, que en Colombia difieren más de 20 m de las cotas COLGVD2023. Las H en QGeoidCOL2023 (Res. IGAC 0515/2026) pueden diferir varios decímetros de las cotas niveladas del IGAC y de sus MDT oficiales, que están en datum Buenaventura: no se mezclan (H34; ver [fundamentos](docs/fundamentos.md)). Nunca lo asigna ni lo convierte por su cuenta: si falta, hay que declararlo con `reproject(assign_crs=...)`. Para Colombia, la conversión a COLGVD2023 requiere la rejilla QGeoidCOL2023 ([instalación](docs/instalacion.md#rejillas-de-geoide-alturas-en-colombia)).
- **Formatos propietarios:** RCP/RCS (Autodesk ReCap) no se leen; exporta desde ReCap a E57 o LAS/LAZ.
- **Pruebas:** la batería automática (194 pruebas) usa datos sintéticos. La validación usa 5 teselas PNOA de calibración, 3 pruebas independientes PNOA, datos DJI públicos y un proyecto colombiano. En Colombia hay concordancia con la clasificación y el MDT de un proveedor (ver [Validación](#validación)); sigue faltando la exactitud absoluta con puntos de chequeo GNSS.

## Hoja de ruta

- [ ] `auto_ground`: prueba automática de configuraciones de suelo en una muestra, con puntuación y elección de la mejor
- [ ] Validación contra puntos de chequeo GNSS según ASPRS, 2.ª edición (2023):
  - RMSEV de la NVA, en terreno abierto, con aprobación o rechazo;
  - RMSEV de la VVA, en terreno con vegetación, informada «tal como resulta»;
  - ≥ 30 puntos en cada una, con el error del propio levantamiento de chequeo incluido en el RMSEV (§7.4, §7.11.4 y §7.13).
  - El protocolo de campo para Colombia (MAGNA-SIRGAS 2018, COLGVD2023) es un documento de la dirección técnica que está fuera de este repositorio: `protocolo_campo_F4_colombia.md`.
- [x] Teselado automático para nubes grandes (`process_terrain`, F3d)
- [x] Informe técnico de entrega a partir de `jobs.jsonl` (`make_report`, H53): HTML de un solo archivo, imprimible en A4 y en PDF desde el navegador, con linaje, sistema de referencia, cadena con todos los avisos, exactitud, volúmenes con su base y estado de integridad de cada producto (sha256), más un manifiesto CSV; sin rutas personales. El registro lleva desde H53 `job_id`, `parent_id`, versión y huellas, y se escribe de forma segura entre procesos
- [ ] PDF nativo del informe (necesita una biblioteca nueva en el entorno)
- [x] Control de calidad de una entrega LiDAR frente a la especificación del contrato (`qc_delivery`, H60 paso 1): inventario y validez por archivo, densidad en tres lecturas, huecos, desajuste entre franjas en celdas lisas, ANPS y regularidad, retornos por pulso como indicador; veredicto CUMPLE / NO CUMPLE / NO EVALUABLE por requisito, sin umbrales por defecto
- [x] Validación cruzada del MDT por bloques (`cross_validate_dtm`, H60 paso 2): error de predicción frente a puntos de suelo retenidos al azar (rotulado «optimista») y por bloques de 5 a 40 m, con la misma cadena que `create_surface`; tabla por distancia al suelo (n ≥ 30 o «insuficiente»), área del MDT por distancia (la magnitud de `*_confianza.tif`) y aviso de estimación inestable entre repeticiones; sin veredicto, no es exactitud absoluta
- [x] Simplificación de vértices de las curvas (`simplify_tolerance_m` en `make_contours` y `process_terrain`, Douglas-Peucker sin contactos entre curvas) para reducir el tamaño del DXF y el GPKG
- [ ] Suavizado y simplificación de un archivo de curvas existente (de otro software), sin MDT
- [x] Etiquetas de cota y capas listas para Civil 3D en el DXF (`dxf_style='civil3d'` en `make_contours` y `process_terrain`, H49-2; verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas); sin probar todavía en Civil 3D)
- [x] Superficie TIN en LandXML 1.2 (`export_surface`; `surface_format='landxml'` en `process_terrain`, H58): inserción voraz con tolerancia vertical exacta, contorno y huecos del MDT; verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a ≤ la tolerancia; ArcGIS no toma el CRS del archivo); sin probar todavía en Civil 3D
- [x] Líneas de quiebre 3D del usuario impuestas en el MDT (`breaklines` en `create_surface`, `process_terrain` y `process_batch`, H59 paso 1): cada tramo queda como arista del TIN; validación de cruces, caras verticales y ángulos; salvaguarda del datum vertical. Probado con superficies analíticas; sin validar con líneas de campo independientes
- [ ] Extracción automática de bordes y crestas (H59 paso 2)
- [x] Eje con abscisado, perfil longitudinal y secciones transversales sobre el MDT (`cross_sections`, H52): CSV, GPKG y DXF; secciones en los PI (umbral de deflexión) y aviso de cruces; sin probar todavía en Civil 3D
- [x] Incertidumbre de los volúmenes (u y U95, parte sistemática y aleatoria con correlación esférica) y nivel de detección LoD95 de la diferencia de superficies (`compute_volume`, `compare_surfaces`, H51)
- [x] Pendiente, orientación y sombreado del MDT con clases de pendiente del usuario (`terrain_derivatives`, H61 paso 1): Horn de `gdal.DEMProcessing` al bit, convención de `gdaldem`, suelo de ruido de la pendiente con aviso, resolución de análisis por agregación, área por clase con las fracciones de H50 y polígonos de clase; sin clases normativas por defecto
- [x] Cotas puntuales en rejilla anclada y cumbres y fondos (`spot_heights`, H61 paso 2): sin cotas donde el MDT se interpola lejos del suelo (`*_confianza.tif`), extremos estrictos en un disco con relieve frente al anillo (escala del usuario, sin valores por defecto); GPKG, CSV PNEZD para Civil 3D y DXF con POINT y TEXT; sin probar todavía en Civil 3D
- [x] Hidrología (`hydrology`, H61 paso 3): relleno por inundación con prioridad y ε, D8 con códigos de ESRI, acumulación en m² con conservación exacta, depresiones con su volumen y cota de derrame (aviso de las mayores de 100 m²), cauces con orden de Strahler y cuencas con ajuste del punto de desagüe; propia con NumPy y SciPy; sin apertura de terraplenes, alcantarillas, D∞ ni escorrentía
- [x] Registro entre épocas sobre zonas estables (`register_surfaces`, H69): traslación 3D por Gauss-Newton robusto (Huber) o solo vertical, comprobación de observabilidad (λ_min) sin pasar a vertical en silencio, residuo en lo estable y nivel de detección medido `lod95_estable_m`; `compare_surfaces` con `registration_json` comprueba por sha256 que compara la alineada. Paso 2: el control de observabilidad suaviza en metros (σ_s = máx(0,5 m, 1 celda)) y ya no deja pasar un plano con celdas finas; aviso de estabilidad con las σ de las dos superficies (σ_MAD > 2·σ_esperado) y guardia de memoria. Probado en dos pares reales de dron sin zonas estables duras; falta validarlo con zonas duras y control en las dos fechas
- [x] Volumen de acopios sin levantamiento previo, con la base tomada del perímetro (`compute_volume`, `base_perimeter` "tin" o "plano", H68): perímetro densificado con cotas bilineales (una muestra sin dato es un error), TIN restringido o plano por mínimos cuadrados, RMS del perímetro y caída media hacia fuera como indicadores, avisos y sesgo común cancelado en la incertidumbre; la base es una hipótesis, no una medida
- [x] Rasante con curvas verticales, sección típica, chaflanes, áreas de corte y relleno y volumen por áreas extremas con su incertidumbre (`grade_line` y `template` en `cross_sections`, H52 paso 2); sin peralte, sobreancho, cunetas ni factores de esponjamiento
- [ ] Bordes de vía
- [ ] Visor web COPC/Potree

## Contribuir

Se aceptan reportes de errores, casos de validación con datos reales, mejoras de la documentación y código. Lee [CONTRIBUTING.md](CONTRIBUTING.md) antes de abrir un pull request: los cambios que tocan la clasificación de suelo o el MDT se miden con el arnés de validación. Las vulnerabilidades se reportan en privado ([SECURITY.md](SECURITY.md)). El proyecto sigue un [código de conducta](CODE_OF_CONDUCT.md).

Para citar topo-mcp en un trabajo, usa [CITATION.cff](CITATION.cff) (botón *Cite this repository* de GitHub).

## Licencia

Copyright © 2026 Michael Rojas.

topo-mcp es software libre: puedes redistribuirlo y modificarlo bajo los términos de la [Licencia Pública General de GNU](LICENSE), versión 3 o (a tu elección) cualquier versión posterior, publicada por la Free Software Foundation (`GPL-3.0-or-later`). Se distribuye sin ninguna garantía; ver el texto de la licencia.

Usar topo-mcp para procesar tus datos no impone ninguna licencia a esos datos ni a los productos que generes (MDT, curvas, informes). La GPL aplica a quien redistribuya el programa o una versión modificada: debe hacerlo con su código fuente y bajo la misma licencia.

Las bibliotecas incluidas en `topo_mcp/ui/static/vendor/` conservan su propia licencia (OpenLayers, BSD de 2 cláusulas; proj4js, MIT), que está junto a cada una.
