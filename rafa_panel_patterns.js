function panelAnalysis(data){
const assets={BTC:{name:"Bitcoin"},ETH:{name:"Ethereum"}},state={},patternCache={};
const price=s=>state[s].price;
 const usd=n=>Number.isFinite(n)?new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:n>100?2:4}).format(n):'—';
 const pct=n=>Number.isFinite(n)?`${n>=0?'+':''}${n.toFixed(2)}%`:'—';
 function yesProbability(m){if(!m)return NaN;const bid=m.yes_bid_dollars!=null?+m.yes_bid_dollars:m.yes_bid!=null?+m.yes_bid/100:NaN;const ask=m.yes_ask_dollars!=null?+m.yes_ask_dollars:m.yes_ask!=null?+m.yes_ask/100:NaN;const last=m.last_price_dollars!=null?+m.last_price_dollars:m.last_price!=null?+m.last_price/100:NaN;let p=Number.isFinite(bid)&&Number.isFinite(ask)?(bid+ask)/2:Number.isFinite(last)?last:NaN;if(Number.isFinite(p)&&p>1)p/=100;return Number.isFinite(p)?Math.max(0,Math.min(1,p)):NaN}
 function ema(values,period=9){if(!values.length)return[];let k=2/(period+1),prev=values[0];return values.map((v,i)=>{prev=i===0?v:v*k+prev*(1-k);return prev})}
 function indicators(bars){const md=[],atr=[];for(let i=0;i<bars.length;i++){const close=bars[i].close,prev=i?md[i-1]:close,ratio=prev?close/prev:1;md.push(i?prev+(close-prev)/(0.6*14*Math.pow(ratio,4)):close);let sum=0,count=0;for(let j=Math.max(0,i-13);j<=i;j++){const b=bars[j],prior=j?bars[j-1].close:b.open;sum+=Math.max(b.high-b.low,Math.abs(b.high-prior),Math.abs(b.low-prior));count++}atr.push(count?sum/count:0)}return{md,atr}}
 function analyzePattern(allCandles){
  const bars=allCandles.slice(0,-1),emptyPlan={phase:'wait',label:'ESPERAR · sin patrón confirmado',direction:null,zone:null,trigger:null,stop:null,target:null,entry:null,exit:null};
  if(bars.length<18)return{label:'Esperando más velas',cls:'',detail:'Se necesitan velas cerradas para detectar ruptura, desequilibrio, retroceso y confirmación.',marks:[],latestEvent:null,entry:null,zone:null,plan:emptyPlan,lastClosedTime:bars.at(-1)?.time};
  const{md,atr}=indicators(bars);
  let phase='idle',setup=null,pullbackExtreme=NaN,pullbackIndex=-1,entry=null,exit=null,exitIndex=-1,invalidIndex=-1,trigger=NaN,provisionalStop=NaN,latestEvent=null,marks=[],completed=[];
  let status={label:'Sin patrón activo',cls:'',detail:'Espera una ruptura clara; no persigas la vela grande. El método espera retroceso al hueco y confirmación.'};
  const addMark=(i,type,text,color)=>{const mark={time:bars[i].time,type,text,color,setupId:setup?.id};marks.push(mark);latestEvent={...mark,index:i}};const complete=(outcome,time)=>{if(!setup)return;const id=setup.id;if(!completed.some(x=>x.id===id))completed.push({id,source:'pattern',direction:setup.direction,outcome,time,entryTime:entry?.time??null,entry:entry?.price??null,stop:entry?.stop??null,target:entry?.target??null});marks=marks.filter(m=>m.setupId!==id)};
  const intersect=(b,z)=>b.low<=z.high&&b.high>=z.low;
  for(let i=16;i<bars.length;i++){
    const a=atr[i];if(!(a>0))continue;
    const b=bars[i],body=b.close-b.open,span=Math.max(b.high-b.low,1e-9),mdUp=md[i]>md[i-1]&&md[i-1]>=md[i-2],mdDown=md[i]<md[i-1]&&md[i-1]<=md[i-2];
    if((phase==='exit'||phase==='invalid')&&i-(phase==='exit'?exitIndex:invalidIndex)>2){complete(phase==='exit'?exit?.type||'closed':'invalid',exit?.time||bars[i-1]?.time);phase='idle';setup=null;entry=null;exit=null;pullbackExtreme=NaN;pullbackIndex=-1;trigger=NaN;provisionalStop=NaN;latestEvent=null;status={label:'Sin patrón activo',cls:'',detail:'Espera una ruptura clara; no persigas la vela grande. El método espera retroceso al hueco y confirmación.'}}
    if(phase==='idle'){
      const prior=bars.slice(Math.max(0,i-8),i);if(prior.length<6)continue;
      const priorHigh=Math.max(...prior.map(x=>x.high)),priorLow=Math.min(...prior.map(x=>x.low)),compressed=priorHigh-priorLow<=a*3.2;
      const bull=compressed&&mdUp&&body>=a*1.05&&body/span>=.62&&(b.high-b.close)/span<=.25&&b.close>priorHigh;
      const bear=compressed&&mdDown&&-body>=a*1.05&&(-body)/span>=.62&&(b.close-b.low)/span<=.25&&b.close<priorLow;
      if(!bull&&!bear)continue;
      const direction=bull?'UP':'DOWN',hasGap=bull?(i>=2&&b.low>bars[i-2].high):(i>=2&&b.high<bars[i-2].low);
      const zone=bull?(hasGap?{low:bars[i-2].high,high:b.low}:{low:priorHigh-a*.15,high:priorHigh+a*.15}):(hasGap?{low:b.high,high:bars[i-2].low}:{low:priorLow-a*.15,high:priorLow+a*.15});
      setup={id:'pattern:'+b.time,direction,impulseIndex:i,impulseHigh:b.high,impulseLow:b.low,zone:{...zone,direction,fromTime:bars[Math.max(0,i-2)].time,kind:hasGap?'FVG':'breakout'},age:i};
      phase='retest';pullbackExtreme=bull?b.low:b.high;trigger=bull?b.high:b.low;
      addMark(i,'warning','AVISO '+direction,bull?'#37e5a0':'#ff657c');
      status={label:'AVISO '+direction+' · NO PERSIGAS LA VELA',cls:bull?'up':'failed',detail:'Ruptura detectada. Espera que el precio vuelva a la zona marcada ('+(hasGap?'hueco de desequilibrio':'nivel de ruptura estimado')+') y confirme la continuación.'};
      continue;
    }
    if(!setup)continue;
    const bull=setup.direction==='UP',age=i-setup.impulseIndex;
    if(phase==='retest'){
      pullbackExtreme=bull?Math.min(pullbackExtreme,b.low):Math.max(pullbackExtreme,b.high);
      const broken=bull?(b.close<setup.zone.low-a*.35||b.close<setup.impulseLow):(b.close>setup.zone.high+a*.35||b.close>setup.impulseHigh);
      if(age>12||broken){phase='invalid';invalidIndex=i;addMark(i,'failed','INVALIDADO','#ff657c');status={label:'PATRÓN INVALIDADO · NO ENTRAR',cls:'failed',detail:'El precio perdió la zona de ruptura antes de confirmar.'};complete('invalid',b.time);continue}
      const touched=intersect(b,setup.zone)&&(bull?b.close>=setup.zone.low-a*.25:b.close<=setup.zone.high+a*.25);
      if(touched){phase='confirm';pullbackIndex=i;addMark(i,'retest','RETROCESO','#ffc96b');status={label:'RETROCESO EN LA ZONA · ESPERAR CONFIRMACIÓN',cls:'pullback',detail:'El precio volvió al desequilibrio. Todavía no entres: espera el cierre que rompa el máximo/mínimo del retroceso.'};}
      continue;
    }
    if(phase==='confirm'){
      pullbackExtreme=bull?Math.min(pullbackExtreme,b.low):Math.max(pullbackExtreme,b.high);
      const broken=bull?(b.close<setup.zone.low-a*.35||b.close<setup.impulseLow):(b.close>setup.zone.high+a*.35||b.close>setup.impulseHigh);
      if(age>20||i-pullbackIndex>8||broken){phase='invalid';invalidIndex=i;addMark(i,'failed','INVALIDADO','#ff657c');status={label:'PATRÓN INVALIDADO · NO ENTRAR',cls:'failed',detail:'El retroceso perdió la zona o tardó demasiado en confirmar.'};complete('invalid',b.time);continue}
      const refs=bars.slice(Math.max(pullbackIndex,i-3),i);if(!refs.length)continue;
      trigger=bull?Math.max(...refs.map(x=>x.high)):Math.min(...refs.map(x=>x.low));
      provisionalStop=bull?Math.min(pullbackExtreme,setup.zone.low)-a*.05:Math.max(pullbackExtreme,setup.zone.high)+a*.05;
      const risk=Math.abs(trigger-provisionalStop),estimatedTarget=bull?trigger+risk*1.5:Math.max(.01,trigger-risk*1.5);
      const confirmed=bull?(body>0&&b.close>trigger&&b.close>md[i]&&body>=a*.2):(body<0&&b.close<trigger&&b.close<md[i]&&-body>=a*.2);
      if(confirmed&&risk>0){
        entry={time:b.time,price:b.close,stop:provisionalStop,target:bull?b.close+risk*1.5:Math.max(.01,b.close-risk*1.5),barIndex:i,direction:setup.direction};
        phase='position';addMark(i,'entry','ENTRADA '+setup.direction,bull?'#37e5a0':'#ff657c');
        status={label:'ENTRADA '+setup.direction+' CONFIRMADA',cls:bull?'up':'failed',detail:'La vela cerró confirmando la continuación. Nivel de referencia '+usd(entry.price)+' · stop '+usd(entry.stop)+' · salida objetivo 1.5R '+usd(entry.target)+'.'};
      }else status={label:'CONFIRMACIÓN PENDIENTE · NO ENTRAR AÚN',cls:'pullback',detail:'Solo considerar entrada si una vela cerrada rompe '+(bull?'por encima de ':'por debajo de ')+usd(trigger)+'. Stop provisional '+usd(provisionalStop)+' · objetivo estimado '+usd(estimatedTarget)+'.'};
      continue;
    }
    if(phase==='position'&&entry&&i>entry.barIndex){
      const stopHit=bull?b.low<=entry.stop:b.high>=entry.stop,targetHit=bull?b.high>=entry.target:b.low<=entry.target;
      if(stopHit){phase='exit';exitIndex=i;exit={type:'stop',price:entry.stop,time:b.time};addMark(i,'stop','STOP · SALIR','#ff657c');complete('stop',b.time);status={label:'STOP TOCADO · CERRAR / SALIR',cls:'failed',detail:'El precio tocó el nivel de invalidación '+usd(entry.stop)+'. El panel no ejecuta órdenes.'};}
      else if(targetHit){phase='exit';exitIndex=i;exit={type:'target',price:entry.target,time:b.time};addMark(i,'target','OBJETIVO · VENDER','#70b5ff');complete('target',b.time);status={label:'OBJETIVO ALCANZADO · VENDER / CERRAR',cls:'up',detail:'El precio tocó el objetivo 1.5R de '+usd(entry.target)+'. El panel no ejecuta órdenes.'};}
      else status={label:'ENTRADA '+setup.direction+' ACTIVA · VIGILAR SALIDA',cls:bull?'up':'failed',detail:'Mantener el plan solo mientras respete el stop '+usd(entry.stop)+'. Objetivo para vender/cerrar: '+usd(entry.target)+'.'};
    }
  }
  const liveBar=allCandles.at(-1);
  if(phase==='position'&&entry&&liveBar&&liveBar.time>entry.time){
    const bull=entry.direction==='UP',stopHit=bull?liveBar.low<=entry.stop:liveBar.high>=entry.stop,targetHit=bull?liveBar.high>=entry.target:liveBar.low<=entry.target;
    if(stopHit||targetHit){const type=stopHit?'stop':'target',mark={time:liveBar.time,type,text:stopHit?'STOP · SALIR':'OBJETIVO · VENDER',color:stopHit?'#ff657c':'#70b5ff',setupId:setup?.id};phase='exit';exitIndex=bars.length;exit={type,price:stopHit?entry.stop:entry.target,time:liveBar.time};marks.push(mark);latestEvent={...mark,index:bars.length};complete(type,liveBar.time);status=stopHit?{label:'STOP TOCADO · CERRAR / SALIR',cls:'failed',detail:'La vela actual tocó el nivel de invalidación '+usd(entry.stop)+'. El panel no ejecuta órdenes.'}:{label:'OBJETIVO TOCADO · VENDER / CERRAR',cls:'up',detail:'La vela actual tocó el objetivo 1.5R de '+usd(entry.target)+'. El panel no ejecuta órdenes.'};}
  }
  const lastIndex=bars.length-1;
  if(latestEvent&&lastIndex-latestEvent.index>4)latestEvent=null;
  let plan=emptyPlan;
  if(setup&&['retest','confirm','position','exit','invalid'].includes(phase)){
    const bull=setup.direction==='UP',stop=entry?.stop??(Number.isFinite(provisionalStop)?provisionalStop:(bull?setup.zone.low:setup.zone.high));
    let planEntry=entry?.price??null,planTrigger=Number.isFinite(trigger)?trigger:null;
    if(!Number.isFinite(provisionalStop)){provisionalStop=stop}
    const reference=entry?.price??planTrigger??(bull?setup.impulseHigh:setup.impulseLow),risk=Math.abs(reference-stop),target=entry?.target??(risk>0?(bull?reference+risk*1.5:Math.max(.01,reference-risk*1.5)):null);
    plan={id:setup.id,phase,direction:setup.direction,label:status.label,zone:setup.zone,trigger:planTrigger,entry:planEntry,stop,target,exit,detail:status.detail};
  }else if(phase==='exit'&&entry){plan={id:setup?.id,phase,direction:entry.direction,label:status.label,zone:setup?.zone||null,trigger:null,entry:entry.price,stop:entry.stop,target:entry.target,exit,detail:status.detail};}
  if(phase==='position'&&entry)plan={...plan,entry:entry.price,stop:entry.stop,target:entry.target};
  if((phase==='exit'||phase==='invalid')&&setup)complete(phase==='exit'?exit?.type||'closed':'invalid',exit?.time||bars.at(-1)?.time);return{...status,marks:(phase==='exit'||phase==='invalid'||!latestEvent?[]:[latestEvent]),latestEvent,entry:phase==='position'||phase==='exit'?entry:null,zone:setup?.zone||null,plan,lastClosedTime:bars.at(-1)?.time,completed};
}
function analyzeSupportBounce(allCandles){
  const bars=allCandles.slice(0,-1),empty={phase:'wait',label:'ESPERAR · sin rechazo en soporte',direction:null,candidate:null,entry:null,stop:null,target:null,detail:'Busca una caída hacia un mínimo reciente, una mecha inferior larga y luego una vela alcista cerrada.'};
  if(bars.length<12)return{...empty,label:'Esperando más velas',detail:'Se necesitan velas cerradas para evaluar una caída, la mecha inferior y la confirmación del rebote.',lastClosedTime:bars.at(-1)?.time,latestEvent:null};
  const {md,atr}=indicators(bars);let candidate=null;
  for(let i=Math.max(8,bars.length-40);i<bars.length;i++){
    const b=bars[i],a=atr[i],prior=bars.slice(Math.max(0,i-8),i);if(!(a>0)||prior.length<6)continue;
    const support=Math.min(...prior.map(x=>x.low)),range=Math.max(b.high-b.low,1e-9),body=Math.abs(b.close-b.open),lowerWick=Math.min(b.open,b.close)-b.low;
    const falling=bars[i-4].close-bars[i-1].close>=a*.35&&bars[i-1].close<md[i-1];
    const touchedSupport=b.low<=support+a*.2&&b.low>=support-a*.55;
    const rejection=lowerWick>=Math.max(body*1.15,a*.22)&&lowerWick/range>=.32&&(b.close-b.low)/range>=.45;
    if(falling&&touchedSupport&&rejection)candidate={index:i,bar:b,atr:a,support};
  }
  if(!candidate)return{...empty,lastClosedTime:bars.at(-1)?.time,latestEvent:null};
  const {index,bar,atr:a}=candidate,stop=bar.low-a*.12,trigger=bar.high;let confirmedIndex=-1,invalid=false;
  for(let i=index+1;i<bars.length&&i<=index+4;i++){
    if(bars[i].low<bar.low-a*.12){invalid=true;break}
    if(bars[i].close>trigger&&bars[i].close>bars[i].open&&(bars[i].close-bars[i].open)>=atr[i]*.15){confirmedIndex=i;break}
  }
  if(invalid)return{phase:'invalid',label:'SOPORTE PERDIDO · NO ENTRAR',direction:'UP',candidate:bar,entry:null,stop,target:null,detail:'El precio rompió por debajo de la mecha antes de confirmar el rebote. Espera una nueva base.',lastClosedTime:bars.at(-1)?.time,latestEvent:null,completed:[{id:'bounce:'+bar.time,source:'bounce',direction:'UP',outcome:'invalid',time:bars.at(-1)?.time}]};
  if(confirmedIndex<0){
    const age=bars.length-1-index,risk=Math.max(trigger-stop,0),target=trigger+risk*1.5;
    if(age>4)return{phase:'expired',label:'REBOTE SIN CONFIRMACIÓN · ESPERAR OTRO PATRÓN',direction:'UP',candidate:bar,entry:null,stop,target:null,detail:'La vela no cerró por encima del máximo de la vela con mecha dentro de las siguientes cuatro velas. No se activa entrada.',lastClosedTime:bars.at(-1)?.time,latestEvent:null,completed:[{id:'bounce:'+bar.time,source:'bounce',direction:'UP',outcome:'expired',time:bars.at(-1)?.time}]};
    return{phase:'setup',label:'MECHA EN SOPORTE · ESPERAR CONFIRMACIÓN',direction:'UP',candidate:bar,trigger,entry:null,stop,target,detail:'La caída dejó una mecha inferior cerca del mínimo reciente. Solo considerar entrada si una vela alcista CERRADA supera '+usd(trigger)+'. Si pierde '+usd(stop)+' antes, el rebote queda invalidado.',lastClosedTime:bars.at(-1)?.time,latestEvent:{type:'warning',time:bar.time}};
  }
  const entryBar=bars[confirmedIndex],entry=entryBar.close,risk=entry-stop,target=entry+risk*1.5;let exit=null;
  for(let i=confirmedIndex+1;i<bars.length;i++){const stopHit=bars[i].low<=stop,targetHit=bars[i].high>=target;if(stopHit||targetHit){exit={type:stopHit?'stop':'target',price:stopHit?stop:target,time:bars[i].time};break}}
  const phase=exit?(exit.type==='stop'?'stop':'target'):'active';
  const label=phase==='active'?'ENTRAR UP · REBOTE CONFIRMADO':phase==='target'?'OBJETIVO DEL REBOTE TOCADO · CERRAR':'STOP DEL REBOTE TOCADO · SALIR';
  const detail=phase==='active'?'Una vela alcista cerró sobre '+usd(trigger)+'. Entrada de referencia '+usd(entry)+' · stop bajo la mecha '+usd(stop)+' · objetivo estimado '+usd(target)+'.':phase==='target'?'El precio alcanzó el objetivo estimado '+usd(target)+'.': 'El precio cayó bajo la invalidación '+usd(stop)+'.';
  const completed=phase==='target'||phase==='stop'?[{id:'bounce:'+bar.time,source:'bounce',direction:'UP',outcome:exit.type,time:exit.time,entry,stop,target}]:[];return{phase,label,direction:'UP',candidate:bar,entry,stop,target,exit,trigger,detail,lastClosedTime:bars.at(-1)?.time,latestEvent:{type:phase==='active'?'entry':phase==='target'?'target':'stop',time:phase==='active'?entryBar.time:exit.time},completed};
}
function analyzeFreshBounce(allCandles){
  const bars=allCandles.slice(0,-1),empty={phase:'wait',label:'VIGILANDO · nueva base después de la caída',entry:null,trigger:null,stop:null,target:null,detail:'Este detector busca un rebote nuevo por separado, aunque el plan anterior haya tocado stop.'};
  if(bars.length<16)return{...empty,detail:'Reuniendo velas cerradas de 1 minuto para revisar un nuevo mínimo y su rechazo.'};
  const {md,atr}=indicators(bars),last=bars.length-1,from=Math.max(8,last-8);let candidate=null;
  for(let i=from;i<last;i++){
    const b=bars[i],a=atr[i],prior=bars.slice(Math.max(0,i-6),i);if(!(a>0)||prior.length<4)continue;
    const later=bars.slice(i+1,Math.min(last+1,i+5)),recentLow=Math.min(...prior.map(x=>x.low)),range=Math.max(b.high-b.low,1e-9),body=Math.abs(b.close-b.open),wick=Math.min(b.open,b.close)-b.low;
    const downBars=prior.slice(-4).filter(x=>x.close<x.open).length,fall=bars[i-3].close-b.low>=a*.25&&downBars>=2;
    const supportTest=b.low<=recentLow+a*.30&&bars[i-1].close<md[i-1];
    const rejection=wick>=Math.max(body*.55,a*.16)&&wick/range>=.22&&(b.close-b.low)/range>=.40;
    if(!fall||!supportTest||!rejection)continue;
    const invalid=later.some(x=>x.low<b.low-a*.12);if(invalid)continue;
    candidate={index:i,bar:b,atr:a,age:last-i,stop:b.low-a*.12,trigger:Math.max(b.high,...later.slice(0,-1).map(x=>x.high))};
  }
  if(!candidate)return{...empty,lastClosedTime:bars[last]?.time};
  const {index,bar,atr:a,age,stop,trigger}=candidate,risk=Math.max(trigger-stop,a*.1),target=trigger+risk*1.5,lastBar=bars[last],priorHigh=Math.max(...bars.slice(Math.max(index+1,last-3),last).map(x=>x.high));
  const confirmed=age>0&&lastBar.close>lastBar.open&&lastBar.close>Math.max(trigger,priorHigh)&&lastBar.close>md[last];
  if(age>4)return{phase:'expired',label:'REBOTE NUEVO SIN CONFIRMACIÓN · ESPERAR OTRO',entry:null,trigger,stop,target,detail:'La nueva mecha no recibió cierre alcista sobre el máximo corto dentro de cuatro velas.',lastClosedTime:bars[last]?.time};
  if(confirmed){const entry=lastBar.close,confirmedRisk=Math.max(entry-stop,a*.1);return{phase:'confirmed',label:'NUEVO REBOTE UP · CONFIRMADO AL CIERRE',entry,trigger,stop,target:entry+confirmedRisk*1.5,detail:'La caída hizo un nuevo rechazo cerca del mínimo y una vela verde cerrada superó el máximo local. Este aviso pertenece a una configuración nueva; el stop anterior queda separado.',lastClosedTime:bars[last]?.time}}
  return{phase:'waiting',label:'NUEVO REBOTE UP · ESPERAR CONFIRMACIÓN',entry:null,trigger,stop,target,detail:'Se detectó una nueva mecha de rechazo después de la caída. No entrar todavía: esperar una vela verde cerrada por encima de '+usd(trigger)+'. Si el precio pierde '+usd(stop)+' antes, este nuevo patrón se invalida.',lastClosedTime:bars[last]?.time};
}
 function analyzeContinuation(allCandles,upProbability,previous){
  const bars=(Array.isArray(allCandles)?allCandles:[]).slice(0,-1).filter(b=>Number.isFinite(b.open)&&Number.isFinite(b.close)&&Number.isFinite(b.high)&&Number.isFinite(b.low));
  const wait=(label,detail)=>({cls:'mixed',label,detail});
  if(bars.length<25)return wait('REUNIENDO VELAS · ESPERAR','Esta lectura necesita al menos 25 velas cerradas de 1 minuto. Las velas en formación no cuentan como confirmación.');
  const sample=bars.slice(-25),closes=sample.map(b=>b.close),fast=ema(closes,9),slow=ema(closes,21),last=sample.at(-1),recent=sample.slice(-5),first=recent[0],move=first.open?((last.close-first.open)/first.open)*100:0,greens=recent.filter(b=>b.close>b.open).length,reds=recent.filter(b=>b.close<b.open).length;
  const up=fast.at(-1)>slow.at(-1)&&last.close>fast.at(-1)&&move>=.04&&greens>=3;
  const down=fast.at(-1)<slow.at(-1)&&last.close<fast.at(-1)&&move<=-.04&&reds>=3;
  const direction=up?'UP':down?'DOWN':null,prevText=previous?'El último cierre oficial disponible fue '+previous.direction+' ('+previous.ticker+'). ':'',moveText='Últimas 5 velas cerradas: '+(move>=0?'+':'')+move.toFixed(2)+'%; '+greens+' verdes y '+reds+' rojas.';
  if(!direction)return wait('ESPERAR · VELAS MIXTAS',prevText+moveText+'EMA 9/21 y velas no coinciden; todavía no hay base para decir que continuará UP o DOWN.');
  const sideProbability=Number.isFinite(upProbability)?(direction==='UP'?upProbability:1-upProbability):NaN;
  const relation=previous?(previous.direction===direction?'CONTINUARÍA '+direction:'POSIBLE GIRO A '+direction):'SESGO ACTUAL '+direction;
  const cls=previous&&previous.direction!==direction?'reversal':direction.toLowerCase();
  if(!Number.isFinite(sideProbability))return{cls,label:relation+' · FALTA KALSHI',detail:prevText+moveText+'Las velas apuntan a '+direction+', pero no llegó una probabilidad Kalshi actual para confirmarlo.'};
  if(sideProbability<.60)return {...wait('ESPERAR · KALSHI NO CONFIRMA',prevText+moveText+'Las velas apuntan a '+direction+', pero Kalshi marca solo '+(sideProbability*100).toFixed(1)+'% para ese lado; no mostrar continuación hasta que alcance 60%.'),direction,technical:true};
  return{cls,direction,technical:true,label:relation+' · VELAS + KALSHI ALINEADOS',detail:prevText+moveText+'Kalshi marca '+(sideProbability*100).toFixed(1)+'% para '+direction+'. Es una proyección temprana para el contrato abierto, no un resultado confirmado; puede cambiar antes del cierre.'};
 }
function analyzeTurnReference(allCandles,s){const name=assets[s].name,bars=allCandles.slice(0,-1),waiting={phase:'wait',text:'Aún no aparece una secuencia reciente de giro en las velas cerradas de '+name+'.'};if(bars.length<12)return{...waiting,text:'Reuniendo suficientes velas cerradas de '+name+' para comparar el patrón.'};const {atr}=indicators(bars),last=bars.length-1,start=Math.max(5,last-6);let pivot=-1;for(let i=start;i<=last;i++)if(pivot<0||bars[i].low<bars[pivot].low)pivot=i;if(pivot<5||last-pivot>4)return waiting;const a=atr[pivot],pivotBar=bars[pivot],anchor=bars[Math.max(0,pivot-4)],red=bars.slice(Math.max(0,pivot-4),pivot).filter(b=>b.close<b.open).length,drop=anchor.close-pivotBar.low,range=Math.max(pivotBar.high-pivotBar.low,1e-9),body=Math.abs(pivotBar.close-pivotBar.open),lowerWick=Math.min(pivotBar.open,pivotBar.close)-pivotBar.low,sharpFall=Number.isFinite(a)&&a>0&&drop>=a*.65&&red>=2,rejection=lowerWick>=Math.max(body*.65,a*.18)&&lowerWick/range>=.24;if(!sharpFall)return waiting;if(!rejection)return{phase:'match',text:name+' tuvo una caída marcada, pero todavía no se ve rechazo claro en el mínimo. Giro UP no confirmado.'};const green=bars.slice(pivot+1,last+1).some(b=>b.close>b.open),priorHigh=Math.max(...bars.slice(pivot,last).map(b=>b.high)),confirmed=last>pivot&&bars[last].close>bars[last].open&&bars[last].close>priorHigh;if(confirmed)return{phase:'confirmed',text:name+': caída + rechazo con mecha + vela alcista cerrada que supera el máximo local. Coincidencia visual, no garantía de cierre UP.'};if(green)return{phase:'match',text:name+' muestra caída, rechazo y vela verde, pero falta un cierre sobre el máximo local. Esperar confirmación; no es entrada.'};return{phase:'match',text:name+' muestra caída y rechazo en el mínimo. Falta una vela alcista cerrada que confirme el giro UP.'}}
function analyzeImpulseReversalDown(allCandles){
 const bars=(Array.isArray(allCandles)?allCandles:[]).filter(b=>[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite));if(bars.length<14)return null;
 const {md,atr}=indicators(bars),n=bars.length-1,last=bars[n],a=atr[n];if(!(a>0))return null;
 let best=null;for(let peakIndex=Math.max(7,n-5);peakIndex<n;peakIndex++){
  const before=bars.slice(Math.max(0,peakIndex-8),peakIndex),after=bars.slice(peakIndex+1);if(before.length<5||after.length<2)continue;
  const base=Math.min(...before.map(x=>x.low)),peak=bars[peakIndex],rise=peak.high-base,peakBody=Math.abs(peak.close-peak.open),peakRange=Math.max(peak.high-peak.low,1e-9),impulse=rise>=Math.max(a*1.1,peak.close*.00035)&&(peak.close>peak.open||peakBody/peakRange>=.55);if(!impulse)continue;
  const prior=after.slice(-4,-1),support=prior.length?Math.min(...prior.map(x=>x.low)):NaN,drop=peak.high-last.close,body=last.open-last.close,broken=prior.length>=2&&last.close<support&&last.close<last.open&&last.close<md[n]&&md[n]<md[Math.max(0,n-2)]&&drop>=a*.6&&body>=a*.2;
  const stop=Math.max(...after.slice(-4).map(x=>x.high))+a*.12;
  if(broken&&stop>last.close){const risk=stop-last.close;best={phase:'confirmed',label:'IMPULSO UP · GIRO DOWN CONFIRMADO',direction:'DOWN',entry:last.close,stop,target:Math.max(.01,last.close-risk*1.5),detail:'Tras un impulso alcista fuerte, una vela cerrada perdió el soporte posterior y la EMA 9 acompaña la bajada. Señal confirmada solo con las velas propias del activo.'};break}
  if(!best&&drop>=a*.4&&last.close<md[n])best={phase:'setup',label:'REBOTE FUERTE DEBILITÁNDOSE · ESPERAR DOWN',direction:'DOWN',entry:null,stop,target:null,detail:'Se ve un impulso UP fuerte seguido por retroceso, pero todavía no hay ruptura bajista confirmada. Esperar cierre bajo '+usd(support)+' antes de marcar cambio DOWN.'};
 }
 return best;
}
function analyzeWeakReboundDown(allCandles){
 const bars=(Array.isArray(allCandles)?allCandles:[]).filter(b=>[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite)).slice(0,-1),wait={phase:'wait',direction:null,entry:null,stop:null,target:null,latestEvent:null,marks:[],detail:'Vigilando una caída, un rebote débil con máximo menor y una ruptura bajista.'};
 if(bars.length<22)return{...wait,detail:'Reuniendo 22 velas cerradas de 1 minuto para reconocer la secuencia.'};
 const {md,atr}=indicators(bars),closes=bars.map(b=>b.close),e9=ema(closes,9),n=bars.length-1,last=bars[n],a=atr[n];if(!(a>0))return wait;
 let setup=null;
 for(let lowIndex=Math.max(7,n-20);lowIndex<=n-5;lowIndex++){
  const before=bars.slice(Math.max(0,lowIndex-8),lowIndex),after=bars.slice(lowIndex+1,n+1);if(before.length<5||after.length<4)continue;
  const low=bars[lowIndex],priorHigh=Math.max(...before.map(b=>b.high)),fall=priorHigh-low.low,highIndex=lowIndex+1+after.reduce((best,b,i)=>b.high>after[best].high?i:best,0),reboundHigh=bars[highIndex].high,localAtr=atr[highIndex]||a;
  if(highIndex>n-3||n-highIndex<3||fall<localAtr*.75||reboundHigh-low.low<localAtr*.30||reboundHigh>=priorHigh-localAtr*.05)continue;
  const pullback=bars.slice(highIndex+1,n);if(pullback.length<2)continue;
  const support=Math.min(...pullback.map(b=>b.low)),weakHigh=reboundHigh,maDown=md[n]<md[Math.max(0,n-2)]&&e9[n]<e9[Math.max(0,n-2)]&&e9[n]<md[n];
  if(!maDown||last.close>=md[n])continue;
  let broken=null,breakSupport=NaN;
  for(let k=highIndex+3;k<=n;k++){
   const preceding=bars.slice(highIndex+1,k);if(preceding.length<2)continue;const level=Math.min(...preceding.map(b=>b.low)),b=bars[k],body=b.open-b.close,barAtr=atr[k]||a;
   if(b.close<level&&b.close<b.open&&body>=barAtr*.20&&b.close<e9[k]&&b.close<md[k]){broken={index:k,bar:b,atr:barAtr};breakSupport=level;}
  }
  const candidate={lowIndex,highIndex,low:low.low,priorHigh,weakHigh,support:Number.isFinite(breakSupport)?breakSupport:support,maDown,atr:localAtr,broken};
  if(!setup||highIndex>setup.highIndex)setup=candidate;
 }
 if(!setup)return{...wait,lastClosedTime:last.time};
 const marks=[{time:bars[setup.lowIndex].time,type:'warning',text:'MÍNIMO LOCAL',color:'#ffc96b'},{time:bars[setup.highIndex].time,type:'warning',text:'REBOTE DÉBIL · MÁXIMO MENOR',color:'#ffc96b'}],zone={low:setup.support,high:setup.support+setup.atr*.12,direction:'DOWN',fromTime:bars[setup.highIndex].time,kind:'weak-rebound-support'};
 if(setup.broken&&n-setup.broken.index<=2){
  const b=setup.broken.bar,entry=b.close,stop=Math.max(...bars.slice(setup.highIndex,setup.broken.index+1).map(x=>x.high))+setup.broken.atr*.12,risk=stop-entry;
  if(risk>0){marks.push({time:b.time,type:'entry',text:'SOPORTE ROTO · DOWN CONFIRMADO',color:'#ff657c'});return{phase:'confirmed',direction:'DOWN',entry,stop,target:Math.max(.01,entry-risk*1.5),support:setup.support,lowerHigh:setup.weakHigh,latestEvent:{type:'entry',time:b.time,text:'ENTRADA DOWN · rebote débil y soporte roto'},marks,zone,lastClosedTime:last.time,patternId:'weak-down:'+bars[setup.lowIndex].time,detail:'La caída dejó un rebote débil con máximo menor. Una vela roja cerrada rompió el soporte y quedó bajo EMA 9 y McGinley 14. Entrada técnica al cierre; stop sobre el máximo del rebote y objetivo estimado 1.5R.'}}
 }
 const nearSupport=last.close<=setup.support+setup.atr*.65,red=last.close<last.open,weakening=nearSupport&&red&&last.close<e9[n];
 if(weakening)marks.push({time:last.time,type:'warning',text:'CERCA DE SOPORTE · ESPERAR RUPTURA',color:'#ffc96b'});
 return{phase:weakening?'weakening':'setup',direction:'DOWN',entry:null,stop:setup.weakHigh+setup.atr*.12,target:null,support:setup.support,lowerHigh:setup.weakHigh,latestEvent:weakening?{type:'warning',time:last.time,text:'ALERTA TEMPRANA DOWN · rebote débil; falta romper soporte'}:null,marks,zone,lastClosedTime:last.time,patternId:'weak-down:'+bars[setup.lowIndex].time,detail:weakening?'El rebote formó un máximo menor y el precio vuelve hacia soporte con EMA 9 bajo McGinley 14. Preparar DOWN, pero esperar un cierre rojo bajo '+usd(setup.support)+' antes de entrar.':'Se detectó el máximo menor, pero todavía no hay ruptura confirmada. No entrar hasta que una vela roja cerrada pierda '+usd(setup.support)+'.'};
}
function analyzeImpulseWickDown(allCandles){
 const all=(Array.isArray(allCandles)?allCandles:[]).filter(b=>[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite)),closed=all.slice(0,-1),live=all.at(-1),empty={phase:'wait',stage:0,direction:null,entry:null,stop:null,target:null,latestEvent:null,detail:'Esperando un impulso UP y una posible pérdida de soporte.'};
 if(closed.length<16||!live)return{...empty,detail:'Reuniendo velas de 1 minuto para detectar el patrón completo.'};
 const n=closed.length-1,last=closed[n],{md,atr}=indicators(closed),a=atr[n],emaValues=ema(closed.map(x=>x.close),9);if(!(a>0))return empty;
 let impulse=null;
 for(let i=Math.max(8,n-12);i<=n-3;i++){
  const before=closed.slice(Math.max(0,i-8),i);if(before.length<6)continue;
  const base=Math.min(...before.map(x=>x.low)),peak=closed[i],range=Math.max(peak.high-peak.low,1e-9),body=peak.close-peak.open,rise=peak.high-base;
  if(rise>=Math.max(a*1.1,peak.close*.00035)&&(body>0||body/range>=.55))impulse={index:i,peak,base};
 }
 if(!impulse)return{...empty,detail:'Todavía no aparece un impulso UP reciente desde un mínimo local.'};
 const after=closed.slice(impulse.index+1,n),prior=closed.slice(Math.max(impulse.index+1,n-4),n),support=prior.length?Math.min(...prior.map(x=>x.low)):NaN;
 const noHigherHigh=after.length>=2&&Math.max(...after.map(x=>x.high))<=impulse.peak.high+a*.1;
 const averagesLost=last.close<emaValues[n]&&last.close<md[n]&&(emaValues[n]<emaValues[Math.max(0,n-2)]||md[n]<md[Math.max(0,n-2)]);
 const weakening=noHigherHigh&&averagesLost;
 if(!weakening)return{...empty,stage:1,detail:'1. Rebote alcista detectado desde el mínimo; todavía no pierde fuerza bajo las medias.'};
 const supportLost=Number.isFinite(support)&&prior.length>=2&&last.close<support&&last.low<support&&last.close<last.open;
 if(!supportLost)return{...empty,phase:'weakening',stage:2,direction:'DOWN',trigger:support,latestEvent:{type:'warning',time:last.time,text:'ALERTA TEMPRANA DOWN · rebote pierde fuerza; falta ruptura'},detail:'ALERTA TEMPRANA: el rebote perdió fuerza y el precio está bajo EMA 9 y McGinley 14. Aún no entrar: falta un cierre bajo el soporte local.'};
 const lowerWick=Math.min(live.open,live.close)-live.low,wickThreshold=Math.max(a*.04,live.close*.000003),madeLowerLow=live.low<last.low-a*.03,remainsBelow=live.close<support,redBody=live.close<live.open;
 const latestEvent={type:'warning',time:last.time,text:'POSIBLE DOWN · soporte y medias perdidos'};
 if(madeLowerLow&&lowerWick>=wickThreshold&&remainsBelow&&redBody){
  const entry=live.close,stop=Math.max(live.high,live.open)+a*.12,risk=stop-entry;
  return{phase:'early',stage:4,direction:'DOWN',entry,stop,target:risk>0?Math.max(.01,entry-risk*1.5):null,support,trigger:last.low,latestEvent:{type:'entry',time:live.time,text:'DOWN temprano confirmado · mecha bajo soporte'},detail:'La vela de 1 minuto formó una mecha bajo el mínimo de ruptura y el precio sigue debajo del soporte. Confirmación temprana intrabar: puede cambiar antes del cierre.'};
 }
 return{phase:'possible',stage:3,direction:'DOWN',entry:null,stop:null,target:null,support,trigger:last.low,latestEvent,detail:'La vela cerrada perdió el soporte y las medias. POSIBLE DOWN; esperando una mecha por debajo del mínimo de ruptura. La confirmación temprana solo aparece mientras el precio permanezca bajo el soporte.'};
}
function analyzeBounceFlip(allCandles,bounce){
 const bars=(Array.isArray(allCandles)?allCandles:[]).filter(b=>[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite)).slice(0,-1),wait={phase:'wait',label:'VIGILANDO · rebote y posible giro',direction:null,entry:null,stop:null,target:null,detail:'La subida, el objetivo y cualquier giro se evalúan con las velas cerradas de este activo.'};
 if(bars.length<12)return{...wait,detail:'Reuniendo velas cerradas para analizar el rebote y un posible cambio de dirección.'};
 if(!bounce?.candidate){const impulse=analyzeImpulseReversalDown(bars);return impulse||{...wait,detail:'No hay un rebote propio ni un impulso alcista reciente con ruptura bajista confirmada que se pueda seguir.'};}
 const {md,atr}=indicators(bars),lastIndex=bars.length-1,last=bars[lastIndex],candidateIndex=bars.findIndex(x=>x.time===bounce.candidate.time),a=atr[lastIndex];
 if(candidateIndex<0||!(a>0)||lastIndex-candidateIndex>15){const impulse=analyzeImpulseReversalDown(bars);return impulse||{...wait,detail:'El patrón de rebote ya no pertenece a la ventana reciente de 15 velas; esperando una nueva configuración.'};}
 const targetReached=bounce.phase==='target',targetIndex=targetReached?bars.findIndex(x=>x.time===bounce.exit?.time):-1,entryIndex=bounce.phase==='active'?bars.findIndex(x=>x.time===bounce.latestEvent?.time):-1;
 const watchFrom=targetReached?Math.max(targetIndex,candidateIndex):Math.max(entryIndex>=0?entryIndex:candidateIndex,candidateIndex),prior=bars.slice(Math.max(watchFrom+1,lastIndex-3),lastIndex),support=prior.length?Math.min(...prior.map(x=>x.low)):NaN;
 const body=Math.max(0,last.open-last.close),bearishBreak=lastIndex>watchFrom&&prior.length>=2&&last.close<last.open&&last.close<support&&last.close<md[lastIndex]&&md[lastIndex]<md[Math.max(0,lastIndex-2)]&&body>=a*.2;
 if(bearishBreak){const entry=last.close,stop=Math.max(...bars.slice(Math.max(watchFrom,lastIndex-3),lastIndex+1).map(x=>x.high))+a*.12,risk=stop-entry;if(risk>0){const priorUpConfirmed=['active','target','stop'].includes(bounce.phase);return{phase:'confirmed',label:targetReached?'OBJETIVO UP TOCADO · DESPUÉS GIRO DOWN':'OBJETIVO UP NO ALCANZADO · CAMBIO DOWN CONFIRMADO',direction:'DOWN',entry,stop,target:Math.max(.01,entry-risk*1.5),detail:targetReached?'El rebote alcanzó su objetivo; después, una vela cerrada rompió soporte y confirmó giro DOWN.':priorUpConfirmed?'El rebote UP no llegó al objetivo; una vela cerrada perdió el soporte y confirmó cambio DOWN.':'El rebote UP no se confirmó; una vela cerrada rompió soporte. El objetivo UP no llegó a activarse.'}}
 }
 if(targetReached)return{phase:'target',label:'OBJETIVO UP TOCADO · VIGILANDO GIRO',direction:'UP',entry:bounce.entry,stop:bounce.stop,target:bounce.target,detail:'El objetivo UP se alcanzó. El plan queda cerrado; la bajada posterior solo se marcará como giro DOWN si una vela cerrada rompe soporte.'};
 if(bounce.phase==='active')return{phase:'active',label:'REBOTE UP CONFIRMADO · OBJETIVO PENDIENTE',direction:'UP',entry:bounce.entry,stop:bounce.stop,target:bounce.target,detail:'El rebote UP sigue activo y todavía no llegó al objetivo. Vigilaré un cierre bajo el soporte; si ocurre, indicaré objetivo no alcanzado y posible cambio DOWN.'};
 if(bounce.phase==='setup')return{phase:'setup',label:'REBOTE UP EN ESPERA · SIN ENTRADA',direction:'UP',entry:null,stop:bounce.stop,target:bounce.target,detail:'Hay una mecha candidata, pero todavía no cerró la vela de confirmación UP. El objetivo aún no se considera iniciado; si se rompe el mínimo, se buscará confirmación DOWN.'};
 if(bounce.phase==='stop'||bounce.phase==='invalid')return{phase:'invalid',label:'REBOTE UP INVALIDADO · ESPERANDO CONFIRMACIÓN DOWN',direction:'DOWN',entry:null,stop:bounce.stop,target:null,detail:'El plan UP quedó invalidado. Solo cambiará a DOWN confirmado cuando una vela cerrada rompa el soporte reciente y la EMA 9 acompañe.'};
 return wait;
}
 function comboPatternLeg(symbol){const snap=state[symbol];if(snap.dataError)return{ready:false,ok:false,text:symbol+': datos desactualizados'};if(snap.marketError)return{ready:false,ok:false,text:symbol+': Kalshi limitado; patrón pausado'};const candles=snap.patternCandles||[],m=snap.market,live=price(symbol),strike=Number(String(m?.floor_strike??'').replace(/[$,]/g,'')),opened=Date.parse(m?.open_time||'');if(!Number.isFinite(live)||!Number.isFinite(strike)||!Number.isFinite(opened))return{ready:false,ok:false,text:symbol+': esperando contrato y velas'};const now=Date.now(),bars=candles.filter(b=>Number.isFinite(b.time)&&b.time>=opened&&b.time+60000<=now-3000&&[b.open,b.high,b.low,b.close].every(Number.isFinite));if(now-opened<180000)return{ready:false,ok:false,text:symbol+': esperando 3 min de contrato'};if(bars.length<7)return{ready:false,ok:false,text:symbol+': reuniendo velas cerradas'};const last=bars.at(-1),range=Math.max(last.high-last.low,1e-9),body=Math.abs(last.close-last.open)/range,closePosition=(last.close-last.low)/range;if(symbol==='BTC'){const prior=bars.slice(-6,-1),localHigh=Math.max(...prior.map(b=>b.high)),breakout=last.close>localHigh&&last.close>last.open&&body>=.45&&closePosition>=.7,above=live>strike,ok=breakout&&above;return{ready:true,ok,move:(live/strike-1)*100,text:ok?'BTC: vela 1m verde rompió el máximo local y spot está sobre el strike':`BTC: ${breakout?'ruptura de vela, esperando sostener sobre el strike':'esperando vela verde que rompa el máximo local'}`}}const swing=bars.slice(-7,-3),recent=bars.slice(-3),priorSwingHigh=Math.max(...swing.map(b=>b.high)),recentHigh=Math.max(...recent.map(b=>b.high)),redBars=recent.filter(b=>b.close<b.open).length,lastSupport=Math.min(...recent.slice(0,2).map(b=>b.low)),rejection=recentHigh<priorSwingHigh&&redBars>=2&&last.close<lastSupport,below=live<strike,ok=rejection&&below;return{ready:true,ok,move:(live/strike-1)*100,text:ok?'ETH: rebote rechazado, máximos menores y ruptura bajista de soporte':`ETH: ${rejection?'rechazo bajista, esperando seguir bajo el strike':'esperando rechazo del rebote y ruptura del soporte'}`}}
 function comboLegScore(symbol,direction){const snap=state[symbol],m=snap.market,barsRaw=snap.patternCandles||snap.candles||[],opened=Date.parse(m?.open_time||''),now=Date.now(),live=price(symbol),strike=Number(String(m?.floor_strike??'').replace(/[$,]/g,'')),closed=barsRaw.filter(b=>Number.isFinite(b.time)&&b.time>=opened&&b.time+60000<=now-2500&&[b.open,b.high,b.low,b.close].every(Number.isFinite));if(snap.dataError||snap.marketError||!Number.isFinite(opened)||!Number.isFinite(live)||!Number.isFinite(strike)||closed.length<8||now-(snap.dataUpdatedAt||0)>35000)return{ready:false,score:0,max:6,evidence:'datos/velas incompletos'};const bars=closed.slice(-15),closes=bars.map(b=>b.close),e9=ema(closes,9),e21=ema(closes,21),last=bars.at(-1),recent5=bars.slice(-5),recent6=bars.slice(-6),prior3=recent6.slice(0,3),last3=recent6.slice(3),isDown=direction==='DOWN',d=isDown?-1:1,emaTrend=isDown?(e9.at(-1)<e21.at(-1)&&e9.at(-1)<e9.at(-3)):(e9.at(-1)>e21.at(-1)&&e9.at(-1)>e9.at(-3)),colorCount=recent5.filter(b=>isDown?b.close<b.open:b.close>b.open).length,candleBias=colorCount>=3,movePct=(last.close/bars.at(-6).close-1)*100,move=Math.abs(movePct)>=.025&&Math.sign(movePct)===d,avgRange=recent5.reduce((sum,b)=>sum+(b.high-b.low),0)/recent5.length,moveValid=move&&Math.abs(last.close-bars.at(-6).close)>=avgRange*.35,mean=(arr,key)=>arr.reduce((sum,b)=>sum+b[key],0)/arr.length,lowerStructure=mean(last3,'high')<mean(prior3,'high')&&mean(last3,'low')<mean(prior3,'low'),higherStructure=mean(last3,'high')>mean(prior3,'high')&&mean(last3,'low')>mean(prior3,'low'),breakLevel=isDown?last.close<Math.min(...bars.slice(-6,-1).map(b=>b.low)):last.close>Math.max(...bars.slice(-6,-1).map(b=>b.high)),structure=isDown?(lowerStructure||breakLevel):(higherStructure||breakLevel),previous=bars.at(-2),prior=bars.slice(-7,-2),priorLow=prior.length?Math.min(...prior.map(b=>b.low)):NaN,priorHigh=prior.length?Math.max(...prior.map(b=>b.high)):NaN,falseBreakout=prior.length===5&&(isDown?(previous.close<priorLow&&last.close>=priorLow):(previous.close>priorHigh&&last.close<=priorHigh)),lastRange=Math.max(last.high-last.low,1e-9),lastBody=Math.abs(last.close-last.open),lastClosePos=(last.close-last.low)/lastRange,oppositeCandle=isDown?last.close>last.open:last.close<last.open,strongOpposite=oppositeCandle&&lastBody/lastRange>=.62&&(isDown?lastClosePos>=.76:lastClosePos<=.24),fakeout=falseBreakout||strongOpposite,spotStrike=isDown?live<strike:live>strike,flow=snap.tradeFlow||{},flowValid=flow.fresh===true&&Number.isFinite(Number(flow.buy_share))&&Number(flow.trade_count)>=5,flowAligned=flowValid&&(isDown?Number(flow.buy_share)<=.45:Number(flow.buy_share)>=.55),checks=[emaTrend,candleBias,moveValid,structure,spotStrike,flowAligned],score=checks.filter(Boolean).length,hasImpulse=moveValid||structure,moveShown=(live/strike-1)*100,evidence=[emaTrend?'EMA alineada':'EMA opuesta',colorCount+'/5 velas '+(isDown?'rojas':'verdes'),(movePct>=0?'+':'')+movePct.toFixed(3)+'% en 5 velas',structure?'estructura alineada':'estructura sin romper',spotStrike?'spot '+(isDown?'debajo':'encima')+' del strike':'spot contra el strike',flowValid?(flowAligned?'flujo taker alineado':'flujo taker contrario'):'flujo no disponible',fakeout?'ruptura falsa/vela contraria · DESCARTADO':'sin rechazo contrario inmediato'];return{ready:true,score,max:6,checks:{emaTrend,candleBias,move:moveValid,structure,spotStrike,flowAligned,flowValid,fakeout},hasImpulse,movePct,moveFromStrike:moveShown,lastTime:last.time,scoreText:score+'/6 · '+evidence.join(' · '),candidate:score>=3&&hasImpulse&&!fakeout,confirmed:score>=4&&hasImpulse&&!fakeout}}
 function analyzeEthFailedRebound(allCandles){
  const bars=(Array.isArray(allCandles)?allCandles:[]).filter(b=>[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite)).slice(0,-1),wait={phase:'wait',entry:null,stop:null,target:null,text:'Esperando una caída marcada y un rebote de ETH.'};
  if(bars.length<14)return{...wait,text:'Reuniendo velas cerradas de 1 minuto para ETH.'};
  const ema9=ema(bars.map(b=>b.close),9),atr=indicators(bars).atr,from=Math.max(4,bars.length-9),last=bars.length-1;let found=null;
  for(let i=from;i<=last;i++){
    const prior=bars.slice(Math.max(0,i-4),i),b=bars[i],a=atr[i];if(prior.length<3||!(a>0))continue;
    const reds=prior.filter(x=>x.close<x.open).length,drop=prior[0].close-Math.min(...prior.map(x=>x.low)),green=b.close>b.open,body=b.close-b.open;
    if(reds<2||drop<a*.65||!green||body<a*.2||b.close<=ema9[i]||b.close<=prior[prior.length-1].high)continue;
    const support=Math.min(...prior.map(x=>x.low)),stop=b.high+a*.12,age=last-i;if(age>6)continue;
    const after=bars.slice(i+1),invalid=after.some(x=>x.close>stop);if(invalid)continue;
    const failed=after.some((x,j)=>x.close<ema9[i+1+j]&&x.close<b.close)&&after.every(x=>x.close<=b.high),broke=bars[last].close<support&&bars[last].close<bars[last].open;
    if(broke){const entry=bars[last].close,risk=stop-entry;if(risk>0)found={phase:'confirmed',entry,stop,target:Math.max(.01,entry-risk*1.5),trigger:support,time:bars[last].time,text:'ETH cerró una vela roja bajo la base del rebote. Continuación DOWN confirmada en velas.'}}
    else if(failed){const risk=stop-support;found={phase:'setup',entry:support,stop,target:Math.max(.01,support-risk*1.5),trigger:support,time:b.time,text:'El rebote perdió la EMA 9 y no superó su máximo. Esperar un cierre rojo por debajo de '+usd(support)+' para confirmar DOWN.'}}
    else found={phase:'watch',entry:support,stop,target:Math.max(.01,support-(stop-support)*1.5),trigger:support,time:b.time,text:'Rebote detectado tras la caída; todavía no se demuestra que falló. No confirma DOWN.'};
  }
  if(found?.phase==='confirmed')return found;
  // Ruta alternativa: continuación bajista directa, aunque no haya ocurrido el rebote
  // exacto que exige el patrón anterior. Solo usa velas cerradas y exige estructura + EMA.
  const recent=bars.slice(-5),n=bars.length-1,atrNow=atr[n],emaFalling=ema9[n]<ema9[n-2]&&ema9[n-1]<ema9[n-2];
  if(recent.length===5&&atrNow>0&&emaFalling){
    const last=recent.at(-1),prior=recent.slice(-4,-1),last3=recent.slice(-3),redCount=last3.filter(x=>x.close<x.open).length;
    const support=Math.min(...prior.map(x=>x.low)),range=Math.max(last.high-last.low,1e-9),body=(last.open-last.close)/range;
    const bearishStructure=redCount>=2&&last.close<ema9[n]&&last.close<recent.at(-2).close;
    if(bearishStructure){
      const broken=last.close<support&&last.close<last.open&&body>=.35,nearSupport=last.close>=support&&last.close-support<=atrNow*.35;
      const stop=Math.max(...recent.slice(-3).map(x=>x.high))+atrNow*.12;
      if(broken){const entry=last.close,risk=stop-entry;if(risk>0)return{phase:'confirmed',pattern:'momentum',entry,stop,target:Math.max(.01,entry-risk*1.5),trigger:support,time:last.time,text:'ETH: continuación bajista directa; EMA 9 descendente y vela cerrada rompió soporte.'}}
      if(nearSupport&&stop>support){const risk=stop-support;return{phase:'setup',pattern:'momentum',entry:support,stop,target:Math.max(.01,support-risk*1.5),trigger:support,time:last.time,text:'ETH: continuación bajista en desarrollo; EMA 9 descendente. Esperar cierre bajo el soporte para confirmar.'}}
    }
  }
  return found||{...wait,text:'No aparece ahora una caída con rebote fallido ni una continuación bajista confirmada en las velas cerradas de ETH.'};
 }
 function analyzeFakeoutFilter(s){const snap=state[s],bars=(snap.patternCandles||snap.candles||[]).slice(0,-1);if(bars.length<12)return null;const last=bars.at(-1),prev=bars.at(-2),recent=bars.slice(-11,-1),prior=bars.slice(-12,-2);if(recent.length<10||prior.length<10)return null;const highOf=rows=>Math.max(...rows.map(x=>x.high)),lowOf=rows=>Math.min(...rows.map(x=>x.low)),recentHigh=highOf(recent),recentLow=lowOf(recent),priorHigh=highOf(prior),priorLow=lowOf(prior);let event=null;const make=(bar,direction,level,classification,detail)=>({event_key:s+'|'+direction+'|'+bar.time,direction,level,classification,candle_time:bar.time,candle:bar,detail});if(last.high>recentHigh&&last.close<=recentHigh)event=make(last,'UP',recentHigh,'FALSE_BREAKOUT','La vela superó el máximo reciente, pero cerró de vuelta debajo.');if(last.low<recentLow&&last.close>=recentLow)event=make(last,'DOWN',recentLow,'FALSE_BREAKOUT','La vela perforó el mínimo reciente, pero cerró de vuelta arriba.');if(prev.close>priorHigh){if(last.close<=priorHigh)event=make(prev,'UP',priorHigh,'FALSE_BREAKOUT','El cierre siguiente volvió debajo del nivel roto.');else{const flow=snap.tradeFlow||{},volumes=bars.slice(-22,-2).map(x=>Number(x.volume)).filter(x=>Number.isFinite(x)&&x>0).sort((a,b)=>a-b),median=volumes.length?volumes[Math.floor(volumes.length/2)]:0,enough=flow.fresh&&flow.trade_count>=5&&median>0&&flow.total_qty>=median*.12;if(enough&&flow.buy_share>=.60)event=make(prev,'UP',priorHigh,'FLOW_CONFIRMED','Dos cierres sostuvieron la ruptura y las compras taker ejecutadas superaron el filtro.');else if(flow.fresh)event=make(prev,'UP',priorHigh,'NO_FLOW','El precio sostuvo dos cierres, pero las compras ejecutadas no alcanzaron el filtro.');else event=make(prev,'UP',priorHigh,'PENDING','Dos cierres sostienen el nivel; falta un flujo de operaciones actualizado.')}}else if(prev.close<priorLow){if(last.close>=priorLow)event=make(prev,'DOWN',priorLow,'FALSE_BREAKOUT','El cierre siguiente volvió arriba del nivel roto.');else{const flow=snap.tradeFlow||{},volumes=bars.slice(-22,-2).map(x=>Number(x.volume)).filter(x=>Number.isFinite(x)&&x>0).sort((a,b)=>a-b),median=volumes.length?volumes[Math.floor(volumes.length/2)]:0,enough=flow.fresh&&flow.trade_count>=5&&median>0&&flow.total_qty>=median*.12;if(enough&&flow.buy_share<=.40)event=make(prev,'DOWN',priorLow,'FLOW_CONFIRMED','Dos cierres sostuvieron la ruptura y las ventas taker ejecutadas superaron el filtro.');else if(flow.fresh)event=make(prev,'DOWN',priorLow,'NO_FLOW','El precio sostuvo dos cierres, pero las ventas ejecutadas no alcanzaron el filtro.');else event=make(prev,'DOWN',priorLow,'PENDING','Dos cierres sostienen el nivel; falta un flujo de operaciones actualizado.')}}if(!event&&last.close>recentHigh&&prev.close<=recentHigh)event=make(last,'UP',recentHigh,'PENDING','Primer cierre sobre resistencia; falta otro cierre y compras ejecutadas.');if(!event&&last.close<recentLow&&prev.close>=recentLow)event=make(last,'DOWN',recentLow,'PENDING','Primer cierre bajo soporte; falta otro cierre y ventas ejecutadas.');return event}
 function brainRead(symbol){const snap=state[symbol],bars=(snap.patternCandles||[]).filter(x=>Number.isFinite(x.close)),p=yesProbability(snap.market);if(bars.length<22||!Number.isFinite(p)||snap.dataError||snap.marketError)return null;const closed=bars.slice(0,-1),closes=closed.map(x=>x.close),last=closed.at(-1),e9=ema(closes.slice(-30),9).at(-1),e21=ema(closes.slice(-40),21).at(-1),recent=closes.slice(-6),move=recent.length>1?recent.at(-1)-recent[0]:0;const cues=[];cues.push(p>=.5?'UP':'DOWN');cues.push(e9>=e21?'UP':'DOWN');cues.push(move>=0?'UP':'DOWN');cues.push(last.close>=last.open?'UP':'DOWN');const flow=snap.tradeFlow,buy=Number(flow?.buy_usd),sell=Number(flow?.sell_usd);if(Number.isFinite(buy)&&Number.isFinite(sell)&&buy+sell>0)cues.push(buy>=sell?'UP':'DOWN');const counts={UP:cues.filter(x=>x==='UP').length,DOWN:cues.filter(x=>x==='DOWN').length},direction=counts.UP>=counts.DOWN?'UP':'DOWN',confidence=Math.round(counts[direction]/cues.length*100),m=snap.market,open=Date.parse(m?.open_time||''),close=Date.parse(m?.close_time||''),elapsed=Date.now()-open,phase=elapsed<300000?'early':elapsed<600000?'mid':'late',pattern=patternCache[symbol],patternDir=pattern?.plan?.direction||pattern?.direction||null,tag=String(pattern?.label||pattern?.plan?.label||'sin patrón').slice(0,100);return{direction,confidence,p,counts,cues,phase,elapsed,open,close,market:m,pattern,patternDir,tag,bar:last,move,signalCandles:closed.slice(-24)} }

const results={};const now=Date.now();
for(const s of ["BTC","ETH"]){
 const d=data[s];if(!d||d.error){results[s]={reason:d?.error||"Sin datos",ready:false};continue}
 const bars=(d.signalCandles||d.candles||[]).slice(-90),m=d.market,stamp=Date.parse(d.marketUpdatedAt),open=Date.parse(m?.open_time),close=Date.parse(m?.close_time),p=yesProbability(m);
 if(d.marketError||!Number.isFinite(stamp)||now-stamp>15000||stamp>now+2000||!Number.isFinite(p)||!Number.isFinite(open)||!Number.isFinite(close)||open>now||close<=now||!m?.ticker||!Number.isFinite(d.price)||d.price<=0){results[s]={ready:false,reason:d.marketError||"Cotización no vigente"};continue}
 if(bars.length<26||bars.some((b,i)=>![b.time,b.open,b.high,b.low,b.close,b.volume].every(Number.isFinite)||b.low<=0||b.high<Math.max(b.open,b.close)||b.low>Math.min(b.open,b.close)||b.volume<0||(i&&b.time-bars[i-1].time!==60000))||bars.at(-1).time>now||now-bars.at(-1).time>=60000){results[s]={ready:false,reason:"Velas recientes incompletas o discontinuas"};continue}
 const rawFlow=d.tradeFlow?.fresh?d.tradeFlow:null,flow=rawFlow&&rawFlow.trade_count>=5&&Number.isFinite(rawFlow.buy_share)&&rawFlow.buy_share>=0&&rawFlow.buy_share<=1?rawFlow:null;
 state[s]={...d,tradeFlow:flow,patternCandles:bars,candles:bars};
 const last=bars.at(-2).time,pat=analyzePattern(bars),bounce=analyzeSupportBounce(bars),fresh=analyzeFreshBounce(bars),weak=analyzeWeakReboundDown(bars),wick=analyzeImpulseWickDown(bars),flip=analyzeBounceFlip(bars,bounce),turn=analyzeTurnReference(bars,s),cont=analyzeContinuation(bars,p,null),eth=s==="ETH"?analyzeEthFailedRebound(bars):null;
 patternCache[s]=pat;const brain=brainRead(s),fake=analyzeFakeoutFilter(s);
 const candidates=[],rejected=[],shadowRejects=[];
 const add=(name,dir,plan,time)=>{
  const deny=why=>{rejected.push({name,reason:why});shadowRejects.push({name,dir,time,reason:why});};
  if(!["UP","DOWN"].includes(dir)||!Number.isFinite(time)||![plan.entry,plan.stop,plan.target].every(Number.isFinite))return deny("Plan incompleto");
  if(time<last-120000||time<open||time>bars.at(-1).time)return deny("Confirmación fuera de las 3 velas recientes o del contrato");
  const side=dir==="UP"?1:-1,risk=side*(plan.entry-plan.stop);
  if(risk<=0||side*(plan.target-plan.entry)<=0||side*(d.price-plan.stop)<=0||side*(plan.target-d.price)<=0)return deny("Objetivo alcanzado o estructura invalidada");
  if(side*(d.price-plan.entry)>.75*risk)return deny("Movimiento demasiado avanzado");
  candidates.push({name,dir,time,spotStop:plan.stop,spotTarget:plan.target});
 };
 if(pat.plan?.phase==="position"&&pat.latestEvent?.type==="entry")add("Ruptura y retroceso",pat.plan.direction,pat.plan,pat.latestEvent.time);
 if(bounce.phase==="active")add("Rebote en soporte", "UP",bounce,bounce.latestEvent?.time);
 if(fresh.phase==="confirmed")add("Nuevo rebote","UP",fresh,fresh.lastClosedTime);
 if(weak.phase==="confirmed")add("Rebote débil / soporte roto","DOWN",weak,weak.latestEvent?.time);
 if(flip.phase==="confirmed")add("Giro tras rebote","DOWN",flip,last);
 if(wick.phase==="early")add("Impulso y mecha intrabar","DOWN",wick,wick.latestEvent?.time);
 if(eth?.phase==="confirmed")add("ETH continuación bajista","DOWN",eth,eth.time);
 // A symmetrical confirmed-candle momentum route; no forced retest or EMA crossover.
 const closed=bars.slice(0,-1),cb=closed.at(-1),prior=closed.slice(-4,-1),atr=indicators(closed).atr.at(-1);
 if(atr>0){
  const side=Math.sign(cb.close-cb.open),range=cb.high-cb.low,dir=side===1?"UP":"DOWN",level=side===1?Math.max(...prior.map(x=>x.high)):Math.min(...prior.map(x=>x.low));
  const breakout=side!==0&&range>0&&Math.abs(cb.close-cb.open)>=Math.max(.5*range,.35*atr)&&side*(cb.close-level)>.05*atr&&side*(cb.close-level)<=2*atr&&(side===1?cb.high-cb.close:cb.close-cb.low)<=.3*range;
  const continuity=side!==0&&cont.technical&&cont.direction===dir&&side*(cb.close-prior.at(-1).close)>.1*atr;
  if(breakout||continuity){const stop=side===1?Math.min(cb.low,...prior.slice(-2).map(x=>x.low))-.15*atr:Math.max(cb.high,...prior.slice(-2).map(x=>x.high))+.15*atr;const risk=side*(cb.close-stop),target=cb.close+side*risk*1.5;if(risk>0&&risk<=3.5*atr&&target>0)add(breakout?"Impulso temprano":"Continuación confirmada",dir,{entry:cb.close,stop,target},cb.time);else {rejected.push({name:"Continuación/impulso",reason:"Stop estructural demasiado distante"});shadowRejects.push({name:breakout?"Impulso temprano":"Continuación confirmada",dir,time:cb.time,reason:"Stop estructural demasiado distante"});}}
  if(turn.phase==="confirmed"){const stop=Math.min(...closed.slice(-5).map(x=>x.low))-.15*atr,risk=cb.close-stop;if(risk>0&&risk<=3.5*atr)add("Giro visual confirmado","UP",{entry:cb.close,stop,target:cb.close+1.5*risk},cb.time);}
 }
 const bid=Number(m.yes_bid_dollars),ask=Number(m.yes_ask_dollars);
 const diagnostic={pat:pat.label,bounce:bounce.label,fresh:fresh.label,weak:weak.phase,wick:wick.phase,flip:flip.label,turn:turn.phase,continuation:cont.label,brain:brain?.direction,agreement:brain?.confidence,flow:flow?.buy_share??null,flowCount:rawFlow?.trade_count??0,fakeout:fake?.classification||null};
 let reason="Esperando confirmación técnica reciente",chosen=null;
 const valid=[];
 for(const c of candidates){
  const cost=c.dir==="UP"?ask:1-bid,sideP=c.dir==="UP"?p:1-p;
  const aligned=!!flow&&(c.dir==="UP"?flow.buy_share>=.55:flow.buy_share<=.45);
  const opposed=!!flow&&(c.dir==="UP"?flow.buy_share<=.45:flow.buy_share>=.55);
  const technical=brain?.cues.slice(1,4).filter(x=>x===c.dir).length??0;
  const intrabar=c.name==="Impulso y mecha intrabar";
  const cheapEarly=(intrabar||c.name==="Rebote débil / soporte roto")&&cost<=.22&&technical===3&&aligned;
  let why=null;
  if(![bid,ask,cost].every(Number.isFinite)||bid<0||ask>1||ask<bid||ask-bid>.12)why="Cotización o spread fuera de rango";
  else if(cost<.15||cost>.65)why="Precio del contrato fuera de 15–65¢";
  else if(close-now<90000)why="Menos de 90 segundos para cierre";
  else if(fake?.classification==="FALSE_BREAKOUT"&&fake.direction===c.dir)why="Ruptura falsa detectada";
  else if(opposed)why="Flujo ejecutado contrario";
  else if(intrabar&&!aligned)why="Mecha intrabar exige flujo alineado";
  else if(brain?.direction!==c.dir||brain.confidence<60||technical<2)why="Consenso técnico insuficiente (60% y 2/3 señales)";
  else if(!aligned&&technical!==3)why="Flujo neutro/escaso: se requieren 3/3 señales técnicas";
  else if(sideP<.50&&!(technical===3&&aligned&&sideP>=.45)&&!cheapEarly)why="Dirección aún no respaldada por Kalshi";
  if(why){rejected.push({name:c.name,reason:why});shadowRejects.push({...c,reason:why});}
  else valid.push({...c,score:brain.confidence+technical*5+(aligned?8:0),ask:cost,bid:c.dir==="UP"?bid:1-ask,asset:s,ticker:m.ticker,close});
 }
 if(valid.length&&new Set(valid.map(c=>c.dir)).size===1){valid.sort((a,b)=>b.score-a.score||b.time-a.time);chosen={...valid[0],reason:valid.map(v=>v.name).join(" + ")+(flow?"":" · confirmación técnica sin flujo suficiente")};reason=chosen.reason}
 else if(valid.length){reason="Patrones contrapuestos; esperar";for(const c of valid)shadowRejects.push({...c,reason});}
 else if(rejected.length)reason=rejected.map(x=>x.name+": "+x.reason).slice(0,3).join(" · ");
 else if(!flow)reason="Flujo ejecutado insuficiente o desactualizado; sin confirmación técnica alternativa";
 results[s]={ready:true,price:d.price,ticker:m.ticker,close,p,bid,ask,reason,diagnostic,chosen,candidates:candidates.map(c=>c.name),rejected};
 Object.defineProperty(results[s],"shadowRejects",{value:shadowRejects});
}
let combo=null;if(state.BTC&&state.ETH){const b=results.BTC,e=results.ETH;if(b.close===e.close){const a=comboPatternLeg("BTC"),z=comboPatternLeg("ETH"),down=comboLegScore("BTC","DOWN"),up=comboLegScore("ETH","UP");combo={upDown:!!(a.ok&&z.ok),downUp:!!(down.confirmed&&up.confirmed),detail:[a.text,z.text,down.scoreText,up.scoreText]}}}
return {assets:results,combo};
}

// Exact Scanner B pattern detector from the Kaichi shadow study.
const scannerBHi=rows=>Math.max(...rows.map(b=>b.high));
const scannerBLo=rows=>Math.min(...rows.map(b=>b.low));
const scannerBSum=rows=>rows.reduce((a,b)=>a+b,0);
const scannerBTouch=(b,l,h,t=0)=>b.low<=h+t&&b.high>=l-t;
function scannerBPatterns(raw,now){
 if(!Array.isArray(raw))return null;
 const minute=60000,bars=raw.filter(b=>b?.time+minute<=now).slice(-36);
 if(bars.length!==36||bars.some((b,i)=>![b.time,b.open,b.high,b.low,b.close,b.volume].every(Number.isFinite)||b.time%minute||b.low<=0||b.high<Math.max(b.open,b.close)||b.low>Math.min(b.open,b.close)||b.volume<0||(i&&b.time!==bars[i-1].time+minute)))return null;
 const n=bars.length-1,last=bars[n],closedAt=last.time+minute;
 if(now-closedAt>55000)return null;
 const atr=scannerBSum(bars.slice(1,19).map((b,i)=>Math.max(b.high-b.low,Math.abs(b.high-bars[i].close),Math.abs(b.low-bars[i].close))))/18;
 if(!Number.isFinite(atr)||atr<=0)return null;
 const up=(b,k=.32)=>b.close-b.open>=k*atr&&(b.close-b.open)>=.42*(b.high-b.low);
 const down=(b,k=.32)=>b.open-b.close>=k*atr&&(b.open-b.close)>=.42*(b.high-b.low);
 const pivot=(i,dir)=>i>=2&&i+2<n&&[i-2,i-1,i+1,i+2].every(j=>dir===1?bars[i].high>bars[j].high:bars[i].low<bars[j].low);
 const flag=(pattern,direction)=>({pattern,direction,closedAt});
 const results=[];
 // A three-candle FVG is known only at the close of i+1.
 for(let i=n-3;i>=n-9;i--){
   const prior=bars.slice(i-6,i), swing=bars[i], a=bars[i-1], c=bars[i+1], retest=bars.slice(i+2,n);
   const support=scannerBLo(prior), resistance=scannerBHi(prior);
   const bearishBos=down(swing,.75)&&swing.close<support-.12*atr;
   const bullishBos=up(swing,.75)&&swing.close>resistance+.12*atr;
   if(bearishBos&&a.close>a.open&&a.low>c.high+.08*atr){
     const high=scannerBHi(bars.slice(i-4,i+1)),low=Math.min(swing.low,c.low),distance=high-low;
     const f1=low+.618*distance,f2=low+.786*distance;
     const touchedFib=retest.some(b=>scannerBTouch(b,f1,f2));
     const touchedFvg=retest.some(b=>scannerBTouch(b,c.high,a.low));
     if(distance>=1.5*atr&&touchedFib&&touchedFvg&&down(last)&&last.close<Math.min(support,f1,bars[n-1].close)-.10*atr&&scannerBHi(retest)<high+.15*atr)results.push(flag('breaker','DOWN'));
   }
   if(bullishBos&&c.low>a.high+.08*atr){
     for(let sw=i-1;sw>=i-4;sw--){
       const sweep=bars[sw],equal=[];
       for(let p=sw-3;p>=sw-12;p--)if(pivot(p,-1))equal.push(p);
       const found=equal.some((x,j)=>equal.slice(j+1).some(y=>x-y>=3&&Math.abs(bars[x].low-bars[y].low)<=.30*atr&&sweep.low<Math.min(bars[x].low,bars[y].low)-.16*atr&&sweep.close>Math.max(bars[x].low,bars[y].low)&&scannerBLo(bars.slice(y+1,sw))>=Math.min(bars[x].low,bars[y].low)-.15*atr));
       if(found&&retest.some(b=>scannerBTouch(b,a.high,c.low,.04*atr))&&scannerBLo(retest)>a.high-.35*atr&&up(last)&&last.close>Math.max(c.low,bars[n-1].high)+.08*atr){results.push(flag('sweep','UP'));break;}
     }
   }
   if(bearishBos){
     const ceiling=scannerBHi(bars.slice(i-12,i-5));
     // Last rising candle forms the supply zone after the lower high; a test
     // is not an entry. The next close must clear the rejection candle's low.
     const reject=bars[n-1];
     if(a.close>a.open&&a.high<ceiling-.20*atr&&a.high>support+.30*atr&&scannerBTouch(reject,a.open,a.high)&&reject.close<a.open&&reject.high-Math.max(reject.close,reject.open)>=.18*atr&&scannerBHi(retest)<=a.high+.30*atr&&down(last)&&last.close<Math.min(support,reject.low)-.10*atr)results.push(flag('supply','DOWN'));
   }
 }
 if(up(last,.45)){
   doublePattern: for(let p2=n-6;p2>=n-14;p2--){
    if(!pivot(p2,-1))continue;
    for(let p1=p2-4;p1>=Math.max(2,p2-12);p1--){
     if(!pivot(p1,-1)||Math.abs(bars[p1].low-bars[p2].low)>.35*atr)continue;
     const floor=Math.min(bars[p1].low,bars[p2].low);
     if(scannerBLo(bars.slice(p1,p2+1))<floor||scannerBLo(bars.slice(p2+1,n))<floor-.15*atr)continue;
     const neck=scannerBHi(bars.slice(p1+1,p2));
     if(neck-floor<1.2*atr||last.close<neck+.15*atr||last.close<bars[n-1].high+.05*atr)continue;
     const first=bars.findIndex((b,i)=>i>=p2+2&&i<=n-2&&b.close>neck+.10*atr&&up(b,.32));
     if(first<0)continue;
     const pull=bars.slice(first+1,n);
     if(pull.some(b=>b.close<neck-.05*atr)&&scannerBLo(pull)>=neck-(neck-floor)*.45&&bars[n-1].close<=neck+.10*atr){results.push(flag('double','UP'));break doublePattern;}
    }
   }
 }
 // Deterministic dedup by pattern and no simulated entry on opposing matches.
 const matches=[...new Map(results.map(r=>[r.pattern,r])).values()];
 return {matches,closedAt};
}

/* Standalone adapter. The panelAnalysis implementation above is unchanged. */
if (require.main === module) {
  const {data, now, mode, bars} = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
  if (!Number.isSafeInteger(now) || Math.abs(Date.now()-now)>10000) {
    process.stdout.write(JSON.stringify({assets:{}}));
  } else if (mode === "eth-breaker") {
    const scan=scannerBPatterns(bars,now);
    const matches=scan?.matches ?? [];
    const onlyDown=matches.length && matches.every(s=>s.direction==="DOWN");
    const breaker=onlyDown && matches.find(s=>s.pattern==="breaker");
    process.stdout.write(JSON.stringify(breaker || null));
  } else {
    Date.now=()=>now;
    process.stdout.write(JSON.stringify(panelAnalysis(data)));
  }
}

