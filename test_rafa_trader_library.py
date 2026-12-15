import json
import tempfile
import time
import unittest
from unittest.mock import patch

import rafa_trader_library as lab
import rafa_trader_study as study

class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=study.connect(self.tmp.name+"/test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_rules_are_bounded_and_deterministic(self):
        rule={"direction":"UP","conditions":[{"feature":"body","op":"gt","threshold":0.2}]}
        spec=lab.validate_rule(rule)
        self.assertEqual(lab.rule_vote(spec,{"body":0.4}),1)
        self.assertIsNone(lab.rule_vote(spec,{"body":0.1}))
        for threshold in (float("nan"),2,True):
            rule["conditions"][0]["threshold"]=threshold
            self.assertIsNone(lab.validate_rule(rule))
        rule["conditions"][0]={"feature":"__import__","op":"gt","threshold":0}
        self.assertIsNone(lab.validate_rule(rule))

    def test_snapshots_only_use_rules_already_created(self):
        candles=[(100+i*.1,101+i*.1,99+i*.1,100.2+i*.1,10) for i in range(30)]
        spec={"direction":"UP","conditions":[{"feature":"body","op":"gt","threshold":0}]}
        for ident,created in [("past",10),("future",30)]:
            self.db.execute("INSERT INTO lab_rules VALUES (?,?,?,?,?,?)",
                (ident,"source",ident,"",json.dumps(spec),created))
        lab.snapshot(self.db,"T","BTC",20,candles,103,102,0.2)
        row=self.db.execute("SELECT votes FROM lab_snapshots WHERE ticker='T'").fetchone()
        self.assertEqual(json.loads(row[0]),{"past":1})

    def test_extraction_and_budget(self):
        lab.add_source(self.db,"s","Book","https://example.com","book","test","x"*7000,100)
        answer=json.dumps({"rules":[{"name":"Body","rationale":"test","direction":"UP",
             "conditions":[{"feature":"body","op":"gt","threshold":0.2}]}]})
        with patch.dict("os.environ",{"RAFA_TRADER_LAB_DAILY_CALLS":"1"}):
            lab.extract_one(self.db,time.time(),lambda _:answer)
            lab.extract_one(self.db,time.time(),lambda _:self.fail("budget exceeded"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM lab_rules").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT SUM(done) FROM lab_chunks").fetchone()[0],1)

    def test_training_uses_chronological_holdout(self):
        for i in range(120):
            ticker="T"+str(i)
            y=i%2
            f={n:0. for n in lab.NAMES}
            f["body"]=1. if y else -1.
            self.db.execute("""INSERT INTO observations(ticker,asset,issued,closes,elapsed,strike,spot,
               features,evidence,baseline,probability,model_id,direction,action,actual)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (ticker,"BTC",i*100,i*100+10,120,100,100,"[]","{}",.5,.5,"baseline","UP","WAIT",y))
            self.db.execute("INSERT INTO lab_snapshots VALUES (?,?,?,?,?)",
                            (ticker,"BTC",i*100,json.dumps(f),"{}"))
        self.db.commit()
        lab.train(self.db,20000)
        model=self.db.execute("SELECT * FROM lab_models WHERE asset='BTC'").fetchone()
        self.assertEqual(model["accepted"],1)
        self.assertEqual(model["holdout"],30)
        self.assertLess(model["brier"],model["baseline_brier"])

    def test_failed_model_call_does_not_mark_chunk_done(self):
        lab.add_source(self.db,"s","Book","","book","test","x"*7000,100)
        def fail(_):
            raise ValueError("unavailable")
        with self.assertRaises(ValueError):
            lab.extract_one(self.db,time.time(),fail)
        row=self.db.execute("SELECT attempts,done FROM lab_chunks ORDER BY part LIMIT 1").fetchone()
        self.assertEqual(tuple(row),(1,0))

if __name__=="__main__":
    unittest.main()
