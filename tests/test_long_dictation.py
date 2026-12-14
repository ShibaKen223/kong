"""A dictation that runs past max_record_s becomes a meeting instead of stopping.

Classes and meetings were being recorded with dictation: it stopped by itself at the limit
and everything said after that was lost. These drive the App's controller with stand-ins for
the mic, the panel and the tray.
"""

import time
from datetime import datetime

import numpy as np
import pytest

from kong import audio
from kong.config import Config

try:
    from kong import app as kapp
except Exception as e:  # no tkinter / pystray / display (the Linux CI job): Windows CI runs these
    pytest.skip(f"kong.app does not import here: {e}", allow_module_level=True)

SR = audio.SR


def speech(seconds):
    t = np.arange(int(seconds * SR))
    return (0.3 * np.sin(t * 0.07) * (1 + 0.3 * np.sin(t * 0.0013))).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SR), np.float32)


class Recorder(audio.Recorder):
    """Already holds `clip`, as if the mic had been recording it all along."""

    def __init__(self, clip):
        super().__init__("")
        self._chunks, self._n, self._sr = [clip], len(clip), SR
        self._stream = object()
        self.stopped = False

    def start(self):
        raise AssertionError("the mic is already open")

    def _close(self):
        self._stream = None
        self.stopped = True


class Engine:
    id, label, incremental, live_preview = "fake", "Fake", False, False

    def __init__(self):
        self.calls = 0

    def transcribe(self, clip, glossary=None):
        self.calls += 1
        return f"第{self.calls}段"


class Panel:
    def __init__(self):
        self.shown = []

    def show(self, kind, title, text="", hint="", hide_after=2.0):
        self.shown.append((kind, title, text, hint))

    def show_working(self, *a, **k):
        pass

    def show_listening(self, *a, **k):
        pass

    def set_text(self, *a):
        pass


class Tray:
    def refresh(self):
        pass

    def set_state(self, *a):
        pass


class Polisher:
    available = False
    status = "不整理"

    def start(self):
        pass


class Segmenter:
    cancelled = False

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("KONG_HOME", str(tmp_path / "home"))
    cfg = Config(polish="none", meeting_dir=str(tmp_path / "meetings"))
    a = kapp.App(cfg)  # builds no Tk window, loads no model, hooks no key
    a.engine = Engine()
    a.panel, a.tray, a.polisher = Panel(), Tray(), Polisher()
    a._rec_token = 3
    a._rec_started = time.monotonic() - 300
    a.state = "recording"
    yield a
    if a.meeting is not None:
        a.meeting._stop.set()


def five_minutes():
    return np.concatenate([np.concatenate([speech(9), silence(0.8)]) for _ in range(31)])


def test_long_dictation_keeps_recording_as_a_meeting(app):
    clip = five_minutes()
    app.recorder = Recorder(clip)
    seg = app._segmenter = Segmenter()
    pasted = []
    app._stop_recording = lambda: pasted.append("pasted")

    app._dictation_to_meeting()

    assert app.state == "meeting"
    assert not pasted, "nothing is pasted: the words go into the meeting"
    assert not app.recorder.stopped, "the mic keeps recording"
    assert seg.cancelled and app._segmenter is None
    assert app._rec_token == 4  # the preview and segmenter threads see they are done
    m = app.meeting
    # The meeting's clock and file name start when the dictation started, not now.
    assert abs((datetime.now() - m.started).total_seconds() - len(clip) / SR) < 5
    assert app.panel.shown[-1][1] == "已自動改成會議記錄，繼續錄音中"

    # Not a word of the first five minutes is lost: the meeting picks up the whole backlog.
    m._stop.set()
    m._thread.join(5)
    m._take()
    m._drain(final=False)
    assert m.lines and m.lines[0].t == 0.0
    assert app.engine.calls >= len(clip) / SR / 25


def test_long_dictation_falls_back_to_pasting_when_the_folder_fails(app, monkeypatch):
    app.recorder = Recorder(five_minutes())
    app._segmenter = None
    pasted = []
    app._stop_recording = lambda: pasted.append("pasted")
    monkeypatch.setattr(app, "_begin_meeting", lambda started=None: "會議記錄資料夾無法寫入：denied")

    app._dictation_to_meeting()

    assert pasted == ["pasted"]


def test_hotkey_ends_a_meeting_only_when_asked_twice(app, monkeypatch):
    app.recorder = Recorder(silence(1))
    app._segmenter = None
    app._dictation_to_meeting()
    stopped = []
    monkeypatch.setattr(app, "stop_meeting", lambda: stopped.append(1))

    app._on_double()
    assert not stopped
    assert app.panel.shown[-1][1] == "要結束會議記錄嗎？"

    app._on_double()
    assert stopped == [1]


def test_confirm_runs_out(app, monkeypatch):
    app.recorder = Recorder(silence(1))
    app._segmenter = None
    app._dictation_to_meeting()
    stopped = []
    monkeypatch.setattr(app, "stop_meeting", lambda: stopped.append(1))

    app._on_double()
    app._meeting_stop_armed_until = time.monotonic() - 0.1  # the confirm window has passed
    app._on_double()
    assert not stopped
    assert app.panel.shown[-1][1] == "要結束會議記錄嗎？"


def test_time_limit_event_starts_the_handoff(app, monkeypatch):
    app.recorder = Recorder(silence(1))
    app._segmenter = None
    called = []
    monkeypatch.setattr(app, "_dictation_to_meeting", lambda: called.append(1))
    kapp.threading.Thread(target=app._controller, daemon=True).start()
    app._events.put(f"timeout:{app._rec_token - 1}")  # an old dictation's timer: ignored
    app._events.put(f"timeout:{app._rec_token}")
    t = time.monotonic()
    while not called and time.monotonic() - t < 3:
        time.sleep(0.02)
    assert called == [1]
