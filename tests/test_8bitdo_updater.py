"""Unit and end-to-end protocol tests for 8bitdo-fw-updater."""

from __future__ import annotations

import os
from pathlib import Path
import struct
import unittest

from eightbitdo_updater.catalog import (
    VID_8BITDO,
    is_bootloader_vid_pid,
    lookup_by_target_pid,
    lookup_by_usb_pid,
    version_address_for_pid,
)
from eightbitdo_updater.protocol_v2 import (
    CMD_CRC_BLOCK,
    CMD_ERASE,
    CMD_GET_INFO,
    CMD_GET_PID,
    CMD_READ,
    CMD_REBOOT,
    CMD_WRITE_DATA,
    CMD_WRITE_META,
    build_crc_verify_packet,
    build_erase_packet,
    build_reboot_packet,
    build_v2_packet,
    build_write_packet,
    crc16_modbus,
    flash_v2_bootloader,
    normalize_boot_response,
    parse_dat_bytes,
    parse_dat_file,
)

REAL_V111_DAT = (
    Path(os.environ["EIGHTBITDO_REF_DAT"])
    if os.environ.get("EIGHTBITDO_REF_DAT")
    else Path("__missing_ref.dat")
)


class FakeLinuxHidrawBootloader:
    """Simulates a real Linux /dev/hidraw bootloader (unnumbered 64-byte reports starting at 0x05)."""

    def __init__(self, target_pid: int, current_ver_int: int = 110) -> None:
        self.target_pid = target_pid
        self.current_ver_int = current_ver_int
        self.sent_packets: list[bytes] = []
        self.erased_regions: list[tuple[int, int]] = []
        self.flash_mem: bytearray = bytearray()
        self.base_addr: int | None = None
        self.version_written: tuple[int, int] | None = None
        self.rebooted = False
        self._rx_queue: list[bytes] = []

    def flush_input(self, max_packets: int = 16) -> None:
        self._rx_queue.clear()

    def write_raw(self, data: bytes) -> int:
        return len(data)

    def write_boot_packet(self, payload: bytes, report_id: int = 0x00) -> int:
        assert report_id == 0x00
        self.sent_packets.append(payload)
        assert payload[0] == 0x05
        cmd = struct.unpack_from("<H", payload, 1)[0]
        clamped_len, pkt_crc = struct.unpack_from("<HH", payload, 5)
        total_len, addr = struct.unpack_from("<II", payload, 9)
        data = payload[17 : 17 + clamped_len]

        # Build Linux-style unnumbered 64-byte response (starts with 0x05, payload at offset 17)
        resp = bytearray(64)
        resp[0] = 0x05
        resp[1] = 0x00
        resp[2] = 0x00
        struct.pack_into("<H", resp, 3, cmd)

        if cmd == CMD_GET_PID:
            struct.pack_into("<H", resp, 17, self.target_pid)
        elif cmd == CMD_GET_INFO:
            # 44-byte info struct at offset 17; ver_addr at +0x28
            struct.pack_into("<I", resp, 17 + 0x28, 0x01017040)
        elif cmd == CMD_READ:
            struct.pack_into("<I", resp, 17, self.current_ver_int)
        elif cmd == CMD_ERASE:
            assert pkt_crc == 0xFFFF
            self.erased_regions.append((addr, total_len))
            if total_len > 0x100:
                self.base_addr = addr
                self.flash_mem = bytearray(b"\xff" * total_len)
        elif cmd == CMD_WRITE_DATA:
            assert pkt_crc == crc16_modbus(data)
            assert self.base_addr is not None
            off = addr - self.base_addr
            self.flash_mem[off : off + len(data)] = data
        elif cmd == CMD_CRC_BLOCK:
            assert pkt_crc == crc16_modbus(data)
            blk_addr, blk_len, _ = struct.unpack_from("<III", data, 0)
            assert self.base_addr is not None
            off = blk_addr - self.base_addr
            blk_crc = crc16_modbus(bytes(self.flash_mem[off : off + blk_len]))
            struct.pack_into("<H", resp, 17, blk_crc)
        elif cmd == CMD_WRITE_META:
            assert pkt_crc == crc16_modbus(data)
            ver_val = struct.unpack_from("<I", data, 0)[0]
            self.version_written = (addr, ver_val)
        elif cmd == CMD_REBOOT:
            assert pkt_crc == 0xFFFF
            self.rebooted = True

        self._rx_queue.append(bytes(resp))
        return len(payload) + 1

    def read_packet(self, timeout_s: float = 1.0, size: int = 64) -> bytes | None:
        return self._rx_queue.pop(0) if self._rx_queue else None


class Test8BitDoProtocolAndCatalog(unittest.TestCase):
    def test_crc16_modbus_vectors(self) -> None:
        self.assertEqual(crc16_modbus(b""), 0xFFFF)
        self.assertEqual(crc16_modbus(b"123456789"), 0x4B37)

    def test_catalog_lookups(self) -> None:
        self.assertTrue(is_bootloader_vid_pid(VID_8BITDO, 0x3208))
        self.assertTrue(is_bootloader_vid_pid(VID_8BITDO, 0x3206))
        self.assertFalse(is_bootloader_vid_pid(VID_8BITDO, 0x6007))

        ubt = lookup_by_usb_pid(VID_8BITDO, 0x6007, sub_hint=35)
        self.assertIsNotNone(ubt)
        assert ubt is not None
        self.assertEqual(ubt.fw_type, 41)
        self.assertEqual(ubt.target_pid, 0x6007)
        self.assertTrue(ubt.is_new_pid)
        self.assertTrue(ubt.uses_packet_crc)

        ubt_rx = lookup_by_usb_pid(VID_8BITDO, 0x6007, sub_hint=34)
        self.assertIsNotNone(ubt_rx)
        assert ubt_rx is not None
        self.assertEqual(ubt_rx.fw_type, 42)
        self.assertEqual(ubt_rx.target_pid, 0x6008)
        self.assertTrue(ubt_rx.is_receiver)

        xbox = lookup_by_target_pid(0x2002)
        self.assertIsNotNone(xbox)
        assert xbox is not None
        self.assertFalse(xbox.v2_supported)
        self.assertEqual(version_address_for_pid(0x6007), 0x01017040)
        self.assertEqual(version_address_for_pid(0x6003), 0x08014034)

    def test_exact_v2_packet_layouts(self) -> None:
        # 1. Bootloader GetPID (cmd 8, no CRC initially)
        pkt_pid = build_v2_packet(CMD_GET_PID, buf=None, buf_len=2, addr=0, total_len=2, force_crc=False)
        self.assertEqual(pkt_pid.hex(), "0508000000020000000200000000000000")

        # 2. Erase Ultimate BT (0x6007): 0x19a00 bytes @ 0x01018000 with CRC(b"") = 0xFFFF
        pkt_erase = build_erase_packet(0x01018000, 0x19A00, target_pid=0x6007)
        self.assertEqual(pkt_erase.hex(), "05040000000000ffff009a010000800101")

        # 3. Write 46-byte chunk for 0x6007
        chunk = bytes(range(46))
        pkt_wr = build_write_packet(chunk, 0x01018000, 0x19A00, target_pid=0x6007, is_data=True)
        self.assertEqual(len(pkt_wr), 17 + 46)
        self.assertEqual(pkt_wr[0], 0x05)
        self.assertEqual(struct.unpack_from("<H", pkt_wr, 1)[0], CMD_WRITE_DATA)
        self.assertEqual(struct.unpack_from("<H", pkt_wr, 5)[0], 46)
        self.assertEqual(struct.unpack_from("<H", pkt_wr, 7)[0], crc16_modbus(chunk))
        self.assertEqual(struct.unpack_from("<II", pkt_wr, 9), (0x19A00, 0x01018000))
        self.assertEqual(pkt_wr[17:], chunk)

        # 4. Version write (cmd 2) for V1.11 (111) @ 0x01017040
        ver_bytes = struct.pack("<I", 111)
        pkt_ver = build_write_packet(ver_bytes, 0x01017040, 4, target_pid=0x6007, is_data=False)
        self.assertEqual(struct.unpack_from("<H", pkt_ver, 1)[0], CMD_WRITE_META)
        self.assertEqual(struct.unpack_from("<H", pkt_ver, 5)[0], 4)
        self.assertEqual(struct.unpack_from("<H", pkt_ver, 7)[0], crc16_modbus(ver_bytes))
        self.assertEqual(struct.unpack_from("<II", pkt_ver, 9), (4, 0x01017040))

        # 5. Reboot (cmd 7) for 0x6007
        pkt_reb = build_reboot_packet(target_pid=0x6007)
        self.assertEqual(pkt_reb.hex(), "05070000000000ffff0000000000000000")

        # 6. CRC block verify packet (cmd 0xC3) for 0x3018
        pkt_crc = build_crc_verify_packet(0x01018000, 0x01018000, target_pid=0x3018)
        self.assertEqual(struct.unpack_from("<H", pkt_crc, 1)[0], CMD_CRC_BLOCK)
        self.assertEqual(struct.unpack_from("<H", pkt_crc, 5)[0], 12)
        self.assertEqual(struct.unpack_from("<III", pkt_crc, 17), (0x01018000, 0x1000, 0))

    def test_normalize_boot_response_linux_and_windows(self) -> None:
        win = bytes([0x00, 0x05, 0x00, 0x00, 0x08, 0x00]) + b"\x00" * 12 + struct.pack("<H", 0x6007)
        lin = bytes([0x05, 0x00, 0x00, 0x08, 0x00]) + b"\x00" * 12 + struct.pack("<H", 0x6007)
        self.assertEqual(struct.unpack_from("<H", normalize_boot_response(win), 18)[0], 0x6007)
        self.assertEqual(struct.unpack_from("<H", normalize_boot_response(lin), 18)[0], 0x6007)

    def test_ultimate_bt_v111_dat_and_simulated_flash(self) -> None:
        if REAL_V111_DAT.exists():
            fw = parse_dat_file(REAL_V111_DAT)
        else:
            # Synthetic Ultimate BT V1.11 image matching exact 0x19a00 geometry (2282 chunks)
            synth_payload = bytes((i * 73 + 19) & 0xFF for i in range(0x19A00))
            synth_hdr = struct.pack("<7I", 111, 0x01018000, 0x19A00, 0x6007, 0, 0, 0)
            fw = parse_dat_bytes(synth_hdr + synth_payload)
        self.assertEqual(fw.version_int, 111)
        self.assertEqual(fw.version_str, "1.11")
        self.assertEqual(fw.des_address, 0x01018000)
        self.assertEqual(fw.payload_len, 0x19A00)
        self.assertEqual(fw.pid, 0x6007)
        self.assertEqual(fw.file_offset, 0)
        self.assertEqual(len(fw.payload), 0x19A00)

        # Dry run must NOT erase or write anything
        fake_dry = FakeLinuxHidrawBootloader(target_pid=0x6007, current_ver_int=110)
        dry_summary = flash_v2_bootloader(fake_dry, fw, dry_run=True)
        self.assertTrue(dry_summary.dry_run)
        self.assertEqual(fake_dry.erased_regions, [])
        self.assertIsNone(fake_dry.version_written)
        self.assertFalse(fake_dry.rebooted)

        # Live simulated flash must match payload bit-for-bit, write version 111 @ 0x01017040, and reboot
        fake_live = FakeLinuxHidrawBootloader(target_pid=0x6007, current_ver_int=110)
        summary = flash_v2_bootloader(fake_live, fw, dry_run=False)
        self.assertFalse(summary.dry_run)
        self.assertEqual(summary.chunks_total, 2282)
        self.assertEqual(
            fake_live.erased_regions,
            [(0x01018000, 0x19A00), (0x01017040, 0x20), (0x01017040, 0x20)],
        )
        self.assertEqual(bytes(fake_live.flash_mem), fw.payload)
        self.assertEqual(fake_live.version_written, (0x01017040, 111))
        self.assertTrue(fake_live.rebooted)

    def test_block_crc_verify_for_ultimate_c_bt(self) -> None:
        payload = bytes((i * 37 + 13) & 0xFF for i in range(0x2000))  # 2 x 4KB blocks
        hdr = struct.pack("<7I", 105, 0x01018000, len(payload), 0x3018, 0, 0, 0)
        fw = parse_dat_bytes(hdr + payload)
        fake = FakeLinuxHidrawBootloader(target_pid=0x3018, current_ver_int=101)
        summary = flash_v2_bootloader(fake, fw, dry_run=False)
        self.assertTrue(summary.block_crc_verified)
        self.assertEqual(bytes(fake.flash_mem), payload)
        self.assertEqual(fake.version_written, (0x01017040, 105))
        self.assertTrue(fake.rebooted)
        crc_cmds = [p for p in fake.sent_packets if struct.unpack_from("<H", p, 1)[0] == CMD_CRC_BLOCK]
        self.assertEqual(len(crc_cmds), 2)

    def test_pid_mismatch_and_fail_closed_safety(self) -> None:
        payload = b"\x55" * 256
        fw_6007 = parse_dat_bytes(struct.pack("<7I", 111, 0x01018000, len(payload), 0x6007, 0, 0, 0) + payload)
        fake_3018 = FakeLinuxHidrawBootloader(target_pid=0x3018)
        with self.assertRaises(ValueError):
            flash_v2_bootloader(fake_3018, fw_6007, dry_run=False)
        self.assertEqual(fake_3018.erased_regions, [])

        # Fail closed on unsupported Xbox PID (0x2002)
        fw_xbox = parse_dat_bytes(struct.pack("<7I", 100, 0x08000000, len(payload), 0x2002, 0, 0, 0) + payload)
        fake_xbox = FakeLinuxHidrawBootloader(target_pid=0x2002)
        with self.assertRaises(RuntimeError):
            flash_v2_bootloader(fake_xbox, fw_xbox, dry_run=False)
        self.assertEqual(fake_xbox.erased_regions, [])


if __name__ == "__main__":
    unittest.main()
