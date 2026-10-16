@echo off
REM Lanza el servidor MCP topo-mcp con el entorno conda "nubes" (sin necesidad de activarlo).
set "PY=%LOCALAPPDATA%\miniforge3\envs\nubes\python.exe"
cd /d "%~dp0"
"%PY%" -m topo_mcp.server %*
