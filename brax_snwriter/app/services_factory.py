"""Builds the service set for a real (non-mock) run."""
from brax_snwriter import platform_support
from brax_snwriter.app import settings
from brax_snwriter.app.api import Services
from brax_snwriter.app.devices import DeviceMonitor
from brax_snwriter.app.jobs import JobRunner
from brax_snwriter.app.services import identity as identity_jobs
from brax_snwriter.app.services import records as records_jobs
from brax_snwriter.app.services.identity import IdentityService
from brax_snwriter.app.services.records import RecordsService


def build_real(bus, data_root):
    def adb_path():
        return platform_support.find_adb(settings.load(data_root)['adb']) or platform_support.find_adb('adb')

    monitor = DeviceMonitor(bus, adb_path)
    records = RecordsService(data_root, adb_path=adb_path)
    identity = IdentityService(data_root, adb_path, records=records)
    registry = {**records_jobs.job_kinds(records, monitor), **identity_jobs.job_kinds(identity, monitor)}
    identity_jobs.announce_pending(identity, bus)
    return Services(monitor=monitor, jobs=JobRunner(bus, data_root), identity=identity, records=records,
                    registry=registry)
