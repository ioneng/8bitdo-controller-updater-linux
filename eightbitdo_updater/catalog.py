"""8BitDo USB controller, receiver, and bootloader model catalog."""

from __future__ import annotations

from dataclasses import dataclass

VID_8BITDO = 0x2DC8
VID_STM32_BOOT = 0x0483
VID_NINTENDO = 0x057E

# Bootloader VID:PID pairs checked by 8BitDoFirmwareUpdaterTools.dll (0x100096d0) & Boot..cctor
BOOTLOADER_VID_PIDS: tuple[tuple[int, int], ...] = (
    (VID_8BITDO, 0x3208),  # Modern 8BitDo USB bootloader (Ultimate BT, Ultimate C, Pro 2, etc.)
    (VID_8BITDO, 0x3206),  # Legacy 8BitDo USB bootloader
    (VID_8BITDO, 0x5750),  # Older 8BitDo DFU/HID bootloader
    (VID_STM32_BOOT, 0x5750),
    (VID_STM32_BOOT, 0x5001),
    (VID_STM32_BOOT, 0x5760),
)

# PIDs where is_new_pid (0x1000d240) returns True:
# - Packet CRC-16/MODBUS enabled in pkt[7:9]
# - Erases & writes version u32 at 0x01017040 (skips legacy 12-byte XOR metadata block)
IS_NEW_PIDS: frozenset[int] = frozenset({
    0x6006, 0x3010, 0x5112, 0x5111, 0x3011, 0x6007, 0x3016, 0x3015,
    0x3017, 0x5006, 0x2869, 0x9026, 0x9025, 0x9020, 0x3018, 0x9018,
    0x301A,
})

# Additional PIDs that enable CRC-16/MODBUS in packet builder (0x100091c0)
EXTRA_CRC_PIDS: frozenset[int] = frozenset({0x3012, 0x3013, 0x6008})

# PIDs that perform per-4KB block CRC verification via cmd 0xC3 (0x1000cc0c)
BLOCK_CRC_VERIFY_PIDS: frozenset[int] = frozenset({0x3018, 0x301A})

# PIDs that use the newer 64-byte Report ID 0x81 query/jump commands
NEW_HID_REPORT81_PIDS: frozenset[int] = frozenset({
    0x6007, 0x6008, 0x6006, 0x6003, 0x6002, 0x6001, 0x6000,
    0x3010, 0x3011, 0x3012, 0x3013, 0x3015, 0x3016, 0x3017,
    0x3018, 0x301A, 0x301E, 0x3100, 0x3103, 0x3104, 0x3105,
    0x3107, 0x3109, 0x5006, 0x5111, 0x5112, 0x2869, 0x9018,
    0x901A, 0x9020, 0x9025, 0x9026, 0x9029, 0x902A, 0x902B,
    0x2100, 0x2101, 0x200B, 0x200C,
})


@dataclass(frozen=True)
class ModelSpec:
    fw_type: int
    name: str
    vid: int
    pid: int
    target_pid: int  # PID inside .dat header & bootloader cmd 8 response
    is_receiver: bool = False
    v2_supported: bool = True
    unsupported_reason: str = ""
    boot_instructions: str = "Hold L1 + R1 (or PAIR) while connecting the USB cable until the LED blinks."

    @property
    def is_new_pid(self) -> bool:
        return self.target_pid in IS_NEW_PIDS

    @property
    def uses_packet_crc(self) -> bool:
        return self.target_pid in IS_NEW_PIDS or self.target_pid in EXTRA_CRC_PIDS

    @property
    def uses_block_crc_verify(self) -> bool:
        return self.target_pid in BLOCK_CRC_VERIFY_PIDS

    @property
    def uses_report81_query(self) -> bool:
        return self.pid in NEW_HID_REPORT81_PIDS or self.target_pid in NEW_HID_REPORT81_PIDS


# Authoritative model catalog extracted from 8BitDo Firmware Updater v2.52
MODELS: tuple[ModelSpec, ...] = (
    # --- Ultimate Series ---
    ModelSpec(
        fw_type=41,
        name="8BitDo Ultimate Bluetooth Controller",
        vid=VID_8BITDO,
        pid=0x6007,
        target_pid=0x6007,
        boot_instructions=(
            "If automatic jump to bootloader does not trigger: unplug USB-C, "
            "switch the back toggle to Bluetooth (or turn off), hold L1 + R1, "
            "and plug in the USB-C cable until the top LED flashes."
        ),
    ),
    ModelSpec(
        fw_type=42,
        name="8BitDo Ultimate Bluetooth Receiver",
        vid=VID_8BITDO,
        pid=0x6007,
        target_pid=0x6008,
        is_receiver=True,
        boot_instructions="Unplug receiver, hold the PAIR button on the receiver, then plug it into USB.",
    ),
    ModelSpec(
        fw_type=43,
        name="8BitDo Ultimate 2.4g Controller",
        vid=VID_8BITDO,
        pid=0x3012,
        target_pid=0x3012,
        boot_instructions="Unplug USB-C, hold L1 + R1, then plug in the USB-C cable.",
    ),
    ModelSpec(
        fw_type=44,
        name="8BitDo Ultimate 2.4g Receiver",
        vid=VID_8BITDO,
        pid=0x3013,
        target_pid=0x3013,
        is_receiver=True,
        boot_instructions="Unplug receiver, hold the PAIR button on the receiver, then plug it into USB.",
    ),
    ModelSpec(
        fw_type=45,
        name="8BitDo Ultimate Wired Controller",
        vid=VID_8BITDO,
        pid=0x3011,
        target_pid=0x3011,
        boot_instructions="Unplug USB, hold L1 + R1, then plug in USB.",
    ),
    ModelSpec(
        fw_type=48,
        name="8BitDo Ultimate C 2.4g Controller",
        vid=VID_8BITDO,
        pid=0x3015,
        target_pid=0x3015,
    ),
    ModelSpec(
        fw_type=49,
        name="8BitDo Ultimate C 2.4g Receiver",
        vid=VID_8BITDO,
        pid=0x3016,
        target_pid=0x3016,
        is_receiver=True,
        boot_instructions="Hold the PAIR button on the receiver while plugging it into USB.",
    ),
    ModelSpec(
        fw_type=50,
        name="8BitDo Ultimate C Wired Controller",
        vid=VID_8BITDO,
        pid=0x3017,
        target_pid=0x3017,
    ),
    ModelSpec(
        fw_type=66,
        name="8BitDo Ultimate C Bluetooth Controller",
        vid=VID_8BITDO,
        pid=0x3018,
        target_pid=0x3018,
        boot_instructions="Turn off controller, hold L1 + R1, then connect USB-C cable.",
    ),
    ModelSpec(
        fw_type=108,
        name="8BitDo Ultimate 2C Bluetooth Controller",
        vid=VID_8BITDO,
        pid=0x301A,
        target_pid=0x301A,
        boot_instructions="Turn off controller, hold L1 + R1, then connect USB-C cable.",
    ),
    ModelSpec(
        fw_type=100,
        name="8BitDo Ultimate Mobile Gaming Controller",
        vid=VID_8BITDO,
        pid=0x301E,
        target_pid=0x301E,
    ),
    # --- Pro / SN30 / Lite / M30 / Arcade / Adapters ---
    ModelSpec(
        fw_type=33,
        name="8BitDo Pro 2 (Hall / Rev B)",
        vid=VID_8BITDO,
        pid=0x6006,
        target_pid=0x6006,
        boot_instructions="Hold L1 + R1 + START for 3 seconds until top LED blinks red, then plug in USB.",
    ),
    ModelSpec(
        fw_type=33,
        name="8BitDo Pro 2",
        vid=VID_8BITDO,
        pid=0x6003,
        target_pid=0x6003,
        boot_instructions="Hold L1 + R1 + START for 3 seconds until top LED blinks red, then plug in USB.",
    ),
    ModelSpec(
        fw_type=37,
        name="8BitDo Pro 2 Wired",
        vid=VID_8BITDO,
        pid=0x3010,
        target_pid=0x3010,
    ),
    ModelSpec(
        fw_type=25,
        name="8BitDo SN30 Pro+",
        vid=VID_8BITDO,
        pid=0x6002,
        target_pid=0x6002,
        boot_instructions="Hold L1 + R1 + START until top LED blinks red, then plug in USB.",
    ),
    ModelSpec(
        fw_type=9,
        name="8BitDo SN30 Pro",
        vid=VID_8BITDO,
        pid=0x6001,
        target_pid=0x6001,
    ),
    ModelSpec(
        fw_type=9,
        name="8BitDo SF30 Pro",
        vid=VID_8BITDO,
        pid=0x6000,
        target_pid=0x6000,
    ),
    ModelSpec(
        fw_type=47,
        name="8BitDo Lite 2",
        vid=VID_8BITDO,
        pid=0x5112,
        target_pid=0x5112,
    ),
    ModelSpec(
        fw_type=46,
        name="8BitDo Lite SE",
        vid=VID_8BITDO,
        pid=0x5111,
        target_pid=0x5111,
    ),
    ModelSpec(
        fw_type=28,
        name="8BitDo Lite",
        vid=VID_8BITDO,
        pid=0x9019,
        target_pid=0x9019,
    ),
    ModelSpec(
        fw_type=23,
        name="8BitDo M30",
        vid=VID_8BITDO,
        pid=0x5006,
        target_pid=0x5006,
    ),
    ModelSpec(
        fw_type=30,
        name="8BitDo Zero 2",
        vid=VID_8BITDO,
        pid=0x9018,
        target_pid=0x9018,
    ),
    ModelSpec(
        fw_type=60,
        name="8BitDo Micro",
        vid=VID_8BITDO,
        pid=0x9020,
        target_pid=0x9020,
    ),
    ModelSpec(
        fw_type=57,
        name="8BitDo NEOGEO Wireless Controller",
        vid=VID_8BITDO,
        pid=0x9025,
        target_pid=0x9025,
    ),
    ModelSpec(
        fw_type=58,
        name="8BitDo NEOGEO Receiver",
        vid=VID_8BITDO,
        pid=0x9026,
        target_pid=0x9026,
        is_receiver=True,
    ),
    ModelSpec(
        fw_type=53,
        name="8BitDo N64 Modkit",
        vid=VID_8BITDO,
        pid=0x2869,
        target_pid=0x2869,
    ),
    ModelSpec(
        fw_type=34,
        name="8BitDo Arcade Stick V3",
        vid=VID_8BITDO,
        pid=0x901A,
        target_pid=0x901A,
    ),
    ModelSpec(
        fw_type=39,
        name="8BitDo USB Wireless Adapter 2",
        vid=VID_8BITDO,
        pid=0x3105,
        target_pid=0x3105,
        is_receiver=True,
        boot_instructions="Hold the PAIR button on the USB Adapter 2 while plugging it into USB.",
    ),
    ModelSpec(
        fw_type=8,
        name="8BitDo USB Wireless Adapter",
        vid=VID_8BITDO,
        pid=0x3100,
        target_pid=0x3100,
        is_receiver=True,
    ),
    ModelSpec(
        fw_type=22,
        name="8BitDo Retro Receiver for Mega Drive/Genesis",
        vid=VID_8BITDO,
        pid=0x3103,
        target_pid=0x3103,
        is_receiver=True,
    ),
    ModelSpec(
        fw_type=59,
        name="8BitDo Retro Receiver for PS",
        vid=VID_8BITDO,
        pid=0x9029,
        target_pid=0x9029,
        is_receiver=True,
    ),
    ModelSpec(
        fw_type=92,
        name="8BitDo Retro Receiver for NGC",
        vid=VID_8BITDO,
        pid=0x902A,
        target_pid=0x902A,
        is_receiver=True,
    ),
    ModelSpec(
        fw_type=99,
        name="8BitDo Retro Receiver for Saturn",
        vid=VID_8BITDO,
        pid=0x902B,
        target_pid=0x902B,
        is_receiver=True,
    ),
    # --- Licensed Xbox / Specialized Models (Fail-closed until verified) ---
    ModelSpec(
        fw_type=36,
        name="8BitDo Pro 2 Wired for Xbox",
        vid=VID_8BITDO,
        pid=0x3002,
        target_pid=0x3002,
        v2_supported=False,
        unsupported_reason="Uses Xbox GIP / specialized bootloader protocol not verified for native V2 flashing.",
    ),
    ModelSpec(
        fw_type=40,
        name="8BitDo Ultimate Wired for Xbox",
        vid=VID_8BITDO,
        pid=0x2002,
        target_pid=0x2002,
        v2_supported=False,
        unsupported_reason="Uses Xbox GIP / specialized bootloader protocol not verified for native V2 flashing.",
    ),
    ModelSpec(
        fw_type=51,
        name="8BitDo Arcade Stick for Xbox",
        vid=VID_8BITDO,
        pid=0x3209,
        target_pid=0x3209,
        v2_supported=False,
        unsupported_reason="Uses dedicated Xbox Arcade Stick bootloader protocol.",
    ),
    ModelSpec(
        fw_type=52,
        name="8BitDo Arcade Stick for Xbox Receiver",
        vid=VID_8BITDO,
        pid=0x2007,
        target_pid=0x2007,
        is_receiver=True,
        v2_supported=False,
        unsupported_reason="Uses dedicated Xbox Arcade Stick receiver protocol.",
    ),
    ModelSpec(
        fw_type=69,
        name="8BitDo M30 Wired for Xbox",
        vid=VID_8BITDO,
        pid=0x200A,
        target_pid=0x200A,
        v2_supported=False,
        unsupported_reason="Uses Xbox wired protocol not verified for native V2 flashing.",
    ),
    ModelSpec(
        fw_type=79,
        name="8BitDo Ultimate Mobile Gaming Controller (Xbox)",
        vid=VID_8BITDO,
        pid=0x200B,
        target_pid=0x200B,
        v2_supported=False,
        unsupported_reason="Uses Xbox protocol not verified for native V2 flashing.",
    ),
)

MODELS_BY_TARGET_PID: dict[int, ModelSpec] = {m.target_pid: m for m in MODELS}
MODELS_BY_FW_TYPE: dict[int, list[ModelSpec]] = {}
for _m in MODELS:
    MODELS_BY_FW_TYPE.setdefault(_m.fw_type, []).append(_m)


def is_bootloader_vid_pid(vid: int, pid: int) -> bool:
    return (vid, pid) in BOOTLOADER_VID_PIDS


def lookup_by_target_pid(target_pid: int) -> ModelSpec | None:
    return MODELS_BY_TARGET_PID.get(target_pid)


def lookup_by_usb_pid(vid: int, pid: int, sub_hint: int | None = None) -> ModelSpec | None:
    """Resolve USB VID:PID (with optional sub_hint from HID query) to a ModelSpec."""
    if vid != VID_8BITDO:
        return None
    # Special case: 2dc8:6007 is shared by Ultimate BT (0x6007) and Ultimate BT Receiver (0x6008)
    # In DinputHid.getNewGamePadDetails, resp[6] == 34 (0x22) -> Receiver, 35 (0x23) -> Controller
    if pid == 0x6007 and sub_hint == 34:
        return MODELS_BY_TARGET_PID.get(0x6008)
    if pid == 0x3109:
        if sub_hint == 0x9023:
            return MODELS_BY_TARGET_PID.get(0x6008)
        return MODELS_BY_TARGET_PID.get(0x3013)
    if pid == 0x3107:
        return MODELS_BY_TARGET_PID.get(0x3105)
    if pid == 0x9024:
        return MODELS_BY_TARGET_PID.get(0x3012)
    if pid == 0x9021:
        return MODELS_BY_TARGET_PID.get(0x9020)
    if pid == 0x9014:
        return MODELS_BY_TARGET_PID.get(0x2869)
    if pid == 0x200C:
        return MODELS_BY_TARGET_PID.get(0x200B)
    for m in MODELS:
        if m.vid == vid and m.pid == pid:
            return m
    return None


def lookup_by_fw_type(fw_type: int) -> ModelSpec | None:
    matches = MODELS_BY_FW_TYPE.get(fw_type)
    return matches[0] if matches else None


def version_address_for_pid(target_pid: int, boot_info_ver_addr: int | None = None) -> int:
    """Exact version flash write address matching 8BitDoFirmwareUpdaterTools.dll (0x1000cf8f..0x1000d01b)."""
    if target_pid in IS_NEW_PIDS or target_pid == 0x3010:
        return 0x01017040
    if target_pid == 0x6003:
        return 0x08014034
    if target_pid in (0x2000, 0x2002, 0x200A, 0x2014):
        return 0x08000034
    if target_pid in (0x200B, 0x301E):
        return 0x00000200
    if boot_info_ver_addr:
        return boot_info_ver_addr
    return 0x01017040
