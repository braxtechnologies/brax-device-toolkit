# IMEI service on a BraX3 running Ubuntu Touch

The command-line tools can read and write the IMEI records of a BraX3 that runs
Ubuntu Touch. The graphical app does not cover Ubuntu Touch yet.

**Status:** verified on November 19, 2026 on one BraX3 from a Linux Mint PC: META
entry, identity check, IMEI read, IMEI write with backup and readback, persistence
after a normal restart, and return to normal mode.

## What the phone needs

The Ubuntu Touch build must include META boot support (the `brax3-meta-*` units
in `brax3-ubports`). Without it the phone hangs on the logo in META mode and never
shows a service port; hold the power button to restart it.

## What is different from BaseOS

| Topic | BaseOS | Ubuntu Touch |
| --- | --- | --- |
| Entering META | `boot-meta`, restarts the phone through ADB | `wait-meta`, you restart the phone yourself |
| META serial port | USB interface 1 | USB interface 0 (the only function) |
| Firmware check | BaseOS build 58 fingerprint | fingerprint of the Halium system image |
| Supported records | serial number, IMEI, Bluetooth/Wi-Fi addresses | IMEI only |
| Return to normal | verified through ADB | only the exit from META is confirmed |

The screen stays on the boot logo for the whole META session. A short press of
the power key does nothing in this mode; a long press powers the phone off.

## Steps

`3-4` below is the physical USB port the phone is plugged into (see `ports`), and
`SERIAL` is the phone's 16-character serial number.

```sh
# 1. Start waiting, then restart the phone (or plug it in while powered off)
python -m brax_snwriter wait-meta --serial SERIAL --usb-location 3-4

# 2. Read the records (changes nothing)
python -m brax_snwriter imei-read --port /dev/ttyACM0 --serial SERIAL

# 3. Write the IMEIs assigned to this phone; --initialize-blank is needed for
#    a phone whose records were never written
python -m brax_snwriter imei-write-assigned --port /dev/ttyACM0 --serial SERIAL \
    --imei FIRST --imei SECOND --backup backups/SERIAL-imei --initialize-blank

# 4. Leave META
python -m brax_snwriter normal-boot --port /dev/ttyACM0 --serial SERIAL --profile ubuntu-touch
```

After the restart, check the IMEIs on the phone itself (Settings, About), since
the toolkit can't confirm the normal boot without ADB.

Serial number and Bluetooth/Wi-Fi address records are refused under Ubuntu Touch:
they have not been validated there.
