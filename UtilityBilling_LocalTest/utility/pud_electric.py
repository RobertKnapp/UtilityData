import requests
import math
import sys

# Import our new alerting module
import utility.alerting as alerting
import time
import datetime
import pytz

import os
import zipfile
from io import BytesIO
from copy import deepcopy

import bs4 as bs
import pandas as pd
import sqlalchemy as db


from email.message import EmailMessage
from smtplib import SMTP

import traceback
import logging
from logging.handlers import TimedRotatingFileHandler

import utility.config as config

# GLOBAL VARIABLES FROM CONFIG
WS = config.WS
LOGINS = config.LOGINS
SQL_CONNECTION = config.SQL_CONNECTION
SQL_TABLE = config.SQL_TABLE['PUD']
SDE = config.SDE
SDE_PATH = config.SDE_PATH
SDE_TABLE = config.SDE_TABLE['PUD']
SDE_FC = config.SDE_FC
EMAIL = config.EMAIL
PORTAL = config.PORTAL

URLS = ['https://clallampud.smarthub.coop/services', 'https://jeffpud.smarthub.coop/services']
BASEURL = 'https://clallampud.smarthub.coop/services'
AUTH_TOKEN = ''
AUTH_TOKEN_EXPIRATION = None
HEADERS = {
    'Authorization': '',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Encoding': 'gzip, deflate, br, zstd',
    'Access-Control-Allow-Origin': '*',
    'X-Nisc-Smarthub-Username': ''
}

TIMEFRAMES = ['Monthly', 'Daily', 'Hourly']
TIMEFRAME = None

SQL_ENGINE = db.create_engine(SQL_CONNECTION)

EXPORT_TO_CSV = False

TZ = pytz.timezone(config.TZ_Target)
TZL = pytz.timezone(config.TZ_Local)
NOW = TZL.localize(datetime.datetime.now()).astimezone(TZ)

PUD_LOGGER = None



EXISTING_SERVICE_IDS = []

# -------------------------------------

def get_auth_token(user, password):
    url = f'{BASEURL}/oauth/auth/v2'
    params = {
        'userId': user,
        'password': password
    }
    response = requests.post(url, params)

    auth = {}
    if response.ok:
        auth = response.json()
        global AUTH_TOKEN
        global AUTH_TOKEN_EXPIRATION
        global HEADERS

        AUTH_TOKEN = auth['authorizationToken']
        AUTH_TOKEN_EXPIRATION = datetime.datetime.fromtimestamp(auth['expiration'])
        HEADERS['Authorization'] = f'Bearer {AUTH_TOKEN}'

    return auth

def refresh_auth_token(token):
    url = f'{BASEURL}/oauth/auth/v2/refresh'
    params = {
        'token': token
    }
    response = requests.post(url, params)

    refresh = {}
    if response.ok:
        refresh = response.json()
        global AUTH_TOKEN
        global AUTH_TOKEN_EXPIRATION
        global HEADERS

        AUTH_TOKEN = refresh['authorizationToken']
        AUTH_TOKEN_EXPIRATION = datetime.datetime.fromtimestamp(refresh['expiration'])
        HEADERS['Authorization'] = f'Bearer {AUTH_TOKEN}'

    return refresh

def get_service_locations(user, accounts_summary):
    url = f'{BASEURL}/secured/user/{user}'
    headers = deepcopy(HEADERS)
    headers['Content-Type'] = 'application/json'
    response = requests.get(url, headers=headers)
    
    global EXISTING_SERVICE_IDS

    service_locations = []
    new_service_locations = []
    
    if response.ok:
        service_data = response.json()
        for service in service_data.get('serviceLocations', []):
            account_number = str(service['accountNumber'])
            service_location = str(service['serviceLocation'])
            
            account = next((a for a in accounts_summary if str(a['account']) == account_number), None)
            if account:
                service_industries = account.get('serviceLocationToIndustries', {})
                industry = service_industries.get(service_location)
                
                # Logic: Filter for Electric and then handle existing/new records
                if industry and 'ELECTRIC' in str(industry).upper():
                    if str(service_location) in EXISTING_SERVICE_IDS:
                        service_locations.append(service)
                    else:
                        geography = get_service_location_geography(user, service, accounts_summary)
                        if geography:
                            new_service_locations.append(geography)
                            service_locations.append(service)
                            EXISTING_SERVICE_IDS.append(str(service_location))
    
    if len(new_service_locations) > 0:
        sendEmail(new_service_locations)

    return service_locations
    
def get_service_location_geography(user, service, accounts_summary):
    record = None
    account_number = str(service['accountNumber'])
    service_location = str(service['serviceLocation'])
     
    account = next((a for a in accounts_summary if str(a['account']) == account_number), None)
    if account:
        service_location_summaries = account.get('serviceLocationIdToServiceLocationSummary', {})           
        if service_location in service_location_summaries.keys():           
            service_location_summary = service_location_summaries[service_location]                
            service_address = service_location_summary['address']
            record = {}         
            record['customer'] = account['customer']
            record['customer_name'] = account['customerName']
            record['pud_user_id'] = user
            record['account_number'] = account_number
            record['service_location'] = service_location
            
            meter_keys = list(service_location_summary.get('meterNumbersToExternalMeterBaseIds', {}).keys())
            meter = [m for m in meter_keys if len(str(m).replace(' ','')) > 0]
            record['meter_number'] = int(meter[0]) if len(meter) > 0 else None
            record['service_status_2'] = service_location_summary.get('serviceStatus', '').title()
            record['service_description'] = service_address["addr1"]
            record['address'] = service_address["addr1"]
            record['city'] = service_address["city"]
            record['state'] = service_address["state"]
            record['zip'] = service_address["zip"]
            record['service_map_location'] = service_location_summary.get('location')
            record['utility_data_join_id'] = f'{account_number}-{service_location}'
            record['meter_has_data'] = 0
            
            # MOCK GEOCODING
            record['geocode_address'] = 'MOCK ADDRESS'
            record['geocode_address_type'] = 'MOCK'
            record['geocode_address_score'] = 100
            record['longitude'] = 0.0
            record['latitude'] = 0.0
                
            insert_into_arcgis_feature_class(record, SDE_FC)
    
    return record            

def sendEmail(records):
    subject = 'UTILITY BILLING SCRIPT: New location(s) detected and added to the system.'
    from_email = EMAIL['user']
    to_email = [EMAIL['user']]

    df = pd.DataFrame.from_dict(records)
    df_html = df.to_html()
    body = f'''
        <div>This e-mail is to inform you that one or more new electric utility service locations have been detected and added to the system.  The service locations added are below:</div>
        <br>
        <div>{df_html}</div>
        '''

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = from_email
    msg['To'] = to_email
    msg.set_content(body, subtype='html')

    s = SMTP(EMAIL['portal'], EMAIL['port'])
    s.starttls()
    s.login(EMAIL['user'], EMAIL['password'])
    s.send_message(msg)
    s.quit()

def send_test_email():
    subject = '[LOCAL TEST] UTILITY BILLING SCRIPT: Weekly Email System Test'
    from_email = EMAIL['user']
    to_email = [EMAIL['user'], 'rknapp@jamestowntribe.org', 'robert.jskt@gmail.com']
    
    body = '''
    This is an automated weekly test message. 
    It confirms that the Utility Billing Python script can successfully connect to the server and send email notifications.
    '''

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = from_email
    msg['To'] = to_email
    msg.set_content(body)

    s = SMTP(EMAIL['portal'], EMAIL['port'])
    s.starttls()
    s.login(EMAIL['user'], EMAIL['password'])
    s.send_message(msg)
    s.quit()

def insert_into_arcgis_feature_class(record, fc):
    # Bypass arcpy and use pandas to insert into local SQL Server table for testing
    if 'SHAPE@XY' in record:
        del record['SHAPE@XY'] # Remove spatial object property not supported in standard SQL
        
    df = pd.DataFrame([record])
    df.to_sql(name=fc, con=SQL_ENGINE, index=False, if_exists='append')

def get_accounts_summary(user):
    url = f'{BASEURL}/secured/user-data?userId={user}'
    headers = deepcopy(HEADERS)
    headers['Content-Type'] = 'application/json'
    response = requests.get(url, headers=headers)

    accounts_summary = []
    if response.ok:
        accounts_summary = response.json()
    
    return accounts_summary

def get_current_service_location_ids():
    query = """
        SELECT 
            CAST(service_location AS int) AS service
        FROM UTILITIES_SERVICE_LOCATIONS_WKID_3857
        WHERE service_location IS NOT NULL
        ORDER BY service_location ASC
    """
    df = pd.read_sql(query, con=SQL_ENGINE)
    return [str(int(d)) for d in df['service'].tolist()]
    
def convert_reading_datetime(ts):
    dt = datetime.datetime.fromtimestamp(ts, TZ)
    if TIMEFRAME == 'Monthly':
        dt = dt.replace(minute=0, hour=0, second=0, microsecond=0)
    return dt

def extract_reading(node, measure):
    duration = int(node.find('duration').getText())
    start_timestamp = int(node.find('start').getText())
    end_timestamp = start_timestamp + duration
    cost = float(node.find('cost').getText()) if node.find('cost') else None
    energy = int(node.find('value').getText())

    extract = {
        'start_date': convert_reading_datetime(start_timestamp),
        'end_date': convert_reading_datetime(end_timestamp),
        'kwh': None,
        'kw': None,
        'cost': cost
    }
    extract[measure] = energy / 1000
    return extract

def merge_readings(kwh, kw):
    dts_kwh = [d['start_date'] for d in kwh]
    merge = kwh[:]
    for k in kw:
        idx = get_index(dts_kwh, k['start_date'])
        if idx is not None:
            merge[idx]['kw'] = k['kw']
        else:
            merge.append(k)
    return merge

def get_index(L, obj):
    try:
        return L.index(obj)
    except ValueError:
        return None

def get_service_location_file(service, start_date, user, end_date=None):
    account_number = service['accountNumber']
    service_location = service['serviceLocation']
    start_date_ms = int(start_date.timestamp()) * 1000
    if end_date is None:
        yesterday = TZL.localize(datetime.datetime.now() - datetime.timedelta(days=1)).astimezone(TZ)
        end_date_ms = int(yesterday.replace(hour=23, minute=59, second=59, microsecond=0).timestamp()) * 1000 - 1
    else:
        end_date_ms = int(end_date.timestamp()) * 1000 - 1

    params = {
        'account': account_number,
        'serviceLocation': service_location,
        'timeFrame': TIMEFRAME,
        'startDate': start_date_ms,
        'endDate': end_date_ms,
        'serviceDesc': f'{account_number}!{service_location}',
        'industry': 'Electric',
        'userId': user
    }
    url = f'{BASEURL}/secured/greenButtonDownload'
    response = requests.get(url, params=params, headers=HEADERS)

    xml_file = None
    if response.ok and len(response.text) > 100:
        s = datetime.datetime.fromtimestamp(start_date_ms / 1000, TZ).strftime("%Y%m%dT%H%M%S")
        e = datetime.datetime.fromtimestamp(end_date_ms / 1000, TZ).strftime("%Y%m%dT%H%M%S")
        file_name = f'data_{account_number}_{service_location}_{s}_{e}_{TIMEFRAME.lower()}'
        zip_file = os.path.join(WS, 'downloads', f'{file_name}.zip')
        
        with open(zip_file, mode='wb') as file:
            file.write(response.content)
            z = zipfile.ZipFile(BytesIO(response.content))
            for x in z.namelist():
                if x.endswith('.xml'):
                    target_dir = os.path.join(WS, 'downloads')
                    z.extract(x, target_dir)
                    xml_file = os.path.join(target_dir, f'{file_name}.xml')
                    extracted_file = os.path.join(target_dir, x)
                    if os.path.exists(xml_file):
                        os.remove(xml_file)
                    os.rename(extracted_file, xml_file)
        if os.path.exists(zip_file):
            os.remove(zip_file)
    return xml_file

def get_reading_data(service, xml_file, user):
    with open(xml_file, 'r') as f:
        xml = f.read()
    soup = bs.BeautifulSoup(xml, "xml")

    readings = soup.find_all('interval')

    kwh_nodes = [node.parent.find_all('IntervalReading') for node in readings if int(node.find('uom').getText()) == 72]
    kw_nodes = [node.parent.find_all('IntervalReading') for node in readings if int(node.find('uom').getText()) == 38]

    kwh = [extract_reading(node, 'kwh') for readings in kwh_nodes for node in readings]
    kw = [extract_reading(node, 'kw') for readings in kw_nodes for node in readings]

    kwh = [reading for reading in kwh if not check_invalid_reading(service, reading, user)]
    kw = [reading for reading in kw if not check_invalid_reading(service, reading, user)]

    merge_data = merge_readings(kwh, kw)

    df = pd.DataFrame()
    if len(merge_data) > 0:
        df = pd.DataFrame(merge_data)
        df.sort_values(by='start_date', inplace=True)

        df['user_id'] = user
        df['account_number'] = service['accountNumber']
        df['service_location'] = service['serviceLocation']
        df['utility_data_join_id'] = f"{service['accountNumber']}-{service['serviceLocation']}"
        df['download_date'] = TZL.localize(datetime.datetime.now()).astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S')
        df = df[['user_id', 'account_number', 'service_location', 'start_date', 'end_date', 'kwh', 'kw', 'cost', 'download_date','utility_data_join_id']]

    return df

def get_net_meter_reading_data(service, start_date, end_date, user):
    account_number = service['accountNumber']
    service_location = service['serviceLocation']
    start_date_ms = int(start_date.timestamp()) * 1000
    end_date_ms = int(end_date.timestamp()) * 1000 - 1

    poll_url = f"{BASEURL}/secured/utility-usage/poll"
    payload = {
        "timeFrame": TIMEFRAME.upper(),
        "userId": user,
        "screen": "NET_METER_ANALYSIS",
        "includeDemand": False,
        "serviceLocationNumber": str(service_location),
        "accountNumber": str(account_number),
        "industries": ["ELECTRIC"],
        "startDateTime": start_date_ms,
        "endDateTime": end_date_ms,
        "selectedIndustry": "ELECTRIC"
    }

    headers = deepcopy(HEADERS)
    headers['Content-Type'] = 'application/json'

    import time
    for i in range(10):
        res = requests.post(poll_url, headers=headers, json=payload)
        if res.ok:
            data = res.json()
            if data.get('status') != 'PENDING':
                return parse_net_meter_data(data, service, user)
            time.sleep(2)
        else:
            break
            
    return pd.DataFrame()

def parse_net_meter_data(data, service, user):
    df_list = []
    data_obj = data.get('data', {})
    electric = data_obj.get('ELECTRIC', [])
    if not electric:
        return pd.DataFrame()
        
    series_list = electric[0].get('series', [])
    net_series = None
    for s in series_list:
        if s.get('isNet') == True:
            net_series = s
            break
            
    if not net_series:
        return pd.DataFrame()
        
    for pt in net_series.get('data', []):
        x = pt.get('x')
        y = pt.get('y')
        
        start_ts = int(x / 1000)
        if TIMEFRAME == 'Daily':
            duration = 86400
        else:
            # Monthly... roughly 30 days but calculate exact
            dt = datetime.datetime.fromtimestamp(start_ts, TZ)
            import calendar
            days_in_month = calendar.monthrange(dt.year, dt.month)[1]
            duration = days_in_month * 86400
            
        end_ts = start_ts + duration
        
        extract = {
            'start_date': convert_reading_datetime(start_ts),
            'end_date': convert_reading_datetime(end_ts),
            'kwh': float(y) if y is not None else 0.0,
            'kw': None,
            'cost': None
        }
        
        if not check_invalid_reading(service, extract, user):
            df_list.append(extract)
            
    if len(df_list) > 0:
        df = pd.DataFrame(df_list)
        df.sort_values(by='start_date', inplace=True)
        df['user_id'] = user
        df['account_number'] = service['accountNumber']
        df['service_location'] = service['serviceLocation']
        df['utility_data_join_id'] = f"{service['accountNumber']}-{service['serviceLocation']}"
        df['download_date'] = TZL.localize(datetime.datetime.now()).astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S')
        df = df[['user_id', 'account_number', 'service_location', 'start_date', 'end_date', 'kwh', 'kw', 'cost', 'download_date','utility_data_join_id']]
        return df
        
    return pd.DataFrame()

def get_hourly_reading_data(service, start_date, end_date, user):
    account_number = str(service['accountNumber'])
    service_location = str(service['serviceLocation'])
    
    start_date_ms = int(start_date.timestamp()) * 1000
    end_date_ms = int(end_date.timestamp()) * 1000
    
    # Determine the correct screen to hit based on whether this is a Net Meter
    screen = "USAGE_EXPLORER"
    try:
        query = f"SELECT rate_schedules FROM meter_management_metadata WHERE utility_data_join_id = '{account_number}-{service_location}'"
        df = pd.read_sql(query, con=SQL_ENGINE)
        if len(df) > 0 and pd.notna(df.iloc[0]['rate_schedules']):
            rates = str(df.iloc[0]['rate_schedules']).upper()
            if 'NMTR' in rates or 'NMTG' in rates:
                screen = "NET_METER_ANALYSIS"
    except:
        pass
    
    payload = {
        "timeFrame": "HOURLY",
        "userId": user,
        "screen": screen,
        "includeDemand": False,
        "serviceLocationNumber": service_location,
        "accountNumber": account_number,
        "industries": ["ELECTRIC"],
        "startDateTime": start_date_ms, 
        "endDateTime": end_date_ms,
        "selectedIndustry": "ELECTRIC"
    }
    
    headers = deepcopy(HEADERS)
    headers['Content-Type'] = 'application/json'
    
    url = f"{BASEURL}/secured/utility-usage/poll"
    
    for _ in range(30):
        response = requests.post(url, json=payload, headers=headers)
        if response.ok:
            data = response.json()
            if data.get('status') == 'COMPLETE':
                return parse_hourly_json(data, service, user)
        time.sleep(2)
        
    return pd.DataFrame()

def parse_hourly_json(data, service, user):
    try:
        series_list = data['data']['ELECTRIC'][0]['series']
    except (KeyError, IndexError):
        return pd.DataFrame()
        
    records = {}
    for series in series_list:
        name = series.get('name', '')
        if 'Consumption' in name:
            measure = 'consumption_kwh'
        elif 'Generation' in name:
            measure = 'generation_kwh'
        elif 'Net' in name:
            measure = 'net_kwh'
        else:
            continue
            
        for pt in series.get('data', []):
            x = pt['x']
            y = pt['y']
            
            if x not in records:
                start_dt = datetime.datetime.fromtimestamp(x / 1000, TZ)
                end_dt = start_dt + datetime.timedelta(hours=1)
                records[x] = {
                    'user_id': user,
                    'account_number': service['accountNumber'],
                    'service_location': service['serviceLocation'],
                    'start_date': start_dt,
                    'end_date': end_dt,
                    'consumption_kwh': 0.0,
                    'generation_kwh': 0.0,
                    'net_kwh': 0.0,
                    'download_date': TZL.localize(datetime.datetime.now()).astimezone(TZ).strftime('%Y-%m-%d %H:%M:%S'),
                    'utility_data_join_id': f"{service['accountNumber']}-{service['serviceLocation']}"
                }
            records[x][measure] = float(y)
            
    df = pd.DataFrame(list(records.values()))
    if len(df) > 0:
        df.sort_values(by='start_date', inplace=True)
        # Check against existing invalid logic
        valid_records = []
        for i, row in df.iterrows():
            if not check_invalid_reading(service, row, user):
                valid_records.append(row)
        df = pd.DataFrame(valid_records)
    return df

def compile_reading_data(service_locations, user):
    dfs = []
    for service in service_locations:
        if datetime.datetime.now() >= AUTH_TOKEN_EXPIRATION:
            refresh = refresh_auth_token(AUTH_TOKEN)
            if not refresh:
                return None

        start_date, end_date = get_next_end_date(service, user)
        if end_date and NOW > end_date:
            df = pd.DataFrame()
            if TIMEFRAME == 'Hourly':
                df = get_hourly_reading_data(service, start_date, end_date, user)
                if len(df) > 0:
                    dfs.append(df)
                    setMessage('')
                    setMessage('------------------------------ Valid record(s) to be inserted ---------------------------------')
                    setMessage(df.to_string(index=False))
            else:
                df = pd.DataFrame()
                
                # Prioritize XML bill parsing for Monthly and Daily to preserve cost and exact dates
                if TIMEFRAME in ['Monthly', 'Daily']:
                    xml_file = get_service_location_file(service, start_date, user)
                    if xml_file:
                        df = get_reading_data(service, xml_file, user)
                        if len(df) > 0:
                            dfs.append(df)
                            setMessage('')
                            setMessage('------------------------------ Valid record(s) to be inserted ---------------------------------')
                            setMessage(df.to_string(index=False))

                        os.remove(xml_file)
                
                # Fallback to JSON API if XML fails, or if it is missing
                if len(df) == 0:
                    df = get_net_meter_reading_data(service, start_date, end_date, user)
                    
                    if len(df) > 0:
                        dfs.append(df)
                        setMessage('')
                        setMessage('------------------------------ Valid record(s) to be inserted ---------------------------------')
                        setMessage(df.to_string(index=False))

    return dfs

def get_next_end_date(service, user):
    account_number = service['accountNumber']
    service_location = service['serviceLocation']
    query = f"""
        SELECT TOP 1 
            * FROM {SQL_TABLE[TIMEFRAME]} 
        WHERE 
            user_id = '{user}' AND 
            account_number = {account_number} AND 
            service_location = {service_location} 
        ORDER BY end_date DESC
    """
    df = pd.read_sql(query, con=SQL_ENGINE)

    start_date = None
    end_date = None
    if len(df) > 0:
        start_date = TZ.localize(df.loc[0]['end_date'].replace(minute=0, hour=0, second=0, microsecond=0))

        day_in_secs = 60 * 60 * 24
        
        max_allowed_ts = int(NOW.replace(minute=0, hour=0, second=0, microsecond=0).timestamp()) - 1
        
        if int(start_date.timestamp()) > max_allowed_ts:
            return [start_date, NOW + datetime.timedelta(days=1)]

        if TIMEFRAME in ['Daily', 'Hourly']:
            duration = day_in_secs * 30
        else:
            duration = day_in_secs * start_date.daysinmonth

        dt = int(start_date.timestamp() + duration - 1)
        
        if dt > max_allowed_ts:
            dt = max_allowed_ts
            
        end_date = datetime.datetime.fromtimestamp(dt, TZ)
    else:
        # Fallback for new meters with no existing records
        import datetime as dt_mod
        import calendar
        start_date = TZ.localize((dt_mod.datetime.now() - dt_mod.timedelta(days=90)).replace(minute=0, hour=0, second=0, microsecond=0))
        day_in_secs = 60 * 60 * 24
        duration = day_in_secs if TIMEFRAME == 'Daily' else day_in_secs * calendar.monthrange(start_date.year, start_date.month)[1]
        dt = int(start_date.timestamp() + duration - 1)
        end_date = dt_mod.datetime.fromtimestamp(dt, TZ)

    return [start_date, end_date]

def check_invalid_reading(service, reading, user):
    account_number = service['accountNumber']
    service_location = service['serviceLocation']
    if TIMEFRAME == 'Hourly':
        start_date = reading['start_date'].strftime('%Y-%m-%d %H:%M:%S')
        end_date = reading['end_date'].strftime('%Y-%m-%d %H:%M:%S')
    else:
        start_date = reading['start_date'].strftime('%Y-%m-%d 00:00:00')
        end_date = reading['end_date'].strftime('%Y-%m-%d 00:00:00')
    delta = reading['end_date'] - reading['start_date']

    query = f"""
        SELECT * FROM {SQL_TABLE[TIMEFRAME]} 
        WHERE 
            user_id = '{user}' AND 
            account_number = {account_number} AND 
            service_location = {service_location} AND
            start_date = '{start_date}' AND
            end_date = '{end_date}'
        ORDER BY end_date DESC
    """

    df = pd.read_sql(query, con=SQL_ENGINE)

    is_not_full_duration = delta.total_seconds() < 3600
    is_today = reading['start_date'].date() == datetime.datetime.today().date() or reading['end_date'].date() == datetime.datetime.today().date()
    record_not_valid = len(df) > 0 or is_not_full_duration or is_today
    
    if record_not_valid:
        setMessage('')
        setMessage('******************************* Invalid record, will be skipped *******************************')
        if is_today:
            setMessage('REASON: Record is current day ...')
        if is_not_full_duration:
            setMessage(f'REASON: Record duration {int(delta.total_seconds())} seconds is incomplete ...')
        if len(df) > 0:
            setMessage('REASON: Record already exists in database ...')

    return record_not_valid
    
def insert_into_arcgis_table(df, table):
    # Bypass arcpy and use pandas to insert into local SQL Server table for testing
    df.to_sql(name=table.split('.')[-1], con=SQL_ENGINE, index=False, if_exists='append')

def update_service_location_summary_data():
    today = datetime.datetime.now()
    end_date_month = (today - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    end_date_year = (today - datetime.timedelta(days=365)).strftime("%Y-%m-%d")

    query = f"""
        UPDATE A
        SET A.start_date = B.start_date,
            A.end_date = B.end_date,
            A.total_kwh_year = C.total_kwh_year,
            A.start_date_year = C.start_date_year,
            A.end_date_year = C.end_date_year,
            A.count_year = C.count_year,
            A.total_kwh_month = D.total_kwh_month,
            A.end_date_month = D.end_date_month
        FROM UTILITIES_SERVICE_LOCATIONS_WKID_3857 A
        INNER JOIN (SELECT 
                utility_data_join_id, MIN(start_date) AS start_date, MAX(end_date) AS end_date
            FROM pud_utility_usage_monthly
            WHERE utility_data_join_id IS NOT NULL
            GROUP BY utility_data_join_id) B 
        ON A.utility_data_join_id = B.utility_data_join_id
        LEFT JOIN (SELECT 
                utility_data_join_id, SUM(kwh) AS total_kwh_year, COUNT(kwh) as count_year, MIN(end_date) as start_date_year, MAX(end_date) as end_date_year
            FROM pud_utility_usage_monthly
            WHERE utility_data_join_id IS NOT NULL AND end_date >= '{end_date_year}'
            GROUP BY utility_data_join_id) C
        ON A.utility_data_join_id = C.utility_data_join_id
        LEFT JOIN (SELECT
            utility_data_join_id, kwh AS total_kwh_month, end_date AS end_date_month
            FROM pud_utility_usage_monthly
            WHERE utility_data_join_id IS NOT NULL AND end_date >= '{end_date_month}') D
        ON A.utility_data_join_id = D.utility_data_join_id
    """

    with SQL_ENGINE.connect() as connection:
        connection.execute(db.text(query))

def check_dependent_directories():
    downloads_dir = os.path.join(WS, 'downloads')
    if not os.path.exists(downloads_dir):
        os.mkdir(downloads_dir)

    base_logs_dir = os.path.join(WS, 'logs')
    if not os.path.exists(base_logs_dir):
        os.mkdir(base_logs_dir)
    logs_dir = os.path.join(base_logs_dir, 'pud')
    if not os.path.exists(logs_dir):
        os.mkdir(logs_dir)

def configure_logger():
    global PUD_LOGGER
    logfile = os.path.join(WS, 'logs', 'pud', f'{NOW.strftime("%Y_%m_%d")}.log')
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    handler = TimedRotatingFileHandler(logfile, when="midnight", interval=1, encoding='utf8')
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(formatter)
    PUD_LOGGER = logging.getLogger('PUD_LOGGER')
    PUD_LOGGER.setLevel(logging.DEBUG)
    PUD_LOGGER.addHandler(handler)

def setMessage(message):
    if PUD_LOGGER is not None:
        PUD_LOGGER.debug(message)
    print(message)

def process_service_data():
    start = time.time()
    
    global TIMEFRAME
    global EXISTING_SERVICE_IDS
    global BASEURL
    
    try:
        check_dependent_directories()
        configure_logger()
        
        EXISTING_SERVICE_IDS = get_current_service_location_ids()
        total_records_inserted = 0

        for url in URLS:
            BASEURL = url
            for tf in TIMEFRAMES:
                TIMEFRAME = tf
                dataframes = []

                for login in LOGINS[url]:
                    user = login['user']
                    password = login['password']

                    HEADERS['X-Nisc-Smarthub-Username'] = user
                    auth = get_auth_token(user, password)
                    
                    # Alerting logic
                    if auth:
                        alerting.handle_login_result(user, success=True)
                        setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
                        setMessage(f'Getting {TIMEFRAME.lower()} data for {user} account ...')

                        accounts_summary = get_accounts_summary(user)
                        service_locations = get_service_locations(user, accounts_summary)

                        dfs = compile_reading_data(service_locations, user)
                        if dfs is None:
                            break
                        else:
                            dataframes.extend(dfs)
                    else:
                        alerting.handle_login_result(user, success=False)
                        
                    setMessage('')
                    setMessage('')

                if len(dataframes) > 0:
                    df_concat = pd.concat(dataframes, ignore_index=True)
                    df_concat.sort_values(by=['account_number', 'service_location', 'start_date'], inplace=True)

                    setMessage(f'Inserting {len(df_concat)} {TIMEFRAME} records into {SQL_TABLE[TIMEFRAME]} ... ')

                    df_export = df_concat.copy()
                    df_export['start_date'] = df_export['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                    df_export['end_date'] = df_export['end_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                    df_export.to_sql(name=SQL_TABLE[TIMEFRAME], con=SQL_ENGINE, index=False, if_exists='append')

                    setMessage(f'Successfully inserted records into {SQL_TABLE[TIMEFRAME]} ... ')
                    setMessage('')

                    insert_into_arcgis_table(df_export, f'{SDE_PATH}{SDE_TABLE[TIMEFRAME]}')

                    setMessage(f'Successfully inserted records into {SDE_PATH}{SDE_TABLE[TIMEFRAME]} ... ')
                    setMessage('')
                    
                    total_records_inserted += len(df_concat)

                    if EXPORT_TO_CSV:
                        csv_path = os.path.join(WS, 'csv', f'utility-usage-{NOW.timestamp()}-{TIMEFRAME.lower()}.csv')
                        df_export.to_csv(csv_path, date_format='%Y-%m-%d %H:%M:%S', index=False)
                else:
                    setMessage(f'No new records to insert into {SQL_TABLE[TIMEFRAME]} ... ')
                    setMessage('')

            setMessage('Aggregating utility billing data per service meter location  ... ')
            update_service_location_summary_data()
            setMessage('Successfully updated aggregate utility billing data ... ')

            # Weekly Test Block
            if datetime.datetime.today().weekday() == 4: 
                setMessage('Sending automated weekly test email ...')
                send_test_email()

        # Global Alerting logic
        alerting.handle_global_result(total_records_inserted)

    except Exception:
        error = traceback.format_exc()
        setMessage('------ ERROR BELOW ------')
        setMessage(error)

    time_to_run = str(time.time() - start)
    setMessage('Time to run in seconds: ' + time_to_run)

if __name__ == '__main__':
    process_service_data()
