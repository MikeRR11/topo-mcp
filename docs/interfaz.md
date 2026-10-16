# Panel de seguimiento (topo-mcp-ui)

El panel es una página local que muestra en el navegador lo que topo-mcp está haciendo y lo que ya produjo. Claude sigue siendo quien procesa: el panel **solo muestra** (no lanza ni cancela trabajos) y funciona **sin internet**.

## Cómo se abre

- **Solo.** Cuando una herramienta de procesamiento empieza, topo-mcp arranca el panel en segundo plano (si no estaba corriendo) y abre el navegador. Lo hace **una vez**: los trabajos siguientes no abren pestañas nuevas, y si ya hay un navegador conectado al panel (por ejemplo desde otro cliente de Claude), tampoco abre otra.
- **A mano.** Ejecuta `topo-mcp-ui` (o `python -m topo_mcp.ui`) en el entorno `nubes`. Si el panel ya está corriendo, el comando solo abre el navegador en él.
- Para que no se abra solo, define `TOPO_MCP_UI_AUTOOPEN=0` en la configuración del servidor MCP.

El enlace que se abre lleva un token (`/?token=…`). El panel lo cambia por una cookie y lo quita de la barra de direcciones. Si reinicias el panel, las pestañas viejas muestran «La sesión del panel cambió»: vuelve a abrirlo con `topo-mcp-ui`.

## Pantallas

| Pantalla | Qué muestra |
|---|---|
| **En curso** | Una tarjeta por trabajo activo, o terminado en la última media hora: herramienta, archivo de entrada, paso actual, barra de avance, tiempo transcurrido y restante, subtrabajos (por ejemplo, los pasos de `process_terrain`), errores con su mensaje y los productos a medida que aparecen. Debajo, los trabajos recientes. |
| **Historial** | Línea de tiempo agrupada por proyecto (carpeta `topo_out`) y por día, con filtros por herramienta, estado y texto. Al elegir un trabajo se abre su **detalle**: *Resumen* (métricas como % de suelo medido, interpolado y enmascarado, huecos por causa, RMS del cambio, volúmenes y puntos por clase), *Parámetros*, *Pipeline PDAL* (formateado y copiable), *Archivos* (con acciones) y *Eventos*. |
| **Galería** | Miniaturas de todos los productos (nubes, MDT, confianza, huecos, curvas, cambios e imágenes), filtrables por tipo. Al hacer clic se ve la vista grande (la misma de la herramienta `view`) y los metadatos: CRS, resolución, rango de cotas y puntos. |
| **Mapa 2D** | El MDT sombreado, la confianza, los cambios, los huecos coloreados por causa (con el contorno rojo discontinuo si se enmascararon) y las curvas (las maestras más gruesas, con su cota al acercarse). Cada capa tiene casilla, selector de archivo, opacidad y leyenda. Abajo se leen E, N y la cota Z bajo el cursor. Al hacer clic en un hueco se ve su área, su distancia máxima y la acción tomada. El mapa trabaja en el CRS del producto (por ejemplo EPSG:9377), sin mapa base. |

**Porcentaje con «≈».** PDAL no informa avance dentro de un filtro. Cuando una herramienta declara cuánto suele tardar un paso, la barra avanza con el tiempo, nunca pasa del 95 % de ese paso y se marca con «≈». Sin «≈», el porcentaje es el que declaró la herramienta.

**Acciones sobre un archivo.** *Ver*, *Mapa*, *QGIS*, *CloudCompare* (nubes), *Carpeta* (abre el Explorador con el archivo seleccionado), *Descargar* y *Copiar ruta*. QGIS y CloudCompare se buscan como en `open_in_viewer` (variables `TOPO_MCP_QGIS` y `TOPO_MCP_CLOUDCOMPARE`).

## Historial anterior al panel

Los `jobs.jsonl` de los proyectos conocidos se importan solos al arrancar el panel y luego cada 15 s. Para agregar un proyecto que el panel todavía no conoce, usa **Importar historial…** en la barra lateral (acepta la carpeta del proyecto, su `topo_out` o la ruta del `jobs.jsonl`), o ejecuta:

```powershell
topo-mcp-ui --import "D:\levantamientos\obra2" --import-only
```

La importación no duplica: si una línea corresponde a un trabajo que ya se vio en vivo, completa ese trabajo con el pipeline y el resultado.

## Dónde guarda las cosas

| Archivo | Para qué |
|---|---|
| `%LOCALAPPDATA%\topo-mcp\estado.db` (macOS/Linux: `~/.local/share/topo-mcp/estado.db`) | Almacén compartido SQLite (modo WAL). Escriben todos los procesos MCP y lee el panel. Se puede borrar: se reconstruye desde los `jobs.jsonl`. |
| `ui.json` (misma carpeta) | Puerto, token y PID del panel en ejecución. |
| `ui.log` | Registro del panel cuando se arranca en segundo plano. |
| `cache\` | Miniaturas e imágenes del mapa, regeneradas si el archivo cambia. Se puede borrar. |

`jobs.jsonl` sigue siendo el registro de trazabilidad de cada proyecto; el panel no lo modifica.

## Variables de entorno

| Variable | Efecto |
|---|---|
| `TOPO_MCP_UI_AUTOOPEN=0` | No arrancar ni abrir el panel al iniciar un trabajo. |
| `TOPO_MCP_STATE_DB` | Ruta alternativa del almacén (y de `ui.json`, `ui.log` y `cache`). |
| `TOPO_MCP_UI_PORT` | Puerto inicial (8765 por defecto). Si está ocupado, se prueban los 19 siguientes. |
| `TOPO_MCP_UI_IDLE_HOURS` | Horas sin navegadores ni trabajos activos antes de que el panel se apague solo (8 por defecto; 0 = nunca). |
| `TOPO_MCP_CLIENT` | Nombre del cliente que se muestra en la tarjeta (por ejemplo, «Claude Desktop»). |

## Seguridad

- Escucha solo en `127.0.0.1`.
- Toda la API exige el token de la instancia. Además se verifican las cabeceras `Host` y `Origin`.
- Los archivos se piden por id de producto registrado, nunca por ruta.
- En esta versión las únicas acciones son abrir una aplicación o una carpeta.

## Si algo no funciona

- **No se abre el navegador.** Revisa `ui.log` y arranca el panel a mano con `topo-mcp-ui`. Algunos antivirus o políticas corporativas bloquean procesos `pythonw` desacoplados o puertos locales.
- **Un trabajo quedó «Interrumpido».** El proceso de Claude que lo ejecutaba se cerró antes de terminar.
- **Un archivo aparece como «No encontrado».** Se movió o se borró del disco; el historial lo conserva.

## Librerías incluidas

Están copiadas en `topo_mcp/ui/static/vendor/`, junto con su licencia, para que el panel funcione sin internet:

| Librería | Versión | Origen | Licencia |
|---|---|---|---|
| OpenLayers (`ol.js`, `ol.css`) | 10.6.1 | `https://cdn.jsdelivr.net/npm/ol@10.6.1/dist/ol.js` y `/ol.css` | BSD-2-Clause |
| proj4js (`proj4.js`) | 2.19.10 | `https://cdn.jsdelivr.net/npm/proj4@2.19.10/dist/proj4.js` | MIT |

Para actualizarlas, descarga los mismos archivos con la versión nueva fijada, reemplázalos junto con su `LICENSE.md` y revisa el Mapa 2D.
