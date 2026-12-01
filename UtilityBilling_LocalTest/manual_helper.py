import sys
import os
import re
import csv
import time
from playwright.sync_api import sync_playwright

sys.path.append(os.path.join(os.path.dirname(__file__), 'utility'))
import config

def run_helper(target_account):
    # 1. Lookup the account in pending_accounts.csv
    csv_path = os.path.join(os.path.dirname(__file__), 'scratch', 'pending_accounts.csv')
    login_email = None
    
    with open(csv_path, mode='r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row['account_number'] == target_account:
                login_email = row['smarthub_login']
                break
                
    if not login_email:
        print(f"Error: Account {target_account} not found in pending_accounts.csv")
        sys.exit(1)
        
    print(f"Account {target_account} uses login {login_email}")
    
    # 2. Find the password in config.LOGINS
    password = None
    # We will check both clallam and jefferson just in case
    for service_url, credentials_list in config.LOGINS.items():
        for cred in credentials_list:
            if cred['user'].lower() == login_email.lower():
                password = cred['password']
                # Determine base url from service_url
                base_url = service_url.replace('/services', '/ui/#/login')
                break
        if password:
            break
            
    if not password:
        print(f"Error: Could not find password for {login_email} in config.py")
        sys.exit(1)
        
    print(f"Launching Playwright to log into {base_url}...")
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=200, channel="chrome")
        context = browser.new_context(
            viewport={'width': 1400, 'height': 900},
            accept_downloads=True,
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        )

        page = context.new_page()
        
        # Add a listener to handle manual downloads natively
        download_dir = os.path.join(os.path.dirname(__file__), 'downloads', 'manual_downloads')
        os.makedirs(download_dir, exist_ok=True)
        
        def handle_download(download):
            filename = download.suggested_filename
            # Fallback just in case the website doesn't provide a name
            if not filename:
                filename = f"manual_download_{int(time.time())}.pdf"
            filepath = os.path.join(download_dir, filename)
            print(f"\n[!] Caught manual download! Saving file...")
            download.save_as(filepath)
            print(f"[!] Successfully saved to: {filepath}\n")

        # Listen for downloads on the main page and any popups/new tabs you open
        page.on("download", handle_download)
        context.on("page", lambda p: p.on("download", handle_download))
        
        page.goto(base_url)
        
        # Login
        print("Logging in...")
        page.get_by_role("textbox", name="Email").fill(login_email)
        page.locator("div").filter(has_text=re.compile(r"^Password$")).click()
        page.get_by_role("textbox", name="Password").fill(password)
        page.get_by_role("button", name="Sign In").click()
        
        # Navigate to Billing
        print("Navigating to Billing History...")
        page.get_by_role("button", name="BILLS & PAYMENTS").click()
        page.get_by_role("link", name="Billing History").click()
        
        # Select Account
        print(f"Selecting account {target_account} from dropdown...")
        try:
            # We wait for the dropdown to be present
            dropdown_button = page.get_by_role("button", name=re.compile(r"^Select account:"))
            dropdown_button.wait_for(timeout=10000)
            
            # Click to open dropdown
            dropdown_button.click()
            time.sleep(1)
            
            # Click the specific account option
            account_option = page.locator("button").filter(has_text=re.compile(fr"{target_account}\s*—")).first
            account_option.wait_for(timeout=5000)
            account_option.click()
            
            # Wait for data to load
            page.wait_for_load_state("networkidle")
            time.sleep(1)
            
            print(f"\n==============================================")
            print(f"SUCCESS! Account {target_account} is ready for you.")
            print(f"Handing over control. Playwright Inspector will open.")
            print(f"When you are finished with this account, close the browser.")
            print(f"==============================================\n")
            
        except Exception as e:
            print(f"\nFailed to automate the dropdown selection for {target_account}: {e}")
            print("You can manually select the account from the dropdown. Handing over control now...")
            
        # Hand over control to the user!
        page.pause()
        
        # When user closes browser, script ends.
        browser.close()

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python manual_helper.py <account_number>")
        sys.exit(1)
        
    target_account = sys.argv[1]
    run_helper(target_account)
