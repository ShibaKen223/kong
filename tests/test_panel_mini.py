"""聽寫時的面板 can shrink to a pill in the corner: the full card covered slides in a class."""

import pytest

from kong.config import PANEL_MINI_AFTER_S, PANEL_SIZES, Config


def test_every_panel_size_has_a_timing():
    assert set(PANEL_MINI_AFTER_S) == set(PANEL_SIZES)
    assert PANEL_MINI_AFTER_S["full"] is None and PANEL_MINI_AFTER_S["mini"] == 0


def test_panel_size_defaults_to_auto_and_survives_bad_values(tmp_path):
    assert Config().panel_size == "auto"
    path = tmp_path / "config.json"
    path.write_text('{"panel_size": "huge"}', encoding="utf-8")
    assert Config.load(path).panel_size == "auto"
    path.write_text('{"panel_size": "mini"}', encoding="utf-8")
    assert Config.load(path).panel_size == "mini"


def test_mini_pill_is_much_smaller_than_the_card():
    pytest.importorskip("PIL")
    try:
        from kong.ui.panel import Painter, View
    except ImportError as e:  # no tkinter
        pytest.skip(str(e))
    p = Painter(1.0)
    voice = [0.5] * 96
    full = p.render(View("listen", "聽寫中", "那個我們明天開會", "講完按一下", "1:06", 0.5, 66, voice))
    mini = p.render(View("listen", "聽寫中", "那個我們明天開會", "講完按一下", "1:06", 0.5, 66, voice, mini=True))
    assert mini.width * mini.height < full.width * full.height / 3
    # Only listening shrinks: results are meant to be read.
    done = p.render(View("ok", "已貼上", "那個我們明天開會", mini=True))
    assert done.size[0] == full.size[0]
