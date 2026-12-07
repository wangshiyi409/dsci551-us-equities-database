-- Q1 What were a selected stock's adjusted prices, daily returns, and trading volumes over a user-specified date range?
SELECT s.current_ticker, p.trade_date, p.adj_close,p.volume,
    ROUND((p.adj_close / LAG(p.adj_close) OVER (ORDER BY p.trade_date) - 1) * 100,2) AS daily_return_pct
FROM security_master AS s
JOIN price_daily AS p ON s.security_id = p.security_id
WHERE s.current_ticker = 'NVDA'
  AND s.exchange = 'NASDAQ'
  AND s.in_universe = 1
  AND p.trade_date BETWEEN '2026-10-01' AND '2026-11-13'
ORDER BY p.trade_date;

-- Q2 Which Nasdaq securities had the highest trading dollar volume on a selected trading date, 
-- and what companies and sectors did they represent?
SELECT s.current_ticker, i.issuer_name, i.sector,
    p.trade_date, p.volume, p.raw_close,
    ROUND(p.raw_close * p.volume, 2) AS estimated_dollar_volume
FROM security_master AS s
JOIN issuer AS i ON s.issuer_id = i.issuer_id
JOIN price_daily AS p ON s.security_id = p.security_id
WHERE s.exchange = 'NASDAQ'
  AND s.in_universe = 1
  AND s.currency = 'USD'
  AND p.trade_date = '2026-11-13'
  AND p.volume IS NOT NULL
  AND p.raw_close > 0
ORDER BY p.volume DESC, s.current_ticker
LIMIT 10;


-- Q3 Which sectors produced the highest average return over the most recent 20 trading days? 
-- 1. Find the last trading date
SET @end_date = (SELECT MAX(trade_date) FROM market_index_daily WHERE symbol = 'SPY');
-- 2. find the start trading date (20days before end date)
SET @start_date = (SELECT trade_date FROM market_index_daily 
                   WHERE symbol = 'SPY' AND trade_date <= @end_date
                   ORDER BY trade_date DESC
	               LIMIT 1 OFFSET 20);
-- 3. Calculate the average interval return rate of each sector.
SELECT i.sector, COUNT(*) AS stock_count, @start_date AS start_date, @end_date AS end_date,
      ROUND(AVG(p_end.adj_close / p_start.adj_close - 1) * 100, 2) AS avg_return_pct
FROM security_master AS s
JOIN issuer AS i ON s.issuer_id = i.issuer_id
JOIN price_daily AS p_start ON s.security_id = p_start.security_id AND p_start.trade_date = @start_date
JOIN price_daily AS p_end ON s.security_id = p_end.security_id AND p_end.trade_date = @end_date
WHERE s.in_universe = 1 AND s.currency = 'USD' AND i.sector IS NOT NULL 
      AND i.sector <> '' AND p_start.adj_close > 0 AND p_end.adj_close > 0
GROUP BY i.sector
ORDER BY avg_return_pct DESC, i.sector;


-- Q4 Which stocks outperformed SPY or QQQ over a selected period, and by how much?
-- 1. Set date range and benchmark
SET @start_date = '2026-10-01';
SET @end_date = '2026-11-13';
SET @benchmark = 'SPY';

-- 2. calucate the internal return rate of benchmark
SET @benchmark_return = (
    SELECT b_end.adj_close / b_start.adj_close - 1
    FROM market_index_daily AS b_start
    JOIN market_index_daily AS b_end ON b_start.symbol = b_end.symbol
    WHERE b_start.symbol = @benchmark AND b_start.trade_date = @start_date
      AND b_end.trade_date = @end_date AND b_start.adj_close > 0 AND b_end.adj_close > 0
);
-- 3. Identify the stocks that outperformed the benchmark.
SELECT s.current_ticker, s.exchange,
    ROUND((p_end.adj_close / p_start.adj_close - 1) * 100, 2) AS stock_return_pct,
    @benchmark AS benchmark,
    ROUND(@benchmark_return * 100, 2)
        AS benchmark_return_pct,
    ROUND((p_end.adj_close / p_start.adj_close - 1 - @benchmark_return) * 100, 2) AS excess_return_pp
FROM security_master AS s
JOIN price_daily AS p_start ON s.security_id = p_start.security_id
   AND p_start.trade_date = @start_date
JOIN price_daily AS p_end ON s.security_id = p_end.security_id
   AND p_end.trade_date = @end_date
WHERE s.in_universe = 1 AND s.currency = 'USD' AND p_start.adj_close > 0
  AND p_end.adj_close > 0 AND (p_end.adj_close / p_start.adj_close - 1)> @benchmark_return
ORDER BY excess_return_pp DESC, s.security_id
LIMIT 20;


-- Q5 Which companies combine positive year-over-year revenue growth, positive free cash flow, and acceptable leverage? 
-- Set the fiscal year and maximum debt-to-assets ratio
SET @fiscal_year = 2025;
SET @max_debt_ratio = 0.50;
SELECT i.issuer_id, i.issuer_name, i.sector,inc.fiscal_year,inc.reported_currency,
    ROUND((inc.revenue / prev.revenue - 1) * 100, 2) AS revenue_growth_pct, cf.free_cash_flow,
    ROUND( bs.total_debt / bs.total_assets * 100, 2) AS debt_to_assets_pct
FROM issuer AS i
JOIN fundamentals_income_statement AS inc ON i.issuer_id = inc.issuer_id
JOIN fundamentals_income_statement AS prev ON inc.issuer_id = prev.issuer_id
   AND prev.fiscal_year = inc.fiscal_year - 1 AND prev.period = inc.period
   AND prev.reported_currency = inc.reported_currency
JOIN fundamentals_balance_sheet AS bs ON inc.issuer_id = bs.issuer_id
   AND inc.fiscal_year = bs.fiscal_year AND inc.period = bs.period
   AND inc.period_end_date = bs.period_end_date AND inc.reported_currency = bs.reported_currency
JOIN fundamentals_cash_flow AS cf ON inc.issuer_id = cf.issuer_id
   AND inc.fiscal_year = cf.fiscal_year AND inc.period = cf.period
   AND inc.period_end_date = cf.period_end_date AND inc.reported_currency = cf.reported_currency
WHERE inc.fiscal_year = @fiscal_year AND inc.period = 'FY'
  AND prev.revenue > 0 AND inc.revenue > prev.revenue AND cf.free_cash_flow > 0
  AND bs.total_assets > 0 AND bs.total_debt >= 0 AND bs.total_debt / bs.total_assets < @max_debt_ratio
  AND EXISTS (
      SELECT 1 FROM security_master AS s WHERE s.issuer_id = i.issuer_id AND s.in_universe = 1)
ORDER BY revenue_growth_pct DESC, i.issuer_id
LIMIT 20;


-- Q6  Which securities experienced the largest maximum drawdown during the one-year period? 
-- Keep the same date range for comparison
SET @start_date = '2025-11-15';
SET @end_date = '2026-11-13';

SET @expected_days = (SELECT COUNT(*) FROM market_index_daily
    WHERE symbol = 'SPY' AND trade_date BETWEEN @start_date AND @end_date);
    
WITH price_peaks AS (
    -- Read prices first and keep only the required columns
    SELECT p.security_id, p.trade_date, p.adj_close,
        MAX(p.adj_close) OVER (
            PARTITION BY p.security_id
            ORDER BY p.trade_date
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS running_peak
    FROM price_daily AS p
    STRAIGHT_JOIN security_master AS s ON s.security_id = p.security_id
    STRAIGHT_JOIN market_index_daily AS calendar ON calendar.symbol = 'SPY'
       AND calendar.trade_date = p.trade_date
    WHERE s.in_universe = 1 AND s.currency = 'USD'
      AND p.trade_date BETWEEN @start_date AND @end_date AND p.adj_close > 0),
drawdowns AS (
    -- Calculate one result per security
    SELECT security_id, MIN(trade_date) AS first_date, MAX(trade_date) AS last_date,
        COUNT(*) AS trading_days, MAX(1 - adj_close / running_peak) AS max_drawdown
    FROM price_peaks
    GROUP BY security_id
    HAVING COUNT(*) = @expected_days)
-- Add security labels after aggregation
SELECT
    s.current_ticker,
    s.exchange,
    d.first_date,
    d.last_date,
    d.trading_days,
    ROUND(d.max_drawdown * 100, 2) AS max_drawdown_pct
FROM drawdowns AS d
JOIN security_master AS s
    ON s.security_id = d.security_id
ORDER BY d.max_drawdown DESC, d.security_id
LIMIT 20;