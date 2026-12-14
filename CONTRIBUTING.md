# Cómo contribuir a topo-mcp

> **English:** contributions are welcome in English or Spanish. Issues and pull requests can be written in either language; the code comments and the documentation of the project are in Spanish. See the [English summary](README.en.md).

Gracias por querer mejorar topo-mcp. Este proyecto produce MDT, curvas y volúmenes que otras personas usan para diseñar y medir obra, así que aquí importa más que un cambio esté **medido** que que esté **rápido**. Esta guía explica cómo preparar el entorno, qué se espera de un cambio y cómo proponerlo.

## Formas de contribuir

- **Reportar un error.** Abre un [issue de error](../../issues/new/choose). Lo más útil: la versión, el sistema operativo, la nube (formato, CRS, densidad, sensor o software que la generó), la herramienta y sus parámetros, y las líneas de `topo_out/jobs.jsonl` de la operación que falló.
- **Contar un caso real.** Si usaste topo-mcp con datos de un proyecto y comparaste contra puntos de control, otro software o un MDT oficial, esas cifras valen mucho, aunque el resultado haya sido malo. Abre un issue con la plantilla «Caso de validación».
- **Mejorar la documentación.** Erratas, explicaciones confusas, ejemplos que no funcionan.
- **Proponer o programar una función.** Abre primero un issue para discutir el diseño: muchas decisiones de este proyecto (por ejemplo, no suponer nunca el CRS ni el datum vertical) son deliberadas.

## Preparar el entorno

Necesitas [Miniforge](https://github.com/conda-forge/miniforge). PDAL y GDAL se instalan con conda, no con pip.

```bash
git clone https://github.com/MikeRR11/topo-mcp.git
cd topo-mcp
conda env create -f environment.yml   # crea el entorno «nubes» e instala topo-mcp en modo editable
conda activate nubes
topo-mcp-setup check                  # comprueba librerías y que el servidor arranca
python -m pytest -q                   # batería de pruebas
```

Las pruebas usan datos sintéticos generados por `tests/make_sample.py`. Algunas se saltan solas cuando falta algo opcional: el núcleo Rust (ver [instalación](docs/instalacion.md)) o los datos del arnés `bench/`, que no están en el repositorio.

## Qué se espera de un cambio

1. **Pruebas.** Toda función nueva o error corregido lleva su prueba en `tests/`. La suite tiene que pasar completa antes de pedir revisión; la CI de GitHub la corre en cada pull request.
2. **Nada en silencio.** Si una herramienta interpola, descarta, supone o corrige algo, lo dice en su resultado. Este es el principio más importante del proyecto ([README](README.md#principios)).
3. **Cambios que tocan la clasificación de suelo o el MDT.** Hay que medirlos con el arnés de validación ([`bench/README.md`](bench/README.md)) frente a la línea base oficial y adjuntar las cifras en el pull request. Si no tienes las teselas del arnés, dilo en el pull request: se correrá en la revisión. Un cambio que mejora un caso y empeora otro no se acepta por defecto: se discute.
4. **Herramientas MCP.** Si añades o cambias parámetros de una herramienta, regenera la referencia con `python scripts/gen_tool_docs.py` y revisa [`docs/arquitectura.md`](docs/arquitectura.md#cómo-agregar-una-herramienta).
5. **Documentación y registro de cambios.** Describe el cambio en la sección `[Sin publicar]` de [`CHANGELOG.md`](CHANGELOG.md) (formato Keep a Changelog).
6. **Sin datos ni rutas locales.** No subas nubes, rásters, `bench/datasets.json` ni rutas de tu máquina. Los datos de prueba nuevos se generan en el código o se descargan de una fuente abierta citada.

### Estilo

- Python 3.11 o superior, con anotaciones de tipo en las funciones públicas.
- Comentarios, mensajes al usuario y documentación en español. Los nombres de funciones y parámetros siguen como están.
- Mensajes de commit con el formato `tipo(ámbito): descripción`, por ejemplo `fix(volumen): ignora el nodata en el polígono`. Tipos habituales: `feat`, `fix`, `docs`, `test`, `perf`, `bench`.

## Proponer el cambio

1. Haz un fork y crea una rama desde `main`.
2. Haz commits pequeños y con sentido propio.
3. Abre un pull request y completa la plantilla. Enlaza el issue si lo hay.
4. Un mantenedor lo revisa. Puede pedir mediciones adicionales antes de aceptarlo.

## Licencia de las contribuciones

topo-mcp se distribuye bajo la [GNU GPL v3 o posterior](LICENSE). Al enviar una contribución aceptas que se publique bajo esa misma licencia y declaras que tienes derecho a hacerlo (por ejemplo, que tu empleador no reclama el código).

## Cómo reportar una conducta inaceptable

Este proyecto sigue el [Código de Conducta](CODE_OF_CONDUCT.md). Para reportar un incidente de forma privada, escribe al mantenedor por el medio de contacto de su perfil de GitHub, o usa el formulario privado de la pestaña *Security* del repositorio si el asunto también afecta a la seguridad. Los reportes se tratan con confidencialidad.

## Problemas de seguridad

No abras un issue público para una vulnerabilidad. Sigue la [política de seguridad](SECURITY.md).
