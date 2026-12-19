import sqlite3, tempfile, unittest, os
from datetime import datetime, timezone
import rafa_auto_kalshi as a

NOW=1800000000
def iso(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
BTC='KXBTC15M-test';ETH='KXETH15M-test'
def m(ticker, bid=50, ask=52, size=100, status='active', result=''):
    return dict(ticker=ticker,yes_bid_dollars=str(bid/100),yes_ask_dollars=str(ask/100),
        no_bid_dollars=str((100-ask)/100),no_ask_dollars=str((100-bid)/100),
        yes_bid_size_fp=str(size),yes_ask_size_fp=str(size),status=status,result=result,
        close_time=iso(NOW+120),open_time=iso(NOW-780))
def s(kind='COMBO',id='a',issued=NOW,legs=None):
    return dict(id=id,kind=kind,issued=issued,legs=legs or [(BTC,'UP'),(ETH,'DOWN')],version='original-v6',close=NOW+120)

class Tests(unittest.TestCase):
    def setUp(self):self.db=a.init(':memory:',NOW)
    def tearDown(self):self.db.close()
    def test_pair_and_exits(self):
        a.enter(self.db,s(),NOW,m)
        a.enter(self.db,s(),NOW,m)
        self.assertEqual(self.db.execute('select count(*) from positions').fetchone()[0],2)
        self.assertEqual(self.db.execute('select count(*) from groups').fetchone()[0],1)
        a.manage(self.db,NOW+8,lambda t:m(t,65,66) if t==BTC else m(t,69,70))
        n,w,net,cash,reserved=a.stats(self.db,'COMBO')
        self.assertEqual(n,1);self.assertEqual(reserved,0);self.assertEqual(cash,a.INITIAL+net)
        self.assertEqual(w, int(net>0))
    def test_pair_atomic(self):
        a.enter(self.db,s(),NOW,lambda t:m(t,89,90) if t==BTC else m(t))
        self.assertEqual(self.db.execute('select count(*) from positions').fetchone()[0],0)
        self.assertEqual(self.db.execute('select decision from decisions').fetchone()[0],'OMITIDA')
    def test_old_and_no_liquidity(self):
        a.enter(self.db,s(issued=NOW-a.SIGNAL_MAX_AGE-1),NOW,m)
        a.enter(self.db,s(id='b'),NOW,lambda t:m(t,size=0))
        self.assertEqual(self.db.execute('select count(*) from positions').fetchone()[0],0)
    def test_official_results(self):
        a.enter(self.db,s(),NOW,m)
        a.manage(self.db,NOW+140,lambda t:m(t,status='finalized',result='yes' if t==BTC else 'no'))
        n,w,net,cash,res=a.stats(self.db,'COMBO')
        self.assertEqual((n,w,res),(1,1,0));self.assertGreater(net,0);self.assertEqual(cash,a.INITIAL+net)
        self.assertEqual({r[0] for r in self.db.execute('select exit from positions')},{100})
    def test_no_exit_without_depth_and_no_provisional(self):
        a.enter(self.db,s(),NOW,m)
        a.manage(self.db,NOW+5,lambda t:m(t,65,66,size=0))
        a.manage(self.db,NOW+140,lambda t:m(t,status='determined',result='yes'))
        self.assertEqual(a.stats(self.db,'COMBO')[0],0)
    def test_signal_source_filter(self):
        source=sqlite3.connect(':memory:')
        source.executescript("create table kalshi_combo_forecasts(combo_key,issued_at,btc_ticker,eth_ticker,btc_direction,eth_direction,combo_version,close_at,alert_sent);create table kalshi_only_alerts(ticker,phase,sent_at,direction,bot_version);")
        for key,flag in [('a',1),('b',0)]:source.execute("insert into kalshi_combo_forecasts values(?,?,?,?,?,?,?,?,?)",(key,NOW,BTC,ETH,'UP','DOWN','v6',NOW+120,flag))
        for phase in ['COMBO_5M','MID_5M']:source.execute("insert into kalshi_only_alerts values(?,?,?,?,?)",(BTC,phase,NOW,'UP','v1'))
        self.assertEqual([x['kind'] for x in a.signals(source,NOW-1)],['INDIVIDUAL'])
        signals=a.signals(source,NOW-1,combo_enabled=True)
        self.assertEqual([x['kind'] for x in signals],['COMBO','INDIVIDUAL'])
    def test_fee_and_risk(self):
        self.assertEqual(a.fee(100,50),175)
        self.assertEqual(a.fee(1,50),2)
        self.assertEqual(a.risk_budget(self.db,NOW),a.MAX_EXPOSURE)
    def test_resize_after_loss_without_raising_daily_limit(self):
        # Cash remains above the daily allowance; profits do not refill it.
        self.db.execute("INSERT INTO positions(id,closed,net) VALUES('prior',?,?),('prior_gain',?,?)",(NOW-10,-(a.DAILY_RISK-9528),NOW-8,50000))
        self.assertEqual(a.risk_budget(self.db,NOW),9528)
        a.enter(self.db,s(kind='INDIVIDUAL',legs=[(BTC,'UP')]),NOW,lambda t:m(t,size=1000))
        p=self.db.execute("SELECT qty,entry,entry_fee FROM positions WHERE closed IS NULL").fetchone()
        self.assertIsNotNone(p)
        self.assertLessEqual(p["qty"]*p["entry"]+p["entry_fee"],9528)
        self.assertGreater(p["qty"]*p["entry"]+p["entry_fee"],9400)
        self.assertIn("tamaño ajustado", self.db.execute("SELECT reason FROM decisions").fetchone()[0])
        self.assertEqual(a.stats(self.db)[4],p["qty"]*p["entry"]+p["entry_fee"])

    def test_combo_resized_both_legs_and_fee(self):
        self.db.execute("INSERT INTO positions(id,closed,net) VALUES('prior',?,?),('prior_gain',?,?)",(NOW-10,-(a.DAILY_RISK-9528),NOW-8,50000))
        a.enter(self.db,s(),NOW,lambda t:m(t,size=1000))
        p=self.db.execute("SELECT qty,entry,entry_fee FROM positions WHERE closed IS NULL").fetchall()
        self.assertEqual(len(p),2)
        self.assertTrue(all(x["qty"]*x["entry"]+x["entry_fee"]<=4764 for x in p))
        self.assertLessEqual(a.stats(self.db)[4],9528)

    def test_full_daily_limit_blocks_every_entry(self):
        self.db.execute("INSERT INTO positions(id,closed,net) VALUES('prior',?,?)",(NOW-10,-a.DAILY_RISK))
        a.enter(self.db,s(),NOW,m)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM positions WHERE closed IS NULL").fetchone()[0],0)
        self.assertIn("riesgo diario restante $0.00",self.db.execute("SELECT reason FROM decisions").fetchone()[0])

    def test_distinct_price_spread_and_age(self):
        a.enter(self.db,s(id='price'),NOW,lambda t:m(t,76,77))
        a.enter(self.db,s(id='spread'),NOW,lambda t:m(t,40,48))
        a.enter(self.db,s(id='stale',issued=NOW-61),NOW,m)
        results=dict(self.db.execute("SELECT id,reason FROM decisions").fetchall())
        self.assertIn("ask 77¢",results['price'])
        self.assertIn("spread 8¢",results['spread'])
        self.assertIn("61.0s > 60s",results['stale'])

    def test_signal_45_seconds_still_fresh_and_close_guard(self):
        a.enter(self.db,s(issued=NOW-45),NOW,m)
        self.assertEqual(self.db.execute("SELECT decision FROM decisions").fetchone()[0],"COMPRADA")
        late=lambda t:dict(m(t),close_time=iso(NOW+20),open_time=iso(NOW-880))
        a.enter(self.db,s(kind='INDIVIDUAL',id='late',legs=[(BTC,'UP')]),NOW,late)
        self.assertIn("cierre demasiado próximo",self.db.execute("SELECT reason FROM decisions WHERE id='late'").fetchone()[0])

    def test_quantity_exact_maximum(self):
        for price in (1,17,52,75):
            for budget in (1,25,99,100,4764,9528,10000):
                qty=a.affordable_quantity(100000,price,budget)
                self.assertLessEqual(qty*price+a.fee(qty,price),budget)
                self.assertGreater((qty+1)*price+a.fee(qty+1,price),budget)

    def test_primary_entry_cap_and_daily_guard(self):
        self.assertEqual((a.LEG_BUDGET,a.MAX_EXPOSURE,a.DAILY_RISK),(80000,80000,500000))
        a.enter(self.db,s(kind='INDIVIDUAL',legs=[(BTC,'UP')]),NOW,lambda t:m(t,size=10000))
        p=self.db.execute("SELECT * FROM positions").fetchone()
        cost=p["qty"]*p["entry"]+p["entry_fee"]
        self.assertGreater(cost,79900)
        self.assertLessEqual(cost,80000)
        self.assertEqual(p["stop_cents"],20)

    def test_new_stop_and_legacy_position(self):
        for stop,at_ten in [(None,False),(a.LEGACY_STOP_CENTS,True)]:
            with self.subTest(stop=stop):
                db=a.init(":memory:",NOW)
                a.enter(db,s(kind='INDIVIDUAL',legs=[(BTC,'UP')]),NOW,m,**({} if stop is None else {"stop_cents":stop}))
                a.manage(db,NOW+8,lambda t:m(t,42,43,size=1000))
                self.assertEqual(db.execute("SELECT closed IS NOT NULL FROM positions").fetchone()[0],at_ten)
                a.manage(db,NOW+9,lambda t:m(t,32,33,size=1000))
                self.assertEqual(db.execute("SELECT reason FROM positions").fetchone()[0],"Stop")
                db.close()

    def test_existing_positions_migrate_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as d:
            path=os.path.join(d,"paper.sqlite")
            db=a.init(path,NOW)
            db.execute("ALTER TABLE positions DROP COLUMN stop_cents")
            db.execute("INSERT INTO positions(id,entry,qty) VALUES('prior',52,100)")
            db.commit()
            db.close()
            db=a.init(path,NOW)
            self.assertEqual(tuple(db.execute("SELECT entry,qty,stop_cents FROM positions").fetchone()),(52,100,10))
            db.close()

    def test_supervisor_keeps_old_risk_and_stop(self):
        audit=sqlite3.connect(":memory:")
        audit.row_factory=sqlite3.Row
        audit.execute("CREATE TABLE supervisor_choices (selected TEXT, decision TEXT, observed REAL)")
        audit.execute("INSERT INTO supervisor_choices VALUES(?,?,?)",(a.json.dumps({"ticker":BTC,"direction":"UP","issued":NOW,"closes":NOW+120}),"TEST",NOW))
        a.supervisor_paper_step(audit,self.db,NOW,lambda t:m(t,size=10000))
        p=self.db.execute("SELECT qty,entry,entry_fee,stop_cents FROM positions").fetchone()
        self.assertEqual(p["stop_cents"],10)
        self.assertLessEqual(p["qty"]*p["entry"]+p["entry_fee"],10000)
        audit.close()
    def test_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            p=os.path.join(d,'source.sqlite');x=sqlite3.connect(p);x.execute('create table x(y)');x.close()
            r=a.source_open(p)
            with self.assertRaises(sqlite3.OperationalError):r.execute('insert into x values(1)')
            r.close()
if __name__=='__main__':unittest.main()
