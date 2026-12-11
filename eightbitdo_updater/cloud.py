"""Official 8BitDo firmware catalog API client and local cache."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Callable
import urllib.error
import urllib.request

STABLE_SERVERS = (
    "http://dl.8bitdo.com:8080",
    "http://dl.8bitdo.cn:8080",
)
BETA_SERVER = "http://beta.8bitdo.com:8080"

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "8bitdo-fw-updater"
USER_AGENT = "8BitDoFirmwareUpdater/2.52 (Linux native)"


@dataclass(frozen=True)
class FirmwareRelease:
    fw_type: int
    version: str
    version_num: float
    beta: str
    file_name: str
    file_path_name: str
    file_size: int
    date: str
    readme: str
    server_base: str
    md5: str = ""

    @property
    def is_beta(self) -> bool:
        return bool(self.beta and self.beta.strip() not in ("", "0", "None"))

    @property
    def is_dat(self) -> bool:
        return self.file_path_name.lower().endswith(".dat")

    @property
    def is_ufw(self) -> bool:
        return self.file_path_name.lower().endswith(".ufw")

    @property
    def display_version(self) -> str:
        if self.is_beta:
            return f"V{self.version} ({self.beta})"
        return f"V{self.version}"

    @property
    def download_url(self) -> str:
        path = self.file_path_name if self.file_path_name.startswith("/") else f"/{self.file_path_name}"
        return f"{self.server_base}{path}"

    @property
    def cache_filename(self) -> str:
        base = Path(self.file_path_name).name or f"type{self.fw_type}_v{self.version}.dat"
        return base


def _parse_version_num(raw_ver: object) -> tuple[str, float]:
    if isinstance(raw_ver, (int, float)):
        vnum = float(raw_ver)
        return f"{vnum:.2f}", vnum
    text = str(raw_ver or "0").strip()
    try:
        vnum = float(text)
        if "." not in text:
            return f"{vnum:.2f}", vnum
        return text, vnum
    except ValueError:
        return text, 0.0


def _query_server(base_url: str, fw_type: int, include_beta: bool, language: str = "en", timeout: float = 15.0) -> list[FirmwareRelease]:
    url = f"{base_url}/firmware/select"
    headers = {
        "Type": str(fw_type),
        "Beta": "1" if include_beta else "0",
        "Language": language,
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    payload = json.loads(raw)
    items = payload.get("list") or []
    releases: list[FirmwareRelease] = []
    for item in items:
        ver_str, ver_num = _parse_version_num(item.get("version"))
        beta = str(item.get("beta") or "").strip()
        file_name = str(item.get("fileName") or "").strip()
        file_path_name = str(item.get("filePathName") or "").strip()
        if not file_path_name:
            continue
        file_size = int(item.get("fileSize") or 0)
        date = str(item.get("date") or "").strip()
        readme = str(item.get("readme_en") or item.get("readme") or "").strip()
        md5 = str(item.get("md5") or "").strip().lower()
        releases.append(
            FirmwareRelease(
                fw_type=fw_type,
                version=ver_str,
                version_num=ver_num,
                beta=beta,
                file_name=file_name,
                file_path_name=file_path_name,
                file_size=file_size,
                date=date,
                readme=readme,
                server_base=base_url,
                md5=md5,
            )
        )
    return releases


def fetch_firmware_list(
    fw_type: int,
    include_beta: bool = False,
    language: str = "en",
    timeout: float = 15.0,
) -> list[FirmwareRelease]:
    """Query official 8BitDo servers for available firmware releases for a model Type ID."""
    releases: list[FirmwareRelease] = []
    seen_keys: set[tuple[str, str, int]] = set()
    last_err: Exception | None = None

    def _add_unique(items: list[FirmwareRelease]) -> None:
        for rel in items:
            key = (rel.version, rel.beta.lower(), rel.file_size)
            if key not in seen_keys:
                seen_keys.add(key)
                releases.append(rel)

    # Always query stable catalog first (with CN fallback if primary times out)
    stable_ok = False
    for srv in STABLE_SERVERS:
        try:
            _add_unique(_query_server(srv, fw_type, include_beta=False, language=language, timeout=timeout))
            stable_ok = True
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    if include_beta:
        try:
            _add_unique(_query_server(BETA_SERVER, fw_type, include_beta=True, language=language, timeout=timeout))
            stable_ok = True
        except Exception as exc:  # noqa: BLE001
            last_err = exc

    if not stable_ok and last_err is not None:
        raise RuntimeError(f"Failed to query 8BitDo firmware servers: {last_err}") from last_err

    # Sort newest version first (stable preferred over beta on equal version number)
    releases.sort(key=lambda r: (r.version_num, not r.is_beta, r.date), reverse=True)
    return releases


def download_firmware(
    release: FirmwareRelease,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    force: bool = False,
    timeout: float = 30.0,
    progress_cb: Callable[[int, int], None] | None = None,
) -> Path:
    """Download a firmware .dat file from 8BitDo servers into local cache."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / release.cache_filename

    if not force and target.exists():
        size = target.stat().st_size
        if size > 28 and (release.file_size == 0 or size == release.file_size):
            if progress_cb:
                progress_cb(size, size)
            return target

    req = urllib.request.Request(release.download_url, headers={"User-Agent": USER_AGENT})
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
            total = int(resp.headers.get("Content-Length") or release.file_size or 0)
            done = 0
            while True:
                chunk = resp.read(16384)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if progress_cb:
                    progress_cb(done, total)
        if release.file_size > 0 and tmp.stat().st_size != release.file_size:
            raise RuntimeError(
                f"Downloaded size mismatch for {release.cache_filename}: "
                f"got {tmp.stat().st_size}, expected {release.file_size}"
            )
        tmp.replace(target)
        return target
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
