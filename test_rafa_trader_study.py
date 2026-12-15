import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import rafa_trader_study as s

class StudyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = s.connect(Path(self.tmp.name)/"study.db")
    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()
    def test_features_and_probability(self):
        candles = [(100+i,102+i,99+i,101+i,10) for i in range(40)]
        features, evidence = s.candle_features(candles,141,138,0.4,0.2)
        self.assertEqual(len(features),len(s.FEATURES))
        self.assertTrue(all(-1<=x<=1 for x in features))
        self.assertTrue(0<s.baseline_probability(features)<1)
        self.assertIn("pattern",evidence)
    def test_record_once_and_report(self):
        candles = [(100+i,102+i,99+i,101+i,10) for i in range(40)]
        now=1700000120
        from datetime import datetime, timezone
        iso=lambda t: datetime.fromtimestamp(t,timezone.utc).isoformat()
        market={"ticker":"TEST","open_time":iso(now-130),"close_time":iso(now+770),
                "floor_strike":138,"yes_ask_dollars":"0.45","no_ask_dollars":"0.56"}
        s.record_observation(self.db,"BTC",market,(candles,141,0.4),now)
        s.record_observation(self.db,"BTC",market,(candles,141,0.4),now)
        row=self.db.execute("SELECT * FROM observations").fetchone()
        self.assertEqual(row["action"],"WAIT")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],1)
        self.assertIn("IA Trader",s.report_html(self.db))
    def test_no_missing_core_alert_delivery(self):
        with patch.dict(os.environ,{"DB_PATH":str(Path(self.tmp.name)/"missing.db")}):
            self.assertTrue(s.existing_alert("TEST"))
    def test_rules_allowlist_and_time(self):
        self.assertEqual(s.parse_hypotheses('{"rules":["retest","evil","wick"]}'),["retest","wick"])
        self.assertEqual(s.rule_direction("momentum",[0,0.8,0,0,0,0,0,0,0]),1)
        self.assertIsNone(s.rule_direction("unknown",[0]*9))
    def test_learning_requires_sample(self):
        s.train_if_ready(self.db,1700000000)
        self.assertIsNone(s.active_model(self.db))
    def test_dedupe_readonly(self):
        path=Path(self.tmp.name)/"core.db"
        with sqlite3.connect(path) as core:
            core.execute("CREATE TABLE kalshi_only_alerts(ticker TEXT)")
            core.execute("INSERT INTO kalshi_only_alerts VALUES ('TEST')")
        with patch.dict(os.environ,{"DB_PATH":str(path)}):
            self.assertTrue(s.existing_alert("TEST"))
            self.assertFalse(s.existing_alert("OTHER"))
    def test_owner_only(self):
        with patch.dict(os.environ,{"TELEGRAM_OWNER_ID":"-100123"}):
            self.assertFalse(s.owner_id())
        with patch.dict(os.environ,{"TELEGRAM_OWNER_ID":"123456"}):
            self.assertEqual(s.owner_id(),"123456")

if __name__=="__main__":
    unittest.main()
