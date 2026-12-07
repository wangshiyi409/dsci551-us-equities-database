"""Export actual DDL/index metadata for review, without exporting market data."""
from pathlib import Path
from getpass import getpass
import json
import mysql.connector

TABLES = ['issuer', 'security_master', 'price_daily', 'fundamentals_income_statement',
          'fundamentals_balance_sheet', 'fundamentals_cash_flow', 'market_index_daily',
          'ingestion_runs']

def main():
    config = dict(host=input('MySQL host [localhost]: ').strip() or 'localhost',
                  port=int(input('MySQL port [3306]: ').strip() or '3306'),
                  user=input('MySQL username [root]: ').strip() or 'root',
                  password=getpass('MySQL password (hidden): '),
                  database=input('Database [dsci551_project_quant]: ').strip() or 'dsci551_project_quant',
                  connection_timeout=10)
    conn = mysql.connector.connect(**config)
    cur = conn.cursor()
    ddl, indexes = [], {}
    try:
        for name in TABLES:
            # Names are from the fixed table allowlist above.
            cur.execute(f'SHOW CREATE TABLE `{name}`')
            ddl.append(cur.fetchone()[1] + ';\n')
            cur.execute(f'SHOW INDEX FROM `{name}`')
            cols = cur.column_names
            indexes[name] = [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        cur.close(); conn.close()
    folder = Path(__file__).resolve().parent / 'schema_review'
    folder.mkdir(exist_ok=True)
    (folder / 'current_schema.sql').write_text('\n'.join(ddl), encoding='utf-8')
    (folder / 'current_indexes.json').write_text(json.dumps(indexes, indent=2, default=str), encoding='utf-8')
    print(f'Saved current_schema.sql and current_indexes.json in {folder}')
    print('No table rows or passwords were exported. Upload these two files for schema review.')

if __name__ == '__main__':
    main()
