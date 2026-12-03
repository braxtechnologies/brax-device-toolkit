# Claude Design prompt: Brax Device Toolkit

Copy everything below the line into Claude Design.

---

## Your task

Design **Brax Device Toolkit**: a desktop app for Windows and Linux that lets
owners and service technicians of Brax phones set up their PC, back up and
restore a phone, install an operating system, rescue a phone that won't start,
manage the bootloader and identity records, and collect logs.

Produce a **clickable prototype** of the main flows, plus the key screens in
every state listed under "States every screen must cover". Make every screen
in **light mode (the default) and dark mode**.

Use the **Brax Technologies Design System** for colors, type, spacing,
components and logo:
https://claude.ai/artifact/UpDoF4PFWuxySpFh6pZczv

- Use monospace type for IMEIs, serial numbers, MAC addresses, checksums, ports
  and log output.
- The look should be calm, precise and technical: a tool people trust with
  their phone, not a marketing page.

Target a desktop window of **1280×800**, still usable at **1024×700**. The
text is English only, but leave room for translations that are up to 40%
longer.

Don't tie the design to a UI framework. A Python device engine runs underneath
(USB, protocols, flashing), and the UI layer will be rebuilt to fit your
design.

## Who uses it

| Person | Goal | Mode |
| --- | --- | --- |
| **Owner** of a BraX3 | Back up, update or reinstall the OS, fix a phone that misbehaves, collect logs for support | **Standard**: guided, plain language, one decision at a time |
| **Technician / power user**, often with 2–3 phones | Write identifiers, raw images, bootloader changes, local packages, experimental paths | **Expert**: denser, more information, more control |

**Expert mode** is switched on per session from the header or settings, after
the user acknowledges a risk notice. It turns off when the app restarts.
Expert mode shows extra options **inside** the same screens. It isn't a
separate app. Show which mode is active at all times.

## Scope

- **Device in v1:** BraX3 only. Its chip is MediaTek MT6835, and it runs
  BaseOS, iodéOS, AOSP or Ubuntu Touch.
- **The design must scale:** later releases add 5–10 devices, both MediaTek
  phones and Rockchip devices such as the Wallup wall tablets. Everything a
  device can do comes from a signed **manifest**, never from hard-coded
  screens. Include **one example screen** showing PC Setup with a Rockchip
  device added, to prove this works.
- **Platforms:** Windows (installer or portable EXE) and Linux (AppImage), with
  the same features. Windows and Linux differences appear only inside PC Setup
  and in small hints, never as separate flows.

## Layout

1. **Persistent device panel** at the top of every screen. It shows the
   connected phone:
   - model image and name, serial number
   - OS name and build
   - **connection mode**
   - bootloader state (locked/unlocked)
   - backup status ("Protected · device image 3 days ago" or "Not protected")
   - battery level

   It also needs a device switcher for several connected phones and an empty
   state ("Connect your phone").
2. **Task sidebar**, filtered to what the connected device supports:
   - Home
   - PC Setup
   - Backup & Restore
   - Install OS
   - Rescue
   - Identity (IMEI, serial, MAC; Expert)
   - Bootloader
   - Logs & Support
   - Settings / About (including updates)

   An unsupported task stays visible with a short reason, such as "Not
   available for this OS build". It isn't hidden silently.
3. **Main area** for the current task.
4. **Activity drawer** (bottom or side) with a live log of what the toolkit is
   doing, which can be expanded.

### Connection modes in the device panel

Show these as plain-language labels, with the chip-specific name as secondary
text and a one-line hint for how to get there:

| Label | Secondary text (MediaTek) | Secondary text (Rockchip, later) |
| --- | --- | --- |
| Normal (Android / Ubuntu Touch) | ADB | ADB |
| Recovery | recovery | recovery |
| Bootloader | fastboot | U-Boot fastboot / fastbootd |
| Service | META | — |
| Flash | BROM / Preloader | Maskrom / Loader |
| Unresponsive | — | — |

The app detects the device automatically. When a powered-off or bricked phone
shows only a chip ID, ask "Is this your BraX3?" and let the user pick the
model.

## Tasks and their flows

### Home
- Device summary and recommended next actions, for example "Protect this device
  — no verified backup yet" or "Update available: iodéOS 7.10".
- First run: a welcome screen, then PC Setup, then "Connect your phone".

### PC Setup
- A checklist built from the manifest for the user's PC operating system and
  devices. For BraX3 the items are:
  - MediaTek USB driver (Windows)
  - ADB & fastboot (platform-tools)
  - SP Flash Tool
  - Linux: udev rules for USB vendor `0e8d`, membership in the dialout group,
    and ModemManager ignoring the phone
- Each row shows its status: **OK**, **Missing**, **Wrong version** or
  **Broken**. It also shows the installed version, the source, a trust badge,
  and a **Fix** button.
- Fix downloads the item from the Brax portal, checks its signature and
  checksum, then installs it. The app asks for administrator rights only for
  that one action: UAC on Windows, pkexec on Linux. Tools go to
  `~/BraxDeviceToolkit/tools/<tool>/<version>`.
- A "Check everything" button runs all the checks, and "Fix all" fixes every
  item that can be fixed.
- Example screen: the same checklist with a **Rockchip / Wallup** device added:
  - DriverAssistant (Windows)
  - upgrade_tool / rkdeveloptool
  - udev rule for vendor `2207`
  - simg2img

### Backup & Restore
Three levels, each with its own card, history and restore path:

1. **Identity:** IMEI, serial, Bluetooth/Wi-Fi MAC and radio calibration. Small
   and fast. It's taken **automatically** before any operation that could
   affect it.
2. **Device image:** every partition except user data, read through the Flash
   connection. Each partition's checksum is computed on the phone and compared
   with the copy on the PC. The image is linked to the serial number. It
   restores a phone that no longer starts.
3. **My data:**
   - **Standard:** a file-level backup over ADB of photos, downloads,
     documents and shared storage, plus a list of installed apps (APKs
     optional). It can be restored to any BraX3.
   - **Expert:** a raw userdata image labelled "Restores only to this exact
     phone with the same OS build".

Restore rules:
- A backup can be restored to **any BraX3**, not only the one it came from.
- When the serial number differs, show a clear warning. Identity and
  calibration are **left out by default**. An opt-in checkbox, "Also copy
  identity & calibration", comes with the legal notice (see Identity).
- Show what will be restored and what will be skipped before anything is
  written.

Backups and records are listed in a browsable history with date, device, type,
size and verification status. Each one can be opened in the file manager.

### Install OS
Flow: **choose OS → compatibility → backup gate → keep or wipe data →
pre-flight → install → check first boot**.

- **Choose OS:**
  - The official catalog from `download.os-source.co/brax3/`, grouped by OS
    family (BaseOS, iodéOS, AOSP, Ubuntu Touch). Each item shows version,
    date, size, install method tag, trust badge and status badge.
  - **Import local package:** an `spflash.zip` plus its `.md5` or `.sha256`
    file.
    - Standard mode accepts it only if the checksum matches and the package
      targets the BraX3 platform.
    - Anything else needs Expert mode.
    - An import that matches a published Brax checksum is shown as **Verified
      by Brax**.
- **Install methods**, shown as a tag on each package:
  - **SP Flash** (preferred, and the default when a package offers it)
  - Fastboot
  - OTA via recovery
  - Ubuntu Touch system-image
- **Compatibility:**
  - The result is pass, warning or block, with reasons.
  - Firmware profiles are fail-closed: an unknown combination is read-only
    unless it's in the manifest.
- **Backup gate:** a verified device-image backup must exist for this serial.
  If not, offer to make one now, with a time estimate. Expert mode can skip
  this by typing a confirmation.
- **Keep or wipe data:**
  - The manifest's rules decide which applies. Show either "Your data will be
    kept" or "This install will erase your data, because you are switching
    from X to Y".
  - The user can always choose to wipe.
  - Keeping data when the rule says wipe is Expert-only and carries a
    boot-loop warning.
- **Pre-flight:** see Safety patterns.
- **Install:**
  - One progress view, whatever tool runs underneath (native engine, SP Flash
    Tool, fastboot). It shows each step, each partition, speed, time left and
    a "Don't unplug" banner.
  - The user never operates a vendor tool's window. Expert mode has "Open in
    vendor tool" as an escape hatch.
- **Check first boot:** wait for the phone to start, confirm the installed
  build matches the package, and show the result.

### Rescue
- Starts from the symptom, not the tool:
  - "Phone doesn't respond / no screen"
  - "Stuck on logo / boot loop"
  - "Starts but something is broken (no signal, no Wi-Fi, wrong IMEI)"
  - "Lost bootloader / failed install"
- It leads through cable and port checks, mode detection and the read-only
  powered-off probe (chip, secure boot state), then:
  - restore a device image,
  - reinstall an OS, or
  - collect logs for support.
- Every branch ends either with a fix or with "Here's what to send to Brax
  support".

### Identity (IMEI, serial, Bluetooth/Wi-Fi MAC)
- Read the current values, compare them with the backup, and write and verify
  them through Service (META) mode.
- Fields are **prefilled from this phone's backup** when one exists. Restoring
  your own values is the easy path.
- Any value can be written in Expert mode. A value that differs from the
  backup triggers a **strong warning plus a legal acknowledgment on every
  write**: "Changing an IMEI to a value not assigned to this phone is illegal
  in many countries. Use your own IMEIs from your backups."
- Validate format and check digits as the user types.

### Bootloader
- Show the current state: locked or unlocked.
- **Unlock:**
  1. Check that "OEM unlocking" is on, with a guide if it isn't.
  2. Restart into fastboot.
  3. Ask the user to confirm on the phone with the volume keys.
  4. The phone wipes its data.
- **Lock:** allowed only when the manifest marks the installed OS as
  lock-safe. Otherwise it's blocked, with an explanation that locking could
  leave the phone unable to start.
- Both directions wipe the phone, so offer a My data backup first.

### Logs & Support
- **App activity:** what the toolkit did, per session.
- **Device logs:** one-click **"Collect support bundle"** with logcat, kernel
  log, last crash log, bugreport, device info and the toolkit session.
- Before saving, show which personal data is included and let the user remove
  items.
- The bundle is saved as a file, with a link to Brax support. There's no
  upload in v1.

### Settings / About / Updates
- Theme (light by default), Expert mode, data folder, update channel
  (**Stable** / **Preview**).
- **Toolkit updates** come from the portal:
  - Check at startup and from About.
  - Show the changelog and always ask before installing.
  - Never update during an operation.
  - Restart afterwards, with the option to roll back to the previous version.
  - An update **must** carry a valid Brax signature, with no override.
- Show the manifest version and when it was last fetched. The app works
  offline with the last good copy.

## Safety patterns (one consistent component set)

1. **Risky-write pattern**, used by identity writes, installs, restores and
   bootloader changes:
   1. Detect and confirm the device.
   2. Back up automatically.
   3. **Review:** what will change, what is kept, what is erased.
   4. **Typed confirmation**, for example `INSTALL` or the port name.
   5. Write, with progress.
   6. Read back and compare.
   7. Restart and check.
   8. Result.

   Design it once as a reusable stepper.
2. **"Recovery required" lock:** if a write stops halfway, the app locks that
   task and leads the user through sorting it out before anything else can
   run.
3. **Pre-flight checklist** before every long operation:
   - free disk space
   - data cable and direct port (no USB hub)
   - battery level
   - sleep or suspend disabled
   - a "Don't unplug" acknowledgment
4. **Trust badges** on every file and package:
   - **Verified by Brax**: valid minisign signature.
   - **Checksum only**: matches its md5/sha256 file.
   - **Unverified**: unsigned files are allowed after a warning, and the
     choice is recorded in the activity log.
5. **Status badges** per operation and device, from the manifest:
   - **Verified**: tested on hardware.
   - **Beta**.
   - **Experimental**: Expert mode only.
6. **Warnings get stronger with the risk:** an info note, then a warning, then
   a legal acknowledgment, then a typed confirmation. Never use a typed
   confirmation for something harmless.

## States every screen must cover

- No device connected / waiting for the device
- Device in the wrong mode, with a guide to switch
- Unsupported device, OS or operation, with the reason
- Missing PC prerequisite, with a link to the Fix action in PC Setup
- In progress: determinate and indeterminate, long operations of 25 minutes or
  more, and Cancel where it's safe
- Failed, with a plain explanation, what was and wasn't changed, and next steps
- Recovery required
- Success, with verification evidence ("Readback matched · 23/23 partitions")
- Offline, using the cached manifest and catalog
- Standard vs Expert mode versions of the same screen

## Deliverables

1. Clickable prototype covering:
   - first run → PC Setup → connect phone → Home
   - Install OS (SP Flash path) end to end, including the backup gate and the
     keep/wipe decision
   - Rescue for "stuck on logo"
   - Identity restore from backup, and the Expert write of a different IMEI
     with the legal acknowledgment
   - Bootloader unlock
   - Collect support bundle
   - Toolkit update
2. Key screens in every state listed above, light and dark.
3. Component sheet:
   - device panel
   - mode badge, trust badge, status badge
   - checklist row
   - risky-write stepper
   - typed-confirmation dialog
   - pre-flight checklist
   - progress view
   - activity log drawer
   - Expert mode indicator
4. The PC Setup example screen with a Rockchip device added.

## Facts to respect (the hardware's limits)

- Writes happen in different phone modes: identity writes in Service (META),
  flashing in Flash (BROM/Preloader), bootloader changes in fastboot. The UI
  must guide the phone between modes, and some switches need the user to
  restart or unplug the phone.
- On Ubuntu Touch, entering Service mode needs a manual restart, and only IMEI
  records are supported.
- Downloads can be 1.5 GB or more, and device-image backups take a long time.
- Records live under `~/BraxDeviceToolkit/`, with one timestamped folder per
  operation. Backups are write-once and never overwritten.
- All downloads (OS builds, SP Flash Tool, drivers, toolkit updates) come only
  from `download.os-source.co`, which publishes `.md5`, `.sha256` and
  `.minisig` files for each one.
