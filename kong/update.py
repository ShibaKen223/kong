"""Keeping the installed KONG up to date by itself.

1. Every few hours the running KONG asks GitHub for the latest release.
2. A newer one is downloaded (checked against the SHA256 GitHub publishes) and unpacked into
   the update folder, next to the models.
3. When KONG has nothing to do and nobody has touched the PC for a few minutes, it starts the
   NEW Kong.exe with `apply-update` and quits. That copy waits for the old one to exit, puts
   the new files into the install folder (keeping the old ones until the copy is complete,
   and putting them back if it fails), and starts KONG again in the tray.

The 檢查更新 button in the settings window does the same by hand: look now, and install at once
(without waiting for the PC to be idle) when the person says so.

Settings, models, 常用詞 and meeting notes live elsewhere, so nothing else is touched.

The `apply-update` command line is run by the NEW version on behalf of an OLDER one: keep it
working the same way in every future version.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__, models, paths

log = logging.getLogger(__name__)

REPO = "ShibaKen223/kong"
ASSET = "Kong-windows-x64.zip"
# For testing an update end to end: point at a JSON file shaped like GitHub's latest release.
FEED = os.environ.get("KONG_UPDATE_FEED") or f"https://api.github.com/repos/{REPO}/releases/latest"
APPLY = "apply-update"
_MOVED = ".old"  # suffix of the previous files while the new ones are copied in
_DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str


def parse_version(s: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in s.strip().lstrip("vV").split("."))
    except ValueError:
        return ()


def is_newer(candidate: str, current: str = __version__) -> bool:
    c, now = parse_version(candidate), parse_version(current)
    return bool(c) and bool(now) and c > now


def pick(data: dict) -> Release | None:
    """The zip of a GitHub release, if it has one with a published SHA256."""
    if data.get("draft") or data.get("prerelease"):
        return None
    version = str(data.get("tag_name", "")).lstrip("vV")
    for a in data.get("assets") or []:
        if a.get("name") != ASSET:
            continue
        digest = str(a.get("digest") or "")
        if not digest.startswith("sha256:") or len(digest) != 7 + 64:
            log.warning("release %s has no SHA256 for %s: not using it", version, ASSET)
            return None
        return Release(version, a["browser_download_url"], int(a.get("size") or 0), digest[7:].lower())
    return None


def latest(timeout: float = 20) -> Release | None:
    req = urllib.request.Request(
        FEED, headers={"User-Agent": f"Kong/{__version__}", "Accept": "application/vnd.github+json"}
    )
    with models._opener.open(req, timeout=timeout) as resp:
        return pick(json.loads(resp.read().decode("utf-8")))


# --- where things are -----------------------------------------------------------------


def install_dir() -> Path | None:
    """The folder of the running Kong.exe, if this is the packaged app and it can be updated."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    d = Path(sys.executable).resolve().parent
    probe = d / ".kong-write-test"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        log.info("cannot write to %s: no automatic updates", d)
        return None
    return d


def _staged(version: str) -> Path:
    return paths.updates_dir() / f"Kong-{version}"


def staged_exe(version: str) -> Path | None:
    exe = _staged(version) / "Kong" / "Kong.exe"
    return exe if exe.is_file() and (_staged(version) / "ready").is_file() else None


def _failed_file() -> Path:
    return paths.updates_dir() / "failed.json"


def failed_versions() -> dict[str, int]:
    try:
        return json.loads(_failed_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _note_failure(version: str) -> None:
    seen = failed_versions()
    seen[version] = seen.get(version, 0) + 1
    try:
        _failed_file().write_text(json.dumps(seen), encoding="utf-8")
    except OSError:
        pass


def gave_up_on(version: str) -> bool:
    """Stop retrying a version whose install failed three times."""
    return failed_versions().get(version, 0) >= 3


def clean(keep: str = "") -> None:
    """Remove downloads and unpacked copies other than `keep` (the one waiting to be applied)."""
    for p in paths.updates_dir().iterdir():
        if p.name == "failed.json" or (keep and p.name in (f"Kong-{keep}", f"Kong-{keep}.zip")):
            continue
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass  # still running from there (the copy that applied the update): next time


# --- download and unpack --------------------------------------------------------------


def _unpack(archive: Path, out: Path) -> None:
    root = out.resolve()
    with zipfile.ZipFile(archive) as z:
        for m in z.infolist():
            target = (out / m.filename).resolve()
            if root != target and root not in target.parents:
                raise models.DownloadError(f"{archive.name}: 壓縮檔裡有不安全的路徑 {m.filename}")
        z.extractall(out)


def prepare(
    rel: Release,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Download and unpack a release. Returns the new Kong.exe.

    `progress(bytes_so_far, total_bytes)` is called while the zip downloads."""
    if exe := staged_exe(rel.version):
        return exe
    clean()
    zip_path = paths.updates_dir() / f"Kong-{rel.version}.zip"
    on_bytes = (lambda n: progress(n, rel.size)) if progress else (lambda n: None)
    models._fetch(models.Source(rel.url, zip_path.name, rel.size, rel.sha256), zip_path, on_bytes, cancel)
    out = _staged(rel.version)
    shutil.rmtree(out, ignore_errors=True)
    _unpack(zip_path, out)
    zip_path.unlink()
    exe = out / "Kong" / "Kong.exe"
    if not exe.is_file():
        raise models.DownloadError(f"{ASSET} 裡找不到 Kong.exe")
    (out / "ready").write_text(rel.version, encoding="utf-8")
    log.info("update %s ready at %s", rel.version, exe)
    return exe


def launch_apply(new_exe: Path, target: Path, version: str) -> None:
    """Start the new Kong.exe to swap the files once this process has exited."""
    subprocess.Popen(
        [str(new_exe), APPLY, "--pid", str(os.getpid()), "--to", str(target), "--version", version],
        cwd=str(new_exe.parent),  # never the install folder: it is about to be replaced
        creationflags=_DETACHED,
        close_fds=True,
    )


# --- run by the new Kong.exe: swap the files -------------------------------------------


def _wait_for_exit(pid: int, timeout: float) -> bool:
    if sys.platform != "win32":
        return True
    import ctypes

    SYNCHRONIZE = 0x00100000
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(SYNCHRONIZE, False, pid)
    if not h:
        return True  # already gone
    try:
        return k32.WaitForSingleObject(h, int(timeout * 1000)) == 0
    finally:
        k32.CloseHandle(h)


def _retry(fn, tries: int = 20, wait: float = 0.5):
    """Antivirus scanners and Explorer hold files for a moment after a process exits."""
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def swap(new_dir: Path, target: Path) -> None:
    """Replace what is in `target` with the contents of `new_dir`.

    The old entries are first renamed in place (same folder, so instant and undoable). If
    copying the new ones fails, they are removed and the old ones renamed back."""
    names = [p.name for p in new_dir.iterdir() if p.name != "ready"]
    moved: list[str] = []
    copied: list[str] = []
    try:
        for name in names:
            old = target / name
            if old.exists():
                parked = target / (name + _MOVED)
                if parked.exists():
                    _retry(lambda: shutil.rmtree(parked) if parked.is_dir() else parked.unlink())
                _retry(lambda: old.rename(parked))
                moved.append(name)
        for name in names:
            src, dst = new_dir / name, target / name
            copied.append(name)  # before copying: a half-done copy is removed too
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
    except Exception:
        log.exception("update: copying the new files failed, putting the old ones back")
        for name in copied:
            dst = target / name
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            else:
                dst.unlink(missing_ok=True)
        for name in moved:
            _retry(lambda: (target / (name + _MOVED)).rename(target / name))
        raise
    for name in moved:
        parked = target / (name + _MOVED)
        try:
            if parked.is_dir():
                shutil.rmtree(parked)
            else:
                parked.unlink()
        except OSError:
            log.warning("update: could not remove %s (removed next time)", parked)


def remove_leftovers(target: Path) -> None:
    """Old files an update could not delete right away (still locked at that moment)."""
    for name in ("Kong.exe" + _MOVED, "_internal" + _MOVED):
        p = target / name
        try:
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
        except OSError:
            pass


def apply_main(args: list[str]) -> int:
    """`Kong.exe apply-update --pid N --to DIR --version V`, run from the unpacked new version."""
    from . import log as klog

    klog.setup()
    opts = dict(zip(args[::2], args[1::2]))
    pid, target, version = int(opts.get("--pid", "0")), Path(opts["--to"]), opts.get("--version", "?")
    new_dir = Path(sys.executable).resolve().parent
    log.info("update: installing %s into %s", version, target)
    ok = False
    if not _wait_for_exit(pid, 120):
        log.error("update: the running KONG did not exit; not updating")
    else:
        try:
            swap(new_dir, target)
            ok = True
            log.info("update: %s installed", version)
        except Exception:
            _note_failure(version)
    exe = target / "Kong.exe"
    try:
        subprocess.Popen([str(exe), "--background"], cwd=str(target), creationflags=_DETACHED, close_fds=True)
    except OSError:
        log.exception("update: could not start KONG again")
    return 0 if ok else 1
