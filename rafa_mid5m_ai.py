"""Independent BTC MID_5M research classifier; no order or transport API."""
import json, math, time, logging, statistics
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import requests

VERSION="rafa-mid5m-own-ai-v1"
BOOT=time.time()
LOG=logging.getLogger("rafa-mid5m-ai")
PRIOR=(.85,.65,1.0,.40,.35,1.20,.75,.48,.40)
NAMES=("ema9","closed_momentum","current_spot_flow","previous_spot_flow","previous_close","kalshi_mid","kalshi_path","kalshi_trade_flow","pattern")
POOL=None
JOBS={}
CB="https://api.exchange.coinbase.com"
KR="https://api.kraken.com/0/public"
def number(v):
    try:
        x=float(v)
        return x if math.isfinite(x) else None
    except (TypeError,ValueError,OverflowError):return None
def clip(x,lo=-1.,hi=1.):return max(lo,min(hi,x))
def avg(xs):
    a=[x for x in xs if x is not None]
    return sum(a)/len(a) if a else None
def sign(x):return 1 if x=="UP" else -1 if x=="DOWN" else 0
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS rafa_mid5m_ai_config_v1 (version TEXT PRIMARY KEY,start_open INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO rafa_mid5m_ai_config_v1 VALUES (?,?)",(VERSION,(int(BOOT)//900+1)*900))
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_mid5m_ai_observations_v1 (
      ticker TEXT PRIMARY KEY, version TEXT NOT NULL,opened_at REAL NOT NULL,close_at REAL NOT NULL,
      observed_at REAL NOT NULL,vector TEXT NOT NULL,context TEXT NOT NULL,predicted TEXT,score REAL NOT NULL,
      delivery_state TEXT NOT NULL DEFAULT 'not_attempted',attempted_at REAL,sent_at REAL,actual TEXT,evaluated_at REAL)""")
def active_for(db,opened,close,now):
    init(db)
    row=db.execute("SELECT start_open FROM rafa_mid5m_ai_config_v1 WHERE version=?",(VERSION,)).fetchone()
    return bool(row and opened>=row[0] and abs(close-opened-900)<=60 and opened<=now<close)
def settle(db,now):
    init(db)
    rows=db.execute("""SELECT a.ticker,o.direction FROM rafa_mid5m_ai_observations_v1 a
      JOIN kalshi_15m_outcomes o ON o.ticker=a.ticker AND o.close_time=CAST(a.close_at AS INTEGER)
      WHERE a.version=? AND a.actual IS NULL AND a.close_at<=? AND o.direction IN ('UP','DOWN')
      AND lower(o.result) IN ('yes','no') ORDER BY a.close_at LIMIT 100""",(VERSION,now)).fetchall()
    for t,a in rows:db.execute("UPDATE rafa_mid5m_ai_observations_v1 SET actual=?,evaluated_at=? WHERE ticker=? AND actual IS NULL",(a,now,t))
    if rows:
        s=stats(db);LOG.info("RAFA_MID5M_AI_SETTLED version=%s sent=%d hits=%d misses=%d abstentions=%d",VERSION,s["sent"],s["wins"],s["misses"],s["abstentions"])
def stats(db):
    r=db.execute("""SELECT COUNT(*),SUM(CASE WHEN predicted IS NULL THEN 1 ELSE 0 END),
      SUM(CASE WHEN delivery_state='sent' THEN 1 ELSE 0 END),
      SUM(CASE WHEN delivery_state='sent' AND predicted=actual THEN 1 ELSE 0 END),
      SUM(CASE WHEN delivery_state='sent' AND actual IS NOT NULL AND predicted<>actual THEN 1 ELSE 0 END)
      FROM rafa_mid5m_ai_observations_v1 WHERE version=?""",(VERSION,)).fetchone()
    return dict(zip(("total","abstentions","sent","wins","misses"),[int(x or 0) for x in r]))
def pattern(db,opened):
    r=db.execute("""SELECT close_time,direction FROM kalshi_15m_outcomes WHERE close_time<=?
      AND direction IN ('UP','DOWN') AND lower(result) IN ('yes','no') ORDER BY close_time DESC LIMIT 600""",(int(opened),)).fetchall()[::-1]
    if not r or abs(r[-1][0]-opened)>1:return {"previous":None,"sequence":None,"n":0,"score":None}
    prev=r[-1][1]
    for n in range(6,1,-1):
        if len(r)<n or any(r[i+1][0]-r[i][0]!=900 for i in range(len(r)-n,len(r)-1)):continue
        seq=tuple(x[1] for x in r[-n:]);u=d=0
        for i in range(n,len(r)):
            b=r[i-n:i+1]
            if tuple(x[1] for x in b[:-1])!=seq or any(y[0]-x[0]!=900 for x,y in zip(b,b[1:])):continue
            if b[-1][1]=="UP":u+=1
            else:d+=1
        if u+d>=3:return {"previous":prev,"sequence":"".join(x[0] for x in seq),"n":u+d,"up":u,"down":d,"score":(u-d)/(u+d+12)}
    return {"previous":prev,"sequence":None,"n":0,"score":None}
def bars(rows,opened,cutoff):
    end=int(cutoff//60)*60;by={}
    for x in rows:
        if len(x)!=5:continue
        t,o,h,l,c=[number(y) for y in x]
        if t is None or any(y is None or y<=0 for y in (o,h,l,c)) or t+60>cutoff or h<max(o,c) or l>min(o,c):continue
        by[int(t)]=(o,h,l,c)
    recent=[by.get(end-i*60) for i in range(23,0,-1)];prior=[by.get(int(opened)-i*60) for i in range(15,0,-1)]
    if any(x is None for x in recent+prior):return None
    cl=[x[3] for x in recent];ema=cl[0];prev=ema
    for c in cl[1:]:prev=ema;ema=.2*c+.8*ema
    ranges=[(x[1]-x[2])/x[0] for x in recent];base=statistics.median(ranges[:20])
    if base<=0:return None
    return {"ema9":clip((.7*(cl[-1]/ema-1)+.3*(ema/prev-1))/.0006),"momentum":clip((recent[-1][3]/recent[-3][0]-1)/.0008),
      "prior_body":clip((prior[-1][3]/prior[0][0]-1)/.0015),"prior_ending":clip((prior[-1][3]/prior[-1][0]-1)/.0004),"volatility":max(ranges[-3:])/base}
def flow(rows,start,end):
    # Executed prints must span requested interval, allowing max 10s end latency.
    if not rows:return None
    a=sorted(rows)
    if a[0][0]>start or a[-1][0]<end-10:return None
    buy=sell=0.;n=0
    for t,q,s in a:
        if not start<=t<end:continue
        if q<=0 or s not in ("buy","sell"):return None
        if s=="buy":buy+=q
        else:sell+=q
        n+=1
    if n<5 or buy+sell<=0:return None
    return {"buys":buy,"sells":sell,"n":n,"balance":(buy-sell)/(buy+sell)}
def _get(url,p=None):
    r=requests.get(url,params=p,headers={"Accept":"application/json","User-Agent":"RafaMID5M/1"},timeout=3)
    r.raise_for_status();return r.json(),r.headers
def _kr(body):
    if body.get("error") or not isinstance(body.get("result"),dict):raise ValueError("Kraken")
    a=[v for k,v in body["result"].items() if k!="last"]
    if len(a)!=1 or not isinstance(a[0],list):raise ValueError("pair")
    return a[0]
def _candles(k,opened,cutoff):
    if k=="CB":
        a,_=_get(CB+"/products/BTC-USD/candles",{"granularity":60});rows=[(x[0],x[3],x[2],x[1],x[4]) for x in a if len(x)>=5]
    else:
        a,_=_get(KR+"/OHLC",{"pair":"XBTUSD","interval":1});rows=[(x[0],x[1],x[2],x[3],x[4]) for x in _kr(a) if len(x)>=5]
    return bars(rows,opened,cutoff)
def _trades(k,start,end):
    seen=set();rows=[]
    cursor=None if k=="CB" else str(int(start-5)*10**9)
    for _ in range(4):
        if k=="CB":
            p={"limit":1000}
            if cursor:p["after"]=cursor
            a,h=_get(CB+"/products/BTC-USD/trades",p)
            if not isinstance(a,list):break
            for x in a:
                key=x.get("trade_id")
                if key is None or key in seen:continue
                seen.add(key)
                try:t=datetime.fromisoformat(x["time"].replace("Z","+00:00")).timestamp()
                except (TypeError,ValueError,KeyError):continue
                q=number(x.get("size"))
                # Coinbase Exchange maker side reversed to aggressor.
                if q is not None:rows.append((t,q,{"buy":"sell","sell":"buy"}.get(x.get("side"))))
            if any(x[0]<=start for x in rows):break
            c=h.get("cb-after")
        else:
            a,_=_get(KR+"/Trades",{"pair":"XBTUSD","count":1000,"since":cursor})
            for x in _kr(a):
                if len(x)<7 or x[6] in seen:continue
                seen.add(x[6]);t,q=number(x[2]),number(x[1])
                if t is not None and q is not None:rows.append((t,q,{"b":"buy","s":"sell"}.get(x[3])))
            if any(x[0]>=end-5 for x in rows):break
            c=str(a["result"].get("last") or "")
        if not c or c==cursor:break
        cursor=c
    return flow(rows,start,end)
def safe(fn,*args):
    try:return fn(*args)
    except (requests.RequestException,ValueError,TypeError,KeyError,IndexError):return None
def _previous(opened):
    with ThreadPoolExecutor(max_workers=2) as p:
        f={k:p.submit(safe,_trades,k,opened-60,opened) for k in ("CB","KR")}
        return {k:v.result() for k,v in f.items()}
def _current(opened):
    cutoff=time.time()
    with ThreadPoolExecutor(max_workers=4) as p:
        b={k:p.submit(safe,_candles,k,opened,cutoff) for k in ("CB","KR")}
        f={k:p.submit(safe,_trades,k,cutoff-30,cutoff) for k in ("CB","KR")}
        return {"asOf":cutoff,"bars":{k:v.result() for k,v in b.items()},"flow":{k:v.result() for k,v in f.items()}}
def collect(ticker,opened,now,current=False):
    # Dedicated asynchronous worker: never block or mutate the existing loop.
    global POOL
    if POOL is None:POOL=ThreadPoolExecutor(max_workers=2,thread_name_prefix="mid5m-ai")
    for k in list(JOBS):
        if JOBS[k]["opened"]<opened-1800:JOBS.pop(k,None)
    e=JOBS.setdefault(ticker,{"opened":opened,"prior":None,"cur":None,"attempts":0,"last":0})
    if now-opened>=10 and e["prior"] is None and e["attempts"]<2:
        e["attempts"]+=1;e["prior"]=POOL.submit(_previous,opened)
    prior={}
    if e["prior"] and e["prior"].done():
        try:prior=e["prior"].result()
        except Exception:prior={}
        if not any(prior.values()) and now-opened<90 and e["attempts"]<2:e["prior"]=None
    if not current:return None
    f=e["cur"];data=None
    if f and f.done():
        try:data=f.result()
        except Exception:pass
        if not data or time.time()-data.get("asOf",0)>35:e["cur"]=None;f=None;data=None
    if f is None and now-e["last"]>=15:
        e["last"]=now;e["cur"]=POOL.submit(_current,opened)
    return dict(data,previousFlow=prior) if data else None
def vector(ctx,pat,mid,path,kalshi_flow):
    b=[v for v in ctx.get("bars",{}).values() if v];f=[v for v in ctx.get("flow",{}).values() if v];pf=[v for v in ctx.get("previousFlow",{}).values() if v]
    ema=avg([x["ema9"] for x in b]);momentum=avg([x["momentum"] for x in b]);pressure=avg([x["balance"] for x in f]);prev_flow=avg([x["balance"] for x in pf])
    body=avg([.5*x["prior_body"]+.5*x["prior_ending"] for x in b]);prev=sign(pat.get("previous"))
    prior=.45*prev+.55*body if prev and body is not None else None
    q=clip((mid-.5)/.18) if mid is not None else None
    trajectory=clip((mid-path[0][1])/.15) if len(path)>=12 else None
    vol=avg([x["volatility"] for x in b])
    a=[ema,momentum,pressure,prev_flow,prior,q,trajectory,number(kalshi_flow),number(pat.get("score"))]
    coverage=all(x is not None for x in (ema,pressure,prior,q,trajectory,vol))
    return {"values":[clip(x) if x is not None else 0. for x in a],"availability":[x is not None for x in a],
        "coverage":coverage,"volatility":vol,"spotSources":len(b),"flowSources":len(f),"priorFlowSources":len(pf)}
def train(rows,cutoff,opened):
    w=list(PRIOR);n=0;seen=set()
    for ticker,issued,close,evaluated,actual,payload in sorted(rows,key=lambda r:r[2]):
        if ticker in seen or not (issued<close<=opened and close<=evaluated<=cutoff) or actual not in ("UP","DOWN"):continue
        seen.add(ticker)
        try:v=json.loads(payload)
        except (ValueError,TypeError):continue
        if not isinstance(v,list) or len(v)!=len(w) or not all(number(x) is not None and abs(float(x))<=1.01 for x in v):continue
        p=1/(1+math.exp(-clip(sum(x*y for x,y in zip(w,v)),-10,10)));y=float(actual=="UP");rate=.09/math.sqrt(1+n/30)
        for i,x in enumerate(v):w[i]=clip(w[i]+rate*((y-p)*x-.15*(w[i]-PRIOR[i])),-.75,2.3)
        n+=1
    return w,n
def decide(features,rows,cutoff,opened):
    w,n=train(rows,cutoff,opened);v=features["values"];a=features["availability"]
    den=sum(abs(x) for x,y in zip(w,a) if y);s=sum(x*y for x,y in zip(w,v))/den if den else 0.
    groups=[(v[0]+v[1])/2,v[2],(v[3]+v[4])/2,v[5],(v[6]+v[7])/2]
    conflict=any(x>=.5 for x in groups) and any(x<=-.5 for x in groups) and abs(s)<.32
    vol=features["volatility"];threshold=.18+(.07 if vol is not None and vol>1.7 else 0)+(.04 if not a[-1] else 0)
    okay=features["coverage"] and vol is not None and vol<3.5 and not conflict and sum(x*s>.08 for x in groups)>=2 and abs(s)>=threshold
    return {"predicted":("UP" if s>0 else "DOWN") if okay else None,"score":s,"version":VERSION,"weights":w,"training":n,"threshold":threshold}
def observe(db,ticker,opened,close,now,context,pat,features):
    init(db)
    if not opened+300<=now<close or not features["coverage"]:return None
    training=db.execute("""SELECT ticker,observed_at,close_at,evaluated_at,actual,vector FROM rafa_mid5m_ai_observations_v1
      WHERE version=? AND close_at<=? AND evaluated_at<=? AND actual IN ('UP','DOWN') ORDER BY close_at DESC LIMIT 200""",(VERSION,opened,now)).fetchall()
    d=decide(features,training,now,opened)
    rec=dict(context,pattern=pat,features=features,decision=d)
    inserted=db.execute("""INSERT OR IGNORE INTO rafa_mid5m_ai_observations_v1 (ticker,version,opened_at,close_at,observed_at,vector,context,predicted,score)
      VALUES (?,?,?,?,?,?,?,?,?)""",(ticker,VERSION,opened,close,now,json.dumps(features["values"],allow_nan=False),json.dumps(rec,allow_nan=False),d["predicted"],d["score"])).rowcount
    return d if inserted else None
def claim(db,ticker,now):
    changed=db.execute("""UPDATE rafa_mid5m_ai_observations_v1 SET delivery_state='attempted',attempted_at=?
      WHERE ticker=? AND predicted IS NOT NULL AND delivery_state='not_attempted' AND observed_at<=? AND close_at>?""",(now,ticker,now,now)).rowcount
    db.commit() # durable claim: uncertain transport is not repeated as duplicate
    return changed==1
def acknowledge(db,ticker,now,ok):
    db.execute("UPDATE rafa_mid5m_ai_observations_v1 SET delivery_state=?,sent_at=? WHERE ticker=? AND delivery_state='attempted'",("sent" if ok else "unconfirmed",now if ok else None,ticker))
