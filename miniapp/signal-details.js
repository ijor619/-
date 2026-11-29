/* Read-only signal details; all fields come from the user's saved idea journal. */
(()=>{
"use strict";
const $=id=>document.getElementById(id);
const init=window.Telegram?.WebApp?.initData||"";
const safe=x=>String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money=x=>x==null?"—":new Intl.NumberFormat("ru-RU",{maximumFractionDigits:4}).format(Number(x));
const stamp=x=>x?new Date(Number(x)*1000).toLocaleString("ru-RU",{timeZone:"Europe/Moscow"} )+" МСК":"—";
const side=x=>x>0?"Лонг":"Шорт";
const fmt=(name,v,suffix="")=>'<div><div class="small">'+safe(name)+'</div><strong>'+safe(money(v))+safe(suffix)+'</strong></div>';
const mapSetup={absorption:"Поглощение у уровня",breakout:"Принятый пробой",false_breakout:"Ложный пробой",pullback:"Откат по тренду"};
const stat={prepared:"Подготовка",active:"Активна",target:"Цель",stop:"Стоп",protected:"Фиксация",expired:"По времени / не активирована",cancelled:"Отмена"};
function render(x){
 const list=(items,label,empty)=>'<div class="divider"></div><strong>'+safe(label)+'</strong>'+
 (items.length?'<ul class="signal-list">'+items.map(t=>'<li>'+safe(t)+'</li>').join("")+"</ul>":'<div class="small">'+empty+'</div>');
 const triggered=!!x.trigger_ts;
 const completed=!!x.closed_ts;
 return '<div class="row"><h2>Разбор '+safe(x.ticker)+' · '+side(x.direction)+'</h2><button class="action" id="detail-close" type="button">Закрыть</button></div>'+
 '<div class="small">'+safe(mapSetup[x.setup]||x.setup)+' · оценка '+safe(x.confidence)+'/100 · '+safe(stat[x.status]||x.status)+'</div>'+
 '<div class="small">Создан: '+stamp(x.created_ts)+'</div>'+
 '<div class="signal-info">'+fmt("План входа",x.trigger," ₽")+fmt("Стоп",x.stop," ₽")+fmt("Цель №1",x.target1," ₽")+fmt("Цель №2",x.target2," ₽")+
 fmt("Нижняя граница входа",x.entry_lo," ₽")+fmt("Верхняя граница входа",x.entry_hi," ₽")+
 fmt("Уровень: "+(x.level_name||"не указан"),x.level," ₽")+fmt("Оценка таймфреймов",x.timeframe_score)+
 '</div>'+
 list(x.reasons||[],"Почему появился сигнал","Причины не сохранились в журнале")+
 list(x.cautions||[],"Предупреждения","Предупреждений в журнале нет")+
 '<div class="divider"></div><strong>Рыночный контекст</strong><div class="signal-info">'+
 '<div><div class="small">Режим рынка</div><strong>'+safe(x.market_regime||"Не записан")+'</strong></div>'+
 fmt("Спред",x.spread_pct,"%")+fmt("Ликвидность ₽/мин",x.liquidity_rub_min)+fmt("Срок удержания",x.hold_minutes," мин")+'</div>'+
 '<div class="divider"></div><strong>Что случилось потом</strong>'+
 '<div class="small">Вход: '+(triggered?stamp(x.trigger_ts):"Не активировался")+' · закрытие: '+(completed?stamp(x.closed_ts):"Не записано")+'</div>'+
 '<div class="signal-info">'+fmt("Факт. модельный вход",triggered?x.entry_price:null," ₽")+
 fmt("Выход модели",completed?x.exit_price:null," ₽")+
 fmt("Результат модели",triggered?x.realized_r:null,"R")+
 fmt("Комиссии модели",triggered?x.commission_r:null,"R")+'</div>'+
 '<div class="small">Причина завершения: '+safe(x.close_reason||"Не записана")+'</div>'+
 '<div class="notice" style="margin-top:16px">Это историческая симуляция, не подтверждение сделки у брокера. Причины взяты из сохранённого журнала StockBot.</div>';
}
async function show(id){
 const panel=$("signal-detail");
 if(!panel||!init)return;
 panel.hidden=false;panel.innerHTML='<div class="small">Загружаю причины сигнала…</div>';
 panel.scrollIntoView({behavior:"smooth",block:"start"});
 try{
  const response=await fetch("/api/signals/"+encodeURIComponent(id),{headers:{"X-Telegram-Init-Data":init},cache:"no-store"});
  if(!response.ok)throw Error(response.status===404?"Сигнал недоступен":"Не удалось загрузить разбор");
  panel.innerHTML=render(await response.json());
  $("detail-close").addEventListener("click",()=>{panel.hidden=true;panel.innerHTML="";});
 }catch(err){panel.textContent=err.message;}
}
for(const parent of ["idealist","homeideas"]){
 $(parent).addEventListener("click",event=>{
  const button=event.target.closest("[data-signal-id]");
  if(!button)return;
  // The detail panel belongs to Signals tab.
  if(parent==="homeideas")document.querySelector('[data-tab="signals"]').click();
  show(button.dataset.signalId);
 });
}
})();