# Modelo implementado v0.2

La app incorpora entrenamiento **local por lote** con cosechas reales ingresadas, datos meteorológicos y Sentinel-2. No incluye un modelo regional preentrenado ni mezcla automáticamente datos de diferentes productores. Todos los resultados siguen siendo experimentales y requieren validación prospectiva.

## Funcionamiento

1. Recuperar el clima transcurrido hasta el día anterior y calcular un puntaje de déficit hídrico/calor acumulado, con coeficientes del balance descritos en `MODEL.md`. Los coeficientes del agua siguen siendo supuestos; la relación entre ese puntaje y cosecha se aprende de las etiquetas.
2. Consultar Sentinel-2 L2A en Earth Search para los últimos 30 días de la campaña. Leer COGs de rojo, NIR, red-edge, NIR estrecho, SWIR y SCL.
3. Aplicar radiometría y máscaras, unir teselas de la misma pasada, y extraer NDVI, EVI2, NDRE y NDMI a 20 m dentro del retiro de 20 m. El soporte completo de un píxel debe quedar en el interior; por eso se excluye además un margen para evitar mezcla en píxeles limítrofes. Aceptar ≥80% del soporte con datos válidos y ≥50 píxeles de 20 m. Esos umbrales son criterios iniciales de ingeniería, pendientes de evaluación agronómica.
4. Desde el día 21, reconstruir cada campaña histórica a la misma cantidad de días desde siembra. Usar solo clima e imágenes de ese prefijo. No usar la fecha real de cosecha para normalizar el avance. Excluir antecedentes ya cosechados a esa edad, con clima incompleto o contorno histórico desconocido.
5. Con al menos cinco campañas utilizables, ajustar `StandardScaler + BayesianRidge` directamente en t/ha. La cifra de cinco es un límite conservador de funcionamiento del prototipo; no demuestra suficiencia estadística ni precisión agronómica. Hay una fila independiente por campaña, no una etiqueta artificial por píxel.
6. Aprender con un predictor (`water_score`) y añadir un segundo (`evi2`) cuando tanto el presente como al menos cinco campañas históricas tienen una imagen aceptada con antigüedad ≤14 días. NDVI, NDRE y NDMI quedan visibles y trazables, pero no se añaden como coeficientes extra con tan pocas etiquetas.
7. Comparar contra la media histórica con evaluación temporal de ventana creciente: tres campañas anteriores para el primer ajuste, luego reservar la siguiente, sumar otra y repetir. Escalado y ajuste se calculan solo en entrenamiento. Una etiqueta se considera disponible después de cosecha. Si el modelo empeora MAE frente a la media en al menos dos reservas, conservar el estimador de referencia y mostrar el motivo.
8. Guardar artefacto JSON con coeficientes, covarianza, parámetros de escalado, etiquetas, fechas de corte, características, evaluación y huella del conjunto. Ejecutar el análisis en una cola persistente de trabajos; el usuario puede cerrar el navegador.

La comparación de unos pocos años no prueba generalización nacional. No se usa un umbral de MAE para declarar el producto validado. Un resultado aprendido puede seguir teniendo error grande ante manejo distinto o sequía no representada.

## Información que debe confirmar el productor

Los antecedentes necesitan el contorno histórico. En la interfaz puede confirmar que todos corresponden al mismo contorno actual; la API acepta un `geometry` diferente en cada cultivo anterior. Sin esa confirmación/geometría no se entrena usando automáticamente la ubicación presente.

Los rendimientos de otros cultivos se conservan pero no son etiquetas de soja. Los ceros se conservan. Los valores de agua útil y agua inicial actuales se aplican también a la reconstrucción histórica como supuestos, con trazabilidad. No hay actualmente suelo/agua inicial medidos por campaña, primera/segunda diferenciada ni efecto de cultivar.

Un promedio de balanza de todo el lote sigue siendo una etiqueta aproximada para el interior. Se necesita monitor de cosecha calibrado y recortado para validar específicamente ese interior. Ningún índice óptico se convierte directamente a t/ha sin etiquetas.

## Radiometría y calidad

La lectura por ventanas respeta escala y offset de STAC. Para COGs con `earthsearch:boa_offset_applied=true`, no vuelve a restar el offset que ya fue aplicado a los píxeles. Se verifica este comportamiento con una prueba de raster y una escena real. Las estadísticas se cachean por polígono, escena/revisión y versión del extractor.

SCL descarta nubes, cirros, sombras, nieve y datos defectuosos; se dilata un píxel la máscara de nube/sombra. Suelo desnudo y agua no se eliminan por su bajo vigor. Se descartan reflectancias negativas o fuera del control físico inicial, sin adivinar escalas ausentes. Revisar bandas y máscara en campos pequeños, interfaces de teselas y situaciones extremas antes de afirmar precisión.

La escena de fondo Esri del mapa es ilustrativa; sus fechas no equivalen a las del análisis Sentinel-2. La pantalla satelital presenta fecha, cobertura y estadísticas de la escena realmente procesada.

## Rango y salida

La regresión produce media y desviación predictiva gaussiana. La central se limita a valores no negativos. El rango nominal 90% usa ±1,645 desviaciones y se amplía con el máximo de: error RMSE temporal disponible, 0,25 t/ha y 15% de la central. Si algún predictor sale del rango de los antecedentes, se amplía otra vez por 1,5.

Esos márgenes son heurísticos, **no una calibración de cobertura**. La API conserva `interval_calibrated=false`. El resultado puede ser:

- `reference`: antes de día 21, sin cinco campañas utilizables o si el ajuste no mejora su referencia temporal.
- `learned_weather`: regresión local con clima, sin suficientes observaciones ópticas compatibles.
- `learned_satellite`: regresión local con clima y EVI2 observado.

En modo referencia se conserva el cálculo climático v0.1 y su margen orientativo. La app informa causa de fallback, campañas utilizadas, descartes y error temporal cuando existe. No hay resultados reales de validación publicados porque las campañas disponibles en este proyecto todavía no alcanzan.

## Agenda y persistencia

- Revisar vencimientos climáticos cada hora y recalcular cuando la última estimación tiene siete días. Cada análisis con una imagen nueva también consulta el clima reciente: puede haber actualizaciones climáticas adicionales a la semanal.
- Consultar imágenes cada seis horas por lote; una nueva adquisición aceptada dispara un trabajo sin esperar siete días. La latencia incluye el catálogo, la consulta y el procesamiento; no se promete imagen libre de nubes cada cinco días.
- Los reprocesamientos tienen huellas distintas. Cada evento conserva timestamp, causa, fuentes y versión; un duplicado exacto no genera otro resultado. Puede haber múltiples revisiones en el mismo día.
- Conservar originales de clima en `data/weather/snapshots`, observaciones en `data/satellite` y ajustes en `data/models/<id-lote>`. SQLite guarda trabajos y eventos. La tabla antigua no se borra; sus resultados se migran una sola vez.
- Recuperar trabajos interrumpidos al iniciar. Un servidor apagado no consulta satélites ni ejecuta trabajos; al reiniciar revisa las escenas de la ventana reciente, sin inventar resultados que nunca se emitieron.

## Usar y comprobar

En un lote guardado: abrir **Agregar antecedentes y entrenar**, ingresar/confirmar campañas y su contorno, guardar y analizar. El primer análisis histórico puede demorar varios minutos. La API asíncrona devuelve el ID del trabajo, consultable hasta completar o fallar:

```text
POST /api/fields/{id}/analyze
GET  /api/jobs/{job_id}
PUT  /api/fields/{id}/history
```

`POST /refresh` conserva el análisis síncrono para clientes anteriores. No ejecutar varios workers del servidor: esta cola está diseñada para un único proceso local.

Pruebas: `python -m pytest -q`. Incluyen fuga temporal, respuesta a predictores, pérdidas de cosecha, corrección radiométrica única, nubes, geometría, historial confirmado, idempotencia, eventos del mismo día, trabajos y migración. Los datos sintéticos de pruebas no se usan como cosechas de producción. Verificar software no mide precisión agronómica.

## Referencias y evolución

- [Earth Search: colecciones, activos y correcciones](https://github.com/Element84/earth-search).
- [Sentinel-2 L2A: bandas y SCL](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html).
- [BayesianRidge: ajuste y desviación predictiva](https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.BayesianRidge.html).
- [Rasterio: lectura por ventanas](https://rasterio.readthedocs.io/en/stable/topics/windowed-rw.html).

La estrategia compartida regional de `ESTRATEGIA_MODELO.md` sigue siendo la etapa siguiente: más establecimientos, manejo/suelo histórico, etiqueta espacial consistente, efectos jerárquicos, intervalos calibrados y evaluación prospectiva. Esta primera implementación proporciona el modelo local y la infraestructura satelital para reunir esa evidencia.
