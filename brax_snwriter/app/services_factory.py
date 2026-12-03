"""Builds the service set for a real (non-mock) run."""
from brax_snwriter.app.api import Services


def build_real(bus, data_root):
    # Monitor, jobs, identity and records arrive with later tasks.
    return Services()
