import unittest

from brax_snwriter.app.services import rollback

SERIAL = 'BX3PHONE00000001'


def record(kind, os, created, serial=SERIAL, verified=True):
    return {'id': f'{kind}-{created}', 'kind': kind, 'serial': serial, 'created': created, 'verified': verified,
            'os': os, 'os_label': {'iodeos': 'iodéOS 7.10', 'ubuntu-touch': 'Ubuntu Touch'}.get(os), 'values': {}}


class RestorePointsTests(unittest.TestCase):
    def setUp(self):
        # Newest first, as RecordsService.list returns them.
        self.records = [
            record('data', 'iodeos', '2026-12-10T10:00:00+00:00'),
            record('data', 'ubuntu-touch', '2026-12-04T09:48:00+00:00'),
            record('image', 'ubuntu-touch', '2026-12-04T09:19:00+00:00'),
            record('data', 'ubuntu-touch', '2026-12-01T08:00:00+00:00'),
            record('data', 'ubuntu-touch', '2026-12-05T08:00:00+00:00', serial='ANOTHERPHONE'),
            record('dump', 'ubuntu-touch', '2026-12-06T08:00:00+00:00', verified=False),
            record('identity', None, '2026-11-01T08:00:00+00:00'),
        ]
        self.device = {'serial': SERIAL, 'os_family': 'iodeos', 'supported': True}
        self.packages = [{'family': 'ubuntu-touch', 'name': 'ut.zip', 'version': '0.9.8-beta', 'date': '2026-11-30',
                          'size': 5, 'path': None, 'signed': True},
                         {'family': 'ubuntu-touch', 'name': 'older.zip', 'version': '0.9.7'}]

    def test_one_point_per_os_with_the_newest_backup_of_each_kind(self):
        answer = rollback.points(self.records, self.device, self.packages)
        self.assertEqual((answer['serial'], answer['current']), (SERIAL, 'iodeos'))
        self.assertEqual([(p['os'], p['current']) for p in answer['points']], [('iodeos', True), ('ubuntu-touch', False)])
        ut = answer['points'][1]
        self.assertEqual(ut['data']['id'], 'data-2026-12-04T09:48:00+00:00')       # the newest of this phone
        self.assertEqual(ut['image']['id'], 'image-2026-12-04T09:19:00+00:00')
        self.assertIsNone(ut['dump'])                                               # unverified: not offered
        self.assertEqual(ut['package']['name'], 'ut.zip')
        self.assertIsNone(answer['points'][0]['package'])

    def test_no_phone_no_points(self):
        self.assertEqual(rollback.points(self.records, None)['points'], [])
        other = dict(self.device, serial='NOBACKUPS')
        self.assertEqual(rollback.points(self.records, other)['points'], [])

    def test_an_unsupported_phone_runs_no_known_os(self):
        answer = rollback.points(self.records, dict(self.device, supported=False))
        self.assertIsNone(answer['current'])
        self.assertFalse(any(p['current'] for p in answer['points']))


if __name__ == '__main__':
    unittest.main()
