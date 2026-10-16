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
| Memoria insuficiente con nubes grandes | Recorta (`clip`) o submuestrea (`thin`) antes de clasificar. El teselado automático está en la hoja de ruta. |
