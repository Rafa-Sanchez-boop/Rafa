"""Paired observation in a separate SQLite file; the trading engine is read-only."""
import logging, os, sqlite3, time
from contextlib import closing
from rafa_auto_kalshi import SOURCE, DEST, fee, market, stop_trigger, top, source_open

DB = os.path.join(os.path.dirname(SOURCE) or ".", "rafa_auto_rr_shadow.sqlite3")
CAP = 5000
MAX_GAP = 20
LOG = logging.getLogger("rafa-auto-shadow-rr")

def plan(entry, stop, max_qty):
    if not 0 < stop < entry < 100 or max_qty <= 0:
        return None, "Stop sin distancia válida"
    def loss(q):
        return q*(entry-stop)+fee(q,entry)+fee(q,stop)
    lo,hi=0,max_qty
    while lo<hi:
        mid=(lo+hi+1)//2
        if loss(mid)<=CAP: lo=mid
        else: hi=mid-1
    if not lo:
        return None, "Riesgo por contrato supera el tope"
    risk=loss(lo)
    cost=lo*entry+fee(lo,entry)
    target=next((p for p in range(entry+1,100) if lo*p-fee(lo,p)-cost>=2*risk),None)
    return ((lo,risk,target),None) if target is not None else (None,"Sin espacio para 2:1 neto")

def init(path=DB, start=None):
    db=sqlite3.connect(path,timeout=2)
    db.row_factory=sqlite3.Row
    db.executescript("""
      PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v REAL NOT NULL);
      CREATE TABLE IF NOT EXISTS pairs(
        id TEXT PRIMARY KEY,ticker TEXT NOT NULL,side TEXT NOT NULL,opened REAL NOT NULL,
        expires REAL NOT NULL,entry INTEGER NOT NULL,qty INTEGER,risk INTEGER,stop INTEGER,target INTEGER,
        last_quote REAL,closed REAL,net INTEGER,base_net INTEGER,status TEXT NOT NULL,reason TEXT
      );
    """)
    with db: db.execute("INSERT OR IGNORE INTO meta VALUES('start',?)",(time.time() if start is None else start,))
    return db

def net_at(qty,entry,price,official=False):
    return qty*(price-entry)-fee(qty,entry)-(0 if official else fee(qty,price))

ALLOW_NEW_OBSERVATIONS = False  # Paused by owner; preserve all paired and pending records.

def step(db, paper, now, get_market=market, clock=None, allow_new=True):
    tick=(lambda: now) if clock is None else clock
    begin=db.execute("SELECT v FROM meta WHERE k='start'").fetchone()[0]
    recent=paper.execute("""SELECT g.id AS ident,p.* FROM groups g JOIN positions p ON g.id=p.group_id
        WHERE g.kind='INDIVIDUAL' AND g.opened>=? AND g.opened<=? ORDER BY g.opened""",(max(begin,now-180),now)).fetchall() if allow_new else []
    with db:
        for r in recent:
            if db.execute("SELECT 1 FROM pairs WHERE id=?",(r["ident"],)).fetchone(): continue
            stop=stop_trigger(r["entry"],r["stop_cents"])
            params,why=plan(r["entry"],stop,r["qty"])
            status="OPEN" if params else "SKIP"
            if now-r["opened"]>MAX_GAP:
                params,status,why=None,"GAP","Entrada no observada a tiempo"
            qty,risk,target=params or (None,None,None)
            db.execute("""INSERT OR IGNORE INTO pairs
                (id,ticker,side,opened,expires,entry,qty,risk,stop,target,last_quote,status,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["ident"],r["ticker"],r["side"],r["opened"],r["close_at"],r["entry"],qty,risk,stop,target,r["opened"],status,why))
    cache={}
    for r in db.execute("SELECT * FROM pairs WHERE status='OPEN' ORDER BY opened").fetchall():
        if r["ticker"] not in cache: cache[r["ticker"]]=get_market(r["ticker"])
        m=cache[r["ticker"]]
        t=tick()
        with db:
            if min(t,r["expires"])-r["last_quote"]>MAX_GAP:
                db.execute("UPDATE pairs SET status='GAP',reason='Hueco de cotización',closed=? WHERE id=?",(t,r["id"]))
                continue
            if t>=r["expires"] and m and m.get("status") in ("settled","finalized") and m.get("result") in ("yes","no"):
                price=100 if m["result"]==r["side"] else 0
                db.execute("UPDATE pairs SET status='CLOSED',reason='Resultado oficial',closed=?,net=? WHERE id=?",
                           (t,net_at(r["qty"],r["entry"],price,True),r["id"]))
                continue
            if t>=r["expires"] or not m or m.get("status") not in ("active","open"): continue
            quote=top(m,r["side"])
            if not quote: continue
            db.execute("UPDATE pairs SET last_quote=? WHERE id=?",(t,r["id"]))
            bid,_,size,_=quote
            if size<r["qty"]: continue
            reason="Stop" if bid<=r["stop"] else "Objetivo 2:1" if bid>=r["target"] else "Salida por tiempo" if r["expires"]-t<=15 else None
            if reason:
                db.execute("UPDATE pairs SET status='CLOSED',reason=?,closed=?,net=? WHERE id=?",
                           (reason,t,net_at(r["qty"],r["entry"],bid),r["id"]))
    with db:
        for r in db.execute("SELECT id,qty,entry FROM pairs WHERE status='CLOSED' AND base_net IS NULL").fetchall():
            p=paper.execute("SELECT exit,exit_fee,reason FROM positions WHERE group_id=? AND closed IS NOT NULL",(r["id"],)).fetchone()
            if p and p["exit"] is not None:
                official=p["reason"]=="Resultado oficial"
                db.execute("UPDATE pairs SET base_net=? WHERE id=?",(net_at(r["qty"],r["entry"],p["exit"],official),r["id"]))
        db.execute("INSERT OR REPLACE INTO meta VALUES('updated',?)",(tick(),))

def summary(path=DB):
    with closing(source_open(path)) as d:
        meta=dict(d.execute("SELECT k,v FROM meta"))
        counts=dict(d.execute("SELECT status,COUNT(*) FROM pairs GROUP BY status"))
        n,w,bw,net,base=d.execute("""SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(base_net>0),0),
          COALESCE(SUM(net),0),COALESCE(SUM(base_net),0) FROM pairs WHERE status='CLOSED' AND base_net IS NOT NULL""").fetchone()
        recent=[dict(x) for x in d.execute("""SELECT ticker,side,opened,entry,qty,risk,stop,target,closed,net,base_net,status,reason
          FROM pairs ORDER BY opened DESC LIMIT 6""")]
    return {"version":"rr-2r-v1","paused":not ALLOW_NEW_OBSERVATIONS,"risk_cap":CAP,"start":meta["start"],"updated":meta.get("updated"),"observed":sum(counts.values()),
            "open":counts.get("OPEN",0),"omitted":counts.get("SKIP",0),"gaps":counts.get("GAP",0),
            "awaiting_pair":counts.get("CLOSED",0)-n,"paired":n,"wins":w,"base_wins":bw,"net":net,"base_net":base,"recent":recent}

def run():
    try:
        with closing(init()) as d:
            LOG.info("RAFA_KAICHI_RR_SHADOW paused=%s; history and existing settlements preserved",not ALLOW_NEW_OBSERVATIONS)
            while True:
                try:
                    with closing(source_open(DEST)) as paper: step(d,paper,time.time(),clock=time.time,allow_new=ALLOW_NEW_OBSERVATIONS)
                except Exception:
                    LOG.exception("Independent shadow cycle unavailable")
                time.sleep(5)
    except Exception:
        LOG.exception("Independent shadow could not start")
