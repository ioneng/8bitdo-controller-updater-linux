"""Command-line interface for 8BitDo Native Linux Firmware Updater."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from . import __version__
from .catalog import MODELS, lookup_by_fw_type
from .cloud import DEFAULT_CACHE_DIR, FirmwareRelease, download_firmware, fetch_firmware_list
from .manager import ConnectedController, perform_firmware_update, probe_connected_devices
from .protocol_v2 import parse_dat_file
from .udev_setup import UDEV_RULE_PATH, install_udev_rules, udev_rules_installed


def _cmd_models() -> int:
    print(f"{'Type':>4}  {'VID:PID':9}  {'Target':6}  {'V2 Flash':9}  Name")
    print("-" * 78)
    for m in sorted(MODELS, key=lambda x: (x.fw_type, x.target_pid)):
        v2 = "Yes" if m.v2_supported else "No (safe)"
        print(f"{m.fw_type:>4}  {m.vid:04x}:{m.pid:04x}  0x{m.target_pid:04x}  {v2:9}  {m.name}")
    return 0


def _cmd_status(include_beta: bool = False, check_online: bool = False) -> int:
    print(f"8BitDo Native Linux Firmware Updater v{__version__}")
    print(f"USB udev rules ({UDEV_RULE_PATH}): {'INSTALLED' if udev_rules_installed() else 'NOT INSTALLED'}")
    print()
    devices = probe_connected_devices()
    if not devices:
        print("No 8BitDo controllers, receivers, or bootloaders detected.")
        print("Tip: Connect via USB-C (or hold L1 + R1 while plugging in USB-C for bootloader mode 2dc8:3208).")
        return 0

    for idx, c in enumerate(devices, start=1):
        print(f"[{idx}] {c.display_name}")
        print(f"    USB:      {c.device.vid_pid} ({c.device.hidraw_path or 'no hidraw'}) — {c.mode_label}")
        if c.fw_type is not None:
            print(f"    FW Type:  {c.fw_type} (target PID 0x{c.target_pid:04x})")
        ver = f"V{c.installed_version}" if c.installed_version else "Unknown (connect in HID or Bootloader mode to read)"
        if c.installed_beta:
            ver += f" beta {c.installed_beta}"
        print(f"    Installed:{ver}")
        if c.probe_note:
            print(f"    Note:     {c.probe_note}")
        if check_online and c.fw_type is not None:
            try:
                rels = fetch_firmware_list(c.fw_type, include_beta=include_beta)
                if rels:
                    latest = rels[0]
                    print(f"    Latest:   {latest.display_version} ({latest.date}, {latest.file_size} B)")
            except Exception as exc:  # noqa: BLE001
                print(f"    Server:   Error checking updates: {exc}")
        print()
    return 0


def _cmd_check(fw_type: int | None, include_beta: bool) -> int:
    if fw_type is None:
        devices = probe_connected_devices()
        matched = [d for d in devices if d.fw_type is not None]
        if not matched:
            print("No connected 8BitDo device detected. Specify --type <ID> (see '8bitdo-fw-updater models').")
            return 1
        fw_type = matched[0].fw_type
        assert fw_type is not None

    model = lookup_by_fw_type(fw_type)
    label = f"{model.name} (Type {fw_type})" if model else f"Type {fw_type}"
    print(f"Querying official 8BitDo servers for {label} (beta={'on' if include_beta else 'off'})...")
    releases = fetch_firmware_list(fw_type, include_beta=include_beta)
    if not releases:
        print("No firmware releases returned by 8BitDo servers.")
        return 1

    print(f"\nFound {len(releases)} release(s):\n")
    for rel in releases:
        fmt = ".dat (V2)" if rel.is_dat else (".ufw (JieLi - unsupported)" if rel.is_ufw else Path(rel.file_path_name).suffix)
        print(f"  {rel.display_version:<18}  {rel.date:<12}  {rel.file_size:>7} B  [{fmt}]")
        if rel.readme:
            for line in rel.readme.splitlines()[:6]:
                if line.strip():
                    print(f"      {line.strip()}")
    return 0


def _select_release(releases: list[FirmwareRelease], requested_version: str | None) -> FirmwareRelease:
    if not releases:
        raise RuntimeError("No firmware releases available from 8BitDo server.")
    if not requested_version:
        return releases[0]
    norm = requested_version.strip().lstrip("vV")
    for rel in releases:
        if rel.version.lstrip("vV") == norm or rel.display_version.lstrip("vV").lower() == norm.lower():
            return rel
    avail = ", ".join(r.display_version for r in releases)
    raise RuntimeError(f"Requested version '{requested_version}' not found. Available: {avail}")


def _cmd_update(args: argparse.Namespace) -> int:
    devices = probe_connected_devices()
    if not devices:
        print("No 8BitDo controller or bootloader detected over USB.")
        print("Connect via USB-C or hold L1 + R1 while plugging in USB-C to enter bootloader mode (2dc8:3208).")
        return 1

    controller: ConnectedController = devices[0]
    print(f"Target device: {controller.display_name} ({controller.device.vid_pid}, {controller.mode_label})")

    if args.dat:
        dat_path = Path(args.dat).expanduser().resolve()
        if not dat_path.exists():
            print(f"Error: Firmware file not found: {dat_path}")
            return 1
        fw = parse_dat_file(dat_path)
        print(f"Local firmware: {dat_path.name} (V{fw.version_str}, target PID 0x{fw.pid:04x}, {fw.payload_len} B)")
    else:
        if controller.fw_type is None:
            print("Error: Cannot determine firmware Type ID for this device. Pass --dat <file.dat> or check 'models'.")
            return 1
        releases = fetch_firmware_list(controller.fw_type, include_beta=args.beta)
        rel = _select_release(releases, args.version)
        if not rel.is_dat:
            print(f"Error: Release {rel.display_version} uses unsupported format ({rel.file_path_name}).")
            return 1
        print(f"Selected release: {rel.display_version} ({rel.date}, {rel.file_size} B)")
        dat_path = download_firmware(rel, cache_dir=DEFAULT_CACHE_DIR)
        print(f"Cached at: {dat_path}")

    if not args.dry_run and not args.yes:
        reply = input("\nProceed with LIVE firmware flash? Keep USB cable connected! [y/N]: ").strip().lower()
        if reply not in ("y", "yes"):
            print("Cancelled.")
            return 0

    def on_log(msg: str) -> None:
        print(f"  {msg}")

    last_line = [""]

    def on_prog(pct: int, stage: str) -> None:
        line = f"[{pct:3d}%] {stage}"
        if line != last_line[0]:
            last_line[0] = line
            print(line)

    try:
        summary = perform_firmware_update(
            controller,
            dat_path,
            dry_run=args.dry_run,
            log_cb=on_log,
            progress_cb=on_prog,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"\n{'DRY RUN' if summary.dry_run else 'SUCCESS'}: "
        f"{summary.model_name} — V{summary.firmware_version} "
        f"(0x{summary.payload_len:x} B @ 0x{summary.des_address:08x}, {summary.chunks_total} chunks)"
    )
    return 0


def _cmd_install_udev(use_pkexec: bool = False) -> int:
    ok, msg = install_udev_rules(use_pkexec=use_pkexec)
    print(msg)
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="8bitdo-fw-updater",
        description="Native Linux GUI and CLI firmware updater for 8BitDo controllers and receivers.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="Launch the native PyQt6 graphical interface (default)")

    p_status = sub.add_parser("status", help="Show connected 8BitDo devices and installed firmware")
    p_status.add_argument("--online", action="store_true", help="Also query 8BitDo servers for latest firmware")
    p_status.add_argument("--beta", action="store_true", help="Include beta releases when using --online")

    p_check = sub.add_parser("check", help="List available firmware releases from 8BitDo servers")
    p_check.add_argument("--type", type=int, dest="fw_type", help="8BitDo firmware Type ID (e.g. 41 for Ultimate BT)")
    p_check.add_argument("--beta", action="store_true", help="Include beta firmware releases")

    p_upd = sub.add_parser("update", help="Download and flash (or dry-run verify) firmware")
    p_upd.add_argument("--version", help="Specific firmware version to install (e.g. 1.11)")
    p_upd.add_argument("--beta", action="store_true", help="Include beta firmware releases")
    p_upd.add_argument("--dat", help="Flash a local official .dat firmware file instead of downloading")
    p_upd.add_argument("--dry-run", action="store_true", help="Verify header, PID, CRC, and handshake without writing")
    p_upd.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt for live flashing")

    sub.add_parser("models", help="List known 8BitDo models, USB PIDs, and firmware Type IDs")

    p_udev = sub.add_parser("install-udev", help="Install /etc/udev/rules.d/71-8bitdo.rules for non-root USB access")
    p_udev.add_argument("--pkexec", action="store_true", help="Use graphical pkexec prompt instead of sudo")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "gui"

    if cmd == "gui":
        from .gui import run_gui

        return run_gui()
    if cmd == "models":
        return _cmd_models()
    if cmd == "status":
        return _cmd_status(include_beta=args.beta, check_online=args.online)
    if cmd == "check":
        return _cmd_check(args.fw_type, include_beta=args.beta)
    if cmd == "update":
        return _cmd_update(args)
    if cmd == "install-udev":
        return _cmd_install_udev(use_pkexec=args.pkexec)

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
