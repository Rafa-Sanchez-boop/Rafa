"""Offline regression for promoting exactly the Kaichi ETH DOWN Breaker."""
import sqlite3
import time
from datetime import datetime, timezone
from unittest.mock import patch
import rafa_auto_kalshi as bot

def test_breaker():
    close_bar=int(time.time()//60)*60
    now=close_bar+3
    bars=[(close_bar-(36-i)*60,100.3,100.6,100,100.4,1) for i in range(36)]
    for i,candle in enumerate([(101,103,100.8,102.9),(101,101.1,98.7,99),
        (99,99.6,98.5,99.4),(99.6,101.4,99.4,100.8),(100.8,101.5,100.1,100.3),
        (100.3,100.4,99.1,99.25)],30):
        bars[i]=(bars[i][0],*candle,1)
    stamp=lambda t:datetime.fromtimestamp(t,timezone.utc).isoformat()
    ticker=bot.SERIES[1]+"-TEST"
    m=dict(ticker=ticker,status="active",open_time=stamp(close_bar-300),close_time=stamp(close_bar+600),
        yes_bid_dollars=".49",yes_ask_dollars=".51",yes_bid_size_fp="5000",yes_ask_size_fp="5000")
    with patch("time.time",return_value=now):
        assert bot.breaker_candidate(ticker,m,now,now,bars)
        assert not bot.breaker_candidate(ticker,m,now,now-7,bars)
        assert not bot.breaker_candidate(ticker,m,now,now,bars[:19]+bars[20:])
        assert not bot.breaker_candidate(ticker,m,now,now,bars[:-1]+[(bars[-1][0],100.3,101,100.1,100.9,1)])
        btc=bot.SERIES[0]+"-TEST"
        assert not bot.breaker_candidate(btc,{**m,"ticker":btc},now,now,bars)
        db=bot.init(":memory:")
        src=sqlite3.connect(":memory:")
        src.row_factory=sqlite3.Row
        src.execute("CREATE TABLE kalshi_only_samples(ticker,observed_at,yes_mid)")
        src.execute("INSERT INTO kalshi_only_samples VALUES(?,?,?)",(ticker,now,.50))
        with patch.object(bot,"sss_spot",return_value=bars), patch.object(bot,"market",return_value=m):
            assert "Breaker" in dict(bot.sss_main_scan(db,src,now))["ETH"]
            assert dict(bot.sss_main_scan(db,src,now))["ETH"]=="Contrato ya operado"
        p,=db.execute("SELECT * FROM positions").fetchall()
        assert p["side"]=="no" and p["group_id"]=="eth-breaker:"+ticker and p["stop_cents"]==bot.MAIN_STOP_CENTS
        assert p["qty"]*p["entry"]+p["entry_fee"]<=bot.LEG_BUDGET
        bot.manage(db,now+900,lambda _:{**m,"status":"settled","result":"no"})
        assert db.execute("SELECT net FROM groups").fetchone()[0]>0
        assert db.execute("SELECT COUNT(*) FROM notices").fetchone()[0]==0

if __name__=="__main__":
    test_breaker()
    print("ETH DOWN Breaker: detector, freshness, distinct asset, entry, duplicate, risk and settlement passed")
