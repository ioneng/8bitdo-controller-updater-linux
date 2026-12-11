"""Linux udev rules generator and installer for 8BitDo controllers and bootloaders."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile

UDEV_RULE_PATH = Path("/etc/udev/rules.d/71-8bitdo.rules")

UDEV_RULE_CONTENT = """# 8BitDo controllers, receivers, and USB bootloaders (hidraw + USB user access)
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="2dc8", MODE="0666", TAG+="uaccess"
SUBSYSTEM=="usb", ATTRS{idVendor}=="2dc8", MODE="0666", TAG+="uaccess"
# Legacy 8BitDo STM32 bootloader VID:PIDs
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5750", MODE="0666", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5001", MODE="0666", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5760", MODE="0666", TAG+="uaccess"
"""


def udev_rules_installed() -> bool:
    if not UDEV_RULE_PATH.exists():
        return False
    try:
        text = UDEV_RULE_PATH.read_text(encoding="utf-8", errors="ignore")
        return 'ATTRS{idVendor}=="2dc8"' in text and "hidraw" in text
    except OSError:
        return False


def install_udev_rules(use_pkexec: bool = False) -> tuple[bool, str]:
    """Install /etc/udev/rules.d/71-8bitdo.rules and reload udev."""
    elevator = "pkexec" if use_pkexec else "sudo"
    if not shutil.which(elevator):
        return False, f"Required privilege helper '{elevator}' not found."

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".rules", delete=False) as tf:
        tf.write(UDEV_RULE_CONTENT)
        tmp_path = tf.name

    try:
        cmd = [
            elevator,
            "sh",
            "-c",
            f"install -m 0644 '{tmp_path}' '{UDEV_RULE_PATH}' && udevadm control --reload-rules && udevadm trigger",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "Unknown error").strip()
            return False, f"Failed to install udev rules: {err}"
        return True, f"Installed {UDEV_RULE_PATH} and reloaded udev rules."
    finally:
        Path(tmp_path).unlink(missing_ok=True)
