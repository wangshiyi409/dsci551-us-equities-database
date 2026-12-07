# DSCI 551 — U.S. Equities Database

This project uses Python and MySQL to combine U.S.-listed equity prices, company information, financial statements, and SPY/QQQ benchmark data. The repository includes data-ingestion scripts, a SQL query workload, an index experiment, and a Streamlit demo that queries MySQL.

## Database setup

Use Python 3.10+ and a running MySQL server. The ingestion scripts use the database `dsci551_project_quant`. In MySQL Workbench, use the schema scripts in [`sql/`](sql/) to set up the issuer and security tables, daily prices, financial statements, benchmark prices, and ingestion logs before loading data.

From the repository root, install the Python dependencies and validate the included securities universe:

```powershell
python -m pip install -r 551_demo_app/requirements.txt
python 07_load_universe_master.py --validate-only
```

Keep `universe_final_v1_1.csv` and `loader_manifest.json` together in the repository root. The CSV contains 5,083 security records, and the loader checks its SHA-256 against the manifest.

## Load data

The commands below show a small example using NVDA and the SPY/QQQ benchmarks. Download steps require a Financial Modeling Prep (FMP) API key with access to the relevant endpoints. Enter credentials locally when prompted.

```powershell
python 07_load_universe_master.py --load

python 09_download_prices.py --symbols NVDA
python 13_load_prices_v2.py --symbols NVDA
python 13_load_prices_v2.py --symbols NVDA --load

python 14_financial_pipeline.py download --symbols NVDA
python 14_financial_pipeline.py check --symbols NVDA
python 14_financial_pipeline.py load --symbols NVDA

python 15_benchmark_pipeline.py download
python 15_benchmark_pipeline.py check
python 15_benchmark_pipeline.py load
```

The `07` command loads the full master tables. The NVDA example limits the daily-price and financial-statement steps to one symbol. Use `--all` in those steps to request broader coverage, subject to API access and data availability.

The daily-price loader requires both volume columns to be `DECIMAL(38,12)`. If it reports an older compatible schema, review the migration and use `--load --migrate-volume-schema` after offline validation. The daily-price diagnostic manifest is used only when a normal cache entry is missing. That fallback also requires the corresponding cached response.

Scripts `05` and `06` document the upstream candidate discovery and review process. Script `08` backfills IPO dates using saved company profiles. The load example starts from the included finalized universe.

## Run the demo and review the SQL

- [Streamlit setup and usage](551_demo_app/README.md). Run Q1 for stock history, Q2 for Nasdaq trading activity, and Q4 for benchmark outperformance.
- [SQL query workload](sql/05_query_workload.sql). Run the queries against the populated MySQL database.
- [Physical-design experiment](sql/). Open the script beginning with `06_Physical-Design Experiment` to review the index experiment.
- [Q5 execution-plan guide](551_demo_app/Q5_EXPLAIN_GUIDE.md). Review the execution plan for the financial-statement screening query.
