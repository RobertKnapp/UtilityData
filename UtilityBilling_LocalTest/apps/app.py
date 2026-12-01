import streamlit as st
import pandas as pd
import sqlalchemy as db
import sys
import os
import plotly.express as px
import plotly.graph_objects as go
from datetime import timedelta

# Add the directory to sys.path so we can import utility.config
sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])
import utility.config as config

st.set_page_config(page_title="Hourly Utility Usage", page_icon="⚡", layout="wide")

@st.cache_resource
def get_sql_engine():
    return db.create_engine(config.SQL_CONNECTION)

engine = get_sql_engine()

# Function to get metadata
@st.cache_data(ttl=3600)
def get_metadata():
    query_meters = f"""
        SELECT utility_data_join_id, meter_description, facility_name FROM (
            SELECT h.utility_data_join_id, m.meter_description, m.facility_name
            FROM {config.SQL_TABLE['PUD']['Hourly']} h
            LEFT JOIN meter_management_metadata m ON h.utility_data_join_id = m.utility_data_join_id
            UNION
            SELECT d.utility_data_join_id, m.meter_description, m.facility_name
            FROM {config.SQL_TABLE['PUD']['Daily']} d
            LEFT JOIN meter_management_metadata m ON d.utility_data_join_id = m.utility_data_join_id
        ) t
    """
    df_meters = pd.read_sql(query_meters, con=engine).drop_duplicates(subset=['utility_data_join_id'])
    
    meter_mapping = {}
    facility_to_meters = {}
    
    for _, row in df_meters.iterrows():
        uid = row['utility_data_join_id']
        desc = row['meter_description'] if pd.notna(row['meter_description']) and str(row['meter_description']).strip() != '' else uid
        meter_mapping[uid] = desc
        
        fname = row['facility_name'] if pd.notna(row['facility_name']) and str(row['facility_name']).strip() != '' else "Unassigned Facility"
        if fname not in facility_to_meters:
            facility_to_meters[fname] = []
        facility_to_meters[fname].append(uid)
    
    meters = df_meters['utility_data_join_id'].tolist()
    facilities = list(facility_to_meters.keys())
    
    query_dates = f"""
        SELECT MIN(min_date) as min_date, MAX(max_date) as max_date FROM (
            SELECT MIN(start_date) as min_date, MAX(end_date) as max_date FROM {config.SQL_TABLE['PUD']['Hourly']}
            UNION
            SELECT MIN(start_date) as min_date, MAX(end_date) as max_date FROM {config.SQL_TABLE['PUD']['Daily']}
        ) t
    """
    df_dates = pd.read_sql(query_dates, con=engine)
    min_date = df_dates['min_date'].iloc[0]
    max_date = df_dates['max_date'].iloc[0]
    
    return meters, meter_mapping, facilities, facility_to_meters, min_date, max_date

st.title("⚡ Net-Metering Analysis")
st.markdown("Analyze consumption and generation trends for your net-metering accounts and facilities.")

try:
    meters, meter_mapping, facilities, facility_to_meters, min_date, max_date = get_metadata()
except Exception as e:
    st.error(f"Error connecting to database or querying metadata: {e}")
    st.stop()

# Sidebar
st.sidebar.header("Filters")

if not meters:
    st.sidebar.warning("No meters found in the database.")
    st.stop()

view_mode = st.sidebar.radio("Group By", ["Facilities", "Individual Meters"])

if view_mode == "Facilities":
    selected_entities = st.sidebar.multiselect(
        "Select Facility(s)",
        options=sorted(facilities),
        default=sorted(facilities)[:3] if facilities else []
    )
    
    # Map selected facilities back to meter IDs for the SQL query
    selected_meter_ids = []
    for f in selected_entities:
        selected_meter_ids.extend(facility_to_meters[f])
else:
    selected_entities = st.sidebar.multiselect(
        "Select Meter(s)",
        options=meters,
        default=meters[:5] if meters else [],
        format_func=lambda x: meter_mapping.get(x, x)
    )
    selected_meter_ids = selected_entities

if min_date and max_date:
    min_d = min_date.date()
    max_d = max_date.date()
    
    preset_range = st.sidebar.selectbox(
        "Date Range Preset",
        ["Last 7 Days", "Last Month", "Last Quarter", "Last Year", "All Data", "Custom Range"],
        index=0
    )

    if preset_range != "Custom Range":
        if preset_range == "Last 7 Days":
            start_dt = max(min_d, max_d - timedelta(days=7))
        elif preset_range == "Last Month":
            start_dt = max(min_d, max_d - timedelta(days=30))
        elif preset_range == "Last Quarter":
            start_dt = max(min_d, max_d - timedelta(days=90))
        elif preset_range == "Last Year":
            start_dt = max(min_d, max_d - timedelta(days=365))
        elif preset_range == "All Data":
            start_dt = min_d
        
        date_range = (start_dt, max_d)
        st.sidebar.caption(f"{start_dt.strftime('%m/%d/%Y')} - {max_d.strftime('%m/%d/%Y')}")
    else:
        date_range = st.sidebar.date_input(
            "Select Date Range",
            value=(max(min_d, max_d - timedelta(days=7)), max_d),
            min_value=min_d,
            max_value=max_d
        )
    
    granularity = st.sidebar.radio("Granularity", ["Hourly", "Daily"], index=0)
else:
    st.sidebar.warning("No dates found in the database.")
    st.stop()

if len(date_range) == 2:
    start_dt, end_dt = date_range
    # Add time bounds
    start_dt_str = f"{start_dt} 00:00:00"
    end_dt_str = f"{end_dt} 23:59:59"
    
    if selected_meter_ids:
        meters_str = "','".join(selected_meter_ids)
        query = f"""
            SELECT start_date, consumption_kwh, generation_kwh, net_kwh, utility_data_join_id
            FROM {config.SQL_TABLE['PUD']['Hourly']}
            WHERE utility_data_join_id IN ('{meters_str}')
            AND start_date >= '{start_dt_str}' 
            AND start_date <= '{end_dt_str}'
            ORDER BY start_date
        """
        
        with st.spinner("Fetching data..."):
            df_hourly = pd.read_sql(query, con=engine)
            
            query_daily = f"""
                SELECT start_date, kwh, utility_data_join_id
                FROM {config.SQL_TABLE['PUD']['Daily']}
                WHERE utility_data_join_id IN ('{meters_str}')
                AND start_date >= '{start_dt_str}' 
                AND start_date <= '{end_dt_str}'
            """
            df_daily = pd.read_sql(query_daily, con=engine)
            
        df_solar = pd.DataFrame()
        if granularity == "Daily":
            solar_query = f"""
                SELECT start_date, kwh as solar_kwh, utility_data_join_id
                FROM {config.SQL_TABLE['SOLAR']['Daily']}
                WHERE utility_data_join_id IN ('{meters_str}')
                AND start_date >= '{start_dt_str}' 
                AND start_date <= '{end_dt_str}'
            """
            with st.spinner("Fetching solar data..."):
                df_solar = pd.read_sql(solar_query, con=engine)
            if not df_solar.empty:
                df_solar['start_date'] = pd.to_datetime(df_solar['start_date']).dt.floor('D')
                df_solar = df_solar.groupby(['start_date', 'utility_data_join_id'])['solar_kwh'].sum().reset_index()

        if not df_hourly.empty:
            df_hourly['start_date'] = pd.to_datetime(df_hourly['start_date'])
            if granularity == "Daily":
                df_hourly['start_date'] = df_hourly['start_date'].dt.floor('D')
                df_hourly = df_hourly.groupby(['start_date', 'utility_data_join_id'])[['consumption_kwh', 'generation_kwh', 'net_kwh']].sum().reset_index()
        
        if not df_daily.empty and granularity == "Daily":
            df_daily['start_date'] = pd.to_datetime(df_daily['start_date']).dt.floor('D')
            df_daily = df_daily.groupby(['start_date', 'utility_data_join_id'])['kwh'].sum().reset_index()
            
            if not df_hourly.empty:
                merged = df_daily.merge(df_hourly[['start_date', 'utility_data_join_id']], on=['start_date', 'utility_data_join_id'], how='left', indicator=True)
                df_daily_only = merged[merged['_merge'] == 'left_only'].drop(columns=['_merge'])
            else:
                df_daily_only = df_daily
                
            if not df_daily_only.empty:
                if not df_solar.empty:
                    df_daily_only = df_daily_only.merge(df_solar[['start_date', 'utility_data_join_id', 'solar_kwh']], on=['start_date', 'utility_data_join_id'], how='left')
                else:
                    df_daily_only['solar_kwh'] = pd.NA
                    
                has_solar = df_daily_only['solar_kwh'].notna() & (df_daily_only['solar_kwh'] > 0)
                
                import numpy as np
                df_daily_only['net_kwh'] = np.where(has_solar, df_daily_only['kwh'], df_daily_only['kwh'])
                df_daily_only['consumption_kwh'] = np.where(has_solar, 0, df_daily_only['kwh'])
                df_daily_only['generation_kwh'] = 0
                
                df_daily_only = df_daily_only[['start_date', 'utility_data_join_id', 'consumption_kwh', 'generation_kwh', 'net_kwh']]
                df_hourly = pd.concat([df_hourly, df_daily_only], ignore_index=True) if not df_hourly.empty else df_daily_only

        df = df_hourly
        
        if granularity == "Daily" and not df_solar.empty:
            if not df.empty:
                df = pd.merge(df, df_solar, on=['start_date', 'utility_data_join_id'], how='outer')
            else:
                df = df_solar.copy()
            for col in ['consumption_kwh', 'generation_kwh', 'net_kwh']:
                if col not in df.columns:
                    df[col] = 0
                df[col] = df[col].fillna(0)
            df['solar_kwh'] = df['solar_kwh'].fillna(0)
        else:
            if granularity == "Daily":
                df['solar_kwh'] = 0
                
        if not df.empty:
            # Map back to entity names for grouping
            if view_mode == "Facilities":
                # Create a reverse map: meter -> facility
                meter_to_facility = {}
                for f, m_list in facility_to_meters.items():
                    for m in m_list:
                        meter_to_facility[m] = f
                df['entity_name'] = df['utility_data_join_id'].map(lambda x: meter_to_facility.get(x, "Unknown"))
            else:
                df['entity_name'] = df['utility_data_join_id'].map(lambda x: meter_mapping.get(x, x))
            
            # Summary Metrics
            st.markdown("### Summary Metrics")
            if granularity == "Daily" and 'solar_kwh' in df.columns:
                col1, col2, col3, col4 = st.columns(4)
                total_solar = df['solar_kwh'].sum()
            else:
                col1, col2, col3 = st.columns(3)
                
            total_consumption = df['consumption_kwh'].sum()
            total_generation = df['generation_kwh'].sum()
            total_net = df['net_kwh'].sum()
            
            col1.metric("Total Consumption", f"{total_consumption:,.2f} kWh")
            col2.metric("Total Onsite Generation", f"{total_generation:,.2f} kWh")
            col3.metric("Net Usage", f"{total_net:,.2f} kWh")
            if granularity == "Daily" and 'solar_kwh' in df.columns:
                col4.metric("Total Solar Production", f"{total_solar:,.2f} kWh")
            
            # Plotly Chart
            st.markdown("### Generation vs Consumption Over Time")
            
            # Aggregate across all selected entities for the total view per timestamp
            agg_cols = ['consumption_kwh', 'generation_kwh', 'net_kwh']
            if granularity == "Daily" and 'solar_kwh' in df.columns:
                agg_cols.append('solar_kwh')
                
            df_grouped = df.groupby('start_date')[agg_cols].sum().reset_index()
            
            fig = go.Figure()
            
            fig.add_trace(go.Scatter(
                x=df_grouped['start_date'],
                y=df_grouped['consumption_kwh'],
                mode='lines',
                fill='tozeroy',
                name='Consumption (+)',
                line=dict(color='rgba(255, 99, 132, 1)', width=2),
                fillcolor='rgba(255, 99, 132, 0.3)'
            ))
            
            fig.add_trace(go.Scatter(
                x=df_grouped['start_date'],
                y=df_grouped['generation_kwh'],
                mode='lines',
                fill='tozeroy',
                name='Generation (-)',
                line=dict(color='rgba(75, 192, 192, 1)', width=2),
                fillcolor='rgba(75, 192, 192, 0.3)'
            ))
            
            fig.add_trace(go.Scatter(
                x=df_grouped['start_date'],
                y=df_grouped['net_kwh'],
                mode='lines',
                name='Net',
                line=dict(color='rgba(0, 0, 0, 0.6)', width=1, dash='dot')
            ))
            
            if granularity == "Daily" and 'solar_kwh' in df_grouped.columns:
                fig.add_trace(go.Bar(
                    x=df_grouped['start_date'],
                    y=df_grouped['solar_kwh'],
                    name='Solar Production',
                    marker_color='rgba(255, 193, 7, 0.7)'
                ))
            
            fig.update_layout(
                xaxis_title="Time",
                yaxis_title="Energy (kWh)",
                hovermode="x unified",
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
                margin=dict(l=0, r=0, t=40, b=0),
                height=500
            )
            
            st.plotly_chart(fig, use_container_width=True)
            
            # Entity breakdown
            if len(selected_entities) > 1:
                st.markdown(f"### Breakdown by {view_mode[:-1] if view_mode == 'Facilities' else 'Meter'}")
                
                y_cols = ['consumption_kwh', 'generation_kwh']
                if granularity == "Daily" and 'solar_kwh' in df.columns:
                    y_cols.append('solar_kwh')
                
                fig_breakdown = px.bar(
                    df.groupby('entity_name')[y_cols].sum().reset_index(),
                    x='entity_name',
                    y=y_cols,
                    barmode='relative',
                    title=f'Total Consumption/Generation per {view_mode[:-1] if view_mode == "Facilities" else "Meter"}',
                    labels={'value': 'Energy (kWh)', 'entity_name': 'Name', 'variable': 'Type'}
                )
                st.plotly_chart(fig_breakdown, use_container_width=True)
            
            with st.expander("View Raw Data"):
                st.dataframe(df.sort_values(by=['start_date', 'entity_name'], ascending=[False, True]), use_container_width=True)
        else:
            st.info("No data available for the selected filters.")
    else:
        st.info("Please select at least one item.")
else:
    st.info("Please select a valid date range.")
