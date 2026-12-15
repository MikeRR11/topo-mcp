# Arquitectura

Este documento describe cómo está organizado el código, qué ocurre en una llamada a una herramienta, qué garantías de seguridad ofrece el servidor y cómo se extiende. Para instalarlo, ver [Instalación](instalacion.md). Para usarlo, ver [Flujo de trabajo](flujo-de-trabajo.md) y la [referencia de herramientas](herramientas.md).

## Mapa de módulos

| Módulo | Responsabilidad |
|---|---|
| [`topo_mcp/server.py`](../topo_mcp/server.py) | Punto de entrada. Crea el `MCPServer` con las instrucciones para el modelo (`INSTRUCTIONS`) y define las 36 herramientas. Cada herramienta valida los parámetros, arma el pipeline PDAL o llama a `terrain`/`quality`, y registra el trabajo. |
| [`topo_mcp/pdal_engine.py`](../topo_mcp/pdal_engine.py) | Motor PDAL: lectores y escritores por extensión (`reader_for`, `writer_for`), validación de pipelines (`validate_pipeline`, `BLOCKED_STAGES`, `ALLOWED_WRITERS`), ejecución (`run`, en streaming cuando el pipeline lo permite), metadatos (`quickinfo`, `class_counts`), CRS (`describe_crs`, `require_metric_crs`) y lectura/escritura de arrays NumPy (`read_arrays`, `write_array`), SMRF/PMF/ELM anclados (`run_anchored`) y por teselas canónicas (`run_canonical`; red de 500 a 62,5 m según la densidad de cabecera, `canonical_tile_m`, H37). |
| [`topo_mcp/terrain.py`](../topo_mcp/terrain.py) | Operaciones sobre rásters con GDAL y rasterio: relleno de huecos (`fill_nodata`), estadísticas, curvas de nivel con generalización (`contours`), perfiles, volúmenes de corte y relleno, y diferencia de superficies. |
| [`topo_mcp/quality.py`](../topo_mcp/quality.py) | Calidad del MDT: análisis de huecos por causa y acción (`analyze`), ráster de confianza, polígonos de huecos (`write_gaps_vector`), despike y suavizado con tope (`refine`). |
| [`topo_mcp/accuracy.py`](../topo_mcp/accuracy.py) | Exactitud vertical absoluta contra puntos de chequeo GNSS (ASPRS 2.ª ed., 2023): lectura del CSV, transformación explícita de CRS con control vertical (H17), cota bilineal y estado de la celda, estadística NVA/VVA (RMSEV con el error del levantamiento, sesgo, errores groseros, pendiente ≤ 10 %) y frases literales de la §7.15.1. Lo usa `check_accuracy`. |
| [`topo_mcp/qc.py`](../topo_mcp/qc.py) | Control de calidad de una entrega LiDAR (H60 paso 1): lectura por bloques (con los puntos legibles de un archivo truncado), inventario y validez, densidad, huecos, desajuste entre franjas, ANPS y regularidad, retornos por pulso y veredicto frente a la `spec`. Lo usa `qc_delivery`. |
| [`topo_mcp/xval.py`](../topo_mcp/xval.py) | Validación cruzada del MDT por bloques (H60 paso 2): retención determinista al azar y por bloques anclados, el MDT de los conservados con la cadena de `create_surface` y la huella de los datos, la bilineal de `check_accuracy`, la tabla por distancia y el área por distancia. Lo usa `cross_validate_dtm`. |
| [`topo_mcp/stockpile.py`](../topo_mcp/stockpile.py) | Base de un acopio tomada de su perímetro (H68): perímetro densificado con cotas bilineales, TIN restringido (shapely) o plano por mínimos cuadrados, celdas del borde, caída media hacia fuera, avisos, incertidumbre con el sesgo común cancelado y productos. Lo usa `compute_volume` con `base_perimeter`. |
| [`topo_mcp/registration.py`](../topo_mcp/registration.py) | Registro entre épocas sobre zonas estables (H69): bilineal estricta, gradiente por diferencias centrales, observabilidad (λ_min, con suavizado en metros), Gauss-Newton con pesos de Huber, residuo y LoD en lo estable, aviso de estabilidad (σ_MAD frente a las σ declaradas), guardia de memoria, superficie alineada y comprobación del registro para `compare_surfaces`. Lo usa `register_surfaces`. |
| [`topo_mcp/derivatives.py`](../topo_mcp/derivatives.py) | Derivadas del MDT (H61 paso 1): `gdal.DEMProcessing` con Horn, suelo de ruido de la pendiente, agregación por bloques, clases de pendiente con su tabla de áreas y polígonos. Lo usa `terrain_derivatives`. |
| [`topo_mcp/spot.py`](../topo_mcp/spot.py) | Cotas puntuales y extremos (H61 paso 2): rejilla anclada a múltiplos del paso, valor de la confianza en la celda, cumbres y fondos estrictos en un disco (candidatos por el cuadrado inscrito y comprobación exacta), GPKG, CSV PNEZD y DXF con la cabecera de `dxf_civil3d`. Lo usa `spot_heights`. |
| [`topo_mcp/hydro.py`](../topo_mcp/hydro.py) | Hidrología (H61 paso 3), propia con NumPy y SciPy: relleno por inundación con prioridad y ε (y el nivel sin ε para las depresiones), D8 con códigos de ESRI, acumulación en orden de cota rellena, orden de Strahler y tramos entre confluencias, ajuste de los puntos de desagüe y cuencas por el grafo inverso, guardia de memoria y escritura de los GPKG. Lo usa `hydrology`. |
| [`topo_mcp/landxml.py`](../topo_mcp/landxml.py) | Superficie TIN del MDT en LandXML 1.2 (H58): lectura del MDT, CRS horizontal y datum vertical, cabecera con el error de la simplificación, guardia de RAM; el cálculo lo hace el núcleo Rust. Lo usa `export_surface`. |
| [`topo_mcp/sections.py`](../topo_mcp/sections.py) | Eje, abscisado y secciones transversales (H52): lectura del eje (archivo, WKT o vértices), abscisas y rótulos, posiciones de las secciones (redondas, inicio, fin y PI con el umbral de deflexión), dirección por tangente o bisectriz, muestreo con el bilineal de `terrain`, cruces, y escritura en CSV, GPKG y DXF (cabecera de `dxf_civil3d`). Lo usa `cross_sections`. |
| [`topo_mcp/core.py`](../topo_mcp/core.py) | Carga con ctypes del núcleo `rust/topo_core` (si falta, error claro solo en la función que lo usa) y envoltorios de sus funciones: construcción y escritura del TIN y sus dos verificadores. |
| [`rust/topo_core`](../rust/topo_core) | Núcleo de cálculo en Rust, con interfaz C y sin crates de terceros: TIN₀, simplificación voraz restringida al contorno y los huecos del MDT (Delaunay exacto en enteros, error exacto por triángulo), escritura en flujo, y verificadores por muestreo y por recorte. Lo compila [`scripts/build_core.py`](../scripts/build_core.py). |
| [`topo_mcp/render.py`](../topo_mcp/render.py) | Vistas PNG con matplotlib: nubes (planta, frontal, lateral; por cota, clase, intensidad o RGB), rásters con sombreado o en escala divergente, mapa de huecos y perfiles. |
| [`topo_mcp/viewers.py`](../topo_mcp/viewers.py) | Localiza QGIS y CloudCompare (rutas estándar o `TOPO_MCP_QGIS` / `TOPO_MCP_CLOUDCOMPARE`) y abre archivos en un proceso independiente. |
| [`topo_mcp/workspace.py`](../topo_mcp/workspace.py) | Rutas de entrada (`resolve_input`) y salida (`output_dir`, `new_output`, `sibling_output` para productos derivados), no sobrescritura, registro de trabajos (`log_job`, `read_jobs`) y la excepción `ToolError`. |
| [`topo_mcp/env.py`](../topo_mcp/env.py) | Configura `GDAL_DATA`, `PROJ_DATA`, `PROJ_LIB`, `PATH` y `PDAL_DRIVER_PATH` a partir del intérprete, para que el servidor funcione sin activar el entorno conda. |
| [`topo_mcp/setup_claude.py`](../topo_mcp/setup_claude.py) | Comando `topo-mcp-setup`: `check` (dependencias y arranque real del servidor por stdio), `code` (registro en Claude Code con `claude mcp add`), `desktop` (registro en `claude_desktop_config.json` con copia de seguridad) y `all`. |
| [`scripts/gen_tool_docs.py`](../scripts/gen_tool_docs.py) | Genera [docs/herramientas.md](herramientas.md) a partir de las herramientas registradas. |
| [`tests/`](../tests) | Generador de nubes sintéticas y pruebas de extremo a extremo. |

Dependencias entre módulos: `server` usa todos los demás; `pdal_engine`, `terrain`, `quality` y `viewers` dependen de `workspace`; `quality` y `render` usan `pdal_engine.reader_for`. `workspace` no depende de ningún otro módulo del paquete.

## Flujo de una llamada

```mermaid
sequenceDiagram
    participant C as Cliente MCP (Claude)
    participant S as server.py
    participant W as workspace.py
    participant E as pdal_engine.py
    participant P as PDAL
    C->>S: tools/call (stdio, JSON-RPC)
    S->>W: resolve_input(path)
    S->>S: validar parámetros y CRS
    S->>W: new_output(insumo, sufijo, ext)
    S->>E: run(stages, allowed_out=topo_out)
    E->>E: validate_pipeline
    E->>P: Pipeline.execute / execute_streaming
    P-->>E: puntos procesados
    S->>W: log_job → topo_out/jobs.jsonl
    S-->>C: dict (JSON) o [Image, JSON]
```

1. **Arranque.** El cliente lanza `python -m topo_mcp.server` (o el comando `topo-mcp`) y se comunica por stdio. `env.configure()` se ejecuta antes de importar rasterio y PDAL. `main()` llama a `mcp.run("stdio")`.
2. **Entrada.** `resolve_input` convierte la ruta en absoluta (las relativas parten de `TOPO_MCP_WORKDIR` o del directorio actual) y falla si el archivo no existe.
3. **Validación.** Parámetros numéricos (`_check_positive`), CRS proyectado (`require_metric_crs`) y requisitos de datos, como la presencia de suelo (clase 2), antes de hacer ningún trabajo pesado.
4. **Pipeline.** La herramienta arma una lista de etapas PDAL: lector (`_reader`), filtros y escritor (`eng.writer_for` sobre una ruta de `new_output`).
5. **Ejecución.** `_execute` llama a `eng.run`, que **siempre** pasa por `validate_pipeline` con `allowed_out` igual a la carpeta `topo_out` del insumo. Los errores de PDAL se devuelven como `ToolError("PDAL falló: …")`.
6. **Postproceso.** Algunas herramientas siguen con GDAL, rasterio o NumPy sobre el producto recién creado. Por ejemplo, `create_surface` rellena huecos y aplica el control de huecos sobre su propio GeoTIFF.
7. **Registro.** `log_job` añade una línea a `topo_out/jobs.jsonl` con la fecha, la herramienta, **todos** los parámetros de la llamada (se capturan con `dict(locals())` al entrar), los insumos, los productos, el pipeline, el resultado y la duración. Las herramientas con postproceso (`create_surface`) llaman a `_execute(..., log=False)` y registran una sola entrada al final, con los productos derivados y el resultado definitivo.
   - **Desde H53, cada entrada añade, sin tocar las anteriores:**
     - `job_id`: el del trabajo de `progress`, creado al empezar la herramienta;
     - `parent_id`: la herramienta compuesta que la llamó; en los procesos hijos de `process_batch` llega por `TOPO_MCP_PARENT_JOB`;
     - `version`;
     - `inputs_meta`: nombre, tamaño y `mtime_ns` de cada entrada;
     - `outputs_meta`: nombre, tamaño y sha256 de cada salida.
   - **La línea se escribe entera o no se escribe.** Hay un bloqueo exclusivo entre procesos (`msvcrt.locking` sobre un byte fuera del contenido en Windows, `flock` en POSIX), y la línea va en una sola escritura `O_APPEND`. Sin el bloqueo, varios procesos de `process_batch` mezclaban líneas largas.
   - **Los lectores omiten las líneas dañadas y las avisan con su número.** Lo hacen `read_jobs`, `job_history` y `make_report`.
8. **Respuesta.** Un `dict` (salida estructurada) o una lista `[Image(path=png), json]` para las herramientas que devuelven imagen.

Hay dos variantes de este flujo:

- **Sin escritor PDAL.** `classify_above_ground` ejecuta el pipeline con `read_arrays` (también validado), reclasifica en NumPy y escribe con `write_array`. Así conserva el CRS, la escala y el formato de punto del original.
- **Solo ráster.** `make_contours`, `extract_profile`, `compute_volume`, `compare_surfaces`, `refine_dtm` y `analyze_gaps` trabajan directamente con GDAL y rasterio. Sus rutas de salida salen de `new_output`, y los productos derivados (`*_confianza.tif`, `*_huecos.gpkg`, `*_cambios.tif/.png`, PNG de perfiles y diferencias) de `sibling_output`, con la misma regla `_2`, `_3`…

`process_terrain` llama a las demás herramientas como funciones de Python. Cada paso queda registrado por separado en `jobs.jsonl`, y al final se añade una entrada de `process_terrain` con sus parámetros y productos. `view` registra la imagen que genera. No registran trabajo `inspect_cloud`, `inspect_raster`, `open_in_viewer`, `list_pdal_stages` ni `job_history`, que no escriben archivos.

## Diseño de seguridad

El modelo decide qué herramientas llamar y con qué parámetros, así que el servidor no confía en ellos. Estas son las garantías:

| Garantía | Dónde | Cómo |
|---|---|---|
| **Sin código arbitrario** | `pdal_engine.BLOCKED_STAGES` | Se rechazan las etapas que ejecutan código (`filters.python` y `readers.numpy`, que instala `pdal-plugins`; `filters.julia`, `filters.programmable`, `filters.predicate`, `filters.shell`), los ganchos de la API C++ (`filters.streamcallback`, `readers.memoryview`), los lectores y escritores de `pgpointcloud` y `tiledb`, y los lectores que abren archivos listados dentro de otro (`readers.tindex`, `readers.stac`). La lista se aplica aunque la etapa no esté instalada. `list_pdal_stages` tampoco las muestra. |
| **Orígenes de datos locales** | `pdal_engine.FILE_OPTIONS` | `raster` de `filters.colorization`, `filters.hag_dem` y `filters.dem`, y `datasource` de `filters.overlay`, deben ser archivos locales existentes: no se aceptan cadenas de conexión (`PG:…`) ni rutas remotas (`/vsicurl/…`). |
| **Escritores en lista blanca** | `pdal_engine.ALLOWED_WRITERS` | Solo `writers.las`, `writers.copc`, `writers.gdal`, `writers.raster`, `writers.text` y `writers.ply`. |
| **Etapas conocidas** | `validate_pipeline` | Cada etapa debe ser un objeto con `type` de la familia `readers.`, `filters.` o `writers.`, y existir en la instalación de PDAL (según `pdal --drivers`; si la CLI no está disponible, esta comprobación se omite). |
| **Entradas existentes** | `validate_pipeline`, `resolve_input` | Todo lector necesita un `filename` que exista en disco; en `run_pipeline`, un lector sin `filename` devuelve un `ToolError`. |
| **Los originales no se modifican** | `workspace.new_output` | Todas las salidas se escriben en archivos nuevos dentro de `topo_out`. |
| **Sin sobrescritura** | `new_output`, `sibling_output`, `validate_pipeline`, `write_array` | `new_output` y `sibling_output` añaden `_2`, `_3`… si el nombre existe; `validate_pipeline` y `write_array` rechazan cualquier salida que ya exista. |
| **Salidas confinadas a `topo_out`** | `validate_pipeline(allowed_out=…)` | Todo escritor debe apuntar dentro de la carpeta `topo_out` del primer insumo (o de `TOPO_MCP_WORKDIR/topo_out`). Esto también detiene nombres como `merge_clouds(output_name="../x")`. En `run_pipeline`, las rutas relativas de los escritores se resuelven dentro de esa carpeta (no en el directorio del proceso). |
| **CRS obligatorio para medir** | `require_metric_crs`, `terrain.require_projected_raster` | La clasificación de suelo, el MDT, el análisis de huecos, `process_terrain` y los volúmenes se detienen si no hay CRS o si es geográfico. Solo se continúa sin CRS con `allow_unknown_crs=True` explícito. |
| **Parámetros validados** | `_check_positive` y comprobaciones por herramienta | Resoluciones, celdas, pendientes, ventanas y umbrales deben ser > 0; rectángulos con mín. < máx.; geometrías del tipo correcto; límites de tamaño (400 M celdas en el MDT, 5.000 curvas, 200.000 muestras de perfil). |
| **Errores claros** | `workspace.ToolError` | Subclase del `ToolError` del SDK de MCP: el mensaje llega al modelo como error de la herramienta, en español y con la acción que corrige el problema, en lugar de una traza. |

`run_pipeline` es la vía para casos fuera del catálogo y pasa por la misma validación: resuelve las rutas de los lectores, exige que la primera entrada exista y confina las salidas a su `topo_out`.

## Convenciones de nombres de salida

Los productos se escriben en `<carpeta del insumo>/topo_out/`, o en `<TOPO_MCP_WORKDIR>/topo_out/` si esa variable está definida. Si el insumo ya está en `topo_out`, el producto queda en la misma carpeta y no se anidan carpetas.

El nombre es `<nombre del insumo>_<sufijo>.<ext>`, así que los sufijos se acumulan y el nombre cuenta la historia del archivo:

```text
terreno_huecos.laz
└─ terreno_huecos_ruido.laz
   └─ terreno_huecos_ruido_suelo_smrf.laz
      └─ terreno_huecos_ruido_suelo_smrf_clasificada.laz
         └─ terreno_huecos_ruido_suelo_smrf_clasificada_dtm_1m.tif
            ├─ …_dtm_1m_confianza.tif
            ├─ …_dtm_1m_huecos.gpkg
            └─ …_dtm_1m_refinado.tif  (+ _refinado_cambios.tif / .png)
```

Ese es el flujo paso a paso. `process_terrain` lleva la nube en memoria de ruido a MDT (F3b) y no escribe la nube de ruido, así que su cadena es más corta: `terreno.laz` → `terreno_suelo_smrf.laz` → `terreno_suelo_smrf_dtm_1m.tif`. El ruido detectado queda en el resultado (`noise`) y en `jobs.jsonl`.

| Herramienta | Sufijo | Extensión |
|---|---|---|
| `reproject` | `crs_<CRS>`, sin `:` y con `+` como `_` (p. ej. `crs_EPSG9377_11513`) | `.laz` / `.las` / `.copc.laz` |
| `clean_noise` | `ruido` (marca) o `limpia` (con `remove=True`) | ídem |
| `thin` | `thin_<cell>` | ídem |
| `clip` | `recorte` | ídem |
| `merge_clouds` | nombre completo `output_name` (por defecto `union`) | ídem |
| `convert_format` | `conv` | según formato |
| `classify_ground` | `suelo_<método>` | ídem |
| `classify_above_ground` | `clasificada` | `.laz` / `.las` |
| `create_surface` | `<kind>_<resolución>m` (+ `_confianza.tif`, `_huecos.gpkg` en MDT) | `.tif` |
| `analyze_gaps` | `huecos_<resolución>m` | `.png` |
| `refine_dtm` | `refinado` (+ `_cambios.tif`, `_cambios.png`) | `.tif` |
| `make_contours` | `curvas_<intervalo>m` | `.gpkg` / `.dxf` / `.shp` / `.geojson` |
| `extract_profile` | `perfil` | `.csv` + `.png` |
| `cross_sections` | `perfil_eje` y `secciones` (+ `_resumen.csv`) | `.csv` + `.png`, `.gpkg`, `.dxf` |
| `compare_surfaces` | `diferencia` | `.tif` + `.png` |
| `view` | `vista_<orientación>_<color_by>` | `.png` |

Los números se formatean con `:g`, de modo que `1.0` aparece como `1` y `0.5` como `0.5`. Los archivos COPC usan la doble extensión `.copc.laz` (`workspace.stem_of` la trata como una sola).

## Cómo agregar una herramienta

1. **Escribe la función en `server.py`**, en la sección que corresponda, con el decorador `@mcp.tool()`. Sigue el patrón del resto:
   - la descripción (docstring) en español; es lo que lee el modelo para decidir cuándo usarla;
   - parámetros con tipos y valores por defecto, y `Literal[...]` para las opciones cerradas;
   - `ToolError` para todo error esperado;
   - `resolve_input` para las entradas y `new_output` (o `_out_cloud`) para las salidas;
   - `_execute` si hay pipeline PDAL, o `log_job` si se trabaja con GDAL/rasterio.

   Ejemplo: extraer a un archivo nuevo solo ciertas clases ASPRS.

   ```python
   @mcp.tool()
   def extract_classes(path: str, classes: list[int],
                       output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
       """Copia a un archivo nuevo solo los puntos de las clases ASPRS indicadas
       (p. ej. [2] para suelo o [2, 9] para suelo y agua)."""
       if not classes:
           raise ToolError("Indica al menos una clase.")
       started = time.time()
       p = resolve_input(path)
       expr = " || ".join(f"Classification == {int(c)}" for c in classes)
       out = _out_cloud(p, "clases_" + "_".join(str(int(c)) for c in classes), output_format)
       stages = [_reader(p), {"type": "filters.expression", "expression": expr}, eng.writer_for(out)]
       result = _execute("extract_classes", {"path": path, "classes": classes}, [p], stages, out, started)
       result["classes"] = eng.class_counts(out)
       return result
   ```

2. **Si devuelve una imagen**, usa `@mcp.tool(structured_output=False)` y devuelve `[Image(path=png), json.dumps(datos, ensure_ascii=False)]`, como `view`, `analyze_gaps` o `extract_profile`.
3. **Si cambia el flujo recomendado**, actualiza `INSTRUCTIONS` en `server.py`: es la guía que recibe el modelo al conectarse.
4. **Agrégala a un grupo** en `GROUPS` de `scripts/gen_tool_docs.py`. Si no, aparece en una sección "Otras".
5. **Regenera la referencia:**

   ```bash
   python scripts/gen_tool_docs.py
   ```

   Revisa también los textos que citan el número de herramientas, como el README.
6. **Agrega pruebas** en `tests/`. El decorador devuelve la función original, así que las pruebas la llaman directamente:

   ```python
   def test_extract_classes(data):
       ground = s.classify_ground(s.clean_noise(str(data["base"]))["output"])
       res = s.extract_classes(ground["output"], classes=[2])
       assert list(res["classes"]) == ["2 Suelo"]
   ```

7. **Ejecuta la batería completa** (sección siguiente) y reconecta el servidor en el cliente para que tome la herramienta nueva.

## Pruebas

```bash
python -m pytest -q
```

Ejecútalo desde la raíz del repositorio con el entorno `nubes` (por ejemplo, `conda run -n nubes python -m pytest -q`). `pyproject.toml` fija `testpaths = ["tests"]`. Las pruebas no necesitan datos propios: generan las nubes en carpetas temporales de pytest y sus productos quedan en el `topo_out` de esas carpetas. Si `TOPO_MCP_WORKDIR` está definida, los productos van allí, así que conviene no tenerla definida al ejecutar las pruebas.

### Datos sintéticos: `tests/make_sample.py`

Genera una nube LAS 1.4 en EPSG:9377 (MAGNA-SIRGAS Origen Nacional), de 200 × 200 m, sin clasificar (clase 1):

- terreno ondulado analítico (`ground_z`) con unos 4 pts/m² de suelo (`spacing=0.5`) y ruido gaussiano de 3 cm;
- 60 árboles de copa esférica (4–12 m), 3.000 arbustos de 0,15–0,45 m y una edificación de techo plano de 20 × 15 m a 6 m de altura;
- 150 puntos de ruido aislados a ±15–40 m del terreno;
- `mound=<altura>`: un acopio cónico de radio 20 m, para probar volúmenes y diferencias;
- `gaps=True` (o `--gaps` en la línea de comandos): un **lago** de 15 m de radio sin retornos, un **bosque** denso de 25 × 25 m con dosel y sin suelo, y ningún punto de suelo bajo el **techo**.

```bash
python tests/make_sample.py sample_data/terreno.laz
python tests/make_sample.py sample_data/terreno_huecos.laz --gaps
```

### Qué se prueba

| Archivo | Prueba | Comprueba |
|---|---|---|
| `test_flow.py` | `test_inspect` | Número de puntos, CRS proyectado EPSG:9377 y conteo por clase |
| | `test_full_workflow` | Ruido → suelo → MDT → curvas (la generalización reduce las curvas a menos de la mitad) → DXF → perfil → clasificación sobre el suelo (una sola edificación, bien ubicada) → MDS → vista |
| | `test_volumes_and_difference` | Volumen del acopio cónico frente a su valor teórico (≈ 2.513 m³) y diferencia de superficies |
| | `test_guards` | Errores esperados: celda 0, etapa `filters.python`, archivo inexistente, pendiente negativa y CRS geográfico |
| | `test_run_pipeline_guards` | `filters.shell`, `readers.numpy` y `filters.overlay` con `PG:` bloqueados; lector sin `filename`; escritor relativo dentro de `topo_out` y `../` rechazado |
| `test_quality.py` | `test_analyze_gaps` | Causa y acción del lago (`sin_datos`, enmascarado), el bosque (`ocluido_vegetacion`, enmascarado) y el techo (`ocluido_edificacion`, interpolado) |
| | `test_dtm_gap_control` | Celdas enmascaradas, productos `*_confianza.tif` y `*_huecos.gpkg`, y la política `interpolate_all` |
| | `test_refine_dtm` | Eliminación de picos y pozos inyectados, y respeto de `max_change` en el suavizado |
| | `test_gaps_without_above_ground` | Sin `classify_above_ground`, el bosque sale como `ocluido_sin_clasificar` y se enmascara |
| | `test_create_surface_log_and_interpolated_fill` | Con `tin_max_edge_m` y `max_fill_px` pequeños el techo se rellena igualmente; la entrada de `jobs.jsonl` incluye todos los parámetros y los productos `*_confianza.tif` y `*_huecos.gpkg` |
| | `test_derived_outputs_not_overwritten` | Los productos derivados no se sobrescriben aunque se reutilice el nombre del MDT |
| | `test_above_ground_preserves_other_classes` | `classify_above_ground` conserva la clase 9 (agua) y el suelo |

Las pruebas validan el comportamiento del código, no la exactitud frente a levantamientos reales (ver la [guía de parámetros](parametros.md)).

## Nota sobre el SDK de MCP

El servidor usa la API del SDK oficial de Python **`mcp>=2.3`**:

```python
from mcp.server.mcpserver import Image, MCPServer

mcp = MCPServer("topo-mcp", instructions=INSTRUCTIONS, version=__version__)  # de topo_mcp/__init__.py
```

- La clase del servidor es `MCPServer`, en `mcp.server.mcpserver`. El código no es compatible con las versiones 1.x del SDK, que usaban otra API (`FastMCP`).
- Las herramientas que devuelven imagen usan `@mcp.tool(structured_output=False)`. Así su lista `[Image, texto]` se entrega como contenido no estructurado, sin esquema de salida. Las demás devuelven un `dict` o una `list`, que el SDK entrega como salida estructurada.
- `workspace.ToolError` hereda de `mcp.server.mcpserver.exceptions.ToolError`. Si el SDK no está instalado, hereda de `Exception`, de modo que los módulos de cálculo se pueden usar sin MCP.
- `@mcp.tool()` devuelve la función original, por eso `process_terrain` y las pruebas pueden llamar a las herramientas directamente.
