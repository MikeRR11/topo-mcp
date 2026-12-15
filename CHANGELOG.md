# Registro de cambios

Todos los cambios relevantes del proyecto se documentan en este archivo.

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y el proyecto usa [versionado semántico](https://semver.org/lang/es/).

## [Sin publicar]

### Añadido

- **Hidrología del MDT: `hydrology` (H61 paso 3).** Relleno de depresiones, dirección de flujo D8, acumulación, cauces y cuencas, con implementación propia en NumPy y SciPy.
  - Relleno por inundación con prioridad desde el borde y lo que linda con sin dato, con ε = 10⁻⁵ m/m: ninguna celda queda sin dirección. D8 con códigos de ESRI y acumulación en m², con conservación exacta comprobada en el resultado.
  - `*_depresiones.gpkg` con área, profundidad máxima, volumen y cota de derrame de cada depresión, y aviso de las mayores de 100 m² (en vías, alcantarillas o puentes que el MDT no ve).
  - Cauces con `stream_threshold_m2` (m², sin valor por defecto) y orden de Strahler; cuencas con `pour_points` y `snap_distance_m` (0 por defecto, sin ajuste).
  - Productos: `*_relleno.tif`, `*_d8.tif`, `*_acumulacion.tif`, `*_depresiones.gpkg`, `*_cauces.gpkg` y `*_cuencas.gpkg`; registro en `jobs.jsonl` y resumen en `make_report`.
  - Guardia de memoria: 150 B por celda del MDT más el margen común (`allow_large`). La tesela PNOA de 1 km² a 0,5 m tarda unos 14 s con 0,85 GB.
  - No hace apertura de terraplenes, alcantarillas ni puentes, D∞ ni flujo múltiple, ni escorrentía.
- **Aviso de estabilidad en `register_surfaces` (H69 paso 2).** Con la σ de las dos superficies, como en `compare_surfaces` (`sigma_z_new_m`/`sigma_z_old_m` o `accuracy_json_new`/`accuracy_json_old` con su σ aleatoria), avisa si σ_MAD del residuo > 2·√(σ²_nueva + σ²_antigua). Detecta el cambio extendido en todas las zonas estables, que el aviso de 6·σ_MAD no ve. Sin σ, el bloque `estabilidad` dice «sin comprobación de estabilidad».
- **Guardia de memoria en `register_surfaces` (H69 paso 2).** Antes de leer: 350 B por celda de la antigua + 8 B por celda de la nueva, más el margen común, contra la memoria disponible. Si no cabe, error con la propuesta (agregar el MDT a 0,5 m o recortarlo). `allow_large=True` la salta.

### Cambiado

- **Observabilidad de `register_surfaces` independiente del tamaño de celda (H69 paso 2).** λ_min se calcula con el gradiente suavizado con σ_s = máx(0,5 m, 1 celda), declarado en `observabilidad.suavizado_m`.
  - Con 1 celda fija, en celdas finas el ruido contaba como relieve: a 0,1 m un plano con 1,5 cm de ruido pasaba el control, y a 0,25 m el horizontal salía con 76 cm de error sin aviso. Corrige la salvedad «Celdas finas» de la 0.5.0.
  - Con celdas ≥ 0,5 m nada cambia, al bit.
- **`max_iter` de `register_surfaces` pasa de 30 a 300 por defecto:** con ruido y celdas finas, Gauss-Newton converge lento (90–269 iteraciones en casos válidos). El mensaje de no convergencia ya no sugiere subir `max_iter`: suele indicar zonas que no fijan el horizontal o cambios dentro de ellas.
- **El campo `validacion` y el docstring de `register_surfaces`** dicen ahora «probado en dos pares reales de dron sin zonas duras; falta validación con zonas duras y control en las dos fechas».

### Corregido

- **`make_report` en Linux y macOS dejaba a la vista rutas de Windows con espacios.** Cuando el registro venía de Windows, una ruta como `C:\otra carpeta\datos\b.laz` se leía como una ruta relativa y su «nombre» era la ruta entera. El informe la mostraba así en vez de solo `b.laz`, y el barrido final no la cubre porque tiene espacios. Ahora el saneador lee las rutas con letra de unidad o UNC como rutas de Windows en cualquier sistema. En Windows no cambia nada. La CI de GitHub en Linux lo detectó en `test_sanitizer_units`. `test_old_registry` escribe ahora el registro de muestra con el separador del sistema que corre la prueba.
- **`process_batch` con varios procesos podía colgarse en Linux y macOS.** Los procesos del lote se creaban con el método por defecto de la plataforma: *fork* en Linux con Python 3.12. El hijo copiaba al padre con GDAL ya cargado y con sus hilos y bloqueos, y las variables de hilos que fija cada trabajador (`GDAL_NUM_THREADS`, `TOPO_MCP_THREADS`) llegaban tarde. Ahora se usa siempre *spawn*, como en Windows. No cambia ningún producto. La CI de GitHub en Linux se quedaba colgada en `test_h53`; `test_h39` comprueba ahora el método.
- **Registro de progreso cuando dos procesos crean la base a la vez.** Si otro proceso tenía una escritura en curso sobre la base de estado recién creada (`estado.db`, aún sin WAL), la inicialización fallaba al instante con «database is locked»: SQLite no aplica `busy_timeout` a ese caso. La herramienta seguía, pero el trabajo no quedaba registrado en el panel. Ahora la inicialización reintenta hasta 5 s. No cambia ningún producto. Lo detectó la CI de GitHub en Windows (`test_two_processes_write_concurrently`); prueba nueva `test_init_waits_for_another_writer`.

## [0.5.0] - 2026-12-14

### Salvedades de esta versión

- **Formatos para Civil 3D sin probar en Civil 3D real.** El DXF de curvas (`dxf_style='civil3d'`, H49-2), la superficie LandXML (H58), el DXF de secciones (H52) y el DXF y el CSV PNEZD de cotas (H61 paso 2) solo se han leído con ArcGIS Pro 3.2 y con OGR.
- **Licencia GPL-3.0-or-later** (ver `LICENSE` y `CITATION.cff`).
- **Integración continua:** `.github/workflows/pruebas.yml` corre la suite en GitHub Actions; esta nota no garantiza su estado.
- **La DLL de Rust hay que compilarla.** `export_surface` y `surface_format='landxml'` la necesitan y no se publica. El sha256 del binario de referencia y la orden de compilación están en `docs/instalacion.md`. Sin ella, las pruebas que la necesitan se saltan con su motivo.
- **Sin validación con datos colombianos de exactitud absoluta**, porque no hay puntos de chequeo: la validación del proyecto andino S es de concordancia.
- **Registro entre épocas (H69):** probado en dos pares reales de dron LiDAR sin zonas estables duras. En el par con control GNSS en las dos fechas, el Δz del registro difirió 3–4 cm del control porque las zonas tenían vegetación. El aviso de contaminación no detecta un cambio extendido en todas las zonas estables: lo revela un σ_MAD grande frente a la exactitud del MDT. Falta validarlo con zonas duras (losas, vías asfaltadas, roca) y con control en las dos fechas.
  - **Celdas finas.** No uses `register_surfaces` con MDT de celda menor de 0,5 m: con celdas finas y ruido, el control de observabilidad puede dejar pasar una zona estable casi plana y el desplazamiento horizontal puede salir con decímetros de error sin aviso; si no converge, no subas `max_iter`. Tampoco tiene guardia de memoria (~200–280 bytes por celda): agrega antes el MDT a 0,5 m o recórtalo. Se corrige en H69 paso 2.
- **Limitaciones conocidas sin corregir:**
  - dosel denso en gargantas (H45/H46);
  - errores de 5–11 m sin aviso en celdas interpoladas (H54);
  - ruido bajo somero (H30).

  Ver «Limitaciones conocidas» en el README.
- **Las ramas locales `v0.5` y `v0.5-zonas` no tienen relación con esta versión:** son trabajo aparcado sobre zonas de perfil, que no se publicó.

### Resumen

Ocho herramientas nuevas desde la 0.4.1 (35 en total): `export_surface`, `cross_sections`, `make_report`, `qc_delivery`, `cross_validate_dtm`, `register_surfaces`, `terrain_derivatives` y `spot_heights`. Los detalles de cada hito están en sus entradas, más abajo.
- **Entregables para CAD:**
  - simplificación de curvas (H49 paso 1);
  - DXF de curvas para Civil 3D (H49-2);
  - superficie TIN en LandXML (H58);
  - líneas de quiebre del usuario en el MDT (H59 paso 1).
- **Vías:** eje con abscisado y secciones, rasante con áreas y volúmenes, y K y pendientes de la rasante (H52, pasos 1 a 3).
- **Volúmenes:**
  - polígono no alineado con las celdas (H50; **cambia los resultados** con esos polígonos);
  - incertidumbre y nivel de detección LoD95 (H51);
  - acopios con la base tomada del perímetro (H68).
- **Alturas y exactitud:** alturas según la Res. IGAC 0515 de 2026, y área de uso y marco vertical en `check_accuracy` (H62, pasos 1 y 2).
- **Trazabilidad:** registro apto para informe e informe técnico de entrega (H53), y el sello del commit de esta versión.
- **Control de calidad:** control de una entrega LiDAR y validación cruzada del MDT (H60, pasos 1 y 2).
- **Épocas:** registro entre épocas sobre zonas estables (H69).
- **Terreno:** pendiente, orientación, sombreado y clases de pendiente, y cotas puntuales y extremos (H61, pasos 1 y 2).
- **Avisos y rendimiento:** aviso W7 de discrepancia con el suelo de la entrada (H55), y teselas canónicas en 2 hilos, idénticas al bit (H39 fase 1).

### Añadido

- **Sello del commit en el registro y en el informe.** Cada entrada de `jobs.jsonl` lleva `commit` junto a `version`, y `make_report` lo muestra.
  - El valor es el hash corto si el código corre en la etiqueta exacta `v<versión>` sin cambios en `topo_mcp`, «<hash>+dev» fuera de ella y nulo sin git.
  - Se calcula una vez por proceso. Un fallo de git nunca rompe una herramienta: deja el sello nulo, y el informe da el motivo.
  - No se escribe en los formatos de intercambio (DXF, LandXML, GPKG ni GeoTIFF).
- **Entorno de la versión:** `entorno/nubes-0.5.0.yml`, exportado con `conda env export --no-builds` y sin rutas locales.
- **DLL de Rust documentada:** el sha256 del binario de referencia está en `docs/instalacion.md`. Las pruebas que la necesitan se saltan con un motivo si falta, así que un clon limpio no da fallos por ella.
- **Cotas puntuales y extremos (`spot_heights`, H61 paso 2).**
  - Rejilla anclada a múltiplos exactos del paso en el CRS, dentro de un polígono o del dato, con la cota bilineal de `check_accuracy`.
  - Cumbres y fondos: máximo (mínimo) estricto en un disco de radio R entero dentro del dato y con un relieve mínimo frente a la media del anillo de radio R. Sin valores por defecto, porque dependen de la escala. Las mesetas no dan cumbre.
  - Se excluyen las cotas con más de 2 m de distancia al suelo medido según `*_confianza.tif`, y se guardan aparte para revisarlas. Sin confianza, se avisa.
  - Salidas: GPKG (`cotas` y `excluidas`), CSV PNEZD para Civil 3D (norte antes que este) y DXF métrico con POINT y TEXT en COTA_REJILLA, COTA_CUMBRE y COTA_FONDO.
  - Tesela PNOA de 1 km² con rejilla de 10 m y extremos con R = 25 m: unos 15 s y 0,5 GB.
- **Derivadas del MDT y clases de pendiente (`terrain_derivatives`, H61 paso 1).**
  - Pendiente (% o grados), orientación y sombreado con Horn de `gdal.DEMProcessing`, sin `computeEdges`: idénticos al bit a `gdaldem`. Orientación con la convención de `gdaldem` (pendiente descendente desde el norte, horario), indefinida por debajo del umbral de llano.
  - Suelo de ruido de la pendiente con σ (`sigma_z_m` o `accuracy_json`): σ_g = 0,433·σ/res, media en llano σ_g·√(π/2) y P95 2,448·σ_g, con aviso si un corte de clase queda por debajo. Con 3 cm a 0,5 m, un llano sale al 3,3 % de media.
  - `analysis_cell_m`: agregación por la media de bloques antes de derivar.
  - Clases de pendiente del usuario (sin clases por defecto): ráster, tabla de áreas con las fracciones de H50 y polígonos en GPKG. El sombreado se rotula como producto visual.
  - Tesela PNOA de 1 km² a 0,5 m con clases: unos 13 s y 0,6 GB.
- **Registro entre épocas sobre zonas estables (`register_surfaces`, H69).** Alinea la época nueva con la antigua antes de compararlas, usando solo las zonas estables que declara el usuario.
  - Modelo `"traslacion"` (Δx, Δy, Δz por Gauss-Newton con la bilineal y pesos de Huber) o `"vertical"` (Δz como mediana; avisa de que queda sesgado si hubo desplazamiento horizontal en pendiente).
  - Observabilidad: con zonas estables casi planas (λ_min < 3·10⁻⁴), error en vez de un desplazamiento horizontal inventado.
  - Residuo en lo estable (mediana, σ_MAD, RMS, P95 y fracciones > 3σ y > 6σ) y `lod95_estable_m` = P95 de |r|, el cuantil empírico: en terreno real las colas son pesadas y 1,96·σ_MAD (`lod95_normal_m`, informado al lado) no es un nivel del 95 %. Aviso de zonas que cambiaron con más del 3 % de las celdas estables por encima de 6·σ_MAD.
  - Salidas `*_alineada.tif`, `*_residuo_estable.tif` y `*_registro.json`.
  - `compare_surfaces(..., registration_json)`: comprueba por sha256 que compara la alineada y la antigua de ese registro, y admite `threshold="lod95_estable"`. Sin el parámetro, no cambia.
  - Tesela PNOA de 1 km² a 0,5 m: unos 11 s y 1,5 GB. Probado después en dos pares reales de dron sin zonas estables duras (ver las salvedades de esta versión).
- **Volumen de acopios con la base tomada del perímetro (`compute_volume`, `base_perimeter`, H68).** Calcula el volumen de un acopio sin levantamiento previo del suelo.
  - Base `"tin"` (triangulación restringida del pie, también cóncavo) o `"plano"` (mínimos cuadrados), desde el perímetro de `polygon_wkt` densificado cada `perimeter_step_m` (por defecto, la celda). Las cotas son bilineales; una muestra sin dato es un error, nunca se descarta. Las celdas del borde se tratan con las fracciones de H50.
  - Indicadores: RMS del perímetro respecto a su plano, pendiente y azimut del plano, y caída media hacia fuera (0 en un plano). Avisos con umbrales de la DT: perímetro por el flanco (> 0,25 m/m) y relleno > 1 % del corte. La base siempre se rotula como hipótesis.
  - Incertidumbre: el sesgo común de la superficie se cancela; parte aleatoria de la superficie más u_base = A·σ_r, en cuadratura.
  - Salidas `*_base_perimetro.tif` y `*_perimetro.gpkg` (muestras 3D); resumen en `make_report`. Sin el parámetro, todo queda igual.
- **Validación cruzada del MDT por bloques (`cross_validate_dtm`, H60 paso 2).** Mide cuánto se equivoca el MDT según la distancia al suelo medido, con los datos de la propia entrega.
  - Retiene puntos de suelo (clase 2 sin `withheld`) al azar y por bloques cuadrados de 5, 10, 20 y 40 m anclados a la rejilla del MDT, con varias repeticiones y una semilla. Rehace el MDT con los conservados con la misma cadena que `create_surface` (sin retener nada, idéntico al bit) y compara la bilineal de `check_accuracy` con cada punto retenido.
  - Por configuración: RMSE, sesgo, mediana y P95 de |e|, distancia al suelo conservado, puntos sin predicción contados aparte y la variación entre repeticiones (mínimo, máximo y CV). Tabla por intervalos de distancia, con cifra solo con n ≥ 30. Área del MDT por distancia, la misma magnitud que la banda 1 de `*_confianza.tif`.
  - El JSON lista los bloques retenidos de cada repetición, para rehacer la máscara con otra cadena. Aviso «estimación inestable» con menos de 30 bloques por repetición o RMSE máx./mín. > 1,5; con bloques grandes en áreas pequeñas la cifra varía mucho (PNOA, 40 m, 16 sorteos: de 50 a 134 cm).
  - La retención al azar se rotula «optimista». Sin veredicto, y no es exactitud absoluta. Solo MDT TIN.
  - En una tesela PNOA de 1 km² (2,6 millones de puntos de suelo): 82 s y 1,3 GB.
- **Control de calidad de una entrega LiDAR (`qc_delivery`, H60 paso 1).** Responde si la nube entregada cumple el contrato.
  - Inventario y validez por archivo: retornos incoherentes, clase 0, `PointSourceId` 0, puntos fuera de la extensión, duplicados y cabecera que no coincide. Los archivos ilegibles o truncados se informan sin detener la entrega.
  - Densidad en tres lecturas (primeros retornos sin solape ni ruido, suelo y todos) y huecos de 8 vecinos dentro del área del contrato, con exclusiones.
  - Desajuste entre franjas por planos en celdas lisas, ANPS y regularidad por franja, y retornos por pulso como indicador sin veredicto.
  - Veredicto por requisito: CUMPLE, NO CUMPLE o NO EVALUABLE. Sin umbrales por defecto: sin la `spec` del contrato, solo mide. Lo no evaluable nunca cuenta como cumplido, y la densidad exige declarar su base.
  - Los huecos cuentan el solape: una zona cubierta solo por la otra franja no es un hueco. De un archivo truncado se leen los puntos legibles (registros completos en LAS, bloques completos en LAZ). El eje de vuelo de cada franja da su azimut, avisa de que se estima del tiempo GPS y se puede fijar con `flight_azimuth_deg`.
  - En una tesela PNOA de 12,7 millones de puntos: unos 20 s y 1,0 GB. Una entrega de cuatro archivos da el mismo resultado que el archivo único.
- **Informe técnico de entrega desde `jobs.jsonl` (H53).**
  - **Registro apto para informe.** Cada entrada añade `job_id` (creado al empezar el trabajo), `parent_id` (la herramienta compuesta que la llamó, también en los procesos hijos de `process_batch`), `version`, `inputs_meta` (tamaño y `mtime_ns`) y `outputs_meta` (tamaño y sha256). Las claves anteriores no cambian.
  - **Corregido:** escrituras simultáneas de varios procesos mezclaban líneas de `jobs.jsonl` (prueba con 6 procesos y entradas de 20 KB: 178 de 900 líneas corruptas). Ahora cada línea se escribe entera, con un bloqueo entre procesos: 0 corruptas.
  - **Corregido:** una línea truncada (p. ej., por un corte a mitad de escritura) hacía fallar `job_history`. Ahora se omite y se avisa con su número de línea.
  - **`make_report`, herramienta nueva.** Escribe un informe HTML de un solo archivo, imprimible en A4 y en PDF desde el navegador, y un manifiesto CSV.
    - El informe incluye:
      - el linaje de cada producto hasta los datos originales;
      - el sistema de referencia, con la atribución de QGeoidCOL2023 si se usó COLGVD2023;
      - la cadena de procesamiento con todos sus avisos;
      - el estado de integridad de cada producto por sha256;
      - la exactitud literal de `check_accuracy`;
      - los volúmenes con su base y su incertidumbre.
    - Nada se recalcula: las cifras salen del registro con todos sus decimales.
    - Por defecto no lleva rutas personales.
  - El coste de las huellas no se nota: `process_terrain` sobre PNOA 4512, 3 + 3 corridas intercaladas, con medianas de 41,51 s en main y 38,86 s con H53. Los productos son idénticos.
- **Secciones: K y pendientes de la rasante (H52 paso 3).** Con `grade_line`, `cross_sections` informa la rasante como elemento de diseño. Se informan K, pendientes y longitudes; no se comparan con el Manual del INVÍAS (pendiente, H64).
  - Por PIV interior: A = g₂ − g₁, tipo de curva (convexa, cóncava, quiebre sin curva vertical, sin cambio de pendiente), K = Lv/|A| en m por %, externa E = |A|·Lv/800, cotas del PCV y del PTV, y el punto alto o bajo, solo si cae dentro de la curva.
  - `grade_line.tangentes`, de PTV a PCV, y el archivo nuevo `*_rasante.csv`, con toda la rasante dada y si cada elemento cae dentro del eje.
  - Columna `pendiente_rasante_pct` en el perfil, por derivada analítica. En el PNG, A, K y Lv en cada curva (encima del PIV en una cresta y debajo en un columpio, para no cruzar la rasante ni tapar el punto bajo), la pendiente de cada tangente y el punto alto o bajo. Los límites del gráfico se amplían para que los rótulos queden dentro del marco.
  - Avisos, no errores, de un quiebre sin curva vertical y de una curva sin cambio de pendiente.
  - Sin `grade_line` no cambia nada. Con `grade_line`, las claves y los archivos de H52 paso 2 son idénticos; solo se añade.
- **Exactitud: área de uso por punto y marco vertical siempre declarado (H62 paso 2).**
  - **Corregido:** con un cambio de tipo de altura, los puntos de chequeo fuera del área de uso de la operación de PROJ salían sin convertir y aparecían como errores groseros falsos (caso de prueba: MDT que cruza el borde este del área de la 11896, 30 de 60 puntos fuera; RMSEV de 61 cm y veredicto PENDIENTE). Ahora `check_accuracy` comprueba cada punto antes de evaluar; si alguno queda fuera, se detiene con la operación, su área y los id (todos si son ≤ 20; si no, los 20 primeros y el total), para quitarlos del CSV. No se excluyen solos.
  - **Marco vertical:** campo `marco_vertical` en el resultado (MDT, puntos, comparación y operación) y línea «Marco vertical: …» siempre en el informe; con COLGVD2023 en el MDT, la de H62 sin cambios; con puntos transformados, una línea con la operación.
  - Los CSV por punto y todas las cifras (RMSEV, medias, veredictos, avisos) son idénticos a los de antes en los casos que no daban error; el resto de herramientas no cambia.
- **Alturas según la Res. IGAC 0515 de 2026 (H62):** bloque `modelo_alturas` (una sola constante, `vertical.MODELO_ALTURAS`) en `inspect_cloud` (`heights`), `reproject` (`vertical`, en las dos direcciones y también sin cambio vertical) y `check_accuracy`, solo cuando hay COLGVD2023 en juego.
  - **Contenido:** QGeoidCOL2023, cuasigeoide (anomalía de altura ζ) con alturas normales; la norma; el nombre de EPSG; CC BY 4.0 con su atribución; consistencia con GNSS/nivelación de 21,27 cm (15,76 cm con la superficie de corrección de 7 parámetros; 3025 puntos), informativa; `sigma_zeta = null` (no publicada por el IGAC); el 0,04 m solo como metadato EPSG de la operación 11896; y el plazo de transición.
  - **Plazo, bien dicho:** el año se cuenta desde la publicación de la resolución en el Diario Oficial (antes: «un año de transición» desde el 5 de mayo, la fecha de expedición). Sin fecha de fin.
  - **Informe de exactitud:** con el MDT o los puntos en COLGVD2023, dos líneas más (marco vertical y atribución). El resto del informe y la estadística no cambian.
  - Ningún producto cambia: con el comparador de contenido, las nubes, los TIFF y los CSV son idénticos a los de antes, y sin COLGVD2023 también lo son los JSON. `H34_WARNING` no cambia. Ninguna cifra del bloque entra en un cálculo.
  - **Área de uso de la operación vertical (corregido):** fuera del área de uso de la operación (para QGeoidCOL2023, la 11896, «Colombia - mainland onshore»), PROJ deja Z sin cambiar y sin error, y la comprobación posterior solo detectaba que **todos** los puntos quedaran iguales: una nube en parte fuera (costa, fronteras, San Andrés) salía convertida a medias sin aviso. Ahora, con cambio de tipo de altura, `reproject` exige antes de escribir que la caja de la nube en geográficas esté dentro del área de uso, en las dos direcciones y para cualquier operación vertical; si no, falla y no escribe nada.
  - Docs: `fundamentos.md` §7 (art. 1, 3, 4 y 5; exactitud; σζ; licencia) e `instalacion.md` (CC BY 4.0, la banda `geoid_undulation`, σζ, plazo y atribución). Al hablar de QGeoidCOL2023: «anomalía de altura ζ» y «altura normal».
- **Rasante, áreas de corte y relleno y volumen por áreas extremas (H52 paso 2):** `grade_line`, `template`, `allow_partial`, `sigma_z_m`, `accuracy_json`, `accuracy_cover` y `correlation_length_m` en `cross_sections`. Sin `grade_line` nada cambia: las salidas de `cross_sections` y de las demás herramientas son idénticas a las de antes.
  - **Rasante:** PIV con curvas verticales parabólicas simétricas (Lv), en lista o CSV; el perfil y las secciones usan la misma.
  - **Sección típica** simétrica, sin valores por defecto: semiancho de la corona, bombeo hacia abajo desde el eje y taludes de corte y relleno en H:V. El talud lo decide el terreno en el borde de la corona y el chaflán es la primera intersección hacia afuera.
  - **Áreas** exactas entre chaflanes (terreno lineal entre muestras, cortando en los cruces) y **volumen** (A_i + A_{i+1})/2·Δs con acumulados, sin factores. Error conocido del método: Δs³/12·A'' por tramo.
  - **Secciones incompletas** (chaflán fuera del ancho o hueco sin dato): error con las abscisas, o con `allow_partial`, excluidas y sus tramos sin volumen.
  - **Incertidumbre** con las reglas de H51: pesos trapeciales × Δs̄ repartidos en el bilineal, sobre un ráster de pesos; la rasante y la sección típica son exactas. u y U95 del corte, el relleno y el neto, y u por tramo en el CSV.
  - **Salidas:** `*_areas.csv`, `*_volumenes.csv`, la rasante en el perfil, la capa `chaflanes` del GPKG y `SECCION_DISENO` con el rótulo de áreas en el DXF.
  - **Pruebas exactas:** corte y relleno en llano (24,91 y 43,5 m²), sección mixta (3,125 y 25/7 m²), primera intersección con un cerro más allá, áreas extremas (2436,0 m³), curva vertical (99,25 en el PIV), u conservadora (140 m³), u con JSON y L frente a la suma directa sobre los pesos, y linealización con el MDT desplazado 1 mm.
  - **Costo en una tesela PNOA de 1 km² (MDT de 1 m):** eje en zigzag de 3 km, secciones cada 20 m, ±30 m y paso de 0,25 m (155 secciones): con rasante y sección típica, 8 s y 460 MB de pico; con accuracy_json y L = 30 m, 8 s y 490 MB (sin rasante, 7 s).
  - Sin peralte, sobreancho, cunetas, bermas, secciones asimétricas ni corrección por curvatura (Pappus). DXF sin probar todavía en Civil 3D.
- **Incertidumbre de los volúmenes y nivel de detección de la DoD (H51):** `sigma_z_m`, `sigma_z_base_m`, `accuracy_json`, `accuracy_json_base`, `accuracy_cover` y `correlation_length_m` en `compute_volume`; `threshold` numérico o `"lod95"`, `sigma_z_new_m`, `sigma_z_old_m`, `accuracy_json_new`, `accuracy_json_old`, `accuracy_cover` y `correlation_length_m` en `compare_surfaces`. Sin σ, nada cambia salvo el campo nuevo `incertidumbre` («sin incertidumbre»).
  - **Modelo:** u_V² = (A_w·u_b)² + a²·σ_r²·ΣΣ wᵢwⱼρ(dᵢⱼ), con la parte sistemática común a la superficie y la aleatoria con correlación esférica de alcance L (suma doble exacta por FFT). Las varianzas de las dos superficies se suman (levantamientos independientes).
  - **σ:** `sigma_z_m` da la cota conservadora (todo correlacionado, u = A·σz). El JSON de `check_accuracy` da u_b = √(ME² + SD²/n) y σ_r = SD; sin L, la parte aleatoria también se toma correlacionada, y siempre se informan las cotas L = 0 y L = ∞. El volumen no se corrige por el sesgo.
  - **Salidas:** u (k = 1) y U95 = 1,96·u del corte, el relleno y el neto (y de la ganancia, la pérdida y el neto de la DoD, sobre las celdas significativas), con sus componentes, y la zona ambigua (|d| < 1,96·σ_celda) con aviso si pasa del 10 % del corte o del relleno.
  - **LoD95** = 1,96·√(σ²_nueva + σ²_antigua): `threshold="lod95"` lo usa como umbral; con un umbral numérico se informa al lado.
  - **Errores claros:** dos fuentes de σ para una superficie, la σ de una sola de dos superficies, L con solo `sigma_z_m`, `"lod95"` sin σ, un JSON sin el bloque pedido o con n < 2, y L < 0. Avisos: JSON de otro MDT, veredicto RECHAZADO, volumen parcial y `fill_nodata`.
  - **Pruebas exactas:** caja sistemática, fórmulas cerradas con el JSON (L = 0, sin L y L = 1e9), suma doble frente a la directa con pesos de polígono, Monte Carlo, corte y relleno, LoD sin ruido y con ruido aleatorio e independiente (5 % de falsos positivos). Ese 5 % es en promedio y sin sesgo entre las fechas: un sesgo entre levantamientos desplaza toda la DoD; compruébalo antes con `check_accuracy` en las dos fechas o en zonas estables.
  - **Costo en una tesela PNOA de 1 km² (MDT de 1 m)** con polígono y L = 30 m: +0,7 s y +80 MB de pico de RAM sobre el volumen sin incertidumbre.
  - Los valores de 1,96 (normal) y del 10 % del aviso son de la herramienta. Sin estimación de L desde los datos ni σ por celda.
- **Eje con abscisado, perfil y secciones transversales (H52):** herramienta nueva `cross_sections(raster, axis, interval_m=20, left_m=20, right_m=20)`. Nada de lo existente cambia: las salidas de `process_terrain`, `make_contours` (también el DXF `civil3d`) y `extract_profile` son idénticas a las de antes.
  - **Eje:** un archivo con una sola línea (DXF, GPKG, SHP o GeoJSON), un WKT o una lista de vértices, en el CRS del MDT. Si un archivo trae varias líneas, el error las nombra; con otro CRS, error.
  - **Abscisado:** `start_station_m` + distancia a lo largo del eje; `reverse` invierte el sentido. Rótulos K1+240 en las redondas, con los decimales del intervalo, y al centímetro en el inicio, el fin y los vértices (K1+234,57).
  - **Secciones:** en las abscisas múltiplos de `interval_m`, en el inicio, en el fin y en los vértices que giran al menos `vertex_min_deflection_deg` (5°, los PI; con 0, en todos). Perpendiculares a la tangente o, en un vértice, a la bisectriz. Convención de Civil 3D: desplazamiento negativo a la izquierda.
  - **Muestreo:** con el bilineal de `extract_profile`, cada `step_m` (0,5 × celda). Fuera del dato, sin cota y sin error. Distancia al dato por muestra desde `*_confianza.tif`. El perfil pasa exactamente por las abscisas de las secciones.
  - **Avisos:** pares de secciones que se cruzan dentro de su ancho (campo `cruza` del GPKG) y secciones parciales o vacías.
  - **Salidas:** perfil (CSV y PNG), CSV de muestras y resumen, GPKG (`eje`, `secciones`, `abscisas`) y DXF con la planta y las secciones en una cuadrícula, con la cabecera y los rótulos `TEXT` del DXF `civil3d`. `vertical_exaggeration` solo afecta al dibujo.
  - **Pruebas exactas:** plano oblicuo (≤ 1e-6 m en Float64), abscisado con inicio no redondo y en reversa, secciones radiales en un polígono de 360 lados, terraplén, y desplazamiento 0 igual al perfil.
  - **Costo en una tesela PNOA de 1 km² (MDT de 1 m):** eje de 10 km con secciones cada 20 m, ±30 m y paso de 0,25 m (516 secciones, 124 356 muestras): 18 s y 478 MB de pico de RAM. Casi todo el tiempo es la escritura del DXF; el cálculo de las secciones tarda 0,1 s.
  - Los valores por defecto (20 m de intervalo y de ancho, 5° de umbral) son de la herramienta, no de una norma. El DXF está sin probar todavía en Civil 3D.
- **Líneas de quiebre del usuario en el MDT (H59):** `breaklines`, `breakline_spacing_m`, `breakline_clearance_m` y `allow_breakline_offset` en `create_surface` (MDT TIN), `process_terrain` (también por teselas) y `process_batch`. Sin líneas, nada cambia.
  - **Entrada:** líneas 3D medidas en campo (bordes de vía, cunetas, crestas, pies de talud) en DXF, GPKG, SHP o GeoJSON.
  - **Método:** cada línea se densifica (paso por defecto 0,5 × celda) y se quitan los puntos de suelo de un pasillo a su alrededor. Sus puntos entran en la misma triangulación de PDAL, así que cada tramo queda como arista del TIN y el MDT reproduce el pliegue. Se comprueba siempre, de forma exacta. Junto a vértices y cruces, los primeros puntos de todos los tramos van a las mismas distancias del vértice.
  - **Reglas de entrada**, con errores claros que dan la ubicación: Z obligatoria; CRS del MDT; cruces con la misma cota (|ΔZ| ≤ 1 cm, el cruce pasa a ser un vértice común); caras verticales; ángulos de menos de 5°; tramos cortos plegados. Las líneas cercanas se densifican más fino, y lo que cae fuera del MDT se recorta.
  - **Salvaguarda del datum vertical:** si la mediana de |línea − TIN de la nube| supera 0,25 m, se detiene y nombra la causa probable. Los vértices a más de 0,30 m salen en la capa `quiebres_discrepancia` del GPKG de huecos.
  - **Confianza:** las líneas cuentan como dato medido en la banda 1 de `*_confianza.tif`.
  - **Pruebas analíticas:** valle en V oblicuo, cresta, talud con cresta y pie, y tronco de pirámide de 20 caras. Con las líneas, el MDT queda a ≤ 1 mm de la superficie en todas las celdas; sin ellas, a ≥ 10 cm junto al pliegue.
  - **En una tesela PNOA de 1 km² con 10 km de líneas:** el efecto es local (fuera de la franja de 1 m del borde exterior, todo cambio está a menos de 10 m de una línea) y `create_surface` tarda un 5 % más.
  - **Sin validar** con líneas de campo independientes.
- **Superficie TIN en LandXML 1.2 (H58):** herramienta nueva `export_surface(raster, tin_tolerance_m=0.05)`, que escribe `<mdt>_superficie.xml`, y `surface_format='landxml'` en `process_terrain` (con `surface_tolerance_m`). Por defecto `'none'`: las salidas de `process_terrain` no cambian. Verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a ≤ la tolerancia; ArcGIS no toma el CRS del archivo); sin probar todavía en Civil 3D.
  - **Archivo:** nodos en el centro de las celdas con dato, con `P` = norte este cota y cotas a mm. `CoordinateSystem` lleva el EPSG del CRS horizontal (también con un CRS compuesto) y el datum vertical. La descripción de la superficie da el error máximo, el RMS y la media con signo de la simplificación. La misma entrada da siempre los mismos bytes.
  - **Con `tin_tolerance_m=0`:** la malla completa del MDT, con un nodo por celda con dato que use alguna cara y diagonal constante NO-SE. Los nodos aislados no se escriben y se cuentan en `isolated_nodes_omitted`.
  - **Con tolerancia:** inserción voraz, con |TIN − malla completa| ≤ tolerancia en todo punto. Se comprueba de forma exacta en los nodos y en los cruces de aristas. El contorno y los huecos son los del MDT: ninguna cara cae sobre una celda sin dato y el área es la misma.
  - **En una tesela de 1 km² a 0,5 m, con 0,05 m:** 2,72 M de caras (0,34 × la malla completa), 147 MB, 12 s y 337 MB de pico de RAM. RMS de 15,6 mm y media con signo de −0,01 mm. La malla completa pesa 448 MB y se escribe en 1,2 s.
  - **Tolerancia por defecto (0,05 m):** con ella, la simplificación añade un 8 % a la NVA del mejor MDT medido (presupuesto: ≤ 10 %; ver la guía de parámetros).
  - **Núcleo de cálculo en Rust (`rust/topo_core`):** con interfaz C y sin crates de terceros. Lo compila `scripts/build_core.py` y la biblioteca no está en el repositorio. Sin ella, solo `export_surface` falla, con la orden para compilarla.
- **DXF de curvas listo para Civil 3D (H49-2):** `dxf_style='civil3d'` en `make_contours` y `process_terrain`, con salida DXF; por defecto `'simple'`, que deja el DXF idéntico byte a byte al de antes.
  - **Capas:** `CURVA_MAESTRA` (color 30, 0,35 mm), `CURVA_INTERMEDIA` (31, 0,18 mm) y `COTA_CURVA` (30, 0,18 mm), con las entidades «por capa». Es una convención de tonos sepia, editable en CAD; no sigue ninguna norma.
  - **Curvas:** `LWPOLYLINE` con su cota (código 38). Los bucles van marcados como cerrados, sin el vértice repetido.
  - **Rótulos:** `TEXT` con la cota sobre las maestras, centrado en la curva. Sale uno cada ~`label_spacing_m` (250 m), y ninguno en las maestras más cortas que 3 × el rótulo. Altura `label_height_m` (2,0 m, que son 2 mm a 1:1000), con los decimales de la equidistancia y el separador `label_decimal_sep` («,»).
    - **Colocación:** cada rótulo se busca, en ± `label_spacing_m` / 4 de su posición nominal, donde la curva es más recta a lo largo del texto. Se gira con la cuerda que cubre el texto, entre −90° y 90°, para que nunca se lea al revés.
    - **Rectitud:** en la tesela PNOA, el 99,2 % de los rótulos (99,6 % con `simplify_tolerance_m=0.5`) tiene la curva a ≤ 0,25 × altura de su texto. El resultado informa `labels_not_straight`.
  - **Cabecera:** en metros y métrica (`$INSUNITS` = 6, `$MEASUREMENT` = 1).
  - **Cómo se escribe:** lo escribe el driver DXF de OGR, con una plantilla de cabecera armada en tiempo de ejecución desde el `header.dxf` del GDAL instalado. OGR no escribe la bandera de cerrada ni rótulos `TEXT`, así que después se repasa la sección `ENTITIES` como pares código/valor. El resto del archivo queda byte a byte igual.
  - **Identidad con `'simple'`:** el DXF es igual byte a byte en una tesela PNOA de 1 km² (MDT de 1 m, curvas de 1 m), en el recorte DJI (MDT de 0,25 m, curvas de 0,25 m) y en un sintético, los tres con y sin `simplify_tolerance_m`.
  - **Coste en la tesela PNOA**, sin simplificar y en 3 + 3 corridas intercaladas: mediana de 33,5 s con `'simple'` y 34,4 s con `'civil3d'` (+2,7 %). El DXF pasa de 12,92 a 12,98 MB (+0,5 %), con 264 rótulos y 78 bucles cerrados.
  - Verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas); sin probar todavía en Civil 3D.
- **Aviso W7, discrepancia con el suelo de la entrada (H55):** al reclasificar una nube que ya trae suelo (≥ 5 % de clase 2: `process_terrain(ground='reclassify')` o `classify_ground`), se compara nuestro MDT con un TIN del suelo de la entrada en la misma malla y con el mismo método.
  - Zonas conexas con |diferencia| > 1 m y ≥ 100 m², en la capa `discrepancia_suelo_entrada` de `*_huecos.gpkg` (signo, |diferencia| máxima y área) y en el aviso W7, con `input_ground_check` en el resultado. Si no actúa, `input_ground_check` dice por qué.
  - **Solo salida:** clases y MDT idénticos al bit a `9c12b4f` en PNOA (5 teselas, también reclasificadas), el recorte DJI y A, B y D (1323 archivos y los CSV de exactitud). También en el flujo por teselas (F3d).
  - **Qué no es:** no dice quién tiene razón ni mide exactitud.
  - Sintéticos: un edificio aislado de 100 × 100 m que queda como suelo se marca en el 90,8 % de su huella; uno de 50 × 50 m, que SMRF sí quita, da 0 zonas; un dosel en ladera con el suelo de la entrada 6 m más abajo se marca entero (el 100 % de la zona sin su borde de 5 m; |diferencia| máxima 6,06 m); una entrada con nuestra propia clasificación da 0 zonas.
  - Marca los 6 bloques sin aviso de H54 (no es una prueba independiente).
  - Área marcada: PNOA de 0,01 a 0,42 %, A 0,62 %, B 0,02 %; en 20 teselas de desarrollo de S, de 0 a 26 %. En S es error nuestro (H54a): en el 94–99 % de los bloques marcados hay ≥ 2 retornos no ruido más de 1 m por debajo de nuestro MDT. Las falsas alarmas (bloques marcados sin esa violación) suman ≤ 0,36 % del área de cada tesela.
  - **Límite de recuerdo:** no marca zonas de menos de 100 m²; en S, hasta el 11 % de los bloques sin marcar de una tesela tienen error nuestro.
  - **Tiempo:** `process_terrain` en una tesela PNOA de 1 km², reclasificada con W7 activo, por teselas de 500 m y en 3 + 3 corridas intercaladas con la base: de 86,2 a 92,2 s de mediana (+7,0 %). Sin suelo en la entrada, W7 no actúa: el camino inactivo solo arma el texto de la razón (revisado en el código), así que no se cronometró aparte.
- **Simplificación de vértices de las curvas (H49, paso 1):** `simplify_tolerance_m` en `make_contours` y `process_terrain`, por defecto 0, que deja las curvas idénticas a la v0.4.1.
  - Douglas-Peucker sobre cada curva, después del filtro de bucles pequeños. Solo quita vértices: los que quedan son de la curva original, con su cota exacta, y la desviación en planta es ≤ la tolerancia. Sale el mismo número de curvas, y los bucles siguen cerrados.
  - **Tope vertical por tramo:** un tramo simplificado solo se acepta si, a lo largo de él, |MDT − cota| no supera max(0,5 × equidistancia, lo que ya se apartaba la curva sin simplificar). Se mide contra el MDT entregado, no contra la copia suavizada para las curvas, cada 0,1 × celda. El tramo que se pasa se parte en su vértice más alejado, como en el propio Douglas-Peucker; los partidos se cuentan en `segments_split_by_dtm`.
  - **Sin contactos:** una curva simplificada solo se acepta si no se corta a sí misma ni toca a ninguna otra curva. Si no cumple, se deja sin simplificar (no se reduce la tolerancia) y se cuenta en `unsimplified_by_contact`.
  - El resultado informa `vertices_before`, `vertices_after`, `file_bytes` y la discrepancia con el MDT antes y después (`dtm_misfit_before`, `dtm_misfit_after`: p95, máximo y % de la longitud por encima de media equidistancia).
  - **Tesela PNOA 4512** (1 km², MDT de 1 m, curvas de 1 m), con 0,5 m:
    - de 374 991 a 35 037 vértices (−91 %), GPKG de 9,5 a 1,2 MB y DXF de 12,9 a 1,3 MB;
    - |MDT − cota|: p95 de 0,16 a 0,24 m, máximo igual (0,65 m), por encima de media equidistancia del 0,02 al 0,04 % de la longitud;
    - 1762 tramos partidos por el tope, 0 curvas sin simplificar por contacto.
  - **Recorte DJI** (MDT de 0,25 m, curvas de 0,5 m), con 0,125 m: −85 % de vértices; p95 de 0,05 a 0,07 m, máximo de 0,23 a 0,25 m (media equidistancia).

### Rendimiento

- **Teselas canónicas de SMRF en 2 hilos (H39, palanca 1):** son independientes y PDAL suelta el GIL, así que se procesan a la vez. El resultado es idéntico al bit.
  - **Guardia de memoria:** antes de lanzar cada tesela suma lo estimado para las que están en vuelo, con la misma constante y el mismo margen que F3d. La primera tesela se lanza siempre, así que sin RAM para más se procesa como antes, con 1 hilo, y ninguna nube que la v0.4.1 procesa queda rechazada.
  - `TOPO_MCP_CANONICAL_THREADS=1` fija 1 hilo (pruebas, máquinas compartidas).
  - **`process_batch` con más de 1 proceso usa 1 hilo por proceso**: el reparto de RAM entre procesos no cuenta el segundo hilo y la guardia de un proceso no ve lo que reservan los demás. Con 1 proceso, 2 hilos.
  - **Recorte DJI de 11,6 M puntos** (8 núcleos, 16 hilos lógicos), en corridas intercaladas con la v0.4.1, mediana de 3: de 54,6 k a **60,5 k pts/s (+10,8 %)**.
    - Pico de memoria: el de cada tesela es el de la v0.4.1, y el total sube de 261 a 314 B por punto (+20 %).
    - Con 4 hilos fue un 1,6 % más lento que con 2, por contención dentro de PDAL, y con +84 % de pico total: el tope es 2.
  - Una reducción de la preparación en Python de SMRF/ELM dio +0,1 % y se retiró.
- **La v0.4.1 perdió ~9 % de velocidad frente a la v0.4.0 por H42** (la detección de ruido bajo grosero y el aviso W2): en el mismo recorte DJI, 59–60 k frente a 54–55 k pts/s. Es el coste de una protección necesaria. Con esta versión vuelve a 60,5 k.

### Corregido

- **Volúmenes con polígono no alineado con las celdas (H50).** **Cambia los volúmenes y la cobertura de `compute_volume` con polígonos que no siguen los bordes de las celdas.** Sin polígono, o con uno alineado, el resultado es idéntico al bit.
  - **Antes:** una celda contaba entera si su centro caía dentro, pero la cobertura se dividía por el área exacta del polígono. Con 200 círculos de 5–12 m de radio sobre un acopio en un ráster completo, a 1 m se rechazaban 33 por «cobertura < 99 %», con coberturas del 95,9 al 103,9 %. A 0,5 m se rechazaba 1.
  - **Ahora:** cada celda del borde cuenta por la fracción de su área dentro del polígono, con la intersección exacta por filas. Con esos mismos 200 círculos, 0 rechazos y cobertura del 100,00 %.
  - **Prisma de techo plano** cortado por 49 polígonos girados: el error del volumen baja del 32,7 % (máximo; mediana 1,4 %) al 0,0072 %.
  - El área del polígono que sale del ráster es exacta, y la detección de H18 no cambia.
  - `coverage` informa además `aoi_area_ponderada_m2`.
  - Tiempo con un polígono de 1 km² a 0,5 m: 0,7–0,8 s, frente a 0,3 s de la máscara por centro.
- **La VVA de H se comparaba con el DEM sobre puntos distintos:** nuestra cifra usaba 39 puntos (TG010 no tiene cota nuestra) y la del DEM, 40. Sobre los mismos 39 puntos, el DEM da 10,99 cm (no 12,02): nuestro MDT queda ligeramente peor que el DEM, no mejor. La alarma de la VVA no cambia (11,15 < 1,5 × 10,99).
- `bench/opendata.py`: las referencias de caja negra (DEMz y LAZz) y la alarma de la VVA se calculan sobre los MISMOS puntos que el MDT. La referencia con todos los puntos se informa aparte, en `referencias_caja_negra_todos_los_puntos`, y hay una prueba con un punto sin cota. En A, B, D, E y F todos los puntos tienen cota, así que ninguna cifra publicada cambia.

### Validación

- **Primer proyecto colombiano, «proyecto andino S»** (LiDAR aerotransportado de ~6 pts/m², 2.550–3.170 m; publicado sin nombres por decisión del usuario). Prueba independiente de un solo uso: 20 teselas sorteadas antes de mirar (13,9 km²), con el código `2516e10`, `process_terrain(resolution=1.0, ground='reclassify')` y un buffer de 100 m de las vecinas.
  - Clasificación frente al proveedor: kappa 0,943, tipo I 3,84 %, tipo II 1,32 % (no suelo = clases 3–5).
  - MDT frente al MDT de 10 m del proveedor, que sale de la misma nube, por bloques de 10 m: celdas medidas con mediana +2,6 cm, NMAD 5,3 cm y p95 0,20 m; interpoladas, p95 3,19 m. El 9,3 % de los bloques supera 1 m (el 23,3 % de los interpolados).
  - **0 bloques > 20 m.** De 750 bloques > 5 m (máximo 11,0 m), 744 tienen aviso espacial y **6 SIN aviso** (5,5–11,0 m, interpolados; H54, abierto, también en «Limitaciones conocidas» del README).
  - Kappa < 0,70 en 5 teselas de terreno abierto, por prevalencia: la referencia casi no tiene clases 3–5 en ellas.
  - Salvedad: el proveedor deja en clase 1 entre el 31 y el 67 % de los puntos. Si cuenta como no suelo, el tipo II es del 45,7 % y kappa de 0,38.
  - Es concordancia, no exactitud: no hay puntos de chequeo GNSS, y el marco vertical está sin determinar (no es elipsoidal).
  - Hallazgo de la entrega del proveedor: teselas duplicadas, idénticas byte a byte.

### Documentación

- **Limitación H54 en el README, con su diagnóstico:**
  - H54a, dosel denso en ladera: tomamos como suelo parte de la vegetación del proveedor y su suelo escaso cae como ruido (familia H45/H46). Mitigación: `ground='existing'` con una clasificación fiable, y perfiles en las laderas con dosel.
  - H54b, edificio tomado como suelo. Regla general, verificada en sintético: el `window` de SMRF es un radio, y un objeto aislado de más de ~2 × `window` (70 m con el perfil `urbano`) queda como suelo; mitigación: `window` ≥ la mitad del ancho del edificio más ancho. Caso observado: un edificio de 55 × 96 m (círculo inscrito de 41 m) escalonado en ladera, que SMRF sigue como suelo aunque es más estrecho que 2 × `window`; mitigación: la clase 6 del proveedor (`ground='existing'`), W7 (H55) y perfiles. No está demostrado que subir `window` lo arregle.
  - **Corrección** del texto publicado en `9c12b4f`: decía que `window` era el ancho del objeto que el filtro puede quitar («window mayor que el edificio más ancho»), y que el edificio medía «unos 50 m». `window` es un radio, y el edificio mide 55 × 96 m.
  - H54a, alcance medido con W7 (H55): al reclasificar en S, nuestro MDT queda 2–4 m por encima del suelo del proveedor, sobre vegetación de ladera, en el 5,5–26 % del área de 6 de 20 teselas de desarrollo; es error nuestro, demostrado físicamente (retornos bajo el MDT). Mitigación: `ground='existing'` o el `auto` por defecto, que usa el suelo del proveedor cuando trae ≥ 5 % de clase 2.
  - Se retira la mitigación «revisar con la banda 1 de `*_confianza.tif`»: en estos casos el suelo falso es denso y la banda 1 no los señala.
- **Exactitud de H en el README:** USGS 3DEP `WA_KingCounty_2021_B21`, King County (Washington), bosque templado de coníferas de la llanura de Puget. Prueba independiente de un solo uso con la v0.4.1 tal cual, en 82 ventanas de 150 m y MDT a 0,5 m.
  - NVA: 58 puntos, RMSEV1 **3,77 cm** frente a 3,29 del DEM del USGS. Sesgo +2,21 cm (IC 95 % +1,40 a +3,02), frente a +0,35 del DEM: cumple (< 2,5 cm); la causa es H47.
  - VVA: 39 puntos, **11,15 cm** frente a 10,99 del DEM en los mismos 39 puntos (12,02 con TG010), sin alarma. TG010 sin cota nuestra: hueco enmascarado.
  - 1 error grosero (TG001, +38,1 cm), listado y no eliminado. «No certificable» (RMSEV2 desconocido).
  - 52 puntos sin nube (31 de las Cascadas fuera de la nube de 2021 y 21 en ventanas vacías): el relieve abrupto no está representado.
- **Limitaciones actualizadas:**
  - H45/H46 ya no figura como «corrección prevista en la v0.5»: queda sin corrección. Las zonas de perfil asistidas que se probaron (experimentales, no publicadas) empeoraron la exactitud en H donde no hacía falta y crearon errores de borde sin aviso. H no midió H45, porque no tiene gargantas con dosel.
  - H43 figura sin corrección.
- **H47 diagnosticado** (incluye H40): nueva limitación «Sesgo positivo en terreno abierto». Donde sobre el terreno hay una capa densa de retornos únicos de pocos centímetros, el MDT queda en su medio y no en su borde inferior: de +0,9 a +1,9 cm frente al suelo del proveedor en A, D4, D5 y H. Frente al control el signo no lo fija el método (H +2,2, D5 +2,8, D4 +0,0, A −1,4 cm), así que no se corrige por defecto. La naturaleza física de la capa no está determinada. Sustituye a la limitación de H40.

## [0.4.1] - 2026-10-26

Corrige los dos errores silenciosos graves de la v0.4.0 con ruido sin clasificar: el perfil elegido con ruido (H41) y el ruido bajo grosero tomado como suelo (H42; en E, un MDT 133 m por debajo sin aviso). Avisos nuevos para todo lo marcado o dudoso. Prueba independiente F (USGS Iowa occidental): NVA 3,97 cm frente a 4,54 del DEM del USGS. **Se publica con dos dispensas del usuario, declaradas como problemas conocidos:** H45/H46 (dosel en gargantas, sin aviso) y H30 (ruido bajo somero).

### Corregido

- **CSF robusto (H41a):** corre sobre una copia mínima con los retornos 0 mezclados tratados como 1 (como H35 en SMRF); si aun así falla, SMRF con los parámetros de «montana», aviso y `ground_parameters.fallback`. En F3d, una tesela que falla queda sin cota en su núcleo (no se interpola), en `tiling.failed_tiles`, en los avisos y en la capa `tesela_fallida`; el resto del lote sigue. Validado de forma sintética (F no tiene retornos inválidos).
- **Perfil tras limpiar el ruido (H41b):** `process_terrain` elige el perfil con el array ya limpio; sin él, `analyze` limpia su propia muestra. Aviso si un perfil de pendiente extrema llega con poco relieve. Métricas nuevas: `noise_pct`, `extent_min_m`. **Validado con datos naturales en F:** las 9 ventanas en las que la v0.4.0 elegía `alta_montana` (CSF) por ruido bajo pasan a llano u ondulado, y 10 de las 11 discrepantes coinciden con el perfil de la nube sin ruido.
- **Ruido bajo grosero por componentes (H42-c):** celdas de 5 m con zmin > 20 m bajo su anillo exterior; una depresión con paredes (puntos a alturas intermedias en ≥ 50 % del perímetro) es real y no se toca; sin paredes es una capa fantasma y se marca como 7; los indecisos (borde, perímetro incompleto, más anchos que el buffer de F3d − anillo) no se marcan y se avisan. La primera regla (7×7 con p10, `3003f29`) se sustituyó porque marcaba suelo bajo dosel (sintético de selva: 2582 puntos; D4: 921).

### Añadido

- **Avisos:** W1 ruido marcado > 10 %; W2 posible ruido bajo tomado como suelo (capa `ruido_bajo_revision`); W3 todo lo que marca H42 (nº, %, caja y capa `ruido_bajo_marcado`); W4 suelo inverosímil (< 1 % o < 0,05 pts/m²); dos superficies, para puentes y cuevas sobre una depresión real (capa `dos_superficies`, sin marcar nada).
- **Banda «revisión H42»** al final de `*_confianza.tif` (1 = W2, 2 = W3, 3 = ambos), solo cuando hay W2 o W3; sin ellos, el archivo no cambia.
- **Capa `depresiones_profundas`** (solo salida, no cambia clases ni MDT): las depresiones de más de 20 m que H42-c juzga reales, con su línea en el resultado (número, profundidad y fracción de paredes). El ruido volumétrico puede pasar por «paredes» (D4 166: un componente de ruido del USGS sin ningún aviso); ahora nunca queda en silencio.
- `bench/opendata.py`: proyectos E y F (F en dos husos, F14 y F15), lector del VA del USGS en .dbf y exclusión declarada de ventanas con registro de los puntos no evaluables.

### Validación

- **Prueba independiente F, USGS 3DEP `IA_WesternIA_2020_D21`** (Iowa occidental, dos husos UTM; un solo uso con el código `cd7b297`; 390 ventanas de 150 m):
  - NVA: 232 puntos, RMSEV1 **3,97 cm** (sesgo −0,04) frente a 4,54 del DEM del USGS. VVA: 162 puntos, **7,90 cm** (sesgo +2,50) frente a 8,63, sin alarma. Cumple los criterios 1, 2, 3 y 5.
  - 1 error grosero en la VVA (VVA1410, +48 cm), de los datos: la nube del USGS da +65 y su DEM +59. Se lista y no se elimina.
  - VVA1515: no evaluable (sin nube). «No certificable» (RMSEV2 desconocido).
  - 0 abortos; H41b validado (ver «Corregido»). Criterio de ruido (e'): 28 celdas con ruido bajo somero tomado como suelo (H30), idéntico a la v0.4.0; **dispensado por el usuario**.
- **Prueba independiente E, USGS 3DEP `IA_NorthCentral_2020_D20`** (Iowa, llano), un solo uso **con la v0.4.0 publicada**: NVA 357 puntos, RMSEV1 **703,91 cm** frente a 3,74 del DEM: **NO CUMPLE** por 1 error grosero de la herramienta (NVA355, −133 m, H42, corregido en esta versión). Sin NVA355: 3,54 cm (solo diagnóstico). VVA 6,21 frente a 6,92 cm. 3/610 puntos no evaluables (H41). **H40 rechazado:** +0,17 cm en llano (IC 95 % [+0,06, +0,30]).
- **Prueba de estrés G, USGS Hawái 2017** (6 ventanas de 500 m, sin exactitud): H42-c marca 17 puntos, todos ruido del proveedor. El criterio «ningún error > 20 m sin aviso» no se cumple en G5 por H45/H46 (ver «Problemas conocidos»); **dispensado por el usuario**.
- **Regresión del candidato (sin exactitud):**
  - PNOA, frente a la base `20261020_120850`: 4515, 4667, 4614 y 300-4610 al bit. En 4512, los 11 puntos de ruido bajo del CNIG pasan a 7 y, por H44, cambian 9314 clases en las 3 teselas canónicas cuya entrada los contiene. Ninguna métrica de suelo frente al CNIG empeora más de 0,05 pp (tipo I 16,06 → 16,05 %; RMSE del MDT 0,1994 → 0,1989 m).
  - A y B: MDT de todas las ventanas al bit. D (gastado; sin mirar su exactitud): al bit salvo las 8 ventanas de D4 con ruido del USGS marcado y las 3 con cambio de perfil.
  - Conteo previo: H42-c marca 420 puntos en PNOA, A, B y D; los 420 son ruido para el proveedor (CNIG o USGS).
  - **Nueva línea base oficial:** `bench/results/20261026_095616_actual.json` (código `4ea1417`, árbol limpio), SHA256 `f2071bbc2d00336e6d940d90ec80451f6d168509062308a98570ebc93dfc4651`.

### Problemas conocidos

- **Gargantas y cañadas con dosel denso (H45/H46, SIN aviso; v0.5, prioridad 1):** la limpieza de ruido y el refinado pueden borrar el poco suelo que penetra, y el MDT puede seguir el dosel 20–40 m por encima, sin aviso y con las celdas como «medidas».
  - En G5 (Wailuku, Hawái 2017): 7327 celdas > 20 m sin aviso, mediana +24,3 m. En sus celdas con error > 5 m, de 598 puntos de suelo del proveedor: 211 los marca la estadística, 288 el test de pozos del refinado, y solo 10 quedan como suelo. La v0.4.0 tiene el mismo error.
  - Mitigación: revisar perfiles o la clase de suelo del proveedor, y comparar con un MDT oficial.
  - **El umbral de la prueba G se dispensó por decisión del usuario** para esta limitación.
- **Ruido bajo somero (H30):** puede entrar como suelo y dejar pozos de 1–4 m. En F: 28 celdas en 12 de 390 ventanas, idéntico a la v0.4.0. **El criterio (e') de F se dispensó por decisión del usuario.**
- **Sensibilidad de SMRF a la entrada (H44, abierto):** cambios mínimos de la entrada pueden cambiar el MDT de la tesela canónica que los contiene; en PNOA 4512, mediana 3 cm, máx 2,8 m; en F, quitar 4 puntos de ruido cambió el MDT hasta 8,1 m.
- **Ruido volumétrico masivo** (> 50 %) sin clasificar: el suelo no se recupera; W4/W2 avisan (H43, v0.5).
- Capa fantasma densa más ancha que el ancho decidible (40 m; 10 m con la red fina de DJI): W2, MDT no corregido.
- Depresión real sin ningún punto en sus paredes: se marca como ruido con W3 y su capa; hay que revisarla.

## [0.4.0] - 2026-10-23

Primeras medidas de exactitud ABSOLUTA con datos abiertos (ASPRS 2.ª ed., no certificables porque RMSEV2 es desconocido). USGS 3DEP: A (Cameron Peak) NVA 4,37 cm, B (Grand Teton) 6,23 y D (Hawái, prueba independiente de un solo uso con el código candidato `8f14646`) 6,98, frente a 4,94, 6,10 y 7,15 cm del DEM oficial del USGS. Sander DJI L2, informativo. Nubes DJI densas sin desbordar la memoria (H37) y 3,5× más rápido con DJI (H39: de 17,6 k a 61,6 k pts/s). Regresión al bit en las 5 teselas PNOA de la línea base `20261020_120850`.

### Corregido

- **Elección de perfil, LiDAR o fotogrametría (H36):** antes, menos de un 2 % de pulsos con varios retornos significaba «fotogrametría». La regla confundía el LiDAR de terreno abierto: 19 de 128 ventanas USGS de Grand Teton y 1 de 57 de Cameron Peak, procesadas con los parámetros de fotogrametría, que no están validados.
  - Ahora es fotogrametría solo si NO hay ninguna evidencia de LiDAR (`profiles.lidar_evidence`, umbrales fijos en `LIDAR_EVIDENCE`): ≥ 0,1 % de varios retornos; GpsTime con variación (> 0,01 s); ≥ 1 % de ángulos de escaneo distintos de 0; intensidad no constante que no sea la luminancia del RGB (|r| < 0,95). Con RGB y sin evidencia, también es fotogrametría.
  - Comprobado como datos de prueba de la regla (sin mirar la exactitud): 0 de 57 ventanas de A y 0 de 128 de B salen como fotogrametría; las nubes DJI LiDAR (Eaton L2, StREAM L1, Sander L2) salen como LiDAR; las nubes fotogramétricas sintéticas, con o sin RGB e intensidad igual a la luminancia, siguen saliendo como fotogrametría. La validación formal queda para la prueba independiente D.
  - Las pruebas de F3d frente a la nube entera con la nube sintética exigen ahora el alcance aceptado de H38: idénticas a más de 1 m del borde exterior. Con H36, esa nube sale como LiDAR («ondulado») y deja de pasar por casualidad.
- **Nubes densas sin desbordar la memoria (H37).** Con una nube DJI de 101 M de puntos (~1450 pts/m²), `process_terrain` fallaba incluso con F3d: la tesela canónica de 500 m, con su buffer, abarcaba toda la nube.
  - **Red canónica de SMRF según la densidad de cabecera,** con umbrales fijos y elegida antes de leer: 500 m hasta 100 pts/m², 250 m hasta 300, 125 m hasta 750 y 62,5 m por encima. No depende de la RAM. `process_terrain` la fija para todas sus teselas, y el resultado la informa (`ground_parameters.canonical_tile_m`, `tiling.canonical_tile_m`).
  - **Sin copias del array:**
    - kNN del ruido por bloques: idéntico al bit, sin los 144 B/punto de distancias e índices;
    - lectura LAS/LAZ por bloques: pico de 57 en vez de 138 B/punto;
    - SMRF anclado y canónico sin copias completas.
  - **Pico medido en un recorte DJI de 11,6 M de puntos:** de 464 a 306 B/punto en el flujo y de 483 a 324 en F3d.
  - **F3d:**
    - el lado es el mayor múltiplo de la red que no supera el pedido (antes podía redondear hacia arriba);
    - comprueba ANTES de escribir que la tesela mínima cabe;
    - la nube y el MDT se escriben en temporales y solo se renombran si terminan todas las teselas. Antes, un fallo a mitad dejaba productos parciales con nombre de producto final.
  - **La guardia de memoria** recomienda la tesela que `process_terrain` aplicará de verdad. Antes sugería un `tile_size_m` que la red canónica no permitía.
  - **H31 sin segunda triangulación (H39):** en cada tesela de F3d, la detección de TIN inestable reutiliza la malla de `filters.delaunay` que ya calculó el ráster del MDT con los mismos puntos (misma malla, comprobado). Recorte DJI: nube y MDT idénticos al bit; H31 de 33,5 a 20,7 s; de 57,2 k a 61,6 k pts/s (+8 %).
  - **kNN del ruido reutilizado en F3d (H39):** la pasada 1 guarda la distancia media de cada tesela (.npy, float64) y la pasada 2 la reutiliza: es la misma tesela, con los mismos puntos y en el mismo orden. Recorte DJI: nube clasificada y MDT idénticos al bit; ruido por tesela de 22,2 a 4,5 s; de 48,9 k a 50,4 k pts/s (+3 %; la pasada 1 escribe los .npy).
  - **Guardia recalibrada (método de la DT: lo medido + 8 %, más 1 GB), con cfb441e en un recorte DJI de 11,6 M de puntos:**
    - flujo sin teselar: 276 B/punto medidos → `BYTES_PER_POINT_PEAK` = 298;
    - tesela de F3d: (pico durante la tesela − memoria al empezarla) / puntos de la tesela con su buffer = 217–244 B/punto → `TILE_BYTES_PER_POINT_PEAK` = 264, que usan el plan, la comprobación previa y la de cada tesela.
    - El valor anterior, 310, salía de 287 B/punto en la base «puntos del recorte», que no es la de ninguna de las dos guardias. Para el flujo sin teselar, 310 dejaba solo un 1 % sobre los 306 B/punto medidos entonces.
  - **Buffer canónico fino (H39, palanca 5, decisión de la DT):** con la red de ≤ 125 m (nubes densas) el buffer de las teselas canónicas y de F3d es máx(20 m, 2·window) en vez de máx(50 m, 2·window). Con 250 y 500 m no cambia: PNOA, A y B idénticos. Con el perfil ondulado (ventana de 18 m) pasa de 50 a 36 m: en un recorte DJI, de 41,1 k a 53,5 k pts/s y pico de 287 a 261 B/punto. Invariancia al recorte en dos nubes DJI (12 recortes): 0 puntos y 0 mm fuera del radio de contexto, salvo a ≤ 0,22 m del borde EXTERIOR (mecanismo H38). Frente al buffer de 50 m: ≤ 0,0006 % de puntos y ΔMDT p95 de 0 mm. `tile_buffer_m` es ahora `None` (= el canónico) y un valor explícito solo lo amplía.
  - **Arrays mínimos en F3d (palanca 2):**
    - cada tesela carga solo X, Y, Z, GpsTime, Classification, ReturnNumber y NumberOfReturns (35 en vez de 57 B/punto en el formato 7);
    - el núcleo se escribe releyendo la tesela por bloques con la clase calculada, así que todos los campos del original quedan intactos;
    - la nube intermedia de `classify_ground` de cada tesela ya no se escribe en disco (se borraba enseguida);
    - índices de SMRF en 32 bits.
    - Medido en un recorte DJI de 11,6 M de puntos con la red de 62,5 m: de 27,9 k a 34,9 k pts/s (+25 %) y pico de 325 a 287 B/punto. La guardia pasa de 330 a 310 B/punto (lo medido + 8 %).
  - **Memoria comprometida y comprobación por tesela:** la RAM disponible es ahora el mínimo entre la física libre y la memoria comprometida disponible. Con otras aplicaciones abiertas puede ser menor, y al agotarse el proceso moría sin traza: C, a las 2,5 h, en la tesela 31 de 35. F3d comprueba cada tesela con sus puntos reales antes de leerla, y si no cabe, error limpio. Además, la tesela y su núcleo se liberan antes del TIN y de H31, y nada de una tesela sigue vivo al leer la siguiente.
  - **Red para todo un proyecto:** parámetro `canonical_tile_m` (`auto` por defecto; 500, 250, 125 o 62.5) en `classify_ground`, `process_terrain` y `process_batch`. Con `auto`, `process_batch` elige una sola red para todo el lote. La red usada se registra en el resultado (`canonical`), en `jobs.jsonl` y en las etiquetas del MDT (`TOPO_MCP_CANONICAL_TILE_M`, `TOPO_MCP_CANONICAL_SOURCE`). Si la densidad de cabecera está a ±15 % de un umbral, se avisa: «la red elegida es sensible al recorte; para entregas por partes fije canonical_tile_m».
- **H38 (documentado, previo):** F3d puede diferir de la nube entera en el borde EXTERIOR de la nube (≤ 3 puntos a ≤ 0,03 m del borde y ≤ 1 celda de ≤ 8 mm en las pruebas). En el interior es idéntico.

### Añadido

- **Robustez ante retornos inválidos (H35):** algunas nubes publicadas (USGS 3DEP Cameron Peak: 20 de 24,6 M de puntos) traen ReturnNumber o NumberOfReturns = 0 entre puntos válidos, y SMRF de PDAL se negaba a procesarlas. En la copia que va al filtro se tratan como 1, igual que la máscara de candidatos; los datos de la nube no se modifican.
- `bench/opendata.py`: pasos `geodcheck`, que comprueba la ida y vuelta 3857 ↔ NAD83(2011) frente a la Z de la nube del proveedor y bloquea la evaluación si falla, y `localize`, que pasa las ventanas descargadas al CRS de destino con la transformación validada.

- **H34 a escala nacional (magnitud del aviso):** el aviso de `heights` y `reproject` da la diferencia típica frente a las cotas niveladas del IGAC: ≈ 0 m en la costa, +0,2 a +0,45 m en zona andina, con mediana nacional de +0,21 m (análisis de la dirección técnica con 6.116 vértices IGAC). Con la altura media de la nube se informa además la diferencia esperada (`diferencia_esperada_frente_a_nivelacion_IGAC`), interpolada de la tabla por tramos de altura y rotulada «indicativo, no es una transformación». NUNCA se aplica como corrección. La tabla y la fuente están en `docs/fundamentos.md` §7; los datos por punto no se incluyen en el repositorio.
- **Alturas en Colombia en transición (H34):**
  - `inspect_cloud` (bloque `heights`) y `reproject` avisan cuando H está en el marco de QGeoidCOL2023 (Res. IGAC 0515/2026): «puede diferir varios decímetros de las cotas niveladas IGAC (datum Buenaventura) y de los MDT oficiales; no los mezcle»;
  - documentado en `docs/fundamentos.md` §7: transición con GEOCOL2004, +0,3 a +0,4 m indicativos en Chía y Sopó, instructivo IGAC IN-CAR-PC03-03; y que NUNCA se usa H = h − `Ondula` de la red pasiva (difiere −2,96 m de QGeoidCOL2023).

- **`check_accuracy`** (y `bench/checkpoints.py`): exactitud vertical ABSOLUTA de un MDT contra puntos de chequeo GNSS, según ASPRS Positional Accuracy Standards, 2.ª ed., v1.0.0 (2023), con las secciones verificadas en el texto oficial.
  - **Geodesia:** CRS horizontal y vertical declarados; transformación explícita con pyproj y su pipeline en el informe. ToolError si falta el vertical o falta la rejilla (H17).
  - **Extracción:** cota bilineal (H16); por punto, celda medida, interpolada o `tin_inestable` y pendiente local (plano en 5 m).
  - **§7.12, la decide el topógrafo:** la estadística principal usa todos los puntos, salvo los que el CSV marca `fuera_de_norma`. La pendiente > 10 % según el MDT evaluado solo da un aviso y una estadística secundaria informativa. Excluir por ella sería optimista, porque un artefacto del MDT crea pendiente justo donde está el error. Si esos puntos tienen más error que el resto, se avisa de que puede ser un error del MDT.
  - **Estadística:** NVA con aprobado o rechazo frente a la clase X y RMSEV = √(RMSEV1² + RMSEV2²) (§7.11.4). VVA tal como resulta (§7.4). Aviso de sesgo (≥ 25 % de X) y errores groseros (> 3·X) listados y nunca eliminados solos (§7.2); `exclude_ids` con motivo obligatorio. Con menos de 30 puntos, frase especial (§7.13). NMAD, p95, asimetría y curtosis, también por tipo de celda.
  - **Salida:** JSON, CSV por punto e informe con la frase literal de la §7.15.1.
  - **RMSEV2 desconocido:** solo como opción explícita (`rmsev2_cm="desconocido"`). Se informa RMSEV1, la NVA queda «no certificable (RMSEV2 desconocido)» y no se emite la frase de cumplimiento. Si no se indica nada, sigue siendo obligatorio.

## [0.3.0] - 2026-10-20

Fase de calidad 2 cerrada. Nueva línea base oficial `bench/results/20261020_120850_actual.json`. Validación en el README (concordancia, no exactitud).
Rendimiento oficial (F3): `process_terrain` completo en 44–68 s/km² en las 5 teselas PNOA de calibración (meta ≤ 90).

### Añadido

- **Perfiles de terreno** (`profiles.py`, `suggest_profile`, `profile="auto"` en `classify_ground` y `process_terrain`):
  - mide la pendiente, el suelo visible, el dosel y los retornos, y elige `llano`, `ondulado`, `montana`, `alta_montana`, `selva_densa`, `urbano` o `fotogrametria`;
  - recomienda la resolución del MDT y el intervalo de curvas;
  - cualquier parámetro explícito manda sobre el perfil;
  - `urbano` solo se elige si la nube ya trae edificios clasificados.
- **Refinado del suelo** contra la envolvente inferior (`refine_ground=True` por defecto): quita matorral y hierba densa tomados como suelo y marca los pozos como ruido. En PNOA 4515 el tipo II baja del 8,7 % al 2,3 %, pero el tipo I sube del 2,8 % al 9,5 %, sobre todo en escarpes (H9). En llano con taludes y en nubes muy densas recorta suelo (H26, H30, H31).
- `refine_algorithm="axelsson"` (**EXPERIMENTAL**): densificación progresiva del TIN. Ninguna configuración pasó el veto de picos del arnés; ver `bench/README.md`.
- `process_batch`: procesa varias teselas en paralelo, con un proceso por tesela y el número de procesos limitado por la RAM libre.
- `classify_ground(neighbors=..., buffer_m=...)` (**EXPERIMENTAL**): usa teselas vecinas como contexto en los bordes.
- Categoría de huecos «muestreo» (huecos pequeños por densidad, interpolados).
- Rejilla del geoide QGeoidCOL2023 (COLGVD2023, `EPSG:11513`) documentada en `docs/instalacion.md`.
- **Arnés de validación** `bench/`:
  - concordancia punto a punto y del MDT con PNOA-LiDAR, por pendiente y por cobertura;
  - error horizontal equivalente, ruido tomado como suelo y altura del tipo II (interpolación bilineal, H16);
  - teselas de retención (`--holdout`) y métrica de edificios de la referencia;
  - línea base oficial y verificaciones de equivalencia (`compare_runs.py`, `check_noise_equivalence.py`, `check_io_equivalence.py`).
- **Tipo de altura en `inspect_cloud`** (bloque `heights`, H7 lite). Informa lo que declara la cabecera (elipsoidal, normal COLGVD2023, geoide global, otro o no declarado) y avisa si no está declarado o es elipsoidal. Si la nube cae en Colombia, el aviso es específico. Si el software es DJI, lo da como pista heurística. Con DJI Terra (`software_id` «DJI TERRA …») y sin vertical declarada, añade `tipo_probable: elipsoidal` (Geoid=Default ⇒ elipsoidal); si la cabecera declara un CRS vertical o compuesto, manda la cabecera. Nunca asigna ni convierte el tipo de altura.
- **Guardia de memoria:** antes de leer una nube, la limpieza, la clasificación, el MDT y `process_terrain` estiman la RAM con la cabecera (330 B por punto + 1 GB) y, si no cabe, se niegan con las cifras y una tesela sugerida. `allow_large=True` salta la comprobación. Con la nube DJI L1 completa (134 M de puntos), se niega en 0,1 s.
- **`escarpe_revision`:** capa del GPKG de huecos con las zonas de escarpe (> 100 %) con poco suelo, para revisión manual (H15, limitación conocida). No marca bordes de tejado: exige un desnivel del MDT ≥ 3 m y excluye la huella de la clase 6.
- Lectores Leica `.pts` y `.ptx` y BPF; error explícito para RCP/RCS de ReCap (H12).
- Opciones EXPERIMENTALES del refinado, desactivadas y vetadas en el arnés: `envelope_steep_keep` (E0) y `ENVELOPE_DEFAULTS["seed_rank"]` (E-seed, H30).

### Corregido

- **Alturas (H17):** `reproject` ya no deja Z sin cambiar al pasar a un CRS con otro tipo de altura. Sin la rejilla del geoide, PROJ aplicaba en silencio una operación aproximada: de `EPSG:4979` a `EPSG:9377+11513`, h = 2600 seguía siendo 2600 en Bogotá, cuando la ondulación es de 23,4 m. Ahora:
  - falla e indica qué rejilla falta;
  - exige declarar el tipo de altura de la nube si no lo trae;
  - comprueba después que Z cambió.
- **Volúmenes (H18):** `compute_volume` informa la cobertura (`coverage`) y falla si menos del 99 % del área de cálculo (el polígono o la huella de datos) tiene datos, salvo `allow_partial` o `fill_nodata`. Antes, un hueco convertía 800 m³ en 600 m³ sin aviso.
- **Unidades y CRS (H19):** las herramientas de medida exigen metros en todos los ejes, también en el vertical. `compute_volume` con base y `compare_surfaces` exigen el mismo CRS. `extract_profile`, `make_contours` y `refine_dtm` ahora también comprueban el CRS.
- **Rejilla anclada (H11):** todos los rásteres usan una rejilla con la esquina en múltiplos de la resolución. Con 1 km a 1 m salen 1000 × 1000 celdas (antes, 1001 × 1001). Antes, el MDT TIN y `writers.gdal` diferían en medio píxel. En la línea base, el máximo del MDT interior de 4512 pasó de 8,4 a 10,0 m y el p95, de 0,322 a 0,312 m, solo por evaluar en otros centros de celda.
- **Informe del refinado con búfer (H2a):** los conteos de `refine` describen la tesela entregada; los que incluyen el búfer quedan en `refine.including_buffer`.
- **Coordenadas de la nube clasificada (H28):** `classify_ground` recuantizaba con otro offset y desplazaba todas las X −0,5 mm. En la tesela de Lleida, un punto en el borde cambiaba la rejilla del MDT. Ahora escribe con la cabecera del origen.
- **Huecos (H20):** las celdas vacías por muestreo ya no se fusionan con los huecos reales. A 0,5 m, un hueco de 225 m² salía de 372 m²; ahora el área y la causa son correctas, y el hueco real se enmascara entero.
- **Despike (H21):** desactivado por defecto. Cuando se activa, solo corrige picos y pozos aislados de ≤ 4 celdas frente a un plano local; conserva talwegs, cunetas, crestas y esquinas.
- **Relleno fuera de la huella (H22):** el MDS, el CHM, la intensidad y el MDT sin control de huecos ya no extrapolan fuera de los datos, y entregan `*_confianza.tif`.
- **Curvas (H23):** el suavizado tiene tope (`max_change`, por defecto 0,5 × intervalo) y se informa la desviación máxima frente al MDT.
- **Perfiles (H24):** interpolación bilineal (antes, la celda más cercana erraba hasta 0,25 m en un plano al 50 %), con los vértices y el extremo final.
- **Diferencias (H25):** la DoD se entrega completa, con un ráster de significancia; las estadísticas usan todas las celdas comunes y `max_drop` ≤ 0.
- **Axelsson (H14, experimental):** ya no marca como pozo el suelo de talwegs y pies de paredón.

### Cambiado

- `clean_noise` separa el ruido en **bajo (7)** y **alto (18)** según ASPRS; antes todo iba a 7. Los filtros siguientes ignoran las dos clases.
- `BYTES_PER_POINT_PEAK` pasa de 260 a 330 B por punto (medido: 315 en PNOA y 318 en DJI L1); afecta a `process_batch`.
- **SMRF por teselas canónicas (ii-b, resuelve L-H33):**
  - SMRF y PMF se ejecutan siempre por teselas de 500 m de una red absoluta, con buffer máx(50 m, 2·window). F3d agrupa esas teselas y queda idéntico a la nube entera;
  - el TIN del MDT usa una perturbación determinista de 1 µm, que da una triangulación única. Centrar las coordenadas no basta. Con la rejilla de 1 cm de LAS hay cuadriláteros EXACTAMENTE cocirculares (empates reales, no errores de redondeo), y el Delaunay de PDAL elige su diagonal según el orden de inserción, que depende de toda la nube: quitar puntos cambiaba celdas a 112–448 m. Con la perturbación los puntos quedan en posición general y la triangulación es única;
  - recortar la nube no cambia nada a más de 10 m de las teselas afectadas (radio de contexto del refinado y del TIN). L-H33 queda resuelto;
  - **nueva línea base oficial:** `bench/results/20261020_120850_actual.json` (código `647bfce`), SHA256 `61a6b3b7c03925b14feeec4adb71d72c2c4240016bf88986fa5bc11e45918257`;
  - calidad frente al CNIG sin cambios: kappa ±0,0001; `classify_ground` +5 %.
- **Reproducibilidad ante el recorte (H33):**
  - las rejillas de SMRF, PMF, ELM, la envolvente y el ruido se anclan a una red fija. SMRF, PMF y ELM lo hacen mediante centinelas que nunca se escriben;
  - el TIN de semillas pasa a coordenadas locales y lleva una perturbación determinista de 1 µm. Hallazgo: con coordenadas UTM, Qhull resolvía según el conjunto completo los cuadriláteros casi cocirculares de la rejilla de semillas (precisión numérica), y quitar 0,5 m del borde cambiaba unos 14 000 puntos en toda la tesela; ahora, 0 a más de 4,9 m;
  - quitar 0,5 m de un borde de PNOA 4512 cambiaba la clase de suelo del ~5 % de los puntos; ahora, del 0,03–0,05 % a más de 100 m. Ese residuo es propio de SMRF de PDAL;
  - CSF no se ancla.
  - Limitación L-H33: «SMRF de PDAL depende del tamaño de la imagen: ≤ 0,23 % de puntos cambia a más de 100 m del borde con recortes de 0,25–1,3 m; F3d tiene un núcleo al 0,23 %».
  - **Nueva línea base oficial:** `bench/results/20261019_153724_actual.json`.

### Rendimiento

- Detección estadística de ruido con `cKDTree` multihilo: los mismos puntos que PDAL `filters.outlier`, en 12 s frente a 223 s.
- Lectura y escritura LAS/LAZ con laspy + lazrs en paralelo: datos idénticos, lectura 1,7 veces y escritura 2,7 veces más rápidas.
- GDAL multihilo (`GDAL_NUM_THREADS=ALL_CPUS`).
- **E-dens «auto»** (EXPERIMENTAL, desactivado por defecto): `ENVELOPE_DEFAULTS["seed_cap"] = "auto"` activa la semilla por submuestra de 10 puntos solo si el suelo de SMRF supera 50 pts/m² (nubes densas de dron; en PNOA nunca se activa). Validado en StREAM Lab 2026 (sin hojas): reduce el tipo I del 58 al 6 %, pero sube el MDT unos 4 cm en las celdas medidas (p95 +1,8 cm), así que **no se aprueba** y sigue desactivado. Configuración del arnés: `edens_auto`.
- **Arnés (`bench/`):**
  - árbitro LightGBM de suelo (`bench/arbiter.py`, EXPERIMENTAL, solo arnés): validación cruzada por pliegues de teselas adyacentes y modelo congelado con su SHA256. **Vetado definitivamente en PNOA:** en la prueba independiente 3 (324-4611) sube el kappa de 0,79 a 0,92, pero falla el veto de picos y el tipo II. No se publica ningún modelo;
  - pruebas independientes 2 (Lleida 299-4610) y 3 (Mollerussa 324-4611), una corrida cada una con variantes declaradas;
  - `compare_configs.py` con la regla de veto base × 1,05 + 20/km²; el desglose por clase de referencia incluye la clase 6.
- **TIN inestable marcado en el MDT (H31):**
  - las celdas cuyo valor cambia más de 0,1 m si una perturbación de 0,5 mm invierte la diagonal de un cuadrilátero casi cocircular se marcan en la banda 2 de `*_confianza.tif` y como `tipo = tin_inestable` en `escarpe_revision`;
  - la detección es exhaustiva sobre la triangulación de PDAL: prueba del círculo con margen k·δ·L³, con k = 4 fijado en 4515;
  - en PNOA 4515, 4512 y 300-4610 se marca el 0,13, 0,09 y 0,04 % de las celdas. Con la perturbación de prueba, ninguna celda sin marcar cambia más de 0,1 m;
  - el MDT queda idéntico; cuesta unos 13 s por km².
- **Teselado automático en `process_terrain`** (F3d; `tiling='auto'`, `tile_size_m`, `tile_buffer_m`):
  - si la nube no cabe en la RAM, se procesa por teselas. El plan se decide al principio con la cabecera y la RAM disponible, y con margen: cada tesela con su buffer usa como mucho el 60 %;
  - el reparto se hace en una sola pasada por bloques, con los mismos enteros (H28);
  - el umbral del ruido estadístico y el origen de su rejilla son globales (primera pasada);
  - los productos (nube, MDT, confianza y huecos) son continuos, y el control de huecos es global, con los conteos acumulados de los núcleos;
  - en PNOA 4512, con 4 teselas de 500 m y 50 m de buffer: mismos puntos y enteros; la clase discrepa en el 0,37 % de los puntos frente a la nube entera; tipo I 16,06 → 16,07 %, kappa 0,8334 en ambas y MDT p95 0,3347 → 0,3363 m;
  - la guardia de memoria sugiere teselar el MISMO archivo con `process_terrain`, no `process_batch`.
- `process_terrain` en memoria (F3b): la nube se lee una vez y pasa por ruido → suelo → MDT sin archivos intermedios. Se escribe solo la nube clasificada (`<nombre>_suelo_<método>.laz`; antes `<nombre>_ruido_suelo_<método>.laz` más la nube de ruido). En PNOA 300-4610 pasa de 74,3 a 55,6 s, con nube, MDT, confianza y huecos idénticos al flujo anterior. Registro por hilo y con ámbito (`pdal_engine.memory_scope`): fuera de `process_terrain` nada cambia.
- `classify_above_ground` (H29): 556 → 111 s en PNOA 4512, con clasificación idéntica punto a punto.
  - Planaridad y normal en una sola consulta k-NN multihilo (`features.py`, cKDTree) en lugar de `filters.covariancefeatures` + `filters.normal`: 145 → 23 s. Planaridad igual a PDAL a < 1e-7. NormalZ difiere > 1e-6 en 192 de 5 M de puntos (máx. 3,5e-5, vecindades casi degeneradas), sin cambio en la máscara planar.
  - Ojo: el `knn = 20` de PDAL usa el punto y 20 vecinas (21 puntos); se replica igual.
  - Agrupación de edificios por orden en una pasada, en lugar de una máscara de toda la nube por objeto: 274 s → < 1 s con 3321 objetos.
- Ruido + suelo + MDT de una tesela PNOA de 1 km²: 486 → 172 s y 559 → 145 s, con resultados idénticos punto a punto. La línea base anterior se midió con carga concurrente. La medición limpia de referencia (`bench/perf.py`, 3 repeticiones, sin otra carga) da 129–131 s por tesela, con 2,1–2,3 núcleos de 16 en promedio y 4,0–4,6 GB de RAM pico.

### Documentación

- Guía [Refinar después: suavizar curvas como en Global Mapper](docs/flujo-de-trabajo.md#refinar-después-suavizar-curvas-como-en-global-mapper): suavizado cartográfico con `make_contours` frente a refinamiento del MDT con `refine_dtm`, tabla de síntomas, ejemplos de petición, por qué se suaviza la superficie y no las líneas, y limitaciones actuales (sin suavizado de curvas existentes ni simplificación de vértices, ambos en la hoja de ruta).

## [0.2.0] - 2026-10-16

### Añadido

- **Control de huecos del MDT** en `create_surface` (activo por defecto con `gap_control=True`):
  - clasificación de cada hueco por causa: `ocluido_edificacion`, `ocluido_vegetacion`, `ocluido_sin_clasificar` (hay puntos, pero ninguno de clases 3–6; se trata como vegetación y no se interpola automáticamente) o `sin_datos`;
  - políticas `void_policy`: `mask_large` (por defecto), `interpolate_all` y `mask_all`, con los umbrales `fill_max_area_m2` (100 m²) y `max_interp_dist_m` (5 m);
  - productos adicionales `*_confianza.tif` (distancia de cada celda al suelo medido) y `*_huecos.gpkg` (polígonos con área, causa, distancia máxima y acción);
  - `tin_max_edge_m`, para no triangular a través de huecos mayores que esa longitud de arista;
  - las zonas fuera de la huella de datos siempre quedan sin dato;
  - los huecos con acción "interpolado" que siguen sin dato (TIN limitado, método distinto de `tin` o hueco mayor que `max_fill_px`) se rellenan con `gdal.FillNodata` con la distancia que exige cada hueco; el resultado informa `filled_interpolated_cells` e `interpolated_cells_left_empty`.
- Herramienta **`analyze_gaps`**: diagnóstico de huecos antes de generar el MDT, con mapa PNG por causa y estadísticas (% medido, % interpolado, % enmascarado y huecos más grandes). Admite `allow_unknown_crs`, como `create_surface`.
- Herramienta **`refine_dtm`**: despike por mediana local (`despike_threshold`, `despike_window`) y suavizado `gaussian` o `median` con tope de cambio vertical por celda (`max_change`, 0,10 m por defecto). Genera un MDT nuevo, un ráster y un mapa de cambios.
- **Generalización de curvas de nivel** en `make_contours`: suavizado gaussiano previo en memoria (`smooth_sigma_px`, 1 celda por defecto; el MDT en disco no cambia) y eliminación de bucles cerrados pequeños (`min_closed_length`, por defecto 10 × tamaño de celda). El resultado informa `dropped_small_loops`. `process_terrain` expone los mismos controles como `contour_smooth_px` y `min_closed_length`.
- **Paquete instalable**: `pyproject.toml` declara los comandos `topo-mcp` (servidor) y `topo-mcp-setup`, el README como descripción larga y `testpaths` para pytest.
- Comando **`topo-mcp-setup`** con los subcomandos `check` (dependencias, CLI de PDAL y arranque real del servidor por stdio), `code` (registro en Claude Code con `--scope user|local|project`), `desktop` (registro en Claude Desktop con copia de seguridad y opciones `--wait` y `--relaunch`) y `all`. Todos los registros admiten `--dry-run`.
- `environment.yml` instala el propio paquete en modo editable (`-e .`).
- Referencia de herramientas generada desde el código con `python scripts/gen_tool_docs.py` ([docs/herramientas.md](docs/herramientas.md)).
- Documentación en `docs/`: instalación, flujo de trabajo, guía de parámetros, arquitectura y referencia de herramientas.
- Pruebas de huecos y refinamiento (`tests/test_quality.py`) y opción `--gaps` de `tests/make_sample.py` (lago, bosque denso y techo sin suelo).
- `.gitignore` para cachés de Python, metadatos de empaquetado, `topo_out/`, registros y `.mcp.json`.
- `workspace.sibling_output` para los productos derivados (`*_confianza.tif`, `*_huecos.gpkg`, `*_cambios.tif/.png` de `refine_dtm`, PNG de `extract_profile` y `compare_surfaces`), con la misma regla de no sobrescritura (`_2`, `_3`…).
- `classify_above_ground` informa `below_ground_points`: puntos más de 0,3 m por debajo del suelo, que quedan como no clasificados (1) para revisarlos.
- Pruebas nuevas: oclusiones sin clasificar, registro completo de `create_surface`, relleno de huecos interpolados, no sobrescritura de derivados, conservación de clases en `classify_above_ground` y validación de `run_pipeline`.

### Cambiado

- `classify_above_ground` solo reclasifica los puntos de clases 0, 1 y 3–6; conserva el suelo, el ruido, el agua (9), los puentes (17) y cualquier otra clase asignada antes.
- **Registro de trabajos completo**: cada herramienta guarda en `jobs.jsonl` todos sus parámetros (antes faltaban, entre otros, `output_format`, `reset_classes` y `allow_unknown_crs`). `create_surface` registra una sola entrada al final, con `void_policy`, los umbrales de huecos, `tin_max_edge_m`, `max_fill_px`, `gap_control`, los productos `*_confianza.tif` y `*_huecos.gpkg` y las estadísticas de huecos. `view` y `process_terrain` también quedan registrados, y `run_pipeline` guarda las etapas recibidas.
- `run_pipeline`: las rutas relativas de los escritores se resuelven dentro de `topo_out` de la primera entrada, no en el directorio del proceso.
- Se bloquean más etapas en `run_pipeline`: `readers.numpy` (lo instala `pdal-plugins`, junto con `filters.python`), `filters.shell`, `filters.streamcallback`, `readers.memoryview`, `readers.tindex` y `readers.stac`. Los orígenes de datos de `filters.colorization`, `filters.hag_dem`, `filters.dem` y `filters.overlay` deben ser archivos locales existentes.
- La descripción de `classify_ground` aclara que PMF usa los mismos argumentos que SMRF y que los valores por defecto de PDAL para PMF (`slope` 1.0, ventana 33, distancia 2,5) son mucho más permisivos.
- **Detección de edificaciones** en `classify_above_ground`: los puntos elevados se agrupan en objetos (`filters.cluster`) y se marca como edificación cada objeto con al menos `building_min_planar` de puntos planos y horizontales y un área envolvente de al menos `building_min_area` m². Sustituye a la marca de puntos coplanares uno por uno. El resultado incluye la lista `buildings` (puntos, área, fracción plana, centro y altura).

### Corregido

- Curvas maestras: el índice de cada curva se calcula redondeando `(cota − base) / interval`, para que los errores de coma flotante no hagan perder maestras.
- `reproject` con `target_crs`: la escala y el desplazamiento se recalculan para el sistema de destino (0,001 en proyectadas, 1e-7 en geográficas; desplazamiento automático) en lugar de heredar los del original.
- `classify_ground` rechaza valores de `slope` no positivos en SMRF y PMF.
- Huella de datos del análisis de huecos: el cierre morfológico ya no recorta el perímetro del levantamiento.
- Causa de los huecos ocluidos: en una nube sin clases 3–6 se etiquetaban como `ocluido_edificacion` (0 ≥ 0) y, con `mask_large`, un bosque denso se interpolaba siempre. Ahora la edificación exige puntos de clase 6 y el resto sale como `ocluido_sin_clasificar`.
- Versión del servidor: `MCPServer` anunciaba 0.1.0; ahora lee `topo_mcp.__version__` (0.2.0), igual que `pyproject.toml`.
- El mensaje de CRS ausente indicaba `reproject(assign_epsg=...)`; el parámetro es `assign_crs`.
- `run_pipeline` con un lector sin `filename` lanzaba `KeyError`; ahora devuelve un `ToolError` claro.
- Ejemplo de [flujo de trabajo](docs/flujo-de-trabajo.md): la resolución propuesta se calcula con la densidad de suelo y no con la total (MDT a 1 m, no a 0,5 m).

### Eliminado

- `.mcp.json`, `register_desktop.py` y `run_server.bat`: los sustituye `topo-mcp-setup`.

## [0.1.0]

Versión inicial.

### Añadido

- Servidor MCP por stdio con **21 herramientas**:
  - inspección: `inspect_cloud`, `inspect_raster`;
  - preparación: `reproject`, `clean_noise`, `thin`, `clip`, `merge_clouds`, `convert_format`;
  - clasificación: `classify_ground` (SMRF, CSF, PMF) y `classify_above_ground`;
  - superficies y productos: `create_surface` (MDT, MDS, CHM, intensidad), `make_contours`, `extract_profile`;
  - cálculos: `compute_volume`, `compare_surfaces`;
  - visualización: `view`, `open_in_viewer`;
  - flujo completo: `process_terrain`;
  - avanzado: `run_pipeline`, `list_pdal_stages`, `job_history`.
- Motor PDAL con validación de pipelines: etapas bloqueadas, escritores en lista blanca, entradas existentes y salidas nuevas dentro de `topo_out`.
- Comprobación del CRS: las operaciones métricas exigen un sistema proyectado.
- Curvas de nivel 3D con maestras e intermedias (GPKG, DXF, SHP, GeoJSON), volúmenes de corte y relleno, y diferencias entre superficies.
- Vistas PNG de nubes y rásters para verificar los resultados.
- `run_pipeline` para pipelines PDAL personalizados, con la misma validación.
- Salidas en `topo_out/` sin sobrescritura y registro de cada operación en `topo_out/jobs.jsonl`.
- Registro en Claude Code con `.mcp.json` y en Claude Desktop con `register_desktop.py`.
