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
LEG_BUDGET = 30000  # Total virtual cost including fees; both combo legs share this cap.
MAX_EXPOSURE = 30000  # Cap aggregate open worst-case cost as well.
MAIN_STOP_CENTS = 20
LEGACY_STOP_CENTS = 10
SUPERVISOR_LEG_BUDGET = 10000
SUPERVISOR_MAX_EXPOSURE = 10000
SUPERVISOR_DAILY_RISK = 15000
DAILY_RISK = 100000
MAX_ASK = 75
MAX_SPREAD = 6
MIN_ENTRY_SECONDS = 30
SIGNAL_MAX_AGE = 60  # original prediction age, never reset at ingestion
SIGNAL_LOOKBACK = 75  # log recently expired signals; never trade past SIGNAL_MAX_AGE
VERSION = "paper-v1.2"
COMBO_ENABLED = os.getenv("RAFA_AUTO_KALSHI_COMBO_ENABLED", "0").strip().lower() in ("1", "true", "yes")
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
    LOG.info("%s %s %s %s","SUPERVISOR PAPER" if s["version"]=="technical-shadow-v1" else "PAPER",s["kind"],decision,reason)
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


def enter(db,s,now,get_market=market,*,leg_cap=LEG_BUDGET,max_exposure=MAX_EXPOSURE,daily_risk=None,stop_cents=MAIN_STOP_CENTS):
    if db.execute("SELECT 1 FROM decisions WHERE id=?",(s["id"],)).fetchone(): return
    def reject(why): decide(db,s,now,"OMITIDA",why)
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
    note=f"Ejecución virtual por {money(cost)} / presupuesto efectivo {money(total_budget)} al ask mostrado"
    if total_budget<leg_cap: note+=" (tamaño ajustado al riesgo restante)"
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

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    db=init();start=float(db.execute("SELECT v FROM meta WHERE k='start'").fetchone()[0])
    with db: notice(db,"startup-paper-v1","🤖 RAFA AUTO KALSHI PRO · SIMULACIÓN ACTIVADA\nSaldo inicial virtual: $5,000.\nSeguimiento de señales originales BTC/ETH.\nCompra, venta y liquidación simuladas. Ninguna orden real.")
    LOG.info("RAFA AUTO KALSHI PAPER active · %s · initial virtual USD 5000 · no real orders · max signal age %ss · adaptive risk sizing · buy max %s · daily risk %s · stop %s cents for new positions",VERSION,SIGNAL_MAX_AGE,money(LEG_BUDGET),money(DAILY_RISK),MAIN_STOP_CENTS)
    LOG.info("RAFA AUTO KALSHI combo entries and notices: %s", "enabled" if COMBO_ENABLED else "paused")
    last_report=0
    if SUPERVISOR_ENABLED:
        import threading
        threading.Thread(target=supervisor_run,name="rafa-experimental-supervisor",daemon=True).start()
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
