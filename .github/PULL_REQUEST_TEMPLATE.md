## Qué cambia y por qué

<!-- Enlaza el issue si lo hay: «Cierra #…». -->

## Cómo se comprobó

<!-- Pruebas nuevas, casos sintéticos, datos reales usados. -->

## Lista de verificación

- [ ] La suite pasa completa (`python -m pytest -q`).
- [ ] Hay pruebas para lo nuevo o lo corregido.
- [ ] Si cambia la clasificación de suelo o el MDT: adjunto las cifras del arnés frente a la línea base oficial (`bench/README.md`), o explico por qué no pude correrlo.
- [ ] Si cambian herramientas o parámetros: regeneré `docs/herramientas.md` con `python scripts/gen_tool_docs.py`.
- [ ] Anoté el cambio en `CHANGELOG.md`, sección `[Sin publicar]`.
- [ ] No incluye datos, rutas locales ni credenciales.
- [ ] Acepto publicar esta contribución bajo la licencia GPL-3.0-or-later del proyecto.
