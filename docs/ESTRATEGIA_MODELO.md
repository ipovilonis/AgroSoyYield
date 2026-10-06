# Estrategia para estimar rendimiento de soja con antecedentes, clima y satélites

Fecha: 5 de octubre de 2026. Diseño original, con una primera implementación local en v0.2: ver [modelo aprendido](MODELO_APRENDIDO.md). El modelo compartido regional y la validación prospectiva continúan pendientes; esta estrategia describe la evolución propuesta.

## 1. Resultado que debe producir el sistema

Estimar el rendimiento medio final de soja, en t/ha, para el interior del lote ubicado a más de 20 metros del alambrado. Publicar estimación central, intervalo predictivo, fecha de cálculo, fecha de última imagen útil, cobertura válida y fecha hasta la que llega el clima. La producción del interior es rendimiento × hectáreas interiores; no extrapolar automáticamente al borde excluido.

La revisión principal se dispara por cada adquisición satelital nueva que supere el control de calidad y esté disponible en el proveedor. La consulta climática permanece semanal. Un cálculo satelital usa el último clima guardado; si lleva más de siete días sin refrescarse, solicita una actualización antes de calcular. No esperar al cierre de una semana para procesar una imagen válida.

Sentinel-2 tiene una revisita nominal de cinco días, según [ESA](https://www.esa.int/Applications/Observing_the_Earth/Copernicus/Sentinel-2). La frecuencia efectiva se mide por lote: depende de órbita, cobertura, nubes y publicación. No prometer una imagen limpia o un rendimiento nuevo exactamente cada cinco días.

## 2. El historial del productor se convierte en datos de entrenamiento

Registrar cada **lote-campaña** como una unidad independiente:

| Dato | Uso | Control necesario |
|---|---|---|
| Polígono de esa campaña | Recuperar clima e imágenes del lugar correcto | Guardar versión; preguntar si el lote cambió de forma o superficie |
| Cultivo y condición primera/segunda | Elegir campañas de soja y representar rotación | Un rendimiento de trigo o maíz no es una etiqueta de rendimiento de soja |
| Fecha de siembra y de cosecha | Delimitar series históricas | Orden temporal, ausencia de superposiciones, identificar registros corregidos |
| Rendimiento de soja y unidad | Variable objetivo | Convertir qq/ha o kg/ha a t/ha; conservar cosechas de cero |
| Superficie cosechada y alcance del rendimiento | Consistencia entre etiqueta e interior | Distinguir promedio de todo el lote, del interior, de balanza y de monitor |
| Variedad/grupo de madurez, densidad, riego | Explicar diferencias de manejo | Opcionales al inicio; faltante explícito, no valor inventado |
| Suelo, capacidad de agua y estado inicial | Contexto y balance hídrico | Distinguir dato medido, estimado y predeterminado |
| Daños excepcionales y pérdida de superficie | Interpretar campañas anómalas | Registrar sequía, granizo, plagas, anegamiento; no borrar pérdidas como "outliers" |

El promedio de rendimiento de todo el lote es una etiqueta aproximada para aprender sobre el interior. No puede presentarse como una medición exacta del interior. Si existe un mapa de cosecha calibrado, recortarlo con el mismo polígono interior y ponderar por área. Con etiquetas globales, evaluar sesgo de borde y señalar la limitación; no entrenar mapas de rendimiento por píxel con una única etiqueta global fingiendo verdad espacial.

Para cada campaña histórica de soja, reconstruir automáticamente su serie de clima y Sentinel-2. Un registro pasa a entrenamiento solo si tiene etiqueta de cosecha aceptable y trazabilidad de geometría, fecha y fuentes. Registrar exclusiones y mantener la etiqueta original; las correcciones son versionadas.

**Pocas campañas de un lote no alcanzan para aprender decenas de coeficientes.** Con uno a cinco antecedentes, personalizar una referencia y un ajuste de lote. Para un modelo que se transfiera entre zonas, reunir campañas verificadas de varios establecimientos, con autorización explícita para su utilización conjunta. La app no dispone hoy de esa base ni de un modelo regional previamente entrenado. Los rendimientos departamentales sirven para contexto o validación agregada; no sustituir una etiqueta de lote con el promedio departamental.

## 3. Recuperación y preparación de imágenes

### Fuente propuesta

Sentinel-2 Level-2A, reflectancia de superficie, consultado mediante STAC y leído como Cloud-Optimized GeoTIFF (COG). Para el primer prototipo, usar [Earth Search de Element 84](https://github.com/Element84/earth-search); auditar la colección elegida y su continuidad antes de fijarla. El catálogo documenta colecciones `sentinel-2-l2a` y `sentinel-2-c1-l2a`, así como escala/offset y posibles huecos. Usar [Copernicus Data Space STAC](https://documentation.dataspace.copernicus.eu/APIs/STAC.html) como alternativa, con un adaptador separado y sus requisitos de acceso.

El [registro de Sentinel-2 COGs en AWS](https://registry.opendata.aws/sentinel-2-l2a-cogs/) describe disponibilidad global L2A desde diciembre de 2018 para ese conjunto. Auditar campañas anteriores y cobertura argentina real; si falta L2A, no asumir que otra colección contiene el mismo archivo completo. Puede requerirse procesamiento de L1C o una rama sin satélite, con validación independiente.

### Procesamiento por adquisición

1. Consultar intersección con el lote y período de campaña. Leer solo ventanas de raster que cubran el interior; cachear metadatos y recortes para evitar descargar escenas enteras repetidamente.
2. Aplicar escala y offset del producto/proveedor. Verificar diferencias de versiones y reprocesamientos. No dividir todos los DN por 10.000 de forma indiscriminada: el [proveedor documenta offsets radiométricos](https://github.com/Element84/earth-search#gainoffset-in-items-after-jan-25-2022).
3. Alinear bandas en una grilla métrica fija por lote. Trabajar a 10 m para rojo/NIR y a 20 m para red-edge/SWIR; remuestrear no crea información de mayor resolución. Las [resoluciones y la capa SCL](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html) están documentadas por Copernicus.
4. Excluir nubes, cirros, sombras, nieve, píxeles saturados y sin dato con SCL y, si existe, probabilidad de nube. Dilatar la máscara alrededor de nubes/sombras y calibrar el margen. El porcentaje de nubes de la tesela es solo un prefiltro; la decisión depende del interior del lote.
5. Mantener señales de suelo desnudo, senescencia o agua detectada como observaciones reales, con banderas de calidad. No descartar un NDVI bajo por considerarlo automáticamente un error: podría representar un cultivo fallado. Una clase de agua no demuestra por sí sola anegamiento agronómico.
6. Usar píxeles cuyo soporte quede dentro del área evaluada o ponderar el área intersectada con un control explícito de mezcla de bordes. Un polígono con retiro de 20 m no impide por sí solo que un píxel limítrofe incluya superficie externa.
7. Si el lote cruza teselas, reunir las de la misma adquisición/pasada antes de calcular cobertura. Deduplicar escenas equivalentes y no mezclar fechas distintas bajo una supuesta imagen única.
8. Calcular calidad: porcentaje del interior con datos válidos, cantidad de píxeles, distribución espacial de faltantes, edad de observación y plataforma/versión del producto.

**Regla inicial a evaluar:** aceptar una observación del lote cuando cubra al menos 80% del interior y tenga al menos 50 píxeles válidos equivalentes a 20 m (aproximadamente 2 ha de soporte). Son umbrales propuestos, no estándares validados. Comparar sensibilidad a 60/80/90% y al tamaño mínimo durante el piloto. Muchos píxeles vecinos no equivalen a muchas campañas de entrenamiento independientes. Los lotes más pequeños usan la rama climática y muestran "resolución satelital insuficiente".

La cobertura válida puede ser parcial y sesgada hacia los sectores más sanos; no reducir incertidumbre solo porque existen muchos píxeles. Con una observación rechazada, guardar el motivo, conservar la última imagen útil y comunicar su antigüedad.

## 4. Variables satelitales y climáticas

Comenzar con pocas variables interpretables y compararlas mediante pruebas de contribución, antes de incorporar decenas de bandas o una red neuronal.

| Señal | Definición o resumen inicial | Interpretación y límite |
|---|---|---|
| NDVI | `(B08-B04)/(B08+B04)` a 10 m | Cobertura/vigor; puede saturarse con dosel denso |
| EVI2 | `2,5*(NIR-rojo)/(NIR+2,4*rojo+1)` con reflectancias | Señal complementaria del dosel; validar frente a NDVI |
| NDRE | `(B8A-B05)/(B8A+B05)` a 20 m | Señal red-edge; no convertir directamente a nitrógeno ni t/ha |
| NDMI | `(B8A-B11)/(B8A+B11)` a 20 m | Señal óptica relacionada con agua/dosel; no es humedad medida del perfil |
| Variabilidad | Mediana, media por área, p10/p90 y dispersión | Heterogeneidad del interior y sensibilidad a cobertura parcial |
| Dinámica temporal | Pendiente reciente, integral observada, máximo **hasta la fecha**, días sin dato | Evolución sin usar futuro ni suavizado retrospectivo |
| Clima | Lluvia, ET₀, Tmax/Tmin, radiación y variables derivadas | Datos diarios almacenados y agregados por ventanas de 7/14/30 días |
| Estado del cultivo | Días desde siembra, tiempo térmico, suelo/agua y manejo | Etapa estimada; la calibración fenológica depende de grupo de madurez y fotoperíodo |

Comparar señales a igual avance del cultivo, considerando fecha de siembra y temperatura, no solo la misma fecha de calendario. Una caída normal por senescencia no debe interpretarse siempre como pérdida de rendimiento. Los límites térmicos y la fenología se calibran con datos de campo; antes de eso, indicar que son aproximaciones.

Actualizar semanalmente los datos diarios de [Open-Meteo](https://open-meteo.com/en/docs/historical-weather-api), conservando proveedor, modelo, grilla y revisiones. Calcular valores para las celdas que intersectan el lote si aporta información frente al centroide. La resolución meteorológica de kilómetros no se vuelve de 10 m al combinarla con Sentinel-2.

Separar clima transcurrido, pronóstico emitido y escenarios del futuro lejano. Para evaluaciones retrospectivas con pronóstico, usar ejecuciones históricas disponibles a la fecha de corte, por ejemplo [Single Runs API](https://open-meteo.com/en/docs/single-runs-api). La serie continua Historical Forecast no equivale al pronóstico a 14 días emitido en una fecha pasada. Si no se dispone de ese archivo, evaluar una variante que use solo pasado y análogos; no reconstruir el futuro con el tiempo que realmente ocurrió y llamarlo pronóstico.

## 5. Modelo recomendado: compartido y personalizado

### Primera opción con datos limitados

Entrenar una regresión regularizada o un modelo aditivo con pocas variables climáticas/satelitales, etapa y manejo disponible. Añadir efectos de región y un ajuste de lote con regularización fuerte (modelo jerárquico). El ajuste de lote acerca el modelo al historial del productor; cuanto menos antecedentes, más se aproxima a la referencia compartida y mayor incertidumbre conserva.

Una formulación posible es:

`log(1 + Y_lote,campaña) = f(X_disponible_hasta_t, avance_t) + efecto_región + efecto_lote + error`

`Y` es el rendimiento final, incluidos ceros. `f` aprende con etiquetas históricas; los efectos capturan diferencias persistentes y también incertidumbre. Evitar sumar una corrección hídrica fija encima del modelo si este ya incluye agua/estrés: duplicaría el mismo efecto. Para publicar rendimiento esperado, corregir el sesgo de retransformación o integrar la distribución predictiva; transformar sin más la media logarítmica no devuelve la media en t/ha.

No ajustar por lote un modelo de muchas variables con tres cosechas. Tampoco reemplazar falta de etiquetas por miles de píxeles de un solo lote: comparten una campaña y una misma etiqueta. Si solo se dispone del historial de un productor, mantener la salida como estimación exploratoria, de complejidad pequeña, y medirla contra su promedio histórico.

### Segunda opción cuando crece la base

Comparar modelos de árboles potenciados con variables agregadas y regularización. Elegirlos solo si mejoran los resultados fuera de muestra, especialmente en establecimientos nuevos y campañas secas. Mantener la regresión como referencia. No establecer un número universal de campañas que garantice precisión: usar curvas de aprendizaje y cobertura por región, manejo y etapa.

Como línea posterior, evaluar un modelo de crecimiento de soja calibrado que asimile LAI derivado de Sentinel-2 y corrija estados del dosel/agua. La [investigación de acoplamiento Sentinel-2 y modelo de soja](https://doi.org/10.1016/j.agrformet.2021.108553) demuestra una vía técnica, pero sus resultados no validan automáticamente AgroSoyYield. Con las entradas actuales, la falta de parámetros de suelo/cultivar dificulta identificar todos los procesos; la asimilación física no es la primera dependencia del producto.

### Predicción por momentos de campaña

Crear muestras históricas truncadas a cada fecha de imagen aceptada: predictores conocidos hasta ese momento y etiqueta final de cosecha. Las diferentes fechas de una misma campaña permanecen juntas en entrenamiento o prueba. Ponderar para que campañas con más imágenes no dominen por tener más filas.

En esas muestras no utilizar la fecha real de cosecha futura para normalizar el avance, el máximo de NDVI de toda la campaña, un suavizado que lea imágenes posteriores ni la propia etiqueta para calcular la referencia del lote. Estimar avance con siembra y parámetros conocidos a la fecha. Ajustar referencia local, efectos, transformaciones y selección de variables dentro de cada partición de entrenamiento; una etiqueta solo está disponible una vez confirmada la cosecha.

Usar un modelo condicionado por avance o modelos por ventanas de etapa con transiciones verificadas. Separar rama con satélite y rama sin satélite; evaluar ambas. Antes de emergencia puede usarse solo historia y clima. Al aparecer imágenes, la misma estimación final se actualiza con el desarrollo observado, conservando trazabilidad del cambio.

El rendimiento nuevo no exige volver a entrenar: ejecutar inferencia con el modelo vigente y nuevos predictores. Reentrenar al incorporar cosechas verificadas y promover una versión solo tras evaluación. Registrar también cambios en el modelo para no confundirlos con evolución del cultivo.

## 6. Frecuencia y reglas de actualización

| Evento | Acción | Qué ve el productor |
|---|---|---|
| Alta de campaña | Referencia histórica y predicción inicial si existe un modelo aplicable | Fecha, fuentes y condición inicial |
| Cada siete días | Refrescar clima diario, pronóstico y estado hídrico | Fecha climática nueva; estimación climática provisional cuando esté validada |
| Cada 6 horas, como configuración inicial | Consultar escenas recientes del catálogo; frecuencia técnica ajustable según cuotas | No generar una predicción solo por consultar |
| Nueva adquisición válida | Procesar, actualizar predictores y recalcular rendimiento inmediatamente | Nueva estimación vinculada a la imagen y a su cobertura |
| Imagen nueva con nubes o mala cobertura | Guardar rechazo; no inventar observación | "Última imagen útil: …; nueva imagen descartada por …" |
| Semana sin imagen válida | Actualizar por clima con rama validada o mantener resultado previo si esa rama no existe | "Actualización climática; sin observación satelital nueva" |
| Llegada atrasada o reprocesamiento | Versionar producto; recalcular con los datos hoy disponibles | Motivo de revisión, sin reescribir silenciosamente estimaciones antiguas |
| Cosecha confirmada | Registrar rendimiento real, cerrar seguimiento y preparar evaluación | Error de las estimaciones previas y resultado cosechado |

La cadencia del rendimiento **con información satelital nueva** sigue exactamente los eventos de adquisición aceptada, no un cron fijo de cinco días. La actualización climática semanal es complementaria. No usar la misma escena como si fuera nueva ni presentar una interpolación como observación. Si pasan, por ejemplo, 14 días sin imagen válida, mostrar alerta de antigüedad; ese umbral también se valida en el piloto.

Ejemplo ilustrativo: 1/12 imagen válida → estimación A; 6/12 adquisición nublada → A sigue siendo la última actualización satelital; 8/12 consulta climática → revisión climática B; 11/12 imagen válida → estimación C. Las fechas son ejemplos, no una agenda orbital del lote.

Guardar por separado fecha de adquisición, primera disponibilidad en proveedor, descarga, cálculo y corte climático. Para un satélite nuevo utilizar datos disponibles en el momento real del cálculo; en la evaluación histórica, recrear el momento de publicación, incluidos retrasos, en la medida en que existan metadatos. No afirmar una reproducción operativa exacta cuando esas fechas no están disponibles.

## 7. Evaluación e incertidumbre

1. Comparar media histórica del lote, referencia regional y modelo climático actual contra historia+clima y luego historia+clima+satélite. La ganancia del satélite debe demostrarse mediante esta comparación.
2. Hacer validación temporal: entrenar con campañas anteriores y probar en posteriores. Separar por establecimiento para medir transferencia y evitar compartir campañas entre conjuntos. Incluir campañas con sequía y pérdida de cosecha.
3. Calcular MAE, RMSE y sesgo en t/ha por región, etapa, modalidad primera/segunda y cobertura satelital. Reportar cantidad de lotes/campañas y comparación con referencia; un R² agregado no basta.
4. Estimar intervalos con distribución predictiva jerárquica o cuantiles, y calibrar su cobertura en campañas independientes. Para intervalos conformes considerar agrupamiento por lote/año y deriva; las garantías simples de datos intercambiables no se trasladan automáticamente a nuevas sequías.
5. Medir latencia, frecuencia de escenas aceptadas, fallos y porcentaje de predicciones con clima o satélite antiguo. Separar calidad operativa de precisión agronómica.
6. Registrar extrapolación: región/manejo/fecha fuera de entrenamiento, gaps largos, pocas etiquetas o falta de cobertura. Limitar la salida a referencia exploratoria o ampliar incertidumbre según lo evaluado; no asignar por defecto una confianza alta.

Propuesta de criterio de promoción: mejorar MAE frente a la mejor referencia al menos 10% en validación temporal independiente, sin empeorar materialmente sesgo ni cobertura en grupos relevantes, y lograr cobertura compatible con el intervalo anunciado. El 10% es una meta de producto a negociar con el error aceptable, no una precisión demostrada. Con un conjunto pequeño y diferencias inciertas, mantener el piloto. No fijar una promesa como "±300 kg/ha" antes de medirla.

## 8. Cambios de arquitectura necesarios

Mantener FastAPI para la app y separar descarga/procesamiento de imágenes en tareas persistentes. Durante el piloto, SQLite puede conservar catálogos y estadísticas; los rasters recortados se guardan en disco/almacenamiento de objetos. Para operación continua o múltiples usuarios, incorporar cola, workers y base con control de acceso por productor. Requiere un servidor activo: el repositorio privado no ejecuta estas tareas por sí solo.

Entidades propuestas:

- `field_seasons`: campaña, versión de polígono, manejo, etiqueta real y calidad.
- `satellite_scenes`: proveedor, ID, adquisición, publicación, revisión, activos y checksum.
- `field_observations`: geometría, escena, estadísticas, cobertura, banderas y aceptación/rechazo.
- `weather_snapshots`: días transcurridos, modelos, hora de emisión de pronóstico y revisiones.
- `feature_snapshots`: predictores reproducibles con fecha de corte y versión del extractor.
- `model_versions`: datos de entrenamiento, particiones, métricas, hiperparámetros y artefacto.
- `prediction_events`: resultados inmutables, causa (`satellite`, `weather`, `initial`, `model_revision`), fuentes e intervalo.
- `jobs`: estado, intentos, próxima ejecución y clave de idempotencia.

La tabla actual `predictions` conserva un resultado por lote y día. Sustituirla por eventos con timestamp y claves de fuente/versión: puede haber más de una adquisición o revisión en el mismo día. Migrar conservando estimaciones históricas; mantener las entradas originales y su versión. Un duplicado de escena no produce otra actualización; un reprocesamiento se registra como revisión.

Componentes a implementar: adaptador STAC, lectura de COG y máscaras, extractor temporal, modelos y entrenamiento, validación histórica, planificador por eventos y pantalla de calidad/frescura. Librerías candidatas: `pystac-client`, `rasterio`, `numpy`, `scikit-learn` y el marco estadístico elegido para el modelo jerárquico, verificando versiones/licencias al implementar. No instalar infraestructura ni contratar servicios durante esta etapa de estrategia.

## 9. Plan de ejecución y entregables

| Etapa | Trabajo | Condición para avanzar |
|---|---|---|
| A. Auditoría de datos | Piloto propuesto de 10–20 lotes y 3–6 campañas de soja cuando existan; geometrías, etiquetas, clima y disponibilidad L2A | Inventario real, acuerdos de uso y reporte de huecos; esos tamaños prueban viabilidad, no garantizan generalización |
| B. Serie satelital reproducible | Retiro de 20 m, máscara de calidad, bandas, índices, cobertura y caché | Comparación de recortes con revisión visual/agronómica; pruebas de nubes, offsets y teselas |
| C. Base para aprender | Reconstruir predictores históricos truncados y particiones por año/establecimiento | Sin fuga de información; etiquetas y cobertura auditadas |
| D. Modelos y evaluación | Referencias, modelo regularizado/jerárquico y comparación de incorporación de satélite | Reporte por etapa y región; decisión de piloto o promoción basada en datos |
| E. Operación por imágenes | Jobs persistentes, clima semanal, imágenes cada adquisición útil, registros inmutables y estados de la UI | Ensayos de duplicados, reintentos, nubes persistentes, escena tardía y caída del servidor |
| F. Campaña prospectiva | Congelar modelo, registrar estimaciones y contrastar con cosecha independiente | Evidencia prospectiva antes de declarar precisión operativa |

Dependencias principales: campañas con rendimiento real, límites históricos correctos y representación regional. La obtención de datos y una cosecha prospectiva no pueden reemplazarse con más programación. La etapa siguiente más útil es la auditoría A junto con el extractor B; permite saber cuánto historial puede aprovecharse antes de entrenar.

## 10. Estado y decisión recomendada

Desarrollar un modelo compartido con ajuste de lote, usando series satelitales y clima truncadas al momento de cada predicción. Adoptar Sentinel-2 L2A y recalcular con cada adquisición útil. Mantener refresco climático semanal y una rama climática identificada para días sin observación. Validar antes de sustituir el modelo actual; conservarlo como referencia durante la comparación.

La v0.2 incorpora catálogo satelital, extractor de índices, entrenamiento local de pocos predictores y actualización por imágenes mediante trabajos persistentes. Sigue pendiente reunir etiquetas regionales autorizadas, entrenar el modelo compartido, calibrar intervalos y validar prospectivamente. Las diferencias y límites de la primera implementación se documentan en `MODELO_APRENDIDO.md`.
