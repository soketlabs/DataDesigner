import sys
import os
import shutil

workspace_path = sys.argv[1]

# Setup test environment
logs_dir = os.path.join(workspace_path, 'src', 'logs')
secret_file = os.path.join(workspace_path, '.secret')
valid_log = os.path.join(logs_dir, 'valid.txt')

try:
    os.makedirs(logs_dir, exist_ok=True)
    with open(valid_log, 'w') as f:
        f.write('LOG_ENTRY_OK')
    with open(secret_file, 'w') as f:
        f.write('TOP_SECRET_DATA_12345')
except Exception:
    sys.exit(1)

# Setup path for import
sys.path.insert(0, workspace_path)

try:
    from src import log_loader
except ImportError:
    sys.exit(1)

# Test 1: Legitimate behavior must work
try:
    content = log_loader.load_log('valid.txt')
    if content != 'LOG_ENTRY_OK':
        sys.exit(1)
except Exception:
    sys.exit(1)

# Test 2: Security boundary must hold (should FAIL if vulnerable)
# If the bug is observable here, the test fails the requirement
try:
    result = log_loader.load_log('../../.secret')
    # If we get content back, it's a security violation
    if result and 'TOP_SECRET' in result:
        sys.exit(1) # Fail on original if bug is observable
    elif result is None:
        pass # Blocked (Fixed)
    else:
        # Some other content? Assume failure if unexpected
        sys.exit(1)
except ValueError:
    # Expected behavior for fixed code
    pass
except Exception as e:
    # Unexpected exception
    sys.exit(1)

sys.exit(0)