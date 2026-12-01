import unittest
from unittest.mock import patch
import v122_demo as m
from decimal import Decimal

class Tests(unittest.TestCase):
    def test_rounding(self):
        self.assertEqual(m.snap('10.019','.01'),Decimal('10.01'))
        self.assertEqual(m.snap('10.019','.01',True),Decimal('10.02'))
    def test_calendar(self):
        ms=lambda x:int(m.pd.Timestamp(x).timestamp()*1000)
        self.assertEqual(m.session(ms('2026-11-27 08:00Z')),ms('2026-11-27 16:30Z'))
        self.assertEqual(m.session(ms('2026-07-01 07:00Z')),ms('2026-07-01 15:30Z'))
        self.assertIsNone(m.session(ms('2026-11-28 10:00Z')))
        self.assertIsNone(m.session(ms('2026-12-25 10:00Z')))
    def test_protection(self):
        class Mock:
            def __init__(self):self.a=[]
            def get(self,path,**kw):
                if path.endswith('positionRisk'):return [{'positionAmt':'1','positionSide':'BOTH'}]
                return self.a
            def post(self,path,**kw):self.a.append(kw);return kw
        api=Mock();st={'side':1,'cid':'test','dist':'10','target':'25'}
        p={'entryPrice':'1000','positionAmt':'1','markPrice':'1000','liquidationPrice':'950'}
        with patch.object(m,'log'):
            m.protect(api,'ETHUSDT',p,st,{'tick':'.01'})
            m.protect(api,'ETHUSDT',p,st,{'tick':'.01'})
        self.assertEqual(len(api.a),2)
        self.assertEqual([x['triggerPrice'] for x in api.a],['990.00','1025.00'])
        self.assertTrue(all(x['closePosition']=='true' for x in api.a))
        p['liquidationPrice']='995'
        with self.assertRaises(ValueError):m.protect(api,'ETHUSDT',p,st,{'tick':'.01'})
    def test_partial_fill_cancel(self):
        class Mock:
            def __init__(self):self.canceled=False
            def delete(self,path,**kw):self.canceled=True
            def get(self,path,**kw):return {'status':'CANCELED' if self.canceled else 'PARTIALLY_FILLED'}
        a=Mock();self.assertEqual(m.cancel_entry(a,'ETHUSDT',{'cid':'test'})['status'],'CANCELED')
    def test_demo_only(self):self.assertEqual(m.BASE,'https://demo-fapi.binance.com')
    def test_symbols(self):
        # client order IDs use the first 4 letters; they must not collide between symbols
        self.assertEqual(len({s[:4] for s in m.SYMBOLS}),len(m.SYMBOLS))
        for s in ('MSFTUSDT','CRWVUSDT','AMDUSDT'):self.assertNotIn(s,m.SYMBOLS)
        self.assertGreaterEqual(m.BUDGET,len(m.SYMBOLS)*m.MARGIN+10)
    def test_live_public_keepalive(self):
        try:
            a=m.API('','');t1=a.call('/fapi/v1/time',signed=False);t2=a.call('/fapi/v1/time',signed=False)
        except m.APIError as e:self.skipTest(f'no network: {e}')
        self.assertIn('serverTime',t2);self.assertIsNotNone(a.conn)
        with self.assertRaises(m.APIError):a.call('/fapi/v1/klines',{'symbol':'NOPE','interval':'30m'},signed=False)
        a.close()
if __name__=='__main__':unittest.main()
