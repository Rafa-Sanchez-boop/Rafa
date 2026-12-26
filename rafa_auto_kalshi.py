"""Paper-only execution of Rafa's persisted, emitted predictions. No order API or API credentials."""
from __future__ import annotations
import subprocess
import logging, os, sqlite3, time, json, math
from decimal import Decimal, ROUND_UP
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from contextlib import closing
from urllib.parse import quote as urlquote
import requests

LOG = logging.getLogger("rafa-auto-kalshi")
BASE = "https://external-api.kalshi.com/trade-api/v2"
SOURCE = os.getenv("DB_PATH", "/var/data/kalshi_bot.sqlite3")
DEST = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_kalshi.sqlite3")
INITIAL = 500000  # USD cents, entirely virtual
LEG_BUDGET = 30000  # Total virtual cost including fees; both combo legs share this cap.
MAX_EXPOSURE = 80000  # Cap aggregate open worst-case cost as well.
MAIN_STOP_CENTS = 20
LEGACY_STOP_CENTS = 10
SUPERVISOR_LEG_BUDGET = 10000
SUPERVISOR_MAX_EXPOSURE = 10000
SUPERVISOR_DAILY_RISK = 15000
DAILY_RISK = 500000
MAX_ASK = 75
MAX_SPREAD = 6
MIN_ENTRY_SECONDS = 30
SIGNAL_MAX_AGE = 60  # original prediction age, never reset at ingestion
SIGNAL_LOOKBACK = 75  # log recently expired signals; never trade past SIGNAL_MAX_AGE
VERSION = "paper-v1.5-sss"
PATTERN_DB = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_kalshi_patterns.sqlite3")
PATTERN_TZ = ZoneInfo("America/Chicago")
PATTERN_LOOKBACK_DAYS = 28
PATTERN_OBSERVE_CAP = 24
BTC_REPEAT_SHADOW_DB = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_kalshi_btc_repeat_shadow.sqlite3")
BTC_REPEAT_STRESS_CENTS = 2

COMBO_ENABLED = os.getenv("RAFA_AUTO_KALSHI_COMBO_ENABLED", "0").strip().lower() in ("1", "true", "yes")
SERIES = (os.getenv("KALSHI_SERIES", "KXBTC15M"), os.getenv("KALSHI_ETH_SERIES", "KXETH15M"))
PHASES = ("LEARNED", "EARLY_ENTRY", "FALSE_IMPULSE", "OPEN_IMPULSE", "MID_5M", "EARLY_5M", "LAST_5M")
SIDES = {"UP": "yes", "DOWN": "no"}
SESSION = requests.Session()
SESSION.headers["User-Agent"] = "RafaAutoKalshiPaper/1.0"

def money(c): return f"${c/100:,.2f}"
def day(t): return datetime.fromtimestamp(t, timezone.utc).date().isoformat()
def entry_day(t):
    point=datetime.fromtimestamp(t,PATTERN_TZ)
    start=point.replace(hour=0,minute=0,second=0,microsecond=0)
    return start.timestamp(),(start+timedelta(days=1)).timestamp()

def pattern_key(kind, gid, ticker, side):
    if kind!="INDIVIDUAL" or side not in ("yes","no"): return None
    asset=next((label for label,series in zip(("BTC","ETH"),SERIES) if ticker.startswith(series+"-")),None)
    if gid.startswith("confirmed:"): phase="CONFIRMED_REVERSAL"
    elif gid.startswith("single:"):
        phase=gid.rsplit(":",1)[-1]
        if phase not in PHASES: return None
    else: return None
    return (asset,side,phase) if asset else None

def qualification(db, now):
    # Only completed Central days; older observations and newer validation are disjoint.
    cutoff=entry_day(now)[0]
    entries=db.execute("""SELECT g.kind,g.id,g.opened,g.principal,g.net,p.qty,p.ticker,p.side FROM groups g
        JOIN positions p ON p.group_id=g.id WHERE g.kind='INDIVIDUAL' AND g.closed<?
        AND g.opened>=? AND g.principal>0 AND g.net IS NOT NULL AND p.qty>0 AND p.stop_cents=? ORDER BY g.opened""",
        (cutoff,cutoff-PATTERN_LOOKBACK_DAYS*86400,MAIN_STOP_CENTS)).fetchall()
    by={}
    for kind,gid,opened,principal,net,qty,ticker,side in entries:
        key=pattern_key(kind,gid,ticker,side)
        if key is not None:
            by.setdefault(key,{}).setdefault(datetime.fromtimestamp(opened,PATTERN_TZ).date().isoformat(),[]).append((net,net-qty,principal))
    approved={}
    for key,dates in by.items():
        names=sorted(dates)
        if len(names)<5: continue
        split=min(len(names)-2,max(3,int(len(names)*.60)))
        early=[x for d in names[:split] for x in dates[d]]
        later=[x for d in names[split:] for x in dates[d]]
        if len(early)<8 or len(later)<5: continue
        a=sum(x[1] for x in early);b=sum(x[1] for x in later)
        positives=sum(sum(x[1] for x in dates[d])>0 for d in names[split:])
        if a<=0 or b<=0 or positives<2 or positives*2<=len(names[split:]): continue
        approved[key]=(b/sum(x[2] for x in later), len(later), len(names), sum(x[0] for x in early+later))
    return approved

def fixed_winner(db, historical, shadow, now):
    row=db.execute("SELECT v FROM meta WHERE k='fixed_winning_pattern_v1'").fetchone()
    if row:
        values=json.loads(row[0]); key=tuple(values["key"]); evidence=tuple(values["evidence"])
        if len(key)!=3 or len(evidence)!=4 or key[0] not in ("BTC","ETH") or key[1] not in ("yes","no") or key[2] not in (*PHASES,"CONFIRMED_REVERSAL"): raise ValueError("Invalid saved paper pattern")
        return {key:evidence}
    candidates={**shadow,**historical}
    if not candidates:return {}
    key=max(candidates,key=lambda k:(candidates[k][0],candidates[k][1],k))
    with db:
        db.execute("INSERT OR IGNORE INTO meta(k,v) VALUES(?,?)",("fixed_winning_pattern_v1",json.dumps({"key":key,"evidence":candidates[key],"at":now})))
    LOG.info("PAPER patrón fijo %s · evidencia %s",key,candidates[key])
    return fixed_winner(db,{}, {},now)

# Same entry-level historical comparison as Panel Auto, using this simulator's
# native phase labels, its own paper ledger, and public Kraken minute candles.
MATCH_CACHE={}
MATCH_SHAPE_TOL=(.30,1.25,.25)

def similar_candles(asset, now):
    if asset not in ("BTC","ETH"): return []
    minute=int(now//60)
    cached=MATCH_CACHE.get(asset)
    if cached and cached[0]==minute and (cached[1] or now-cached[2]<12): return cached[1]
    out=[]
    try:
        pair="XBTUSD" if asset=="BTC" else "ETHUSD"
        response=SESSION.get("https://api.kraken.com/0/public/OHLC",params={"pair":pair,"interval":1},timeout=(1.5,2))
        response.raise_for_status()
        payload=response.json()
        if not payload.get("error"):
            rows=next((v for k,v in payload.get("result",{}).items() if k!="last" and isinstance(v,list)),[])
            out=[tuple(map(float,b[:5])) for b in rows[-10:] if isinstance(b,list) and len(b)>=5]
    except (requests.RequestException,ValueError,TypeError,AttributeError): pass
    MATCH_CACHE[asset]=(minute,out,now)
    return out

def similar_shape(candles,side,now):
    clean=[b for b in candles if len(b)==5 and math.isfinite(b[0]) and b[0]+60<=now][-6:]
    if len(clean)!=6 or now-clean[-1][0]-60>80:return None
    if any(not all(map(math.isfinite,b)) or b[0]%60 or b[3]<=0 or b[2]<max(b[1],b[4]) or b[3]>min(b[1],b[4]) or (i and b[0]-clean[i-1][0]!=60) for i,b in enumerate(clean)):return None
    _,o,h,l,c=clean[-1]; size=sum(b[2]-b[3] for b in clean[:-1])/5
    if h<=l or size<=0:return None
    sign=1 if side=="yes" else -1
    return (sign*(c-o)/(h-l),sign*(c-clean[2][4])/size,(min(o,c)-l if sign==1 else h-max(o,c))/(h-l))

def stored_shape(value):
    try:
        x=json.loads(value)
        return x if isinstance(x,list) and len(x)==3 and all(type(v) in (float,int) and math.isfinite(v) for v in x) else None
    except (ValueError,TypeError):return None

def matched_cases(db,key,ticker,price,close,now,shape,require_shape):
    rows=db.execute("""SELECT g.id,g.kind,g.opened,g.closed,g.principal,g.net,p.ticker,p.side,p.entry,p.qty,p.close_at,p.reason,f.fingerprint
        FROM groups g JOIN positions p ON p.group_id=g.id LEFT JOIN paper_similarity_context f ON f.group_id=g.id
        WHERE g.kind='INDIVIDUAL' AND g.closed>=? AND g.closed<? AND g.principal>0 AND g.net IS NOT NULL
          AND g.closed>=g.opened AND p.qty>0 AND p.side=? AND p.entry BETWEEN ? AND ?
          AND p.close_at>g.opened AND p.ticker<>? AND p.stop_cents=?
        ORDER BY g.closed DESC LIMIT 2000""",(now-30*86400,now,key[1],price-12,price+12,ticker,MAIN_STOP_CENTS))
    used=set(); matched=[]
    for row in rows:
        if row["ticker"] in used or pattern_key(row["kind"],row["id"],row["ticker"],row["side"])!=key:continue
        if abs((row["close_at"]-row["opened"])-(close-now))>240:continue
        prior=stored_shape(row["fingerprint"])
        if prior is None and (require_shape or row["fingerprint"] is not None):continue
        if prior is not None and any(abs(a-b)>lim for a,b,lim in zip(prior,shape,MATCH_SHAPE_TOL)):continue
        used.add(row["ticker"]);matched.append(row)
        if len(matched)>=12:break
    return matched

def matched_grade(rows,min_cases,min_days):
    def local_day(r):return datetime.fromtimestamp(r["opened"],PATTERN_TZ).date()
    wins=[r for r in rows if r["net"]>0]
    enough=len(rows)>=min_cases and len({local_day(r) for r in rows})>=min_days
    # Native settlements have no exit fee, and reserve one cent for entry.
    surplus=sum((r["net"]-r["qty"]*(1 if r["reason"]=="Resultado oficial" else 2))/r["principal"] for r in rows)
    passing=bool(rows) and len(wins)*3>=len(rows)*2 and len({local_day(r) for r in wins})>=2 and surplus>0
    return enough,passing,len(wins),len(rows)

def sim_gate(main,shadow,key,ticker,entry,close,now,shape):
    if not shape:return False,"Similitud: sin velas cerradas recientes; solo sombra"
    actual=matched_grade(matched_cases(main,key,ticker,entry,close,now,shape,False),3,2)
    if actual[0] and actual[1]:return True,f"Similitud HISTORIAL {actual[2]}/{actual[3]} positivas"
    trial=matched_grade(matched_cases(shadow,key,ticker,entry,close,now,shape,True),6,3)
    if not actual[0] and trial[0] and trial[1]:return True,f"Similitud SOMBRA VALIDADA {trial[2]}/{trial[3]} positivas"
    return False,f"Similitud: solo sombra; historial {actual[2]}/{actual[3]}, pruebas {trial[2]}/{trial[3]} positivas"

def timestamp(s):
    try: return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError, TypeError): return None
def cents(x):
    try:
        d = Decimal(str(x))*100
        if d.is_finite() and 0 <= d <= 100 and d == d.to_integral_value(): return int(d)
    except (ValueError, ArithmeticError): pass
    return None

def fee(qty, price):
    # General taker fee estimate, rounded upward per virtual execution.
    p = Decimal(price)/100
    return int((Decimal("0.07")*qty*p*(1-p)*100).to_integral_value(rounding=ROUND_UP))
def depth(x):
    try:
        n = Decimal(str(x))
        return int(n) if n.is_finite() and n >= 0 else 0
    except (ArithmeticError, ValueError): return 0

def top(m, side):
    yb, ya = cents(m.get("yes_bid_dollars")), cents(m.get("yes_ask_dollars"))
    if yb is None or ya is None or not (0 < yb <= ya < 100): return None
    bs, az = depth(m.get("yes_bid_size_fp")), depth(m.get("yes_ask_size_fp"))
    if side == "yes": return yb, ya, bs, az
    nb, na = cents(m.get("no_bid_dollars")), cents(m.get("no_ask_dollars"))
    if nb is not None and nb != 100-ya or na is not None and na != 100-yb: return None
    return 100-ya, 100-yb, az, bs

def market(ticker):
    if not any(ticker.startswith(s+"-") for s in SERIES): return None
    try:
        r = SESSION.get(BASE+"/markets/"+urlquote(ticker,safe=""), timeout=(2,3))
        r.raise_for_status()
        m = r.json().get("market", {})
        return m if m.get("ticker")==ticker else None
    except (requests.RequestException, ValueError): return None

def source_open(path=SOURCE):
    db = sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=2)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db

def init(path=DEST, now=None):
    db=sqlite3.connect(path,timeout=10)
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY,kind TEXT,issued REAL,observed REAL,version TEXT,decision TEXT,reason TEXT,legs TEXT);
      CREATE TABLE IF NOT EXISTS groups(id TEXT PRIMARY KEY,kind TEXT,issued REAL,opened REAL,closed REAL,version TEXT,day TEXT,principal INTEGER,net INTEGER);
      CREATE TABLE IF NOT EXISTS positions(id TEXT PRIMARY KEY,group_id TEXT,ticker TEXT,side TEXT,qty INTEGER,entry INTEGER,entry_fee INTEGER,close_at REAL,opened REAL,closed REAL,exit INTEGER,exit_fee INTEGER,net INTEGER,reason TEXT);
      CREATE INDEX IF NOT EXISTS positions_open ON positions(closed,ticker);
      CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,message TEXT,attempted REAL);
      CREATE INDEX IF NOT EXISTS decisions_date ON decisions(observed);
      CREATE TABLE IF NOT EXISTS paper_similarity_context(group_id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,reason TEXT);
    """)
    if "stop_cents" not in {row["name"] for row in db.execute("PRAGMA table_info(positions)")}:
        db.execute("ALTER TABLE positions ADD COLUMN stop_cents INTEGER NOT NULL DEFAULT 10")
    db.execute("INSERT OR IGNORE INTO meta VALUES('start',?)",(str(time.time() if now is None else now),))
    db.commit()
    return db

def signals(src, cutoff, *, combo_enabled=COMBO_ENABLED):
    result=[]
    if combo_enabled:
        for r in src.execute("""SELECT combo_key,issued_at,btc_ticker,eth_ticker,btc_direction,eth_direction,combo_version,close_at
          FROM kalshi_combo_forecasts WHERE alert_sent=1 AND issued_at>=? ORDER BY issued_at""",(cutoff,)):
            result.append(dict(id="combo:"+r[0],kind="COMBO",issued=r[1],legs=[(r[2],r[4]),(r[3],r[5])],version=r[6],close=r[7]))
    marks=",".join("?" for _ in PHASES)
    for r in src.execute(f"""SELECT ticker,phase,sent_at,direction,bot_version FROM kalshi_only_alerts
      WHERE sent_at>=? AND phase IN ({marks}) AND direction IN ('UP','DOWN') ORDER BY sent_at""",(cutoff,*PHASES)):
        result.append(dict(id="single:"+r[0]+":"+r[1],kind="INDIVIDUAL",issued=r[2],legs=[(r[0],r[3])],version=r[4],close=None))
    # Only confirmed reversal trial events, not raw "possible" alerts.
    if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kalshi_reversal_confirmation_trial_events'").fetchone():
        for r in src.execute("SELECT ticker,direction,sent_at,close_at FROM kalshi_reversal_confirmation_trial_events WHERE sent_at>=? AND direction IN ('UP','DOWN')",(cutoff,)):
            result.append(dict(id="confirmed:"+r[0]+":"+r[1],kind="INDIVIDUAL",issued=r[2],legs=[(r[0],r[1])],version="original-confirmed-reversal",close=r[3]))
    return sorted(result,key=lambda s:(s["issued"],s["kind"]!="COMBO"))

def decide(db,s,now,decision,reason):
    db.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?,?)",
        (s["id"],s["kind"],s["issued"],now,s["version"],decision,reason,json.dumps(s["legs"])))
    LOG.info("%s %s %s %s","PATTERN SHADOW" if s.get("pattern_shadow") else "SUPERVISOR PAPER" if s["version"]=="technical-shadow-v1" else "PAPER",s["kind"],decision,reason)
def stats(db,kind=None):
    where=" WHERE closed IS NOT NULL"+(" AND kind=?" if kind else "")
    args=(kind,) if kind else ()
    n,w,p=db.execute("SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(net),0) FROM groups"+where,args).fetchone()
    realized=db.execute("SELECT COALESCE(SUM(net),0) FROM positions WHERE closed IS NOT NULL").fetchone()[0]
    reserved=db.execute("SELECT COALESCE(SUM(qty*entry+entry_fee),0) FROM positions WHERE closed IS NULL").fetchone()[0]
    return n,w,p,INITIAL+realized-reserved,reserved

def notice(db,key,msg):
    db.execute("INSERT OR IGNORE INTO notices(id,message) VALUES(?,?)",(key,msg))
def risk_components(db,now,*,max_exposure=MAX_EXPOSURE,daily_risk=None):
    # Gross realized losses on the UTC day + worst-case open principal.
    # Winners do not refill the daily loss allowance.
    start=datetime.fromisoformat(day(now)).replace(tzinfo=timezone.utc).timestamp()
    loss=db.execute("SELECT COALESCE(SUM(-net),0) FROM positions WHERE closed>=? AND net<0",(start,)).fetchone()[0]
    _,_,_,cash,reserved=stats(db)
    exposure_remaining=max(0,max_exposure-reserved)
    daily_remaining=max(0,(DAILY_RISK if daily_risk is None else daily_risk)-loss-reserved)
    return dict(cash=cash,reserved=reserved,loss=loss,exposure_remaining=exposure_remaining,
                daily_remaining=daily_remaining,available=max(0,min(cash,exposure_remaining,daily_remaining)))

def risk_budget(db,now):
    return risk_components(db,now)["available"]

def risk_reason(risk):
    return ("Riesgo disponible "+money(risk["available"])+" · saldo "+money(risk["cash"])+
            " · exposición restante "+money(risk["exposure_remaining"])+
            " · riesgo diario restante "+money(risk["daily_remaining"]))

def affordable_quantity(size,ask,budget):
    # Exact cents, with the rounded-up taker fee inside the allotted budget.
    lo,hi=0,min(size,max(0,budget)//ask)
    while lo<hi:
        mid=(lo+hi+1)//2
        if mid*ask+fee(mid,ask)<=budget: lo=mid
        else: hi=mid-1
    return lo


def enter(db,s,now,get_market=market,*,leg_cap=LEG_BUDGET,max_exposure=MAX_EXPOSURE,daily_risk=None,stop_cents=MAIN_STOP_CENTS,entry_cap=None,make_notice=True,similarity=None,spot_candles=None):
    if db.execute("SELECT 1 FROM decisions WHERE id=?",(s["id"],)).fetchone(): return
    def reject(why): decide(db,s,now,"OMITIDA",why)
    def limit_reached():
        if entry_cap is None: return False
        start,end=entry_day(now)
        return db.execute("SELECT COUNT(*) FROM groups WHERE opened>=? AND opened<?",(start,end)).fetchone()[0]>=entry_cap
    if limit_reached(): return reject(f"Tope de {entry_cap} entradas simuladas hoy · hora Central")
    age=now-s["issued"]
    if age<0: return reject("Marca temporal futura; no se ejecuta")
    if age>SIGNAL_MAX_AGE: return reject(f"Señal vencida: {age:.1f}s > {SIGNAL_MAX_AGE}s")
    if len(s["legs"])!=(2 if s["kind"]=="COMBO" else 1): return reject("Número de patas inválido")
    initial_risk=risk_components(db,now,max_exposure=max_exposure,daily_risk=daily_risk)
    if initial_risk["available"]<=0: return reject("Límite de riesgo o saldo virtual: "+risk_reason(initial_risk))
    started=time.monotonic()
    quotes=[]
    for ticker,direction in s["legs"]:
        side=SIDES.get(direction)
        if not side or not any(ticker.startswith(x+"-") for x in SERIES): return reject("Dirección/serie inválida")
        if db.execute("SELECT 1 FROM positions p JOIN groups g ON g.id=p.group_id WHERE p.ticker=? AND g.kind=?",(ticker,s["kind"])).fetchone(): return reject("Mercado ya ensayado en esta categoría")
        m=get_market(ticker)
        if not m: return  # retry only while signal is fresh
        close,opened=timestamp(m.get("close_time")),timestamp(m.get("open_time"))
        if not close or not opened or abs(close-opened-900)>60 or not opened<=now<close or close-now<MIN_ENTRY_SECONDS or m.get("status") not in ("active","open"):
            return reject("Mercado no negociable o cierre demasiado próximo")
        if s["kind"]=="COMBO" and (s["close"] is None or abs(close-s["close"])>2 or close-now>180): return reject("Fuera de ventana combo 3 min")
        q=top(m,side)
        if not q: return
        bid,ask,_,size=q
        if (s.get("sss_pattern") or s.get("panel_pattern") or s.get("breaker_pattern")) and (not 30<=ask<=65 or close-now<90): return reject("Precio fuera de 30–65¢ o quedan menos de 90 segundos")
        if ask>MAX_ASK: return reject(f"Precio tardío: {ticker} {direction} ask {ask}¢ > máximo {MAX_ASK}¢")
        if ask-bid>MAX_SPREAD: return reject(f"Spread amplio: {ticker} {direction} spread {ask-bid}¢ > máximo {MAX_SPREAD}¢ (bid {bid}¢ / ask {ask}¢)")
        if size<=0: return reject(f"Liquidez insuficiente: {ticker} {direction} sin profundidad al ask")
        quotes.append((ticker,side,size,ask,close))
    elapsed=time.monotonic()-started
    if elapsed>6: return reject(f"Cotización vencida durante verificación: {elapsed:.1f}s > 6s")
    if now+elapsed-s["issued"]>SIGNAL_MAX_AGE: return reject(f"Señal vencida durante verificación: {now+elapsed-s['issued']:.1f}s > {SIGNAL_MAX_AGE}s")
    if any(c-now-elapsed<(90 if s.get("panel_pattern") or s.get("breaker_pattern") else MIN_ENTRY_SECONDS) for *_,c in quotes): return reject("Cierre demasiado próximo durante verificación")
    now+=elapsed
    if limit_reached(): return reject(f"Tope de {entry_cap} entradas simuladas hoy · hora Central")
    fingerprint=None
    match_note=None
    if len(quotes)==1:
        match_ticker,match_side,_,match_price,match_close=quotes[0]
        fingerprint=similar_shape(spot_candles or [],match_side,now) if spot_candles is not None else None
        if similarity is not None:
            key=pattern_key(s["kind"],s["id"],match_ticker,match_side)
            if key is None:return reject("Similitud: patrón no verificable; solo sombra")
            passed,match_note=similarity(key,match_ticker,match_price,match_close,now,fingerprint)
            LOG.info("PAPER %s · %s",s["id"],match_note)
            if not passed:return reject(match_note)
    # Size at the END of verification against the actual available risk. In
    # a combo both legs must fit within equal shares; never buy only one.
    current_risk=risk_components(db,now,max_exposure=max_exposure,daily_risk=daily_risk)
    total_budget=min(leg_cap,current_risk["available"])
    leg_budget=total_budget//len(quotes)
    plans=[]
    for ticker,side,size,ask,close in quotes:
        qty=affordable_quantity(size,ask,leg_budget)
        if qty<=0:
            return reject(f"Presupuesto efectivo insuficiente: {ticker} {side.upper()} requiere al menos {money(ask+fee(1,ask))}; disponible por pata {money(leg_budget)} · "+risk_reason(current_risk))
        plans.append((ticker,side,qty,ask,fee(qty,ask),close))
    cost=sum(q*p+f for _,_,q,p,f,_ in plans)
    if cost>total_budget: return reject("Límite de riesgo o saldo virtual: "+risk_reason(current_risk))
    db.execute("INSERT INTO groups(id,kind,issued,opened,version,day,principal) VALUES(?,?,?,?,?,?,?)",(s["id"],s["kind"],s["issued"],now,s["version"],day(now),cost))
    for ticker,side,qty,ask,f,close in plans:
        db.execute("INSERT INTO positions(id,group_id,ticker,side,qty,entry,entry_fee,close_at,opened,stop_cents) VALUES(?,?,?,?,?,?,?,?,?,?)",(s["id"]+"|"+ticker,s["id"],ticker,side,qty,ask,f,close,now,stop_cents))
    if fingerprint is not None:
        db.execute("INSERT OR IGNORE INTO paper_similarity_context(group_id,fingerprint,reason) VALUES(?,?,?)",(s["id"],json.dumps(fingerprint),match_note))
    note=f"Ejecución virtual por {money(cost)} / presupuesto efectivo {money(total_budget)} al ask mostrado"
    if total_budget<leg_cap: note+=" (tamaño ajustado al riesgo restante)"
    label=s.get("sss_pattern") or s.get("panel_pattern") or s.get("breaker_pattern")
    decide(db,s,now,"COMPRADA",note+(" · Patrón "+label if label else "")+(" · "+match_note if match_note else ""))
    if make_notice: notice(db,"entry:"+s["id"],"🤖 RAFA AUTO KALSHI · SIMULACIÓN\nCOMPRA "+s["kind"]+"\n"+
        "\n".join(f"{t.split('-')[0]} {'UP' if side=='yes' else 'DOWN'} · {q} contratos a {money(p)}" for t,side,q,p,f,c in plans)+f"\nCoste estimado: {money(cost)} (comisiones incluidas)\nNo es una orden real.")

def close_position(db,p,price,now,reason,settlement=False):
    f=0 if settlement else fee(p["qty"],price)
    net=p["qty"]*(price-p["entry"])-p["entry_fee"]-f
    db.execute("UPDATE positions SET closed=?,exit=?,exit_fee=?,net=?,reason=? WHERE id=? AND closed IS NULL",(now,price,f,net,reason,p["id"]))
    group=p["group_id"]
    remaining=db.execute("SELECT COUNT(*) FROM positions WHERE group_id=? AND closed IS NULL",(group,)).fetchone()[0]
    if remaining: return
    total=db.execute("SELECT SUM(net) FROM positions WHERE group_id=?",(group,)).fetchone()[0]
    kind=db.execute("SELECT kind FROM groups WHERE id=?",(group,)).fetchone()[0]
    db.execute("UPDATE groups SET closed=?,net=? WHERE id=? AND closed IS NULL",(now,total,group))
    if group.startswith("eth-breaker:"):
        LOG.info("PAPER Breaker ETH DOWN CLOSED %s net_cents=%s",group,total)
        return
    if group.startswith("panel82:"):
        LOG.info("PAPER Panel 8:2 CLOSED %s net_cents=%s",group,total)
        return
    n,w,agg,cash,reserved=stats(db,kind)
    legs=db.execute("SELECT ticker,side,entry,exit,net,reason FROM positions WHERE group_id=?",(group,)).fetchall()
    notice(db,"close:"+group,"🤖 RAFA AUTO KALSHI · SIMULACIÓN\nCIERRE "+kind+"\n"+
        "\n".join(f"{x[0].split('-')[0]} {'UP' if x[1]=='yes' else 'DOWN'} {money(x[2])} → {money(x[3])} · {money(x[4])} ({x[5]})" for x in legs)+
        f"\nResultado neto: {money(total)}\n{kind}: {n} cerradas / {w} positivas · {money(agg)}\nSaldo disponible: {money(cash)} · capital comprometido: {money(reserved)}")
    if n>=200:
        notice(db,"milestone200:"+kind,f"RAFA AUTO KALSHI · 200 operaciones {kind} evaluadas. {w}/{n} positivas; neto después de costes estimados: {money(agg)}. Revisar resultados antes de ajustar parámetros.")
    version=db.execute("SELECT version FROM groups WHERE id=?",(group,)).fetchone()[0]
    LOG.info("%s CLOSED %s net_cents=%s count=%s","SUPERVISOR PAPER" if version=="technical-shadow-v1" else "PAPER",kind,total,n)

def stop_trigger(entry, distance):
    return max(1 if distance>=20 else 0,entry-distance)

def manage(db,now,get_market=market):
    for p in db.execute("SELECT * FROM positions WHERE closed IS NULL").fetchall():
        m=get_market(p["ticker"])
        if not m: continue
        if m.get("status") in ("settled","finalized") and m.get("result") in SIDES.values():
            # Do not use spot or midpoint to decide settlement.
            close_position(db,p,100 if p["side"]==m["result"] else 0,now,"Resultado oficial",True)
            continue
        if now>=p["close_at"] or m.get("status") not in ("active","open"): continue
        q=top(m,p["side"])
        if not q: continue
        bid,ask,size,_=q
        if size<p["qty"]: continue
        net=p["qty"]*(bid-p["entry"])-p["entry_fee"]-fee(p["qty"],bid)
        target=(bid-p["entry"]>=12 and net>0)
        stop=(bid<=stop_trigger(p["entry"],p["stop_cents"]))
        if target or stop or p["close_at"]-now<=15:
            close_position(db,p,bid,now,"Objetivo" if target else "Stop" if stop else "Salida por tiempo")

def deliver(db, *, combo_enabled=COMBO_ENABLED):
    if not combo_enabled:
        # Retire queued combo-only alerts, including closures of older combo positions.
        with db:
            db.execute("""UPDATE notices SET attempted=? WHERE attempted IS NULL AND
                (id LIKE 'entry:combo:%' OR id LIKE 'close:combo:%' OR id='milestone200:COMBO')""",(time.time(),))
    owner=(os.getenv("TELEGRAM_OWNER_ID","").strip() or os.getenv("TELEGRAM_CHAT_ID","").strip())
    token=os.getenv("TELEGRAM_BOT_TOKEN","")
    if not token or not owner.isdigit(): return
    for r in db.execute("SELECT id,message FROM notices WHERE attempted IS NULL LIMIT 3").fetchall():
        # At-most-once owner notices across restarts; accounting never depends on delivery.
        db.execute("UPDATE notices SET attempted=? WHERE id=?",(time.time(),r["id"]));db.commit()
        try:
            resp=SESSION.post("https://api.telegram.org/bot"+token+"/sendMessage",json={"chat_id":owner,"text":r["message"]},timeout=(2,4))
            if not resp.ok: LOG.warning("Paper owner notice failed HTTP %s",resp.status_code)
        except requests.RequestException: LOG.warning("Paper owner notice unavailable")

# Experimental technical-candidate supervisor. Independent paper ledger;
# existing AUTO KALSHI execution flow and original prediction DB are unchanged.
SUPERVISOR_VERSION = "technical-shadow-v1"
SUPERVISOR_DB = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_supervisor_experimental.sqlite3")
SUPERVISOR_PAPER_DB = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_supervisor_paper.sqlite3")
STUDY_DB = os.path.join(os.getenv("RAFA_TRADER_DATA_DIR", "/var/data/rafa_trader_study"), "study.sqlite3")
TIE_BAND = 0.02  # absolute estimated edge; historical data is never added to the technical score
MIN_HISTORY = 30  # distinct officially settled contracts for each tied asset/direction
MIN_HISTORY_GAP = 0.02
SUPERVISOR_ENABLED = os.getenv("RAFA_AUTO_SUPERVISOR_ENABLED", "1").lower() in ("1", "true", "yes")

def supervisor_open(path=SUPERVISOR_DB):
    c = sqlite3.connect(path, timeout=2)
    c.row_factory = sqlite3.Row
    c.executescript("""
      CREATE TABLE IF NOT EXISTS frozen_reference(
        id INTEGER PRIMARY KEY CHECK(id=1), cutoff REAL NOT NULL, data TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS supervisor_choices(
        closes INTEGER PRIMARY KEY, observed REAL NOT NULL, version TEXT NOT NULL,
        technical TEXT NOT NULL, selected TEXT NOT NULL, decision TEXT NOT NULL,
        candidates TEXT NOT NULL, technical_actual INTEGER, selected_actual INTEGER);
    """)
    return c

def freeze_reference(dst, source_path, now):
    """Exactly one persistent copy, of aggregates only; no original DB writes."""
    frozen = dst.execute("SELECT cutoff,data FROM frozen_reference WHERE id=1").fetchone()
    if frozen:
        return float(frozen["cutoff"]), json.loads(frozen["data"])
    # Pick one latest actually issued original alert per officially settled contract.
    # Do not inflate counts by treating multiple phases of one contract as independent.
    with closing(source_open(source_path)) as src:
        rows = src.execute("""
            WITH ranked AS (
              SELECT a.ticker,a.direction,r.result,
                     ROW_NUMBER() OVER(PARTITION BY a.ticker ORDER BY a.sent_at DESC,a.phase DESC) AS rnk
              FROM kalshi_only_alerts a JOIN kalshi_only_results r ON r.ticker=a.ticker
              WHERE a.direction IN ('UP','DOWN') AND r.result IN ('yes','no')
                AND a.sent_at<r.observed_at AND r.observed_at<=? AND a.sent_at<?
            )
            SELECT ticker,direction,result FROM ranked WHERE rnk=1
            """, (now, now)).fetchall()
    data = {}
    for ticker, direction, result in rows:
        asset = next((name for name, series in zip(("BTC","ETH"), SERIES) if ticker.startswith(series+"-")), None)
        if asset is None:
            continue
        cell = data.setdefault(asset+"|"+direction, {"count":0,"wins":0})
        cell["count"] += 1
        cell["wins"] += int((direction == "UP") == (result == "yes"))
    if not data:
        return None  # no valid history yet: wait; do not lock an empty reference
    with dst:
        dst.execute("INSERT OR IGNORE INTO frozen_reference VALUES(1,?,?)", (now,json.dumps(data,sort_keys=True)))
    LOG.info("AUTO SUPERVISOR frozen historical reference · %s unique settled contracts · cutoff=%s",
             sum(x["count"] for x in data.values()), datetime.fromtimestamp(now, timezone.utc).isoformat())
    frozen = dst.execute("SELECT cutoff,data FROM frozen_reference WHERE id=1").fetchone()
    return float(frozen["cutoff"]), json.loads(frozen["data"])

def supervisor_candidates(study, now):
    """Only prequalified independent study candidates. Never invent or reverse signals."""
    candidates = []
    for row in study.execute("""
        SELECT ticker,asset,issued,closes,direction,model_id,ask,edge
        FROM observations
        WHERE action='CANDIDATE' AND actual IS NULL
          AND issued BETWEEN ? AND ? AND closes>=?
          AND direction IN ('UP','DOWN') AND model_id LIKE 'model:%'
        ORDER BY issued,ticker
        """,(now-SIGNAL_MAX_AGE,now,now+MIN_ENTRY_SECONDS)):
        c = dict(row)
        try:
            valid_series = c["asset"] in ("BTC","ETH") and c["ticker"].startswith(SERIES[("BTC","ETH").index(c["asset"])]+"-")
            if valid_series and 0 < float(c["ask"]) <= .65 and .05 <= float(c["edge"]) <= 1 and c["closes"]>c["issued"]:
                candidates.append(c)
        except (ValueError,TypeError,KeyError):
            continue
    return candidates

def supervisor_select(candidates, reference):
    """Reference may only reorder an actual technical tie; never create candidates."""
    ranked = sorted(candidates,key=lambda c:(-float(c["edge"]),float(c["issued"]),c["ticker"]))
    if not ranked:
        return None
    leader = ranked[0]
    tied = [c for c in ranked if float(leader["edge"])-float(c["edge"]) <= TIE_BAND+1e-9]
    def historic(c):
        x=reference.get(c["asset"]+"|"+c["direction"],{})
        n,w=x.get("count",0),x.get("wins",0)
        return (n,(w+1)/(n+2)) if n>=MIN_HISTORY and 0<=w<=n else (n,None)
    chosen, reason = leader, "PRIORIDAD_TECNICA"
    if len(tied)>1:
        scored=[(c,historic(c)) for c in tied]
        if all(h[1] is not None for _,h in scored):
            scored.sort(key=lambda x:(-x[1][1],-float(x[0]["edge"]),x[0]["ticker"]))
            # Static historic rates are descriptive; use only a clear difference.
            if scored[0][1][1]-scored[1][1][1]>=MIN_HISTORY_GAP:
                chosen=scored[0][0]
                reason="DESEMPATE_HISTORICO" if chosen["ticker"]!=leader["ticker"] else "HISTORIA_CONFIRMA_TECNICO"
            else: reason="EMPATE_HISTORICO_NO_CONCLUYENTE"
        else: reason="HISTORIA_INSUFICIENTE"
    audit=[{**c,"historical_n":historic(c)[0],"historical_smoothed_rate":historic(c)[1],
            "within_technical_tie":any(c["ticker"]==t["ticker"] for t in tied)} for c in ranked]
    return leader,chosen,reason,audit

def supervisor_step(dst, now, source_path=SOURCE, study_path=STUDY_DB):
    """Independent audit, one comparison per contract close time, settled by study results."""
    try:
        snapshot=freeze_reference(dst,source_path,now)
    except (sqlite3.Error,OSError,ValueError):
        snapshot=None
    ref=snapshot[1] if snapshot else {}
    with closing(source_open(study_path)) as study:
        candidates=supervisor_candidates(study,now)
        buckets={}
        for c in candidates:
            buckets.setdefault(round(c["closes"]),[]).append(c)
        for closes, options in buckets.items():
            if dst.execute("SELECT 1 FROM supervisor_choices WHERE closes=?",(closes,)).fetchone():
                continue
            # Briefly allow BTC and ETH observations from the same window to arrive.
            # Never wait beyond the original prediction's freshness limit.
            if len(options)==1 and now-options[0]["issued"]<10:
                continue
            leader,chosen,reason,audit=supervisor_select(options,ref)
            with dst:
                dst.execute("""INSERT OR IGNORE INTO supervisor_choices
                 (closes,observed,version,technical,selected,decision,candidates)
                 VALUES(?,?,?,?,?,?,?)""",(closes,now,SUPERVISOR_VERSION,json.dumps(leader),
                    json.dumps(chosen),reason,json.dumps(audit)))
            LOG.info("AUTO SUPERVISOR COMPARE %s technical=%s %s selected=%s %s candidates=%s",
                     reason,leader["asset"],leader["direction"],chosen["asset"],chosen["direction"],len(options))
        for r in dst.execute("""SELECT * FROM supervisor_choices
                WHERE closes<=? AND (technical_actual IS NULL OR selected_actual IS NULL)
                ORDER BY closes DESC LIMIT 40""",(now,)).fetchall():
            def actual(payload):
                candidate=json.loads(payload)
                observed=study.execute("SELECT actual,settled FROM observations WHERE ticker=?",(candidate["ticker"],)).fetchone()
                if observed and observed["actual"] in (0,1) and observed["settled"] is not None and observed["settled"]>=r["closes"] and observed["settled"]<=now:
                    return int((candidate["direction"]=="UP")==bool(observed["actual"]))
                return None
            a,b=actual(r["technical"]),actual(r["selected"])
            with dst:
                dst.execute("UPDATE supervisor_choices SET technical_actual=COALESCE(technical_actual,?),selected_actual=COALESCE(selected_actual,?) WHERE closes=?",(a,b,r["closes"]))
            if a is not None and b is not None:
                LOG.info("AUTO SUPERVISOR SETTLED %s technical=%s selected=%s",r["decision"],a,b)


def supervisor_paper_step(audit_db, paper_db, now, get_market):
    """Execute only the selected technical candidate in a separate virtual account."""
    with paper_db:
        manage(paper_db,now,get_market)
    for row in audit_db.execute("SELECT selected,decision FROM supervisor_choices WHERE observed>=? ORDER BY observed",(now-SIGNAL_LOOKBACK,)).fetchall():
        c=json.loads(row["selected"])
        signal=dict(id="experimental:"+c["ticker"],kind="INDIVIDUAL",issued=c["issued"],
                    legs=[(c["ticker"],c["direction"])],version=SUPERVISOR_VERSION,close=c["closes"])
        # Reuses genuine executable quote, freshness, price, spread, size, cash,
        # exposure and daily loss checks. The selector has no power to waive them.
        with paper_db:
            enter(paper_db,signal,now,get_market,leg_cap=SUPERVISOR_LEG_BUDGET,max_exposure=SUPERVISOR_MAX_EXPOSURE,daily_risk=SUPERVISOR_DAILY_RISK,stop_cents=LEGACY_STOP_CENTS)
    # No Telegram notices are sent for this account; do not allow notices to grow.
    with paper_db:
        paper_db.execute("DELETE FROM notices WHERE attempted IS NULL")

def supervisor_run():
    """Own thread, DB connections and HTTP session; no dependence on primary entry loop."""
    session=requests.Session()
    session.headers["User-Agent"]="RafaAutoKalshiExperimental/1.0"
    def technical_market(ticker):
        if not any(ticker.startswith(s+"-") for s in SERIES):
            return None
        try:
            r=session.get(BASE+"/markets/"+urlquote(ticker,safe=""),timeout=(2,3))
            r.raise_for_status()
            m=r.json().get("market",{})
            return m if m.get("ticker")==ticker else None
        except (requests.RequestException,ValueError):
            return None
    audit=paper=None
    last_compare=last_report=0
    LOG.info("AUTO SUPERVISOR experimental · independent simulated account · historical tie only")
    while True:
        now=time.time()
        try:
            if audit is None:
                audit=supervisor_open()
            if paper is None:
                paper=init(SUPERVISOR_PAPER_DB)
            if now-last_compare>=10:
                last_compare=now
                try:
                    supervisor_step(audit,now)
                except (sqlite3.Error,OSError,ValueError,TypeError,KeyError):
                    LOG.warning("AUTO SUPERVISOR waiting for study/history · isolated trial")
            supervisor_paper_step(audit,paper,time.time(),technical_market)
            if now-last_report>=300:
                last_report=now
                frozen=audit.execute("SELECT cutoff,data FROM frozen_reference WHERE id=1").fetchone()
                num=sum(r["count"] for r in json.loads(frozen["data"]).values()) if frozen else 0
                count,compared,changed,base,selected=audit.execute("""SELECT COUNT(*),
                    COALESCE(SUM(technical_actual IS NOT NULL AND selected_actual IS NOT NULL),0),
                    COALESCE(SUM(decision='DESEMPATE_HISTORICO'),0),
                    COALESCE(SUM(CASE WHEN technical_actual IS NOT NULL AND selected_actual IS NOT NULL THEN technical_actual ELSE 0 END),0),
                    COALESCE(SUM(CASE WHEN technical_actual IS NOT NULL AND selected_actual IS NOT NULL THEN selected_actual ELSE 0 END),0)
                    FROM supervisor_choices""").fetchone()
                LOG.info("AUTO SUPERVISOR REPORT reference=%s candidates=%s compared=%s changed=%s technical_hits=%s selected_hits=%s paper=%s",
                         num,count,compared,changed,base,selected,stats(paper)[:3])
        except Exception:
            LOG.exception("AUTO SUPERVISOR trial failed; primary execution remains independent")
            for c in (audit,paper):
                if c:
                    try:c.rollback()
                    except sqlite3.Error:pass
        time.sleep(3)

# The three prior shadow patterns now provide the only main paper entries.
# Use the same quote samples as the dashboard, never an old alert or a shadow fill.
SSS_CACHE = {}

def sss_spot(asset, now):
    cached = SSS_CACHE.get(asset)
    if cached and 0 <= now-cached[0] <= 5 and int(now//60)==int(cached[0]//60):
        return cached[1]
    out = []
    try:
        pair = "XBTUSD" if asset == "BTC" else "ETHUSD"
        r = SESSION.get("https://api.kraken.com/0/public/OHLC", params={"pair":pair,"interval":1}, timeout=(1.5,2))
        r.raise_for_status()
        data = r.json()
        if not data.get("error"):
            rows = next((v for k,v in data.get("result",{}).items() if k!="last" and isinstance(v,list)),[])
            out = [tuple(map(float,(b[0],b[1],b[2],b[3],b[4],b[6]))) for b in rows[-(40 if asset=="ETH" else 25):] if isinstance(b,list) and len(b)>=7]
    except (requests.RequestException,ValueError,TypeError,AttributeError):
        pass
    SSS_CACHE[asset] = (now,out)
    return out

def sss_valid(b):
    return len(b)==6 and all(map(math.isfinite,b)) and b[3]>0 and b[2]>=max(b[1],b[4]) and b[3]<=min(b[1],b[4]) and b[5]>=0

def sss_median(vals):
    return sorted(vals)[len(vals)//2]

def sss_consecutive(times):
    return all(b-a==60 for a,b in zip(times,times[1:]))

def sss_patterns(bars):
    if len(bars)<13:
        return []
    bars=bars[-13:]
    if not all(map(sss_valid,bars)) or not sss_consecutive([b[0] for b in bars]):
        return []
    last, recent=bars[-1],bars[:-1]
    _,o,high,low,c,v=last
    typ=sss_median([b[2]-b[3] for b in recent])
    vol=sss_median([b[5] for b in recent])
    if typ<=0 or vol<=0 or not 0<high-low<=2.6*typ or v<.85*vol:
        return []
    a,p=recent[-2:]
    pre=recent[:-3]
    trend=sum(b[4] for b in pre)/len(pre)
    middle=(high+low)/2
    base=min(b[3] for b in recent[-6:-2])
    near=lambda d: 0<=d<=2.5*typ
    matches=[]
    if c>o and c>p[2] and c>middle and min(p[3],a[3])<=trend and p[3]>=min(b[3] for b in recent[:-2]) and near(c-min(a[3],p[3])):
        matches.append(("S1","UP"))
    if a[2]>=max(b[2] for b in recent[-6:-2]) and p[2]<a[2] and c<min(p[3],a[3]) and c<o and c<middle and near(max(a[2],p[2])-c):
        matches.append(("S2","DOWN"))
    if c>o and c>max(p[2],a[2]) and c>middle and p[4]<p[1] and a[4]>trend+.5*typ and a[2]>=max(b[2] for b in recent[-5:-2]) and p[3]>=base and near(c-p[3]):
        matches.append(("S3","UP"))
    return matches

def sss_candidates(ticker, points, spot, m, now):
    if not m or m.get("ticker")!=ticker or m.get("status") not in ("active","open"):
        return [],"Contrato no disponible"
    opened,close=timestamp(m.get("open_time")),timestamp(m.get("close_time"))
    try:
        strike=float(m.get("floor_strike"))
    except (ValueError,TypeError):
        strike=0
    if opened is None or close is None or opened>now or close-now<90 or abs(close-opened-900)>60 or not math.isfinite(strike) or strike<=0:
        return [],"Contrato, nivel de referencia o tiempo no verificable"
    clean=sorted((t,p) for t,p in points if math.isfinite(t) and math.isfinite(p) and 0<=p<=100 and t<=now+2)
    if not clean or now-clean[-1][0]>25:
        return [],"Cotización desactualizada"
    buckets={}
    for t,p in clean:
        minute=int(t//60)*60
        if opened<=minute and minute+60<=now:
            buckets.setdefault(minute,[]).append(p)
    times=list(buckets)[-3:]
    if len(times)!=3 or not sss_consecutive(times) or any(len(buckets[t])<2 for t in times) or now-times[-1]-60>65:
        return [],"Esperando 3 velas cerradas del contrato"
    bars=sorted((b for b in spot if len(b)==6 and math.isfinite(b[0]) and b[0]+60<=now),key=lambda b:b[0])[-13:]
    if len(bars)!=13 or not all(map(sss_valid,bars)) or not sss_consecutive([b[0] for b in bars]) or now-bars[-1][0]-60>65:
        return [],"Velas recientes de Kraken incompletas"
    b=bars[-1]
    active=next((x for x in spot if sss_valid(x) and x[0]==b[0]+60 and 0<=now-x[0]<60),None)
    if active is None:
        return [],"Esperando vela actual de Kraken"
    variants=sss_patterns(bars)
    if not variants:
        return [],"Sin patrón confirmado S1/S2/S3"
    typ=sss_median([x[2]-x[3] for x in bars[:-1]])
    first,last=buckets[times[0]],buckets[times[-1]]
    signals=[]
    for pattern,direction in variants:
        sign=1 if direction=="UP" else -1
        quote=top(m,SIDES[direction])
        if not quote:
            continue
        bid,ask,_,_=quote
        if sign*(last[-1]-first[-1])<3 or sign*(last[-1]-last[0])<=0 or sign*(clean[-1][1]-last[-1])< -3 or sign*(active[4]-strike)<=0 or sign*(active[4]-b[4])< -.5*typ or not 30<=ask<=65 or not 0<=ask-bid<=8:
            continue
        signals.append(dict(id="sss:"+ticker+":"+pattern,kind="INDIVIDUAL",issued=min(clean[-1][0],now),legs=[(ticker,direction)],version=VERSION,close=close,sss_pattern=pattern))
    return signals, ("Coincidencia "+"/".join(x["sss_pattern"] for x in signals) if signals else "Patrón detectado sin confirmación de precio o cotización")

def sss_input(src, series, now):
    latest=src.execute("SELECT ticker,observed_at FROM kalshi_only_samples WHERE ticker LIKE ? AND observed_at BETWEEN ? AND ? ORDER BY observed_at DESC LIMIT 1",(series+"-%",now-25,now+2)).fetchone()
    if not latest:
        return None,[]
    ticker=latest["ticker"]
    if not ticker.startswith(series+"-"):
        return None,[]
    rows=src.execute("SELECT observed_at,yes_mid FROM kalshi_only_samples WHERE ticker=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at DESC LIMIT 500",(ticker,now-1000,now+2)).fetchall()
    points=[]
    for row in rows:
        try:
            p=round(float(row["yes_mid"])*100,3)
            if 0<=p<=100:
                points.append((float(row["observed_at"]),p))
        except (TypeError,ValueError):
            continue
    return ticker,points

def btc_repeat_verdict(main, shadow, signal, now):
    """Paper only: compare the exact BTC variant and side, without importing another bot."""
    if signal.get("kind") != "INDIVIDUAL" or len(signal.get("legs") or []) != 1:
        return False, "BTC: no se verifica un patrón individual"
    ticker, direction = signal["legs"][0]
    variant = signal.get("sss_pattern")
    if (not ticker.startswith(SERIES[0]+"-") or variant not in ("S1","S2","S3")
            or direction != ("DOWN" if variant=="S2" else "UP")
            or signal["id"] != "sss:"+ticker+":"+variant or signal.get("version") != VERSION):
        return False, "BTC: patrón o lado sin identificación exacta"
    recent={}
    # Historical main wins/losses take priority over any duplicate virtual comparison.
    for ledger in (main,shadow):
        if ledger is None: continue
        records=ledger.execute("""SELECT p.ticker,p.closed,p.net,p.qty FROM positions p
            JOIN groups g ON p.group_id=g.id
            WHERE g.kind='INDIVIDUAL' AND g.version=? AND p.ticker LIKE ?
              AND p.side=? AND p.closed>=? AND p.closed<? AND p.ticker<>?
              AND p.net IS NOT NULL AND p.qty>0 AND g.id=('sss:'||p.ticker||':'||?)
            ORDER BY p.closed DESC,p.ticker LIMIT 60""",
            (VERSION,SERIES[0]+"-%",SIDES[direction],now-28*86400,now,ticker,variant)).fetchall()
        for row in records:
            recent.setdefault(row[0],(float(row[1]),int(row[2]),int(row[3])))
    rows=sorted(recent.values())[-60:]
    def label() -> str:
        return f"BTC {variant} {direction} · {sum(r[1]>0 for r in rows)}/{len(rows)} ganadas"
    if len(rows)<12:
        return False,label()+" · faltan cierres comparables (12 mínimo)"
    date=lambda r:datetime.fromtimestamp(r[0],PATTERN_TZ).date()
    days=sorted(set(map(date,rows)))
    winning_days={date(r) for r in rows if r[1]>0}
    if len(days)<3 or len(winning_days)<2:
        return False,label()+" · aún no repite en suficientes días"
    split=days[len(days)*2//3]
    older=[r for r in rows if date(r)<split]
    newer=[r for r in rows if date(r)>=split]
    stressed=lambda rs:sum(net-BTC_REPEAT_STRESS_CENTS*qty for _,net,qty in rs)
    if len(older)<6 or len(newer)<4:
        return False,label()+" · faltan cierres en la validación posterior"
    if stressed(older)<=0 or stressed(newer)<=0 or 2*sum(r[1]>0 for r in newer)<=len(newer):
        return False,label()+" · no repite ganancia neta con 2¢ extra por contrato"
    return True,label()+" · repetición validada después de costos"

PATTERN82_LABEL = "Nuevo rebote + Impulso temprano + Giro visual confirmado"
PATTERN82_VERSION = "paper-v1.0-panel-82"
PATTERN82_MAX_AGE = 15
PATTERN82_SAMPLE = None

def pattern82_kraken_rows(session, route, **params):
    r = session.get("https://api.kraken.com/0/public/"+route,
                    params={"pair":"XBTUSD", **params}, timeout=(2,3))
    r.raise_for_status()
    data = r.json()
    if data.get("error"):
        raise ValueError("Kraken returned no usable snapshot")
    results = data["result"]
    return next(v for key,v in results.items() if key!="last")

def pattern82_read_spot(candles,trades,now):
    bars=[dict(time=int(x[0])*1000,open=float(x[1]),high=float(x[2]),low=float(x[3]),
               close=float(x[4]),volume=float(x[6])) for x in candles[-90:]]
    qty={"b":0.0,"s":0.0}; usd={"b":0.0,"s":0.0}; count=0; last=None
    for x in trades:
        px,vol,t=map(float,x[:3]); side=x[3]
        if side not in qty or not all(map(math.isfinite,(px,vol,t))) or not now-30<=t<=now+2 or px<=0 or vol<=0:
            continue
        qty[side]+=vol; usd[side]+=px*vol; count+=1
        if last is None or t>=last[0]:
            last=(t,px)
    if last is None or last[0]<now-PATTERN82_MAX_AGE or count<5:
        return None
    return dict(snapshot=now,spot_event=last[0],price=last[1],signalCandles=bars,
        tradeFlow=dict(fresh=True,trade_count=count,buy_usd=usd["b"],sell_usd=usd["s"],
        buy_share=usd["b"]/(usd["b"]+usd["s"]),total_qty=sum(qty.values())))

def pattern82_refresh():
    # Dedicated read-only public-data thread, independent from S1/S2/S3.
    global PATTERN82_SAMPLE
    with requests.Session() as session:
        while True:
            try:
                candles=pattern82_kraken_rows(session,"OHLC",interval=1)
                trades=pattern82_kraken_rows(session,"Trades")
                PATTERN82_SAMPLE=(time.time(),candles,trades)
            except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, StopIteration):
                PATTERN82_SAMPLE=None
            time.sleep(8)

def pattern82_analyze(data,now):
    out=subprocess.run(["node",str(Path(__file__).with_name("rafa_panel_patterns.js"))],
                       input=json.dumps({"data":{"BTC":data},"now":round(now*1000)},allow_nan=False),
                       capture_output=True,text=True,check=True,timeout=1.5)
    return json.loads(out.stdout)

def pattern82_candidate(ticker,m,now,quote_at,sample,analyze=pattern82_analyze):
    if not m or m.get("ticker")!=ticker or not ticker.startswith(SERIES[0]+"-") or not sample:
        return None
    close,opened=timestamp(m.get("close_time")),timestamp(m.get("open_time"))
    q=top(m,"yes")
    if (not q or not opened or not close or abs(close-opened-900)>60 or not opened<=now<close
        or close-now<90 or m.get("status") not in ("active","open")
        or not 0<=now-quote_at<=6 or not 0<=now-sample["snapshot"]<=PATTERN82_MAX_AGE
        or not -2<=now-sample["spot_event"]<=PATTERN82_MAX_AGE):
        return None
    bid,ask,_,size=q
    if not 30<=ask<=65 or ask-bid>MAX_SPREAD or size<=0:
        return None
    result=analyze({**sample,"market":m,"marketUpdatedAt":
                    datetime.fromtimestamp(quote_at,timezone.utc).isoformat()},now)
    chosen=result.get("assets",{}).get("BTC",{}).get("chosen") or {}
    if (chosen.get("reason")!=PATTERN82_LABEL or chosen.get("dir")!="UP"
        or chosen.get("ticker")!=ticker or abs((chosen.get("close") or 0)/1000-close)>1):
        return None
    return dict(id="panel82:"+ticker,kind="INDIVIDUAL",issued=now,version=PATTERN82_VERSION,
                legs=[(ticker,"UP")],close=close,panel_pattern=PATTERN82_LABEL)

BREAKER_LABEL = "Breaker bajista/BOS/FVG/Fibonacci"
BREAKER_VERSION = "paper-v1-eth-breaker"

def breaker_analyze(spot,now):
    bars=[dict(time=int(t*1000),open=o,high=h,low=l,close=c,volume=v)
          for t,o,h,l,c,v in spot]
    out=subprocess.run(["node",str(Path(__file__).with_name("rafa_panel_patterns.js"))],
        input=json.dumps({"mode":"eth-breaker","bars":bars,"now":round(now*1000)},allow_nan=False),
        capture_output=True,text=True,check=True,timeout=1.5)
    return json.loads(out.stdout)

def breaker_candidate(ticker,m,now,quote_at,spot,analyze=breaker_analyze):
    if (not ticker.startswith(SERIES[1]+"-") or not m or m.get("ticker")!=ticker
        or m.get("status") not in ("active","open") or not 0<=now-quote_at<=6):
        return None
    opened,close=timestamp(m.get("open_time")),timestamp(m.get("close_time"))
    if opened is None or close is None or not opened<=now<close or not 899<=close-opened<=910 or close-now<90:
        return None
    q=top(m,"no")
    if not q or not 30<=q[1]<=65 or not 0<=q[1]-q[0]<=MAX_SPREAD or q[3]<=0 or len(spot)<36:
        return None
    match=analyze(spot,now)
    if not isinstance(match,dict) or match.get("pattern")!="breaker" or match.get("direction")!="DOWN":
        return None
    issued=match.get("closedAt",0)/1000
    if not opened<issued<=quote_at or now-issued>55:
        return None
    return dict(id="eth-breaker:"+ticker,kind="INDIVIDUAL",issued=issued,version=BREAKER_VERSION,
                legs=[(ticker,"DOWN")],close=close,breaker_pattern=BREAKER_LABEL)

def sss_main_scan(db, src, now, btc_shadow=None):
    for asset,series in zip(("BTC","ETH"),SERIES):
        ticker,points=sss_input(src,series,now)
        if not ticker:
            yield asset,"Esperando datos recientes del contrato"
            continue
        if db.execute("SELECT 1 FROM positions p JOIN groups g ON p.group_id=g.id WHERE p.ticker=? AND g.kind='INDIVIDUAL'",(ticker,)).fetchone():
            yield asset,"Contrato ya operado"
            continue
        spot=sss_spot(asset,time.time())
        quote_started=time.time()
        m=market(ticker)
        asof=time.time()
        candidates,reason=sss_candidates(ticker,points,spot,m,asof)
        guarded=[]
        for sig in candidates:
            if time.time()-asof>3:
                break
            observed=time.time()
            if asset=="BTC":
                try: allowed,why=btc_repeat_verdict(db,btc_shadow,sig,observed)
                except (sqlite3.Error,TypeError,ValueError,OverflowError):
                    allowed,why=False,"BTC: historial no verificable"
                if not allowed:
                    guarded.append(why)
                    if not db.execute("SELECT 1 FROM decisions WHERE id=?",(sig["id"],)).fetchone():
                        with db:
                            decide(db,sig,observed,"OMITIDA",why+" · solo prueba separada")
                        if btc_shadow is not None:
                            try:
                                # One independent observation at a time, identical quote and fees.
                                if not btc_shadow.execute("SELECT 1 FROM positions WHERE closed IS NULL").fetchone():
                                    with btc_shadow:
                                        enter(btc_shadow,sig,observed,get_market=lambda t:m if t==ticker else None,
                                              make_notice=False)
                            except (sqlite3.Error,ValueError):
                                LOG.warning("BTC repeat shadow: observación no disponible")
                    continue
            with db:
                enter(db,sig,observed,get_market=lambda t:m if t==ticker else None)
            if db.execute("SELECT 1 FROM groups WHERE id=?",(sig["id"],)).fetchone():
                LOG.info("PAPER SSS COMPRA SIMULADA %s %s %s",asset,sig["sss_pattern"],ticker)
                guarded=[]
                break
        if asset=="BTC" and not db.execute("SELECT 1 FROM positions p JOIN groups g ON p.group_id=g.id WHERE p.ticker=? AND g.kind='INDIVIDUAL'",(ticker,)).fetchone():
            try:
                this_scan=time.time()
                cache=PATTERN82_SAMPLE
                sample=pattern82_read_spot(cache[1],cache[2],this_scan) if cache and 0<=this_scan-cache[0]<=PATTERN82_MAX_AGE else None
                sig=pattern82_candidate(ticker,m,this_scan,asof,sample)
                if sig and time.time()-asof<=6:
                    with db:
                        enter(db,sig,time.time(),get_market=lambda t:m if t==ticker else None,make_notice=False)
                    if db.execute("SELECT 1 FROM groups WHERE id=?",(sig["id"],)).fetchone():
                        LOG.info("PAPER Panel 8:2 COMPRA SIMULADA %s · %s",ticker,PATTERN82_LABEL)
                        yield asset,"Compra simulada · "+PATTERN82_LABEL
                        continue
            except (sqlite3.Error, subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError):
                LOG.warning("PAPER Panel 8:2: evaluación no disponible, S1/S2/S3 intactos")
        if asset=="ETH" and not db.execute("SELECT 1 FROM positions p JOIN groups g ON g.id=p.group_id WHERE p.ticker=? AND g.kind='INDIVIDUAL'",(ticker,)).fetchone():
            try:
                t=time.time()
                sig=breaker_candidate(ticker,m,t,asof,spot) if 0<=t-quote_started<=6 else None
                if sig and time.time()-quote_started<=6:
                    with db:
                        enter(db,sig,time.time(),get_market=lambda k:m if k==ticker else None,make_notice=False)
                    if db.execute("SELECT 1 FROM groups WHERE id=?",(sig["id"],)).fetchone():
                        LOG.info("PAPER Breaker ETH DOWN COMPRA SIMULADA %s",ticker)
                        yield asset,"Compra simulada · "+BREAKER_LABEL
                        continue
            except (sqlite3.Error,subprocess.SubprocessError,OSError,ValueError,TypeError,KeyError):
                LOG.warning("PAPER Breaker ETH DOWN: evaluación no disponible, S1/S2/S3 intactos")
        yield asset," · ".join(guarded)+" · sin nueva entrada" if guarded else reason

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    db=init()
    import threading
    threading.Thread(target=pattern82_refresh,name="rafa-paper-panel82-kraken",daemon=True).start()
    LOG.info("RAFA AUTO KALSHI PAPER active · %s · S1/S2/S3 + Patrón 8:2 + Breaker ETH DOWN en simulación · sin órdenes reales",VERSION)
    last_report=0
    last_old_review=0
    old_db=None
    btc_shadow=None
    last_btc_shadow=0
    LOG.info("PAPER BTC repeat gate active · solo patrón ganador repetido · S1/S2/S3 · 12 / 3 días · solo BTC")
    if SUPERVISOR_ENABLED:
        import threading
        threading.Thread(target=supervisor_run,name="rafa-experimental-supervisor",daemon=True).start()
    while True:
        now=time.time()
        try:
            with db: manage(db,now)
            if btc_shadow is None:
                try: btc_shadow=init(BTC_REPEAT_SHADOW_DB)
                except (OSError,sqlite3.Error): LOG.warning("BTC repeat shadow: registro no disponible")
            try:
                with closing(source_open()) as src:
                    diagnostic=dict(sss_main_scan(db,src,now,btc_shadow))
            except sqlite3.Error:
                diagnostic={"source":"Esperando el registro de cotizaciones de Rafa"}
                LOG.warning("PAPER SSS esperando cotizaciones")
            # Preserve any old independent shadow positions through their exit;
            # never add to the superseded training ledger.
            if now-last_old_review>=30 and Path(PATTERN_DB).exists():
                try:
                    if old_db is None:
                        old_db=init(PATTERN_DB)
                    with old_db:
                        manage(old_db,now)
                except (sqlite3.Error,OSError):
                    LOG.warning("PAPER SSS historial anterior pendiente de revisión")
                last_old_review=now
            deliver(db,combo_enabled=False)
            if btc_shadow is not None and now-last_btc_shadow>=8:
                last_btc_shadow=now
                try:
                    with btc_shadow:
                        manage(btc_shadow,time.time())
                        # This ledger never delivers alerts or contributes to the bot's saldo.
                        btc_shadow.execute("DELETE FROM notices")
                except (OSError,sqlite3.Error,ValueError):
                    LOG.warning("BTC repeat shadow: cierre pendiente de verificación")
            if now-last_report>=60:
                LOG.info("PAPER SSS diagnóstico %s",diagnostic)
                LOG.info("PAPER summary combo=%s individual=%s",stats(db,"COMBO")[:3],stats(db,"INDIVIDUAL")[:3])
                last_report=now
        except Exception:
            LOG.exception("Paper loop failed; Rafa core remains independent")
        time.sleep(3)

if __name__=="__main__": main()


