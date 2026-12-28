import json
import sqlite3
import unittest
import tempfile
import time
from pathlib import Path
from datetime import datetime, timezone
from rafa_opening_close import contract_ticker, init, tick, memory, decide, prepare_opening_memory

OPENED = 1798438500
def dt(t): return datetime.fromtimestamp(t, timezone.utc).isoformat()
def market(o=OPENED):
    return {"ticker":contract_ticker(o),"open_time":dt(o),"close_time":dt(o+900),
            "status":"active","yes_bid_dollars":"0.61","yes_ask_dollars":"0.65"}
def mem(**kw):
    return dict(history_n=100,pattern=None,recent=.2,path=None,last_official=OPENED-900,own=[],**kw)

class Opening(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        init(self.db)
        self.db.execute("CREATE TABLE kalshi_15m_outcomes(close_time INTEGER,ticker TEXT,result TEXT,direction TEXT)")
        self.db.execute("CREATE TABLE kalshi_only_samples(ticker TEXT,observed_at REAL,yes_mid TEXT)")
        self.calls=[]
    def send(self,msg,deadline):
        self.calls.append((msg,deadline))
        return OPENED+2
    def test_exact_contract_dedup_and_freeze(self):
        for elapsed,state in [(1,"sent"),(2,"duplicate"),(5,"not_ready")]:
            self.assertEqual(tick(self.db,OPENED,mem(),market(),(),lambda:True,self.send,lambda:OPENED+elapsed),state)
        self.assertEqual(len(self.calls),1)
        self.assertIn("AL CIERRE",self.calls[0][0])
        self.assertEqual(self.calls[0][1],OPENED+5)
        fields=self.db.execute("SELECT status,side,issued,snapshot FROM rafa_opening_close").fetchone()
        self.assertEqual(fields[:3],("sent","UP",OPENED+1))
        self.assertIn("mid",json.loads(fields[3]))
    def test_abstain_and_no_late_retry(self):
        for m,enable,elapsed,s in [(market(OPENED-900),True,1,"not_ready"),
                ({**market(),"yes_bid_dollars":"0.49","yes_ask_dollars":"0.51"},True,1,"abstained"),
                (market(),False,1,"not_ready")]:
            self.assertEqual(tick(self.db,OPENED,mem(),m,(),lambda:enable,self.send,lambda:OPENED+elapsed),s)
        self.assertEqual(self.calls,[])
        self.assertEqual(tick(self.db,OPENED,mem(),market(),(),lambda:True,lambda *_:None,lambda:OPENED+1),"unconfirmed")
        self.assertEqual(tick(self.db,OPENED,mem(),market(),(),lambda:True,self.send,lambda:OPENED+2),"duplicate")
        self.assertEqual(self.calls,[])
    def test_outcome_memory_requires_prior_official_close(self):
        t=contract_ticker(OPENED)
        tick(self.db,OPENED,mem(),market(),(),lambda:True,self.send,lambda:OPENED+1)
        self.db.execute("INSERT INTO kalshi_15m_outcomes VALUES(?,?,?,?)",(OPENED+900,t,"yes","UP"))
        self.db.execute("INSERT INTO kalshi_15m_outcomes VALUES(?,?,?,?)",(OPENED+1800,"future","no","DOWN"))
        self.assertEqual(memory(self.db,OPENED)["history_n"],0)
        d=memory(self.db,OPENED+1800)
        self.assertEqual(d["history_n"],1)
        self.assertEqual(d["own"][0][:3],(t,"UP","yes"))
        d["own"]*=30
        self.assertGreater(decide(d,market(),None)[1]["weights"]["book"], .52)

    def test_core_write_does_not_block_opening_ledger(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"core.sqlite"
            core=sqlite3.connect(path)
            core.execute("CREATE TABLE kalshi_15m_outcomes(close_time INTEGER,ticker TEXT,result TEXT,direction TEXT)")
            core.execute("CREATE TABLE kalshi_only_samples(ticker TEXT,observed_at REAL,yes_mid TEXT)")
            init(core)
            core.execute("BEGIN IMMEDIATE")
            core.execute("INSERT INTO kalshi_15m_outcomes VALUES(?,?,?,?)",(OPENED-900,"uncommitted","yes","UP"))
            own=sqlite3.connect(Path(folder)/"opening.sqlite")
            init(own)
            mem,err=prepare_opening_memory(own,path.as_uri()+"?mode=ro",OPENED,clock=lambda:OPENED-4)
            self.assertIsNone(err)
            self.assertEqual(mem["history_n"],0)
            self.assertEqual(tick(own,OPENED,mem,market(),(),lambda:True,self.send,lambda:OPENED+.7),"sent")
            self.assertEqual(len(self.calls),1)
            own.close();core.rollback();core.close()

if __name__=="__main__":unittest.main()
