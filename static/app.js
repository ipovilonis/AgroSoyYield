'use strict';
const $ = id => document.getElementById(id);
const number = (n, digits=1) => Number(n).toLocaleString('es-AR', {minimumFractionDigits:digits, maximumFractionDigits:digits});
const formattedDate = value => new Date(value+'T12:00:00').toLocaleDateString('es-AR', {day:'2-digit',month:'short',year:'numeric'});
const escapeHtml = text => String(text).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let map, boundaryLayer, innerLayer, draftLayer, points=[], drawing=false, currentGeometry=null, selectedField=null, allFields=[], busy=false;

function notify(message, error=false) { $('notice').textContent=message; $('notice').classList.toggle('error', error); $('notice').hidden=false; }
async function api(url, options={}) {
  const response=await fetch(url, {...options, headers:{'Content-Type':'application/json', ...options.headers}});
  const body=await response.json();
  if(!response.ok) {const detail=body.detail; throw new Error(Array.isArray(detail) ? detail.map(d=>d.msg.replace('Value error, ','')).join(' · ') : detail || 'No se pudo completar la operación.');}
  return body;
}
function setBusy(value) {busy=value; ['save','refresh','new-field','field-select'].forEach(id=>$(id).disabled=value); document.querySelectorAll('#history-form input, #history-form select, #history-form button').forEach(control=>control.disabled=value); $('save').textContent=value?'Analizando campaña…':'Guardar lote y estimar ↗'; $('refresh').textContent=value?'Analizando…':'↻ Analizar clima y satélite';}
function clearLayers(){[boundaryLayer,innerLayer,draftLayer].forEach(layer=>layer && map.removeLayer(layer));boundaryLayer=innerLayer=draftLayer=null;}
function setDrawing(value){drawing=value;$('map').classList.toggle('drawing',value);$('finish').disabled=!value||points.length<3;$('undo').disabled=!value||!points.length;}
function displayGeometry(spatial){
  clearLayers();currentGeometry=spatial.boundary;
  boundaryLayer=L.geoJSON(spatial.boundary,{style:{color:'#e7b564',weight:2,fillColor:'#dfae63',fillOpacity:.12}}).addTo(map);
  innerLayer=L.geoJSON(spatial.interior,{style:{color:'#dcebb3',weight:2,fillColor:'#90b06a',fillOpacity:.35}}).addTo(map);
  map.fitBounds(boundaryLayer.getBounds(),{padding:[35,35],maxZoom:17});
  $('total-area').innerHTML=`${number(spatial.area_ha,2)} <small>ha</small>`;
  $('usable-area').innerHTML=`${number(spatial.usable_ha,2)} <small>ha</small>`;
  $('excluded-area').innerHTML=`${number(spatial.excluded_ha,2)} <small>ha · 20 m</small>`;
  $('map-status').textContent='Lote delimitado';
  $('map-instruction').textContent='El contorno dorado es el alambrado. El área verde es la superficie de evaluación, a 20 metros del borde.';
}
async function validateGeometry(geometry){const spatial=await api('/api/geometry',{method:'POST',body:JSON.stringify(geometry)});displayGeometry(spatial);setDrawing(false);}
function draft(){if(draftLayer)map.removeLayer(draftLayer);draftLayer=L.featureGroup([L.polyline(points,{color:'#ffe6a8',weight:3}),...points.map(p=>L.circleMarker(p,{radius:5,color:'#fff1cf',fillOpacity:1}))]).addTo(map);setDrawing(true);}
function initMap(){
  map=L.map('map',{doubleClickZoom:false}).setView([-33.04,-61.42],13);
  const satellite=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community'});
  const streets=L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'});
  satellite.addTo(map);L.control.layers({'Satélite':satellite,'Calles':streets},null,{position:'topright'}).addTo(map);
  let tileErrorShown=false;satellite.on('tileerror',()=>{if(!tileErrorShown){tileErrorShown=true;notify('No se pudieron cargar algunas imágenes satelitales. Podés cambiar a Calles o importar un GeoJSON.',true);}});
  map.on('click',event=>{if(!drawing||selectedField)return;points.push(event.latlng);draft();});
  $('draw').onclick=()=>{if(selectedField)return;$('clear').click();setDrawing(true);$('map-instruction').textContent='Marcá al menos 3 esquinas sobre el alambrado. Luego elegí «Cerrar polígono».';};
  $('finish').onclick=async()=>{if(points.length<3)return;const ring=points.map(p=>[p.lng,p.lat]);ring.push(ring[0]);try{await validateGeometry({type:'Polygon',coordinates:[ring]});}catch(e){notify(e.message,true);}};
  $('undo').onclick=()=>{points.pop();draft();};
  $('clear').onclick=()=>{if(selectedField)return;clearLayers();points=[];currentGeometry=null;setDrawing(false);$('map-status').textContent='Sin delimitar';$('total-area').textContent='— ha';$('usable-area').textContent='— ha';$('excluded-area').textContent='20 metros';$('map-instruction').textContent='Acercá el mapa y marcá las esquinas sobre el alambrado. La franja interior de 20 m se excluye automáticamente.';};
  $('go-location').onclick=()=>{const lat=Number($('latitude').value),lon=Number($('longitude').value);if(lat < -56||lat > -21||lon < -74||lon > -53||!Number.isFinite(lat+lon)){notify('Ingresá coordenadas de un lugar en Argentina.',true);return;}map.setView([lat,lon],15);};
  $('geojson').onchange=async event=>{const file=event.target.files[0];if(!file)return;try{if(file.size>200000)throw new Error('El GeoJSON supera 200 KB. Importá solo el contorno de un lote.');let geo=JSON.parse(await file.text());if(geo.type==='FeatureCollection'){if(geo.features.length!==1)throw new Error('Importá un archivo con un solo lote.');geo=geo.features[0];}if(geo.type==='Feature')geo=geo.geometry;await validateGeometry(geo);}catch(e){notify(e.message,true);}finally{event.target.value='';}};
}
function addHistory(target='history-rows',entry=null){
  const row=document.createElement('div');row.className='history-row';
  row.innerHTML='<div class="history-row-head"><select aria-label="Cultivo anterior" class="crop"><option value="soja">Soja</option><option value="maiz">Maíz</option><option value="trigo">Trigo</option><option value="girasol">Girasol</option><option value="otro">Otro cultivo</option></select><button class="remove-history" type="button" aria-label="Quitar cultivo">×</button></div><div class="form-row"><label>Siembra anterior<input class="past-sowing" type="date" required></label><label>Cosecha anterior<input class="past-harvest" type="date" required></label></div><label>Rendimiento (t/ha)<input class="past-yield" type="number" min="0" max="25" step="0.01" placeholder="Ej. 3,20" required></label>';
  row.querySelector('button').onclick=()=>row.remove();$(target).appendChild(row);
  if(entry){row.querySelector('.crop').value=entry.crop;row.querySelector('.past-sowing').value=entry.sowing_date;row.querySelector('.past-harvest').value=entry.harvest_date;row.querySelector('.past-yield').value=entry.yield_t_ha;row.originalGeometry=entry.geometry;}
}
function historyPayload(target){return [...$(target).querySelectorAll('.history-row')].map(row=>({crop:row.querySelector('.crop').value,sowing_date:row.querySelector('.past-sowing').value,harvest_date:row.querySelector('.past-harvest').value,yield_t_ha:Number(row.querySelector('.past-yield').value),geometry:row.originalGeometry||null}));}
function getPayload(){return {name:$('name').value,geometry:currentGeometry,sowing_date:$('sowing').value,cycle_days:Number($('cycle').value),cultivar:$('cultivar').value,row_spacing_mm:Number($('row-spacing').value),plant_density:Number($('density').value),baseline_t_ha:Number($('baseline').value),soil_capacity_mm:Number($('capacity').value),initial_water_pct:Number($('water').value),history_same_geometry:$('same-geometry').checked,history:historyPayload('history-rows')};}
async function loadFields(){allFields=await api('/api/fields');$('field-select').innerHTML='<option value="">Mis lotes guardados</option>'+allFields.map(f=>`<option value="${f.id}">${escapeHtml(f.name)}</option>`).join('');if(selectedField)$('field-select').value=selectedField.id;}
function newField(){selectedField=null;$('field-select').value='';$('field-form').reset();$('history-rows').replaceChildren();$('field-form').hidden=false;$('saved-info').hidden=true;$('results').hidden=true;$('welcome').hidden=false;$('notice').hidden=true;['draw','clear','geojson'].forEach(id=>$(id).disabled=false);$('geojson').parentElement.hidden=false;$('clear').click();$('new-field').classList.add('active');}
function showField(field){
  selectedField=field;displayGeometry(field.spatial);setDrawing(false);['draw','clear','geojson'].forEach(id=>$(id).disabled=true);$('geojson').parentElement.hidden=true;$('new-field').classList.remove('active');
  $('field-form').hidden=true;$('saved-info').hidden=false;
  const cultivarText=field.cultivar?field.cultivar.replace('Generic_MG','GM '):'GM IV';
  $('saved-info').innerHTML=`<h3>${escapeHtml(field.name)}</h3><dl><dt>Fecha de siembra</dt><dd>${formattedDate(field.sowing_date)}</dd><dt>Duración de referencia</dt><dd>${field.cycle_days} días</dd><dt>Cultivar y manejo</dt><dd>${escapeHtml(cultivarText)} · ${field.plant_density||35} pl/m² · ${field.row_spacing_mm||520} mm</dd><dt>Antecedentes registrados</dt><dd>${field.history.length} cultivos · ${field.history.filter(h=>h.crop==='soja').length} de soja</dd><dt>Supuestos de suelo</dt><dd>${field.soil_capacity_mm} mm de capacidad útil · ${field.initial_water_pct}% a la siembra</dd></dl><details class="history-editor"><summary>Agregar antecedentes y entrenar</summary><form id="history-form"><p class="help">Al menos 5 campañas de soja utilizables. Confirmá que representan este contorno; si cambió, hace falta el polígono histórico.</p><div id="saved-history-rows"></div><button id="add-saved-history" class="text-button" type="button">＋ Agregar cultivo</button><label class="checkbox-label"><input id="saved-same-geometry" type="checkbox" ${field.history_same_geometry?'checked':''}>Los antecedentes corresponden al mismo contorno.</label><button class="primary full" type="submit">Guardar antecedentes y analizar ↗</button></form></details>`;
  field.history.forEach(h=>addHistory('saved-history-rows',h));$('add-saved-history').onclick=()=>addHistory('saved-history-rows');
  $('history-form').onsubmit=async event=>{event.preventDefault();if(busy)return;try{const stored=await api(`/api/fields/${field.id}/history`,{method:'PUT',body:JSON.stringify({history:historyPayload('saved-history-rows'),history_same_geometry:$('saved-same-geometry').checked})});showField(stored);await updateCurrent();}catch(e){notify(e.message,true);}};
  $('results').hidden=false;$('welcome').hidden=true;$('export').href=`/api/fields/${field.id}/export`;
  $('prediction-content').hidden=!field.latest;$('empty-result').hidden=!!field.latest;
  $('empty-result').textContent=field.error||'El lote está guardado. Elegí «Analizar clima y satélite» para calcular su primera estimación.';
  if(field.error)notify(field.error+' Los datos del lote están guardados.',true);
  if(!busy&&['queued','running'].includes(field.analysis_job?.status))trackJob(field.analysis_job,field.id);
  if(!field.latest)return;
  const p=field.latest;$('campaign-label').textContent=`CAMPAÑA ${p.campaign} · ${field.name.toUpperCase()}`;
  const isApsim=p.prediction_mode==='apsim_nasa_power';
  const mode=isApsim?'APSIM Next Generation + NASA POWER API':(p.prediction_mode==='learned_satellite'?'Modelo aprendido: clima + Sentinel-2':(p.prediction_mode==='learned_weather'?'Modelo aprendido: clima':'Referencia experimental'));
  const validation=p.validation?.count?` Evaluación temporal: ${p.validation.count} campañas reservadas; MAE ${number(p.validation.mae_t_ha,2)} t/ha frente a ${number(p.validation.baseline_mae_t_ha,2)} t/ha de la media histórica.`:'';
  const trainingNote=!isApsim&&p.training?`<br>Campañas utilizadas: ${p.training.used_seasons} · Requeridas: ${p.training.required_seasons}.`:'';
  $('model-summary').classList.toggle('apsim-active',isApsim);
  $('model-summary').innerHTML=`<strong>${escapeHtml(mode)}</strong>${escapeHtml(p.model_status||p.warning)}${escapeHtml(validation)}${trainingNote}`;
  renderApsim(p);
  renderSatellite(p,field.satellite_check);
  $('yield').textContent=number(p.yield_t_ha,2);$('yield-range').textContent=`Rango entre escenarios: ${number(p.low_t_ha,2)}–${number(p.high_t_ha,2)} t/ha`;
  $('yield-source-note').textContent=isApsim?'Área interior · Simulación biofísica APSIM':'Área interior · modelo experimental';
  $('rain-source-note').textContent=isApsim?'NASA POWER API + puente de pronóstico':'Clima modelado; no es un pluviómetro del lote';
  $('production').textContent=number(p.production_t)+' t';$('production-area').textContent=`Sobre ${number(field.spatial.usable_ha,2)} ha interiores`;
  $('rain').textContent=p.past_days?number(p.rain_mm)+' mm':'—';$('progress').textContent=`${p.elapsed_days} / ${p.cycle_days} días`;$('stage').textContent=p.stage;$('progress-bar').style.width=Math.min(100,100*p.elapsed_days/p.cycle_days)+'%';
  const nasaDate=p.nasa_power_through?formattedDate(p.nasa_power_through):(p.historical_through?formattedDate(p.historical_through):'antes de la siembra');
  const fcNote=p.forecast_through?` · Pronóstico hasta ${formattedDate(p.forecast_through)}`:'';
  $('updated').textContent=`${isApsim?'NASA POWER':'Clima'} hasta ${nasaDate}${fcNote} · Cálculo: ${p.calculated_at?new Date(p.calculated_at).toLocaleString('es-AR'):formattedDate(p.as_of)}`;
  $('next-update').textContent=p.next_update?'Actualización diaria con NASA POWER + revisión satelital cada 6 h':'Ciclo estimado finalizado · seguimiento automático cerrado';
  $('model-warning').textContent=p.warning;$('model-details').textContent=`Referencia: ${number(p.baseline_t_ha,2)} t/ha (${p.baseline_source}). Campañas climáticas usadas: ${p.analog_years.join(', ')}. Versión: ${p.model_version}.`;
  $('snapshot-rows').innerHTML=[...field.predictions].reverse().map(p=>`<tr><td>${p.calculated_at?new Date(p.calculated_at).toLocaleString('es-AR'):formattedDate(p.as_of)}<br><small>${escapeHtml(p.update_cause||'anterior')}</small></td><td><strong>${number(p.yield_t_ha,2)} t/ha</strong></td><td>${number(p.low_t_ha,2)}–${number(p.high_t_ha,2)} t/ha</td><td>${escapeHtml(p.stage)}</td></tr>`).join('');
  renderChart(field.predictions);
  if(p.next_update&&p.next_update<new Date().toLocaleDateString('en-CA',{timeZone:'America/Argentina/Buenos_Aires'}))notify('La estimación está pendiente de actualización. El servidor recupera los cálculos vencidos al iniciarse.',true);
}
function renderApsim(prediction){
  const panel=$('apsim-panel');
  if(!prediction.apsim){panel.hidden=true;return;}
  const a=prediction.apsim;
  const scenarios=(a.scenarios||[]).map(s=>`<div class="scenario-chip"><span>Campaña ${s.year}</span><strong>${number(s.yield_t_ha,2)} t/ha</strong><small>${s.harvest_date?formattedDate(s.harvest_date):'—'}</small></div>`).join('');
  panel.hidden=false;
  panel.innerHTML=`<h3>APSIM Next Generation · Estado biofísico en tiempo real</h3><div class="apsim-values"><div><span>Fenología actual</span><strong>${escapeHtml(prediction.stage)}</strong></div><div><span>LAI simulado</span><strong>${number(a.lai,2)}</strong></div><div><span>Biomasa actual</span><strong>${number(a.biomass_t_ha,2)} t/ha</strong></div><div><span>Radiación acum.</span><strong>${prediction.past_days?number(prediction.radn_mj_m2,0)+' MJ/m²':'—'}</strong></div><div><span>Cosecha simulada</span><strong>${a.simulated_harvest_date?formattedDate(a.simulated_harvest_date):'—'}</strong></div><div><span>Cultivar</span><strong>${escapeHtml(a.cultivar_label||a.cultivar)}</strong></div></div>${scenarios?`<p class="scenario-label">Escenarios climáticos análogos de NASA POWER (${a.plant_density} pl/m² · ${a.row_spacing_mm} mm):</p><div class="scenario-grid">${scenarios}</div>`:''}`;
}
function renderSatellite(prediction,check){
  const report=check?.checked_at&&prediction.calculated_at&&check.checked_at>prediction.calculated_at?check:prediction.satellite;
  if(!report){$('satellite-panel').innerHTML='<h3>Sentinel-2</h3><p>Este cálculo es anterior a la integración satelital. Elegí analizar para consultar imágenes.</p>';return;}
  const observations=report.observations||[];const latest=report.latest||observations.at(-1);
  const values=latest?`<div class="satellite-values">${[['NDVI',latest.ndvi],['EVI2',latest.evi2],['NDRE',latest.ndre],['NDMI',latest.ndmi]].map(([name,value])=>`<div><span>${name}</span><strong>${number(value,3)}</strong></div>`).join('')}<div><span>Cobertura válida</span><strong>${number(latest.coverage*100,0)}%</strong></div></div>`:'';
  const age=latest?Math.floor((Date.now()-new Date(latest.date+'T12:00:00').getTime())/86400000):null;
  const message=latest?`Imagen útil: ${formattedDate(latest.date)} · ${latest.valid_pixels} píxeles de 20 m.${age>14?' La observación es antigua; el ajuste satelital requiere una imagen reciente.':''}`:(report.error||'No hay una imagen con cobertura suficiente en los últimos 30 días.');
  $('satellite-panel').innerHTML=`<h3>Observación del cultivo · Sentinel-2</h3><p>${escapeHtml(message)}</p>${values}<p>Las señales describen el dosel del interior del lote. El rendimiento aprende la relación con cosechas reales; los índices solos no equivalen a toneladas por hectárea.</p>${report.rejected?.length?`<details><summary>${report.rejected.length} imágenes descartadas o pendientes</summary>${report.rejected.map(o=>`<p>${formattedDate(o.date)}: ${escapeHtml(o.reason)}</p>`).join('')}</details>`:''}`;
}
function renderChart(predictions){
  const width=900,height=190,pad=35,max=Math.max(...predictions.map(p=>p.high_t_ha))*1.15||1;
  const x=i=>predictions.length===1?width/2:pad+(width-2*pad)*i/(predictions.length-1);const y=v=>height-pad-v/max*(height-2*pad);
  const line=predictions.map((p,i)=>`${x(i)},${y(p.yield_t_ha)}`).join(' ');
  const band=[...predictions.map((p,i)=>`${x(i)},${y(p.high_t_ha)}`),...predictions.map((p,i)=>`${x(i)},${y(p.low_t_ha)}`).reverse()].join(' ');
  const grid=[0,1,2,3].map(i=>{const v=max*i/3;return `<line x1="${pad}" y1="${y(v)}" x2="${width-pad}" y2="${y(v)}" stroke="#e7ebdf"/><text x="0" y="${y(v)+4}" fill="#79856e" font-size="10">${number(v,1)}</text>`;}).join('');
  $('chart').innerHTML=`<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Rendimiento estimado y rango orientativo, en toneladas por hectárea">${grid}<polygon points="${band}" fill="#e1ebcc"/><polyline points="${line}" fill="none" stroke="#315b40" stroke-width="2.5"/>${predictions.map((p,i)=>`<line x1="${x(i)}" x2="${x(i)}" y1="${y(p.low_t_ha)}" y2="${y(p.high_t_ha)}" stroke="#b0c28c" stroke-width="3"/><circle cx="${x(i)}" cy="${y(p.yield_t_ha)}" r="5" fill="#315b40"><title>${formattedDate(p.as_of)}: ${number(p.yield_t_ha,2)} t/ha</title></circle>`).join('')}<text x="${pad}" y="${height-4}" font-size="10" fill="#79856e">${formattedDate(predictions[0].as_of)}</text><text x="${width-pad}" y="${height-4}" text-anchor="end" font-size="10" fill="#79856e">${predictions.length===1?'Primera estimación':formattedDate(predictions.at(-1).as_of)}</text></svg>`;
}
async function trackJob(job,fieldId){
  setBusy(true);notify('Reconstruyendo clima y consultando Sentinel-2. El primer análisis puede demorar varios minutos y continúa en el servidor.');
  try{while(['queued','running'].includes(job.status)){await new Promise(resolve=>setTimeout(resolve,2500));job=await api(`/api/jobs/${job.id}`);}if(job.status==='failed')throw new Error(job.error);await loadFields();showField(allFields.find(f=>f.id===fieldId));notify('Análisis terminado. Se guardaron la estimación y sus fuentes. El resultado indica si hubo antecedentes suficientes para aprender.');}
  catch(e){notify(e.message,true);try{await loadFields();const stored=allFields.find(f=>f.id===fieldId);if(stored)showField(stored);}catch{notify('Se perdió la conexión con el servidor. El último resultado visible se conserva; reintentá más tarde.',true);}}
  finally{setBusy(false);}
}
async function updateCurrent(){
  if(busy||!selectedField)return;setBusy(true);
  try{const job=await api(`/api/fields/${selectedField.id}/analyze`,{method:'POST'});await trackJob(job,selectedField.id);}
  catch(e){notify(e.message,true);setBusy(false);}
}
$('add-history').onclick=()=>addHistory();$('new-field').onclick=newField;$('refresh').onclick=updateCurrent;
$('field-select').onchange=event=>{if(!event.target.value){newField();return;}$('notice').hidden=true;showField(allFields.find(f=>f.id===event.target.value));};
$('field-form').onsubmit=async event=>{
  event.preventDefault();if(busy)return;if(!currentGeometry){notify('Primero delimitá el alambrado del lote o importá su GeoJSON.',true);return;}
  setBusy(true);
  try{const field=await api('/api/fields',{method:'POST',body:JSON.stringify(getPayload())});showField(field);await loadFields();setBusy(false);await updateCurrent();$('results').scrollIntoView({behavior:'smooth',block:'start'});}
  catch(e){notify(e.message,true);setBusy(false);}
};
async function loadHealth(){
  try{
    const h=await api('/api/health');
    const pill=$('engine-pill');
    const tag=$('welcome-tag');
    if(h.apsim?.available){
      const label=`● APSIM ${h.apsim.version||'NG'} · NASA POWER activo`;
      if(pill)pill.textContent=label;
      if(tag)tag.textContent=`APSIM ${h.apsim.version||'NG'} + NASA POWER`;
    }else{
      if(pill)pill.textContent='● NASA POWER · modo respaldo';
      if(tag)tag.textContent='MODO RESPALDO EXPERIMENTAL';
    }
  }catch{/* Ignore transient health check failures. */}
}
try{initMap();loadHealth();loadFields().catch(e=>notify('No se pudieron recuperar los lotes: '+e.message,true));}catch(e){notify('No se pudo iniciar el mapa. Revisá que las dependencias estén instaladas.',true);}
// Show server-side satellite updates without interrupting an open history editor.
setInterval(async()=>{
  if(busy||document.hidden||!selectedField||document.querySelector('.history-editor[open]'))return;
  const before=JSON.stringify([selectedField.latest?.calculated_at,selectedField.satellite_check?.checked_at,selectedField.analysis_job]);
  try{await loadFields();const stored=allFields.find(f=>f.id===selectedField.id);const after=JSON.stringify([stored.latest?.calculated_at,stored.satellite_check?.checked_at,stored.analysis_job]);if(before!==after)showField(stored);}catch{/* Keep the last visible result during connection failures. */}
},30000);
