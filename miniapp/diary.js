/* StockBot diary; personal recordkeeping only, no broker orders. */
(()=>{"use strict";
const $=id=>document.getElementById(id);
const init=window.Telegram?.WebApp?.initData||"";
let trades=[], selected=null;
const money=x=>new Intl.NumberFormat("ru-RU",{maximumFractionDigits:2}).format(Number(x)||0);
const esc=x=>String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const sign=x=>Number(x)>0?"+":"";
const date=x=>x?new Date(Number(x)*1000).toLocaleString("ru-RU"):"—";
const statusName={draft:"Черновик",open:"Открыта",closed:"Закрыта"};
const modeName={paper:"Виртуальная",manual_real:"Ручная реальная"};
async function api(path,method="GET",body){
 if(!init)throw Error("Открой терминал через Telegram.");
 const response=await fetch(path,{method,headers:{"X-Telegram-Init-Data":init,...(body===undefined?{}:{"Content-Type":"application/json"})},body:body===undefined?undefined:JSON.stringify(body),cache:"no-store"});
 if(!response.ok){const msg=await response.text();throw Error(response.status===401?"Авторизация устарела, открой Mini App заново.":msg||"Ошибка сервера "+response.status);}
 return response.json();
}
function flash(s){$("gate").hidden=false;$("gate").textContent=s;}
function render(){
 const filter=$("diary-filter").value;
 const listed=trades.filter(x=>filter==="all"||x.mode===filter||x.status===filter);
 $("diary-list").innerHTML=listed.length?listed.map(x=>{
  const result=x.pnl?'<span class="'+(x.pnl.net_rub>=0?"good":"danger")+'">'+sign(x.pnl.net_rub)+money(x.pnl.net_rub)+' ₽</span>':'<span class="muted">—</span>';
  return '<div class="panel list-card diary-entry"><div class="row"><div><strong>'+esc(x.ticker)+' · '+(x.direction>0?"Лонг":"Шорт")+'</strong><div class="small">'+esc(modeName[x.mode])+' · '+esc(statusName[x.status])+'</div></div><div style="text-align:right">'+result+'<div class="small">'+(x.pnl&&x.pnl.r!=null?sign(x.pnl.r)+money(x.pnl.r)+"R":"")+'</div></div></div>'+
  (x.source_idea_id?'<div class="small">↳ Сигнал StockBot · план '+money(x.plan_entry)+' ₽</div>':'')+
  '<div class="row" style="margin-top:11px"><span class="small">Обновлено: '+date(x.updated_ts)+'</span><button type="button" class="action" data-edit="'+Number(x.id)+'">Редактировать</button></div></div>';
 }).join(""):'<div class="empty">Сделок пока нет. Создай запись или подтяни сигналы «Взял».</div>';
 document.querySelectorAll("[data-edit]").forEach(b=>b.addEventListener("click",()=>edit(Number(b.dataset.edit))));
}
function renderSummary(data){
 const s=data.summary||{};
 for(const item of [["paper","paper"],["manual_real","real"]]){
  const m=s[item[0]]||{net_rub:0,closed:0};const n=$(item[1]+"-result");
  n.textContent=sign(m.net_rub)+money(m.net_rub)+" ₽";n.className="metric "+(m.net_rub>=0?"good":"danger");
  $(item[1]+"-count").textContent=m.closed+" закрытых";
 }
 const days=(data.calendar||[]).filter(x=>x.mode==="paper");
 const today=new Date(),year=today.getFullYear(),month=today.getMonth();
 const labels=["Пн","Вт","Ср","Чт","Пт","Сб","Вс"];
 let cells=labels.map(x=>'<div class="calendar-caption">'+x+"</div>").join("");
 const start=(new Date(year,month,1).getDay()+6)%7;
 if(start)cells+='<div class="calendar-day" style="grid-column:span '+start+';visibility:hidden"></div>';
 const daycount=new Date(year,month+1,0).getDate();
 for(let d=1;d<=daycount;d++){
  const iso=year+"-"+String(month+1).padStart(2,"0")+"-"+String(d).padStart(2,"0");
  const results=days.filter(x=>x.date===iso),net=results.reduce((a,x)=>a+x.net_rub,0);
  cells+='<div class="calendar-day '+(results.length?(net>=0?"positive":"negative"):"")+'">'+d+
   (results.length?'<div>'+sign(net)+money(net)+'</div>':"")+"</div>";
 }
 $("diary-calendar").innerHTML='<div class="small">'+today.toLocaleDateString("ru-RU",{month:"long",year:"numeric"})+' · виртуальные закрытия, ₽</div><div class="calendar-days" style="margin-top:10px">'+cells+"</div>";
}
async function reload(){
 try{const data=await api("/api/diary");trades=data.trades||[];renderSummary(data);render();}
 catch(e){flash(e.message);}
}
function field(name){return $("trade-form").elements.namedItem(name);}
const timeFields=["entry_ts","exit_ts"];
function fillTime(key,parts){
 field(key+"_date").value=parts?.date||"";
 field(key+"_hour").value=parts?.hour||"";
 field(key+"_minute").value=parts?.minute||"";
}
function getTime(key){
 return window.StockBotTime.fromMskParts(
  field(key+"_date").value,field(key+"_hour").value,field(key+"_minute").value);
}
function edit(id){
 selected=id?trades.find(x=>x.id===id):null;
 $("trade-form").reset();
 $("editor-title").textContent=selected?"Редактирование · "+selected.ticker:"Новая сделка";
 const values=selected||{ticker:"",direction:1,mode:"paper",status:"draft",quantity:0,entry_price:0,exit_price:0,stop_price:0,target_price:0,fee_override_rub:null,notes:""};
 for(const [key,v] of Object.entries(values)){
  if(timeFields.includes(key)){fillTime(key,window.StockBotTime.toMskParts(v));continue;}
  const input=field(key);if(!input)continue;
  input.value=v==null?"":v;
 }
 for(const key of timeFields){if(!selected)fillTime(key,null);}
 $("editor-error").hidden=true;
 $("show-trade-history").hidden=!selected;
 $("trade-history").textContent="";
 $("trade-form").hidden=false;
 $("trade-form").scrollIntoView({behavior:"smooth",block:"start"});
}
function savePayload(){
 const names=["ticker","direction","mode","status","quantity","entry_price","exit_price","stop_price","target_price","fee_override_rub","entry_ts","exit_ts","notes"];
 const payload={};
 for(const n of names){
  if(timeFields.includes(n)){payload[n]=getTime(n);continue;}
  const v=field(n).value;
  if(n==="quantity"||n==="direction")payload[n]=Number(v);
  else if(["entry_price","exit_price","stop_price","target_price"].includes(n))payload[n]=Number(v||0);
  else if(n==="fee_override_rub")payload[n]=v===""?null:Number(v);
  else payload[n]=v;
 }
 return payload;
}
document.querySelectorAll("[data-time]").forEach(button=>button.addEventListener("click",()=>{
 const key=button.dataset.time;
 try{
  if(button.dataset.clear){fillTime(key,null);return;}
  if(button.dataset.now){fillTime(key,window.StockBotTime.toMskParts(Math.floor(Date.now()/1000)));return;}
  const values=window.StockBotTime.shiftMinutes(field(key+"_date").value,
   field(key+"_hour").value,field(key+"_minute").value,Number(button.dataset.shift));
  fillTime(key,values);
 }catch(e){$("editor-error").hidden=false;$("editor-error").textContent=e.message;}
}));
$("new-trade").addEventListener("click",()=>edit(null));
$("editor-close").addEventListener("click",()=>{$("trade-form").hidden=true;});
$("reload-trades").addEventListener("click",reload);
$("diary-filter").addEventListener("change",render);
$("sync-trades").addEventListener("click",async()=>{
 try{const data=await api("/api/diary/sync","POST",{});await reload();flash("Синхронизация: добавлено "+data.imported+" черновиков по кнопке «Взял».");}
 catch(e){flash(e.message);}
});
$("trade-form").addEventListener("submit",async e=>{
 e.preventDefault();
 const b=$("save-trade");b.disabled=true;b.textContent="Сохраняю…";
 try{
  const payload=savePayload();
  const result=selected?await api("/api/diary/"+selected.id,"PATCH",{...payload,revision:selected.revision}):await api("/api/diary","POST",payload);
  $("trade-form").hidden=true;await reload();flash("Сделка "+result.ticker+" сохранена в дневнике.");
 }catch(err){$("editor-error").hidden=false;$("editor-error").textContent=err.message;}
 finally{b.disabled=false;b.textContent="Сохранить сделку";}
});
$("show-trade-history").addEventListener("click",async()=>{
 if(!selected)return;
 try{
  const d=await api("/api/diary/"+selected.id+"/history");
  $("trade-history").innerHTML="<strong>Последние изменения:</strong><div style='margin-top:7px'>"+
   (d.events||[]).map(x=>'<div>'+date(x.occurred_ts)+" · "+esc(x.event_type)+" · версия "+esc(x.after.revision)+"</div>").join("")+"</div>";
 }catch(e){flash(e.message);}
});
document.querySelector('[data-tab="diary"]').addEventListener("click",reload);
if(init)reload();
})();