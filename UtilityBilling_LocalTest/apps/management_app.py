import streamlit as st
import pandas as pd
import sqlalchemy as db
import sys
import os

# Add the directory to sys.path so we can import utility.config
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])
import utility.config as config
import datetime

st.set_page_config(page_title="Meter Management", page_icon="⚙️", layout="wide")

@st.cache_resource
def get_sql_engine():
    return db.create_engine(config.SQL_CONNECTION)

engine = get_sql_engine()

def load_data():
    query = "SELECT utility_data_join_id, smarthub_login, meter_description, facility_name, account_number, meter_number, service_address, customer_name, rate_schedules, services, is_autopay, last_bill_date, status, notes, is_seasonal FROM meter_management_metadata"
    df = pd.read_sql(query, con=engine)
    return df

def load_events():
    query = "SELECT event_id, utility_data_join_id, event_date, event_type, description, source, created_at FROM meter_event_history ORDER BY event_date DESC"
    df = pd.read_sql(query, con=engine)
    return df

st.title("⚙️ Meter Management Dashboard")
st.markdown("View and update your meter metadata, friendly names, and status.")

try:
    df = load_data()
except Exception as e:
    st.error(f"Error connecting to database: {e}")
    st.stop()

sync_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'utility', 'last_sync.txt')
if os.path.exists(sync_file):
    with open(sync_file, 'r') as f:
        last_sync = f.read().strip()
    st.info(f"**Last API Sync:** {last_sync}")
else:
    st.info("**Last API Sync:** Never")

tab1, tab2, tab3 = st.tabs(["Meter Directory", "Event History & Logs", "Data Completeness Timeline"])

with tab1:
    st.markdown("### Account Summary")
    active_df = df[df['status'] != 'Retired/Inactive']
    summary_df = active_df.groupby('smarthub_login').size().reset_index(name='Active Accounts')
    total_active = len(active_df)

    col1, col2 = st.columns([1, 2])
    with col1:
        st.metric("Total Active Accounts", total_active)
    with col2:
        st.dataframe(summary_df, hide_index=True, use_container_width=True)

    st.markdown("### Meter Directory")

    # Set utility_data_join_id as index for better comparison
    df.set_index('utility_data_join_id', inplace=True, drop=False)

    # Render data editor
    edited_df = st.data_editor(
        df,
        use_container_width=True,
        num_rows="fixed",
        disabled=["utility_data_join_id", "smarthub_login", "account_number", "meter_number", "service_address", "customer_name", "rate_schedules", "services", "is_autopay", "last_bill_date"],
        column_config={
            'utility_data_join_id': st.column_config.TextColumn("System ID"),
            'smarthub_login': st.column_config.TextColumn("SmartHub Login"),
            'meter_description': st.column_config.TextColumn("Meter Description", width="medium"),
            'facility_name': st.column_config.TextColumn("Facility Name", width="medium", required=True),
            'customer_name': st.column_config.TextColumn("Customer Name", width="medium"),
            'account_number': st.column_config.TextColumn("Account #"),
            'meter_number': st.column_config.TextColumn("Meter Base"),
            'service_address': st.column_config.TextColumn("Service Address", width="medium"),
            'rate_schedules': st.column_config.TextColumn("Rate"),
            'services': st.column_config.TextColumn("Type"),
            'is_autopay': st.column_config.CheckboxColumn("AutoPay"),
            'is_seasonal': st.column_config.TextColumn("Seasonal"),
            'last_bill_date': st.column_config.DatetimeColumn("Last Bill", format="YYYY-MM-DD")
        }
    )

    if st.button("Save Changes"):
        try:
            # Fill NA for reliable string comparison
            orig = df.fillna('')
            new = edited_df.fillna('')
            
            changes = []
            for idx in new.index:
                r1 = orig.loc[idx]
                r2 = new.loc[idx]
                if r1['meter_description'] != r2['meter_description'] or r1['facility_name'] != r2['facility_name'] or r1['status'] != r2['status'] or r1['notes'] != r2['notes'] or r1.get('is_seasonal') != r2.get('is_seasonal'):
                    changes.append(edited_df.loc[idx])
            
            if changes:
                with engine.connect() as conn:
                    for row in changes:
                        update_sql = """
                            UPDATE meter_management_metadata 
                            SET meter_description = :desc, facility_name = :fname, status = :status, notes = :notes, is_seasonal = :seasonal
                            WHERE utility_data_join_id = :uid
                        """
                        conn.execute(db.text(update_sql), {
                            "desc": None if pd.isna(row['meter_description']) else row['meter_description'],
                            "fname": None if pd.isna(row['facility_name']) else row['facility_name'],
                            "status": None if pd.isna(row['status']) else row['status'],
                            "notes": None if pd.isna(row['notes']) else row['notes'],
                            "seasonal": None if pd.isna(row.get('is_seasonal')) else row.get('is_seasonal'),
                            "uid": row['utility_data_join_id']
                        })
                    conn.commit()
                st.success(f"Successfully updated {len(changes)} records.")
                st.rerun()
            else:
                st.info("No changes to save.")
        except Exception as e:
            st.error(f"Error saving changes: {e}")

with tab2:
    st.markdown("### 📝 Event History & Logs")
    st.markdown("Keep a running log of meter changes, building usage changes, or data gaps.")
    
    try:
        events_df = load_events()
        
        col_form, col_log = st.columns([1, 2])
        
        with col_form:
            with st.form("new_event_form"):
                st.subheader("Log a New Event")
                
                # Combine join id and description for friendly dropdown
                df['dropdown_label'] = df['utility_data_join_id'] + " - " + df['service_address']
                account_map = dict(zip(df['dropdown_label'], df['utility_data_join_id']))
                selected_label = st.selectbox("Select Account", options=df['dropdown_label'].tolist())
                
                event_date = st.date_input("Event Date", value=datetime.date.today())
                event_type = st.selectbox("Event Type", ["DATA_GAP", "OCCUPANCY_CHANGE", "METER_SWAP", "RATE_CHANGE", "NOTE", "OTHER"])
                description = st.text_area("Description / Reason", placeholder="E.g. Building converted from warehouse to office space, expect higher HVAC load.")
                
                submitted = st.form_submit_button("Log Event")
                
                if submitted:
                    selected_uid = account_map[selected_label]
                    with engine.connect() as conn:
                        event_sql = """
                            INSERT INTO meter_event_history (utility_data_join_id, event_date, event_type, description, source) 
                            VALUES (:uid, :edate, :etype, :desc, 'Manual Entry')
                        """
                        conn.execute(db.text(event_sql), {
                            "uid": selected_uid,
                            "edate": event_date.strftime('%Y-%m-%d %H:%M:%S'),
                            "etype": event_type,
                            "desc": description
                        })
                        conn.commit()
                    st.success("Event logged successfully!")
                    st.rerun()
                    
        with col_log:
            st.subheader("Historical Event Log")
            if events_df.empty:
                st.info("No events logged yet.")
            else:
                st.dataframe(events_df, hide_index=True, use_container_width=True)
                
    except Exception as e:
        st.error(f"Error loading event history: {e}")


with tab3:
    st.markdown("### 📊 Data Completeness Gantt Chart")
    st.markdown("This timeline shows the full range of data availability (Monthly, Daily, Hourly) for every meter in the database.")
    
    @st.cache_data(ttl=3600)
    def load_timeline_data():
        queries = {
            'Monthly': "SELECT 'Monthly' as frequency, utility_data_join_id, MIN(start_date) as min_date, MAX(start_date) as max_date FROM pud_utility_usage_monthly GROUP BY utility_data_join_id",
            'Daily': "SELECT 'Daily' as frequency, utility_data_join_id, MIN(start_date) as min_date, MAX(start_date) as max_date FROM pud_utility_usage_daily GROUP BY utility_data_join_id",
            'Hourly': "SELECT 'Hourly' as frequency, utility_data_join_id, MIN(start_date) as min_date, MAX(start_date) as max_date FROM pud_utility_usage_hourly GROUP BY utility_data_join_id"
        }
        dfs = []
        for freq, q in queries.items():
            try:
                # Need to use engine explicitly inside function
                with engine.connect() as conn:
                    d = pd.read_sql(q, con=conn)
                dfs.append(d)
            except:
                pass
        
        if dfs:
            all_data = pd.concat(dfs, ignore_index=True)
            all_data['min_date'] = pd.to_datetime(all_data['min_date'])
            all_data['max_date'] = pd.to_datetime(all_data['max_date'])
            all_data = all_data.dropna(subset=['min_date', 'max_date'])
            return all_data
        return pd.DataFrame()
        
    try:
        timeline_df = load_timeline_data()
        if not timeline_df.empty:
            import altair as alt
            
            # Extract physical Site ID (Service Location) which persists across account swaps
            timeline_df['site_id'] = timeline_df['utility_data_join_id'].apply(lambda x: str(x).split('-')[-1])
            df['site_id'] = df['utility_data_join_id'].apply(lambda x: str(x).split('-')[-1])
            
            # Find the best friendly label and Data Profile for each physical site
            site_labels = {}
            site_profiles = {}
            
            for site, group in df.groupby('site_id'):
                # Sort so 'Active' accounts come first
                sorted_group = group.sort_values(by='status', ascending=True) 
                best_row = sorted_group.iloc[0]
                
                # Prefer user-assigned facility name, fallback to service address
                name = best_row['facility_name'] if pd.notna(best_row['facility_name']) and str(best_row['facility_name']).strip() != '' else best_row['service_address']
                site_labels[site] = f"{name} (Site: {site})"
                
                # Determine Data Profile
                is_all_retired = all(s == 'Retired/Inactive' for s in group['status'])
                is_seasonal = any(str(s).upper() == 'TRUE' for s in group['is_seasonal'])
                has_net_meter = any(pd.notna(r) and ('NMTR' in str(r) or 'NMTG' in str(r)) for r in group['rate_schedules'])
                has_commercial = any(pd.notna(r) and ('COM' in str(r)) for r in group['rate_schedules'])
                has_residential = any(pd.notna(r) and ('RES' in str(r)) for r in group['rate_schedules'])
                
                if is_all_retired:
                    profile = "5. Retired Sites"
                elif has_net_meter:
                    profile = "1. Net Metering Sites"
                elif is_seasonal:
                    profile = "4. Seasonal Sites"
                elif has_commercial:
                    profile = "2. Commercial Sites"
                elif has_residential:
                    profile = "3. Residential Sites"
                else:
                    profile = "6. Other Sites"
                    
                site_profiles[site] = profile
                
            timeline_df['site_label'] = timeline_df['site_id'].map(site_labels).fillna(timeline_df['site_id'])
            timeline_df['profile'] = timeline_df['site_id'].map(site_profiles).fillna("6. Other Sites")
            
            # Select Profile to view
            profiles_list = sorted(timeline_df['profile'].unique())
            selected_profile = st.selectbox("Select Data Profile to View:", profiles_list)
            
            filtered_df = timeline_df[timeline_df['profile'] == selected_profile]
            
            # Find exactly which frequencies exist in this specific view
            present_frequencies = filtered_df['frequency'].unique().tolist()
            ordered_freqs = [f for f in ['Monthly', 'Daily', 'Hourly'] if f in present_frequencies]
            num_freqs = len(ordered_freqs)
            
            # Dynamically calculate the row step size based on the number of stacked frequencies
            step_size = max(20, num_freqs * 15)
            
            # Create the chart for the selected profile without a fixed bar size, 
            # letting Altair auto-fill the offset slots perfectly.
            chart = alt.Chart(filtered_df).mark_bar(opacity=0.9).encode(
                x=alt.X('min_date:T', title='Timeline', axis=alt.Axis(grid=True, gridColor="#ddd", gridDash=[2,2])),
                x2=alt.X2('max_date:T'),
                y=alt.Y('site_label:N', title='', 
                        sort=alt.EncodingSortField(field="min_date", op="min", order="descending"), 
                        axis=alt.Axis(labelLimit=800, grid=True, gridColor="#ddd", gridWidth=1, tickSize=0, labelPadding=10)),
                color=alt.Color('frequency:N', scale=alt.Scale(domain=['Monthly', 'Daily', 'Hourly'], range=['#1f77b4', '#ff7f0e', '#2ca02c']), legend=alt.Legend(title="Data Frequency", orient="top")),
                yOffset=alt.YOffset('frequency:N', scale=alt.Scale(domain=ordered_freqs)),
                tooltip=['site_label', 'profile', 'utility_data_join_id', 'frequency', 'min_date', 'max_date']
            ).properties(
                height=alt.Step(step_size),
                title=f"Site Data Continuity - {selected_profile[3:]}"
            ).configure_view(
                strokeWidth=0
            ).configure_title(
                fontSize=16,
                anchor='start'
            )
            
            st.altair_chart(chart, use_container_width=True)
        else:
            st.info("No data available to plot timeline.")
    except Exception as e:
        st.error(f"Error plotting timeline: {e}")
