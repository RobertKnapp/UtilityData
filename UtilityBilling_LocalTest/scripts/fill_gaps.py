import os
import sys
import pandas as pd
import sqlalchemy as db
import datetime
from copy import deepcopy

# Add the current directory to sys.path so we can import utility
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])

import utility.config as config
import utility.pud_electric as ELECTRIC

def get_user_credentials(user):
    for baseurl, logins in config.LOGINS.items():
        for login in logins:
            if login['user'] == user:
                return baseurl, login['password']
    return None, None

def get_existing_dates(table_name, uid, engine):
    query = f"SELECT start_date FROM {table_name} WHERE utility_data_join_id = '{uid}'"
    return set(pd.read_sql(query, con=engine)['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S'))

def main():
    engine = db.create_engine(config.SQL_CONNECTION)
    ELECTRIC.SQL_ENGINE = engine
    
    print("Loading gap data...")
    # Load gaps
    try:
        df_h = pd.read_csv('scratch/raw_gaps_hourly.csv')
        df_h['timeframe'] = 'Hourly'
        df_h['gap_duration_val'] = df_h['gap_duration']
    except FileNotFoundError:
        df_h = pd.DataFrame()
        
    try:
        df_d = pd.read_csv('scratch/raw_gaps_daily.csv')
        df_d['timeframe'] = 'Daily'
        df_d['gap_duration_val'] = df_d['gap_duration'] * 24 * 60 # Convert days/hours to minutes to unify sorting
    except FileNotFoundError:
        df_d = pd.DataFrame()
        
    df_gaps = pd.concat([df_h, df_d], ignore_index=True)
    if df_gaps.empty:
        print("No gaps to process.")
        return
        
    # Exclude 151938-7330
    df_gaps = df_gaps[df_gaps['utility_data_join_id'] != '151938-7330']
    
    # Sort by duration descending
    df_gaps = df_gaps.sort_values(by='gap_duration_val', ascending=False)
    
    print(f"Total gaps to process (excluding 151938-7330): {len(df_gaps)}")
    
    # Get user mappings
    query_meta = "SELECT utility_data_join_id, smarthub_login FROM meter_management_metadata"
    df_meta = pd.read_sql(query_meta, con=engine)
    meta_dict = dict(zip(df_meta['utility_data_join_id'], df_meta['smarthub_login']))
    
    # Group gaps by user
    df_gaps['user'] = df_gaps['utility_data_join_id'].map(meta_dict)
    
    total_inserted = 0
    
    users = df_gaps['user'].unique()
    for user in users:
        if pd.isna(user):
            continue
            
        baseurl, password = get_user_credentials(user)
        if not baseurl:
            print(f"Could not find credentials for {user}")
            continue
            
        ELECTRIC.BASEURL = baseurl
        ELECTRIC.HEADERS['X-Nisc-Smarthub-Username'] = user
        
        print(f"\nAuthenticating {user}...")
        auth = ELECTRIC.get_auth_token(user, password)
        if not auth:
            print(f"Failed to authenticate {user}")
            continue
            
        user_gaps = df_gaps[df_gaps['user'] == user]
        
        for _, gap in user_gaps.iterrows():
            uid = gap['utility_data_join_id']
            timeframe = gap['timeframe']
            ELECTRIC.TIMEFRAME = timeframe
            
            # The gap specifies gap_start and gap_end. 
            # These are the timestamps of the records we ALREADY have.
            # We want to pull data strictly between these two.
            # Adding a small buffer (1 hour for hourly, 1 day for daily) ensures we don't just pull the boundary
            gap_start = pd.to_datetime(gap['gap_start'])
            gap_end = pd.to_datetime(gap['gap_end'])
            
            # Ensure it has timezone info
            if gap_start.tzinfo is None:
                gap_start = ELECTRIC.TZ.localize(gap_start)
            if gap_end.tzinfo is None:
                gap_end = ELECTRIC.TZ.localize(gap_end)
                
            acct, loc = uid.split('-')
            service = {'accountNumber': acct, 'serviceLocation': loc}
            
            print(f"[{timeframe}] Fetching gap for {uid} from {gap_start.strftime('%Y-%m-%d %H:%M')} to {gap_end.strftime('%Y-%m-%d %H:%M')}")
            
            # Refresh token if needed
            if datetime.datetime.now() >= ELECTRIC.AUTH_TOKEN_EXPIRATION:
                if not ELECTRIC.refresh_auth_token(ELECTRIC.AUTH_TOKEN):
                    print("Token refresh failed. Re-authenticating...")
                    auth = ELECTRIC.get_auth_token(user, password)
            
            df_data = pd.DataFrame()
            try:
                if timeframe == 'Hourly':
                    df_data = ELECTRIC.get_hourly_reading_data(service, gap_start, gap_end, user)
                else:
                    df_data = ELECTRIC.get_net_meter_reading_data(service, gap_start, gap_end, user)
            except Exception as e:
                print(f"Error fetching data: {e}")
                
            if df_data is not None and not df_data.empty:
                # Filter out existing records
                table = config.SQL_TABLE['PUD'][timeframe]
                existing_dates = get_existing_dates(table, uid, engine)
                
                df_data['start_date_str'] = df_data['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                df_new = df_data[~df_data['start_date_str'].isin(existing_dates)].copy()
                
                if not df_new.empty:
                    df_insert = df_new.drop(columns=['start_date_str'])
                    df_insert['start_date'] = df_insert['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                    df_insert['end_date'] = df_insert['end_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                    
                    df_insert.to_sql(name=table, con=engine, index=False, if_exists='append')
                    print(f"  -> Inserted {len(df_insert)} new rows!")
                    total_inserted += len(df_insert)
                else:
                    print("  -> API returned data, but all records already exist in DB.")
            else:
                print("  -> API returned no data for this period.")
                
    print(f"\nGap filling complete. Recovered {total_inserted} total records.")

if __name__ == '__main__':
    main()
