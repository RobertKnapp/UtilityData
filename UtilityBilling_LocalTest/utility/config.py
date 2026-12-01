import sys
import os
import urllib.parse

# GLOBAL CONFIG
# -----------------------
#WS = r'C:\Users\Robert\GitHub\UtilityData\UtilityBilling_LocalTest' Commented out for test on 20260320
#WS = os.path.dirname(sys.argv[0])
WS = os.path.abspath(os.path.join(os.path.dirname(__file__), '..')) #added for test 20260320

def _env(name, default=''):
    val = os.environ.get(name, default)
    if isinstance(val, str) and val.startswith('op://'):
        raise RuntimeError(
            f"Environment variable '{name}' contains an unresolved 1Password reference. "
            "Run this script via: op run --env-file=.env.op -- <command>"
        )
    return val


def _load_login_pairs(prefix):
    pairs = []
    idx = 1
    while True:
        user = _env(f'{prefix}_USER_{idx}')
        pw = _env(f'{prefix}_PASS_{idx}')
        if not user and not pw:
            break
        pairs.append({'user': user, 'password': pw})
        idx += 1
    return pairs


LOGINS = {
    'https://clallampud.smarthub.coop/services': _load_login_pairs('CLALLAM_PUD'),
    # was timing out so add here in case need to disable
    'https://jeffpud.smarthub.coop/services': _load_login_pairs('JEFFERSON_PUD'),
}


SOLAR_SITES = [
    { 'id': 3599679 },
    { 'id': 3602494 }
]

SOLAR_OAUTH = {
    'client_id': _env('SOLAR_OAUTH_CLIENT_ID'),
    'client_secret': _env('SOLAR_OAUTH_CLIENT_SECRET'),
    'redirect_uri': 'http://localhost:8080/callback',
    'scope': 'SITE_DATA',
    'authorize_url': 'https://connect.solaredge.com/authorize',
    'token_url': 'https://monitoringapi.solaredge.com/v2/oauth2/token',
    'token_file': os.path.join(os.path.dirname(os.path.abspath(__file__)), 'solaredge_tokens.json')
}

SQL_AUTH_MODE = 'Windows'
SQL_SERVER = 'localhost'
SQL_DB = 'UtilityBilling_Sandbox'
SQL_DIALECT = 'mssql+pyodbc'
SQL_DRIVER = 'ODBC+Driver+17+for+SQL+Server'
SQL_USER = _env('SQL_USER')
SQL_PW = _env('SQL_PW')
SQL_TABLE = {
    'PUD': {
        'Daily': 'pud_utility_usage_daily',
        'Monthly': 'pud_utility_usage_monthly',
        'Hourly': 'pud_utility_usage_hourly'
    },
    'SOLAR': {
        'Daily': 'solar_utility_usage_daily',
        'Monthly': 'solar_utility_usage_monthly',
        '15Min': 'solar_utility_usage_15min',
        'SiteMetadata': 'solar_site_metadata',
        'Devices': 'solar_devices'
    }
}
SQL_CONNECTION = ''
if SQL_AUTH_MODE == 'Windows':
    SQL_CONNECTION = f'{SQL_DIALECT}://{SQL_SERVER}/{SQL_DB}?trusted_connection=yes&driver={SQL_DRIVER}'

if SQL_AUTH_MODE == 'SQL':
    SQL_CONNECTION = f'{SQL_DIALECT}://{SQL_USER}:{urllib.parse.quote_plus(SQL_PW)}@{SQL_SERVER}/{SQL_DB}?driver={SQL_DRIVER}'

TZ_Target = 'America/Los_Angeles'
TZ_Local = 'America/Los_Angeles'

SDE = os.path.join(WS, 'db', 'JamestownGIS JST-SA.sde')
SDE_PATH = os.path.join(SDE, f'{SQL_DB}.dbo.')
SDE_TABLE = {
    'PUD': {
        'Daily': 'utility_electric_billing_daily',
        'Monthly': 'utility_electric_billing_monthly',
        'Hourly': 'utility_electric_billing_hourly'
    },
    'SOLAR': {
        'Daily': 'utility_solar_billing_daily',
        'Monthly': 'utility_solar_billing_monthly',
        '15Min': 'utility_solar_billing_15min'
    }
}

SDE_FC = 'Utilities_Service_Locations_WKID_3857'

EMAIL = {
    'portal': 'smtp.office365.com',
    'port': 587,
    'user': _env('EMAIL_USER'),
    'password': _env('EMAIL_PASS'),
}

PORTAL = {
    'url': 'https://gis.jamestowntribe.org/portal',
    'user': _env('PORTAL_USER'),
    'password': _env('PORTAL_PASS'),
}

