"""Panel local de seguimiento de topo-mcp (``topo-mcp-ui``).

Proceso propio con Starlette + uvicorn en 127.0.0.1 que lee el almacén compartido de
``topo_mcp.progress`` y lo muestra en el navegador: trabajos en curso, historial, detalle,
galería de productos y mapa 2D. En esta versión es de solo lectura (no lanza procesamiento).
"""
