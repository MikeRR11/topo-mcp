---
name: topografia-nubes
description: Flujo de trabajo para procesar nubes de puntos LiDAR o fotogramétricas con las herramientas del servidor MCP topo-mcp (inspect_cloud, clean_noise, classify_ground, analyze_gaps, create_surface, make_contours, compute_volume, check_accuracy...). Úsala cuando el usuario pida un MDT, curvas de nivel, perfiles, secciones, volúmenes, exactitud vertical o control de calidad a partir de un archivo LAS, LAZ, COPC o E57. Also use it for English requests to build a DTM, contours or volumes from a point cloud with topo-mcp.
---

# Procesar una nube de puntos con topo-mcp

Esta skill guía el uso de las herramientas del servidor MCP `topo-mcp` (normalmente registradas como `topo`). Si esas herramientas no están disponibles en la sesión, dilo y remite a la [instalación](../../../docs/instalacion.md); no improvises el proceso con otros programas.

## Reglas que no se negocian

- **No supongas el CRS ni el datum vertical.** Si `inspect_cloud` no trae CRS, o está en geográficas, pregunta cuál es y usa `reproject`. Si las alturas son elipsoidales o no están declaradas, dilo: en Colombia la diferencia con las cotas sobre el nivel del mar supera los 20 m.
- **No inventes en silencio.** Cuando el MDT interpola, enmascara o descarta algo, explícalo al usuario con las cifras que devuelve la herramienta.
- **No confundas concordancia con exactitud.** Solo `check_accuracy` frente a puntos de chequeo independientes mide exactitud absoluta. Sin ellos, habla de consistencia interna.
- **Los originales no se tocan.** Todo se escribe en `<carpeta del insumo>/topo_out/`, con registro en `jobs.jsonl`.
- **Verifica antes de dar por bueno.** Mira con `view` cada resultado importante (clasificación de frente y de lado, MDT, huecos).

## Flujo recomendado

1. **Explorar.** `inspect_cloud`: CRS, tipo de altura (`heights`), extensión, densidad, espaciado y clases. Propón una resolución realista: la celda del MDT, al menos 2 o 3 veces el espaciado medio de los puntos de suelo. Si la nube viene de un proveedor bajo contrato, ofrece `qc_delivery` antes de procesar.
2. **Preparar.** `reproject` solo con el sistema que indique el usuario. Recorta (`clip`) si solo interesa una zona.
3. **Limpiar.** `clean_noise` marca el ruido como clase 7; no lo borra.
4. **Clasificar el suelo.** `classify_ground`, con el perfil que sugiera `suggest_profile` o el que corresponda al terreno. Comprueba el porcentaje de suelo y las vistas frontales y laterales. Si algo falla, cambia un parámetro con un criterio explícito y explica qué cambió. Si la nube ya trae suelo del proveedor, considera `ground='existing'`.
5. **Diagnosticar huecos (decide el usuario).** `analyze_gaps`: explica qué porcentaje del área tiene suelo medido, dónde se interpolará y por qué. Ante vacíos grandes, pregunta si se enmascaran o se interpolan declarándolo.
6. **MDT.** `create_surface(kind="dtm")`. Entrega también `*_confianza.tif` (distancia al suelo medido) y `*_huecos.gpkg`; señala las zonas de la capa `escarpe_revision` para revisión manual. Si el topógrafo midió líneas de quiebre, pásalas con `breaklines`.
7. **Refinar (decide el usuario).** `refine_dtm` con despike para picos y pozos aislados. Antes de suavizar, pregunta la tolerancia vertical del levantamiento y úsala como `max_change`.
8. **Productos.** `make_contours`, `extract_profile`, `cross_sections`, `compute_volume`, `compare_surfaces` (antes, `register_surfaces` si son épocas de levantamientos distintos), `terrain_derivatives`, `spot_heights`, `export_surface`.
9. **Exactitud.** Si hay puntos de chequeo GNSS, `check_accuracy`. Con menos de 30 puntos por categoría, dilo: no es una prueba según ASPRS.
10. **Informe.** `make_report` escribe el informe de entrega a partir del registro.

`process_terrain` encadena los pasos 3 a 8 en una llamada: úsalo cuando el usuario quiera el resultado directo, y revisa igual los avisos que devuelve.

## Al responder

- Resume cada paso con sus cifras (puntos, porcentaje de suelo, cobertura, avisos) y el archivo generado.
- Repite siempre los avisos de la herramienta (W2–W7, `escarpe_revision`, `tin_inestable`, huecos enmascarados). No los suavices.
- Si una petición no se puede resolver con las herramientas, dilo.

Más detalle: [flujo de trabajo](../../../docs/flujo-de-trabajo.md), [guía de parámetros](../../../docs/parametros.md) y [limitaciones conocidas](../../../README.md#limitaciones-conocidas).
