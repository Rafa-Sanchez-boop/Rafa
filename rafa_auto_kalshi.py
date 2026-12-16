"""Paper-only execution of Rafa's persisted, emitted predictions. No order API or API credentials."""
from __future__ import annotations
import logging, os, sqlite3, time, json
from decimal import Decimal, ROUND_UP
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
from urllib.parse import quote as urlquote
import requests

LOG = logging.getLogger("rafa-auto-kalshi")
BASE = "https://external-api.kalshi.com/trade-api/v2"
SOURCE = os.getenv("DB_PATH", "/var/data/kalshi_bot.sqlite3")
DEST = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_kalshi.sqlite3")
INITIAL = 500000  # USD cents, entirely virtual
LEG_BUDGET = 10000  # Max entry cost for a single asset; combos share this budget.
MAX_EXPOSURE = 10000
DAILY_RISK = 15000
MAX_ASK = 75
MAX_SPREAD = 6
MIN_ENTRY_SECONDS = 30
SIGNAL_MAX_AGE = 60  # original prediction age, never reset at ingestion
SIGNAL_LOOKBACK = 75  # log recently expired signals; never trade past SIGNAL_MAX_AGE
VERSION = "paper-v1.1"
SERIES = (os.getenv("KALSHI_SERIES", "KXBTC15M"), os.getenv("KALSHI_ETH_SERIES", "KXETH15M"))
PHASES = ("LEARNED", "EARLY_ENTRY", "FALSE_IMPULSE", "OPEN_IMPULSE", "MID_5M", "EARLY_5M", "LAST_5M")
SIDES = {"UP": "yes", "DOWN": "no"}
SESSION = requests.Session()
SESSION.headers["User-Agent"] = "RafaAutoKalshiPaper/1.0"

def money(c): return f"${c/100:,.2f}"
def day(t): return datetime.fromtimestamp(t, timezone.utc).date().isoformat()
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
    """)
    db.execute("INSERT OR IGNORE INTO meta VALUES('start',?)",(str(time.time() if now is None else now),))
    db.commit()
    return db

def signals(src, cutoff):
    result=[]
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
    LOG.info("PAPER %s %s %s",s["kind"],decision,reason)
def stats(db,kind=None):
    where=" WHERE closed IS NOT NULL"+(" AND kind=?" if kind else "")
    args=(kind,) if kind else ()
    n,w,p=db.execute("SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(net),0) FROM groups"+where,args).fetchone()
    realized=db.execute("SELECT COALESCE(SUM(net),0) FROM positions WHERE closed IS NOT NULL").fetchone()[0]
    reserved=db.execute("SELECT COALESCE(SUM(qty*entry+entry_fee),0) FROM positions WHERE closed IS NULL").fetchone()[0]
    return n,w,p,INITIAL+realized-reserved,reserved

def notice(db,key,msg):
    db.execute("INSERT OR IGNORE INTO notices(id,message) VALUES(?,?)",(key,msg))
def risk_components(db,now):
    # Gross realized losses on the UTC day + worst-case open principal.
    # Winners do not refill the daily loss allowance.
    start=datetime.fromisoformat(day(now)).replace(tzinfo=timezone.utc).timestamp()
    loss=db.execute("SELECT COALESCE(SUM(-net),0) FROM positions WHERE closed>=? AND net<0",(start,)).fetchone()[0]
    _,_,_,cash,reserved=stats(db)
    exposure_remaining=max(0,MAX_EXPOSURE-reserved)
    daily_remaining=max(0,DAILY_RISK-loss-reserved)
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


def enter(db,s,now,get_market=market):
    if db.execute("SELECT 1 FROM decisions WHERE id=?",(s["id"],)).fetchone(): return
    def reject(why): decide(db,s,now,"OMITIDA",why)
    age=now-s["issued"]
    if age<0: return reject("Marca temporal futura; no se ejecuta")
    if age>SIGNAL_MAX_AGE: return reject(f"Señal vencida: {age:.1f}s > {SIGNAL_MAX_AGE}s")
    if len(s["legs"])!=(2 if s["kind"]=="COMBO" else 1): return reject("Número de patas inválido")
    initial_risk=risk_components(db,now)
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
        if ask>MAX_ASK: return reject(f"Precio tardío: {ticker} {direction} ask {ask}¢ > máximo {MAX_ASK}¢")
        if ask-bid>MAX_SPREAD: return reject(f"Spread amplio: {ticker} {direction} spread {ask-bid}¢ > máximo {MAX_SPREAD}¢ (bid {bid}¢ / ask {ask}¢)")
        if size<=0: return reject(f"Liquidez insuficiente: {ticker} {direction} sin profundidad al ask")
        quotes.append((ticker,side,size,ask,close))
    elapsed=time.monotonic()-started
    if elapsed>6: return reject(f"Cotización vencida durante verificación: {elapsed:.1f}s > 6s")
    if now+elapsed-s["issued"]>SIGNAL_MAX_AGE: return reject(f"Señal vencida durante verificación: {now+elapsed-s['issued']:.1f}s > {SIGNAL_MAX_AGE}s")
    if any(c-now-elapsed<MIN_ENTRY_SECONDS for *_,c in quotes): return reject("Cierre demasiado próximo durante verificación")
    now+=elapsed
    # Size at the END of verification against the actual available risk. In
    # a combo both legs must fit within equal shares; never buy only one.
    current_risk=risk_components(db,now)
    total_budget=min(LEG_BUDGET,current_risk["available"])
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
        db.execute("INSERT INTO positions(id,group_id,ticker,side,qty,entry,entry_fee,close_at,opened) VALUES(?,?,?,?,?,?,?,?,?)",(s["id"]+"|"+ticker,s["id"],ticker,side,qty,ask,f,close,now))
    note=f"Ejecución virtual por {money(cost)} / presupuesto efectivo {money(total_budget)} al ask mostrado"
    if total_budget<LEG_BUDGET: note+=" (tamaño ajustado al riesgo restante)"
    decide(db,s,now,"COMPRADA",note)
    notice(db,"entry:"+s["id"],"🤖 RAFA AUTO KALSHI · SIMULACIÓN\nCOMPRA "+s["kind"]+"\n"+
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
    n,w,agg,cash,reserved=stats(db,kind)
    legs=db.execute("SELECT ticker,side,entry,exit,net,reason FROM positions WHERE group_id=?",(group,)).fetchall()
    notice(db,"close:"+group,"🤖 RAFA AUTO KALSHI · SIMULACIÓN\nCIERRE "+kind+"\n"+
        "\n".join(f"{x[0].split('-')[0]} {'UP' if x[1]=='yes' else 'DOWN'} {money(x[2])} → {money(x[3])} · {money(x[4])} ({x[5]})" for x in legs)+
        f"\nResultado neto: {money(total)}\n{kind}: {n} cerradas / {w} positivas · {money(agg)}\nSaldo disponible: {money(cash)} · capital comprometido: {money(reserved)}")
    if n>=200:
        notice(db,"milestone200:"+kind,f"RAFA AUTO KALSHI · 200 operaciones {kind} evaluadas. {w}/{n} positivas; neto después de costes estimados: {money(agg)}. Revisar resultados antes de ajustar parámetros.")
    LOG.info("PAPER CLOSED %s net_cents=%s count=%s",kind,total,n)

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
        stop=(bid-p["entry"]<=-10)
        if target or stop or p["close_at"]-now<=15:
            close_position(db,p,bid,now,"Objetivo" if target else "Stop" if stop else "Salida por tiempo")

def deliver(db):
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

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    db=init();start=float(db.execute("SELECT v FROM meta WHERE k='start'").fetchone()[0])
    with db: notice(db,"startup-paper-v1","🤖 RAFA AUTO KALSHI PRO · SIMULACIÓN ACTIVADA\nSaldo inicial virtual: $5,000.\nSeguimiento de señales originales BTC/ETH y combos últimos 3 min.\nCompra, venta y liquidación simuladas. Ninguna orden real.")
    LOG.info("RAFA AUTO KALSHI PAPER active · %s · initial virtual USD 5000 · no real orders · max signal age %ss · adaptive risk sizing",VERSION,SIGNAL_MAX_AGE)
    last_report=0
    while True:
        now=time.time()
        try:
            with db: manage(db,now)
            try:
                with closing(source_open()) as src: candidates=signals(src,max(start,now-SIGNAL_LOOKBACK))
            except sqlite3.Error:
                candidates=[]
                LOG.warning("Paper waiting for Rafa predictions database")
            for s in candidates:
                with db: enter(db,s,time.time())
            deliver(db)
            if now-last_report>=300:
                LOG.info("PAPER summary combo=%s individual=%s",stats(db,"COMBO")[:3],stats(db,"INDIVIDUAL")[:3])
                last_report=now
        except Exception: LOG.exception("Paper loop failed; Rafa core remains independent")
        time.sleep(3)

if __name__=="__main__": main()

