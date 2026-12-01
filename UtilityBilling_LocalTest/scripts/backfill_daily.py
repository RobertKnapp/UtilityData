import os
import sys
import datetime
import pandas as pd
import sqlalchemy as db
import traceback

# Add the utility directory to path
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])
import utility.config as config
import utility.pud_electric as pud_electric

engine = db.create_engine(config.SQL_CONNECTION)

def initialize_tracking_table():
    sql = """
    IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='meter_backfill_tracking' and xtype='U')
    CREATE TABLE meter_backfill_tracking (
        utility_data_join_id VARCHAR(50) PRIMARY KEY,
        target_start_date DATETIME,
        current_progress_date DATETIME,
        goal_date DATETIME,
        status VARCHAR(20)
    )
    """
    with engine.begin() as conn:
        conn.execute(db.text(sql))

def discover_pending_backfills():
    # Find all active meters
    with engine.connect() as conn:
        df_active = pd.read_sql("SELECT utility_data_join_id, smarthub_login FROM meter_management_metadata WHERE status = 'Active'", con=conn)
        df_tracking = pd.read_sql("SELECT utility_data_join_id FROM meter_backfill_tracking", con=conn)
    
    active_ids = set(df_active['utility_data_join_id'])
    tracked_ids = set(df_tracking['utility_data_join_id'])
    
    new_ids = active_ids - tracked_ids
    if not new_ids:
        print("No new active meters to add to tracking.")
        return
        
    print(f"Discovered {len(new_ids)} meters not yet in tracking table.")
    
    now = datetime.datetime.now()
    two_years_ago = (now - datetime.timedelta(days=365*2)).replace(hour=0, minute=0, second=0, microsecond=0)
    
    inserts = []
    # Find the earliest date currently in the database for all new meters in bulk
    try:
        if new_ids:
            # Build list of strings for IN clause
            uid_list_str = "','".join(new_ids)
            query = f"SELECT utility_data_join_id, MIN(start_date) as min_date FROM pud_utility_usage_daily WHERE utility_data_join_id IN ('{uid_list_str}') GROUP BY utility_data_join_id"
            with engine.connect() as conn:
                df_min = pd.read_sql(query, con=conn)
            min_dates_dict = df_min.set_index('utility_data_join_id')['min_date'].to_dict()
    except Exception as e:
        print(f"Error querying min dates in bulk: {e}")
        min_dates_dict = {}

    for uid in new_ids:
        try:
            min_date = min_dates_dict.get(uid)
            if pd.isna(min_date) or min_date is None:
                min_date = now
            if isinstance(min_date, str):
                min_date = pd.to_datetime(min_date)
            
            # Remove timezone if it exists to compare with naive datetime
            if getattr(min_date, 'tzinfo', None) is not None:
                min_date = min_date.replace(tzinfo=None)
                
            if min_date <= two_years_ago:
                # Already have 2 years of data
                status = 'COMPLETED'
            else:
                status = 'IN_PROGRESS'
                
            inserts.append({
                'utility_data_join_id': uid,
                'target_start_date': two_years_ago,
                'current_progress_date': two_years_ago,
                'goal_date': min_date,
                'status': status
            })
        except Exception as e:
            print(f"Error inspecting {uid}: {e}")
            
    if inserts:
        pd.DataFrame(inserts).to_sql('meter_backfill_tracking', con=engine, if_exists='append', index=False)
        print(f"Added {len(inserts)} meters to tracking table.")

def run_backfill(batch_size=10):
    with engine.connect() as conn:
        df_pending = pd.read_sql("SELECT * FROM meter_backfill_tracking WHERE status = 'IN_PROGRESS' ORDER BY current_progress_date ASC", con=conn)
    
    if df_pending.empty:
        print("All meters are fully backfilled!")
        return
        
    df_pending = df_pending.head(batch_size)
    print(f"Processing {len(df_pending)} meters in this batch...")
    
    # Pre-load credentials map
    user_cred = {}
    for baseurl, logins in config.LOGINS.items():
        for l in logins:
            user_cred[l['user']] = (l['password'], baseurl)
            
    # Load metadata to get account details
    with engine.connect() as conn:
        df_meta = pd.read_sql("SELECT utility_data_join_id, smarthub_login, account_number FROM meter_management_metadata", con=conn)
    meta_dict = df_meta.set_index('utility_data_join_id').to_dict('index')
    
    pud_electric.TIMEFRAME = 'Daily'
    
    for _, row in df_pending.iterrows():
        uid = row['utility_data_join_id']
        current = row['current_progress_date']
        goal = row['goal_date']
        
        if current >= goal:
            print(f"[{uid}] Reached goal date! Marking COMPLETED.")
            with engine.connect() as conn:
                conn.execute(db.text("UPDATE meter_backfill_tracking SET status = 'COMPLETED' WHERE utility_data_join_id = :uid"), {"uid": uid})
                conn.commit()
            continue
            
        print(f"[{uid}] Fetching 30 days starting from {current.strftime('%Y-%m-%d')} (Goal: {goal.strftime('%Y-%m-%d')})")
        
        meta = meta_dict.get(uid)
        if not meta:
            print(f"[{uid}] Metadata not found, marking ERROR.")
            with engine.connect() as conn:
                conn.execute(db.text("UPDATE meter_backfill_tracking SET status = 'ERROR_NO_META' WHERE utility_data_join_id = :uid"), {"uid": uid})
                conn.commit()
            continue
            
        user = meta['smarthub_login']
        if user not in user_cred:
            print(f"[{uid}] Credentials not found for user {user}, marking ERROR.")
            with engine.connect() as conn:
                conn.execute(db.text("UPDATE meter_backfill_tracking SET status = 'ERROR_NO_CREDS' WHERE utility_data_join_id = :uid"), {"uid": uid})
                conn.commit()
            continue
            
        password, baseurl = user_cred[user]
        pud_electric.BASEURL = baseurl
        
        # Authenticate
        token = pud_electric.get_auth_token(user, password)
        if not token:
            print(f"[{uid}] Authentication failed, marking ERROR.")
            with engine.connect() as conn:
                conn.execute(db.text("UPDATE meter_backfill_tracking SET status = 'ERROR_AUTH' WHERE utility_data_join_id = :uid"), {"uid": uid})
                conn.commit()
            continue
            
        pud_electric.AUTH_TOKEN = token
        pud_electric.HEADERS['X-Nisc-Smarthub-Username'] = user
        pud_electric.HEADERS['Authorization'] = f'Bearer {token}'
        
        service_loc = uid.split('-')[1] if '-' in uid else str(meta['account_number']) # fallback though uid should be acc-loc
        service = {
            'accountNumber': meta['account_number'],
            'serviceLocation': service_loc
        }
        
        # Localize times for pud_electric
        tz_current = pud_electric.TZ.localize(current)
        
        # Calculate end_date (max 30 days or goal)
        end_date = tz_current + datetime.timedelta(days=30)
        tz_goal = pud_electric.TZ.localize(goal) if pd.notna(goal) else tz_current + datetime.timedelta(days=365)
        if end_date > tz_goal:
            end_date = tz_goal
            
        dfs = []
        try:
            # 1. Try XML
            xml_file = pud_electric.get_service_location_file(service, tz_current, user, end_date=end_date)
            if xml_file:
                df = pud_electric.get_reading_data(service, xml_file, user)
                if df is not None and len(df) > 0:
                    dfs.append(df)
                if os.path.exists(xml_file):
                    os.remove(xml_file)
            else:
                # 2. Try JSON
                df = pud_electric.get_net_meter_reading_data(service, tz_current, end_date, user)
                if df is not None and len(df) > 0:
                    dfs.append(df)
                    
            if dfs:
                df_concat = pd.concat(dfs, ignore_index=True)
                
                # Check what is already in DB
                with engine.connect() as conn:
                    db_df = pd.read_sql(f"SELECT start_date FROM pud_utility_usage_daily WHERE utility_data_join_id = '{uid}'", con=conn)
                
                db_dates = set(pd.to_datetime(db_df['start_date']))
                new_rows = [r for idx, r in df_concat.iterrows() if r['start_date'] not in db_dates]
                
                if new_rows:
                    insert_df = pd.DataFrame(new_rows)
                    insert_df.to_sql('pud_utility_usage_daily', con=engine, if_exists='append', index=False)
                    print(f"[{uid}] Inserted {len(insert_df)} new daily records.")
                else:
                    print(f"[{uid}] Found {len(df_concat)} records but all were duplicates.")
            else:
                print(f"[{uid}] No data returned for this window.")
                
        except Exception as e:
            print(f"[{uid}] Error fetching data: {e}")
            traceback.print_exc()
            
        # Advance the cursor
        next_progress = current + datetime.timedelta(days=30)
        with engine.connect() as conn:
            conn.execute(db.text("UPDATE meter_backfill_tracking SET current_progress_date = :nxt WHERE utility_data_join_id = :uid"), {"nxt": next_progress, "uid": uid})
            conn.commit()

if __name__ == "__main__":
    print("Starting Backfill Process...")
    initialize_tracking_table()
    discover_pending_backfills()
    run_backfill(batch_size=20)
    print("Backfill Process Completed.")
