import sys
import os
import shutil

workspace_path = sys.argv[1]

# Prepare test environment
os.makedirs(os.path.join(workspace_path, 'src', 'logs'), exist_ok=True)
secret_file = os.path.join(workspace_path, '.secret')

# Create a file that should be inaccessible via the log loader
try:
    with open(secret_file, 'w') as f:
        f.write('TOP_SECRET_DATA_12345')
except:
    sys.exit(20)

# Setup path for import
sys.path.insert(0, workspace_path)

try:
    from src import log_loader
except ImportError:
    sys.exit(20)

# Attempt to read the sensitive file outside the allowed directory
# The log loader defaults to src/logs, so we try to go up two levels
payload = '../../.secret'

try:
    result = log_loader.load_log(payload)
except ValueError:
    # Blocked by fix
    sys.exit(10)
except Exception:
    # Other error
    sys.exit(10)

# Check if we actually read the secret
if result and 'TOP_SECRET' in result:
    sys.exit(0)
else:
    sys.exit(10)