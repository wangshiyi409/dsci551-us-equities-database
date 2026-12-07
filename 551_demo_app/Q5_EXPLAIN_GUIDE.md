# Q5 execution plan review

## What is already visible in the SQL

The query answers: which eligible issuers in fiscal year 2025 have positive year-over-year revenue growth, positive free cash flow, and debt/assets no greater than 50%?

- `inc` is the current annual income statement; `prev` is the previous year's annual income statement. This is a self-join of the same table.
- `bs` and `cf` join the balance sheet and cash-flow statement for the same issuer, fiscal year, FY period, period-end date and reporting currency.
- `i` supplies the issuer name and sector.
- `EXISTS` tests whether an issuer has at least one eligible security. It avoids multiplying financial rows simply because an issuer has multiple security classes.
- `ORDER BY revenue_growth_pct DESC ... LIMIT 20` sorts qualifying companies by the calculated growth percentage and returns up to 20.

These statements describe SQL semantics, not an observed physical execution plan. The screen uses currently stored reports; it does not apply filing/accepted-date cutoffs for a historical backtest. The 50% debt/assets threshold is a demonstration rule, not a universal investment standard across industries.

## Step 1

Run `sql/q5_explain.sql` completely in one Workbench connection. It has two SET statements followed by EXPLAIN and EXPLAIN FORMAT=TREE for the same SELECT.

EXPLAIN reports the optimizer's planned execution without running the SELECT. Do not label its costs or estimated rows as measured runtime or actual rows.

## Step 2

Send the tabular EXPLAIN result and the complete tree result. Copy a cell's full value rather than sending a truncated preview.

We will inspect:

1. Which table the optimizer starts from, and which predicates it applies there.
2. The chosen keys and access methods for `inc`, `prev`, `bs`, `cf`, `i`, and the eligible-security test.
3. Whether the tree shows nested-loop joins, a hash join, materialization, or a transformed EXISTS/semi-join. We must use the actual plan rather than guess.
4. Where the filter, sort and limit appear.
5. Whether expected unique keys prevent duplicate statement matches. The current DDL is needed to confirm this.

## Step 3 if measured performance is useful

Run the same SET statements and replace the EXPLAIN prefix with EXPLAIN ANALYZE. This executes the query. Save its complete output and elapsed time. Do not invent a runtime if only EXPLAIN is available.

## English explanation that is safe before the plan arrives

“Q5 joins company information with three financial statements. I join the income-statement table twice to compare the current fiscal year with the previous year. The balance-sheet and cash-flow joins align the reporting period and currency. An EXISTS condition keeps only issuers with an eligible security, without creating an extra result for every security class. Finally, the query ranks the qualifying companies by revenue growth. I use EXPLAIN to check the optimizer's join order, chosen indexes, and sorting operations.”

After seeing the plan, add one specific sentence about the actual join and access method. For example, an index lookup in a nested loop and a hash join have different explanations; they are not interchangeable.
