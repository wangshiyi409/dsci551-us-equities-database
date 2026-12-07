"""DSCI 551 demo interface. Run: python -m streamlit run app.py"""
from datetime import date
import time
import streamlit as st
import mysql.connector
from db import inspect_database, read_frame
from queries import Q1, Q4, q2_sql

st.set_page_config(page_title='DSCI 551 Equity Research', layout='wide')
st.title('US-listed Equity Research Database')
st.caption('DSCI 551 · Shiyi Wang · Live MySQL queries')

with st.sidebar:
    st.header('Database connection')
    if 'db_config' not in st.session_state:
        with st.form('connection'):
            host = st.text_input('Host', 'localhost')
            port = st.number_input('Port', min_value=1, max_value=65535, value=3306)
            user = st.text_input('Username', 'root')
            password = st.text_input('Password', type='password')
            database = st.text_input('Database', 'dsci551_project_quant')
            connect = st.form_submit_button('Connect')
        if connect:
            config = dict(host=host.strip(), port=int(port), user=user.strip(),
                          password=password, database=database.strip())
            try:
                with st.spinner('Checking tables and loading available dates...'):
                    securities, calendar, version = inspect_database(config)
                st.session_state.update(db_config=config, securities=securities,
                                        calendar=calendar, version=version)
                st.rerun()
            except (mysql.connector.Error, ValueError) as exc:
                st.error(f'Connection or schema check failed: {exc}')
    else:
        st.success('Connected')
        st.caption(f'MySQL {st.session_state.version}')
        if st.button('Disconnect'):
            st.session_state.clear()
            st.rerun()

if 'db_config' not in st.session_state:
    st.info('Connect to your local MySQL database in the sidebar to begin.')
    st.write('Choose a stock history, a Nasdaq trading-volume ranking, or a benchmark comparison.')
    st.stop()

config = st.session_state.db_config
calendar = st.session_state.calendar
choice = st.radio('Research question', ['Q1 · Stock history', 'Q2 · Nasdaq activity',
                                      'Q4 · Benchmark comparison'], horizontal=True)
query_sql = None
params = {}
submitted = False
label = ''

def default_start(dates):
    target = date(2026, 10, 1)
    return dates.index(target) if target in dates else max(0, len(dates) - 31)

if choice.startswith('Q1'):
    st.subheader('Adjusted prices, daily returns and trading volumes')
    securities = st.session_state.securities
    choices = securities.security_id.tolist()
    labels = {r.security_id: f'{r.current_ticker} ({r.exchange}) — ID {r.security_id}'
              for r in securities.itertuples()}
    preferred = securities[(securities.current_ticker == 'NVDA') & (securities.exchange == 'NASDAQ')]
    index = choices.index(preferred.iloc[0].security_id) if not preferred.empty else 0
    dates = sorted(set(calendar.trade_date))
    with st.form('history'):
        sid = st.selectbox('Security', choices, index=index, format_func=lambda v: labels[v])
        left, right = st.columns(2)
        start = left.date_input('Start date', dates[default_start(dates)], min_value=dates[0], max_value=dates[-1])
        end = right.date_input('End date', dates[-1], min_value=dates[0], max_value=dates[-1])
        submitted = st.form_submit_button('Run stock history')
    query_sql = Q1
    params = dict(security_id=int(sid), start_date=start, end_date=end)
    label = f'{labels[sid]} · {start} to {end}'
    st.caption('The first row has no daily return because LAG uses only rows inside the selected window. '
               'Later returns compare adjacent stored observations. Missing/nonpositive prices produce blank returns.')
elif choice.startswith('Q2'):
    st.subheader('Nasdaq activity on a selected trading date')
    dates = sorted(set(calendar[calendar.symbol == 'SPY'].trade_date))
    if not dates:
        st.warning('SPY calendar is unavailable.'); st.stop()
    with st.form('activity'):
        trading_date = st.selectbox('Trading date', dates, index=len(dates)-1)
        metric = st.selectbox('Rank by', ['Trading volume', 'Estimated dollar volume'])
        top_n = st.selectbox('Top rows', [10, 20, 50])
        submitted = st.form_submit_button('Run activity ranking')
    query_sql = q2_sql(metric)
    params = dict(trade_date=trading_date, top_n=top_n)
    label = f'NASDAQ · {trading_date} · Top {top_n} by {metric.lower()}'
    st.caption('Estimated dollar volume = raw closing price × volume. It approximates traded value.')
else:
    st.subheader('Stocks that outperformed SPY or QQQ')
    # Benchmark changes outside the form so its trading-date options update immediately.
    available = [b for b in ['SPY', 'QQQ'] if b in set(calendar.symbol)]
    benchmark = st.selectbox('Benchmark ETF', available)
    dates = sorted(set(calendar[calendar.symbol == benchmark].trade_date))
    with st.form(f'benchmark_{benchmark}'):
        left, right = st.columns(2)
        start = left.selectbox('Start trading date', dates, index=default_start(dates))
        end = right.selectbox('End trading date', dates, index=len(dates)-1)
        top_n = st.selectbox('Top rows', [20, 10, 50])
        submitted = st.form_submit_button('Run benchmark comparison')
    query_sql = Q4
    params = dict(benchmark=benchmark, start_date=start, end_date=end, top_n=top_n)
    label = f'{benchmark} · {start} to {end} · Top {top_n} outperformers'
    st.caption('Stocks must have positive adjusted prices on both exact benchmark dates. '
               'Excess return is the difference in percentage points, not a relative percentage.')

if submitted:
    st.session_state.pop('result', None)
    if 'start_date' in params and params['start_date'] > params['end_date']:
        st.error('Start date must not be later than end date.')
    elif choice.startswith('Q4') and params['start_date'] == params['end_date']:
        st.error('Choose two different trading dates.')
    else:
        try:
            with st.spinner('Running a read-only query on MySQL...'):
                begin = time.perf_counter()
                df = read_frame(config, query_sql, params)
                elapsed = time.perf_counter() - begin
            st.session_state.result = dict(choice=choice, label=label, df=df, sql=query_sql,
                                           params=params, elapsed=elapsed)
        except mysql.connector.Error as exc:
            st.error(f'Query failed: {exc}')

result = st.session_state.get('result')
if result and result['choice'] == choice:
    st.markdown('### Last executed result')
    st.write(result['label'])
    df = result['df']
    st.caption(f"{len(df):,} rows · {result['elapsed']:.3f} seconds including connection and fetch. "
               'These timings are not the EXPLAIN ANALYZE experiment timings.')
    if df.empty:
        st.info('No matching records for these parameters. This is a valid query result.')
    else:
        if choice.startswith('Q1'):
            st.line_chart(df.set_index('trade_date')[['adj_close']])
        st.dataframe(df, use_container_width=True, hide_index=True)
        st.download_button('Download result CSV', df.to_csv(index=False).encode('utf-8-sig'),
                           file_name=choice[:2].lower() + '_result.csv', mime='text/csv')
    with st.expander('SQL and query parameters'):
        st.code(result['sql'], language='sql')
        st.write(result['params'])
