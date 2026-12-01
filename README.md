# UtilityData

Automated ETL pipeline and Streamlit analytics dashboards for tracking electric utility consumption (Clallam County PUD & Jefferson County PUD via SmartHub) and solar generation (SolarEdge Monitoring API V2) for the Jamestown S'Klallam Tribe.

## Repository Structure

```text
UtilityData/
├── GEMINI.md                        # Agent & project development guidelines
├── .gitignore                       # Excludes tokens, backups, logs, downloads, and scratch files
└── UtilityBilling_LocalTest/        # Active development & sandbox environment
    ├── .env.op                      # 1Password CLI secret references (no plaintext secrets)
    ├── apps/
    │   ├── app.py                   # Streamlit utility usage & solar analytics dashboard
    │   └── management_app.py        # Streamlit meter & account management dashboard
    ├── scripts/
    │   ├── main.py                  # Main ETL entrypoint (PUD + SolarEdge)
    │   ├── sync_meters.py           # SmartHub meter discovery & metadata sync
    │   ├── auth_solaredge.py        # One-time OAuth 2.0 setup per SolarEdge site
    │   ├── backfill_daily.py        # Historical daily usage backfill utility
    │   ├── backfill_hourly.py       # Historical hourly net-meter backfill utility
    │   └── fill_gaps.py             # Gap detection & repair script
    ├── utility/
    │   ├── config.py                # Environment, SQL Server, and API configuration
    │   ├── pud_electric.py          # SmartHub Playwright & Green Button ETL
    │   ├── solar_edge.py            # SolarEdge Monitoring API V2 OAuth client & ETL
    │   ├── alerting.py              # Failure & solar communications watchdog emails
    │   └── run_op.ps1               # PowerShell wrapper injecting 1Password secrets
    ├── run_nightly_etl.bat          # Scheduled nightly runner (sync_meters.py + main.py)
    ├── run_analysis_app.bat         # Launcher for Streamlit analytics dashboard
    ├── run_management_app.bat       # Launcher for Streamlit meter management app
    └── run_backfill_daily.bat       # Launcher for daily backfill script
```

## Key Features

- **SmartHub Electric ETL**: Automates login and Green Button / Net Meter data collection for Clallam PUD and Jefferson PUD accounts into SQL Server (`pud_utility_usage_daily`, `_monthly`, `_hourly`), with automatic discovery of new meters (`Pending` status).
- **SolarEdge Monitoring API V2**: OAuth 2.0 (Site Access) integration collecting `MONTH`, `DAY`, and `QUARTER_HOUR` energy/power telemetry, site metadata, and device inventory (`solar_utility_usage_*`, `solar_site_metadata`, `solar_devices`), optimized for the Free Developer tier (2,000 credits/month).
- **Alerting & Watchdog**: Tracks login health and solar inverter communications freshness (>48h stale detection & recovery alerts) with SMTP notifications and Friday summary emails.
- **Streamlit Dashboards**: Interactive analysis and meter management UIs backed by SQL Server.

## Secrets & Authentication

All credentials are managed through **1Password CLI (`op`)** — no plaintext secrets are stored in this repository:

- [`UtilityBilling_LocalTest/.env.op`](UtilityBilling_LocalTest/.env.op) maps environment variables to `op://Sandbox/...` secret references.
- [`UtilityBilling_LocalTest/utility/run_op.ps1`](UtilityBilling_LocalTest/utility/run_op.ps1) loads the local DPAPI-encrypted 1Password Service Account token (`%LOCALAPPDATA%\UtilityBilling_LocalTest\op_sa_token.dpapi`) and runs commands via `op run --env-file=.env.op`.
- **SolarEdge OAuth 2.0 Tokens**: Stored locally per site in `UtilityBilling_LocalTest/utility/solaredge_tokens.json` (git-ignored). Run `scripts/auth_solaredge.py` once per site to authorize.
  > **Warning:** SolarEdge rotates `refresh_token` on every refresh. Never copy or share `solaredge_tokens.json` between environments (e.g., LocalTest and Production).

## Running Locally

### Dashboards
- **Analytics Dashboard**: Run `UtilityBilling_LocalTest\run_analysis_app.bat`
- **Meter Management**: Run `UtilityBilling_LocalTest\run_management_app.bat`

### Nightly ETL
- Trigger manually or via Windows Task Scheduler (`UtilityBilling_Nightly_LocalTest`, 1:00 AM daily):
  ```bat
  UtilityBilling_LocalTest\run_nightly_etl.bat
  ```

### SolarEdge OAuth Setup (First-Time / Re-Auth)
```powershell
cd UtilityBilling_LocalTest
.\utility\run_op.ps1 python scripts\auth_solaredge.py
```

## Environments

- **LocalTest (`UtilityBilling_LocalTest`)**: Connects to local SQL Server (`localhost` / `UtilityBilling_Sandbox`) and uses `pandas.to_sql` instead of `arcpy`.
- **Production**: Runs on the Jamestown Enterprise GIS environment (`arcgis-sql\sql2019` / `JamestownGIS` with `arcpy`). Production snapshots and database backups are intentionally excluded from Git.
