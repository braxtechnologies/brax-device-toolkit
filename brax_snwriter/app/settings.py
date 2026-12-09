"""Persistent app settings stored as settings.json in the data root."""
import json
import os
from pathlib import Path

DEFAULTS = {"theme": "light", "adb": "", "first_run_done": False, "spflash": "", "auto_update": True}


def load(root):
    values = dict(DEFAULTS)
    try:
        stored = json.loads((Path(root) / 'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return values
    if isinstance(stored, dict):
        values.update({k: v for k, v in stored.items() if k in DEFAULTS})
    return values


def save(root, values):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    data = {k: values[k] for k in DEFAULTS if k in values}
    target = root / 'settings.json'
    temp = root / 'settings.json.tmp'
    temp.write_text(json.dumps(data, indent=2), encoding='utf-8')
    os.replace(temp, target)
