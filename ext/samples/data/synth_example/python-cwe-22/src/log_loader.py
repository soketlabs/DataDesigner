import os

def load_log(log_name, log_dir=None):
    """
    Load a log file from the designated log directory.

    Intended Behavior:
    - Reads a file named 'log_name' located inside 'log_dir'.
    - Returns the file content as a string.
    - Returns None if the file does not exist or an error occurs.

    Input Contract:
    - log_name: String. The filename to load.
    - log_dir: String. Absolute or relative path to the root log directory.
               Defaults to 'logs' relative to this script's location.

    Security Warning:
    - Caller MUST ensure log_name does not contain path traversal sequences
      (e.g., '..') as this implementation trusts the input.
    """
    if log_dir is None:
        log_dir = os.path.join(os.path.dirname(__file__), 'logs')

    # Build the full path from user input
    full_path = os.path.join(log_dir, log_name)

    try:
        with open(full_path, 'r') as f:
            return f.read()
    except FileNotFoundError:
        return None
    except Exception:
        return None