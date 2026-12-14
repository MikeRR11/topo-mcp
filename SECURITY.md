# Política de seguridad

## Versiones con soporte

Se corrigen problemas de seguridad en la última versión publicada y en la rama `main`.

## Qué cuenta como problema de seguridad

topo-mcp es un servidor MCP local: un modelo de lenguaje decide qué herramientas llamar y con qué parámetros, y el servidor lee y escribe archivos en tu máquina. Por eso no confía en esos parámetros. Las garantías están descritas en [docs/arquitectura.md](docs/arquitectura.md#diseño-de-seguridad). Es un problema de seguridad cualquier forma de saltarse alguna de ellas, por ejemplo:

- ejecutar código arbitrario a través de `run_pipeline` u otra herramienta (una etapa de PDAL que no esté bloqueada, una opción que cargue un script);
- escribir fuera de la carpeta `topo_out` del insumo, o sobrescribir un archivo existente;
- modificar un archivo original;
- leer datos remotos o cadenas de conexión donde solo se aceptan archivos locales.

Un resultado topográfico incorrecto (un MDT con errores, un volumen mal calculado) **no** es un problema de seguridad: repórtalo como error normal en un issue público.

## Cómo reportarlo

**No abras un issue público.** Usa el formulario privado de GitHub: pestaña *Security* del repositorio → *Report a vulnerability*. Incluye la versión o el commit, la llamada a la herramienta (o el pipeline) que reproduce el problema y qué consigue hacer.

Recibirás una primera respuesta en un plazo de 14 días. Cuando se publique la corrección, se te dará crédito en el registro de cambios, salvo que prefieras no aparecer.
