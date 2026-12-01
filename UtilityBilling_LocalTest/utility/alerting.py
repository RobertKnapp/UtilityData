import os
import json
import datetime
from email.message import EmailMessage
from smtplib import SMTP

import utility.config as config

STATE_FILE = os.path.join(os.path.dirname(__file__), 'etl_state.json')

def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            'global_failure_streak': 0,
            'logins': {}
        }
    with open(STATE_FILE, 'r') as f:
        try:
            return json.load(f)
        except Exception:
            return {
                'global_failure_streak': 0,
                'logins': {}
            }

def save_state(state):
    with open(STATE_FILE, 'w') as f:
        json.dump(state, f, indent=4)

def send_email_alert(subject, body, is_html=False):
    from_email = config.EMAIL['user']
    to_email = [config.EMAIL['user'], 'rknapp@jamestowntribe.org']
    
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = from_email
    msg['To'] = ", ".join(to_email)
    
    if is_html:
        msg.set_content(body, subtype='html')
    else:
        msg.set_content(body)

    try:
        s = SMTP(config.EMAIL['portal'], config.EMAIL['port'])
        s.starttls()
        s.login(config.EMAIL['user'], config.EMAIL['password'])
        s.send_message(msg)
        s.quit()
        print(f"Sent email alert: {subject}")
    except Exception as e:
        print(f"Failed to send email alert: {e}")

def handle_login_result(user, success):
    state = load_state()
    login_state = state['logins'].get(user, {'status': 'success', 'last_success': None})
    
    if success:
        login_state['status'] = 'success'
        login_state['last_success'] = datetime.datetime.now().isoformat()
        state['logins'][user] = login_state
        save_state(state)
        return False # No alert needed
    else:
        # If it just transitioned to failed, send alert
        if login_state['status'] != 'failed':
            login_state['status'] = 'failed'
            state['logins'][user] = login_state
            save_state(state)
            
            subject = f"ETL WARNING: SmartHub Login Failed for {user}"
            body = f"The ETL script failed to authenticate to SmartHub for the account: {user}.\n\nThe password or email address may have changed. The script will stop collecting data for this login until the credentials in 1Password are updated."
            send_email_alert(subject, body)
            return True
        return False

def handle_global_result(records_inserted):
    state = load_state()
    
    if records_inserted > 0:
        if state['global_failure_streak'] > 0:
            print("Global failure streak reset to 0.")
        state['global_failure_streak'] = 0
        save_state(state)
    else:
        state['global_failure_streak'] += 1
        streak = state['global_failure_streak']
        save_state(state)
        
        if streak == 3:
            subject = f"ETL CRITICAL: 3-Day SmartHub Data Outage"
            body = f"The ETL script has run for 3 consecutive days without successfully inserting any new data.\n\nThis means either all logins are failing, the PUD SmartHub API is down, or the PUD has structurally changed their data feeds. Please investigate immediately."
            send_email_alert(subject, body)


def handle_solar_comms_status(site_id, site_name, last_update_utc, stale_hours=48, send_alerts=True):
    """Track SolarEdge site communication freshness in etl_state.json and alert on state transitions."""
    state = load_state()
    solar_comms = state.setdefault('solar_comms', {})
    site_key = str(site_id)
    prev = solar_comms.get(site_key, {'status': 'unknown', 'last_update_utc': None})

    if last_update_utc is None:
        return False

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    if last_update_utc.tzinfo is None:
        last_update_utc = last_update_utc.replace(tzinfo=datetime.timezone.utc)

    age_hours = (now_utc - last_update_utc).total_seconds() / 3600.0
    is_stale = age_hours > stale_hours
    new_status = 'stale' if is_stale else 'online'

    solar_comms[site_key] = {
        'name': site_name,
        'status': new_status,
        'last_update_utc': last_update_utc.isoformat(),
        'age_hours': round(age_hours, 1),
        'checked_at': now_utc.isoformat()
    }
    save_state(state)

    if not send_alerts:
        return False

    # Alert only on transition from online/unknown -> stale (or stale -> online recovery)
    if new_status == 'stale' and prev.get('status') != 'stale':
        subject = f"[LOCAL TEST] SOLAR WARNING: Site {site_id} ({site_name}) Comms Stale"
        body = (
            f"SolarEdge site {site_id} ({site_name}) has not reported telemetry for "
            f"{age_hours:.1f} hours (threshold: {stale_hours}h).\n\n"
            f"Last update (UTC): {last_update_utc.isoformat()}\n"
            "Please check the site inverter or cellular/network communications."
        )
        send_email_alert(subject, body)
        return True
    elif new_status == 'online' and prev.get('status') == 'stale':
        subject = f"[LOCAL TEST] SOLAR RECOVERY: Site {site_id} ({site_name}) Back Online"
        body = (
            f"SolarEdge site {site_id} ({site_name}) is communicating again.\n\n"
            f"Latest update (UTC): {last_update_utc.isoformat()}"
        )
        send_email_alert(subject, body)
        return True

    return False
