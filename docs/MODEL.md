# Modelo experimental v0.1

Este documento describe el estimador de referencia conservado en v0.2. El [modelo aprendido y su integración satelital](MODELO_APRENDIDO.md) explican el entrenamiento local, sus requisitos y las condiciones en que se usa esta referencia.

## Qué estima

Rendimiento medio orientativo de soja en t/ha para el área interior a 20 m del alambrado. La producción se calcula como rendimiento × hectáreas interiores; no se extrapola al borde excluido. El modelo usa el centroide del alambrado para obtener clima y supone uniformidad del interior. No es rendimiento potencial sin limitaciones ni una predicción entrenada.

## Algoritmo reproducible

1. Referencia `B`: media aritmética de todos los rendimientos de soja ingresados, incluidos ceros; si no existen, referencia indicada por el productor.
2. Seleccionar cinco ventanas con igual fecha de inicio y duración de campañas pasadas, que hayan terminado al menos siete días antes de la consulta. Las fechas de 29 de febrero se mapean al 28 en años no bisiestos. Ningún análogo contiene futuro.
3. Consultar lluvia, ET₀ FAO y temperatura máxima diaria en el centro del lote. Usar archivo hasta hoy−6 días; endpoint forecast para hoy−5 a hoy+13. Los datos del pasado son modelados, no observaciones del lote. Se requiere cobertura completa de ese período; el resto del futuro se toma de cada análogo.
4. Para cada día `i`, calcular proporción del ciclo `p=i/N`. Kc simplificado: 0,4 hasta 15%; 0,8 hasta 35%; 1,15 hasta 80%; 0,6 en el resto. No infiere fenología real.
5. Agua disponible `A=min(C, S + 0,85×lluvia)`, demanda `D=max(0,1, Kc×ET₀)`, consumo `E=min(D,A)`, almacenamiento siguiente `S=max(0,A−E)`. `C` es la capacidad útil ingresada; almacenamiento inicial = `C×porcentaje/100`.
6. Déficit diario `1−E/D`, indicador de calor `clip((Tmax−35)/10,0,1)`. Peso doble entre 40–80% del ciclo, uno en el resto. Puntaje `Q=max(0,1; 1−0,85×déficit_promedio_ponderado−0,15×calor_promedio_ponderado)`.
7. Puntaje de referencia `R`: media de los puntajes de los cinco análogos completos. Para cada escenario futuro combinado: `Y=clip(B×clip(Q/R,0,2,1,5),0,10)`. La estimación central es la mediana de esos cinco rendimientos.
8. Rango mostrado: mínimo y máximo de escenarios, ampliados por `max(0,25 t/ha; Ycentral×0,18)` con al menos tres antecedentes de soja; en caso contrario `max(0,25; Ycentral×0,30)`. Límite inferior nunca negativo. **Estas amplitudes son supuestos, no errores estimados con validación**.

El puntaje relativo permite expresar un escenario más seco/húmedo que las campañas climáticas de referencia, pero no identifica la causalidad ni calibra la relación agua-rendimiento a partir de los antecedentes. Los factores, pesos, umbrales, límites y márgenes son heurísticos explícitos. Las fechas históricas se validan y registran, pero esta versión solo usa los rendimientos históricos de soja para la referencia; no ajusta una curva por fecha histórica ni por rotación.

## Por qué no puede prometer precisión

La respuesta real depende de genotipo, fotoperíodo, suelo, fecha de siembra, manejo y estrés durante etapas específicas. La aproximación por porcentaje de ciclo no sustituye un modelo fenológico. No incluye agua subterránea, riego, napa, radiación, heladas, granizo, anegamiento, nutrientes, plagas, malezas ni distribución de plantas. La oferta hídrica inicial es declarada por el usuario. Cinco años no representan toda la variabilidad climática ni un pronóstico estacional probabilístico. La resolución del clima es de kilómetros; no hay lectura satelital de cada parcela.

Un aumento del número de días disponibles no elimina el error estructural. Se mantiene un margen mínimo incluso al terminar el ciclo; el resultado no equivale al rendimiento cosechado. No hay métricas MAE/RMSE publicadas porque aún no se realizó una evaluación agronómica.

## Camino a un producto validado

1. Reunir campañas georreferenciadas con rendimientos verificados, cultivares/grupos de madurez, manejo, perfiles de suelo y fechas fenológicas.
2. Incorporar observaciones Sentinel-2 con máscara de nubes y promedio sobre el polígono interior, con trazabilidad de fecha/resolución; no interpretar NDVI como rendimiento sin calibración.
3. Elegir y calibrar un modelo agronómico o estadístico; comparar contra referencias simples (media histórica, media regional).
4. Separar entrenamiento y evaluación por año y establecimiento, sin filtrar datos futuros hacia las predicciones semanales. Evaluar MAE, RMSE, sesgo y cobertura de intervalos por región y etapa.
5. Incorporar monitoreo de deriva, incertidumbre calibrada y revisión con un profesional agrónomo antes del uso operativo.
