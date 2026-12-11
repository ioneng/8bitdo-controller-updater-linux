"""Native PyQt6 graphical interface for 8BitDo Firmware Updater."""

from __future__ import annotations

from pathlib import Path
import sys
import traceback

from PyQt6.QtCore import QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .catalog import MODELS, ModelSpec
from .cloud import DEFAULT_CACHE_DIR, FirmwareRelease, download_firmware, fetch_firmware_list
from .hid_transport import scan_8bitdo_devices
from .manager import ConnectedController, perform_firmware_update, probe_connected_devices
from .protocol_v2 import FlashSummary, parse_dat_file
from .udev_setup import install_udev_rules, udev_rules_installed


DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #161822;
    color: #e6e9f2;
    font-family: "Inter", "Noto Sans", "DejaVu Sans", sans-serif;
    font-size: 13px;
}
QFrame#Card {
    background-color: #1f2230;
    border: 1px solid #30354b;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 20px;
    font-weight: 700;
    color: #ffffff;
}
QLabel#Subtitle {
    color: #9aa3ba;
    font-size: 12px;
}
QLabel#BadgeGreen {
    background-color: #1d4d35;
    color: #7df2b2;
    border: 1px solid #2d7a54;
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: 600;
}
QLabel#BadgeAmber {
    background-color: #4d3b18;
    color: #ffd37a;
    border: 1px solid #8a6926;
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: 600;
}
QLabel#BadgeBlue {
    background-color: #1c3557;
    color: #8cc2ff;
    border: 1px solid #2e5994;
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: 600;
}
QPushButton {
    background-color: #2b3044;
    color: #e6e9f2;
    border: 1px solid #3d4460;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #363c56;
}
QPushButton:disabled {
    background-color: #202331;
    color: #676f88;
    border-color: #2a2e40;
}
QPushButton#Primary {
    background-color: #239b56;
    border-color: #2ecc71;
    color: #ffffff;
}
QPushButton#Primary:hover {
    background-color: #28b463;
}
QPushButton#Primary:disabled {
    background-color: #1e3b2b;
    border-color: #254a36;
    color: #6a8a78;
}
QPushButton#Accent {
    background-color: #2b6cb0;
    border-color: #4299e1;
    color: #ffffff;
}
QPushButton#Accent:hover {
    background-color: #3182ce;
}
QComboBox {
    background-color: #171924;
    border: 1px solid #3d4460;
    border-radius: 6px;
    padding: 5px 10px;
    color: #e6e9f2;
}
QComboBox QAbstractItemView {
    background-color: #1f2230;
    selection-background-color: #2b6cb0;
    color: #e6e9f2;
}
QTextEdit, QPlainTextEdit {
    background-color: #11131b;
    border: 1px solid #2c3147;
    border-radius: 7px;
    padding: 6px;
    color: #d3d8e8;
}
QProgressBar {
    background-color: #11131b;
    border: 1px solid #30354b;
    border-radius: 6px;
    text-align: center;
    height: 20px;
    color: #ffffff;
    font-weight: 600;
}
QProgressBar::chunk {
    background-color: #3182ce;
    border-radius: 5px;
}
QCheckBox {
    spacing: 6px;
    color: #cfd5e6;
}
"""


class ProbeDevicesWorker(QThread):
    finished_ok = pyqtSignal(list, bool, bool)

    def __init__(self, auto_fetch: bool, quiet: bool) -> None:
        super().__init__()
        self.auto_fetch = auto_fetch
        self.quiet = quiet

    def run(self) -> None:
        try:
            controllers = probe_connected_devices()
        except Exception:  # noqa: BLE001
            controllers = []
        self.finished_ok.emit(controllers, self.auto_fetch, self.quiet)


class FetchReleasesWorker(QThread):
    finished_ok = pyqtSignal(int, list)
    failed = pyqtSignal(str)

    def __init__(self, fw_type: int, include_beta: bool) -> None:
        super().__init__()
        self.fw_type = fw_type
        self.include_beta = include_beta

    def run(self) -> None:
        try:
            releases = fetch_firmware_list(self.fw_type, include_beta=self.include_beta)
            self.finished_ok.emit(self.fw_type, releases)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class FlashWorker(QThread):
    log_msg = pyqtSignal(str)
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        controller: ConnectedController,
        release: FirmwareRelease | None,
        local_dat: Path | None,
        dry_run: bool,
    ) -> None:
        super().__init__()
        self.controller = controller
        self.release = release
        self.local_dat = local_dat
        self.dry_run = dry_run

    def run(self) -> None:
        try:
            if self.local_dat is not None:
                dat_path = self.local_dat
            elif self.release is not None:
                self.progress.emit(0, f"Downloading {self.release.display_version}...")
                self.log_msg.emit(f"Downloading {self.release.download_url} ...")
                dat_path = download_firmware(
                    self.release,
                    cache_dir=DEFAULT_CACHE_DIR,
                    progress_cb=lambda done, total: self.progress.emit(
                        int((done / total) * 10) if total else 5,
                        f"Downloading firmware ({done}/{total or '?'} B)...",
                    ),
                )
                self.log_msg.emit(f"Saved firmware to cache: {dat_path}")
            else:
                raise RuntimeError("No firmware release or local .dat file selected.")

            summary = perform_firmware_update(
                self.controller,
                dat_path,
                dry_run=self.dry_run,
                log_cb=self.log_msg.emit,
                progress_cb=self.progress.emit,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:  # noqa: BLE001
            self.log_msg.emit(traceback.format_exc().strip())
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"8BitDo Native Linux Firmware Updater v{__version__}")
        self.resize(840, 690)

        self._controllers: list[ConnectedController] = []
        self._last_usb_snapshot: list[tuple[int, int, str | None, bool]] = []
        self._releases: list[FirmwareRelease] = []
        self._last_fw_type: int | None = None
        self._busy = False
        self._probe_worker: ProbeDevicesWorker | None = None
        self._fetch_worker: FetchReleasesWorker | None = None
        self._flash_worker: FlashWorker | None = None

        self._build_ui()
        self.refresh_devices(auto_fetch=True, force=True)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)
        self._poll_timer.timeout.connect(self._on_poll_tick)
        self._poll_timer.start()

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(18, 16, 18, 16)
        main.setSpacing(12)

        # Header
        title = QLabel("8BitDo Native Linux Firmware Updater")
        title.setObjectName("Title")
        subtitle = QLabel(
            "Auto-detects connected 8BitDo controllers & receivers, fetches official firmware from 8BitDo servers, and flashes natively over Linux hidraw."
        )
        subtitle.setObjectName("Subtitle")
        subtitle.setWordWrap(True)
        main.addWidget(title)
        main.addWidget(subtitle)

        # Top toolbar
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self.btn_check = QPushButton("Check && Fetch Firmware")
        self.btn_check.setObjectName("Primary")
        self.btn_check.clicked.connect(self.on_check_updates)
        bar.addWidget(self.btn_check)

        self.btn_refresh = QPushButton("Refresh Devices")
        self.btn_refresh.clicked.connect(lambda: self.refresh_devices(auto_fetch=False, force=True))
        bar.addWidget(self.btn_refresh)

        self.btn_udev = QPushButton(
            "Reinstall USB Rules" if udev_rules_installed() else "Install USB Rules"
        )
        self.btn_udev.clicked.connect(self.on_install_udev)
        bar.addWidget(self.btn_udev)

        self.chk_beta = QCheckBox("Include Beta Firmware")
        self.chk_beta.stateChanged.connect(self.on_check_updates)
        bar.addWidget(self.chk_beta)
        bar.addStretch(1)
        main.addLayout(bar)

        # Device card
        dev_card = QFrame()
        dev_card.setObjectName("Card")
        dc_layout = QVBoxLayout(dev_card)
        dc_layout.setContentsMargins(14, 12, 14, 12)
        dc_layout.setSpacing(8)

        row_top = QHBoxLayout()
        self.lbl_dev_name = QLabel("No 8BitDo device detected")
        f_dev = QFont()
        f_dev.setPointSize(13)
        f_dev.setBold(True)
        self.lbl_dev_name.setFont(f_dev)
        row_top.addWidget(self.lbl_dev_name)
        row_top.addStretch(1)

        self.lbl_mode_badge = QLabel("Disconnected")
        self.lbl_mode_badge.setObjectName("BadgeAmber")
        row_top.addWidget(self.lbl_mode_badge)
        dc_layout.addLayout(row_top)

        self.lbl_dev_meta = QLabel(
            "Connect your 8BitDo controller via USB-C (or hold L1 + R1 while connecting USB-C to enter Bootloader Mode 2dc8:3208)."
        )
        self.lbl_dev_meta.setWordWrap(True)
        self.lbl_dev_meta.setStyleSheet("color: #aeb7cf;")
        dc_layout.addWidget(self.lbl_dev_meta)

        self.lbl_dev_note = QLabel("")
        self.lbl_dev_note.setWordWrap(True)
        self.lbl_dev_note.setStyleSheet("color: #f6c467;")
        self.lbl_dev_note.hide()
        dc_layout.addWidget(self.lbl_dev_note)

        # Firmware selector row
        row_fw = QHBoxLayout()
        row_fw.setSpacing(8)
        row_fw.addWidget(QLabel("Model / Catalog:"))
        self.cmb_model = QComboBox()
        self.cmb_model.setMinimumWidth(260)
        seen_types: set[int] = set()
        for m in sorted(MODELS, key=lambda x: (not x.v2_supported, x.fw_type, x.name)):
            if m.fw_type in seen_types:
                continue
            seen_types.add(m.fw_type)
            tag = "" if m.v2_supported else " [view only]"
            self.cmb_model.addItem(f"{m.name} (Type {m.fw_type}){tag}", m)
        # Default selection to Ultimate BT (Type 41) when nothing is plugged in
        for i in range(self.cmb_model.count()):
            m: ModelSpec = self.cmb_model.itemData(i)
            if m.fw_type == 41:
                self.cmb_model.setCurrentIndex(i)
                break
        self.cmb_model.currentIndexChanged.connect(self._on_manual_model_changed)
        row_fw.addWidget(self.cmb_model, 1)

        row_fw.addWidget(QLabel("Version:"))
        self.cmb_version = QComboBox()
        self.cmb_version.setMinimumWidth(190)
        self.cmb_version.currentIndexChanged.connect(self._on_version_changed)
        row_fw.addWidget(self.cmb_version)
        dc_layout.addLayout(row_fw)

        # Release notes
        self.txt_notes = QTextEdit()
        self.txt_notes.setReadOnly(True)
        self.txt_notes.setMaximumHeight(110)
        self.txt_notes.setPlaceholderText("Firmware release notes will appear here after checking 8BitDo servers.")
        dc_layout.addWidget(self.txt_notes)

        # Action buttons
        row_act = QHBoxLayout()
        row_act.setSpacing(8)

        self.btn_update = QPushButton("Update Firmware")
        self.btn_update.setObjectName("Accent")
        self.btn_update.clicked.connect(lambda: self.on_flash(dry_run=False, local_dat=None))
        row_act.addWidget(self.btn_update)

        self.btn_dryrun = QPushButton("Verify Only (Dry Run)")
        self.btn_dryrun.clicked.connect(lambda: self.on_flash(dry_run=True, local_dat=None))
        row_act.addWidget(self.btn_dryrun)

        self.btn_local = QPushButton("Flash Local .dat...")
        self.btn_local.clicked.connect(self.on_flash_local_dat)
        row_act.addWidget(self.btn_local)

        row_act.addStretch(1)
        dc_layout.addLayout(row_act)

        main.addWidget(dev_card)

        # Progress bar
        self.lbl_status = QLabel("Ready.")
        self.lbl_status.setStyleSheet("color: #b4bdd4;")
        main.addWidget(self.lbl_status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        main.addWidget(self.progress)

        # Activity log
        main.addWidget(QLabel("Activity Log"))
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        mono = QFont("DejaVu Sans Mono", 10)
        self.txt_log.setFont(mono)
        main.addWidget(self.txt_log, 1)

        self._update_button_states()

    def _log(self, msg: str) -> None:
        self.txt_log.appendPlainText(msg)

    def _selected_controller(self) -> ConnectedController | None:
        return self._controllers[0] if self._controllers else None

    def _selected_model(self) -> ModelSpec | None:
        ctrl = self._selected_controller()
        if ctrl and ctrl.model:
            return ctrl.model
        return self.cmb_model.currentData()

    def _selected_release(self) -> FirmwareRelease | None:
        idx = self.cmb_version.currentIndex()
        if 0 <= idx < len(self._releases):
            return self._releases[idx]
        return None

    def _select_combo_fw_type(self, fw_type: int) -> None:
        self.cmb_model.blockSignals(True)
        try:
            for i in range(self.cmb_model.count()):
                m: ModelSpec = self.cmb_model.itemData(i)
                if m and m.fw_type == fw_type:
                    self.cmb_model.setCurrentIndex(i)
                    break
        finally:
            self.cmb_model.blockSignals(False)

    def _on_poll_tick(self) -> None:
        if self._busy or (self._probe_worker is not None and self._probe_worker.isRunning()):
            return
        # Fast sysfs-only check (<1ms); only open HID and probe when USB topology changes
        snap = [
            (d.vid, d.pid, d.hidraw_path, d.accessible)
            for d in scan_8bitdo_devices(include_switch_pro=True)
        ]
        if snap != self._last_usb_snapshot:
            self._last_usb_snapshot = snap
            self.refresh_devices(auto_fetch=True, quiet=False, force=True)

    def refresh_devices(self, auto_fetch: bool = False, quiet: bool = False, force: bool = False) -> None:
        if self._busy:
            return
        if self._probe_worker is not None and self._probe_worker.isRunning():
            return
        self._last_usb_snapshot = [
            (d.vid, d.pid, d.hidraw_path, d.accessible)
            for d in scan_8bitdo_devices(include_switch_pro=True)
        ]
        self._probe_worker = ProbeDevicesWorker(auto_fetch=auto_fetch, quiet=quiet)
        self._probe_worker.finished_ok.connect(self._on_devices_probed)
        self._probe_worker.start()

    def _on_devices_probed(
        self,
        controllers: list[ConnectedController],
        auto_fetch: bool,
        quiet: bool,
    ) -> None:
        prev_sig = [(c.device.vid_pid, c.device.hidraw_path, c.installed_version, c.in_bootloader) for c in self._controllers]
        self._controllers = controllers
        new_sig = [(c.device.vid_pid, c.device.hidraw_path, c.installed_version, c.in_bootloader) for c in self._controllers]

        ctrl = self._selected_controller()
        if ctrl is None:
            self.lbl_dev_name.setText("No 8BitDo device detected")
            self.lbl_mode_badge.setText("Disconnected")
            self.lbl_mode_badge.setObjectName("BadgeAmber")
            self.lbl_dev_meta.setText(
                "Connect your 8BitDo controller via USB-C. To enter Bootloader Mode manually on Ultimate BT, "
                "unplug USB-C, hold L1 + R1, and plug in USB-C until the top LED flashes."
            )
            self.lbl_dev_note.hide()
            self.cmb_model.setEnabled(not self._busy)
        else:
            self.lbl_dev_name.setText(ctrl.display_name)
            self.lbl_mode_badge.setText(ctrl.mode_label)
            self.lbl_mode_badge.setObjectName("BadgeGreen" if ctrl.in_bootloader else "BadgeBlue")
            ver_text = f"V{ctrl.installed_version}" if ctrl.installed_version else "Unknown"
            if ctrl.installed_beta:
                ver_text += f" (Beta {ctrl.installed_beta})"
            hid_text = ctrl.device.hidraw_path or "no hidraw"
            access_text = "OK" if ctrl.device.accessible else "no access"
            type_text = f"Type {ctrl.fw_type}" if ctrl.fw_type is not None else "Unknown Type"
            self.lbl_dev_meta.setText(
                f"USB: {ctrl.device.vid_pid} ({hid_text}, access: {access_text})  |  "
                f"Installed Firmware: {ver_text}  |  Catalog: {type_text}"
            )
            if ctrl.probe_note:
                self.lbl_dev_note.setText(ctrl.probe_note)
                self.lbl_dev_note.show()
            else:
                self.lbl_dev_note.hide()

            if ctrl.fw_type is not None:
                self._select_combo_fw_type(ctrl.fw_type)
                self.cmb_model.setEnabled(False)
            else:
                self.cmb_model.setEnabled(not self._busy)

            if new_sig != prev_sig and not quiet:
                self._log(f"Detected: {ctrl.display_name} ({ctrl.device.vid_pid}, {ctrl.mode_label}, FW={ver_text})")

        # Re-polish badge stylesheet
        self.lbl_mode_badge.style().unpolish(self.lbl_mode_badge)
        self.lbl_mode_badge.style().polish(self.lbl_mode_badge)

        model = self._selected_model()
        if auto_fetch and model is not None and model.fw_type != self._last_fw_type:
            self.on_check_updates()

        self._update_button_states()

    def _on_manual_model_changed(self) -> None:
        if self._selected_controller() is None and not self._busy:
            self.on_check_updates()

    def on_check_updates(self) -> None:
        if self._busy:
            return
        if self._fetch_worker is not None and self._fetch_worker.isRunning():
            return
        model = self._selected_model()
        if model is None:
            return
        self._last_fw_type = model.fw_type
        include_beta = self.chk_beta.isChecked()
        self.lbl_status.setText(f"Querying 8BitDo servers for {model.name} (Type {model.fw_type})...")
        self._log(f"Checking official 8BitDo firmware for {model.name} (Type {model.fw_type}, beta={'on' if include_beta else 'off'})...")
        self.btn_check.setEnabled(False)
        self.chk_beta.setEnabled(False)

        self._fetch_worker = FetchReleasesWorker(model.fw_type, include_beta)
        self._fetch_worker.finished_ok.connect(self._on_releases_loaded)
        self._fetch_worker.failed.connect(self._on_releases_failed)
        self._fetch_worker.start()

    def _on_releases_loaded(self, fw_type: int, releases: list[FirmwareRelease]) -> None:
        self._releases = releases
        self.cmb_version.blockSignals(True)
        self.cmb_version.clear()
        for rel in releases:
            fmt = "" if rel.is_dat else " [unsupported format]"
            label = f"{rel.display_version}  ({rel.date}){fmt}"
            self.cmb_version.addItem(label, rel)
        self.cmb_version.blockSignals(False)
        self._on_version_changed()

        if releases:
            self.lbl_status.setText(f"Loaded {len(releases)} firmware release(s) from 8BitDo servers.")
            self._log(f"Server returned {len(releases)} release(s) for Type {fw_type}; latest is {releases[0].display_version}.")
        else:
            self.lbl_status.setText("No firmware releases found for this model.")
            self._log(f"No firmware releases returned for Type {fw_type}.")

        self.btn_check.setEnabled(not self._busy)
        self._update_button_states()

    def _on_releases_failed(self, err: str) -> None:
        self.lbl_status.setText(f"Server check failed: {err}")
        self._log(f"ERROR querying 8BitDo servers: {err}")
        self.btn_check.setEnabled(not self._busy)
        self._update_button_states()

    def _on_version_changed(self) -> None:
        rel = self._selected_release()
        if rel is None:
            self.txt_notes.clear()
        else:
            header = f"{rel.display_version}  |  Date: {rel.date}  |  Size: {rel.file_size} bytes  |  File: {rel.cache_filename}"
            body = rel.readme or "(No changelog text provided by 8BitDo server.)"
            self.txt_notes.setPlainText(f"{header}\n\n{body}")
        self._update_button_states()

    def _update_button_states(self) -> None:
        ctrl = self._selected_controller()
        rel = self._selected_release()
        has_ctrl = ctrl is not None
        supported = ctrl is not None and (ctrl.model is None or ctrl.model.v2_supported)
        can_use_rel = has_ctrl and supported and rel is not None and rel.is_dat

        self.btn_check.setEnabled(not self._busy)
        self.btn_refresh.setEnabled(not self._busy)
        self.btn_udev.setEnabled(not self._busy)
        self.chk_beta.setEnabled(not self._busy)
        self.cmb_version.setEnabled(not self._busy and bool(self._releases))
        self.btn_update.setEnabled(not self._busy and can_use_rel)
        self.btn_dryrun.setEnabled(not self._busy and can_use_rel)
        self.btn_local.setEnabled(not self._busy and has_ctrl and supported)

    def on_flash_local_dat(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select 8BitDo Official .dat Firmware File",
            str(DEFAULT_CACHE_DIR if DEFAULT_CACHE_DIR.exists() else Path.home()),
            "8BitDo Firmware (*.dat);;All Files (*)",
        )
        if not path_str:
            return
        dat_path = Path(path_str)
        try:
            fw = parse_dat_file(dat_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Invalid Firmware File", f"Could not parse {dat_path.name}:\n{exc}")
            return

        reply = QMessageBox.question(
            self,
            "Confirm Local Firmware Flash",
            (
                f"Flash local firmware file {dat_path.name}?\n\n"
                f"Version: V{fw.version_str}\n"
                f"Target PID: 0x{fw.pid:04x}\n"
                f"Size: {fw.payload_len} bytes @ 0x{fw.des_address:08x}\n\n"
                "Do not unplug the USB cable during flashing."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.on_flash(dry_run=False, local_dat=dat_path)

    def on_flash(self, dry_run: bool, local_dat: Path | None) -> None:
        ctrl = self._selected_controller()
        if ctrl is None:
            return
        rel = None if local_dat else self._selected_release()
        if not dry_run and local_dat is None and rel is not None:
            reply = QMessageBox.question(
                self,
                "Confirm Firmware Update",
                (
                    f"Update {ctrl.display_name} to {rel.display_version}?\n\n"
                    f"Current mode: {ctrl.mode_label}\n"
                    f"Firmware size: {rel.file_size} bytes\n\n"
                    "Keep the USB cable firmly connected until the progress bar reaches 100%."
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._busy = True
        self.progress.setValue(0)
        self._update_button_states()

        self._flash_worker = FlashWorker(ctrl, rel, local_dat, dry_run=dry_run)
        self._flash_worker.log_msg.connect(self._log)
        self._flash_worker.progress.connect(self._on_flash_progress)
        self._flash_worker.finished_ok.connect(self._on_flash_done)
        self._flash_worker.failed.connect(self._on_flash_failed)
        self._flash_worker.start()

    def _on_flash_progress(self, pct: int, stage: str) -> None:
        self.progress.setValue(max(0, min(100, pct)))
        self.lbl_status.setText(stage)

    def _on_flash_done(self, summary: FlashSummary) -> None:
        self.progress.setValue(100)
        if summary.dry_run:
            self.lbl_status.setText(f"Dry run PASSED for V{summary.firmware_version} (no flash modified).")
            QMessageBox.information(
                self,
                "Dry Run Verification Passed",
                (
                    f"All checks passed for {summary.model_name}:\n\n"
                    f"Target PID: 0x{summary.target_pid:04x}\n"
                    f"Firmware Version: V{summary.firmware_version}\n"
                    f"Payload: {summary.payload_len} bytes ({summary.chunks_total} chunks)\n"
                    f"Packet CRC-16: {'Enabled' if summary.crc_enabled else 'Disabled'}\n\n"
                    "No bytes were erased or written."
                ),
            )
        else:
            self.lbl_status.setText(f"Update complete: {summary.model_name} is now V{summary.firmware_version}.")
            QMessageBox.information(
                self,
                "Firmware Update Complete",
                (
                    f"{summary.model_name} updated to V{summary.firmware_version}!\n\n"
                    "You can now unplug the USB cable."
                ),
            )
        self._busy = False
        self._update_button_states()
        self.refresh_devices(auto_fetch=False, force=True)

    def _on_flash_failed(self, err: str) -> None:
        self.lbl_status.setText(f"Failed: {err}")
        QMessageBox.critical(self, "Firmware Operation Failed", err)
        self._busy = False
        self._update_button_states()
        self.refresh_devices(auto_fetch=False, force=True)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._poll_timer.stop()
        for worker in (self._probe_worker, self._fetch_worker, self._flash_worker):
            if worker is not None and worker.isRunning():
                worker.wait(1500)
        super().closeEvent(event)

    def on_install_udev(self) -> None:
        self._log("Installing /etc/udev/rules.d/71-8bitdo.rules via pkexec...")
        ok, msg = install_udev_rules(use_pkexec=True)
        self._log(msg)
        if ok:
            self.btn_udev.setText("Reinstall USB Rules")
            QMessageBox.information(
                self,
                "USB Rules Installed",
                f"{msg}\n\nUnplug and reconnect your 8BitDo controller to apply permissions.",
            )
        else:
            QMessageBox.warning(self, "USB Rules Installation Failed", msg)
        self.refresh_devices(auto_fetch=False, force=True)


def run_gui() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("8BitDo Firmware Updater")
    app.setStyleSheet(DARK_STYLESHEET)
    win = MainWindow()
    win.show()
    return app.exec()
