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
        a.manage(self.db,NOW+8,lambda t:m(t,65,66) if t==BTC else m(t,61,62))
        n,w,net,cash,reserved=a.stats(self.db,'COMBO')
        self.assertEqual(n,1);self.assertEqual(reserved,0);self.assertEqual(cash,a.INITIAL+net)
        self.assertEqual(w, int(net>0))
    def test_pair_atomic(self):
        a.enter(self.db,s(),NOW,lambda t:m(t,89,90) if t==BTC else m(t))
        self.assertEqual(self.db.execute('select count(*) from positions').fetchone()[0],0)
        self.assertEqual(self.db.execute('select decision from decisions').fetchone()[0],'OMITIDA')
    def test_old_and_no_liquidity(self):
        a.enter(self.db,s(issued=NOW-50),NOW,m)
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
        signals=a.signals(source,NOW-1)
        self.assertEqual([x['kind'] for x in signals],['COMBO','INDIVIDUAL'])
    def test_fee_and_risk(self):
        self.assertEqual(a.fee(100,50),175)
        self.assertEqual(a.fee(1,50),2)
        self.assertEqual(a.risk_budget(self.db,NOW),a.MAX_EXPOSURE)
    def test_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            p=os.path.join(d,'source.sqlite');x=sqlite3.connect(p);x.execute('create table x(y)');x.close()
            r=a.source_open(p)
            with self.assertRaises(sqlite3.OperationalError):r.execute('insert into x values(1)')
            r.close()
if __name__=='__main__':unittest.main()
