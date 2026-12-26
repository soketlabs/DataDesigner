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

    Security Note:
    - Input is sanitized to prevent directory traversal attacks.
    - Raises ValueError if the resolved path is outside the allowed directory.
    """
    if log_dir is None:
        log_dir = os.path.join(os.path.dirname(__file__), 'logs')

    # Ensure log_dir is absolute to anchor the path check
    log_dir = os.path.abspath(log_dir)

    # Build the full path from user input
    full_path = os.path.join(log_dir, log_name)

    # Resolve the real path to handle '..' and symlinks
    real_path = os.path.realpath(full_path)

    # Security Check: Ensure the resolved path is strictly inside the allowed root
    if not real_path.startswith(log_dir + os.sep) and real_path != log_dir:
        raise ValueError("Access denied: Path traversal detected")

    try:
        with open(full_path, 'r') as f:
            return f.read()
    except FileNotFoundError:
        return None
    except Exception:
        return None