import os
import sys
import time
import datetime
import pandas as pd

# Add the current directory to sys.path so we can import utility
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])

import utility.config as config
import utility.pud_electric as ELECTRIC

def main():
    ELECTRIC.check_dependent_directories()
    ELECTRIC.configure_logger()
    
    ELECTRIC.TIMEFRAME = 'Hourly'
    ELECTRIC.EXISTING_SERVICE_IDS = ELECTRIC.get_current_service_location_ids()
    
    TZ = ELECTRIC.TZ
    NOW = ELECTRIC.NOW
    
    # 24 months ago from today (approx 730 days)
    target_backfill_start = TZ.localize((datetime.datetime.now() - datetime.timedelta(days=730)).replace(minute=0, hour=0, second=0, microsecond=0))
    
    for url in ELECTRIC.URLS:
        ELECTRIC.BASEURL = url
        for login in ELECTRIC.LOGINS[url]:
            user = login['user']
            password = login['password']

            ELECTRIC.HEADERS['X-Nisc-Smarthub-Username'] = user
            auth = ELECTRIC.get_auth_token(user, password)
            if not auth:
                continue

            ELECTRIC.setMessage('^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^')
            ELECTRIC.setMessage(f'Getting HOURLY backfill data for {user} account ...')

            accounts_summary = ELECTRIC.get_accounts_summary(user)
            service_locations = ELECTRIC.get_service_locations(user, accounts_summary)

            for service in service_locations:
                account_number = str(service['accountNumber'])
                service_location = str(service['serviceLocation'])
                
                # Check the database for the earliest record of this meter
                query = f"""
                    SELECT MIN(start_date) as earliest_date FROM {ELECTRIC.SQL_TABLE['Hourly']} 
                    WHERE user_id = '{user}' AND account_number = {account_number} AND service_location = {service_location}
                """
                try:
                    df_min = pd.read_sql(query, con=ELECTRIC.SQL_ENGINE)
                    earliest = df_min.iloc[0,0]
                except Exception as e:
                    earliest = None
                    
                if pd.isna(earliest):
                    # For a meter with no data, we start from today and go backwards
                    current_end = NOW.replace(minute=0, hour=0, second=0, microsecond=0)
                else:
                    current_end = pd.to_datetime(earliest)
                    if current_end.tzinfo is None:
                        current_end = TZ.localize(current_end)

                # Iterate backwards in 30-day chunks
                while current_end > target_backfill_start:
                    current_start = current_end - datetime.timedelta(days=30)
                    if current_start < target_backfill_start:
                        current_start = target_backfill_start

                    ELECTRIC.setMessage(f'Backfilling {account_number}-{service_location} from {current_start.strftime("%Y-%m-%d")} to {current_end.strftime("%Y-%m-%d")}')
                    
                    # Refresh token if necessary
                    if datetime.datetime.now() >= ELECTRIC.AUTH_TOKEN_EXPIRATION:
                        refresh = ELECTRIC.refresh_auth_token(ELECTRIC.AUTH_TOKEN)
                        if not refresh:
                            ELECTRIC.setMessage("Failed to refresh token")
                            break
                            
                    df = ELECTRIC.get_hourly_reading_data(service, current_start, current_end, user)
                    
                    if df is not None and len(df) > 0:
                        df_export = df.copy()
                        df_export['start_date'] = df_export['start_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                        df_export['end_date'] = df_export['end_date'].dt.strftime('%Y-%m-%d %H:%M:%S')
                        
                        ELECTRIC.setMessage(f'Inserting {len(df_export)} records into {ELECTRIC.SQL_TABLE["Hourly"]} ...')
                        df_export.to_sql(name=ELECTRIC.SQL_TABLE['Hourly'], con=ELECTRIC.SQL_ENGINE, index=False, if_exists='append')
                        
                        try:
                            ELECTRIC.insert_into_arcgis_table(df, f"{ELECTRIC.SDE_PATH}{ELECTRIC.SDE_TABLE['Hourly']}")
                            ELECTRIC.setMessage(f"Inserted into ArcGis Table {ELECTRIC.SDE_TABLE['Hourly']} via pandas fallback")
                        except Exception as e:
                            ELECTRIC.setMessage(f"SDE insert bypass failed: {e}")
                            
                    else:
                        ELECTRIC.setMessage(f"No records found for {account_number}-{service_location} in this period. Reached end of historical data.")
                        # If SmartHub deletes data after 24 months or no data is available, break out for this account
                        break
                        
                    # Shift the end date to the start date for the next iteration backwards
                    current_end = current_start

            ELECTRIC.setMessage('')

if __name__ == '__main__':
    main()
