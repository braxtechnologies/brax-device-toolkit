"""Builds the service set for a real (non-mock) run."""
from brax_snwriter.app.api import Services
from brax_snwriter.app.jobs import JobRunner


def build_real(bus, data_root):
    # Monitor, identity and records arrive with later tasks, which also register their job kinds.
    return Services(jobs=JobRunner(bus, data_root), registry={})
