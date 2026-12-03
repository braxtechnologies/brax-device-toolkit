"""Builds the service set for a real (non-mock) run."""
from brax_snwriter import platform_support
from brax_snwriter.app import settings
from brax_snwriter.app.api import Services
from brax_snwriter.app.devices import DeviceMonitor
from brax_snwriter.app.jobs import JobRunner
from brax_snwriter.app.services.records import RecordsService, job_kinds


def build_real(bus, data_root):
    # Identity arrives with a later task, which also registers its job kinds.
    def adb_path():
        return platform_support.find_adb(settings.load(data_root)['adb']) or platform_support.find_adb('adb')

    monitor = DeviceMonitor(bus, adb_path)
    records = RecordsService(data_root, adb_path=adb_path)
    return Services(monitor=monitor, jobs=JobRunner(bus, data_root), records=records,
                    registry=job_kinds(records, monitor))
