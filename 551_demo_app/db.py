"""Short-lived, read-only MySQL connections. No credentials are written to disk."""
from decimal import Decimal
import mysql.connector
import pandas as pd
from queries import REQUIRED_COLUMNS, SECURITIES, CALENDAR

def read_frame(config, sql, params=None):
    conn = mysql.connector.connect(**config, connection_timeout=10)
    cursor = None
    try:
        conn.start_transaction(readonly=True)
        cursor = conn.cursor(dictionary=True)
        cursor.execute(sql, params or {})
        columns = cursor.column_names
        records = cursor.fetchall()
        df = pd.DataFrame(records, columns=columns)
        for col in df.columns:
            if any(isinstance(v, Decimal) for v in df[col].dropna().head(10)):
                df[col] = df[col].map(lambda v: float(v) if v is not None else None)
        return df
    finally:
        if cursor is not None:
            cursor.close()
        try:
            conn.rollback()
        finally:
            conn.close()

def inspect_database(config):
    columns = read_frame(config, """
        SELECT TABLE_NAME AS table_name, COLUMN_NAME AS column_name
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()
    """)
    missing = []
    for table, expected in REQUIRED_COLUMNS.items():
        actual = set(columns.loc[columns.table_name == table, 'column_name'])
        missing.extend(f'{table}.{c}' for c in sorted(expected - actual))
    if missing:
        raise ValueError('Required columns are missing: ' + ', '.join(missing))
    version = read_frame(config, 'SELECT VERSION() AS version').iloc[0]['version']
    securities = read_frame(config, SECURITIES)
    calendar = read_frame(config, CALENDAR)
    if securities.empty:
        raise ValueError('No eligible USD securities found.')
    if calendar.empty:
        raise ValueError('No positive SPY/QQQ adjusted benchmark prices found.')
    return securities, calendar, version
