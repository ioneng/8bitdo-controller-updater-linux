"""High-level device discovery, live probing, and update orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .catalog import (
    ModelSpec,
    VID_NINTENDO,
    lookup_by_target_pid,
    lookup_by_usb_pid,
)
from .hid_transport import (
    HidDeviceInfo,
    HidRawTransport,
    scan_8bitdo_devices,
    wait_for_bootloader,
)
from .protocol_v2 import (
    DatFirmware,
    FlashSummary,
    flash_v2_bootloader,
    inspect_bootloader,
    is_new_pid,
    parse_dat_file,
    query_runtime_version,
    send_jump_to_bootloader,
    uses_packet_crc,
    version_address_for_pid,
)


@dataclass
class ConnectedController:
    device: HidDeviceInfo
    model: ModelSpec | None
    target_pid: int | None
    installed_version: str | None
    installed_beta: int
    in_bootloader: bool
    mode_label: str
    probe_note: str = ""

    @property
    def display_name(self) -> str:
        if self.model:
            return self.model.name
        if self.in_bootloader and self.target_pid:
            return f"8BitDo Bootloader (Target PID 0x{self.target_pid:04x})"
        return self.device.product_name

    @property
    def fw_type(self) -> int | None:
        return self.model.fw_type if self.model else None


def probe_connected_devices() -> list[ConnectedController]:
    """Scan USB/hidraw devices, group by physical USB device, and probe live status."""
    raw_devices = scan_8bitdo_devices(include_switch_pro=True)
    grouped: dict[str, list[HidDeviceInfo]] = {}
    for d in raw_devices:
        grouped.setdefault(d.sysfs_usb_path, []).append(d)

    results: list[ConnectedController] = []
    for usb_path, ifaces in grouped.items():
        # Pick best interface: bootloader > report 0x81 > accessible hidraw > first
        ifaces.sort(
            key=lambda d: (
                not d.is_bootloader,
                not d.has_report81,
                not d.accessible,
                d.hidraw_path is None,
                d.interface_num if d.interface_num is not None else 99,
            )
        )
        dev = ifaces[0]
        model = dev.model
        target_pid = model.target_pid if model else None
        installed_ver: str | None = None
        installed_beta = 0
        note = ""

        if dev.is_bootloader:
            mode_label = "Bootloader Mode"
            if dev.hidraw_path and dev.accessible:
                try:
                    with HidRawTransport(dev.hidraw_path, dev.out_report_size, dev.uses_numbered_reports) as tr:
                        boot_info = inspect_bootloader(tr)
                    target_pid = boot_info.target_pid
                    model = boot_info.model or lookup_by_target_pid(target_pid)
                    installed_ver = boot_info.version_str
                except Exception as exc:  # noqa: BLE001
                    note = f"Bootloader probe warning: {exc}"
            elif dev.hidraw_path:
                note = "No read/write permission on hidraw node — install USB udev rules."
        elif dev.hidraw_path and dev.accessible:
            is_switch = dev.vid == VID_NINTENDO
            mode_label = "Switch Mode (USB HID)" if is_switch else "USB HID Mode"
            # Try probing accessible interfaces for version + sub-device hint
            for cand in [c for c in ifaces if c.hidraw_path and c.accessible]:
                try:
                    with HidRawTransport(cand.hidraw_path, cand.out_report_size, cand.uses_numbered_reports) as tr:
                        info = query_runtime_version(
                            tr,
                            uses_report81=(cand.has_report81 or (model.uses_report81_query if model else True)),
                            is_switch_mode=is_switch,
                        )
                    if info:
                        dev = cand
                        installed_ver = info.version_str
                        installed_beta = info.beta
                        if info.sub_hint is not None:
                            refined = lookup_by_usb_pid(dev.vid, dev.pid, sub_hint=info.sub_hint)
                            if refined:
                                model = refined
                                target_pid = refined.target_pid
                        break
                except Exception:  # noqa: BLE001
                    continue
        elif dev.hidraw_path:
            mode_label = "USB HID (Permission Denied)"
            note = f"Cannot access {dev.hidraw_path}. Click 'Install USB Rules' or run '8bitdo-fw-updater install-udev'."
        else:
            mode_label = "USB XInput Mode (No HID Node)"
            note = (
                "Bound to Linux xpad driver. Put controller into Bootloader Mode "
                "(unplug, hold L1 + R1, plug in USB-C) to flash firmware."
            )

        results.append(
            ConnectedController(
                device=dev,
                model=model,
                target_pid=target_pid,
                installed_version=installed_ver,
                installed_beta=installed_beta,
                in_bootloader=dev.is_bootloader,
                mode_label=mode_label,
                probe_note=note,
            )
        )

    return results


def perform_firmware_update(
    controller: ConnectedController,
    dat_path: Path,
    *,
    dry_run: bool = False,
    wait_boot_timeout_s: float = 25.0,
    log_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> FlashSummary:
    """Validate .dat image, transition to bootloader if needed, and flash via UsbUpdateProcessV2."""

    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    def prog(pct: int, stage: str) -> None:
        if progress_cb:
            progress_cb(pct, stage)

    prog(0, "Validating firmware .dat file...")
    fw: DatFirmware = parse_dat_file(dat_path)
    fw_model = lookup_by_target_pid(fw.pid)
    log(
        f"Loaded {dat_path.name}: target PID=0x{fw.pid:04x} "
        f"({fw_model.name if fw_model else 'Unknown'}), "
        f"version=V{fw.version_str}, size={fw.payload_len} bytes, "
        f"desAddress=0x{fw.des_address:08x}, CRC16=0x{fw.payload_crc16:04x}"
    )

    if controller.model is not None and not controller.model.v2_supported:
        raise RuntimeError(f"Unsupported model {controller.model.name}: {controller.model.unsupported_reason}")

    if controller.target_pid is not None and fw.pid != controller.target_pid:
        raise ValueError(
            f"Firmware PID mismatch: connected device is 0x{controller.target_pid:04x} "
            f"({controller.display_name}), but {dat_path.name} is for 0x{fw.pid:04x}."
        )

    # Already in bootloader mode -> run full bootloader inspection & flash (or dry-run handshake)
    if controller.in_bootloader:
        if not controller.device.hidraw_path or not controller.device.accessible:
            raise PermissionError(
                f"Bootloader {controller.device.vid_pid} is not accessible. Install USB udev rules and reconnect."
            )
        with HidRawTransport(
            controller.device.hidraw_path,
            controller.device.out_report_size,
            controller.device.uses_numbered_reports,
        ) as tr:
            return flash_v2_bootloader(tr, fw, dry_run=dry_run, log_cb=log_cb, progress_cb=progress_cb)

    # Dry run when controller is in runtime mode: validate without forcing a bootloader reboot
    if dry_run:
        pid = controller.target_pid or fw.pid
        if not is_new_pid(pid) and not uses_packet_crc(pid):
            raise RuntimeError(
                f"PID 0x{pid:04x} uses legacy non-V2-new XOR metadata flashing (fail-closed)."
            )
        ver_addr = version_address_for_pid(pid)
        prog(100, "Dry run verification complete (runtime mode).")
        log(
            "DRY RUN PASSED: Firmware header, PID match, payload size, and CRC-16 checks succeeded. "
            "No reboot or flash erase performed."
        )
        return FlashSummary(
            target_pid=pid,
            model_name=controller.display_name,
            firmware_version=fw.version_str,
            des_address=fw.des_address,
            payload_len=fw.payload_len,
            chunks_total=fw.total_chunks,
            crc_enabled=uses_packet_crc(pid),
            block_crc_verified=pid in (0x3018, 0x301A),
            version_address=ver_addr,
            dry_run=True,
        )

    # Live flash from runtime mode: attempt software jump-to-bootloader, then wait for bootloader hidraw
    boot_dev: HidDeviceInfo | None = None
    if controller.device.hidraw_path and controller.device.accessible:
        prog(1, "Requesting bootloader mode...")
        log(f"Sending jump-to-bootloader command to {controller.device.vid_pid} ({controller.device.hidraw_path})...")
        try:
            with HidRawTransport(
                controller.device.hidraw_path,
                controller.device.out_report_size,
                controller.device.uses_numbered_reports,
            ) as tr:
                send_jump_to_bootloader(
                    tr,
                    uses_report81=(
                        controller.device.has_report81
                        or (controller.model.uses_report81_query if controller.model else True)
                    ),
                    is_switch_mode=(controller.device.vid == VID_NINTENDO),
                )
        except OSError as exc:
            log(f"Software jump-to-bootloader returned: {exc}")

        boot_dev = wait_for_bootloader(timeout_s=5.0)

    if boot_dev is None:
        instructions = (
            controller.model.boot_instructions
            if controller.model
            else "Unplug USB, hold L1 + R1 (or PAIR), then plug USB back in until the LED flashes."
        )
        prog(1, "Waiting for bootloader mode (hold L1 + R1 + plug USB)...")
        log(f"Waiting up to {int(wait_boot_timeout_s)}s for 8BitDo bootloader (2dc8:3208)...")
        log(f"Manual bootloader instructions: {instructions}")
        boot_dev = wait_for_bootloader(timeout_s=wait_boot_timeout_s)

    if boot_dev is None or not boot_dev.hidraw_path:
        raise TimeoutError(
            "Timed out waiting for 8BitDo bootloader device (2dc8:3208). "
            "Put the controller into bootloader mode (hold L1 + R1 while connecting USB-C) and try again."
        )

    log(f"Connected to bootloader {boot_dev.vid_pid} on {boot_dev.hidraw_path}.")
    with HidRawTransport(boot_dev.hidraw_path, boot_dev.out_report_size, boot_dev.uses_numbered_reports) as tr:
        return flash_v2_bootloader(tr, fw, dry_run=False, log_cb=log_cb, progress_cb=progress_cb)
