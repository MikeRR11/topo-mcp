# Flujo de trabajo

No hace falta conocer las herramientas: se describe lo que se necesita y Claude las encadena. Este documento explica cómo funciona el proceso y en qué momentos decide el usuario.

## Modos de trabajo

| Modo | Qué hace el usuario | Cuándo conviene |
|---|---|---|
| **Rápido** | Pide el producto: *"saca el MDT y curvas cada metro"*. Claude usa los valores por defecto. | Vistas previas, terreno sencillo |
| **Guiado** (recomendado) | Aprueba en los puntos de decisión. Claude elige los parámetros, valida e itera. | Entregables |
| **Manual** | Fija parámetros: *"usa CSF con rigidez 1 y umbral 0,3"*. | Cuando ya se conocen los datos |

Los valores por defecto están pensados para terreno ondulado con densidad media. En montaña, ciudad o bosque denso conviene el modo guiado. Ver la [guía de parámetros](parametros.md).

## Flujo guiado de principio a fin

```mermaid
flowchart TD
    A[1. Explorar<br/>inspect_cloud · view] --> B{¿CRS correcto?}
    B -- no --> B2[reproject<br/>el usuario indica el sistema] --> C
    B -- sí --> C[2. Limpiar<br/>clean_noise]
    C --> D[3. Clasificar suelo<br/>classify_ground]
    D --> E[Validar: % suelo, vistas<br/>frontales, perfiles]
    E -- mal --> D
    E -- bien --> F[4. Diagnóstico de huecos<br/>analyze_gaps]
    F --> G{¿Vacíos grandes?}
    G -- decide el usuario --> H[5. MDT<br/>create_surface con control de huecos]
    H --> I[6. Refinar<br/>refine_dtm: despike / suavizado]
    I --> J[7. Productos<br/>curvas · perfiles · volúmenes]
    J --> K[8. Revisión<br/>view · QGIS · CloudCompare]
    K -- corrección manual --> D
```

### 1. Explorar
`inspect_cloud` informa el número de puntos, la extensión, el CRS, la densidad, el espaciado y las clases. Con esa información Claude evalúa qué resolución de MDT es realista: como regla, la celda debe ser al menos 2 o 3 veces el espaciado medio de los puntos de suelo.

### 2. Limpiar
`clean_noise` marca los puntos aislados como clase 7: reflejos, aves y multitrayectoria. Por defecto **marca, no borra**, para que se pueda revisar.

### 3. Clasificar el suelo e iterar
`classify_ground` (SMRF, CSF o PMF). Después Claude comprueba:
- El **porcentaje de suelo**. Si es demasiado bajo, se perdió terreno, como crestas o taludes; si es demasiado alto, quedaron objetos como suelo.
- Las **vistas frontales y laterales** con `view(color_by="classification")`, donde se ven a simple vista los errores en bordes y pendientes.
- Los **perfiles** sobre el MDT preliminar.

Si algo falla, ajusta los parámetros con un criterio explícito: más pendiente para taludes, ventana más grande para edificios grandes. Repite y explica qué cambió.

### 4. Diagnóstico de huecos (punto de decisión)
`analyze_gaps` muestra qué parte del área tiene suelo medido y dónde habrá que interpolar, y clasifica cada hueco por su causa:

| Causa | Ejemplo | Acción por defecto |
|---|---|---|
| `ocluido_edificacion` | bajo un techo | **Interpolar** (convención de MDT de suelo desnudo) |
| `ocluido_vegetacion` | bosque denso sin retornos al suelo | Interpolar si es pequeño; **enmascarar** si es grande |
| `ocluido_sin_clasificar` | hay puntos, pero la nube no tiene clases 3–6 (falta `classify_above_ground`) | Igual que vegetación: interpolar si es pequeño; **enmascarar** si es grande |
| `sin_datos` | agua, sombras de escaneo | Interpolar si es pequeño; **enmascarar** si es grande |

Ante vacíos grandes, Claude pregunta si se enmascaran (sin dato) o se interpolan declarándolo.

![Mapa de huecos](img/mapa_huecos.png)

### 5. MDT con control de huecos
`create_surface(kind="dtm")` genera el MDT y, además:
- `*_confianza.tif`, banda 1: la distancia de cada celda al punto de suelo más cercano, que mide cuánto se interpoló.
- `*_confianza.tif`, banda 2 (`tin_inestable`, H31): vale 1 donde el valor del MDT es **arbitrario entre dos triangulaciones** igual de válidas. Ocurre en paredones y bordes de muro, donde cuatro puntos casi equidistantes admiten dos diagonales; la diferencia puede ser de **varios metros**, y una perturbación de medio milímetro basta para cambiarla. En esas celdas no te fíes de la cota; revísalas en la capa `escarpe_revision` del GPKG, donde aparecen con `tipo = tin_inestable`. Suelen ser menos del 0,2 % del MDT.
- `*_huecos.gpkg`: los polígonos de huecos con su área, causa, distancia máxima y acción tomada.
- **Líneas de quiebre (opcional):** si el topógrafo midió en campo bordes de vía, cunetas, crestas o pies de talud, pásalas con `breaklines`. El MDT reproduce el pliegue en lugar de redondearlo. Antes de imponerlas se comprueba que su cota casa con la nube: si la mediana de la diferencia supera 0,25 m, se detiene, porque suele ser un datum vertical distinto. Reglas y preparación en [parámetros](parametros.md#9-líneas-de-quiebre-breaklines).

![MDT con vacíos enmascarados](img/mdt_enmascarado.png)

### 6. Refinar (punto de decisión)
`refine_dtm` elimina picos y pozos aislados, como un arbusto clasificado como suelo, y opcionalmente suaviza. El suavizado siempre lleva un **tope de cambio vertical** (`max_change`). Claude pregunta la tolerancia vertical del levantamiento antes de suavizar.

### 7. Productos
- `make_contours`: curvas 3D con maestras, generalizadas para quitar los bucles de rugosidad (comparación abajo).
- `extract_profile`: perfil sobre una polilínea, en CSV y PNG.
- `cross_sections`: abscisado de un eje (K0+000), su perfil longitudinal y secciones transversales cada `interval_m`, en CSV, GPKG y DXF (convención de lados de Civil 3D: negativo a la izquierda). Con una rasante (`grade_line`) y la sección típica del proyecto (`template`), también los chaflanes, las áreas de corte y relleno por sección y el volumen por áreas extremas con su acumulado, y con la σ del MDT, su incertidumbre.
- `compute_volume` y `compare_surfaces`: volúmenes de corte y relleno, y cambios entre fechas. Con la σ de cada superficie (`sigma_z_m`, o el JSON de `check_accuracy`), el volumen sale ± su incertidumbre (u y U95), y la diferencia puede usar como umbral el nivel de detección (`threshold="lod95"`). Ver la sección 11 de `parametros.md`.
- **Cotas puntuales:** `spot_heights` da cotas en rejilla (múltiplos exactos del paso) y, con un radio y un relieve mínimo según la escala del plano, cumbres y fondos.
  - Descarta las cotas donde el `*_confianza.tif` dice que el MDT está a más de 2 m del suelo medido.
  - Entrega un GPKG, un CSV PNEZD para Civil 3D y un DXF con puntos y rótulos.
  - Ver la sección 18 de `parametros.md`.

  > "Saca cotas cada 10 m y las cumbres y fondos con radio 25 m y 1 m de relieve, en el polígono del lote."
- **Pendientes, orientaciones y sombreado:** `terrain_derivatives` sobre el MDT (Horn de `gdaldem`).
  - Con los cortes de tu norma en `slope_classes`, da el área por clase (dentro de un polígono, si lo indicas) y los polígonos de cada clase. No hay clases por defecto.
  - Con `sigma_z_m` (o el JSON de `check_accuracy`), da el suelo de ruido: la pendiente que aparece solo por el ruido. Avisa si una clase baja no se distingue de él; entonces sube `analysis_cell_m`.
  - El sombreado es solo visual. Ver la sección 17 de `parametros.md`.

  > "Saca las pendientes del MDT de D:\obra con clases 0–3, 3–12, 12–25 y más del 25 %, en el polígono del lote, con σ = 3 cm."
- **Hidrología:** `hydrology` rellena las depresiones del MDT y da la dirección de flujo D8, la acumulación, los cauces y las cuencas.
  - Con un umbral de área aportante en m² (`stream_threshold_m2`, sin valor por defecto), da los cauces con su orden de Strahler. Con puntos de desagüe (`pour_points`, ajustados con `snap_distance_m`), sus cuencas.
  - Revisa las depresiones grandes que avisa: en vías suelen ser alcantarillas o puentes que el MDT no ve.
  - No abre terraplenes ni modela escorrentía. Ver la sección 19 de `parametros.md`.

  > "Saca los cauces del MDT de D:\obra con 1 ha de área aportante y la cuenca de la alcantarilla del punto que te paso, ajustado a 5 m."
- **Comparar dos épocas de levantamientos distintos:** primero `register_surfaces`, con zonas estables que no cambiaron: vías, roca, losas o bases de edificios, con variedad de pendientes.
  - Alinea la nueva con la antigua (traslación 3D) y mide el error que queda, `lod95_estable_m`.
  - Con la σ de las dos superficies (`sigma_z_new_m` y `sigma_z_old_m`, o los JSON de `check_accuracy`), avisa si las zonas estables no parecen estables.
  - Después, `compare_surfaces` sobre la `*_alineada.tif`, con `registration_json` y `threshold="lod95_estable"`.
  - Sin registro, un desajuste de georreferenciación se lee como cambio del terreno.
  - Si las zonas estables son casi planas, la herramienta lo dice y no inventa un desplazamiento horizontal.
  - Probado en dos pares reales de dron sin zonas estables duras: elige zonas duras (losas, vías asfaltadas, roca) y desconfía de un σ_MAD grande frente a la exactitud del MDT. Ver la sección 16 de `parametros.md`.

  > "Alinea el MDT de 2026 con el de 2025 usando las vías del polígono estables.gpkg y compara el acopio."
- **Acopio sin levantamiento previo del suelo:** `compute_volume` con el pie del acopio en `polygon_wkt` y `base_perimeter="tin"` o `"plano"`. La base se toma del perímetro.
  - Es una hipótesis, no una medida.
  - Dibuja el pie con margen fuera del material: un perímetro justo en el pie ya pierde un 2,6 %.
  - Lee el RMS del perímetro respecto a su plano y la caída media hacia fuera. Si avisa de que el perímetro va por el flanco, redibújalo más fuera.
  - En terreno natural accidentado, la base se equivoca decímetros. Ver la sección 15 de `parametros.md`.

  > "Calcula el volumen del acopio de D:\obra\mdt.tif con este polígono del pie, base desde el perímetro."

| Sin generalizar (59 curvas) | Generalizadas (12 curvas) |
|---|---|
| ![](img/curvas_sin_generalizar.png) | ![](img/mdt_curvas.png) |

## Refinar después: suavizar curvas como en Global Mapper

En Global Mapper el suavizado de curvas es una opción del momento de generarlas. Aquí funciona igual: no se editan las líneas ya trazadas, se **vuelven a generar** con otros valores. Eso tarda segundos y nunca daña el MDT ni las curvas anteriores, porque cada salida recibe un nombre nuevo (`_2`, `_3`…). Se pide en lenguaje natural; no hace falta recordar los nombres de los parámetros.

Hay dos niveles, según dónde esté el problema.

### Nivel 1: suavizado cartográfico de las curvas

Es el equivalente directo a Global Mapper. `make_contours` suaviza una **copia del MDT en memoria** justo antes de trazar; el MDT en disco no cambia. Se usa cuando el MDT está bien y solo se quiere una presentación más limpia.

| Control | Qué hace | Valores de referencia |
|---|---|---|
| `smooth_sigma_px` | Intensidad del suavizado, **en celdas** (el suavizado real es `sigma × resolución`). | `0` sin suavizar · `1` por defecto · `2–3` muy redondeado, para planos a escala pequeña |
| `min_closed_length` | Elimina los bucles cerrados pequeños (los "huevitos" por microrrelieve o ruido). Las curvas abiertas nunca se eliminan. | Por defecto 10 × celda (10 m con MDT a 1 m) · `0` los conserva todos |

Ejemplos de petición:

> "Regenera las curvas de 5 m de este MDT, más suaves, sigma 2, y quita los bucles de menos de 30 m."

> "Curvas de 1 m para replanteo, sin suavizar y sin quitar ningún bucle."

### Nivel 2: refinar el propio MDT

Si las curvas salen temblorosas o con bucles por **picos y pozos reales en la superficie**, el arreglo de fondo es corregir el MDT con `refine_dtm` y trazar las curvas sobre el resultado. Genera un MDT nuevo (`*_refinado.tif`) y deja intacto el original. Tiene dos etapas:

- **Despike:** sustituye por la mediana local las celdas que se apartan más de `despike_threshold` (0,3 m por defecto) de su entorno: arbustos clasificados como suelo, pozos por multitrayectoria.
- **Suavizado** `gaussian` o `median`, siempre con **tope de cambio vertical por celda** (`max_change`, 0,10 m por defecto), para no salirse de la tolerancia del levantamiento. Claude pregunta esa tolerancia antes de suavizar.

Además entrega un **mapa de cambios** (`*_refinado_cambios.tif` y `.png`) con lo que se movió cada celda, útil como soporte técnico del producto.

> "Refina el MDT con suavizado gaussiano sigma 1,5 y tope de 10 cm, y genera curvas de 1 m sobre el refinado."

### Cuál usar

| Síntoma | Nivel | Acción |
|---|---|---|
| Curvas correctas pero angulosas, para un plano | 1 | Subir `smooth_sigma_px` a 1–2 |
| Muchos bucles pequeños sin significado | 1 | `min_closed_length` por defecto o mayor |
| Bucles que sí son relieve real (montículos, acopios, hoyos) | 1 | `min_closed_length=0` |
| Picos o pozos aislados en el MDT | 2 | `refine_dtm` con despike |
| Rugosidad general de la superficie | 2 | `refine_dtm(smooth="gaussian", max_change=…)` según la tolerancia |
| Curvas dentadas en terreno llano con intervalo pequeño | — | Subir el intervalo o afinar la resolución; más suavizado solo lo disimula |

Los valores y criterios detallados están en la [guía de parámetros](parametros.md#5-generalización-de-curvas-de-nivel).

### Por qué se suaviza la superficie y no las líneas

Si se suaviza cada curva por separado, las curvas vecinas pueden **cruzarse o tocarse** en pendientes fuertes, algo inaceptable en un producto oficial. Al suavizar la superficie antes de trazar, todas las curvas salen del mismo terreno y por construcción nunca se cruzan. Por la misma razón, el suavizado de curvas no reemplaza a una buena clasificación del suelo: si el MDT tiene errores, el suavizado los esconde pero no los corrige.

### Lo que todavía no se puede hacer

- **Suavizar un archivo de curvas ya existente**, por ejemplo uno que venga de otro programa. Hay que partir de un MDT.
- **Simplificar vértices con Douglas-Peucker** para reducir el tamaño del DXF o del GPKG. El panel web ya lo usa, pero solo para la vista previa; las curvas que se escriben conservan todos sus vértices.

Las dos están en la [hoja de ruta](../README.md#hoja-de-ruta).

### 8. Revisión
`view` produce las imágenes de control. `open_in_viewer` abre los productos en QGIS o CloudCompare.

## Combinación con CloudCompare

El flujo más eficiente combina las dos herramientas:

1. **topo-mcp**: proceso automático (limpieza, suelo, MDT, huecos) y **señalización de las zonas problemáticas** con `*_huecos.gpkg` y las vistas.
2. **CloudCompare**: corrección manual **solo en esas zonas**, segmentando y reclasificando.
3. **topo-mcp**: regeneración del MDT y las curvas con la nube corregida y los mismos parámetros, en segundos.

Así el trabajo manual se limita a donde aporta criterio humano, y el resto es reproducible.

## Trazabilidad

Cada operación añade una línea a `topo_out/jobs.jsonl` con la fecha, la herramienta, los parámetros, los insumos, los productos, el pipeline PDAL y el tiempo. Desde H53 lleva además su `job_id`, el de la herramienta que la llamó (`parent_id`), la versión de topo-mcp y la huella sha256 de cada producto. Para consultarla:

> "Muéstrame el historial de trabajos de sample_data."

## Antes de procesar una entrega de un proveedor: el control de calidad

Si la nube la entrega un proveedor, `qc_delivery` comprueba primero si cumple el contrato: densidad (con la base que diga el contrato), huecos dentro del área contratada, desajuste entre franjas, regularidad, clases, CRS, versión y formato, y la validez de cada archivo. Sin la `spec` del contrato solo mide; los valores los pone el contrato, no la herramienta. Ver la sección 13 de `parametros.md`.

> "Revisa la entrega de D:\obra\entrega con densidad mínima de 8 pts/m² en primeros retornos, el 95 % de las celdas, y el polígono del contrato."

Después, `cross_validate_dtm` mide cuánto se equivoca el MDT según la distancia al suelo medido, con los datos de la propia entrega:
- retiene puntos de suelo al azar y por bloques de 5 a 40 m;
- rehace el MDT con los demás, con la misma cadena que `create_surface`;
- da el error por intervalo de distancia y la fracción del área en cada uno.

Es el complemento de `*_confianza.tif`: la confianza dice a qué distancia está cada celda, y esta tabla dice cuánto error cabe esperar a esa distancia. No es exactitud absoluta (eso es `check_accuracy`) y no da veredicto. Si avisa «estimación inestable», sube `repeats`. Ver la sección 14 de `parametros.md`.

> "Haz la validación cruzada del MDT de D:\obra\entrega dentro del polígono del contrato, con 10 repeticiones."

## Último paso: el informe de entrega

Cuando los productos están listos, `make_report` escribe el informe técnico de entrega a partir de ese registro. Es un HTML de un solo archivo que se imprime en A4 (y en PDF con «Imprimir → Guardar como PDF» del navegador). Va acompañado de un manifiesto CSV con la huella de cada producto.

> "Haz el informe de entrega de D:\obra, proyecto Vía norte, cliente Municipio, autor yo."

El informe no recalcula nada: cada cifra sale del registro. Dice de dónde viene cada producto (los datos originales y la cadena de procesamiento), su sistema de referencia, la exactitud (si se ejecutó `check_accuracy`) y los volúmenes con su base. También dice si algún producto cambió o falta desde que se registró. Ver la sección 12 de `parametros.md`.

## Conversación de ejemplo

```text
Usuario: Procesa D:\obra\levantamiento.laz para un MDT de entrega.

Claude:  [inspect_cloud] 12,4 M puntos, EPSG:9377, 8,2 pts/m² en total (espaciado 0,35 m).
         Hay 0,3 % de ruido probable.
         [clean_noise] [classify_ground smrf] → 61 % suelo: unos 5 pts/m² de suelo
         (espaciado de suelo ≈ 0,45 m). Con la regla de 2–3 veces ese espaciado,
         propongo un MDT a 1 m.
         [view frontal] En los taludes del costado norte se pierde la cresta;
         subo la pendiente de 0,15 a 0,35 y repito.
         [classify_ground slope=0.35] → 64 % suelo; las crestas ya se ven bien.
         [analyze_gaps] 96,8 % medido. Hay un vacío de 1.240 m² sin datos
         (parece la laguna) y bosque denso al oriente (2.100 m²).
         ¿Enmascaro ambos o los interpolo?

Usuario: Enmascara la laguna e interpola el bosque.

Claude:  [create_surface ...] [refine_dtm despike] 41 picos eliminados.
         ¿Cuál es la tolerancia vertical del levantamiento antes de suavizar?
         ...
```
