"""Owner-only 0–5 s BTC close forecasts; never acts on orders."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import logging
import math
import re
import sqlite3
from statistics import median
import threading
import time
from zoneinfo import ZoneInfo


log = logging.getLogger("rafa-opening-close")
VERSION = "rafa-opening-close-v1"
WINDOW = 5.0
PERIOD = 900
BTC = re.compile(r"^KXBTC15M-[0-9A-Z-]+$")
NY = ZoneInfo("America/New_York")
CT = ZoneInfo("America/Chicago")
MONTHS = ("JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC")


def contract_ticker(opened):
    d = datetime.fromtimestamp(opened + PERIOD, NY)
    return f"KXBTC15M-{d.year % 100:02}{MONTHS[d.month-1]}{d.day:02}{d.hour:02}{d.minute:02}-{d.minute:02}"


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def parse_time(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def valid_market(market, ticker, opened):
    return (market.get("ticker") == ticker and market.get("status") in ("active", "open")
            and parse_time(market.get("open_time")) == opened
            and parse_time(market.get("close_time")) == opened + PERIOD
            and market.get("result") not in ("yes", "no"))


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_opening_close (
       ticker TEXT PRIMARY KEY, opened INTEGER NOT NULL, close_at INTEGER NOT NULL,
       issued REAL NOT NULL, side TEXT NOT NULL, snapshot TEXT NOT NULL,
       status TEXT NOT NULL, delivered REAL, outcome TEXT)""")
    db.commit()


def memory(db, opened, core=None):
    # Keep reads of official outcomes in the core, but write opening feedback
    # to its own database so the market scanning transaction cannot hold it.
    source = core if core is not None else db
    outcomes = source.execute("""SELECT close_time, ticker, direction FROM kalshi_15m_outcomes
       WHERE close_time<? AND direction IN ('UP','DOWN') ORDER BY close_time DESC LIMIT 24000""", (opened,)).fetchall()[::-1]
    official = {t:(ticker,"yes" if side=="UP" else "no") for t,ticker,side in outcomes}
    pending = db.execute("SELECT ticker,close_at FROM rafa_opening_close WHERE outcome IS NULL AND close_at<? ORDER BY close_at DESC LIMIT 240",(opened,)).fetchall()
    complete=[]
    for ticker, close_at in pending:
        result=official.get(close_at)
        if result and result[0]==ticker:
            complete.append((result[1],ticker))
    if complete:
        db.executemany("UPDATE rafa_opening_close SET outcome=? WHERE ticker=? AND outcome IS NULL",complete)
        db.commit()
    settled = db.execute("""SELECT ticker,side,outcome,snapshot FROM rafa_opening_close
       WHERE status='sent' AND outcome IN ('yes','no') AND close_at<?
       ORDER BY close_at DESC LIMIT 240""", (opened,)).fetchall()
    previous = contract_ticker(opened-PERIOD)
    path = source.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples WHERE ticker=?
       AND observed_at>=? AND observed_at<? ORDER BY observed_at DESC LIMIT 48""",
       (previous, opened-240, opened)).fetchall()[::-1]
    paths = [(t, number(p)) for t,p in path if number(p) is not None and 0 < number(p) < 1]
    path_score = None
    if len(paths) >= 4 and paths[-1][0]-paths[0][0] >= 25 and paths[-1][0]>=opened-22:
        path_score = max(-1., min(1., (paths[-1][1] - paths[0][1])/.22))
    rows = {int(t): 1 if side=="UP" else -1 for t,_,side in outcomes}
    recent = [v for t, v in rows.items() if opened-8*PERIOD <= t < opened]
    vote = sum(recent)/len(recent) if len(recent)>=5 else None
    histories = []
    # The just-closed contract is not assumed final. Anchor at the last
    # available official close and match the same lead time in prior cases.
    last = max(rows, default=0)
    lead = (opened+PERIOD-last)//PERIOD if last else 0
    if lead in (2,3) and last+(lead*PERIOD) == opened+PERIOD:
        times = tuple(rows)
        split = times[int(len(times)*.70)]
        for n in range(2,7):
            anchor = tuple(rows.get(last-i*PERIOD) for i in range(n))
            if None in anchor:
                continue
            train, check = [], []
            for i in times:
                target = i + lead*PERIOD
                if target not in rows or tuple(rows.get(i-k*PERIOD) for k in range(n))!=anchor:
                    continue
                (train if target < split else check).append(rows[target])
            if len(train)<20 or len(check)<12:
                continue
            s = sum(train) / (len(train)+12)
            q = sum(check) / (len(check)+8)
            if s*q > 0 and abs(q)>=.07:
                histories.append((abs(q)*math.sqrt(len(check)), n,
                                  (sum(train)+sum(check))/(len(train)+len(check)+16),len(check)))
    pattern = max(histories, default=None)
    return {"history_n":len(outcomes), "pattern":pattern, "recent":vote, "path":path_score,
            "last_official":last or None, "own":settled}


def spot_vote(samples, now):
    valid=[]
    for t, x in samples:
        v=number(x)
        if v and v>0 and now-140 <= t <= now:
            valid.append((t,v))
    valid.sort()
    recent=[x for t,x in valid if t>=now-14]
    base=[x for t,x in valid if now-120<=t<=now-48]
    if not recent or not base:
        return None
    return max(-1.,min(1.,(median(recent)/median(base)-1.)/.0015))


def decide(mem, market, live_spot):
    bid,ask = (number(market.get(k)) for k in ("yes_bid_dollars","yes_ask_dollars"))
    if bid is None or ask is None or not 0 < bid <= ask < 1 or ask-bid>.18:
        return None
    mid=(bid+ask)/2
    feature={"book":(mid-.5)*2., "pattern":mem["pattern"][2] if mem["pattern"] else None,
             "recent":mem["recent"], "prior_path":mem["path"], "spot":live_spot}
    base={"book":.52,"pattern":.23,"recent":.06,"prior_path":.07,"spot":.12}
    hit=defaultdict(lambda:[0,0])
    for _,_,actual,raw in mem["own"]:
        try:
            past=json.loads(raw)["features"]
        except (KeyError, TypeError, ValueError):
            continue
        y=1 if actual=="yes" else -1
        for k,v in past.items():
            if k in base and isinstance(v,(int,float)) and math.isfinite(v) and abs(v)>.025:
                hit[k][0] += int(v*y>0)
                hit[k][1] += 1
    weights={}
    for k,v in feature.items():
        if v is None:
            continue
        wins,n=hit[k]
        reliability=(wins+7)/(n+14)
        # Bounded automatic reweighting after official settlements only.
        weights[k]=base[k]*max(.42,min(1.6,1+3*(reliability-.5)))
    score=sum(feature[k]*w for k,w in weights.items())/sum(weights.values())
    if abs(score)<.035:
        return None
    return ("UP" if score>0 else "DOWN"), {"mid":round(mid,4),"features":feature,
        "weights":weights,"score":round(score,5),"official_cases":mem["history_n"],
        "pattern_len":mem["pattern"][1] if mem["pattern"] else None,
        "pattern_check_n":mem["pattern"][3] if mem["pattern"] else None,
        "last_official":mem["last_official"]}


def tick(db, opened, mem, market, samples, enabled, send, clock=time.time):
    now=clock()
    t=contract_ticker(opened)
    if not enabled() or not opened<=now<opened+WINDOW or not valid_market(market,t,opened):
        return "not_ready"
    value=decide(mem,market,spot_vote(samples,now))
    if value is None:
        return "abstained"
    side,note=value
    now=clock()
    if not opened<=now<opened+WINDOW:
        return "expired"
    cur=db.execute("""INSERT OR IGNORE INTO rafa_opening_close
       (ticker,opened,close_at,issued,side,snapshot,status) VALUES(?,?,?,?,?,?,'reserved')""",
       (t,opened,opened+PERIOD,now,side,json.dumps(note,separators=(",",":"))))
    db.commit()
    if not cur.rowcount:
        return "duplicate"
    if clock()>=opened+WINDOW or not enabled():
        db.execute("UPDATE rafa_opening_close SET status='expired' WHERE ticker=?", (t,))
        db.commit()
        return "expired"
    closing=datetime.fromtimestamp(opened+PERIOD, CT).strftime("%I:%M %p CT").lstrip("0")
    n=sum(x[2] in ("yes","no") for x in mem["own"])
    label=f"{'🟢' if side=='UP' else '🔴'} {side}"
    text=(f"🧭 BTC 15M · APERTURA | PRONÓSTICO AL CIERRE\n"
          f"🧾 {t}\n🔮 Cierre estimado: {label}\n"
          f"🕒 Cierra {closing} · calculado a +{now-opened:.1f}s\n"
          f"📊 Memoria: {note['official_cases']:,} cierres oficiales disponibles · "
          f"{n} pronósticos de apertura evaluados\n"
          "Pronóstico experimental, no confirmación ni orden.")
    delivered=send(text,opened+WINDOW)
    status="sent" if delivered is not None else "unconfirmed"
    db.execute("UPDATE rafa_opening_close SET status=?,delivered=? WHERE ticker=?",
               (status,delivered,t))
    db.commit()
    if delivered is None:
        log.info("RAFA_OPEN_CLOSE delivery unconfirmed ticker=%s; no retry",t)
    else:
        log.info("RAFA_OPEN_CLOSE sent ticker=%s side=%s issued_offset=%.3f ack_offset=%.3f n=%d",
                 t,side,now-opened,delivered-opened,n)
    return status


def prepare_opening_memory(db, uri, opened, clock=time.time):
    last_error = "deadline"
    while clock()<opened-.55:
        source = None
        try:
            source=sqlite3.connect(uri,uri=True,timeout=.65)
            # No source writes. Import the old phase ledger once, including
            # reserved attempts, so a restart can never duplicate Telegram sends.
            if db.execute("PRAGMA user_version").fetchone()[0]==0:
                if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rafa_opening_close'").fetchone():
                    prior=source.execute("SELECT * FROM rafa_opening_close").fetchall()
                    with db:
                        db.executemany("INSERT OR IGNORE INTO rafa_opening_close VALUES(?,?,?,?,?,?,?,?,?)",prior)
                db.execute("PRAGMA user_version=1")
            return memory(db,opened,core=source), None
        except sqlite3.OperationalError as exc:
            last_error=getattr(exc,"sqlite_errorname","unknown")
            time.sleep(.50)
        finally:
            if source is not None:
                source.close()
    return None,last_error


def start(path, base, token, owner, enabled, spots):
    import requests
    if not token or not str(owner).isdigit() or int(owner)<=0:
        log.info("RAFA_OPEN_CLOSE no private owner configured")
        return
    def run():
        from pathlib import Path
        uri=Path(path).resolve().as_uri()+"?mode=ro"
        with requests.Session() as market_http, requests.Session() as tx:
            def deliver(text,deadline):
                remaining=deadline-time.time()
                if remaining<=.16:
                    return None
                try:
                    r=tx.post("https://api.telegram.org/bot"+token+"/sendMessage",
                        json={"chat_id":str(owner),"text":text},
                        timeout=(min(.65,remaining/2), min(1.2,remaining/2)),allow_redirects=False)
                    if r.ok and r.json().get("ok"):
                        return time.time()
                except (requests.RequestException, ValueError):
                    pass
                return None
            now=time.time()
            boundary=int(now//PERIOD)*PERIOD
            if now>boundary+1.0:
                boundary+=PERIOD
            while True:
                # Warm the memory without occupying the main scan or the alert window.
                while time.time()<boundary-16:
                    time.sleep(min(10,max(.1,boundary-16-time.time())))
                try:
                    db=sqlite3.connect(path+".opening-close.sqlite3",timeout=.16)
                    try:
                        init(db)
                        mem, last_error=prepare_opening_memory(db,uri,boundary)
                        if mem is None:
                            log.warning("RAFA_OPEN_CLOSE memory unavailable ticker=%s cause=%s",
                                        contract_ticker(boundary),last_error)
                            boundary=max(boundary+PERIOD,(int(time.time()//PERIOD)+1)*PERIOD)
                            continue
                        for attempt in range(3):
                            until=boundary+.32+attempt*.70-time.time()
                            if until>0:
                                time.sleep(until)
                            remaining=boundary+WINDOW-time.time()
                            if remaining<.40 or not enabled():
                                break
                            market={}
                            try:
                                r=market_http.get(base+"/markets/"+contract_ticker(boundary),
                                  headers={"Accept":"application/json"},timeout=(.42,min(.80,remaining*.5)),
                                  allow_redirects=False)
                                if r.ok:
                                    market=r.json().get("market",{})
                            except (requests.RequestException, ValueError):
                                pass
                            if not isinstance(market,dict):
                                continue
                            outcome=tick(db,boundary,mem,market,spots(),enabled,deliver)
                            if outcome in ("sent","expired","duplicate","unconfirmed"):
                                break
                        else:
                            log.info("RAFA_OPEN_CLOSE abstained ticker=%s (no clear timely forecast)",contract_ticker(boundary))
                    finally:
                        db.close()
                except (sqlite3.Error, ValueError, OSError) as e:
                    log.warning("RAFA_OPEN_CLOSE skipped ticker=%s cause=%s",contract_ticker(boundary),getattr(e,"sqlite_errorname",type(e).__name__))
                boundary=max(boundary+PERIOD,(int(time.time()//PERIOD)+1)*PERIOD)
    threading.Thread(target=run,daemon=True,name="rafa-opening-close").start()
    log.info("RAFA_OPEN_CLOSE active version=%s window=0–5s owner-only no orders",VERSION)
