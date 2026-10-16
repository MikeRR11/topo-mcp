# topo-mcp

Servidor MCP para procesar nubes de puntos topográficas con lenguaje natural desde Claude.
El motor es **PDAL + GDAL**. La visualización se hace con vistas PNG que el propio modelo revisa, y con **QGIS / CloudCompare**.

> "Limpia el ruido de `levantamiento.laz`, clasifica el suelo, genera un MDT a 0,5 m y curvas cada metro en DXF."

## Herramientas (23)

| Etapa | Herramientas |
|---|---|
| Inspección | `inspect_cloud` (CRS, densidad, clases), `inspect_raster` |
| Preparación | `reproject` (asignar/transformar CRS, incluso compuestos con geoide), `clean_noise`, `thin`, `clip`, `merge_clouds`, `convert_format` (LAZ/LAS/COPC/CSV/PLY) |
| Clasificación | `classify_ground` (SMRF / CSF / PMF), `classify_above_ground` (vegetación 3-4-5 y edificaciones 6) |
| Superficies | `create_surface` (MDT TIN/IDW, MDS, CHM, intensidad), `make_contours` (GPKG/DXF/SHP con maestras, generalizadas), `extract_profile` |
| Calidad del MDT | `analyze_gaps` (mapa de huecos por causa: edificación, vegetación, sin datos), control de huecos en `create_surface` (máscara + `*_confianza.tif` + `*_huecos.gpkg`), `refine_dtm` (despike y suavizado con tope de cambio vertical) |
| Cálculo | `compute_volume` (corte/relleno contra cota o superficie, dentro de un polígono), `compare_surfaces` (DoD) |
| Visualización | `view` (planta/frontal/lateral por elevación, clase, intensidad o RGB; ráster con sombreado y curvas), `open_in_viewer` |
| Flujo completo | `process_terrain`: ruido → suelo → MDT → curvas → imagen de control |
| Avanzado | `run_pipeline` (pipeline PDAL validado), `list_pdal_stages`, `job_history` |

## Principios de diseño

- **Los originales no se tocan.** Todo se escribe en `<carpeta del insumo>/topo_out/` y nunca se sobrescribe; si un nombre existe, se agrega `_2`, `_3`, etc.
- **Trazabilidad.** Cada operación queda en `topo_out/jobs.jsonl` con sus parámetros, el pipeline PDAL, los insumos, los productos y el tiempo.
- **CRS obligatorio.** Las operaciones métricas fallan si no hay CRS o si está en geográficas. No se supone nada.
- **Validación previa.** Se rechazan parámetros fuera de rango, rásters demasiado grandes y etapas PDAL con código arbitrario (`filters.python`, etc.).
- **Verificación visual.** Las herramientas devuelven imágenes para que Claude compruebe el resultado antes de darlo por bueno.

## Instalación (Windows)

```bash
winget install CondaForge.Miniforge3
conda env create -f environment.yml
```

Probar:

```bash
%LOCALAPPDATA%\miniforge3\envs\nubes\python.exe -m pytest tests -q
```

## Conectarlo a Claude

**Claude Code** (desde esta carpeta):

```bash
claude mcp add topo -- "%LOCALAPPDATA%\miniforge3\envs\nubes\python.exe" -m topo_mcp.server
```

**Claude Desktop**: en `%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "topo": {
      "command": "C:\\Users\\<usuario>\\AppData\\Local\\miniforge3\\envs\\nubes\\python.exe",
      "args": ["-m", "topo_mcp.server"],
      "env": {
        "PYTHONPATH": "D:\\MICHAEL ROJAS\\Dream\\topo-mcp",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

Variables opcionales:
- `TOPO_MCP_WORKDIR`: base para rutas relativas y carpeta de salida común.
- `TOPO_MCP_QGIS` y `TOPO_MCP_CLOUDCOMPARE`: ruta de los ejecutables si no están en la ubicación estándar.

## Datos de prueba

```bash
python tests\make_sample.py sample_data\terreno.laz
```

Genera 200 × 200 m en EPSG:9377 (MAGNA-SIRGAS Origen Nacional) con terreno ondulado, 60 árboles, arbustos, una edificación de 6 m y ruido alto y bajo.

## Limitaciones actuales

- Las vistas PNG muestrean hasta 1,5 M puntos. Para nubes muy grandes, usa `open_in_viewer` o convierte a COPC.
- `classify_above_ground` es geométrica y orientativa. Para producción, revisa en CloudCompare o QGIS.
- Las nubes se cargan en memoria en las etapas no transmisibles (clasificación, TIN). Para archivos de varios GB conviene teselar primero.

## Hoja de ruta

1. Teselado automático y procesamiento por bloques para archivos grandes.
2. Informe PDF/HTML del trabajo a partir de `jobs.jsonl`.
3. Extracción de bordes de vía, taludes, líneas de quiebre y secciones transversales sobre un eje.
4. Visor web Potree/COPC.
5. Clasificación con modelos de deep learning (p. ej. Open3D-ML) como alternativa a la geométrica.
