"""Pure-Linux /dev/hidraw and sysfs USB transport for 8BitDo devices."""

from __future__ import annotations

from dataclasses import dataclass
import errno
import os
from pathlib import Path
import select
import time

from .catalog import (
    BOOTLOADER_VID_PIDS,
    ModelSpec,
    VID_8BITDO,
    VID_NINTENDO,
    is_bootloader_vid_pid,
    lookup_by_usb_pid,
)


@dataclass
class HidDeviceInfo:
    vid: int
    pid: int
    hidraw_path: str | None
    sysfs_usb_path: str
    product_name: str
    manufacturer: str
    interface_num: int | None
    accessible: bool
    is_bootloader: bool
    model: ModelSpec | None
    report_ids: tuple[int, ...] = ()
    out_report_size: int = 64

    @property
    def vid_pid(self) -> str:
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def has_report81(self) -> bool:
        return 0x81 in self.report_ids

    @property
    def uses_numbered_reports(self) -> bool:
        return bool(self.report_ids)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _parse_hex_u16(text: str) -> int | None:
    try:
        return int(text.strip(), 16)
    except (ValueError, AttributeError):
        return None


def _parse_hid_report_descriptor(raw: bytes) -> tuple[tuple[int, ...], int]:
    """Minimal HID report descriptor scanner to extract Report IDs and max output size."""
    report_ids: list[int] = []
    report_size = 0
    report_count = 0
    max_out_bytes = 0
    i = 0
    n = len(raw)
    while i < n:
        prefix = raw[i]
        if prefix == 0xFE:  # Long item
            if i + 2 >= n:
                break
            i += 3 + raw[i + 1]
            continue
        size_code = prefix & 0x03
        item_size = 4 if size_code == 3 else size_code
        item_type = (prefix >> 2) & 0x03
        item_tag = (prefix >> 4) & 0x0F
        if i + 1 + item_size > n:
            break
        val = int.from_bytes(raw[i + 1 : i + 1 + item_size], "little") if item_size else 0
        if item_type == 1:  # Global
            if item_tag == 7:  # Report Size
                report_size = val
            elif item_tag == 8:  # Report ID
                if val not in report_ids:
                    report_ids.append(val)
            elif item_tag == 9:  # Report Count
                report_count = val
        elif item_type == 0:  # Main
            if item_tag == 9:  # Output
                bits = report_size * report_count
                if bits > 0:
                    out_bytes = (bits + 7) // 8
                    if out_bytes > max_out_bytes:
                        max_out_bytes = out_bytes
        i += 1 + item_size
    return tuple(report_ids), (max_out_bytes or 64)


def _find_usb_parent(start: Path) -> tuple[Path | None, int | None]:
    """Walk sysfs upward from a hidraw device to find its USB device dir and interface number."""
    iface_num: int | None = None
    cur = start.resolve()
    for _ in range(8):
        if iface_num is None and (cur / "bInterfaceNumber").exists():
            try:
                iface_num = int(_read_text(cur / "bInterfaceNumber"), 16)
            except ValueError:
                pass
        if (cur / "idVendor").exists() and (cur / "idProduct").exists():
            return cur, iface_num
        if cur.parent == cur:
            break
        cur = cur.parent
    return None, iface_num


def scan_8bitdo_devices(include_switch_pro: bool = False) -> list[HidDeviceInfo]:
    """Enumerate connected 8BitDo controllers, receivers, and bootloaders via hidraw + sysfs USB."""
    devices: list[HidDeviceInfo] = []
    seen_usb_paths: set[str] = set()

    # 1. Scan /sys/class/hidraw/hidraw*
    hidraw_root = Path("/sys/class/hidraw")
    if hidraw_root.exists():
        for entry in sorted(hidraw_root.iterdir(), key=lambda p: p.name):
            dev_link = entry / "device"
            if not dev_link.exists():
                continue
            usb_dir, iface_num = _find_usb_parent(dev_link)
            if usb_dir is None:
                continue
            vid = _parse_hex_u16(_read_text(usb_dir / "idVendor"))
            pid = _parse_hex_u16(_read_text(usb_dir / "idProduct"))
            if vid is None or pid is None:
                continue

            is_boot = is_bootloader_vid_pid(vid, pid)
            is_8bitdo = vid == VID_8BITDO
            is_switch_8bitdo = (
                include_switch_pro
                and vid == VID_NINTENDO
                and pid == 0x2009
                and "8bitdo" in (_read_text(usb_dir / "manufacturer") + " " + _read_text(usb_dir / "product")).lower()
            )
            if not (is_8bitdo or is_boot or is_switch_8bitdo):
                continue

            hidraw_node = f"/dev/{entry.name}"
            accessible = os.access(hidraw_node, os.R_OK | os.W_OK)
            desc_path = dev_link / "report_descriptor"
            report_ids: tuple[int, ...] = ()
            out_size = 64
            try:
                if desc_path.exists():
                    report_ids, out_size = _parse_hid_report_descriptor(desc_path.read_bytes())
            except OSError:
                pass

            model = None if is_boot else lookup_by_usb_pid(vid, pid)
            usb_path_str = str(usb_dir)
            seen_usb_paths.add(usb_path_str)
            devices.append(
                HidDeviceInfo(
                    vid=vid,
                    pid=pid,
                    hidraw_path=hidraw_node,
                    sysfs_usb_path=usb_path_str,
                    product_name=_read_text(usb_dir / "product") or (model.name if model else f"8BitDo {vid:04x}:{pid:04x}"),
                    manufacturer=_read_text(usb_dir / "manufacturer") or "8BitDo",
                    interface_num=iface_num,
                    accessible=accessible,
                    is_bootloader=is_boot,
                    model=model,
                    report_ids=report_ids,
                    out_report_size=out_size,
                )
            )

    # 2. Also scan /sys/bus/usb/devices/* for 8BitDo USB devices without hidraw (e.g., XInput mode bound to xpad)
    usb_root = Path("/sys/bus/usb/devices")
    if usb_root.exists():
        for usb_dir in sorted(usb_root.iterdir(), key=lambda p: p.name):
            if not (usb_dir / "idVendor").exists() or not (usb_dir / "idProduct").exists():
                continue
            resolved = str(usb_dir.resolve())
            if resolved in seen_usb_paths:
                continue
            vid = _parse_hex_u16(_read_text(usb_dir / "idVendor"))
            pid = _parse_hex_u16(_read_text(usb_dir / "idProduct"))
            if vid is None or pid is None:
                continue
            is_boot = is_bootloader_vid_pid(vid, pid)
            if not (vid == VID_8BITDO or is_boot):
                continue
            model = None if is_boot else lookup_by_usb_pid(vid, pid)
            devices.append(
                HidDeviceInfo(
                    vid=vid,
                    pid=pid,
                    hidraw_path=None,
                    sysfs_usb_path=resolved,
                    product_name=_read_text(usb_dir / "product") or (model.name if model else f"8BitDo {vid:04x}:{pid:04x}"),
                    manufacturer=_read_text(usb_dir / "manufacturer") or "8BitDo",
                    interface_num=None,
                    accessible=False,
                    is_bootloader=is_boot,
                    model=model,
                )
            )

    # Prefer bootloader devices first, then hidraw-accessible devices, then lower interface_num
    devices.sort(
        key=lambda d: (
            not d.is_bootloader,
            d.hidraw_path is None,
            not d.accessible,
            d.interface_num if d.interface_num is not None else 99,
            d.vid,
            d.pid,
        )
    )
    return devices


def pick_best_hidraw(devices: list[HidDeviceInfo], vid: int, pid: int, prefer_report81: bool = False) -> HidDeviceInfo | None:
    """Select the best hidraw interface for a given VID:PID."""
    candidates = [d for d in devices if d.vid == vid and d.pid == pid and d.hidraw_path]
    if not candidates:
        return None
    if prefer_report81:
        r81 = [d for d in candidates if d.has_report81]
        if r81:
            return r81[0]
    return candidates[0]


def wait_for_bootloader(timeout_s: float = 15.0, poll_interval: float = 0.25) -> HidDeviceInfo | None:
    """Poll until an accessible 8BitDo bootloader hidraw device appears."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for dev in scan_8bitdo_devices():
            if dev.is_bootloader and dev.hidraw_path and dev.accessible:
                return dev
        time.sleep(poll_interval)
    return None


class HidRawTransport:
    """Simple blocking/timeout read-write wrapper over a Linux /dev/hidrawN node."""

    def __init__(self, path: str, out_report_size: int = 64, uses_numbered_reports: bool = False) -> None:
        self.path = path
        self.out_report_size = out_report_size
        self.uses_numbered_reports = uses_numbered_reports
        self._fd: int | None = None

    def open(self) -> None:
        if self._fd is not None:
            return
        try:
            self._fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError as exc:
            raise PermissionError(
                f"Permission denied opening {self.path}. Install USB udev rules (8bitdo-fw-updater install-udev) and reconnect."
            ) from exc

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def __enter__(self) -> HidRawTransport:
        self.open()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def flush_input(self, max_packets: int = 16) -> None:
        if self._fd is None:
            return
        for _ in range(max_packets):
            r, _, _ = select.select([self._fd], [], [], 0.005)
            if not r:
                break
            try:
                os.read(self._fd, 128)
            except OSError:
                break

    def write_raw(self, data: bytes) -> int:
        if self._fd is None:
            raise RuntimeError("HID transport is not open")
        return os.write(self._fd, data)

    def write_boot_packet(self, payload: bytes, report_id: int = 0x00) -> int:
        """Write a bootloader HID report, prepending Report ID and zero-padding to report size."""
        padded = payload[: self.out_report_size].ljust(self.out_report_size, b"\x00")
        frame = bytes([report_id]) + padded
        return self.write_raw(frame)

    def read_packet(self, timeout_s: float = 1.0, size: int = 64) -> bytes | None:
        if self._fd is None:
            raise RuntimeError("HID transport is not open")
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            r, _, _ = select.select([self._fd], [], [], min(remaining, 0.1))
            if not r:
                continue
            try:
                data = os.read(self._fd, max(size, 65))
                if data:
                    return data
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    continue
                raise
