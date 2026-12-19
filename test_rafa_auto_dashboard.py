import os,sqlite3,tempfile,unittest
import rafa_auto_dashboard as dash
import rafa_auto_kalshi as auto
class Tests(unittest.TestCase):
 def test_empty_real_snapshot(self):
  with tempfile.TemporaryDirectory() as d:
   p=os.path.join(d,'paper.sqlite');s=os.path.join(d,'ref.sqlite');now=1800000000
   c=auto.init(p,now);c.close()
   c=sqlite3.connect(s);c.executescript('CREATE TABLE kalshi_only_samples(ticker, observed_at,yes_mid);CREATE TABLE kalshi_combo_forecasts(issued_at,close_at,btc_direction,eth_direction,btc_ticker,eth_ticker,alert_sent);')
   c.execute('insert into kalshi_only_samples values(?,?,?)',('KXBTC15M-TEST',now-5,'0.65'));c.commit();c.close()
   x=dash.collect(p,s,now);self.assertEqual((x['limits']['leg'],x['limits']['daily'],x['limits']['stop_cents']),(30000,100000,20));self.assertEqual(x['account']['initial'],500000);self.assertEqual(x['account']['closed'],0);self.assertEqual(x['groups'],[]);self.assertEqual(x['markets']['BTC']['points'][0]['p'],65);self.assertIsNone(x['combo'])
if __name__=='__main__':unittest.main()
