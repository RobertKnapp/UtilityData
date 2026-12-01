"""One-time CLI setup script for SolarEdge Monitoring API V2 OAuth 2.0 (Site Access).

SolarEdge Site Access issues one OAuth token pair per site and returns `site_id`
in the callback alongside `code`. Run this script once for each site you want to
authorize; it merges each site's tokens into utility/solaredge_tokens.json under
`sites[site_id]` without overwriting previously authorized sites.
"""

import os
import sys
import json
import time
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs

import requests

# Ensure unbuffered output even when run from background tasks/pipes
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)

# Ensure UtilityBilling_LocalTest root is on sys.path regardless of CWD
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import utility.config as config


def load_token_store(token_file):
    if not os.path.exists(token_file):
        return {"sites": {}}
    with open(token_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "sites" in data and isinstance(data["sites"], dict):
        return data
    # Preserve any legacy single-token structure under "_unassigned" so nothing is lost
    if "access_token" in data:
        return {"sites": {"_unassigned": data}}
    return {"sites": {}}


def save_tokens_atomic(token_file, token_store):
    tmp_file = f"{token_file}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(token_store, f, indent=2)
    os.replace(tmp_file, token_file)


def exchange_code_for_tokens(oauth_cfg, code):
    form_payload = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": oauth_cfg["redirect_uri"],
    }

    response = requests.post(
        oauth_cfg["token_url"],
        data=form_payload,
        auth=(oauth_cfg["client_id"], oauth_cfg["client_secret"]),
        headers={"Accept": "application/json"},
        timeout=30,
    )
    if response.status_code in (400, 401, 415):
        print(
            f"Basic-auth form token POST returned HTTP {response.status_code} ({response.text}); retrying with JSON body...",
            flush=True,
        )
        json_payload = {
            **form_payload,
            "client_id": oauth_cfg["client_id"],
            "client_secret": oauth_cfg["client_secret"],
        }
        response = requests.post(
            oauth_cfg["token_url"],
            json=json_payload,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=30,
        )

    if not response.ok:
        raise RuntimeError(
            f"Token exchange failed (HTTP {response.status_code}): {response.text}"
        )

    data = response.json()
    if "access_token" not in data:
        raise RuntimeError(f"Token response missing access_token: {data}")

    now_ts = int(time.time())
    expires_in = int(data.get("expires_in", 3600))
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token"),
        "token_type": data.get("token_type", "Bearer"),
        "scope": data.get("scope", oauth_cfg["scope"]),
        "expires_in": expires_in,
        "expires_at": now_ts + expires_in,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
    }


def main():
    oauth_cfg = config.SOLAR_OAUTH
    client_id = oauth_cfg.get("client_id", "")
    client_secret = oauth_cfg.get("client_secret", "")
    redirect_uri = oauth_cfg["redirect_uri"]
    token_file = oauth_cfg["token_file"]

    if not client_id or "YOUR_SOLAREDGE" in client_id or not client_secret or "YOUR_SOLAREDGE" in client_secret:
        print(
            "[ERROR] Please update SOLAR_OAUTH['client_id'] and SOLAR_OAUTH['client_secret'] "
            "in utility/config.py before running this script.",
            flush=True,
        )
        sys.exit(1)

    parsed_redirect = urlparse(redirect_uri)
    host = parsed_redirect.hostname or "localhost"
    port = parsed_redirect.port or 8080
    callback_path = parsed_redirect.path or "/callback"

    expected_state = secrets.token_urlsafe(24)
    auth_params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": oauth_cfg["scope"],
        "state": expected_state,
    }
    auth_url = f"{oauth_cfg['authorize_url']}?{urlencode(auth_params)}"

    captured = {
        "done": False,
        "code": None,
        "site_id": None,
        "state": None,
        "error": None,
        "keys": [],
    }

    class OAuthCallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            req_url = urlparse(self.path)
            if req_url.path != callback_path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not found.")
                return

            qs = parse_qs(req_url.query)
            captured["keys"] = list(qs.keys())
            captured["done"] = True
            print(f"Callback hit on {req_url.path} with query keys: {captured['keys']}", flush=True)

            if "error" in qs:
                captured["error"] = qs.get("error_description", qs["error"])[0]
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    f"<h2>Authorization failed</h2><p>{captured['error']}</p>".encode("utf-8")
                )
                return

            captured["code"] = qs.get("code", [None])[0]
            captured["site_id"] = qs.get("site_id", [None])[0]
            captured["state"] = qs.get("state", [None])[0]

            if not captured["code"]:
                captured["error"] = f"Callback did not include 'code' parameter (received keys: {captured['keys']})"
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    f"<h2>Missing authorization code</h2><p>{captured['error']}</p>".encode("utf-8")
                )
                return

            site_msg = f" for site {captured['site_id']}" if captured["site_id"] else ""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                f"<h2>SolarEdge authorization received{site_msg}!</h2>"
                "<p>You may close this browser tab and return to the terminal.</p>".encode("utf-8")
            )

        def log_message(self, format, *args):
            pass

    server = HTTPServer((host, port), OAuthCallbackHandler)
    print(f"Listening for OAuth callback on {redirect_uri} ...", flush=True)
    print("\nOpening SolarEdge authorization page in your browser...", flush=True)
    print(f"If the browser does not open automatically, visit:\n{auth_url}\n", flush=True)
    webbrowser.open(auth_url)

    try:
        while not captured["done"]:
            server.handle_request()
    finally:
        server.server_close()

    if captured["error"]:
        print(f"[ERROR] {captured['error']}", flush=True)
        sys.exit(1)

    if captured["state"] and captured["state"] != expected_state:
        print("[ERROR] OAuth state mismatch — aborting for security.", flush=True)
        sys.exit(1)

    site_id = str(captured["site_id"]) if captured["site_id"] else "default"
    print(f"Authorization code captured for site_id={site_id}. Exchanging for tokens...", flush=True)
    token_data = exchange_code_for_tokens(oauth_cfg, captured["code"])
    token_data["site_id"] = site_id

    token_store = load_token_store(token_file)
    token_store["sites"][site_id] = token_data
    save_tokens_atomic(token_file, token_store)

    configured_ids = [str(s["id"]) for s in config.SOLAR_SITES]
    authorized_ids = [sid for sid in configured_ids if sid in token_store["sites"]]
    missing_ids = [sid for sid in configured_ids if sid not in token_store["sites"]]

    print(f"Success! Saved token for site {site_id} to: {token_file}", flush=True)
    print(
        f"Access token expires at (UTC): {time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(token_data['expires_at']))}",
        flush=True,
    )
    print(f"Authorized sites: {authorized_ids}", flush=True)
    if missing_ids:
        print(f"Remaining sites to authorize: {missing_ids} (re-run scripts\\auth_solaredge.py)", flush=True)


if __name__ == "__main__":
    main()
