
(()=>{'use strict';
const webapp=window.Telegram?.WebApp;
webapp?.ready();webapp?.expand();webapp?.setHeaderColor?.('#090f1d');webapp?.setBackgroundColor?.('#090f1d');
const $=id=>document.getElementById(id);
const formatter=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2});
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=(n,suf='')=>Number.isFinite(Number(n))?formatter.format(Number(n))+suf:'—';
const signed=n=>Number(n)>0?'+':'';
const direction=v=>Number(v)>0?'Лонг':'Шорт';
const name={absorption:'Поглощение у уровня',breakout:'Принятый пробой',false_breakout:'Ложный пробой',pullback:'Откат по тренду'};
const stateLabel={target:'Цель',stop:'Стоп',protected:'Фиксация',expired:'По времени / истекла',cancelled:'Отмена',active:'Активна',prepared:'Подготовка'};
const initData=webapp?.initData||'';
function gate(message){$('gate').hidden=false;$('gate').textContent=message;}
async function get(path){
 const r=await fetch(path,{headers:{'X-Telegram-Init-Data':initData},cache:'no-store'});
 if(!r.ok)throw Error(r.status===401?'Авторизация не пройдена. Открой приложение из Telegram.':'Сервис временно недоступен ('+r.status+').');
 return r.json();
}
function renderQuotes(rows){
 const html=rows.map(x=>!x.error?'<div class="row"><div><div class="ticker">'+safe(x.ticker)+'</div><div class="small">'+safe(x.name)+'</div></div><div><div class="value">'+num(x.price,' ₽')+'</div><div class="pct '+(x.change_pct>=0?'good':'danger')+'">'+signed(x.change_pct)+num(x.change_pct,'%')+'</div><div class="small">'+(x.trading?'Свежая сделка':'Нет свежих сделок')+' · '+safe(x.as_of?.replace('T',' ').slice(0,16)||'—')+'</div></div></div>':'<div class="row"><strong>'+safe(x.ticker)+'</strong><span class="muted">'+safe(x.error)+'</span></div>').join('');
 $('homequotes').innerHTML=html||'<div class="empty">Котировок пока нет</div>';
 $('marketquotes').innerHTML=html||'<div class="empty">Котировок пока нет</div>';
}
function ideaCard(x){
 const pct=x.status==='target'||x.status==='protected'?'up':x.status==='stop'?'down':'';
 const result=x.status==='target'||x.status==='stop'||x.status==='protected'||x.status==='expired';
 return '<article class="panel list-card"><button type="button" class="signal-open" data-signal-id="'+safe(x.id)+'" aria-label="Открыть подробный разбор сигнала '+safe(x.ticker)+'"><div class="row"><div class="idea-title"><span class="idea-name">'+safe(x.ticker)+'</span><span class="chip">'+direction(x.direction)+'</span></div><span class="chip '+pct+'">'+safe(stateLabel[x.status]||x.status)+'</span></div>'+
 '<div class="small">'+safe(name[x.setup]||x.setup)+' · оценка '+safe(x.confidence)+'/100 · '+new Date(x.created_ts*1000).toLocaleDateString('ru-RU')+'</div>'+
 '<div class="idea-prices"><div><span class="muted">Вход</span><strong>'+num(x.entry)+'</strong></div><div><span class="muted">Стоп</span><strong>'+num(x.stop)+'</strong></div><div><span class="muted">Цель</span><strong>'+num(x.target)+'</strong></div></div>'+
 (result?'<div class="divider"></div><div class="row"><span class="small">Результат моделирования</span><strong class="'+(x.result_r>=0?'good':'danger')+'">'+signed(x.result_r)+num(x.result_r,'R')+'</strong></div>':'')+'</button></article>';
}
function renderDashboard(d){
 const e=d.edge||{};
 $('net').textContent=signed(e.net_r)+num(e.net_r,'R');
 $('net').className='big '+(e.net_r>=0?'good':'danger');
 $('rnet').textContent=signed(e.net_r)+num(e.net_r,'R');
 $('rnet').className=$('net').className;
 $('pf').textContent=e.pf==null?'—':num(e.pf);
 $('cnt').textContent=num(e.count);
 $('rpf').textContent=e.pf==null?'—':num(e.pf);
 $('ravg').textContent=signed(e.average_r)+num(e.average_r,'R');
 $('fcount').textContent=num(e.forward_count)+' сделок';
 $('fstart').textContent=e.forward_start?'Старт: '+new Date(e.forward_start).toLocaleString('ru-RU'):'Старт ещё не зафиксирован. Запусти /edge 180 в боте.';
 $('fnet').textContent=signed(e.forward_net_r)+num(e.forward_net_r,'R');
 $('fpf').textContent=e.forward_pf==null?'—':num(e.forward_pf);
 $('age').textContent='История симуляции';
 const cards=(d.ideas||[]).map(ideaCard);
 $('idealist').innerHTML=cards.join('')||'<div class="empty">Ещё нет доступных торговых идей.</div>';
 $('homeideas').innerHTML=cards.slice(0,3).join('')||'<div class="empty">Идей пока нет.</div>';
}
async function loadQuotes(){try{const d=await get('/api/quotes');renderQuotes(d.quotes||[]);}catch(e){gate(e.message);}}
async function loadDashboard(){try{renderDashboard(await get('/api/dashboard'));}catch(e){gate(e.message);}}
document.querySelectorAll('.tab').forEach(button=>button.addEventListener('click',()=>{
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===button));
 document.querySelectorAll('.screen').forEach(x=>x.classList.toggle('active',x.id===button.dataset.tab));
}));
$('refresh').addEventListener('click',loadQuotes);
if(!initData){gate('Открой Mini App кнопкой внутри Telegram. В обычном браузере личные данные недоступны.');}
else{loadDashboard();loadQuotes();document.addEventListener('visibilitychange',()=>{if(!document.hidden){loadDashboard();loadQuotes();}});}
})();
