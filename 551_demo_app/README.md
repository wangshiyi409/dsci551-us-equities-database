# DSCI 551 simple application

This application runs Q1, Q2 and Q4 against your existing MySQL database. It does not use hard-coded result rows or require an FMP API key. The interface is in English.

## Windows setup

Start MySQL, then open PowerShell in the repository root and run the following commands. Keep MySQL running. In PowerShell:

```powershell
cd 551_demo_app
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

Open the local URL printed by Streamlit, usually http://localhost:8501. Enter your MySQL connection information in the sidebar. The default database is `dsci551_project_quant`. Enter your password locally; do not send it in chat. The application retains credentials only in the active Streamlit session. Stop it with Ctrl+C.

No activation command is needed, so PowerShell execution-policy restrictions on Activate.ps1 do not block these steps.

## First run

1. Click Connect. The application checks the exact fields it needs before offering queries.
2. Run Q1 for NVDA, 2026-10-01 through 2026-11-13. Compare a few rows with Workbench. The app keeps the screenshot query's first-row return behavior: no prior observation outside the selected window.
3. Run Q2 for 2026-11-13, Trading volume, Top 10. It intentionally filters NASDAQ, just like the slide. Estimated dollar volume is an additional selectable ranking.
4. Run Q4 for SPY, 2026-10-01 through 2026-11-13. Dates come from actual benchmark records. Stock observations must exist at both endpoints. Excess return is in percentage points.
5. Change an input and press the relevant Run button to demonstrate interaction. The result label always records the parameters actually executed. Selecting new inputs alone does not run a query.

Connections use read-only transactions. Queries use parameter binding. There is no insert/update/delete/index-creation functionality. The app does not run slow Q6 automatically. Result tables and the price chart come from live MySQL responses; displayed parameters and sample defaults are not fabricated data. App timing includes connecting and fetching, so do not compare it to the index experiment's EXPLAIN ANALYZE timing.

## Export the actual schema

```powershell
.\.venv\Scripts\python.exe export_schema.py
```

This runs SHOW CREATE TABLE and SHOW INDEX for the eight core tables. It creates `schema_review/current_schema.sql` and `schema_review/current_indexes.json` without exporting data rows or passwords. These current definitions are more authoritative than older creation scripts after migrations.

For the complete Q1–Q6 review, also upload the final six SQL statements saved from Workbench. The app was built from the SQL visible in the final PPT; it does not prove that your separately saved scripts match those screenshots.

## Q5 plan

Open `sql/q5_explain.sql` in Workbench. Run the complete file in one connection. Send both result grids, preferably copied as text or exported as CSV. Read `Q5_EXPLAIN_GUIDE.md` before presenting. This obtains estimated plans without executing the SELECT; it does not add an index.

## Validation boundary

Python syntax is compiled and query semantics are checked against small SQLite fixtures. These checks do not replace MySQL execution. Streamlit and the MySQL connector could not be installed in the authoring environment, so browser startup is not verified here. The remote environment also cannot access your Windows localhost database. Your local startup, connection, real-schema check and result comparison are the remaining acceptance steps. No performance result or join algorithm is claimed for Q5 until its actual plan is available.

## Implementation references

- https://docs.streamlit.io/develop/api-reference/execution-flow/st.form
- https://docs.streamlit.io/develop/api-reference/caching-and-state/st.session_state
- https://dev.mysql.com/doc/connector-python/en/connector-python-api-mysqlconnection-start-transaction.html
- https://dev.mysql.com/doc/connector-python/en/connector-python-api-mysqlcursor-execute.html
