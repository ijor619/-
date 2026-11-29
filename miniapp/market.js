/* Entire live StockBot screener universe; read-only, browser filters only. */
(()=>{
"use strict";
const $=id=>document.getElementById(id);
const init=window.Telegram?.WebApp?.initData||"";
let market=[], latest=null, generation=0;
const escape=x=>String(x??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const number=(x,precision=2)=>x==null?"—":new Intl.NumberFormat("ru-RU",{minimumFractionDigits:0,maximumFractionDigits:precision}).format(Number(x));
const stamp=x=>x?new Date(x).toLocaleString("ru-RU",{timeZone:"Europe/Moscow",day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"})+" МСК":"—";
const money=x=>x==null?"—":x>=1e9?number(x/1e9,1)+" млрд ₽":x>=1e6?number(x/1e6,0)+" млн ₽":number(x,0)+" ₽";
const sortValue=r=>r.change_pct;
function sortRows(rows,sort){
 const a=rows.slice();
 a.sort((x,y)=>{
  if(sort==="ticker")return x.ticker.localeCompare(y.ticker);
  if(sort==="turnover")return (y.turnover_rub??-1)-(x.turnover_rub??-1)||x.ticker.localeCompare(y.ticker);
  const xMissing=sortValue(x)==null,yMissing=sortValue(y)==null;
  if(xMissing!==yMissing)return xMissing?1:-1;
  if(xMissing)return x.ticker.localeCompare(y.ticker);
  return (sort==="change_asc"?x.change_pct-y.change_pct:y.change_pct-x.change_pct)||x.ticker.localeCompare(y.ticker);
 });
 return a;
}
function render(){
 if(!latest)return;
 const q=$("market-search").value.trim().toLocaleLowerCase("ru-RU");
 const sector=$("market-sector").value;
 const sort=$("market-sort").value;
 const shown=sortRows(market.filter(x=>
  (sector==="all"||x.sector===sector)&&
  (!q||x.ticker.toLocaleLowerCase("ru-RU").includes(q)||x.name.toLocaleLowerCase("ru-RU").includes(q))
 ),sort);
 $("market-count").textContent=shown.length+" из "+latest.total+" бумаг · изменение доступно у "+latest.with_change;
 $("market-asof").textContent="Цена на "+stamp(latest.updated_at);
 $("market-all").innerHTML=shown.length?shown.map(x=>{
  const pct=x.change_pct;
  const move=pct==null?'<span class="market-move muted">Изменение недоступно</span>':
   '<div class="market-move '+(pct>=0?"good":"danger")+'">'+(pct>0?"+":"")+number(pct,2)+"%</div>";
  const source=x.price_at?"Последняя сделка: "+stamp(x.price_at):"Нет цены";
  return '<div class="market-item"><div><div class="ticker">'+escape(x.ticker)+'</div>'+
   '<div class="small">'+escape(x.name)+'</div>'+
   '<div class="small">'+escape(x.sector||"Без сектора")+' · оборот '+escape(money(x.turnover_rub))+'</div></div>'+
   '<div class="market-right"><strong>'+escape(number(x.price,x.decimals??2))+(x.price!=null?" ₽":"")+'</strong>'+move+
   '<div class="small">'+escape(source)+'</div></div></div>';
 }).join(""):'<div class="market-empty">Поиск не нашёл бумаг. Измени фильтры.</div>';
}
function setSectors(){
 const select=$("market-sector"),previous=select.value;
 const values=[...new Set(market.map(x=>x.sector).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"ru"));
 select.innerHTML='<option value="all">Все секторы</option>'+values.map(v=>'<option value="'+escape(v)+'">'+escape(v)+'</option>').join("");
 if(values.includes(previous))select.value=previous;
}
async function load(){
 if(!init){$("market-status").textContent="Открой Mini App из Telegram.";return;}
 const id=++generation,btn=$("market-refresh");
 btn.disabled=true;btn.textContent="Загрузка…";
 try{
  const windowKey=$("market-window").value;
  const resp=await fetch("/api/market?window="+encodeURIComponent(windowKey),{
   headers:{"X-Telegram-Init-Data":init},cache:"no-store"});
  if(!resp.ok)throw Error(resp.status===401?"Сессия Telegram устарела. Переоткрой приложение.":"Рынок временно недоступен ("+resp.status+")");
  const data=await resp.json();
  if(id!==generation)return;
  market=data.rows||[];latest=data;setSectors();
  const status=data.state==="ready"?
   "Скринер StockBot: "+data.total+" бумаг с оборотом от "+money(data.minimum_turnover_rub)+" за торговый день. Не весь листинг MOEX.":
   (data.message||"Скринер пока не готов");
  $("market-status").innerHTML='<div class="small">'+escape(status)+'</div>'+
   (data.state==="ready"?'<div class="small market-stale">После перезапуска история 15м–4ч накапливается заново; выходные не обновляют цены.</div>':"");
  render();
 }catch(e){if(id===generation)$("market-status").textContent=e.message;}
 finally{if(id===generation){btn.disabled=false;btn.textContent="↻ Обновить";}}
}
$("market-window").addEventListener("change",load);
$("market-sort").addEventListener("change",render);
$("market-sector").addEventListener("change",render);
$("market-search").addEventListener("input",render);
$("market-refresh").addEventListener("click",load);
document.querySelector('[data-tab="market"]').addEventListener("click",load);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&$("market").classList.contains("active"))load();});
})();