# Instalación y conexión

## Requisitos

- Windows 10/11, macOS o Linux.
- [Miniforge](https://github.com/conda-forge/miniforge) (conda con el canal conda-forge). PDAL y GDAL se instalan mejor con conda que con pip, sobre todo en Windows.
- Claude Code o Claude Desktop.
- Opcional: [QGIS](https://qgis.org) ≥ 3.18, que lee COPC de forma nativa, y [CloudCompare](https://www.cloudcompare.org) para revisar los resultados.

## 1. Clonar y crear el entorno

```bash
git clone https://github.com/MikeRR11/topo-mcp.git
cd topo-mcp
conda env create -f environment.yml
conda activate nubes
```

[`environment.yml`](../environment.yml) crea el entorno `nubes` con Python 3.12, PDAL, python-pdal, GDAL, rasterio, pyproj, shapely, laspy, SciPy, matplotlib, pytest y el SDK de MCP (`mcp>=2.3`). También **instala topo-mcp en modo editable**, así que los cambios en el código se usan sin reinstalar. Quedan disponibles dos comandos:

| Comando | Qué hace |
|---|---|
| `topo-mcp` | Arranca el servidor MCP por stdio (normalmente lo lanza Claude, no tú). |
| `topo-mcp-setup` | Comprueba la instalación y registra el servidor en Claude. |

Para actualizar un entorno existente tras un `git pull`: `conda env update -f environment.yml --prune`.

**Dependencias opcionales «ml».** `environment.yml` incluye `lightgbm`, `scikit-learn` y `condeltri` (marcadas `# ml`). Solo las usan el arnés `bench/` y las funciones experimentales de la fase de calidad 2 (árbitro de suelo, líneas de quiebre). Si no las necesitas, puedes borrar esas tres líneas antes de crear el entorno.

## 2. Comprobar

```bash
topo-mcp-setup check
```

Verifica las librerías, el ejecutable `pdal`, que el servidor arranca y responde con sus herramientas, y si QGIS y CloudCompare están instalados (son opcionales). Para la batería de pruebas completa:

```bash
python -m pytest -q
```

Las pruebas usan nubes sintéticas generadas al vuelo, así que no necesitan datos propios. Para regenerar las nubes de ejemplo de `sample_data/`:

```bash
python tests/make_sample.py sample_data/terreno.laz
python tests/make_sample.py sample_data/terreno_huecos.laz --gaps
```

## 3. Conectar con Claude

`topo-mcp-setup` registra el servidor con **el Python del entorno desde el que lo ejecutas**, así que el entorno debe estar activado (o hay que llamarlo con su ruta completa). Todos los subcomandos aceptan `--dry-run` para ver qué harían sin cambiar nada.

### Claude Code

```bash
topo-mcp-setup code              # alcance de usuario: disponible en todos tus proyectos
topo-mcp-setup code --scope project   # o solo en el proyecto actual (crea .mcp.json)
```

Usa la CLI `claude` (`claude mcp add`). Para verificar: `claude mcp get topo`. El servidor se toma al abrir una sesión nueva.

### Claude Desktop

Claude Desktop guarda su configuración en memoria y **reescribe `claude_desktop_config.json` al cambiar preferencias o al cerrarse**. Una edición hecha con la app abierta se pierde. Por eso el registro se hace con la app cerrada:

```bash
topo-mcp-setup desktop --wait --relaunch
```

Con `--wait` el comando espera a que cierres Claude Desktop (icono de la bandeja del sistema → **Quit**; cerrar la ventana no basta), escribe la configuración con copia de seguridad (`claude_desktop_config.json.bak-AAAAMMDD-HHMMSS`) y, con `--relaunch`, vuelve a abrir la app.

Ubicación de la configuración: Windows `%APPDATA%\Claude\`, macOS `~/Library/Application Support/Claude/`, Linux `~/.config/Claude/`.

### Todo de una vez

```bash
topo-mcp-setup all --wait --relaunch
```

## Núcleo Rust (superficie LandXML)

`export_surface` y `surface_format='landxml'` de `process_terrain` usan un núcleo de cálculo en Rust, `rust/topo_core`. Va con interfaz C, se carga con ctypes y no usa crates de terceros. La biblioteca compilada no está en el repositorio: hay que generarla una vez. Sin ella, solo esas dos funciones fallan, con un error que da la orden para compilarla; el resto del servidor funciona igual.

En Windows sin permisos de administrador (sin Visual Studio) se usa el destino GNU de conda-forge, en un entorno aparte para no tocar `nubes`:

```bash
conda create -n rust-dev -c conda-forge rust rust-std-x86_64-pc-windows-gnu gcc_win-64
conda activate nubes
python scripts/build_core.py
```

`scripts/build_core.py` busca por omisión el entorno `rust-dev` junto al de `nubes`; otro se indica con `--rust-env` o con la variable `TOPO_RUST_ENV`. Compila con `cargo build --release --offline` y deja `topo_core.dll` en `topo_mcp/_lib/`. En Linux y macOS basta con tener `cargo` en el `PATH`: se genera `libtopo_core.so` o `libtopo_core.dylib`.

**Binario de referencia de la versión 0.5.0** (Windows, destino GNU; la fuente `rust/topo_core` no ha cambiado desde H58):

| Archivo | Tamaño | SHA256 |
|---|---|---|
| `topo_mcp/_lib/topo_core.dll` | 388 846 bytes | `013014149a3d78b39c8fed802d066aa8c1168a62284a1b9d9282db8a3d407043` |

Para comprobar la tuya, en PowerShell: `Get-FileHash topo_mcp\_lib\topo_core.dll -Algorithm SHA256`.

La biblioteca compilada no se publica: cada instalación la genera con la orden de arriba. Sin ella, las pruebas que la necesitan (`tests/test_h58.py`) se saltan con el motivo «falta la DLL de Rust: ver docs/instalacion.md», y el resto de la suite corre igual.

## Rejillas de geoide (alturas en Colombia)

Para pasar alturas elipsoidales (GNSS, DJI) a alturas normales del datum vertical oficial de Colombia hay que instalar la rejilla del cuasigeoide. El datum es COLGVD2023 (`EPSG:11513`; compuesto con Origen Nacional: `EPSG:9377+11513`; con MAGNA-SIRGAS 2018 geográfico: `EPSG:11895`), y su modelo, QGeoidCOL2023 del IGAC, adoptado por la Res. IGAC 0515 de 2026. Esta rejilla no viene con el entorno ni con el repositorio.

```bash
projsync --file co_igac_QGeoidCOL2023.tif
```

`projsync` necesita conexión. Si no la tienes, descarga `https://cdn.proj.org/co_igac_QGeoidCOL2023.tif`, que tiene licencia CC BY 4.0 (IGAC), con atribución, y cópiala en la carpeta `Library\share\proj` del entorno conda (en Linux y macOS, `share/proj`). `PROJ_NETWORK` puede seguir desactivado.

- **Fuera del área de uso de la operación**, PROJ deja Z sin cambiar y sin error, aunque tenga la rejilla. Para QGeoidCOL2023, el área de uso de la operación de EPSG (11896) es «Colombia - mainland onshore» (longitud −79,1 a −66,87, latitud −4,23 a 12,52), más pequeña que la rejilla. Con un cambio de tipo de altura, `reproject` comprueba antes de escribir que la caja de la nube, en geográficas, quede dentro de esa área; si no, falla, nombra la operación, su área y la caja, y no escribe nada. Una nube de costa o de frontera que se salga hay que recortarla. Si la operación no declara área de uso, solo queda la comprobación posterior de que Z cambió.
- **Sin la rejilla**, `reproject` hacia `EPSG:9377+11513` falla con un error que indica qué archivo falta. Así no deja Z sin cambiar con una etiqueta falsa. Pasa lo mismo con cualquier transformación vertical que necesite una rejilla ausente; por ejemplo, EGM96 necesita `us_nga_egm96_15.tif`.
- **Si la nube no declara el tipo de altura** (CRS solo horizontal), declara antes su CRS real con `reproject(assign_crs=...)`. Para alturas elipsoidales usa un CRS 3D: `EPSG:4979` (WGS 84) o `EPSG:20045` (MAGNA-SIRGAS 2018). El tipo de altura nunca se supone.
- La anomalía de altura ζ de QGeoidCOL2023 va de unos 0 m en el nororiente a más de 20 m en el suroccidente. Por ejemplo, en Bogotá h = 2600 m equivale a H = 2576,64 m (altura normal). La rejilla no cubre San Andrés.
- **Nombre de la banda:** la banda de la rejilla se llama `geoid_undulation`. Es el nombre genérico que PROJ da a todas sus rejillas de geoide y viene de la conversión del archivo del IGAC: en QGeoidCOL2023, el valor es la anomalía de altura ζ de un cuasigeoide.
- **Sin σζ:** la Res. 0515 anuncia las desviaciones estándar de ζ, pero el IGAC aún no las publica (el archivo público trae latitud, longitud y ζ). topo-mcp no aplica ninguna σζ.
- **Plazo:** la Res. 0515 rige desde el día siguiente a su publicación en el Diario Oficial. El IGAC publica el modelo dentro de un año contado desde esa publicación; vencido ese año, la información oficial de alturas físicas usa solo QGeoidCOL2023, y mientras tanto GEOCOL 2004 sigue siendo válido.
- **Atribución:** un producto hecho con la rejilla cita «Modelo de alturas QGeoidCOL2023 del Instituto Geográfico Agustín Codazzi (IGAC), publicado con licencia CC BY 4.0 (Res. IGAC 0515 de 2026)». `inspect_cloud`, `reproject` y `check_accuracy` la dan en el bloque `modelo_alturas`.

## Variables de entorno opcionales

| Variable | Uso |
|---|---|
| `TOPO_MCP_WORKDIR` | Base para rutas relativas y carpeta de salida común (`<WORKDIR>/topo_out`). Sin ella, los productos van junto al insumo. |
| `TOPO_MCP_QGIS` | Ruta del ejecutable de QGIS, si no está en la ubicación estándar. |
| `TOPO_MCP_CLOUDCOMPARE` | Ruta del ejecutable de CloudCompare. |

## Problemas frecuentes

| Síntoma | Causa y solución |
|---|---|
| Claude dice que `topo-mcp` no está conectado | En Desktop, la entrada se perdió al reescribirse la configuración: ejecuta `topo-mcp-setup desktop --wait --relaunch` y cierra la app desde la bandeja. En Code, `topo-mcp-setup code` y abre una sesión nueva. |
| `No module named topo_mcp` | El paquete no está instalado en ese entorno: `pip install -e .` desde la carpeta del repo, o recrea el entorno con `environment.yml`. |
| `Cannot find gdalvrt.xsd (GDAL_DATA is not defined)` | Aviso inofensivo al usar PDAL fuera del servidor. Dentro del servidor lo resuelve `env.py`. |
| `No encontré qgis` / `cloudcompare` | Instálalo o define `TOPO_MCP_QGIS` / `TOPO_MCP_CLOUDCOMPARE`. |
| La operación se detiene por el CRS | Es intencional. Indica el sistema real con `reproject(assign_crs=...)` o, si sabes que está en metros, permite continuar con `allow_unknown_crs=True`. |
| Memoria insuficiente con nubes grandes | `process_terrain` tesela automáticamente (F3d) cuando la nube no cabe. Con nubes densas (DJI, ~1000 pts/m² o más) la red canónica baja a 125 o 62,5 m según la densidad de cabecera (H37), y aun así cada tesela con su buffer de 50 m reúne decenas de millones de puntos (~38 M a 1450 pts/m²: ~13 GB). Si ni la tesela mínima cabe, la herramienta lo dice antes de escribir nada: libera memoria, recorta con `clip` o, sabiendo que cambia los datos, reduce con `thin`. |
| Un script propio que importa numpy desde el Python del entorno `nubes` sin activarlo muere sin traza (excepción de Windows `0xc06d007f`, código de salida 127) en cuanto multiplica matrices (`a @ b`, `np.linalg.lstsq`) | No encuentra las DLL de BLAS/LAPACK del entorno. Activa el entorno (`conda activate nubes`), importa `topo_mcp.env` y llama a `env.configure()` antes que numpy, como hacen el servidor y las pruebas, o antepón `...\envs\nubes\Library\bin` al `PATH`. Para ver dónde muere: `python -X faulthandler`. |
