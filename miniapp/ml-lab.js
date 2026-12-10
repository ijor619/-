/* Owner-only read-only ML research lab. No broker or trading endpoints. */
(()=>{
"use strict";
const $=id=>document.getElementById(id);
const init=window.Telegram?.WebApp?.initData||"";
let loadedScope="",busy=false;
const escape=x=>String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const number=(n,d=2)=>n==null?"—":new Intl.NumberFormat("ru-RU",{maximumFractionDigits:d}).format(n);
const signed=(n,d=2)=>n==null?"—":(n>0?"+":"")+number(n,d);
const metrics=(m,name)=>'<div><h3>'+escape(name)+'</h3>'+
 '<div class="ml-lab-value '+(m.sum_r>0?"good":m.sum_r<0?"danger":"")+'">'+signed(m.sum_r)+'R</div>'+
 '<div class="small">'+number(m.trades,0)+' сделок · среднее '+signed(m.avg_r,3)+'R</div>'+
 '<div class="small">PF '+number(m.profit_factor)+' · прибыльных '+number(m.win_rate,1)+'%</div>'+
 '<div class="small">Просадка до '+number(m.max_drawdown_r)+'R</div></div>';
function render(data){
 const panel=$("ml-lab-result");
 const labelled=data.labelled??0,days=data.labelled_days??0;
 if(data.status!=="research_only"){
  panel.innerHTML='<strong>Собираем историю для обучения</strong>'+
   '<div class="ml-lab-grid">'+
    '<div><div class="small">Завершённых виртуальных сделок</div><div class="ml-lab-value">'+number(labelled,0)+' / '+number(data.min_labelled,0)+'</div></div>'+
    '<div><div class="small">Торговых дней</div><div class="ml-lab-value">'+number(days,0)+' / '+number(data.min_days,0)+'</div></div>'+
   '</div><div class="small">'+escape(data.message||"Слишком мало данных для обучения.")+'</div>'+
   '<div class="small ml-lab-warn">Отклонённые, открытые и неактивированные сигналы не считаются убыточными. Пока модель не обучена.</div>';
  return;
 }
 const validation=data.validation,held=data.holdout;
 const stress=held.stress["0.05"];
 panel.innerHTML=
  '<div class="small">Ранняя выборка: '+number(data.train,0)+' · промежуточная проверка: '+number(data.validation_count,0)+
  ' · контрольная: '+number(data.holdout_count,0)+'</div>'+
  '<div class="small">Контрольный период с '+escape(data.holdout_from)+' (МСК); исключено поздно закрывшихся исходов: '+number(data.train_labels_excluded_as_future,0)+'</div>'+
  '<div class="divider"></div><strong>Контрольная выборка: исходный результат</strong>'+
  '<div class="ml-lab-pair">'+metrics(held.baseline,"Обычный StockBot")+metrics(held.ml,"StockBot + ML")+'</div>'+
  '<div class="small">ML оставила '+number(held.kept,0)+' из '+number(data.holdout_count,0)+
  ' сделок; пропущено '+number(held.skipped,0)+', включая '+number(held.skipped_winners,0)+' прибыльных.</div>'+
  '<div class="divider"></div><strong>Стресс-тест: ещё 0,05% проскальзывания на сторону</strong>'+
  '<div class="ml-lab-pair">'+metrics(stress.baseline,"Обычный StockBot")+metrics(stress.ml,"StockBot + ML")+'</div>'+
  '<div class="divider"></div><div class="small ml-lab-warn ml-lab-note">'+
  'Это гипотетический результат отбора уже совершённых виртуальных сделок, не гарантированная доходность. '+
  'Модель обучена только на ранних датах. Повторный просмотр контрольной выборки увеличивает риск подгонки. '+
  'Никаких реальных ордеров и автоматического изменения сигналов.</div>';
}
async function load(force=false){
 const panel=$("ml-lab-result");
 if(!panel||!init)return;
 const scope=$("ml-lab-scope").value;
 if(!force&&scope===loadedScope)return;
 if(busy)return;
 busy=true;
 const button=$("ml-lab-refresh");
 button.disabled=true;button.textContent="Проверка…";
 panel.innerHTML='<div class="small">Считаю виртуальные результаты по хронологии…</div>';
 try{
  const response=await fetch("/api/ml-lab?scope="+encodeURIComponent(scope),{
   headers:{"X-Telegram-Init-Data":init},cache:"no-store"});
  if(!response.ok)throw Error(response.status===403?
   "Лаборатория доступна только владельцу с заданным OWNER_ID.":
   "Ошибка загрузки ML ("+response.status+").");
  const data=await response.json();
  render(data);loadedScope=scope;
 }catch(error){panel.innerHTML='<div class="small">'+escape(error.message)+'</div>';}
 finally{busy=false;button.disabled=false;button.textContent="↻ Проверить ML";}
}
$("ml-lab-refresh").addEventListener("click",()=>load(true));
$("ml-lab-scope").addEventListener("change",()=>load(true));
document.querySelector('[data-tab="research"]').addEventListener("click",()=>load());
})();
