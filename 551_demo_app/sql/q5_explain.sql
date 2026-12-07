USE dsci551_project_quant;

-- Q5: Annual financial screen for eligible issuers.
-- Match reporting periods and currencies across financial statements.
-- This is a current-data screen, not a historical point-in-time backtest.
SET @fiscal_year = 2025;
SET @max_debt_ratio = 0.50;


-- Estimated tabular plan; this does not execute the SELECT.
EXPLAIN
SELECT i.issuer_id, i.issuer_name, i.sector,
       inc.fiscal_year, inc.reported_currency,
       ROUND((inc.revenue / prev.revenue - 1) * 100, 2) AS revenue_growth_pct,
       cf.free_cash_flow,
       ROUND(bs.total_debt / bs.total_assets * 100, 2) AS debt_to_assets_pct
FROM issuer AS i
JOIN fundamentals_income_statement AS inc
  ON i.issuer_id = inc.issuer_id
JOIN fundamentals_income_statement AS prev
  ON inc.issuer_id = prev.issuer_id
 AND prev.fiscal_year = inc.fiscal_year - 1
 AND prev.period = inc.period
 AND prev.reported_currency = inc.reported_currency
JOIN fundamentals_balance_sheet AS bs
  ON inc.issuer_id = bs.issuer_id
 AND inc.fiscal_year = bs.fiscal_year
 AND inc.period = bs.period
 AND inc.period_end_date = bs.period_end_date
 AND inc.reported_currency = bs.reported_currency
JOIN fundamentals_cash_flow AS cf
  ON inc.issuer_id = cf.issuer_id
 AND inc.fiscal_year = cf.fiscal_year
 AND inc.period = cf.period
 AND inc.period_end_date = cf.period_end_date
 AND inc.reported_currency = cf.reported_currency
WHERE inc.fiscal_year = @fiscal_year AND inc.period = 'FY'
  AND prev.revenue > 0 AND inc.revenue > prev.revenue
  AND cf.free_cash_flow > 0
  AND bs.total_assets > 0 AND bs.total_debt >= 0
  AND bs.total_debt / bs.total_assets <= @max_debt_ratio
  AND EXISTS (
      SELECT 1 FROM security_master AS s
      WHERE s.issuer_id = i.issuer_id AND s.in_universe = 1
  )
ORDER BY revenue_growth_pct DESC, i.issuer_id
LIMIT 20;


-- Estimated tree plan for join-order interpretation.
EXPLAIN FORMAT=TREE
SELECT i.issuer_id, i.issuer_name, i.sector,
       inc.fiscal_year, inc.reported_currency,
       ROUND((inc.revenue / prev.revenue - 1) * 100, 2) AS revenue_growth_pct,
       cf.free_cash_flow,
       ROUND(bs.total_debt / bs.total_assets * 100, 2) AS debt_to_assets_pct
FROM issuer AS i
JOIN fundamentals_income_statement AS inc
  ON i.issuer_id = inc.issuer_id
JOIN fundamentals_income_statement AS prev
  ON inc.issuer_id = prev.issuer_id
 AND prev.fiscal_year = inc.fiscal_year - 1
 AND prev.period = inc.period
 AND prev.reported_currency = inc.reported_currency
JOIN fundamentals_balance_sheet AS bs
  ON inc.issuer_id = bs.issuer_id
 AND inc.fiscal_year = bs.fiscal_year
 AND inc.period = bs.period
 AND inc.period_end_date = bs.period_end_date
 AND inc.reported_currency = bs.reported_currency
JOIN fundamentals_cash_flow AS cf
  ON inc.issuer_id = cf.issuer_id
 AND inc.fiscal_year = cf.fiscal_year
 AND inc.period = cf.period
 AND inc.period_end_date = cf.period_end_date
 AND inc.reported_currency = cf.reported_currency
WHERE inc.fiscal_year = @fiscal_year AND inc.period = 'FY'
  AND prev.revenue > 0 AND inc.revenue > prev.revenue
  AND cf.free_cash_flow > 0
  AND bs.total_assets > 0 AND bs.total_debt >= 0
  AND bs.total_debt / bs.total_assets <= @max_debt_ratio
  AND EXISTS (
      SELECT 1 FROM security_master AS s
      WHERE s.issuer_id = i.issuer_id AND s.in_universe = 1
  )
ORDER BY revenue_growth_pct DESC, i.issuer_id
LIMIT 20;
