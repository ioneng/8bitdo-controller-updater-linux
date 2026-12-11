"""8BitDo UsbUpdateProcessV2 bootloader protocol, .dat parser, and runtime HID queries.

Verified against 8BitDoFirmwareUpdaterTools.dll (v2.52) and real Ultimate BT V1.11 .dat firmware.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct
import time
from typing import Callable, Protocol

from .catalog import (
    BLOCK_CRC_VERIFY_PIDS,
    EXTRA_CRC_PIDS,
    IS_NEW_PIDS,
    ModelSpec,
    lookup_by_target_pid,
    version_address_for_pid,
)

# 28-byte little-endian .dat header: <7I
DAT_HEADER_FMT = "<7I"
DAT_HEADER_SIZE = 28

# Bootloader command opcodes (from 8BitDoFirmwareUpdaterTools.dll)
CMD_WRITE_META = 0x02  # Write version / metadata (flag == 0)
CMD_WRITE_DATA = 0x03  # Write firmware payload chunks (flag == 1)
CMD_ERASE = 0x04       # Erase flash region
CMD_READ = 0x05        # Read flash region
CMD_REBOOT = 0x07      # Finish & reboot to application firmware
CMD_GET_PID = 0x08     # Query bootloader target PID (u16 LE at resp[18:20])
CMD_GET_INFO = 0xC0    # Query 44-byte bootloader info struct
CMD_CRC_BLOCK = 0xC3   # Compute CRC-16/MODBUS of a 4096-byte flash block (0x3018 / 0x301a)

WRITE_CHUNK_SIZE = 0x2E  # 46 bytes max payload per HID write packet (17 + 46 = 63 bytes)
CRC_BLOCK_SIZE = 0x1000  # 4096 bytes per verify block

# Runtime HID query / jump-to-boot commands (from DinputHid / Switch .cctor)
CMD_NEW_VERSION = bytes([0x81, 0x05, 0x00, 0x21, 0x01, 0x00]) + b"\x00" * 58
CMD_NEW_JUMP_BOOT = bytes([0x81, 0x05, 0x00, 0x51, 0x00, 0x00]) + b"\x00" * 58
CMD_LEGACY_VERSION = bytes([0x05, 0x00, 0x21, 0x01, 0x00, 0x00])
CMD_LEGACY_JUMP_BOOT = bytes([0x05, 0x00, 0x50, 0x01, 0x00, 0x00])
CMD_SWITCH_VERSION = bytes([0x01, 0x66, 0xAA, 0x00, 0x21, 0x01]) + b"\x00" * 58
CMD_SWITCH_JUMP_BOOT = bytes([0x01, 0x66, 0xAA, 0x00, 0x50, 0x01]) + b"\x00" * 58

# Legacy 16-entry XOR table at 0x101ccaa0 for non-is_new_pid metadata block
LEGACY_XOR_TABLE: tuple[int, ...] = (
    0x186976E5, 0xCAC67ACD, 0x38F27FEE, 0x0A4948F1,
    0xD0859AE1, 0xE5457A30, 0x217C1783, 0xB61DDFA9,
    0x92BD03F0, 0x5573C6ED, 0x57D8845B, 0x827197AC,
    0xB91901C9, 0x3917EDFE, 0xBCD6344F, 0xCF9E23B5,
)


class PacketTransport(Protocol):
    """Minimal transport interface (implemented by HidRawTransport and test fakes)."""

    def flush_input(self, max_packets: int = 16) -> None: ...
    def write_raw(self, data: bytes) -> int: ...
    def write_boot_packet(self, payload: bytes, report_id: int = 0x00) -> int: ...
    def read_packet(self, timeout_s: float = 1.0, size: int = 64) -> bytes | None: ...


def crc16_modbus(data: bytes) -> int:
    """Standard CRC-16/MODBUS (init=0xFFFF, reflected poly=0xA001, xorout=0x0000).

    Matches 8BitDoFirmwareUpdaterTools.dll function at 0x10009b70 (table 0x101aee94).
    """
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def uses_packet_crc(target_pid: int) -> bool:
    return target_pid in IS_NEW_PIDS or target_pid in EXTRA_CRC_PIDS


def is_new_pid(target_pid: int) -> bool:
    return target_pid in IS_NEW_PIDS


@dataclass(frozen=True)
class DatFirmware:
    path: Path | None
    version_int: int
    des_address: int
    payload_len: int
    pid: int
    file_offset: int
    reserved5: int
    reserved6: int
    payload: bytes

    @property
    def version_str(self) -> str:
        return f"{self.version_int / 100.0:.2f}"

    @property
    def total_chunks(self) -> int:
        return (self.payload_len + WRITE_CHUNK_SIZE - 1) // WRITE_CHUNK_SIZE

    @property
    def payload_crc16(self) -> int:
        return crc16_modbus(self.payload)


def parse_dat_bytes(raw: bytes, path: Path | None = None) -> DatFirmware:
    """Parse and validate an official 8BitDo .dat firmware image."""
    if len(raw) < DAT_HEADER_SIZE:
        raise ValueError(f"Firmware file too small ({len(raw)} bytes; minimum {DAT_HEADER_SIZE} bytes)")
    ver, des_addr, payload_len, pid, file_offset, r5, r6 = struct.unpack_from(DAT_HEADER_FMT, raw, 0)
    if payload_len == 0:
        raise ValueError("Firmware .dat header has zero payload_len")
    if pid == 0 or pid > 0xFFFF:
        raise ValueError(f"Firmware .dat header has invalid target PID: 0x{pid:x}")
    data_start = DAT_HEADER_SIZE + file_offset
    data_end = data_start + payload_len
    if data_end > len(raw):
        raise ValueError(
            f"Firmware .dat payload truncated: header requires bytes [{data_start}:{data_end}], "
            f"file only has {len(raw)} bytes"
        )
    payload = raw[data_start:data_end]
    return DatFirmware(
        path=path,
        version_int=ver,
        des_address=des_addr,
        payload_len=payload_len,
        pid=pid,
        file_offset=file_offset,
        reserved5=r5,
        reserved6=r6,
        payload=payload,
    )


def parse_dat_file(path: Path) -> DatFirmware:
    return parse_dat_bytes(path.read_bytes(), path=path)


def build_v2_packet(
    cmd: int,
    *,
    buf: bytes | None = None,
    buf_len: int | None = None,
    addr: int = 0,
    total_len: int = 0,
    target_pid: int = 0,
    force_crc: bool | None = None,
) -> bytes:
    """Build exact UsbUpdateProcessV2 packet matching 0x100091c0 in 8BitDoFirmwareUpdaterTools.dll.

    Packet layout (17 + copied_len bytes, max 63 bytes before Report ID):
      [0]     = 0x05
      [1:3]   = cmd (u16 LE)
      [3:5]   = 0x0000
      [5:7]   = clamped_len (u16 LE: min(buf_len, 0x2e))
      [7:9]   = crc16_modbus(copied_buf) if crc_enabled else 0x0000
      [9:13]  = total_len (u32 LE)
      [13:17] = addr (u32 LE)
      [17:]   = copied_buf (up to 46 bytes)
    """
    if buf is not None:
        raw_len = len(buf) if buf_len is None else buf_len
        clamped_len = min(raw_len, WRITE_CHUNK_SIZE)
        copied = buf[:clamped_len]
    else:
        clamped_len = min(buf_len or 0, WRITE_CHUNK_SIZE)
        copied = b""

    crc_on = uses_packet_crc(target_pid) if force_crc is None else force_crc
    crc_val = crc16_modbus(copied) if crc_on else 0
    len_and_crc = (crc_val << 16) | (clamped_len & 0xFFFF)

    header = struct.pack(
        "<BHHIII",
        0x05,
        cmd & 0xFFFF,
        0x0000,
        len_and_crc,
        total_len & 0xFFFFFFFF,
        addr & 0xFFFFFFFF,
    )
    return header + copied


def normalize_boot_response(raw: bytes) -> bytes:
    """Normalize Linux hidraw vs Windows HID ReadFile buffer into canonical 65-byte layout.

    On Windows (ReadFile with Report ID 0x00), resp[0:6] is [0x00, 0x05, 0x00, 0x00, cmd_lo, cmd_hi]
    and payload starts at resp[18].
    On Linux hidraw (unnumbered reports), raw[0:5] is [0x05, 0x00, 0x00, cmd_lo, cmd_hi]
    and payload starts at raw[17]. Prepending 0x00 aligns both identically!
    """
    if not raw:
        return b""
    if len(raw) >= 5 and raw[0] == 0x05 and raw[1] == 0x00 and raw[2] == 0x00:
        return b"\x00" + raw
    return raw


def _resp_matches(resp: bytes, expected_cmd: int) -> bool:
    norm = normalize_boot_response(resp)
    if len(norm) < 6:
        return False
    return (
        norm[0] == 0x00
        and norm[1] == 0x05
        and norm[2] == 0x00
        and norm[3] == 0x00
        and struct.unpack_from("<H", norm, 4)[0] == (expected_cmd & 0xFFFF)
    )


def _send_and_expect(
    transport: PacketTransport,
    packet: bytes,
    expected_cmd: int,
    *,
    timeout_s: float = 2.0,
    retries: int = 5,
) -> bytes:
    last_raw: bytes | None = None
    for attempt in range(retries):
        transport.write_boot_packet(packet, report_id=0x00)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            raw = transport.read_packet(timeout_s=min(0.4, max(0.05, deadline - time.monotonic())))
            if raw is None:
                continue
            last_raw = raw
            if _resp_matches(raw, expected_cmd):
                return normalize_boot_response(raw)
        if attempt + 1 < retries:
            time.sleep(0.05)
    hex_last = last_raw[:24].hex() if last_raw else "none"
    raise TimeoutError(
        f"Bootloader did not acknowledge cmd 0x{expected_cmd:02x} after {retries} attempts (last response: {hex_last})"
    )


@dataclass(frozen=True)
class RuntimeDeviceInfo:
    version_str: str
    version_int: int
    beta: int
    sub_hint: int | None = None
    protocol: str = "report81"


def query_runtime_version(transport: PacketTransport, uses_report81: bool = True, is_switch_mode: bool = False) -> RuntimeDeviceInfo | None:
    """Query connected runtime controller firmware version over HID."""
    transport.flush_input()

    if is_switch_mode:
        try:
            transport.write_raw(CMD_SWITCH_VERSION)
            resp = transport.read_packet(timeout_s=0.6)
            if resp and len(resp) >= 9 and resp[1] == 0x66:
                ver_int = resp[6] | (resp[7] << 8)
                beta = resp[8]
                if 0 < ver_int < 9999:
                    return RuntimeDeviceInfo(
                        version_str=f"{ver_int / 100.0:.2f}",
                        version_int=ver_int,
                        beta=beta,
                        protocol="switch",
                    )
        except OSError:
            pass
        return None

    # Try Report ID 0x81 query first for modern controllers
    if uses_report81:
        try:
            transport.write_raw(CMD_NEW_VERSION)
            for _ in range(4):
                resp = transport.read_packet(timeout_s=0.35)
                if not resp:
                    break
                # Report 0x81 response: [0x81, 0x05, ver_lo, ver_hi, beta, ..., sub_lo, sub_hi]
                if len(resp) >= 5 and resp[0] in (0x81, 0x05):
                    off = 2 if resp[0] == 0x81 else 1
                    ver_int = resp[off] | (resp[off + 1] << 8)
                    beta = resp[off + 2]
                    sub_hint = resp[off + 4] if len(resp) > off + 4 else None
                    if 0 < ver_int < 9999:
                        return RuntimeDeviceInfo(
                            version_str=f"{ver_int / 100.0:.2f}",
                            version_int=ver_int,
                            beta=beta,
                            sub_hint=sub_hint,
                            protocol="report81",
                        )
        except OSError:
            pass

    # Fallback: legacy DInput Report ID 0x00 query
    try:
        transport.write_boot_packet(CMD_LEGACY_VERSION, report_id=0x00)
        for _ in range(3):
            resp = transport.read_packet(timeout_s=0.35)
            if not resp:
                break
            if len(resp) >= 4 and resp[0] == 0x05:
                ver_int = resp[1] | (resp[2] << 8)
                beta = resp[3]
                if 0 < ver_int < 9999:
                    return RuntimeDeviceInfo(
                        version_str=f"{ver_int / 100.0:.2f}",
                        version_int=ver_int,
                        beta=beta,
                        protocol="legacy",
                    )
    except OSError:
        pass
    return None


def send_jump_to_bootloader(transport: PacketTransport, uses_report81: bool = True, is_switch_mode: bool = False) -> bool:
    """Attempt software jump from runtime mode into bootloader mode (2dc8:3208)."""
    sent = False
    if is_switch_mode:
        try:
            transport.write_raw(CMD_SWITCH_JUMP_BOOT)
            return True
        except OSError:
            return False

    if uses_report81:
        try:
            transport.write_raw(CMD_NEW_JUMP_BOOT)
            sent = True
        except OSError:
            pass
    try:
        transport.write_boot_packet(CMD_LEGACY_JUMP_BOOT, report_id=0x00)
        sent = True
    except OSError:
        pass
    return sent


@dataclass(frozen=True)
class BootloaderInfo:
    target_pid: int
    version_int: int | None
    version_str: str | None
    info_ver_addr: int | None
    info_meta_addr: int | None
    model: ModelSpec | None


def query_bootloader_pid(transport: PacketTransport) -> int:
    """Query bootloader target PID via cmd 0x08 (0x1000bfaa..0x1000c091)."""
    transport.flush_input()
    pkt = build_v2_packet(CMD_GET_PID, buf=None, buf_len=2, addr=0, total_len=2, force_crc=False)
    norm = _send_and_expect(transport, pkt, CMD_GET_PID, timeout_s=1.0, retries=6)
    if len(norm) < 20:
        raise RuntimeError(f"Bootloader PID response too short ({len(norm)} bytes)")
    return struct.unpack_from("<H", norm, 18)[0]


def query_bootloader_info(transport: PacketTransport, target_pid: int) -> tuple[int | None, int | None]:
    """Query 44-byte bootloader info struct via cmd 0xC0 (0x1000c3ae..0x1000c42a)."""
    pkt = build_v2_packet(CMD_GET_INFO, buf=None, buf_len=0x2C, addr=0, total_len=0x2C, target_pid=target_pid)
    try:
        norm = _send_and_expect(transport, pkt, CMD_GET_INFO, timeout_s=0.4, retries=2)
    except TimeoutError:
        return None, None
    # Boot info payload starts at norm[18:62] (44 bytes).
    # In DLL, 0x101d5a08..0x101d5a34 holds 44 bytes:
    #   offset 0x24 (36) -> 0x101d5a2c (meta_addr)
    #   offset 0x28 (40) -> 0x101d5a30 (ver_addr)
    if len(norm) >= 18 + 44:
        meta_addr, ver_addr = struct.unpack_from("<II", norm, 18 + 0x24)
        return (meta_addr or None), (ver_addr or None)
    return None, None


def read_bootloader_memory(transport: PacketTransport, addr: int, length: int, target_pid: int) -> bytes:
    """Read up to 46 bytes from bootloader flash via cmd 0x05 (0x10009290)."""
    pkt = build_v2_packet(CMD_READ, buf=None, buf_len=length, addr=addr, total_len=length, target_pid=target_pid)
    norm = _send_and_expect(transport, pkt, CMD_READ, timeout_s=1.0, retries=5)
    clamped = min(length, WRITE_CHUNK_SIZE)
    return norm[18 : 18 + clamped]


def inspect_bootloader(transport: PacketTransport) -> BootloaderInfo:
    """Read target PID, bootloader info struct, and current firmware version from bootloader."""
    target_pid = query_bootloader_pid(transport)
    model = lookup_by_target_pid(target_pid)
    if is_new_pid(target_pid):
        meta_addr, info_ver_addr = None, None
    else:
        meta_addr, info_ver_addr = query_bootloader_info(transport, target_pid)
    ver_addr = version_address_for_pid(target_pid, info_ver_addr)

    version_int: int | None = None
    version_str: str | None = None
    try:
        raw_ver = read_bootloader_memory(transport, ver_addr, 4, target_pid)
        if len(raw_ver) == 4:
            val = struct.unpack_from("<H", raw_ver, 0)[0]
            if 0 < val < 9999:
                version_int = val
                version_str = f"{val / 100.0:.2f}"
    except (TimeoutError, OSError):
        pass

    return BootloaderInfo(
        target_pid=target_pid,
        version_int=version_int,
        version_str=version_str,
        info_ver_addr=info_ver_addr,
        info_meta_addr=meta_addr,
        model=model,
    )


def build_erase_packet(addr: int, length: int, target_pid: int) -> bytes:
    """Build cmd 0x04 erase packet matching 0x10009e70."""
    return build_v2_packet(CMD_ERASE, buf=None, buf_len=0, addr=addr, total_len=length, target_pid=target_pid)


def build_write_packet(chunk: bytes, addr: int, total_len: int, target_pid: int, is_data: bool = True) -> bytes:
    """Build cmd 0x03 (firmware data) or cmd 0x02 (version/metadata) packet matching 0x1000a040."""
    cmd = CMD_WRITE_DATA if is_data else CMD_WRITE_META
    return build_v2_packet(cmd, buf=chunk, buf_len=len(chunk), addr=addr, total_len=total_len, target_pid=target_pid)


def build_crc_verify_packet(block_addr: int, base_addr: int, target_pid: int, block_len: int = CRC_BLOCK_SIZE) -> bytes:
    """Build cmd 0xC3 4KB block CRC verification packet matching 0x1000cccd..0x1000cd0f."""
    payload = struct.pack("<III", block_addr, block_len, 0)
    return build_v2_packet(
        CMD_CRC_BLOCK,
        buf=payload,
        buf_len=len(payload),
        addr=base_addr,
        total_len=len(payload),
        target_pid=target_pid,
    )


def build_reboot_packet(target_pid: int) -> bytes:
    """Build cmd 0x07 reboot packet matching 0x1000a0e0."""
    return build_v2_packet(CMD_REBOOT, buf=None, buf_len=0, addr=0, total_len=0, target_pid=target_pid)


@dataclass(frozen=True)
class FlashSummary:
    target_pid: int
    model_name: str
    firmware_version: str
    des_address: int
    payload_len: int
    chunks_total: int
    crc_enabled: bool
    block_crc_verified: bool
    version_address: int
    dry_run: bool


def flash_v2_bootloader(
    transport: PacketTransport,
    firmware: DatFirmware,
    *,
    dry_run: bool = False,
    log_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> FlashSummary:
    """Execute the full UsbUpdateProcessV2 flash sequence on an open bootloader HID transport."""

    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    def prog(pct: int, stage: str) -> None:
        if progress_cb:
            progress_cb(pct, stage)

    prog(0, "Inspecting bootloader...")
    boot_info = inspect_bootloader(transport)
    target_pid = boot_info.target_pid
    model = boot_info.model
    model_name = model.name if model else f"8BitDo PID 0x{target_pid:04x}"
    log(
        f"Bootloader detected: target PID=0x{target_pid:04x} ({model_name}), "
        f"current FW={boot_info.version_str or 'unknown'}"
    )

    # Safety check 1: model allowlist / fail-closed check
    if model is not None and not model.v2_supported:
        raise RuntimeError(
            f"Refusing to flash {model.name} (PID 0x{target_pid:04x}): {model.unsupported_reason}"
        )

    # Safety check 2: strict .dat PID == bootloader PID match (identical to DLL 'gamepad_type != pid')
    if firmware.pid != target_pid:
        raise ValueError(
            f"Firmware PID mismatch! Bootloader reports 0x{target_pid:04x} ({model_name}), "
            f"but firmware file targets 0x{firmware.pid:04x}. Aborting to prevent bricking."
        )

    crc_on = uses_packet_crc(target_pid)
    new_pid = is_new_pid(target_pid)
    do_block_crc = target_pid in BLOCK_CRC_VERIFY_PIDS
    ver_addr = version_address_for_pid(target_pid, boot_info.info_ver_addr)

    log(
        f"Firmware verified: V{firmware.version_str} (ver_int={firmware.version_int}), "
        f"len=0x{firmware.payload_len:x} ({firmware.payload_len} B), "
        f"desAddress=0x{firmware.des_address:08x}, chunks={firmware.total_chunks}, "
        f"packet_crc={'ON' if crc_on else 'OFF'}, ver_addr=0x{ver_addr:08x}"
    )

    if not new_pid and target_pid not in EXTRA_CRC_PIDS:
        raise RuntimeError(
            f"PID 0x{target_pid:04x} ({model_name}) uses legacy non-is_new XOR metadata flashing "
            f"which is disabled in fail-closed mode until verified on hardware."
        )

    if dry_run:
        prog(100, "Dry run verification complete (no flash modified).")
        log("DRY RUN: All header, PID, CRC, and bootloader handshake checks PASSED. No bytes erased or written.")
        return FlashSummary(
            target_pid=target_pid,
            model_name=model_name,
            firmware_version=firmware.version_str,
            des_address=firmware.des_address,
            payload_len=firmware.payload_len,
            chunks_total=firmware.total_chunks,
            crc_enabled=crc_on,
            block_crc_verified=do_block_crc,
            version_address=ver_addr,
            dry_run=True,
        )

    # Step 1: Erase application flash region (plus version sector for is_new PIDs)
    erase_len = firmware.payload_len
    if target_pid in (0x902A, 0x902B):
        erase_len = (erase_len + 0x7FFF) & ~0x7FFF

    prog(2, "Erasing flash memory...")
    log(f"Erasing 0x{erase_len:x} bytes at 0x{firmware.des_address:08x}...")
    erase_pkt = build_erase_packet(firmware.des_address, erase_len, target_pid)
    _send_and_expect(transport, erase_pkt, CMD_ERASE, timeout_s=12.0, retries=3)

    if new_pid:
        log(f"Erasing version metadata sector (0x20 bytes at 0x{ver_addr:08x})...")
        ver_erase_pkt = build_erase_packet(ver_addr, 0x20, target_pid)
        _send_and_expect(transport, ver_erase_pkt, CMD_ERASE, timeout_s=5.0, retries=3)

    # Step 2: Stream firmware payload in 46-byte (0x2e) chunks
    log(f"Writing {firmware.payload_len} bytes ({firmware.total_chunks} chunks)...")
    offset = 0
    last_pct = 2
    while offset < firmware.payload_len:
        chunk = firmware.payload[offset : offset + WRITE_CHUNK_SIZE]
        addr = firmware.des_address + offset
        write_pkt = build_write_packet(chunk, addr, firmware.payload_len, target_pid, is_data=True)
        _send_and_expect(transport, write_pkt, CMD_WRITE_DATA, timeout_s=2.0, retries=5)
        offset += len(chunk)

        pct = 2 + int((offset / firmware.payload_len) * (88 if do_block_crc else 93))
        if pct != last_pct:
            last_pct = pct
            prog(pct, f"Writing firmware ({offset}/{firmware.payload_len} bytes)...")

    # Step 3: Optional per-4KB block CRC verification (for 0x3018 / 0x301a)
    if do_block_crc:
        num_blocks = firmware.payload_len // CRC_BLOCK_SIZE
        log(f"Verifying {num_blocks} x 4KB flash blocks via CRC-16/MODBUS (cmd 0xC3)...")
        for blk_idx in range(num_blocks):
            blk_off = blk_idx * CRC_BLOCK_SIZE
            blk_data = firmware.payload[blk_off : blk_off + CRC_BLOCK_SIZE]
            expected_crc = crc16_modbus(blk_data)
            crc_pkt = build_crc_verify_packet(
                firmware.des_address + blk_off,
                firmware.des_address,
                target_pid,
                CRC_BLOCK_SIZE,
            )
            norm = _send_and_expect(transport, crc_pkt, CMD_CRC_BLOCK, timeout_s=2.0, retries=4)
            device_crc = struct.unpack_from("<H", norm, 18)[0]
            if device_crc != expected_crc:
                raise RuntimeError(
                    f"CRC verification mismatch at block {blk_idx} (0x{firmware.des_address + blk_off:08x}): "
                    f"device=0x{device_crc:04x}, expected=0x{expected_crc:04x}"
                )
            pct = 90 + int(((blk_idx + 1) / max(1, num_blocks)) * 6)
            prog(pct, f"Verifying flash CRC ({blk_idx + 1}/{num_blocks})...")

    # Step 4: Write 4-byte version stamp at ver_addr (erase 0x20 first for is_new PIDs)
    prog(96, "Writing firmware version stamp...")
    if new_pid:
        ver_erase_pkt = build_erase_packet(ver_addr, 0x20, target_pid)
        _send_and_expect(transport, ver_erase_pkt, CMD_ERASE, timeout_s=5.0, retries=3)

    ver_bytes = struct.pack("<I", firmware.version_int)
    ver_write_pkt = build_write_packet(ver_bytes, ver_addr, 4, target_pid, is_data=False)
    _send_and_expect(transport, ver_write_pkt, CMD_WRITE_META, timeout_s=2.0, retries=5)
    log(f"Version stamp V{firmware.version_str} written to 0x{ver_addr:08x}.")

    # Step 5: Reboot controller into new firmware (cmd 0x07)
    prog(99, "Rebooting controller...")
    reboot_pkt = build_reboot_packet(target_pid)
    try:
        _send_and_expect(transport, reboot_pkt, CMD_REBOOT, timeout_s=2.0, retries=2)
    except (TimeoutError, OSError):
        # Some bootloaders reset USB immediately upon receiving cmd 0x07 before ACKing
        log("Controller reset immediately on reboot command (normal).")

    prog(100, f"Update complete (V{firmware.version_str})!")
    log(f"Firmware update to V{firmware.version_str} completed successfully.")
    return FlashSummary(
        target_pid=target_pid,
        model_name=model_name,
        firmware_version=firmware.version_str,
        des_address=firmware.des_address,
        payload_len=firmware.payload_len,
        chunks_total=firmware.total_chunks,
        crc_enabled=crc_on,
        block_crc_verified=do_block_crc,
        version_address=ver_addr,
        dry_run=False,
    )
