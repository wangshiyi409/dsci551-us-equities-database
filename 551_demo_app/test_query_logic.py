"""Small SQLite fixtures verify shared SQL logic, not MySQL plans or app startup.
Run with the standard library: python -m unittest -v test_query_logic.py
"""
import re
import sqlite3
import unittest
from pathlib import Path
from queries import Q1, Q4, q2_sql

def sqlite_sql(sql):
    return re.sub(r'%\((\w+)\)s', r':\1', sql)

class QueryLogic(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE issuer(issuer_id INTEGER, issuer_name TEXT, sector TEXT);
        CREATE TABLE security_master(security_id INTEGER, issuer_id INTEGER,
            current_ticker TEXT, exchange TEXT, currency TEXT, in_universe INTEGER);
        CREATE TABLE price_daily(security_id INTEGER, trade_date TEXT,
            raw_close REAL, adj_close REAL, volume REAL);
        CREATE TABLE market_index_daily(symbol TEXT, trade_date TEXT, adj_close REAL);
        INSERT INTO issuer VALUES(1,'Company A','Technology'),(2,'Company B','Energy'),(3,'Company C','Finance');
        INSERT INTO security_master VALUES
            (1,1,'AAA','NASDAQ','USD',1),(2,2,'BBB','NYSE','USD',1),
            (3,3,'CCC','NASDAQ','USD',0),(4,1,'AAD','NASDAQ','USD',1);
        INSERT INTO price_daily VALUES
            (1,'2026-09-30',90,90,90),(1,'2026-10-01',100,100,100),
            (1,'2026-10-02',110,110,120),(1,'2026-10-05',121,121,200),
            (2,'2026-10-01',100,100,100),(2,'2026-10-05',108,108,999),
            (3,'2026-10-01',1,1,1000),(3,'2026-10-05',1000,1000,1000),
            (4,'2026-10-01',10,10,10),(4,'2026-10-05',500,500,100);
        INSERT INTO market_index_daily VALUES
            ('SPY','2026-10-01',100),('SPY','2026-10-05',110);
        ''')
    def tearDown(self):
        self.db.close()
    def rows(self, sql, params):
        return self.db.execute(sqlite_sql(sql), params).fetchall()
    def test_q1_selected_window_and_returns(self):
        r=self.rows(Q1,dict(security_id=1,start_date='2026-10-01',end_date='2026-10-05'))
        self.assertEqual(len(r),3)
        self.assertIsNone(r[0]['daily_return_pct'])
        self.assertEqual([x['daily_return_pct'] for x in r[1:]],[10.0,10.0])
        self.assertEqual(r[0]['trade_date'],'2026-10-01')
    def test_q1_missing_price_propagates(self):
        self.db.execute('UPDATE price_daily SET adj_close=NULL WHERE security_id=1 AND trade_date=?',('2026-10-02',))
        r=self.rows(Q1,dict(security_id=1,start_date='2026-10-01',end_date='2026-10-05'))
        self.assertIsNone(r[1]['daily_return_pct']);self.assertIsNone(r[2]['daily_return_pct'])
    def test_q2_scope_and_metric(self):
        p=dict(trade_date='2026-10-05',top_n=10)
        r=self.rows(q2_sql('Trading volume'),p)
        self.assertEqual([x['current_ticker'] for x in r],['AAA','AAD'])
        d=self.rows(q2_sql('Estimated dollar volume'),p)
        self.assertEqual([x['current_ticker'] for x in d],['AAD','AAA'])
        self.assertEqual(d[0]['estimated_dollar_volume'],50000.0)
    def test_q2_order_allowlist(self):
        with self.assertRaises(KeyError):q2_sql('volume; DROP TABLE issuer')
    def test_q4_returns_and_missing_endpoint(self):
        p=dict(benchmark='SPY',start_date='2026-10-01',end_date='2026-10-05',top_n=20)
        r=self.rows(Q4,p)
        self.assertEqual([x['current_ticker'] for x in r],['AAD','AAA'])
        self.assertEqual(r[1]['stock_return_pct'],21.0)
        self.assertEqual(r[1]['benchmark_return_pct'],10.0)
        self.assertEqual(r[1]['excess_return_pp'],11.0)
        p['end_date']='2026-10-04'
        self.assertEqual(self.rows(Q4,p),[])
    def test_q5_period_currency_and_exists(self):
        self.db.executescript('''
        CREATE TABLE fundamentals_income_statement(issuer_id INTEGER,fiscal_year INTEGER,
          period TEXT,period_end_date TEXT,reported_currency TEXT,revenue REAL);
        CREATE TABLE fundamentals_balance_sheet(issuer_id INTEGER,fiscal_year INTEGER,
          period TEXT,period_end_date TEXT,reported_currency TEXT,total_debt REAL,total_assets REAL);
        CREATE TABLE fundamentals_cash_flow(issuer_id INTEGER,fiscal_year INTEGER,
          period TEXT,period_end_date TEXT,reported_currency TEXT,free_cash_flow REAL);
        INSERT INTO fundamentals_income_statement VALUES
          (1,2024,'FY','2024-12-31','USD',100),(1,2025,'FY','2025-12-31','USD',120);
        INSERT INTO fundamentals_balance_sheet VALUES(1,2025,'FY','2025-12-31','USD',20,100);
        INSERT INTO fundamentals_cash_flow VALUES(1,2025,'FY','2025-12-31','USD',10);
        ''')
        sql=(Path(__file__).parent/'sql/q5_select.sql').read_text().split('\nSELECT ',1)[1]
        sql='SELECT '+sql
        r=self.rows(sql,dict(fiscal_year=2025,max_debt_ratio=.5))
        self.assertEqual(len(r),1) # Two eligible security classes must not duplicate the issuer.
        self.assertEqual(r[0]['revenue_growth_pct'],20.0)
        self.db.execute("UPDATE fundamentals_cash_flow SET reported_currency='EUR'")
        self.assertEqual(self.rows(sql,dict(fiscal_year=2025,max_debt_ratio=.5)),[])

if __name__ == '__main__':
    unittest.main()
