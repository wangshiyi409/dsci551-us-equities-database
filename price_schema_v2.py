"""Guard/migrate only the two volume columns; preserve existing price records."""
import csv
from pathlib import Path


def ensure_volume_schema(conn,allow_migration,backup_dir):
    cur=conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT COLUMN_NAME, DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE, COLUMN_TYPE "
                    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME='price_daily' AND COLUMN_NAME IN ('volume','adj_volume')")
        cols={r['COLUMN_NAME']:r for r in cur.fetchall()}
        if len(cols)!=2:raise ValueError('Expected both volume columns in price_daily')
        ready=all(r['DATA_TYPE']=='decimal' and int(r['NUMERIC_PRECISION'])==38 and int(r['NUMERIC_SCALE'])==12 for r in cols.values())
        if ready:
            conn.commit();return {'status':'already_decimal_38_12'}
        if not allow_migration:
            raise ValueError('Volume schema is still integer/incompatible. Use --load --migrate-volume-schema after offline validation.')
        for r in cols.values():
            if r['DATA_TYPE'] not in {'bigint','decimal'}:
                raise ValueError('Unexpected volume column type; migration needs manual review')
            if r['DATA_TYPE']=='decimal' and not (int(r['NUMERIC_PRECISION'])-int(r['NUMERIC_SCALE'])<=26 and int(r['NUMERIC_SCALE'])<=12):
                raise ValueError('Existing decimal volume type might lose precision; no automatic narrowing')
        backup_dir=Path(backup_dir);backup_dir.mkdir(parents=True,exist_ok=True)
        cur.execute('SHOW CREATE TABLE price_daily')
        ddl=cur.fetchone()
        (backup_dir/'price_daily_before.sql').write_text(next(str(v) for k,v in ddl.items() if k.lower().startswith('create table')),encoding='utf-8')
        cur.execute('SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS '
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='price_daily' AND CONSTRAINT_TYPE='CHECK'")
        names={r['CONSTRAINT_NAME'] for r in cur.fetchall()}
        conn.commit()
        # A streaming export bounds memory even if this table is already large.
        with (backup_dir/'price_daily_before.csv').open('w',encoding='utf-8-sig',newline='') as f:
            cur.execute('SELECT * FROM price_daily')
            fields=cur.column_names;writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();count=0
            while True:
                batch=cur.fetchmany(1000)
                if not batch:break
                writer.writerows(batch);count+=len(batch)
            f.flush()
        conn.commit()
        clauses=["MODIFY COLUMN volume DECIMAL(38,12) NULL COMMENT 'FMP non-split-adjusted endpoint volume; provider convention not independently verified'",
                 "MODIFY COLUMN adj_volume DECIMAL(38,12) NULL COMMENT 'FMP dividend-adjusted endpoint volume; preserve provider value'"]
        for column in ['volume','adj_volume']:
            name='chk_price_v2_'+column
            if name not in names:clauses.append('ADD CONSTRAINT '+name+' CHECK ('+column+' IS NULL OR '+column+'>=0)')
        print('[SCHEMA] Exported',count,'existing rows to',backup_dir,flush=True)
        print('[SCHEMA] Converting both volume columns to DECIMAL(38,12). MySQL DDL commits independently.',flush=True)
        cur.execute('ALTER TABLE price_daily '+', '.join(clauses));conn.commit()
        # Read back the effective types rather than assuming ALTER succeeded as intended.
        after=ensure_volume_schema(conn,False,backup_dir)
        return {'status':'migrated','backup_rows':count,'backup_dir':str(backup_dir),'verified':after['status']}
    finally:cur.close()
