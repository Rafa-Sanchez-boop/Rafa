
import json,time,sqlite3,unittest
from datetime import datetime,timezone
import rafa_auto_kalshi as k

class Pattern82Test(unittest.TestCase):
    def setUp(self):
        self.now=time.time()
        self.ticker=k.SERIES[0]+"-TEST"
        self.close=int(self.now)+500
        stamp=lambda t:datetime.fromtimestamp(t,timezone.utc).isoformat()
        self.market=dict(ticker=self.ticker,status="active",open_time=stamp(self.close-900),
                         close_time=stamp(self.close),yes_bid_dollars="0.57",
                         yes_ask_dollars="0.60",yes_ask_size_fp="100",yes_bid_size_fp="100")
        self.sample=dict(snapshot=self.now,spot_event=self.now)
        self.chosen=dict(reason=k.PATTERN82_LABEL,dir="UP",ticker=self.ticker,close=self.close*1000)
    def fake(self,d,n):
        return {"assets":{"BTC":{"chosen":self.chosen}}}
    def candidate(self,fn=None):
        return k.pattern82_candidate(self.ticker,self.market,self.now,self.now,self.sample,fn or self.fake)
    def test_exact_paper_no_alert_and_no_repeat(self):
        sig=self.candidate()
        self.assertEqual(sig["version"],k.PATTERN82_VERSION)
        db=k.init(":memory:")
        with db:k.enter(db,sig,self.now,get_market=lambda _:self.market,make_notice=False)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM groups").fetchone()[0],1)
        with db:k.enter(db,sig,self.now,get_market=lambda _:self.market,make_notice=False)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM groups").fetchone()[0],1)
        settled={**self.market,"status":"settled","result":"yes"}
        with db:k.manage(db,self.now+550,get_market=lambda _:settled)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM notices").fetchone()[0],0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM positions WHERE closed IS NOT NULL AND net>0").fetchone()[0],1)
    def test_reject_missing_stale_opposite_suffix_and_spread(self):
        stale={**self.sample,"snapshot":self.now-30}
        self.assertIsNone(k.pattern82_candidate(self.ticker,self.market,self.now,self.now,stale,self.fake))
        self.chosen["reason"]+=" · confirmación técnica sin flujo suficiente"
        self.assertIsNone(self.candidate())
        self.chosen["reason"]=k.PATTERN82_LABEL
        self.chosen["dir"]="DOWN"
        self.assertIsNone(self.candidate())
        self.chosen["dir"]="UP"
        self.market["yes_bid_dollars"]="0.52"
        self.assertIsNone(self.candidate())
    def test_actual_js_entry_point_fail_closed_without_candles(self):
        self.assertIsNone(self.candidate(k.pattern82_analyze))
if __name__=="__main__":unittest.main()
