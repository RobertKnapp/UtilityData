import sys
import os
import requests
import pandas as pd
import sqlalchemy as db
import datetime
from email.message import EmailMessage
from smtplib import SMTP

# Add the utility directory to path
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])
import utility.config as config
import utility.alerting as alerting

engine = db.create_engine(config.SQL_CONNECTION)

def has_data(uid):
    if not uid:
        return False
    
    tables = [
        config.SQL_TABLE['PUD']['Hourly'],
        config.SQL_TABLE['PUD']['Daily'],
        config.SQL_TABLE['PUD']['Monthly']
    ]
    
    for table in tables:
        try:
            query = f"SELECT TOP 1 utility_data_join_id FROM {table} WHERE utility_data_join_id = '{uid}'"
            df = pd.read_sql(query, con=engine)
            if not df.empty:
                return True
        except Exception:
            pass
    return False

def clean_address_to_facility(address):
    if not address or pd.isna(address):
        return None
    cleaned = str(address).upper()
    cleaned = cleaned.split('-')[0].strip()
    for city in ['SEQUIM WA', 'SEQUIM, WA', 'PORT ANGELES WA', 'PORT ANGELES, WA', 'BLYN WA', 'BLYN, WA', 'PORT TOWNSEND WA', 'PORT TOWNSEND, WA']:
        cleaned = cleaned.replace(city, '').strip()
    return cleaned.title() if cleaned else None


def get_auth_token(baseurl, user, password):
    url = f'{baseurl}/oauth/auth/v2'
    params = {'userId': user, 'password': password}
    response = requests.post(url, params)
    if response.ok:
        return response.json().get('authorizationToken')
    return None

def fetch_live_meters(baseurl, user, token):
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/json, text/plain, */*',
        'X-Nisc-Smarthub-Username': user,
        'Content-Type': 'application/json'
    }
    
    url_user_data = f'{baseurl}/secured/user-data?userId={user}'
    resp_user_data = requests.get(url_user_data, headers=headers)
    accounts_summary = resp_user_data.json() if resp_user_data.ok else []
    
    url_user = f'{baseurl}/secured/user/{user}'
    resp_user = requests.get(url_user, headers=headers)
    service_data = resp_user.json() if resp_user.ok else {}
    
    live_meters = []
    
    for service in service_data.get('serviceLocations', []):
        account_number = str(service['accountNumber'])
        service_location = str(service['serviceLocation'])
        
        # Check industry in accounts_summary
        account = next((a for a in accounts_summary if str(a['account']) == account_number), None)
        if account:
            customer_name = account.get('customerName', '')
            is_autopay = account.get('isAutoPay', False)
            
            industry = account.get('serviceLocationToIndustries', {}).get(service_location)
            if industry and 'ELECTRIC' in str(industry).upper():
                address_dict = account.get('serviceLocationIdToServiceLocationSummary', {}).get(service_location, {}).get('address', {})
                address = f"{address_dict.get('addr1', '')} {address_dict.get('city', '')} {address_dict.get('state', '')}".strip()
                
                # Extract description from address
                meter_desc = ''
                if '-' in address:
                    parts = address.split('-', 1)
                    if parts[1].strip():
                        meter_desc = parts[1].strip().title()
                
                # Get rate schedules, services, and last bill date
                summary = account.get('serviceLocationIdToServiceLocationSummary', {}).get(service_location, {})
                rate_schedules = ", ".join(summary.get('activeRateSchedules', []))
                
                industries = account.get('serviceLocationToIndustries', {}).get(service_location, [])
                services = ", ".join(industries) if industries else ""
                
                last_bill_ms = summary.get('lastBillPresReadDtTm')
                last_bill_date = None
                if last_bill_ms:
                    last_bill_date = datetime.datetime.fromtimestamp(last_bill_ms / 1000.0)
                
                # Try to get meter number from the summary
                meter_number = ''
                meter_keys = list(summary.get('meterNumbersToExternalMeterBaseIds', {}).keys())
                meter_keys_clean = [m for m in meter_keys if len(str(m).replace(' ','')) > 0]
                if meter_keys_clean:
                    meter_number = str(meter_keys_clean[0])
                
                live_meters.append({
                    'utility_data_join_id': f"{account_number}-{service_location}",
                    'smarthub_login': user,
                    'account_number': account_number,
                    'meter_number': meter_number,
                    'service_address': address,
                    'customer_name': customer_name,
                    'rate_schedules': rate_schedules,
                    'services': services,
                    'is_autopay': is_autopay,
                    'last_bill_date': last_bill_date
                })
    return live_meters

def send_alert_email(new_meters, retired_meters, auto_activated, stale_meters=None, updated_meters=None):
    if not new_meters and not retired_meters and not auto_activated and not stale_meters and not updated_meters:
        return
        
    subject = 'UTILITY BILLING SCRIPT: Meter Management Sync Alert'
    from_email = config.EMAIL['user']
    to_email = [config.EMAIL['user']]
    
    body = "<h3>Meter Management Sync Results</h3>"
    
    if new_meters:
        body += "<h4>New Meters Detected:</h4>"
        body += pd.DataFrame(new_meters).to_html()
        
    if retired_meters:
        body += "<h4>Retired Meters Detected (Status changed to Retired/Inactive):</h4>"
        body += pd.DataFrame(retired_meters).to_html()
        
    if auto_activated:
        body += "<h4>Accounts Auto-Activated (Data detected in ETL):</h4>"
        body += pd.DataFrame(auto_activated).to_html()
        
    if stale_meters:
        body += "<h4>Stale Meters Warning (> 14 days with no data):</h4>"
        body += pd.DataFrame(stale_meters).to_html()
        
    if updated_meters:
        body += "<h4>Updated Accounts (Metadata Changed):</h4>"
        body += pd.DataFrame(updated_meters).to_html()

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = from_email
    msg['To'] = to_email
    msg.set_content(body, subtype='html')

    try:
        s = SMTP(config.EMAIL['portal'], config.EMAIL['port'])
        s.starttls()
        s.login(config.EMAIL['user'], config.EMAIL['password'])
        s.send_message(msg)
        s.quit()
        print("Alert email sent.")
    except Exception as e:
        print(f"Failed to send email: {e}")

def run_sync():
    print("Starting Meter Sync...")
    
    with engine.connect() as conn:
        df_db = pd.read_sql("SELECT utility_data_join_id, smarthub_login, status, is_seasonal, meter_number, rate_schedules, is_autopay FROM meter_management_metadata", con=conn)
    
    db_meters = set(df_db['utility_data_join_id'].tolist())
    all_live_meters = []
    
    for baseurl, logins in config.LOGINS.items():
        for login in logins:
            user = login['user']
            password = login['password']
            print(f"Fetching data for {user} at {baseurl}...")
            
            token = get_auth_token(baseurl, user, password)
            if token:
                alerting.handle_login_result(user, success=True)
                live_meters = fetch_live_meters(baseurl, user, token)
                all_live_meters.extend(live_meters)
            else:
                alerting.handle_login_result(user, success=False)
                print(f"Failed to authenticate {user}")
                
    live_meter_ids = set([m['utility_data_join_id'] for m in all_live_meters])
    new_meters = [m for m in all_live_meters if m['utility_data_join_id'] not in db_meters]
    
    retired_meter_ids = db_meters - live_meter_ids
    df_retired = df_db[(df_db['utility_data_join_id'].isin(retired_meter_ids)) & (df_db['status'] != 'Retired/Inactive')]
    retired_updates = df_retired.to_dict('records')
    
    # Find existing meters that have changed
    updated_meters = []
    db_dict = df_db.set_index('utility_data_join_id').to_dict('index')
    
    with engine.connect() as conn:
        for m in all_live_meters:
            uid = m['utility_data_join_id']
            if uid in db_dict:
                db_row = db_dict[uid]
                updates = []
                # Only compare if db has a value
                if db_row.get('meter_number') is not None and str(m['meter_number']) != str(db_row.get('meter_number')):
                    updates.append(f"Meter: {db_row.get('meter_number')} -> {m['meter_number']}")
                if db_row.get('rate_schedules') is not None and str(m['rate_schedules']) != str(db_row.get('rate_schedules')):
                    updates.append(f"Rates: {db_row.get('rate_schedules')} -> {m['rate_schedules']}")
                if db_row.get('is_autopay') is not None and bool(m['is_autopay']) != bool(db_row.get('is_autopay')):
                    updates.append(f"AutoPay: {db_row.get('is_autopay')} -> {m['is_autopay']}")
                    
                if updates:
                    update_sql = "UPDATE meter_management_metadata SET meter_number = :m, rate_schedules = :r, is_autopay = :a WHERE utility_data_join_id = :uid"
                    conn.execute(db.text(update_sql), {'m': m['meter_number'], 'r': m['rate_schedules'], 'a': m['is_autopay'], 'uid': uid})
                    
                    event_sql = "INSERT INTO meter_event_history (utility_data_join_id, event_date, event_type, description, source) VALUES (:uid, GETDATE(), 'METADATA_UPDATE', :desc, 'Automated ETL')"
                    conn.execute(db.text(event_sql), {'uid': uid, 'desc': " | ".join(updates)})
                    
                    updated_meters.append({'utility_data_join_id': uid, 'updates': " | ".join(updates)})
                    
        for m in new_meters:
            # Determine initial status based on data presence
            initial_status = 'Active' if has_data(m['utility_data_join_id']) else 'Pending'
            m['status'] = initial_status  # Used for the email report
            
            insert_sql = """
                INSERT INTO meter_management_metadata (
                    utility_data_join_id, smarthub_login, meter_description, account_number, meter_number, 
                    service_address, customer_name, rate_schedules, services, is_autopay, last_bill_date, status, facility_name, is_seasonal
                )
                VALUES (
                    :uid, :login, :desc, :acct, :meter, :addr, 
                    :cn, :rs, :srv, :ap, :lbd, :status, :fname, :seasonal
                )
            """
            
            extracted = 'New Active Meter' if initial_status == 'Active' else 'Pending New Meter'
            if '-' in m['service_address']:
                extracted_part = m['service_address'].split('-', 1)[1].strip().title()
                if extracted_part:
                    extracted = f"{m['smarthub_login'].split('@')[0]} - {extracted_part}"
                    
            conn.execute(db.text(insert_sql), {
                "uid": m['utility_data_join_id'],
                "login": m['smarthub_login'],
                "desc": extracted,
                "acct": m['account_number'],
                "meter": m['meter_number'],
                "addr": m['service_address'],
                "cn": m['customer_name'],
                "rs": m['rate_schedules'],
                "srv": m['services'],
                "ap": m['is_autopay'],
                "lbd": m['last_bill_date'],
                "status": initial_status,
                "fname": clean_address_to_facility(m['service_address']),
                "seasonal": 'FALSE'
            })
            
        for r in retired_updates:
            update_sql = "UPDATE meter_management_metadata SET status = 'Retired/Inactive' WHERE utility_data_join_id = :uid"
            conn.execute(db.text(update_sql), {"uid": r['utility_data_join_id']})
            
        # Check existing Pending accounts to see if data has arrived
        df_pending = df_db[df_db['status'].str.contains('Pending', na=False)]
        auto_activated = []
        for _, row in df_pending.iterrows():
            uid = row['utility_data_join_id']
            if has_data(uid):
                update_sql = "UPDATE meter_management_metadata SET status = 'Active' WHERE utility_data_join_id = :uid"
                conn.execute(db.text(update_sql), {"uid": uid})
                auto_activated.append({'utility_data_join_id': uid, 'smarthub_login': row['smarthub_login']})
            
        conn.commit()
        
        auto_activated_ids = set([m['utility_data_join_id'] for m in auto_activated])
        
        # Check for stale meters (Active but > 14 days without data)
        query_max_dates = """
            SELECT utility_data_join_id, MAX(end_date) as last_data_date
            FROM pud_utility_usage_daily
            GROUP BY utility_data_join_id
            UNION ALL
            SELECT utility_data_join_id, MAX(end_date) as last_data_date
            FROM pud_utility_usage_hourly
            GROUP BY utility_data_join_id
        """
        try:
            df_dates = pd.read_sql(query_max_dates, con=conn)
            df_max = df_dates.groupby('utility_data_join_id')['last_data_date'].max().reset_index()
            df_max['last_data_date'] = pd.to_datetime(df_max['last_data_date'])
            
            cutoff = datetime.datetime.now() - datetime.timedelta(days=14)
            stale_uids = df_max[df_max['last_data_date'] < cutoff]['utility_data_join_id'].tolist()
            
            # Find which of these are currently Active and NOT seasonal
            df_active = df_db[(df_db['status'] == 'Active') & (df_db['is_seasonal'] != 'TRUE')]
            stale_meters = df_active[df_active['utility_data_join_id'].isin(stale_uids)]
            stale_meters = stale_meters.merge(df_max, on='utility_data_join_id', how='left')
            stale_meters_list = stale_meters[['utility_data_join_id', 'smarthub_login', 'last_data_date']].to_dict('records')
        except Exception as e:
            print(f"Failed to check for stale meters: {e}")
            stale_meters_list = []
            
        send_alert_email(new_meters, retired_updates, auto_activated, stale_meters=stale_meters_list, updated_meters=updated_meters)
        
    print("Meter Sync Complete.")

    last_sync_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'utility', 'last_sync.txt')
    with open(last_sync_path, 'w') as f:
        f.write(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))

if __name__ == "__main__":
    run_sync()
