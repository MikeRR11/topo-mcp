# topo-mcp

**Procesamiento topográfico de nubes de puntos con lenguaje natural.**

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
| **Superficies** | MDT por TIN o IDW, MDS, modelo de alturas (CHM), imagen de intensidad |
| **Calidad del MDT** | Diagnóstico de huecos por causa, máscara de vacíos grandes, ráster de confianza, despike y suavizado con tope de cambio vertical |
| **Productos** | Curvas 3D maestras e intermedias generalizadas (GPKG, DXF, SHP), perfiles longitudinales, volúmenes de corte y relleno, diferencias entre superficies |
| **Trazabilidad** | Registro de cada operación (parámetros, pipeline PDAL, insumos, productos, tiempo) |

Hay 26 herramientas en total; la referencia completa está en [docs/herramientas.md](docs/herramientas.md).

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
| [Referencia de herramientas](docs/herramientas.md) | Las 26 herramientas con sus parámetros y valores por defecto (generada desde el código) |
| [Arquitectura](docs/arquitectura.md) | Módulos, diseño de seguridad, cómo agregar herramientas y pruebas |
| [Cambios](CHANGELOG.md) | Historial de versiones |

## Estructura

```text
topo-mcp/
├── topo_mcp/
│   ├── server.py        # Herramientas MCP (punto de entrada)
│   ├── pdal_engine.py   # Validación y ejecución de pipelines PDAL, CRS, metadatos
│   ├── terrain.py       # Curvas, perfiles, volúmenes, diferencias
│   ├── quality.py       # Huecos, confianza, despike y suavizado
│   ├── render.py        # Vistas PNG de nubes, rásters, huecos y perfiles
│   ├── viewers.py       # Apertura en QGIS / CloudCompare
│   ├── workspace.py     # Rutas de salida, no sobrescritura, registro de trabajos
│   ├── setup_claude.py  # Comando topo-mcp-setup: comprobación y registro en Claude
│   └── env.py           # Variables GDAL/PROJ/PDAL sin activar conda
├── tests/               # Pruebas de extremo a extremo y generador de datos sintéticos
├── scripts/             # Utilidades (generación de la referencia de herramientas)
├── sample_data/         # Nubes sintéticas de ejemplo (EPSG:9377)
├── docs/                # Documentación
├── environment.yml      # Entorno conda completo
└── pyproject.toml       # Paquete y comandos (topo-mcp, topo-mcp-setup)
```

## Limitaciones conocidas

- **Memoria:** la limpieza, la clasificación y el MDT cargan la nube completa (unos 330 B por punto: 1 km² de PNOA son 4–5 GB, pero una nube de dron a 200 pts/m² serían unos 60 GB). Antes de leer, estas herramientas estiman la RAM con la cabecera y, si no cabe en la disponible, se niegan con las cifras y un tamaño de tesela sugerido: recorta (`clip`), reduce (`thin`) o usa `process_terrain`, que procesa **el mismo archivo por teselas automáticamente** cuando no cabe (`tiling='auto'`; el plan se decide al principio, con 50 m de buffer de contexto; `tile_size_m` fija el lado). Entrega una nube y un MDT continuos, como sin teselar. `allow_large=True` salta la comprobación.
- **Clasificación sobre el suelo:** es geométrica y orientativa. Para entregables, revisa las edificaciones y la vegetación en CloudCompare.
- **Curvas de nivel:** se suavizan regenerándolas desde el MDT; no se puede suavizar un archivo de curvas ya existente ni simplificar sus vértices. Ver [Refinar después](docs/flujo-de-trabajo.md#refinar-después-suavizar-curvas-como-en-global-mapper).
- **Vistas PNG:** muestrean hasta 1,5 M puntos. Para inspección detallada usa `open_in_viewer`.
- **Concordancia, no exactitud.** Las cifras del arnés (`bench/`) miden la concordancia con la clasificación del CNIG en 2 teselas PNOA de montaña con bosque; no son exactitud según ASPRS, que exige al menos 30 puntos de control GNSS independientes. Que el levantamiento sea RTK/PPK no valida el MDT.
- **Escarpes:** con pendiente > 100 % el MDT pierde suelo: el tipo I es del 43–74 % en PNOA, el error horizontal equivalente p95 es de 1,1–1,8 m y en algunos paredones el error llega a 30 m. Ni SMRF ni el refinado, ni las alternativas probadas (Axelsson, salvaguarda de escarpes, NDVI), separan ahí el suelo de la vegetación. Estas zonas se marcan como `escarpe_revision` en el GPKG de huecos, con un aviso en el resultado: revísalas a mano en CloudCompare o con líneas de quiebre. Es un indicador de revisión, no una métrica de exactitud: sus umbrales se eligieron con las tres teselas PNOA (4512, 4515 y Zaragoza). Cubre el 48 % (4512) y el 71 % (4515) de las celdas con error > 2 m, en el 0,5 % y el 3 % del área. **No marca todos los errores grandes:** el resto son vegetación tomada como suelo o huecos interpolados, y esos los declara `*_confianza.tif`.
- **Llano con taludes:** con el perfil `llano` se pierde suelo en taludes y terraplenes (tipo I del 35–40 % con pendiente 15–100 %). `refine_threshold=0.15` recupera la mitad, a cambio de más vegetación y peores celdas interpoladas ([parámetros](docs/parametros.md)).
- **Perfiles:** solo `montana` está calibrado (PNOA). Los demás (`llano`, `ondulado`, `alta_montana`, `selva_densa`, `urbano`, `fotogrametria`) son valores de partida no validados. `urbano` solo se elige automáticamente si la nube ya trae edificios clasificados (> 3 % de clase 6).
- **Tipo de altura:** `inspect_cloud` informa en `heights` lo que declara la cabecera (elipsoidal, normal COLGVD2023, geoide global, otro o no declarado) y avisa cuando no está declarado o es elipsoidal. Si el software es DJI, lo añade como pista, pero no lo verifica. Con DJI Terra sin vertical declarada da `tipo_probable: elipsoidal` (con Geoid=Default, Terra exporta alturas elipsoidales). Nunca lo asigna ni lo convierte por su cuenta: si falta, hay que declararlo con `reproject(assign_crs=...)`. Para Colombia, la conversión a COLGVD2023 requiere la rejilla QGeoidCOL2023 ([instalación](docs/instalacion.md#rejillas-de-geoide-alturas-en-colombia)).
- **Formatos propietarios:** RCP/RCS (Autodesk ReCap) no se leen; exporta desde ReCap a E57 o LAS/LAZ.
- **Pruebas:** la validación automática usa datos sintéticos y 2 teselas PNOA. Falta validación con levantamientos reales y puntos de control.

## Hoja de ruta

- [ ] `auto_ground`: prueba automática de configuraciones de suelo en una muestra, con puntuación y elección de la mejor
- [ ] Validación contra puntos de control GNSS (RMSE y percentil 95, según la norma ASPRS)
- [ ] Teselado y procesamiento por bloques para nubes grandes
- [ ] Informe HTML/PDF del trabajo a partir de `jobs.jsonl`
- [ ] Simplificación de vértices de las curvas (`simplify` en `make_contours`, Douglas-Peucker con conservación de topología) para reducir el tamaño del DXF y el GPKG
- [ ] Suavizado y simplificación de un archivo de curvas existente (de otro software), sin MDT
- [ ] Etiquetas de cota y capas listas para Civil 3D en el DXF
- [ ] Secciones transversales sobre un eje, líneas de quiebre y bordes de vía
- [ ] Visor web COPC/Potree

## Licencia

Aún no definida. Hasta que se agregue un archivo `LICENSE`, el código no tiene licencia de uso abierta.
