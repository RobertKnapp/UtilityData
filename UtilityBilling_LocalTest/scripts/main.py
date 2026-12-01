import sys
print(sys.version)
import os
import subprocess

# Add this diagnostic block to safely capture the environment
try:
    log_path = os.path.join(os.path.dirname(sys.argv), 'logs', 'env_dump.txt')
    with open(log_path, 'w') as f:
        f.write(f"Python Executable Path: {sys.executable}\n")
        f.write(f"Python Version: {sys.version}\n\n")
        f.write("Installed Packages:\n")
        # Safely ask Python to list all installed modules
        reqs = subprocess.check_output([sys.executable, '-m', 'pip', 'list'], text=True)
        f.write(reqs)
except Exception as e:
    pass # If the diagnostic fails, just silently move on to the normal script

sys.path.extend([os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])

import utility.pud_electric as ELECTRIC
import utility.solar_edge as SOLAR

ELECTRIC.process_service_data()
SOLAR.process_service_data()


