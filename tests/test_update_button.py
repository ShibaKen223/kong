"""The 檢查更新 button: look for a new version by hand, and install it when asked.

The background updater (see test_update.py for the file handling) installs only when the PC is
idle; the button is for someone who does not want to wait. These drive the App's update methods
with a fake GitHub, so no window, network or real install is involved.
"""

import hashlib
import time
import zipfile

import pytest

from kong import __version__, update
from kong.config import Config

try:
    from kong import app as kapp
except Exception as e:  # no tkinter / pystray / display (the Linux CI job): Windows CI runs these
    pytest.skip(f"kong.app does not import here: {e}", allow_module_level=True)

NEW = "9.9.9"


class Tray:
    def __init__(self):
        self.states = []

    def set_state(self, state, tooltip=None):
        self.states.append(state)

    def refresh(self):
        pass


@pytest.fixture
def app(tmp_path):
    a = kapp.App(Config(polish="none", meeting_dir=str(tmp_path / "meetings")))
    a.tray = Tray()
    a.state = "idle"
    return a


@pytest.fixture
def release(tmp_path):
    """A release of NEW that can be downloaded from disk."""
    zip_path = tmp_path / "k.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("Kong/Kong.exe", b"new exe")
        z.writestr("Kong/_internal/lib.dll", b"lib")
    data = zip_path.read_bytes()
    return update.Release(NEW, zip_path.as_uri(), len(data), hashlib.sha256(data).hexdigest())


@pytest.fixture
def github(monkeypatch, release):
    """update.latest() answers with `release`; github.calls counts the questions."""

    class Fake:
        calls = 0
        answer = release

    def latest(timeout=20):
        Fake.calls += 1
        if isinstance(Fake.answer, Exception):
            raise Fake.answer
        return Fake.answer

    monkeypatch.setattr(update, "latest", latest)
    return Fake


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """Pretend this is the packaged app; records what would have been started."""
    target = tmp_path / "Kong"
    target.mkdir()
    started, quits = [], []
    monkeypatch.setattr(update, "install_dir", lambda: target)
    monkeypatch.setattr(update, "launch_apply", lambda exe, to, version: started.append((exe, to, version)))
    return target, started, quits


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# --- looking for and downloading a new version ------------------------------------------------


def test_a_newer_version_is_downloaded_and_waits(app, github):
    app._look_for_update(force=True)
    assert app.update_ready == NEW
    assert update.staged_exe(NEW) is not None
    assert "已下載好" in app.update_status
    assert not app.update_busy


def test_the_newest_version_says_so(app, github):
    github.answer = update.Release(__version__, "file:///x", 1, "0" * 64)
    app._look_for_update(force=True)
    assert app.update_ready is None
    assert "最新版" in app.update_status


def test_no_installable_release_says_so(app, github):
    github.answer = None
    app._look_for_update(force=True)
    assert app.update_ready is None
    assert "找不到" in app.update_status


def test_offline_is_reported_not_raised(app, github):
    github.answer = OSError("getaddrinfo failed")
    app._look_for_update(force=True)
    assert app.update_ready is None
    assert "檢查更新失敗" in app.update_status
    assert not app.update_busy  # the button works again


def test_a_bad_download_is_reported_and_not_kept(app, github, release):
    github.answer = update.Release(NEW, release.url, release.size, "0" * 64)
    app._look_for_update(force=True)
    assert app.update_ready is None
    assert "下載失敗" in app.update_status
    assert update.staged_exe(NEW) is None


def test_a_version_that_failed_three_times_is_left_to_the_button(app, github):
    for _ in range(3):
        update._note_failure(NEW)
    app._look_for_update()  # the background check does not try it again
    assert app.update_ready is None
    assert "失敗過" in app.update_status
    app._look_for_update(force=True)  # the person asked
    assert app.update_ready == NEW


def test_once_downloaded_it_is_not_fetched_again(app, github):
    app._look_for_update(force=True)
    app._look_for_update(force=True)
    assert github.calls == 1


# --- the button -------------------------------------------------------------------------------


def test_the_button_looks_for_a_version_in_the_background(app, github, installed):
    app.update_now()
    assert wait_until(lambda: app.update_ready == NEW)
    assert wait_until(lambda: not app.update_busy)
    assert installed[1] == [], "looking is not installing: that takes a second press"


def test_the_second_press_installs_and_quits(app, github, installed, monkeypatch):
    target, started, quits = installed
    monkeypatch.setattr(app, "quit", lambda: quits.append(True))
    app._look_for_update(force=True)
    exe = update.staged_exe(NEW)

    app.update_now()

    assert started == [(exe, target, NEW)]
    assert quits == [True]
    assert app.state == "updating"


@pytest.mark.parametrize("state", ["recording", "busy", "meeting", "saving"])
def test_it_does_not_restart_in_the_middle_of_something(app, github, installed, monkeypatch, state):
    target, started, quits = installed
    monkeypatch.setattr(app, "quit", lambda: quits.append(True))
    app._look_for_update(force=True)
    app.state = state

    app.update_now()

    assert started == [] and quits == []
    assert app.update_ready == NEW, "still waiting: pressing again later works"
    assert "再按一次" in app.update_status


def test_a_failed_start_gives_up_that_download_and_goes_on(app, github, installed, monkeypatch):
    target, started, quits = installed
    monkeypatch.setattr(app, "quit", lambda: quits.append(True))

    def broken(exe, to, version):
        raise OSError("blocked by antivirus")

    monkeypatch.setattr(update, "launch_apply", broken)
    app._look_for_update(force=True)

    app.update_now()

    assert quits == []
    assert app.state == "idle"
    assert app.update_ready is None
    assert "沒辦法啟動更新" in app.update_status


def test_a_copy_that_cannot_update_itself_says_why(app, github, monkeypatch):
    monkeypatch.setattr(update, "install_dir", lambda: None)  # running from source
    app.update_now()
    assert "不能自己更新" in app.update_status
    assert github.calls == 0 and not app.update_busy


def test_a_second_press_while_looking_does_not_start_another_look(app, github, installed):
    assert app._update_lock.acquire(blocking=False)  # a check is under way
    try:
        app.update_now()
        time.sleep(0.1)
        assert github.calls == 0
    finally:
        app._update_lock.release()
