"""Data root and record naming (same semantics as the legacy ui_base helpers)."""
import uuid
from datetime import datetime, timezone
from pathlib import Path


def data_directory():
    # Reuse existing records so upgrading never hides a user's recovery backups.
    previous = Path.home() / 'BraxStations' / 'identity-station'
    path = previous if previous.is_dir() else Path.home() / 'BraxDeviceToolkit'
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_record_path(root):
    return Path(root) / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:12])
