# AgroSoyYield

Aplicación web en español para delimitar un lote de soja en Argentina y seguir una **estimación experimental del rendimiento medio** durante la campaña. El productor dibuja el alambrado o importa un GeoJSON; la app excluye una franja interior de **20 metros**, registra la historia agrícola y conserva los cálculos sucesivos.

> Versión 0.3: simulación biofísica en tiempo real con **APSIM Next Generation** (`Models.exe`) y clima diario de **NASA POWER API**, con puente de pronóstico reciente (Open-Meteo Forecast) y monitoreo de dosel **Sentinel-2**. Cuando APSIM no está disponible en el entorno, la app mantiene como respaldo el modelo local experimental (regresión bayesiana con ≥5 campañas o escenarios hídricos).

## Capturas

![Pantalla principal de AgroSoyYield: delimitación de lote y configuración de cultivo](docs/screenshots/agrosoy-home.png)

![Resultados de simulación en tiempo real con APSIM Next Generation, NASA POWER API y Sentinel-2](docs/screenshots/agrosoy-results.png)

## Ejecutar

Python 3.12 o posterior. No requiere Node ni una clave de mapas.

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1
pip install -r requirements.lock.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abrir **http://127.0.0.1:8000**. Alternativa sin activar el entorno en Windows:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Docker

```bash
docker compose up --build -d
```

La aplicación queda disponible solo en el equipo local, en el puerto 8000. El volumen `agrosoy-data` conserva lotes, clima y estimaciones. **No publicar este servidor directamente en Internet**: esta versión es para un productor en un servidor privado, sin cuentas ni aislamiento entre usuarios. Para un servicio multiusuario se necesitan autenticación, autorización por lote, copias de respaldo y un proxy HTTPS. No ejecutar múltiples workers: el planificador y su bloqueo son de un solo proceso.

## Flujo

1. Ubicar el campo mediante latitud/longitud y acercar el mapa satelital. También hay una capa OpenStreetMap.
2. Dibujar los vértices del alambrado y cerrar el polígono, o importar un GeoJSON `Polygon`, `Feature` o `FeatureCollection` con un único lote. Orden de coordenadas: longitud, latitud; WGS84.
3. Revisar el área total, la franja de borde y la superficie interior. Se rechazan cruces, huecos y lotes sin al menos 0,01 ha interiores. Una geometría cóncava puede producir varios sectores interiores.
4. Ingresar nombre, siembra y duración estimada (100–200 días). La campaña deriva de la fecha de siembra, con corte en julio. Se aceptan siembras hasta un año antes/después de hoy.
5. Agregar cultivos anteriores con fechas y rendimiento en **t/ha** (1 t/ha = 10 qq/ha). Para entrenar, cargar al menos cinco campañas de soja y confirmar que corresponden al contorno actual. Si cambió el contorno, la API acepta un polígono por antecedente. Los otros cultivos se registran, sin atribuirles artificialmente rendimiento de soja.
6. Revisar agua útil del perfil y porcentaje a la siembra. Los valores predeterminados son **supuestos editables**, no mediciones.
7. Guardar y estimar. El análisis continúa en el servidor; la pantalla informa si utiliza el modelo aprendido o la referencia y muestra la fecha/calidad satelital. Los cálculos se conservan en SQLite y pueden exportarse como JSON. En un lote guardado, abrir **Agregar antecedentes y entrenar** para incorporar cosechas y recalcular. Para cambiar la geometría o los supuestos de la campaña actual, crear otro registro.

## Actualizaciones con imágenes y clima

El servidor revisa cada hora la agenda y consulta Sentinel-2 por lote cada seis horas. Una nueva imagen utilizable, o un reprocesamiento del producto, genera un análisis sin esperar siete días. Las nubes pueden impedir observaciones útiles; no se promete una imagen en una fecha fija. El clima se consulta al recalcular y, como mínimo, cuando el último cálculo cumple siete días. El botón **Analizar clima y satélite** permite iniciar un análisis manual.

Los trabajos quedan registrados y se retoman después de un reinicio. Cada cálculo con nuevas fuentes se conserva como un evento, incluso si hay varios el mismo día; una repetición idéntica no duplica el resultado. La pantalla recupera análisis en curso y consulta resultados nuevos cada 30 segundos cuando no se están editando antecedentes. El servidor debe permanecer encendido; crear el repositorio no activa un servicio en la nube. Al terminar el ciclo estimado se cierra el seguimiento automático y no se inventan actualizaciones retrospectivas.

Si falta clima actual, se conserva el cálculo anterior y se informa el error. Si falta satélite, se utiliza la rama climática o la referencia y se explica la limitación. Reconstruir varias campañas puede demorar varios minutos; el clima histórico y los recortes satelitales se guardan en disco.

## Metodología y límites

Ver [modelo aprendido implementado](docs/MODELO_APRENDIDO.md) para entrenamiento, variables, filtros, evaluación y funcionamiento. [docs/MODEL.md](docs/MODEL.md) describe las ecuaciones de la referencia climática.

La [estrategia de desarrollo](docs/ESTRATEGIA_MODELO.md) conserva el diseño regional de largo plazo. La primera versión local ya está implementada; la base regional, el modelo jerárquico y la validación prospectiva siguen pendientes.

- Retiro métrico de 20 m con Shapely y proyección UTM local del hemisferio sur. Es una ayuda de delimitación, no una mensura. La validación territorial usa un rectángulo aproximado de Argentina, no una frontera administrativa: el productor debe verificar la ubicación.
- Clima del centroide del lote, no un promedio espacial ni datos a 20 m. El retiro afecta la superficie de evaluación; no mejora la resolución meteorológica.
- Archivo histórico modelado/reanálisis, últimos días modelados y pronóstico de hasta 14 días de Open-Meteo. Para el resto del ciclo, cinco campañas climáticas pasadas como escenarios; no se presenta un pronóstico estacional como si fuera conocido.
- Referencia: media de cosechas de soja cargadas o rendimiento de referencia ingresado. No se atribuye a maíz/trigo un rendimiento de soja.
- Aprendizaje local: relación entre el rendimiento declarado, un indicador hídrico hasta la fecha de corte y EVI2 cuando hay imágenes compatibles en cinco campañas. NDVI, NDRE y NDMI también se calculan y muestran; no se agregan más predictores con tan pocas etiquetas. La evaluación respeta el orden temporal y compara con la media histórica.
- Sentinel-2 L2A de Earth Search: recortes de bandas reales a 20 m, máscara de nubes/sombras con SCL, mínimo 80% de cobertura válida y 50 píxeles. Se protege el soporte de los píxeles dentro de la franja interior y se aplica la corrección radiométrica una sola vez. El mapa Esri es una referencia visual y no la imagen utilizada por el modelo.
- Balance hídrico y calor heurísticos. Intervalo de escenarios con un margen estructural, **sin cobertura estadística declarada**. No se garantiza que el rango se estreche con el tiempo.
- No incorpora cultivar, fotoperíodo, grupo de madurez, radiación, nutrientes, riego, plagas, malezas, granizo, heladas ni anegamiento. La etapa es una aproximación por calendario.

## Datos, privacidad y servicios

`data/agrosoy.sqlite` almacena lotes, resultados, consultas y trabajos. `data/weather/` conserva clima y respuestas originales; `data/satellite/` guarda estadísticas por escena/contorno; `data/models/` conserva modelos y etiquetas en JSON. Toda la carpeta se excluye de Git. Hacer copias con el servidor detenido o mediante la API de backup de SQLite. La migración conserva los resultados anteriores.

Se transmite a Open-Meteo el centroide redondeado a cinco decimales y las fechas. Earth Search recibe el polígono interior y fechas; el almacenamiento público Sentinel-2 recibe solicitudes de recortes de sus bandas. No se envían nombres ni rendimientos a estos servicios y no se mezclan productores. Esri/OpenStreetMap reciben solicitudes de teselas para el área visible. Google Fonts sirve las tipografías y puede recibir la IP del visitante. Leaflet está incluido localmente con su licencia.

La API gratuita Open-Meteo es para uso no comercial bajo sus [condiciones](https://open-meteo.com/en/terms). Para uso comercial contratar su servicio y configurar `OPEN_METEO_API_KEY`; el adaptador cambia a los endpoints de clientes. No se contrató ningún servicio pago. Datos meteorológicos atribuidos a [Open-Meteo](https://open-meteo.com/) bajo CC BY 4.0. Los mapas conservan atribución en pantalla.

Variables opcionales:

| Variable | Uso |
| --- | --- |
| `AGROSOY_DATA_DIR` | Carpeta de datos persistentes; por defecto `data/` |
| `AGROSOY_DISABLE_SCHEDULER=1` | Desactiva el planificador para pruebas |
| `AGROSOY_DISABLE_WORKER=1` | Desactiva el ejecutor de trabajos para pruebas |
| `AGROSOY_DISABLE_SATELLITE=1` | Desactiva Sentinel-2 y mantiene la rama climática |
| `AGROSOY_DISABLE_APSIM=1` | Desactiva APSIM Next Generation y usa el respaldo local |
| `APSIM_MODELS_PATH` | Ruta explícita al ejecutable `Models.exe` / `Models` de APSIM Next Generation |
| `APSIM_TEMPLATE_PATH` | Ruta opcional al template `Soybean.apsimx` |
| `OPEN_METEO_API_KEY` | Clave comercial opcional para el puente de pronóstico Open-Meteo |

No guardar claves en el repositorio.

## Verificación

```bash
python -m pytest -q
```

Pruebas de geometría, pérdidas de cosecha, clima faltante, aprendizaje con etiquetas sintéticas exclusivamente de prueba, separación temporal, radiometría, nubes, trabajos persistentes, migración y eventos satelitales sin esperar una semana. Las pruebas automáticas no consumen las APIs. Las integraciones con fuentes reales se verifican por separado; verificar el software **no demuestra precisión agronómica**.

Documentación de API en `/docs`; salud en `/api/health`. La interfaz usa JavaScript simple y Leaflet 1.9.4, el backend FastAPI, y SQLite como almacenamiento.

## Fuentes técnicas

- [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)
- [Open-Meteo Forecast API](https://open-meteo.com/en/docs)
- [Shapely buffer](https://shapely.readthedocs.io/en/stable/reference/shapely.buffer.html)
- [Earth Search / Sentinel-2](https://github.com/Element84/earth-search)
- [Rasterio: lectura por ventanas](https://rasterio.readthedocs.io/en/stable/topics/windowed-rw.html)
- [Scikit-learn: BayesianRidge](https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.BayesianRidge.html)
- [FAO 56: evapotranspiración de cultivos](https://www.fao.org/4/x0490e/x0490e00.htm), contexto general del método; los coeficientes de esta app no constituyen una calibración FAO/INTA.

## Licencia

Distribuido bajo la licencia [MIT](LICENSE).
