import requests
import time
import json
import datetime
import pytz

import os
import pandas as pd
import sqlalchemy as db

import traceback
import logging
from logging.handlers import TimedRotatingFileHandler

import utility.config as config
import utility.alerting as alerting

# GLOBAL VARIABLES FROM CONFIG
WS = config.WS
SOLAR_SITES = config.SOLAR_SITES
SOLAR_OAUTH = config.SOLAR_OAUTH
SQL_CONNECTION = config.SQL_CONNECTION
SQL_TABLE = config.SQL_TABLE['SOLAR']
SDE = config.SDE
SDE_PATH = config.SDE_PATH
SDE_TABLE = config.SDE_TABLE['SOLAR']

BASEURL = 'https://monitoringapi.solaredge.com/v2/sites'
TOKEN_REFRESH_BUFFER_SECONDS = 300  # Refresh if expiring within 5 minutes
HEADERS = {
    'Accept': 'application/json, text/plain, */*',
    'Accept-Encoding': 'gzip, deflate, br, zstd',
    'Content-Type': 'application/json'
}

TIMEFRAMES = ['Monthly', 'Daily']
TIMEFRAME = None

SQL_ENGINE = db.create_engine(SQL_CONNECTION)

EXPORT_TO_CSV = False

TZ = pytz.timezone(config.TZ_Target)
TZL = pytz.timezone(config.TZ_Local)
NOW = TZL.localize(datetime.datetime.now()).astimezone(TZ)

SOLAR_LOGGER = None

# -------------------------------------

def get_reading_dates(start_date, time_frame):
    sdt = pd.Timestamp(start_date)
    if sdt.tzinfo is not None:
        sdt = sdt.tz_localize(None)
    offset = pd.offsets.MonthEnd(1) if time_frame == 'MONTH' else pd.offsets.Day(1)
    edt = sdt + offset
    edt = edt.replace(minute=0, hour=0, second=0, microsecond=0)
    return [sdt, edt]

def extract_reading(reading, time_frame):
    ts = reading.get('timestamp') or reading.get('date')
    start_date, end_date = get_reading_dates(ts, time_frame)
    energy = float(reading['value']) / 1000 if reading.get('value') is not None else None
    extract = {
        'start_date': start_date,
        'end_date': end_date,
        'kwh': energy
    }
    return extract

def load_token_store():
    token_file = SOLAR_OAUTH['token_file']
    if not os.path.exists(token_file):
        raise FileNotFoundError(
            f"SolarEdge OAuth token file not found at {token_file}. "
            "Run scripts/auth_solaredge.py for each site to complete OAuth 2.0 authorization."
        )
    with open(token_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if 'sites' in data and isinstance(data['sites'], dict):
        return data
    # Backward compatibility for single-token file format
    return {'sites': {'default': data}}


def save_token_store(token_store):
    token_file = SOLAR_OAUTH['token_file']
    tmp_file = f'{token_file}.tmp'
    with open(tmp_file, 'w', encoding='utf-8') as f:
        json.dump(token_store, f, indent=2)
    os.replace(tmp_file, token_file)


def refresh_access_token(site_id, token_store, site_key):
    tokens = token_store['sites'][site_key]
    refresh_token = tokens.get('refresh_token')
    if not refresh_token:
        raise RuntimeError(
            f"SolarEdge token entry for site {site_id} is missing a refresh_token. "
            "Re-run scripts/auth_solaredge.py to re-authorize."
        )

    setMessage(f'Refreshing SolarEdge OAuth 2.0 access token for site {site_id} ...')
    form_payload = {
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
    }
    response = requests.post(
        SOLAR_OAUTH['token_url'],
        data=form_payload,
        auth=(SOLAR_OAUTH['client_id'], SOLAR_OAUTH['client_secret']),
        headers={'Accept': 'application/json'},
        timeout=30,
    )
    if response.status_code in (400, 401, 415):
        json_payload = {
            **form_payload,
            'client_id': SOLAR_OAUTH['client_id'],
            'client_secret': SOLAR_OAUTH['client_secret'],
        }
        response = requests.post(
            SOLAR_OAUTH['token_url'],
            json=json_payload,
            headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
            timeout=30,
        )
    if not response.ok:
        raise RuntimeError(
            f"SolarEdge token refresh failed for site {site_id} (HTTP {response.status_code}): {response.text}"
        )

    data = response.json()
    if 'access_token' not in data:
        raise RuntimeError(f"SolarEdge refresh response missing access_token: {data}")

    now_ts = int(time.time())
    expires_in = int(data.get('expires_in', 3600))
    updated_tokens = {
        'site_id': str(site_id),
        'access_token': data['access_token'],
        'refresh_token': data.get('refresh_token') or refresh_token,
        'token_type': data.get('token_type', tokens.get('token_type', 'Bearer')),
        'scope': data.get('scope', tokens.get('scope', SOLAR_OAUTH['scope'])),
        'expires_in': expires_in,
        'expires_at': now_ts + expires_in,
        'updated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now_ts)),
    }
    token_store['sites'][site_key] = updated_tokens
    save_token_store(token_store)
    setMessage(f'Successfully refreshed and saved SolarEdge OAuth 2.0 tokens for site {site_id} ...')
    return updated_tokens['access_token']


def get_valid_access_token(site_id, force_refresh=False):
    token_store = load_token_store()
    sites = token_store.get('sites', {})
    site_key = str(site_id) if str(site_id) in sites else ('default' if 'default' in sites else None)
    if site_key is None:
        raise RuntimeError(
            f"No SolarEdge OAuth token found for site {site_id}. "
            "Run scripts/auth_solaredge.py and approve this site."
        )

    tokens = sites[site_key]
    now_ts = int(time.time())
    expires_at = int(tokens.get('expires_at', 0))

    if force_refresh or not tokens.get('access_token') or now_ts >= (expires_at - TOKEN_REFRESH_BUFFER_SECONDS):
        return refresh_access_token(site_id, token_store, site_key)
    return tokens['access_token']


def fetch_solar_energy_window(site_id, window_start, window_end, time_frame):
    params = {
        'from': window_start.isoformat(),
        'to': window_end.isoformat(),
        'resolution': time_frame,
    }
    url = f'{BASEURL}/{site_id}/energy'
    print(url, params)

    access_token = get_valid_access_token(site_id)
    req_headers = {**HEADERS, 'Authorization': f'Bearer {access_token}'}
    response = requests.get(url, params=params, headers=req_headers, timeout=30)

    if response.status_code == 401:
        setMessage(f'Received HTTP 401 from SolarEdge V2 API for site {site_id}; forcing token refresh and retrying ...')
        access_token = get_valid_access_token(site_id, force_refresh=True)
        req_headers = {**HEADERS, 'Authorization': f'Bearer {access_token}'}
        response = requests.get(url, params=params, headers=req_headers, timeout=30)

    if not response.ok:
        raise RuntimeError(
            f"SolarEdge V2 API request failed for site {site_id} (HTTP {response.status_code}): {response.text}"
        )

    results = response.json()
    return results.get('values') if 'values' in results else results.get('energy', {}).get('values', [])


def get_solar_reading_data(site_id, start_date, end_date, time_frame):
    # SolarEdge V2 limits resolution=DAY to a maximum window of 1 month; chunk into 28-day windows
    energy_values = []
    if time_frame == 'DAY':
        chunk_start = start_date
        max_delta = datetime.timedelta(days=28)
        while chunk_start < end_date:
            chunk_end = min(chunk_start + max_delta, end_date)
            energy_values.extend(fetch_solar_energy_window(site_id, chunk_start, chunk_end, time_frame))
            chunk_start = chunk_end
    else:
        energy_values = fetch_solar_energy_window(site_id, start_date, end_date, time_frame)

    # Deduplicate by timestamp in case chunk boundaries overlap
    seen_ts = set()
    unique_values = []
    for reading in energy_values:
        ts_key = reading.get('timestamp') or reading.get('date')
        if ts_key not in seen_ts:
            seen_ts.add(ts_key)
            unique_values.append(reading)

    kw = [extract_reading(reading, time_frame) for reading in unique_values]
    data = [reading for reading in kw if not check_invalid_reading(site_id, reading)]

    # convert to pandas dataframe
    df = []
    if len(data) > 0:
        df = pd.DataFrame(data)
        df.sort_values(by='start_date', inplace=True)

        df['service_location'] = site_id
        df['download_date'] = TZL.localize(datetime.datetime.now()).astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S')
        df['utility_data_join_id'] = '138348-7330' if site_id == 3599679 else '104865-50308'
        df = df[['service_location', 'start_date', 'end_date', 'kwh', 'download_date','utility_data_join_id']]

    return df

def compile_reading_data(service_locations, tf):
    dfs = []
    for service in service_locations:
        site_id = service['id']
        setMessage('')
        setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
        setMessage(f'Getting {TIMEFRAME.lower()} data for {site_id} ...')

        time_frame = 'MONTH' if tf == 'Monthly' else 'DAY'
        start_date, end_date = get_next_end_date(service)

        # Free-tier optimization: skip Monthly API calls if the last completed month is already in DB
        if tf == 'Monthly':
            first_of_this_month = NOW.date().replace(day=1)
            last_completed_month_end = first_of_this_month - datetime.timedelta(days=1)
            if start_date.date() >= last_completed_month_end:
                setMessage(
                    f'Monthly data for site {site_id} is already up to date through {start_date.strftime("%Y-%m-%d")}; skipping API call.'
                )
                continue

        if end_date and start_date < end_date and NOW > end_date:
            df = get_solar_reading_data(site_id, start_date, end_date, time_frame)
            if len(df) > 0:
                dfs.append(df)
                setMessage('')
                setMessage('------------------------------ Valid record(s) to be inserted ---------------------------------')
                setMessage(df.to_string(index=False))

    return dfs

def get_next_end_date(service):
    service_location = service['id']
    query = f"""
        SELECT TOP 1 
            * 
        FROM {SQL_TABLE[TIMEFRAME]} 
        WHERE 
            service_location = {service_location} 
        ORDER BY end_date DESC
    """
    df = pd.read_sql(query, con=SQL_ENGINE)

    start_date = TZ.localize(datetime.datetime.strptime('2023-08-01 00:00:00', '%Y-%m-%d %H:%S:%M'))
    end_date = TZ.localize(datetime.datetime.now().replace(minute=0, hour=0, second=0, microsecond=0))
    if len(df) > 0:
        start_date = TZ.localize(df.loc[0]['end_date'].replace(minute=0, hour=0, second=0, microsecond=0))

    return [start_date, end_date]

def check_invalid_reading(site_id, reading):
    start_date = reading['start_date'].strftime('%Y-%m-%d 00:00:00')
    end_date = reading['end_date'].strftime('%Y-%m-%d 00:00:00')

    query = f"""
        SELECT * 
        FROM {SQL_TABLE[TIMEFRAME]} 
        WHERE 
            service_location = {site_id} AND
            start_date = '{start_date}' AND
            end_date = '{end_date}'
        ORDER BY end_date DESC
    """
    df = pd.read_sql(query, con=SQL_ENGINE)

    is_not_full_duration = reading['end_date'] > pd.Timestamp(datetime.datetime.today().date())
    is_today = reading['start_date'].date() == datetime.datetime.today().date()
    record_not_valid = len(df) > 0 or is_not_full_duration or is_today
    if record_not_valid:
        setMessage('')
        setMessage('******************************* Invalid record, will be skipped *******************************')
        if is_today:
            setMessage(f'REASON: Record is current day ...')
        if is_not_full_duration:
            setMessage(f'REASON: Record duration is incomplete ...')
        if len(df) > 0:
            setMessage('REASON: Record already exists in database ...')

    return record_not_valid

def insert_into_arcgis_table(df, table):
    # Bypass arcpy and use pandas to insert into local SQL Server table for testing
    table_name = table.split('.')[-1]
    df.to_sql(name=table_name, con=SQL_ENGINE, index=False, if_exists='append', chunksize=500)

def check_dependent_directories():
    base_logs_dir = os.path.join(WS, 'logs')
    if not os.path.exists(base_logs_dir):
        os.mkdir(base_logs_dir)
    logs_dir = os.path.join(base_logs_dir, 'solar')
    if not os.path.exists(logs_dir):
        os.mkdir(logs_dir)

def configure_logger():
    # Configure logging
    global SOLAR_LOGGER
    
    logfile = os.path.join(WS, 'logs', 'solar', f'{NOW.strftime("%Y_%m_%d")}.log')
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    handler = TimedRotatingFileHandler(logfile, when="midnight", interval=1, encoding='utf8')
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(formatter)
    SOLAR_LOGGER = logging.getLogger('SOLAR_LOGGER')
    SOLAR_LOGGER.setLevel(logging.DEBUG)
    SOLAR_LOGGER.addHandler(handler)

def setMessage(message):
    SOLAR_LOGGER.debug(message)
    print(message)

def solaredge_get(site_id, subpath='', params=None, max_retries=3):
    """Perform an authenticated SolarEdge V2 GET with 401 refresh and 429 backoff."""
    url = f'{BASEURL}/{site_id}{subpath}'
    access_token = get_valid_access_token(site_id)
    for attempt in range(max_retries):
        req_headers = {**HEADERS, 'Authorization': f'Bearer {access_token}'}
        response = requests.get(url, params=params, headers=req_headers, timeout=30)

        if response.status_code == 401:
            setMessage(f'Received HTTP 401 from SolarEdge V2 API for site {site_id}; forcing token refresh and retrying ...')
            access_token = get_valid_access_token(site_id, force_refresh=True)
            continue

        if response.status_code == 429:
            wait_s = 2 * (attempt + 1)
            setMessage(f'Rate-limited (HTTP 429) on {url}; sleeping {wait_s}s before retry ...')
            time.sleep(wait_s)
            continue

        if not response.ok:
            raise RuntimeError(
                f"SolarEdge V2 API request failed for {url} (HTTP {response.status_code}): {response.text}"
            )

        time.sleep(0.35)  # Gentle pacing to stay well under per-second rate limits
        return response.json()

    raise RuntimeError(f"SolarEdge V2 API request exhausted retries for {url}")


def _parse_iso_naive(ts_str):
    if not ts_str:
        return None
    ts = pd.Timestamp(ts_str)
    if ts.tzinfo is not None:
        ts = ts.tz_convert(TZ).tz_localize(None)
    return ts.to_pydatetime()


def _parse_iso_utc(ts_str):
    if not ts_str:
        return None
    ts = pd.Timestamp(ts_str)
    if ts.tzinfo is None:
        ts = ts.tz_localize('UTC')
    else:
        ts = ts.tz_convert('UTC')
    return ts.to_pydatetime()


def sync_site_metadata_and_devices():
    """Fetch /v2/sites/{id} and /v2/sites/{id}/devices, upsert metadata tables, and run comms watchdog."""
    setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
    setMessage('Syncing SolarEdge site metadata, device inventory, and comms health ...')
    synced_at = TZL.localize(datetime.datetime.now()).astimezone(TZ).replace(tzinfo=None)

    for service in SOLAR_SITES:
        site_id = service['id']
        join_id = '138348-7330' if site_id == 3599679 else '104865-50308'

        # 1. Site metadata & comms watchdog
        site_data = solaredge_get(site_id)
        loc = site_data.get('location') or {}
        last_update_utc = _parse_iso_utc(site_data.get('lastUpdateTime'))

        meta_row = pd.DataFrame([{
            'site_id': site_id,
            'name': site_data.get('name'),
            'account_id': site_data.get('accountId'),
            'peak_power_kw': site_data.get('peakPower'),
            'activation_status': site_data.get('activationStatus'),
            'installation_date': _parse_iso_naive(site_data.get('installationDate')),
            'first_telemetry_time': _parse_iso_naive(site_data.get('firstTelemetryTime')),
            'last_update_time': _parse_iso_naive(site_data.get('lastUpdateTime')),
            'cellular_plan_expiration': site_data.get('cellularPlanExpirationDate'),
            'address': loc.get('address'),
            'city': loc.get('city'),
            'state_code': loc.get('stateCode'),
            'zip': loc.get('zip'),
            'latitude': loc.get('latitude'),
            'longitude': loc.get('longitude'),
            'timezone': loc.get('timezone'),
            'utility_data_join_id': join_id,
            'synced_at': synced_at,
        }])

        with SQL_ENGINE.begin() as conn:
            conn.execute(
                db.text(f"DELETE FROM {SQL_TABLE['SiteMetadata']} WHERE site_id = :sid"),
                {'sid': site_id}
            )
            meta_row.to_sql(name=SQL_TABLE['SiteMetadata'], con=conn, index=False, if_exists='append')

        alerting.handle_solar_comms_status(
            site_id=site_id,
            site_name=site_data.get('name') or str(site_id),
            last_update_utc=last_update_utc,
            stale_hours=48,
        )
        setMessage(
            f"Updated metadata for site {site_id} ({site_data.get('name')}); "
            f"lastUpdateTime={site_data.get('lastUpdateTime')}"
        )

        # 2. Device inventory (Free-tier optimization: refresh weekly on Fridays or if missing)
        existing_dev_cnt = pd.read_sql(
            f"SELECT COUNT(*) AS cnt FROM {SQL_TABLE['Devices']} WHERE site_id = {site_id}",
            con=SQL_ENGINE,
        ).loc[0, 'cnt']
        if NOW.weekday() == 4 or existing_dev_cnt == 0:
            devices = solaredge_get(site_id, '/devices')
            if isinstance(devices, list) and len(devices) > 0:
                dev_rows = []
                for d in devices:
                    dev_rows.append({
                        'site_id': site_id,
                        'serial_number': d.get('serialNumber'),
                        'device_type': d.get('type'),
                        'name': d.get('name'),
                        'manufacturer': d.get('manufacturer'),
                        'part_number': d.get('partNumber'),
                        'nameplate_w': d.get('nameplate'),
                        'firmware_version': d.get('firmwareVersion') or d.get('firmware'),
                        'communication_type': d.get('communicationType'),
                        'connected_to': d.get('connectedTo'),
                        'connected_optimizers': d.get('connectedOptimizers'),
                        'active': 1 if d.get('active') else 0,
                        'created_at': _parse_iso_naive(d.get('createdAt')),
                        'synced_at': synced_at,
                    })
                dev_df = pd.DataFrame(dev_rows)
                with SQL_ENGINE.begin() as conn:
                    conn.execute(
                        db.text(f"DELETE FROM {SQL_TABLE['Devices']} WHERE site_id = :sid"),
                        {'sid': site_id}
                    )
                    dev_df.to_sql(name=SQL_TABLE['Devices'], con=conn, index=False, if_exists='append')
                setMessage(f"Synced {len(dev_df)} device(s) for site {site_id} into {SQL_TABLE['Devices']} ...")
        else:
            setMessage(f"Skipping /devices sync for site {site_id} (runs weekly on Fridays; {existing_dev_cnt} device(s) already stored).")


def sync_15min_energy_and_power(initial_lookback_days=30):
    """Fetch 15-minute energy (kWh) and power (kW) for completed past days and insert into 15-min tables."""
    setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
    setMessage('Getting 15-minute solar energy and power data ...')

    table_15m = SQL_TABLE['15Min']
    sde_15m = f"{SDE_PATH}{SDE_TABLE['15Min']}"
    end_date = TZ.localize(datetime.datetime.now().replace(minute=0, hour=0, second=0, microsecond=0))
    download_ts = TZL.localize(datetime.datetime.now()).astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S')
    dfs = []

    for service in SOLAR_SITES:
        site_id = service['id']
        join_id = '138348-7330' if site_id == 3599679 else '104865-50308'

        max_df = pd.read_sql(
            f"SELECT MAX(end_date) AS max_end FROM {table_15m} WHERE service_location = {site_id}",
            con=SQL_ENGINE,
        )
        max_end = max_df.loc[0, 'max_end'] if len(max_df) > 0 else None
        if pd.notna(max_end):
            start_date = TZ.localize(pd.Timestamp(max_end).to_pydatetime().replace(minute=0, hour=0, second=0, microsecond=0))
        else:
            start_date = end_date - datetime.timedelta(days=initial_lookback_days)

        if start_date >= end_date:
            setMessage(f'15-minute data for site {site_id} is already up to date through {end_date.strftime("%Y-%m-%d")}.')
            continue

        setMessage(f'Fetching 15-min energy & power for site {site_id} from {start_date.strftime("%Y-%m-%d")} to {end_date.strftime("%Y-%m-%d")} ...')

        energy_map = {}
        power_map = {}
        chunk_start = start_date
        max_delta = datetime.timedelta(days=7)

        while chunk_start < end_date:
            chunk_end = min(chunk_start + max_delta, end_date)
            e_res = solaredge_get(
                site_id,
                '/energy',
                params={'from': chunk_start.isoformat(), 'to': chunk_end.isoformat(), 'resolution': 'QUARTER_HOUR'},
            )
            for item in e_res.get('values', []):
                ts = pd.Timestamp(item['timestamp'])
                if ts.tzinfo is not None:
                    ts = ts.tz_localize(None)
                val = item.get('value')
                energy_map[ts] = float(val) / 1000.0 if val is not None else None

            p_res = solaredge_get(
                site_id,
                '/power',
                params={'from': chunk_start.isoformat(), 'to': chunk_end.isoformat()},
            )
            for item in p_res.get('values', []):
                ts = pd.Timestamp(item['timestamp'])
                if ts.tzinfo is not None:
                    ts = ts.tz_localize(None)
                val = item.get('value')
                power_map[ts] = float(val) / 1000.0 if val is not None else None

            chunk_start = chunk_end

        # Filter out any intervals >= today 00:00 or already present in DB
        cutoff_naive = end_date.replace(tzinfo=None)
        existing_df = pd.read_sql(
            f"SELECT start_date FROM {table_15m} WHERE service_location = {site_id} AND start_date >= '{start_date.strftime('%Y-%m-%d 00:00:00')}'",
            con=SQL_ENGINE,
        )
        existing_set = set(pd.to_datetime(existing_df['start_date'])) if len(existing_df) > 0 else set()

        all_timestamps = sorted(set(energy_map.keys()) | set(power_map.keys()))
        rows = []
        for ts in all_timestamps:
            if ts >= cutoff_naive or ts in existing_set:
                continue
            rows.append({
                'service_location': site_id,
                'start_date': ts,
                'end_date': ts + pd.Timedelta(minutes=15),
                'kwh': energy_map.get(ts),
                'kw': power_map.get(ts),
                'download_date': download_ts,
                'utility_data_join_id': join_id,
            })

        if rows:
            site_df = pd.DataFrame(rows)
            dfs.append(site_df)
            setMessage(f'Prepared {len(site_df)} new 15-min records for site {site_id}.')

    if dfs:
        df_all = pd.concat(dfs, ignore_index=True)
        df_all.sort_values(by=['service_location', 'start_date'], inplace=True)
        setMessage(f'Inserting {len(df_all)} 15-min records into {table_15m} ...')

        df_export = df_all.copy()
        df_export['start_date'] = df_export['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
        df_export['end_date'] = df_export['end_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
        df_export.to_sql(name=table_15m, con=SQL_ENGINE, index=False, if_exists='append', chunksize=500)
        setMessage(f'Successfully inserted {len(df_all)} records into {table_15m} ...')

        insert_into_arcgis_table(df_all, sde_15m)
        setMessage(f'Successfully inserted {len(df_all)} records into {sde_15m} ...')
    else:
        setMessage(f'No new 15-min records to insert into {table_15m} ...')


def process_service_data():
    start = time.time()
    
    global TIMEFRAME
    
    try:
        check_dependent_directories()
        configure_logger()

        for tf in TIMEFRAMES:
            TIMEFRAME = tf
            dataframes = []
            setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
            setMessage(f'Getting {TIMEFRAME.lower()} solar data ...')
            dataframes = compile_reading_data(SOLAR_SITES, TIMEFRAME)
            setMessage('')

            # export dataframe
            if len(dataframes) > 0:
                df_concat = pd.concat(dataframes, ignore_index=True)
                df_concat.sort_values(by=['service_location', 'start_date'], inplace=True)

                setMessage(f'Inserting {len(df_concat)} {TIMEFRAME} records into {SQL_TABLE[TIMEFRAME]} ... ')

                df_export = df_concat.copy()
                df_export['start_date'] = df_export['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                df_export['end_date'] = df_export['end_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                df_export.to_sql(name=SQL_TABLE[TIMEFRAME], con=SQL_ENGINE, index=False, if_exists='append')

                setMessage(f'Successfully inserted records into {SQL_TABLE[TIMEFRAME]} ... ')
                setMessage('')

                insert_into_arcgis_table(df_concat, f'{SDE_PATH}{SDE_TABLE[TIMEFRAME]}')

                setMessage(f'Successfully inserted records into {SDE_PATH}{SDE_TABLE[TIMEFRAME]} ... ')
                setMessage('')

                if EXPORT_TO_CSV:
                    df_export.to_csv(os.path.join(WS, 'csv', f'solar_utility-usage-{NOW.timestamp()}-{TIMEFRAME.lower()}.csv'), date_format='%Y-%m-%d %H:%M:%S', index=False)
            else:
                setMessage(f'No new records to insert into {SQL_TABLE[TIMEFRAME]} ... ')
                setMessage('')

        # Tier A additions: 15-min energy/power, site metadata, device inventory, and comms watchdog
        sync_site_metadata_and_devices()
        sync_15min_energy_and_power()
    except Exception as e:
        error = traceback.format_exc()
        setMessage('------ ERROR BELOW ------')
        setMessage(error)

    time_to_run = str(time.time() - start)
    setMessage('Time to run in seconds: ' + time_to_run)

# -------------------------------------

if __name__ == '__main__':
    process_service_data()
    



