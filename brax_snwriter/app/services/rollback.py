"""Restore points: what can be brought back on the selected phone, grouped by the OS it was backed up on.

A phone can have backups made on Ubuntu Touch and, later, on iodéOS. A restore point is one OS with the
newest verified backup of each kind this phone has for it. Going back to a point is a guided flow, not
one write:

  1. the OS: install the official package of that OS (Install OS), unless the phone already runs it;
  2. the files: copy the My data backup of that OS back over ADB (services/userdata.restore); on Ubuntu
     Touch a full backup (services/fulldata.py) brings apps, settings and files back in one step instead;
  3. the identity (IMEIs, calibration) is never part of it: an OS install keeps the factory partitions.

The device image backup of a point can be written back instead of step 1 (services/install.py, backup=):
it has no partition table, so the official package of the same OS supplies it, and the system images
come from the backup. The factory partitions in it are never written.
"""
from brax_snwriter.app.services.records import OS_LABELS

KINDS = ('data', 'full', 'image', 'dump', 'identity')


def _brief(record):
    return {'id': record['id'], 'created': record['created'], 'os_label': record.get('os_label'),
            'values': record.get('values') or {}}


def points(records, device, packages=()):
    """{'serial', 'current', 'points': [...]} for a device snapshot.

    records: RecordsService.list() rows (newest first). packages: the catalog rows of Install OS.
    A point: {'os', 'os_label', 'current' (the phone runs it now), 'newest', 'data', 'full', 'image', 'dump',
    'identity' (newest verified backup of each kind, or None), 'package' (the latest official package of
    that OS, or None)}. Points are ordered newest first.
    """
    serial = (device or {}).get('serial')
    running = (device or {}).get('os_family') if (device or {}).get('supported') else None
    found = {}
    for record in records:
        family = record.get('os')
        if not serial or record.get('serial') != serial or not record.get('verified') or family not in OS_LABELS:
            continue
        point = found.setdefault(family, {'os': family, 'os_label': OS_LABELS[family], 'current': family == running,
                                          'newest': record['created'], 'package': None,
                                          **{kind: None for kind in KINDS}})
        if record['kind'] in KINDS and point[record['kind']] is None:
            point[record['kind']] = _brief(record)
        point['newest'] = max(point['newest'], record['created'])
    for row in packages or ():
        point = found.get(row.get('family'))
        if point is not None and point['package'] is None:
            point['package'] = {key: row.get(key) for key in ('name', 'version', 'date', 'size', 'path', 'signed')}
    return {'serial': serial, 'current': running,
            'points': sorted(found.values(), key=lambda p: p['newest'], reverse=True)}
