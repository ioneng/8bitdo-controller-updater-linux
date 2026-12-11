# 8BitDo Linux Firmware Updater (`8bitdo-fw-updater`)

Standalone native Linux GUI (PyQt6) and CLI firmware updater for **8BitDo** controllers and receivers (including **8BitDo Ultimate Bluetooth**, Ultimate 2.4g, Ultimate C / 2C, Pro 2, Lite 2, M30, Arcade Stick, and Receivers) — no Wine or Windows updater required.

> [!WARNING]
> **Experimental Software Disclaimer:** This is an unofficial, experimental third-party tool provided **"as is" without warranty of any kind**. Flashing controller firmware always carries inherent risk; the authors and contributors are **not responsible for any flash failure, bricked devices, hardware damage, or data loss**. Use at your own risk.
>
> **Hardware Testing Scope:** Live hardware flash testing has **only** been performed on the **8BitDo Ultimate Bluetooth Controller (`2dc8:6007` / bootloader `2dc8:3208`, firmware `V1.11`)** (the model owned by the author). All other listed 8BitDo controllers and receivers (Ultimate BT Receiver, Ultimate 2.4g, Ultimate C / 2C, Pro 2, Lite 2, M30, Arcade Stick, Retro Receivers, etc.) are implemented from the `UsbUpdateProcessV2` protocol and catalog metadata, and have **not** been flash-tested on physical hardware. Always run **Verify Only (Dry Run)** (`8bitdo-fw-updater update --dry-run`) first.

## Features

- **Native PyQt6 GUI & Desktop Menu Launcher** — auto-detects connected 8BitDo devices, lets you pick any firmware version (including optional Beta releases), read release notes, run a Dry Run verification, or flash a local `.dat` file.
- **Full Console CLI** — `status`, `check`, `update`, `models`, `install-udev`, and `gui`.
- **Direct Official 8BitDo Server Sync** — queries `dl.8bitdo.com:8080` (and optionally `beta.8bitdo.com:8080`) for version lists, changelogs, and official `.dat` firmware downloads cached in `~/.cache/8bitdo-fw-updater/`.
- **Native Linux `/dev/hidraw` `UsbUpdateProcessV2` Protocol** — verified against `8BitDoFirmwareUpdaterTools.dll` v2.52 and real `Ultimate BT V1.11` `.dat` firmware:
  - Strict `.dat` target PID vs bootloader PID (`cmd 0x08`) verification before erasing flash.
  - CRC-16/MODBUS (`0xA001`) per-packet checksums (`IS_NEW_PIDS` + `{0x3012, 0x3013, 0x6008}`) and per-4KB block CRC verification (`cmd 0xC3`) for `0x3018`/`0x301a`.
  - Fail-closed safety guard refusing unsupported Xbox / JieLi (`.ufw`) protocols.

## Installation

```bash
./install-desktop.sh
```

This installs:
- `~/.local/bin/8bitdo-fw-updater`
- `~/.local/share/applications/8bitdo-fw-updater.desktop` ("8BitDo Firmware Updater" in your application menu)

To enable non-root USB HID access (if not already installed):

```bash
8bitdo-fw-updater install-udev
```

## Usage

### GUI
Launch **8BitDo Firmware Updater** from your application menu, or run:

```bash
8bitdo-fw-updater
```

### CLI Commands

```bash
# Detect connected 8BitDo controllers / bootloaders and check installed firmware
8bitdo-fw-updater status --online

# List available firmware versions & release notes for Ultimate BT (Type 41)
8bitdo-fw-updater check --type 41
8bitdo-fw-updater check --type 41 --beta

# Dry-run verify (checks .dat header, PID match, CRC, and bootloader handshake without writing)
8bitdo-fw-updater update --dry-run

# Live update to latest (or a specific version)
8bitdo-fw-updater update
8bitdo-fw-updater update --version 1.11

# Flash a local official .dat file
8bitdo-fw-updater update --dat /path/to/firmware.dat

# Show supported model table
8bitdo-fw-updater models
```

## Entering Bootloader Mode (Ultimate Bluetooth)

If your controller is connected in XInput mode (`2dc8:6007` bound to Linux `xpad`), automatic software jump-to-bootloader may not trigger. To enter Bootloader Mode (`2dc8:3208`) manually:

1. Unplug the USB-C cable from the controller.
2. Turn the controller off (or switch the back toggle to Bluetooth).
3. Hold **L1 + R1** and plug in the USB-C cable until the top status LED flashes.
4. Click **Verify Only (Dry Run)** first to confirm bootloader handshake, then **Update Firmware**.

## Portable AppImage

Download the latest `8BitDo_Linux_Firmware_Updater-*-x86_64.AppImage` from **GitHub Releases**, or build it locally with `uv`:

```bash
./build-appimage.sh
./dist/8BitDo_Linux_Firmware_Updater-0.1.0-x86_64.AppImage
```
