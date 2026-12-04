import sys

import pytest

pytest.importorskip("PIL")  # kong.app pulls in the UI; the Linux CI job installs no UI packages

from kong import app as kapp
from kong.config import Config


@pytest.fixture
def fake_app(monkeypatch):
    """An App with only its config, and a fake Run-key entry instead of the real registry."""
    monkeypatch.setattr(kapp, "IS_WIN", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    reg = {"on": False, "writes": 0}

    def set_autostart(on):
        reg["on"] = on
        reg["writes"] += 1

    monkeypatch.setattr(kapp.App, "autostart_enabled", staticmethod(lambda: reg["on"]))
    monkeypatch.setattr(kapp.App, "_set_autostart", staticmethod(set_autostart))
    a = object.__new__(kapp.App)
    a.cfg = Config()
    return a, reg


def test_first_run_turns_autostart_on(fake_app):
    a, reg = fake_app
    a.apply_autostart_default()
    assert reg["on"] is True
    assert a.cfg.autostart_default_applied is True
    assert Config.load().autostart_default_applied is True


def test_user_choice_to_turn_it_off_is_kept(fake_app):
    a, reg = fake_app
    a.cfg.autostart_default_applied = True
    a.apply_autostart_default()
    assert reg["on"] is False and reg["writes"] == 0


def test_existing_entry_is_pointed_at_this_exe(fake_app):
    a, reg = fake_app
    a.cfg.autostart_default_applied = True
    reg["on"] = True
    a.apply_autostart_default()
    assert reg["on"] is True and reg["writes"] == 1


def test_source_run_does_not_touch_registry(fake_app, monkeypatch):
    a, reg = fake_app
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    a.apply_autostart_default()
    assert reg["writes"] == 0 and a.cfg.autostart_default_applied is False
