"""The device the user selected, as the plain dict the services work with."""
from dataclasses import asdict


def selected_device(monitor):
    """The monitor's selected DeviceSnapshot as a dict, or None."""
    selected = monitor.selected() if monitor else None
    return asdict(selected) if selected else None
