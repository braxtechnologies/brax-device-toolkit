"""Firmware profiles the META tools have been validated against.

A profile is one ``ro.build.fingerprint`` as reported by the phone's own META
service. Unknown firmware is refused; there is no operator override.

Under Ubuntu Touch the META service runs in the Halium Android container, so
the fingerprint is the one of the generic Halium system image. Its build number
changes whenever that image is rebuilt upstream (1107, 1114, ...), so only that
field may vary. The META serial port is the only USB function (interface 0). ADB is not available there, so entry
starts from the preloader and a return to normal mode cannot be confirmed
through ADB.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class FirmwareProfile:
    name: str
    label: str
    fingerprint: str
    meta_interface: int   # USB interface number of the AP META port (pid 0x200e)
    adb: bool             # normal mode is reachable and verifiable through ADB
    operations: frozenset # record families validated on this firmware
    pattern: str = ''     # full-match regex for firmware whose build number varies

    def matches(self, fingerprint):
        if not isinstance(fingerprint, str):
            return False
        if self.pattern:
            return re.fullmatch(self.pattern, fingerprint) is not None
        return fingerprint == self.fingerprint


BASEOS = FirmwareProfile(
    name='baseos', label='BaseOS build 58',
    fingerprint='BraX/baseos_brax3/brax3:16/BP4A.251205.006/58:user/release-keys',
    meta_interface=1, adb=True, operations=frozenset({'serial', 'imei', 'mac'}))

UBUNTU_TOUCH = FirmwareProfile(
    name='ubuntu-touch', label='Ubuntu Touch (Halium 13 container)',
    fingerprint='alps/vext_k6835v1_64/k6835v1_64:13/TQ3A.230901.001/1107:userdebug/test-keys',
    meta_interface=0, adb=False, operations=frozenset({'imei'}),
    pattern=r'alps/vext_k6835v1_64/k6835v1_64:13/TQ3A\.230901\.001/[0-9]{1,8}:userdebug/test-keys')

# iodéOS (LineageOS based) on BraX3. Identity (IMEI/MAC/serial) writes are
# PENDING HARDWARE VERIFICATION: operations stays empty, so the phone is
# recognised but every record operation is refused until the META IMEI read has
# been verified on real hardware. meta_interface=1 is assumed from the shared
# BaseOS vendor base and is likewise unverified. Only the build number varies.
IODEOS = FirmwareProfile(
    name='iodeos', label='iodéOS',
    fingerprint='BraX/lineage_brax3/brax3:16/BP4A.251205.006/130:user/release-keys',
    meta_interface=1, adb=True, operations=frozenset(),
    pattern=r'BraX/lineage_brax3/brax3:16/BP4A\.251205\.006/[0-9]{1,8}:user/release-keys')

PROFILES = (BASEOS, IODEOS, UBUNTU_TOUCH)


def by_name(name):
    for profile in PROFILES:
        if profile.name == name:
            return profile
    raise ValueError('Unknown firmware profile: ' + str(name))


def by_fingerprint(fingerprint, operation=None):
    """Profile for a fingerprint read from the phone, or ValueError (fail closed)."""
    for profile in PROFILES:
        if profile.matches(fingerprint):
            if operation is not None and operation not in profile.operations:
                raise ValueError(f'{profile.label} is not validated for {operation} records')
            return profile
    raise ValueError('Phone firmware does not match a validated profile')
