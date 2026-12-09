"""Builds the service set for a real (non-mock) run."""
import re

from brax_snwriter import platform_support, spflash_dump
from brax_snwriter.app import settings
from brax_snwriter.app.api import Services
from brax_snwriter.app.devices import DeviceMonitor
from brax_snwriter.app.jobs import JobRunner
from brax_snwriter.app.services import dump as dump_jobs
from brax_snwriter.app.services import identity as identity_jobs
from brax_snwriter.app.services import install as install_jobs
from brax_snwriter.app.services import pcsetup as pcsetup_jobs
from brax_snwriter.app.services import records as records_jobs
from brax_snwriter.app.services import support as support_jobs
from brax_snwriter.app.services import update as update_jobs
from brax_snwriter.app.services import fulldata as full_jobs
from brax_snwriter.app.services import userdata as data_jobs
from brax_snwriter.app.services.dump import DumpService
from brax_snwriter.app.services.identity import IdentityService
from brax_snwriter.app.services.records import RecordsService
from brax_snwriter.app.services.support import SupportService
from brax_snwriter.app.services.userdata import DataService


def session_activity(bus):
    """The activity lines of this run of the app, oldest first."""
    return [e for e in bus.history(2000) if e.get('type') == 'activity']


def known_imeis(records, serial):
    """The IMEIs in the newest identity backup of a serial (to mask them in a support bundle)."""
    try:
        latest = records.latest_identity(serial)
    except (OSError, ValueError):
        return []
    return [v for v in ((latest or {}).get('values') or {}).values() if isinstance(v, str) and re.fullmatch(r'\d{14,16}', v)]


def build_real(bus, data_root):
    def adb_path():
        # The user's setting, then the PC's own adb, then the one Setup installed.
        return (platform_support.find_adb(settings.load(data_root)['adb']) or platform_support.find_adb('adb')
                or pcsetup_jobs.installed_adb(data_root))

    def spflash_path():
        configured = settings.load(data_root)['spflash']
        found = spflash_dump.find_tool(configured, data_root=data_root)
        return found or (None if configured.strip() else pcsetup_jobs.installed_spflash(data_root))

    monitor = DeviceMonitor(bus, adb_path)
    records = RecordsService(data_root, adb_path=adb_path)
    identity = IdentityService(data_root, adb_path, records=records)
    dump = DumpService(data_root, adb_path, spflash_path)
    data = DataService(data_root, adb_path)
    full = full_jobs.FullDataService(data_root, adb_path)
    support = SupportService(data_root, adb_path, session=lambda: session_activity(bus),
                             identifiers=lambda serial: known_imeis(records, serial))
    pcsetup = pcsetup_jobs.PcSetupService(data_root, adb_path, spflash_path)
    install = install_jobs.InstallService(data_root, adb_path, spflash_path, dump=dump, records=records)
    registry = {**records_jobs.job_kinds(records, monitor), **identity_jobs.job_kinds(identity, monitor),
                **dump_jobs.job_kinds(dump, monitor), **data_jobs.job_kinds(data, monitor), **full_jobs.job_kinds(full, monitor),
                **support_jobs.job_kinds(support, monitor), **pcsetup_jobs.job_kinds(pcsetup),
                **install_jobs.job_kinds(install, monitor)}
    identity_jobs.announce_pending(identity, bus)
    jobs = JobRunner(bus, data_root)
    update = update_jobs.UpdateService(
        data_root, busy=lambda: (jobs.current() or {}).get('state') == 'running',
        emit=lambda state: bus.emit({'type': 'update', **state}))
    return Services(monitor=monitor, jobs=jobs, update=update, identity=identity, records=records,
                    dump=dump, data=data, full=full, support=support, pcsetup=pcsetup, install=install, registry=registry)
