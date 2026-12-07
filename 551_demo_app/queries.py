"""Read-only queries adapted from the SQL shown in the user's final demo deck."""

REQUIRED_COLUMNS = {
    'security_master': {'security_id', 'issuer_id', 'current_ticker', 'exchange', 'currency', 'in_universe'},
    'issuer': {'issuer_id', 'issuer_name', 'sector'},
    'price_daily': {'security_id', 'trade_date', 'raw_close', 'adj_close', 'volume'},
    'market_index_daily': {'symbol', 'trade_date', 'adj_close'},
}

SECURITIES = """
SELECT security_id, current_ticker, exchange
FROM security_master
WHERE in_universe = 1 AND currency = 'USD'
ORDER BY current_ticker, exchange, security_id
"""

CALENDAR = """
SELECT symbol, trade_date FROM market_index_daily
WHERE symbol IN ('SPY', 'QQQ') AND adj_close > 0
ORDER BY symbol, trade_date
"""

Q1 = """
WITH history AS (
    SELECT p.trade_date, p.adj_close, p.volume,
           LAG(p.adj_close) OVER (ORDER BY p.trade_date) AS previous_close
    FROM price_daily AS p
    JOIN security_master AS s ON s.security_id = p.security_id
    WHERE p.security_id = %(security_id)s AND s.in_universe = 1
      AND s.currency = 'USD'
      AND p.trade_date BETWEEN %(start_date)s AND %(end_date)s
)
SELECT trade_date, adj_close, volume,
       CASE WHEN previous_close > 0 AND adj_close > 0
            THEN ROUND((adj_close / previous_close - 1) * 100, 2)
       END AS daily_return_pct
FROM history
ORDER BY trade_date
"""

def q2_sql(metric):
    # Only these fixed SQL expressions can control ordering.
    orders = {'Trading volume': 'p.volume',
              'Estimated dollar volume': 'p.raw_close * p.volume'}
    order = orders[metric]
    return f"""
SELECT s.current_ticker, i.issuer_name, i.sector,
       p.trade_date, p.volume, p.raw_close,
       ROUND(p.raw_close * p.volume, 2) AS estimated_dollar_volume
FROM security_master AS s
JOIN issuer AS i ON i.issuer_id = s.issuer_id
JOIN price_daily AS p ON p.security_id = s.security_id
WHERE s.exchange = 'NASDAQ' AND s.in_universe = 1
  AND s.currency = 'USD' AND p.trade_date = %(trade_date)s
  AND p.volume IS NOT NULL AND p.volume >= 0 AND p.raw_close > 0
ORDER BY {order} DESC, s.current_ticker, s.security_id
LIMIT %(top_n)s
"""

Q4 = """
WITH benchmark AS (
    SELECT b_end.adj_close / b_start.adj_close - 1 AS benchmark_return
    FROM market_index_daily AS b_start
    JOIN market_index_daily AS b_end ON b_end.symbol = b_start.symbol
    WHERE b_start.symbol = %(benchmark)s
      AND b_start.trade_date = %(start_date)s
      AND b_end.trade_date = %(end_date)s
      AND b_start.adj_close > 0 AND b_end.adj_close > 0
)
SELECT s.current_ticker, s.exchange,
       ROUND((p_end.adj_close / p_start.adj_close - 1) * 100, 2) AS stock_return_pct,
       %(benchmark)s AS benchmark,
       ROUND(b.benchmark_return * 100, 2) AS benchmark_return_pct,
       ROUND((p_end.adj_close / p_start.adj_close - 1 - b.benchmark_return) * 100, 2)
           AS excess_return_pp
FROM security_master AS s
JOIN price_daily AS p_start ON p_start.security_id = s.security_id
    AND p_start.trade_date = %(start_date)s
JOIN price_daily AS p_end ON p_end.security_id = s.security_id
    AND p_end.trade_date = %(end_date)s
CROSS JOIN benchmark AS b
WHERE s.in_universe = 1 AND s.currency = 'USD'
  AND p_start.adj_close > 0 AND p_end.adj_close > 0
  AND p_end.adj_close / p_start.adj_close - 1 > b.benchmark_return
ORDER BY excess_return_pp DESC, s.security_id
LIMIT %(top_n)s
"""
