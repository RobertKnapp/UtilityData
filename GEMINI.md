# UtilityData Project Guidelines

This file provides critical context for agents working within the `UtilityData` repository. It is automatically loaded by the Antigravity agent upon initialization in this workspace.

## Project Structure & Folders
The project is split into distinct environments managed as separate folders:

1. **`UtilityBilling_LocalTest`**
   - **Purpose**: Use this folder to work on **all** new features, bug fixes, and development experiments. 
   - **Internal Structure**:
     - `apps/`: User-facing Streamlit dashboards (`app.py`, `management_app.py`).
     - `scripts/`: Background automation and sync scripts (`sync_meters.py`, etc).
     - `utility/`: Shared library modules and database connection config.
   - **Environment**: Configured to connect to test/sandbox databases (e.g., `UtilityBilling_Sandbox`). Always test scripts here first before suggesting production changes.

2.  **`UtilityBilling_production_*` and `UtilityBilling_Sandbox_*`**
   - **Purpose**: The **production** folder. 
   - **Workflow**: This folder must remain completely untouched during active development. Code is only migrated to this folder after it has been fully tested and verified in `UtilityBilling_LocalTest`.

3. **`UtilityBilling*` and `UtilityBilling_Sandbox_*`**
   - **Purpose**: we may wish to get rid of this once we make sure we have not intentionally put some of our recent work in this folder.

## Agent Development Workflow
1. When asked to implement a new feature or fix a bug, **always** make your edits in `UtilityBilling_LocalTest`.
2. Do not touch `UtilityBilling` unless explicitly instructed by the user to migrate a fully tested deployment.
3. Be mindful of database configurations (e.g., `config.py`) when working between test and production folders. Test configs should point to `localhost` and `UtilityBilling_Sandbox`, while production configs point to `arcgis-sql\sql2019` and `JamestownGIS`.
4. Be mindful also that `JamestownGIS` is a SQL Server Standard database supporting an ArcGIS enterprise system on our CoreGIS server 
5. **CRITICAL ARCPY BYPASS**: The local test environment (`UtilityBilling_LocalTest`) lacks access to the production enterprise GIS. As a result, scripts in the test folder (like `solar_edge.py`) have been modified to bypass `arcpy` (e.g., using `pandas.to_sql` instead of `arcpy.da.InsertCursor`). **DO NOT** migrate this bypass back to the production environment when moving tested code.

## ETL & SmartHub Automation Context
1. **Playwright Downloads**: When automating Playwright (even with `channel="chrome"`), native OS downloads (like PDF "Save As") are blocked by security contexts unless `accept_downloads=True` is passed and a custom background listener intercepts and routes the file.
2. **"Pending" ETL Status**: The ETL script (`sync_meters.py`) automatically marks newly discovered SmartHub meters as 'Pending' in `meter_management_metadata`. The ETL still proactively scrapes data for 'Pending' accounts (looking back 90 days if no records exist). They remain 'Pending' until a human manually updates their status to 'Active'.
3. **SmartHub Net Meter UI Delays**: Brand new Net Meters may have correctly assigned rate schedules (`NMTR`, `NMTG`) and valid Green Button data, but fail to populate in the SmartHub "Net Meter Analysis" web UI for a billing cycle or two due to utility backend delays. If the UI returns blank, the ETL will simply skip inserting hourly data until it finally propagates on the provider's end.
4. **Nightly ETL Automation & Weekly Emails**: A Windows Task Scheduler task (`UtilityBilling_Nightly_LocalTest`) runs `UtilityBilling_LocalTest\run_nightly_etl.bat` at **1:00 AM daily** (finishing around **1:36 AM**), executing `sync_meters.py` and `main.py` in sequence. On Fridays, `pud_electric.py` sends 2 weekly test emails (one per PUD portal: Clallam and Jefferson), prefixed with `[LOCAL TEST]` in `UtilityBilling_LocalTest` to distinguish them from Production (which runs on the org server around ~4:03 AM). Ensure Python module imports resolve paths dynamically (e.g. `os.path.abspath(__file__)`) so they execute correctly regardless of working directory.
5. **Timezone Config**: Both `TZ_Target` and `TZ_Local` in `UtilityBilling_LocalTest\utility\config.py` must be `'America/Los_Angeles'`. Setting `TZ_Local` to `'America/New_York'` on a Pacific-time host shifts `NOW` back 3 hours and causes pre-3:00 AM SolarEdge runs to silently skip.

## SolarEdge Monitoring API V2 Context
1. **V1 Retirement & V2 OAuth 2.0 (Site Access)**: SolarEdge retired Monitoring API V1 (`?api_key=...`) on November 3, 2026 (HTTP 410). `UtilityBilling_LocalTest\utility\solar_edge.py` is migrated to V2 (`https://monitoringapi.solaredge.com/v2/sites/{site_id}/...`) using OAuth 2.0 Bearer tokens (`scope=SITE_DATA`).
   - **Authorize URL**: `https://connect.solaredge.com/authorize` (do **not** pass `access_duration` — it triggers Configuration Error `400.4`).
   - **Token Endpoint**: `POST https://monitoringapi.solaredge.com/v2/oauth2/token` (HTTP Basic Auth with `client_id`/`client_secret`).
   - **Per-Site Token Storage**: SolarEdge Site Access issues one token pair **per site** (`site_id` is returned in the callback). Tokens are stored under `sites[site_id]` in `UtilityBilling_LocalTest\utility\solaredge_tokens.json` (ignored by `.gitignore`). Run `scripts\auth_solaredge.py` (`http://localhost:8080/callback`) once per site to authorize.
   - **CRITICAL TOKEN ROTATION RULE**: SolarEdge rotates `refresh_token` on every refresh. **Never copy or share the same `solaredge_tokens.json` between LocalTest and Production** — the first machine to refresh will invalidate the other's token. Authorize Production separately when migrating.
2. **V2 Endpoint & Window Rules**:
   - `/energy` uses ISO-8601 `from`, `to`, and `resolution` (`MONTH`, `DAY`, `QUARTER_HOUR`) and returns top-level `values[].timestamp` (tz-aware, converted to naive local timestamps before SQL insert).
   - `resolution=DAY` is capped at a 1-month window (chunked into 28-day windows in `solar_edge.py`).
   - `resolution=QUARTER_HOUR` (`/energy` and `/power`) is chunked into 7-day windows.
3. **Tier A Tables & Comms Watchdog**:
   - In addition to `solar_utility_usage_daily` / `_monthly`, `solar_edge.py` populates `solar_utility_usage_15min` (and `utility_solar_billing_15min` for LocalTest parity), `solar_site_metadata` (including `last_update_time` and `cellular_plan_expiration`), and `solar_devices`.
   - `utility/alerting.py` (`handle_solar_comms_status`) tracks site freshness in `utility/etl_state.json` and sends a one-time email alert on transition to stale (>48h without telemetry) or recovery.
   - **Known Site Status**: Site `3599679` (*Jamestown - Schwan Building*) has had an ongoing communications outage since `2026-02-02` and returns `null` kWh; Site `3602494` (*Jamestown- Excavation Building*) is online and reporting normally.
4. **Free Developer Tier Limits & Optimizations**:
   - The SolarEdge Free tier allows **2,000 credits/month**, **10 calls/min**, **1 app**, with **no overage** (calls pause at the monthly limit).
   - `solar_edge.py` optimizes credit usage by skipping `Monthly` calls when the prior completed month is already in SQL Server, skipping `Daily` calls when already up to date, and refreshing `/devices` weekly on Fridays only (~8 calls/night Sat–Thu, ~10 on Fridays, ~250 calls/month total). Avoid multi-year 15-minute historical backfills on the Free tier.

## Git & GitHub Repository Context
1. **Repository**: Private GitHub repository at `https://github.com/RobertKnapp/UtilityData` (default branch `main`, remote `origin` over HTTPS authenticated via Windows Git Credential Manager).
2. **Secrets & `.gitignore` Policy**:
   - **Safe to commit**: `UtilityBilling_LocalTest\.env.op` contains only 1Password secret references (`op://Sandbox/...`) resolved at runtime via `utility/run_op.ps1` (which reads the DPAPI-encrypted 1Password Service Account token from `%LOCALAPPDATA%\UtilityBilling_LocalTest\op_sa_token.dpapi`).
   - **Excluded by `.gitignore`** (never force-add or commit): live OAuth tokens (`solaredge_tokens.json`), credentials/keys (`.env`, `*.dpapi`, `*.sde`, `*.key`, `*.pem`, `1pass.docx`), production snapshots and database/GIS backups (`UtilityBilling_production_*/`, `UtilityBilling_Sandbox_*`, `*.bak`, `*.gdb/`), runtime outputs (`downloads/`, `logs/`, `etl_state.json`, `last_sync.txt`), and one-off debug scripts (`UtilityBilling_LocalTest/scratch/`).
3. **Commit Hygiene**: Before committing, verify `git status` to ensure no secrets, runtime artifacts, or production backups are staged. Always keep `UtilityBilling_LocalTest` clean and self-contained.
