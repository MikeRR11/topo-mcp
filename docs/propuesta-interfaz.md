# Propuesta de interfaz gráfica: panel de seguimiento de topo-mcp

> **Documento histórico**, con las cifras de su fecha (por ejemplo, el número de herramientas). El panel que se implementó está descrito en [interfaz.md](interfaz.md).
>
> Estado original: **propuesta de diseño, sin implementar.** Nada de esto existía todavía en el código.

## 1. Objetivo

Hoy el usuario solo ve lo que Claude le cuenta en el chat: una imagen PNG por herramienta y un JSON de métricas. Mientras una clasificación o un MDT tarda varios minutos, no hay forma de saber en qué paso va. Los productos quedan en `topo_out/` con nombres largos (`terreno_huecos_ruido_suelo_smrf_clasificada_dtm_1m_refinado_cambios.tif`) y la trazabilidad está en `jobs.jsonl`, que no se lee con comodidad.

El panel debe ser un **centro de control local y de solo lectura** (en la primera versión): Claude sigue siendo quien procesa y el panel muestra qué está pasando y qué salió.

Qué ve el usuario:

| Vista | Contenido | De dónde sale hoy |
|---|---|---|
| **En curso** | Trabajos en cola, en ejecución y terminados: herramienta, paso actual, % de avance, tiempo transcurrido y estimado, errores con su mensaje `ToolError` | No existe: hay que agregarlo (sección 4) |
| **Historial** | Línea de tiempo por proyecto (carpeta `topo_out`), con la cadena de insumo a producto: ruido → suelo → clasificada → MDT → refinado → curvas | `jobs.jsonl` (`timestamp`, `tool`, `inputs`, `outputs`, `seconds`) |
| **Detalle de trabajo** | Parámetros, pipeline PDAL formateado, insumos y productos, métricas (% suelo por clase, `measured_pct`, `interpolated_pct`, `masked_pct`, huecos por causa, `rms_change_m`, `max_raise_m`/`max_lower_m`, volúmenes), advertencias | `params`, `pipeline`, `result` de `log_job` |
| **Galería** | Miniaturas de todos los productos (nubes, MDT, confianza, huecos, curvas, perfiles), filtrables por tipo | PNG de `render.py`, más miniaturas nuevas para TIF, GPKG y LAZ |
| **Mapa 2D** | MDT con sombreado, curvas maestras e intermedias, polígonos de huecos coloreados por causa y acción (con ventana emergente: área, `max_interp_dist_m`), ráster de confianza con rampa de color y control de opacidad | `*_dtm_*.tif`, `*_curvas_*.gpkg`, `*_huecos.gpkg`, `*_confianza.tif` |
| **Visor 3D** (fase 2) | Nube coloreada por clase, cota o intensidad, con filtro de clases | `*.laz` / `*.copc.laz` |
| **Comparar** (fase 2) | Antes y después con cortina deslizante: MDT original frente a refinado, `_cambios.tif`, curvas sin y con generalización, dos clasificaciones de suelo | Pares insumo/producto de `jobs.jsonl` |
| **Acciones rápidas** | Abrir en QGIS o CloudCompare, abrir la carpeta en el Explorador, copiar la ruta, descargar | `viewers.open_files` ya resuelve los ejecutables |

Lo "premium" no viene de efectos visuales sino de: tema oscuro sobrio con acento terroso (en línea con la paleta de `render.py`), tipografía legible, números con formato colombiano (`12,4 M puntos`, `0,35 m`), estado en vivo sin recargar, y que todo esté a un clic (del error al parámetro que lo causó, del producto a su pipeline).

## 2. Restricciones que condicionan el diseño

Las tomé del código actual:

1. **Un proceso MCP por cliente.** `server.main()` llama `mcp.run("stdio")`. Claude Desktop y Claude Code lanzan cada uno su propio proceso, y puede haber varios a la vez.
2. **Las herramientas son funciones síncronas.** El SDK (`mcp` 2.3, `mcpserver/resolve.py`) las ejecuta con `anyio.to_thread.run_sync`, o sea en un hilo aparte del bucle de eventos. Pueden publicar progreso desde ese hilo sin bloquear nada.
3. **El registro está repartido.** `log_job` escribe en `output_dir(insumo)/jobs.jsonl`, una carpeta `topo_out` por proyecto (o `TOPO_MCP_WORKDIR/topo_out`). No hay un índice global de proyectos.
4. **Hoy solo se registra al terminar.** `log_job` corre después del trabajo. Si falla, no queda nada: el `ToolError` va al modelo y no se guarda.
5. **PDAL no informa avance por punto.** `pdal_engine.run` usa `execute_streaming(chunk_size=1_000_000)` o `execute()`, sin retrollamada de progreso. Lo que sí podemos medir es el avance por paso.
6. **`process_terrain` llama a las otras herramientas como funciones Python**, así que sus subtrabajos aparecen como trabajos hijos de forma natural.
7. **Debe funcionar al clonar el repo**: Windows primero, entorno conda `nubes`, sin servicios pagos, sin nube y, de preferencia, sin internet.

Lo que ya está instalado en `envs/nubes` (verificado en `site-packages`):

| Paquete | Versión | Por qué está |
|---|---|---|
| `starlette` | 1.8.0 | Dependencia obligatoria de `mcp` (su `FileResponse` ya responde peticiones HTTP `Range`) |
| `uvicorn` | 0.54.0 | Dependencia obligatoria de `mcp` |
| `sse-starlette` | 3.5.0 | Dependencia obligatoria de `mcp` |
| `pydantic`, `anyio` | 2.14 / 4.15 | Dependencias de `mcp` |
| `rasterio`, GDAL/OGR (`osgeo`), `numpy`, `scipy`, `matplotlib`, `pillow`, `laspy`, `lazrs`, `pyproj` | | `environment.yml` |
| `PySide6` + `QtWebEngineWidgets` | 6.11.2 | Lo trae `matplotlib` de conda-forge; **no** está declarado en `environment.yml` |

No están `fastapi`, `rio-tiler`/`titiler`, `pywebview` ni `geopandas`. **Para el panel no hace falta instalar nada en Python**: Starlette y uvicorn alcanzan.

## 3. Opciones de arquitectura

| Criterio | **A. Panel web local** (Starlette + navegador) | **B. App de escritorio** (PySide6/Qt) | **C. Complemento de QGIS** |
|---|---|---|---|
| Dependencias nuevas | Ninguna en Python; librerías JS copiadas en el repo | Ninguna (PySide6 ya está), pero falta declararla | Requiere QGIS instalado, y QGIS trae su propio Python |
| Estado en vivo | SSE, nativo en el navegador | Señales Qt, más hilo que lee el almacén | Hilo de QGIS que lee el almacén |
| Mapa 2D | OpenLayers: proyecciones arbitrarias (EPSG:9377), GeoTIFF y vectores | Habría que construirlo (QGraphicsView) o meter un WebEngine | **Excelente**: es QGIS |
| Visor 3D | three.js con WebGL (o Potree) | Qt3D o un WebEngine | Vista 3D de QGIS, limitada para nubes grandes |
| Aspecto "premium" | Total libertad con CSS, el más fácil de pulir | Posible pero laborioso | Limitado por la interfaz de QGIS |
| Varios clientes MCP | Un solo proceso de panel y un almacén compartido | Igual, pero es una app que hay que abrir | Igual |
| Esfuerzo del MVP | **Medio** | Alto | Medio, aunque atado a la API de QGIS |
| Riesgos | Conviven un puerto y un navegador | UI síncrona que se congela con rásters grandes; empaquetado | Versiones de QGIS, distribución, conflictos de GDAL |

**Recomendación: opción A** (panel web local servido por un proceso propio, `topo-mcp-ui`), con una **ventana nativa opcional** que reutiliza el mismo frontend en `QWebEngineView` de PySide6 (`topo-mcp-ui --ventana`). Razones:

- Todo el backend ya está en el entorno gracias a `mcp`. El frontend son archivos estáticos sin paso de compilación.
- OpenLayers con proj4 dibuja directamente en MAGNA-SIRGAS Origen Nacional (EPSG:9377), que es el CRS de los datos de ejemplo, sin reproyectar a Web Mercator. Lee GeoTIFF/COG por `Range` y GPKG convertido a GeoJSON.
- La ventana nativa con WebEngine resuelve el "no quiero una pestaña del navegador" sin duplicar trabajo.
- QGIS sigue siendo el destino para edición y análisis fino: el panel lo abre con un clic (`viewers.py`), pero no depende de él.

**¿Por qué un proceso aparte y no un hilo dentro del servidor MCP?** Un hilo HTTP dentro de `server.py` muere cuando se cierra Claude. Además, dos clientes pelearían por el puerto y cada uno solo vería sus propios trabajos. Con un proceso aparte, todos los procesos MCP escriben en un **almacén compartido** y un único panel lo lee.

## 4. Arquitectura recomendada

```text
 Claude Desktop ─stdio─► topo-mcp (proceso 1) ─┐
 Claude Code    ─stdio─► topo-mcp (proceso 2) ─┤  escriben eventos
                                               ▼
                   %LOCALAPPDATA%\topo-mcp\estado.db  (SQLite, modo WAL)
                                               ▲  lee
                       topo-mcp-ui (uno solo) ─┘  Starlette + uvicorn en 127.0.0.1:8765
                                │  JSON + SSE + archivos (Range)
                                ▼
                 Navegador  o  ventana PySide6 (QWebEngineView)
```

`jobs.jsonl` **se mantiene igual** como registro de trazabilidad por proyecto. SQLite es solo el índice y el estado en vivo, y se puede reconstruir a partir de los `jobs.jsonl`.

### 4.1 Publicación del progreso (cambios en el servidor)

Propongo un módulo nuevo, `topo_mcp/progress.py`, con un administrador de contexto, y una sola línea por herramienta en `server.py`:

```python
@mcp.tool()
def classify_ground(path: str, ...):
    with job("classify_ground", params=..., inputs=[path]) as j:  # crea el trabajo: estado 'running'
        j.step("Leyendo metadatos", 0.05)
        ...
        j.step("SMRF sobre 12,4 M puntos", 0.15, expected_s=eta)   # avance por paso
        _execute(...)
        j.step("Contando clases", 0.90)
        j.outputs([out]); j.result(result)
    # al salir: 'done'. Si hay excepción: 'error' con el mensaje, y la excepción se relanza
```

- **Esquema SQLite:** `jobs(id, parent_id, pid, client, project_dir, tool, status, step, pct, started, ended, eta_s, params, result, error)`, `events(seq INTEGER PRIMARY KEY, job_id, ts, kind, step, pct, msg)`, `products(id, job_id, path, kind, size, mtime)` y `projects(dir, last_seen)`. Usa WAL y `busy_timeout=2000`, y cada escritura es una transacción corta.
- **Estados:** `queued` (llamada recibida) → `running` → `done` | `error` | `interrupted`. El estado `interrupted` lo pone el panel cuando el `pid` de un trabajo en `running` ya no existe, por ejemplo si se cerró Claude.
- **Trabajos hijos:** `job()` usa una `ContextVar`. Así, cuando `process_terrain` llama a `clean_noise`, `classify_ground`, etc., cada una queda como hija y el padre muestra "paso 3 de 5: MDT".
- **Porcentaje real o estimado:**
  - *Por paso* (siempre): cada herramienta declara sus fases. Por ejemplo, en `create_surface`: lectura, Delaunay, `faceraster`, relleno de vacíos, control de huecos (`quality.analyze`: agrupar celdas en la rejilla, calcular la huella, transformada de distancia, etiquetar huecos) y escritura de `_confianza.tif` y `_huecos.gpkg`. `quality.analyze` y `quality.refine` reciben un `on_step` opcional.
  - *Estimado dentro de un paso de PDAL*: el tiempo esperado sale de `quickinfo` (número de puntos) multiplicado por el rendimiento histórico de esa herramienta en `jobs.jsonl` (`seconds` / `points_processed`). El panel interpola la barra con el tiempo transcurrido y la muestra como "≈". Nunca pasa del 95 % hasta que llega el evento real.
  - *Porcentaje real* (mejora opcional): en pipelines que se pueden procesar por bloques, leer por trozos (si la versión de python-pdal instalada expone `Pipeline.iterator`; hay que verificarlo) para informar puntos procesados de verdad.
- **Errores:** `ToolError` y `RuntimeError` de PDAL quedan con su mensaje y el paso donde fallaron. Hoy esos fallos no dejan rastro.
- **Extra:** el mismo `j.step()` puede enviar `ctx.report_progress()` del SDK, mediante `anyio.from_thread.run`, para que el cliente de Claude también muestre avance si lo soporta.
- **Rendimiento:** escribir es barato (unas decenas de eventos por trabajo) y no toca el flujo de PDAL. Si el almacén falla, `job()` lo registra en stderr y **no** interrumpe la herramienta.

### 4.2 Arranque, puerto y un solo panel para todos

- Comando nuevo en `pyproject.toml`: `topo-mcp-ui = "topo_mcp.ui.app:main"`.
- Archivo de bloqueo `%LOCALAPPDATA%\topo-mcp\ui.json` con `{pid, port, token, version}`. Puerto por defecto 8765 (variable `TOPO_MCP_UI_PORT`). Si está ocupado por otro programa, se prueban los siguientes diez.
- Herramienta MCP nueva, **`open_dashboard`**: si `ui.json` apunta a un proceso vivo, devuelve su URL; si no, lanza `pythonw -m topo_mcp.ui` desacoplado (los mismos indicadores `DETACHED_PROCESS` que usa `viewers.open_files`) y abre el navegador con `webbrowser.open`. También puede arrancarse a mano o con un acceso directo.
- Opción `TOPO_MCP_UI_AUTOSTART=1`: el servidor MCP lanza el panel en su primera llamada a una herramienta.
- El panel se apaga solo tras unas horas sin clientes SSE ni trabajos activos.
- Al arrancar, el panel importa los `jobs.jsonl` de los proyectos conocidos (`projects`), para que el historial anterior a esta funcionalidad también aparezca.

### 4.3 API HTTP (JSON)

| Método y ruta | Devuelve |
|---|---|
| `GET /api/health` | versión, pid, trabajos activos |
| `GET /api/projects` | carpetas `topo_out` conocidas, número de trabajos, último uso |
| `GET /api/jobs?project=&status=&tool=&since=&limit=` | lista para el historial y "En curso" |
| `GET /api/jobs/{id}` | detalle: parámetros, pipeline, resultado, error, hijos, productos |
| `GET /api/jobs/{id}/events` | eventos del trabajo, para su línea de tiempo |
| `GET /api/stream` | **SSE**: `job.created`, `job.step`, `job.done`, `job.error`, `product.added`, con `id` = `events.seq` |
| `GET /api/products?project=&kind=` | productos con tipo (`cloud`, `dtm`, `confidence`, `gaps`, `contours`, `diff`, `png`, `csv`) |
| `GET /api/products/{id}/meta` | extensión, CRS (WKT y cadena proj4), resolución, estadísticas |
| `GET /api/products/{id}/thumb.webp` | miniatura en caché |
| `GET /api/products/{id}/render.png?style=hillshade\|confidence\|diff\|gaps&max=2048` | imagen georreferenciada para el mapa |
| `GET /api/products/{id}/geojson?simplify=` | GPKG/SHP/GeoJSON convertido a GeoJSON con OGR |
| `GET /api/products/{id}/file` | el archivo, con soporte de `Range` (para COG, COPC y descargas) |
| `GET /api/products/{id}/points.bin?max=2000000` | nube diezmada en binario para el visor 3D (fase 2) |
| `POST /api/actions/open` `{ids, app: qgis\|cloudcompare\|folder}` | usa `viewers.open_files` o `explorer /select,` |

El tipo de producto se deduce de los sufijos que ya genera `new_output`: `_dtm_`, `_confianza`, `_huecos`, `_curvas_`, `_cambios`, `_diferencia`, `_vista_`, `_perfil`.

### 4.4 Actualizaciones en el frontend

**SSE** (`EventSource`) con `Last-Event-ID`: si la conexión se corta, el panel retoma desde el último `seq` sin perder eventos. El servidor del panel revisa `events` por `seq > último` cada 300 ms (una consulta indexada, sin costo apreciable) y reparte los eventos nuevos a los clientes conectados. Si SSE falla (por un proxy corporativo, por ejemplo), hay respaldo con sondeo a `/api/jobs?since=` cada 2 s.

### 4.5 Pila tecnológica

- **Backend:** Starlette, uvicorn y sse-starlette (ya instalados), `sqlite3` de la biblioteca estándar, rasterio/OGR/matplotlib (ya usados en `render.py`) para miniaturas y vistas, y Pillow para WebP.
- **Frontend sin paso de compilación:** módulos ES, más **Preact + htm** (unos 5 KB, sin JSX ni Node) para los componentes. Todas las librerías van **copiadas en `topo_mcp/ui/static/vendor/`** con su licencia, para que funcione sin internet. Nada de CDN.
- **Mapa:** **OpenLayers** con **proj4js**:
  - Proyección nativa: se registra el CRS del producto con la cadena proj4 que entrega `/meta` (vía `pyproj`). Así no se reproyecta nada y las coordenadas mostradas son las del levantamiento (E/N en EPSG:9377).
  - MVP: el MDT con sombreado, la confianza y los cambios se muestran como `ImageStatic` georreferenciada. El PNG lo genera el backend con `LightSource` (el mismo código de `render_raster`) a un tamaño máximo de 2048 px y se cachea por `ruta+mtime`. Alcanza para MDT de hasta unos 4000 × 4000 celdas.
  - Más adelante: `ol/source/GeoTIFF` (geotiff.js) leyendo el TIF por `Range` y coloreado en la GPU, con lectura de cota bajo el cursor. Eso requiere escribir los MDT como COG (`gdal_translate -of COG`) o agregar overviews. No hace falta un servidor de teselas.
  - Vectores: curvas (maestras más gruesas según `TIPO`) y huecos con el mismo código de colores que `GAP_CATEGORIES` de `render.py`, para que el mapa y los PNG coincidan.
  - Mapa base: ninguno por defecto (sin internet). Opción de OSM/ortofoto en línea, que OpenLayers reproyecta solo.
- **Visor 3D (fase 2):** **three.js** con un `Points` cargado desde `points.bin` (Float32 XYZ relativo a un desplazamiento local más clase/intensidad en uint8, diezmado con voxel o muestreo aleatorio, como `render._load_points`). Es simple, no requiere conversores y va bien hasta unos 3 a 5 M de puntos. Para nubes grandes: **copc.js** sobre `/file` (con `Range`) para cargar por nivel de detalle los productos `.copc.laz`. **Potree** se descarta para el MVP: necesita PotreeConverter (un binario aparte) o la versión 2 con COPC, que es pesada de integrar y mantener.
- **Ventana nativa opcional:** `topo-mcp-ui --ventana` abre `QWebEngineView` con PySide6 apuntando a la URL local. Hay que declarar `pyside6` en `environment.yml` para no depender de que lo traiga matplotlib.

### 4.6 Seguridad

- Escucha **solo en `127.0.0.1`**. Nunca en `0.0.0.0`, y no es configurable sin una opción explícita.
- **Token aleatorio** en `ui.json` y en la URL inicial (al estilo de Jupyter), que luego pasa a una cookie `HttpOnly; SameSite=Strict`.
- Se verifica la cabecera `Host` (`127.0.0.1`/`localhost`), contra ataques de *DNS rebinding*, y `Origin` en todo `POST`. No hay CORS.
- **Los archivos se piden por id**, nunca por ruta. Solo se sirven rutas registradas en `products` o que estén dentro de un `topo_out` conocido. La protección es equivalente a la de `validate_pipeline`.
- En el MVP, las únicas acciones que cambian algo son abrir una aplicación o una carpeta. El panel no ejecuta procesamiento.

## 5. Bocetos de pantallas

**Inicio y trabajos en curso**

```text
┌────────────────────────────────────────────────────────────────────────────────────┐
│ ◆ topo-mcp   Proyecto: [ sample_data ▾ ]                       ● 2 activos   ☾  ⚙ │
├──────────────┬─────────────────────────────────────────────────────────────────────┤
│ ▸ En curso   │ EN CURSO                                                           │
│   Historial  │ ┌────────────────────────────────────────────────────────────────┐ │
│   Galería    │ │ process_terrain · levantamiento.laz        Claude Desktop      │ │
│   Mapa       │ │ Paso 3/5  MDT (TIN 0,5 m) · control de huecos                  │ │
│   3D         │ │ ████████████████████░░░░░░░░  68 %  ≈   02:14 / ~03:20         │ │
│   Comparar   │ │   ✓ clean_noise 0:41  ✓ classify_ground 1:02  ● create_surface │ │
│              │ └────────────────────────────────────────────────────────────────┘ │
│ PROYECTOS    │ ┌────────────────────────────────────────────────────────────────┐ │
│  sample_data │ │ classify_ground · obra2.laz                ✕ ERROR  0:03       │ │
│  D:\obra     │ │ "Sin CRS: pregunta al usuario el sistema de coordenadas…"      │ │
│              │ └────────────────────────────────────────────────────────────────┘ │
│              │ RECIENTES   12:34 analyze_gaps ✓ 96,8 % medido · 3 huecos …        │
└──────────────┴─────────────────────────────────────────────────────────────────────┘
```

**Historial y detalle de trabajo**

```text
┌ HISTORIAL ───────────────────────┬ DETALLE · create_surface · 12:34:55 · 4,1 s ─────┐
│ 12:34:50 ● clean_noise      2,3 s│ [Resumen] [Parámetros] [Pipeline PDAL] [Archivos]│
│    │                             │ ┌───────────┐ ┌───────────┐ ┌───────────┐        │
│ 12:34:50 ● classify_ground  0,4 s│ │ 96,8 %    │ │ 2,9 %     │ │ 0,3 %     │        │
│    │                             │ │ medido    │ │ interpol. │ │ enmascar. │        │
│ 12:34:52 ● classify_above   1,8 s│ └───────────┘ └───────────┘ └───────────┘        │
│    │                             │ Huecos: 3 · bajo edificación 1 · vegetación 1 ·  │
│ 12:34:55 ◉ create_surface   4,1 s│ sin datos 1 · mayor 1.240 m² (enmascarado)       │
│    ├── _confianza.tif            │ Productos: ▣ dtm_1m.tif ▣ confianza ▣ huecos.gpkg│
│    └── _huecos.gpkg              │ [Abrir en QGIS] [Carpeta] [Ver en mapa] [Copiar] │
│ 12:35:01 ● refine_dtm       0,9 s│                                                  │
└──────────────────────────────────┴──────────────────────────────────────────────────┘
```

**Mapa 2D**

```text
┌ MAPA · EPSG:9377 ───────────────────────────────────────────┬ CAPAS ──────────────┐
│                                                             │ ☑ MDT sombreado     │
│        (MDT con sombreado, curvas maestras/intermedias,     │ ☑ Curvas 1 m        │
│         polígonos de huecos semitransparentes)              │ ☑ Huecos por causa  │
│                    ┌──────────────────────┐                 │ ☐ Confianza  ▬▬▬○ 60│
│                    │ Hueco #2 · sin_datos │                 │ ☐ Cambios refinado  │
│                    │ 1.240 m² · máx 18 m  │                 │ LEYENDA             │
│                    │ acción: enmascarado  │                 │ ■ edificación       │
│                    └──────────────────────┘                 │ ■ vegetación        │
│ E 4 880 123,4  N 2 070 088,1  Z 1 512,37 m        ⊕ 1:2000  │ ■ sin datos         │
└─────────────────────────────────────────────────────────────┴─────────────────────┘
```

**Comparar (fase 2)**: dos mapas sincronizados, o uno con cortina `◀ | ▶`. Por ejemplo, MDT frente a MDT refinado, con un histograma de `_cambios.tif` y las métricas RMS, máximo de subida y máximo de bajada.

## 6. Plan por fases

| Fase | Alcance | Esfuerzo aproximado |
|---|---|---|
| **0. Instrumentación** | `progress.py` (`job()`, `step()`, almacén SQLite, `ContextVar` para trabajos hijos); envolver las 23 herramientas en `server.py`; `on_step` en `quality.analyze` y `quality.refine`; registrar también los errores; pruebas en `tests/test_progress.py` | 1,5 a 2 días |
| **1. MVP** | `topo_mcp/ui/` (Starlette, API, SSE, importador de `jobs.jsonl`, miniaturas); pantallas En curso, Historial, Detalle y Galería; mapa 2D con MDT sombreado, confianza, curvas y huecos; acciones de abrir en QGIS o carpeta; herramienta `open_dashboard`; comando `topo-mcp-ui`; seguridad (sección 4.6) | 5 a 7 días |
| **1.5 Pulido** | Tema claro/oscuro, formato de números `es-CO`, ventana PySide6, ETA por rendimiento histórico, estado `interrupted`, apagado por inactividad | 2 días |
| **2. 3D y comparación** | Visor three.js (`points.bin`), filtro de clases; vista Comparar con cortina e histograma; MDT como COG y `ol/source/GeoTIFF` con cota bajo el cursor | 5 a 6 días |
| **3. Informes y control** | Informe HTML/PDF del proyecto a partir de `jobs.jsonl` (ya está en la hoja de ruta del README); copc.js para nubes grandes; opcionalmente, lanzar o cancelar trabajos desde el panel (ver la sección 7) | 4 a 6 días |

Cambios concretos en el código existente (fases 0 y 1):

- `server.py`: un `with job(...) as j:` por herramienta. `_execute` recibe `j` para marcar "Ejecutando pipeline PDAL" y registrar los productos. `process_terrain` declara sus 5 pasos. Herramienta nueva, `open_dashboard`.
- `workspace.log_job`: sin cambios de formato. Además avisa a `progress` de los productos para que el panel los indexe aunque una herramienta no use `job()`.
- `quality.py`: parámetro opcional `on_step: Callable[[str, float], None] | None = None`.
- `pyproject.toml`: comando `topo-mcp-ui`; `package-data` para `ui/static/**`.
- `environment.yml`: declarar `pyside6` (solo si se adopta la ventana nativa).
- `docs/`: guía de uso del panel e instrucciones para actualizar las librerías JS copiadas.

## 7. Riesgos y preguntas abiertas

**Riesgos**

- **El porcentaje dentro de PDAL es estimado.** Hasta tener lectura por bloques, la barra de un `filters.smrf` largo se basa en el rendimiento histórico. Se marca con "≈" para no dar una precisión falsa.
- **Rásters grandes:** `ImageStatic` a 2048 px pierde detalle en levantamientos extensos. La fase 2 (COG + GeoTIFF en el navegador) lo resuelve.
- **Concurrencia en SQLite** con varios procesos MCP: WAL con transacciones cortas es suficiente para este volumen de eventos, pero conviene probarlo con dos clientes simultáneos.
- **Antivirus o políticas corporativas** que bloqueen puertos locales o `pythonw` desacoplado: se documentará el arranque manual.
- **Mantenimiento de las librerías JS copiadas** (OpenLayers, proj4, Preact, three.js): hay que fijar versiones y conservar sus licencias en el repo.
- **Coherencia entre el almacén y los archivos:** si el usuario borra o mueve productos, el panel debe mostrarlos como "no encontrado" en lugar de fallar (se compara `mtime` y existencia del archivo).

**Preguntas para el usuario**

1. ¿Prefiere el panel en el **navegador**, en una **ventana propia** (PySide6) o ambas opciones?
2. ¿El panel debe **solo mostrar** (propuesta del MVP) o también **lanzar trabajos**, por ejemplo repetir con otros parámetros o cancelar? Lanzarlos desde el panel implica un ejecutor propio fuera de Claude y cambia el modelo de seguridad. Cancelar a mitad de un pipeline PDAL solo es posible entre pasos.
3. ¿Debe arrancar **solo** con el servidor MCP (`TOPO_MCP_UI_AUTOSTART`) o únicamente cuando se pida (`open_dashboard`)?
4. ¿Hace falta un **mapa base** (ortofoto u OSM en línea), o basta con trabajar sin internet sobre los productos?
5. ¿Qué tamaño típico tienen sus nubes (puntos y GB)? Eso define si el visor 3D puede quedarse con LAZ diezmado o necesita COPC desde el principio.
6. ¿El **informe de entrega** (fase 3) debe seguir algún formato específico (de un cliente, de una entidad pública o una norma ASPRS/IGAC)?
7. ¿Se compartirá el panel con otras personas en la red local? La propuesta lo prohíbe por seguridad (solo `127.0.0.1`).
