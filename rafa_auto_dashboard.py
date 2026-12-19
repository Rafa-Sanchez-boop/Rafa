"""Read-only dashboard publisher. No order API; never modifies either database."""
import json, logging, os, sqlite3, time
from contextlib import closing
from pathlib import Path
import requests
import rafa_auto_rr_shadow as rr

LOG=logging.getLogger("rafa-auto-dashboard")
SOURCE=os.getenv("DB_PATH","/var/data/kalshi_bot.sqlite3")
PAPER=os.path.join(os.path.dirname(SOURCE) or ".","rafa_auto_kalshi.sqlite3")
SERIES={"BTC":os.getenv("KALSHI_SERIES","KXBTC15M"),"ETH":os.getenv("KALSHI_ETH_SERIES","KXETH15M")}

def open_read(path):
    c=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c

def collect(paper_path=PAPER,source_path=SOURCE,now=None):
    from rafa_auto_kalshi import INITIAL, LEG_BUDGET, MAX_EXPOSURE, DAILY_RISK, MAX_ASK, MAIN_STOP_CENTS, COMBO_ENABLED, stop_trigger
    now=time.time() if now is None else now
    with closing(open_read(paper_path)) as p:
        p.execute("BEGIN")
        realized=p.execute("SELECT COALESCE(SUM(net),0) FROM positions WHERE closed IS NOT NULL").fetchone()[0]
        exposure=p.execute("SELECT COALESCE(SUM(qty*entry+entry_fee),0) FROM positions WHERE closed IS NULL").fetchone()[0]
        closed,wins,net=p.execute("SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(net),0) FROM groups WHERE closed IS NOT NULL").fetchone()
        groups=[]
        for row in p.execute("SELECT id,kind,opened,closed,net,principal FROM groups ORDER BY (closed IS NULL) DESC,opened DESC LIMIT 80"):
            g=dict(row)
            g["legs"]=[dict(l) for l in p.execute("SELECT ticker,side,qty,entry,entry_fee,exit,exit_fee,net,reason,close_at,opened,closed,stop_cents FROM positions WHERE group_id=? ORDER BY ticker",(g["id"],))]
            for leg in g["legs"]:
                leg["stop_price"]=stop_trigger(leg["entry"],leg["stop_cents"])
            groups.append(g)
        stats={}
        for k in ("COMBO","INDIVIDUAL"):
            n,w,v=p.execute("SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(net),0) FROM groups WHERE closed IS NOT NULL AND kind=?",(k,)).fetchone()
            stats[k]={"count":n,"wins":w,"net":v}
        row=p.execute("SELECT kind,decision,reason,observed FROM decisions ORDER BY observed DESC LIMIT 1").fetchone()
        decision=dict(row) if row else None
    markets={};combo=None
    with closing(open_read(source_path)) as s:
        for asset,series in SERIES.items():
            latest=s.execute("SELECT ticker,observed_at FROM kalshi_only_samples WHERE ticker LIKE ? AND observed_at>=? ORDER BY observed_at DESC LIMIT 1",(series+"-%",now-1800)).fetchone()
            if not latest: markets[asset]=None;continue
            rows=s.execute("SELECT observed_at,yes_mid FROM kalshi_only_samples WHERE ticker=? AND observed_at<=? ORDER BY observed_at DESC LIMIT 500",(latest["ticker"],now)).fetchall()
            points=[]
            for r in reversed(rows):
                try:
                    v=float(r["yes_mid"])*100
                    if 0<=v<=100:points.append({"t":r["observed_at"],"p":round(v,3)})
                except (TypeError,ValueError):continue
            markets[asset]={"ticker":latest["ticker"],"observed_at":latest["observed_at"],"points":points}
        if COMBO_ENABLED:
            row=s.execute("SELECT issued_at,close_at,btc_direction,eth_direction,btc_ticker,eth_ticker FROM kalshi_combo_forecasts WHERE alert_sent=1 AND issued_at<=? AND close_at>? ORDER BY issued_at DESC LIMIT 1",(now,now)).fetchone()
            if row:combo=dict(row)
    try: shadow=rr.summary()
    except (sqlite3.Error,KeyError): shadow=None
    return {"schema":1,"sent_at":now,"shadow_rr":shadow,"limits":{"combo_enabled":COMBO_ENABLED,"leg":LEG_BUDGET,"exposure":MAX_EXPOSURE,"daily":DAILY_RISK,"max_ask":MAX_ASK,"stop_cents":MAIN_STOP_CENTS},"account":{"initial":INITIAL,"realized":realized,"available":INITIAL+realized-exposure,"exposure":exposure,"closed":closed,"wins":wins,"net":net},"groups":groups,"markets":markets,"combo":combo,"stats":stats,"last_decision":decision}

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    endpoint=os.getenv("RAFA_AUTO_DASHBOARD_URL","").rstrip("/")
    access=os.getenv("RAFA_AUTO_DASHBOARD_ACCESS","")
    secret=os.getenv("RAFA_AUTO_DASHBOARD_SECRET","")
    if not endpoint.startswith("https://") or not access or not secret:
        LOG.info("Private dashboard publisher disabled: configuration missing")
        return
    import threading
    threading.Thread(target=rr.run,name="rafa-rr-shadow",daemon=True).start()
    session=requests.Session()
    last_status=None;last_success=0
    while True:
        try:
            snapshot=collect()
            r=session.post(endpoint+"/api/snapshot",headers={"OAI-Sites-Authorization":"Bearer "+access,"X-Rafa-Ingest-Key":secret},json=snapshot,timeout=(3,5),allow_redirects=False)
            if r.status_code==200 and r.json().get("ok"):
                if last_status!="ok" or time.time()-last_success>300:
                    LOG.info("RAFA AUTO DASHBOARD synchronized successfully");last_success=time.time()
                last_status="ok"
            elif last_status!=r.status_code:
                LOG.warning("RAFA AUTO DASHBOARD update refused HTTP %s",r.status_code);last_status=r.status_code
        except (sqlite3.Error,requests.RequestException,ValueError,KeyError):
            if last_status!="unavailable":LOG.warning("RAFA AUTO DASHBOARD waiting for data/connection")
            last_status="unavailable"
        time.sleep(15)
if __name__=="__main__":main()
