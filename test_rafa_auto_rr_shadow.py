import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime,timezone
import rafa_auto_rr_shadow as rr
import rafa_auto_kalshi as primary

class ShadowTest(unittest.TestCase):
    def test_risk_and_target(self):
        (qty,risk,target),why=rr.plan(41,21,702)
        self.assertIsNone(why)
        self.assertLessEqual(risk,5000)
        self.assertGreater(rr.net_at(qty,41,target),0)
        self.assertGreaterEqual(rr.net_at(qty,41,target),2*risk)
        self.assertLess(rr.net_at(qty,41,target-1),2*risk)
        self.assertIsNone(rr.plan(75,55,500)[0])

    def test_individual_pair_and_unchanged_primary(self):
        now=1800000000
        ticker="KXBTC15M-TEST-01"
        with TemporaryDirectory() as d:
            shadow=rr.init(str(Path(d)/"s.db"),now-1)
            main=primary.init(str(Path(d)/"p.db"),now-2)
            def add(ident,kind,opened):
                main.execute("INSERT INTO groups(id,kind,opened,principal) VALUES(?,?,?,?)",(ident,kind,opened,29971))
                main.execute("INSERT INTO positions(id,group_id,ticker,side,qty,entry,entry_fee,close_at,opened,stop_cents) VALUES(?,?,?,?,?,?,?,?,?,?)",(ident,ident,ticker,"yes",702,41,1189,now+120,opened,20))
            add("old","INDIVIDUAL",now-5);add("combo","COMBO",now);add("test","INDIVIDUAL",now)
            main.commit()
            c=0
            def quote(p):
                return {"ticker":ticker,"status":"active","yes_bid_dollars":f"0.{p:02}","yes_ask_dollars":f"0.{p+1:02}","yes_bid_size_fp":"900","yes_ask_size_fp":"800"}
            rr.step(shadow,main,now+3,lambda _:quote(45))
            row=shadow.execute("SELECT * FROM pairs").fetchone()
            self.assertEqual(row["id"],"test")
            rr.step(shadow,main,now+7,lambda _:quote(row["target"]))
            self.assertEqual(main.execute("SELECT COUNT(*) FROM groups WHERE closed IS NOT NULL").fetchone()[0],0)
            main.execute("UPDATE positions SET closed=?,exit=55,reason='Objetivo' WHERE id='test'",(now+8,));main.commit()
            rr.step(shadow,main,now+9,lambda _:None)
            s=rr.summary(str(Path(d)/"s.db"))
            self.assertEqual((s["paired"],s["open"],s["wins"]),(1,0,1))
            self.assertEqual(s["base_net"],rr.net_at(row["qty"],41,55))
            self.assertGreater(s["net"],s["base_net"])
            shadow.close();main.close()
    
    def test_expired_quote_does_not_create_fill(self):
        now=1800000000
        with TemporaryDirectory() as d:
            shadow=rr.init(str(Path(d)/"s.db"),now-1)
            main=primary.init(str(Path(d)/"p.db"),now-2)
            main.execute("INSERT INTO groups(id,kind,opened) VALUES('one','INDIVIDUAL',?)",(now,))
            main.execute("""INSERT INTO positions(id,group_id,ticker,side,qty,entry,entry_fee,close_at,opened,stop_cents)
                           VALUES('one','one','KXBTC15M-TEST-01','yes',702,41,1189,?,?,20)""",(now+120,now))
            main.commit()
            rr.step(shadow,main,now+2,lambda _:None)
            rr.step(shadow,main,now+21,lambda _:{"status":"active","yes_bid_dollars":"0.90","yes_ask_dollars":"0.91","yes_bid_size_fp":"1000"})
            self.assertEqual(rr.summary(str(Path(d)/"s.db"))["gaps"],1)
            self.assertIsNone(shadow.execute("SELECT net FROM pairs").fetchone()[0])
            shadow.close();main.close()
