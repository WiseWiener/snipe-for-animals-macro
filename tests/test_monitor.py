"""The whole macro on the simulator: Training Monitor, Disconnect Watch,
watchers and the engine's window handling (virtual clock, no real time).

These prove the logic against a *simulated* game. They say nothing about the
real game's look; that needs real screenshots (docs/TESTING.md)."""
import pytest

from sfa_macro import calibration as cal
from sfa_macro.config import Region, WatcherRule
from sfa_macro.core.state import EngineStatus, GameState


def range_info(rig):
    return rig.engine.stats.snapshot()["info"].get("range", {})


@pytest.fixture
def rig(rig_factory):
    def make(**kw):
        r = rig_factory(**kw)
        r._notes = []
        orig = r.engine.events.emit

        def emit(kind, payload=None):
            if kind == "notify":
                r._notes.append(payload)
            return orig(kind, payload)
        r.engine.events.emit = emit
        return r
    return make


def titles(r):
    return " | ".join(f"{n['title']}: {n['message']}" for n in r._notes)


def test_auto_calibration_finds_the_bar(rig):
    r = rig()
    assert r.cal.reading is not None and r.cal.reading.source == "ocr" and r.cal.method == "auto"
    reg = r.profile.range.region
    bx, by, bw, bh = r.game.o.bar_rect
    # The region covers the bar's text and stays near the top of the window.
    assert reg.x <= bx + bw * 0.3 and reg.x + reg.w >= bx + bw * 0.7 and reg.y < 0.15


def test_monitoring_measures_rate_and_never_sends_input(rig):
    r = rig()
    r.run(150)
    info = range_info(r)
    assert r.engine.stats.get("readings_ok") >= 50
    assert r.engine.stats.get("readings_failed") == 0
    expected = r.game.o.per_shot / r.game.o.shot_interval_s * 60
    assert info["rate_per_min"] == pytest.approx(expected, rel=0.1)
    assert info["eta_s"] is not None and info["eta_s"] > 0
    per_sample = r.game.o.per_shot * r.profile.range.sample_interval_s / r.game.o.shot_interval_s
    assert info["current"] == pytest.approx(r.game.range, abs=per_sample * 2)     # at most a sample behind
    assert r.engine.state == GameState.TRAINING
    assert r.platform.input_log == []                 # observation only
    r.stop()


def test_gate_and_new_area_alert(rig):
    r = rig(start_range=700)
    r.run(40)
    info = range_info(r)
    assert r.engine.stats.get("gates") >= 1
    assert info["gate"] == 3000 and info["area"] == "JUNGLE"
    assert "New area" in titles(r) or "area" in titles(r).lower()
    r.stop()


def test_target_range_alert_fires_once(rig):
    r = rig(profile_edit=lambda p: setattr(p.range, "target_range", 300))
    r.run(80)
    assert titles(r).count("Target") == 1
    r.stop()


def test_stall_detected_then_recovers(rig):
    r = rig(stop_training_at=60, resume_training_at=400)
    r.run(55)
    assert r.engine.state == GameState.TRAINING
    r.run(300, until=lambda x: x.engine.state == GameState.TRAINING_STALLED)
    assert r.engine.state == GameState.TRAINING_STALLED
    stalled_at = r.sim_elapsed
    # Not before the configured minimum, not absurdly late.
    assert 60 + r.profile.range.stall_after_s - 5 <= stalled_at <= 60 + 300
    assert r.engine.stats.get("stalls") == 1 and "stopped" in titles(r).lower()
    assert r.engine.status == EngineStatus.RUNNING            # pause_on_stall is off by default
    r.run(500 - r.sim_elapsed + 10, until=lambda x: x.engine.state == GameState.TRAINING)
    assert r.engine.state == GameState.TRAINING
    r.stop()


def test_pause_on_stall_when_enabled(rig):
    r = rig(stop_training_at=20, profile_edit=lambda p: setattr(p.range, "pause_on_stall", True))
    r.run(400)
    assert r.engine.status == EngineStatus.PAUSED
    r.stop()


def test_bar_hidden_reports_not_visible_and_recovers(rig):
    r = rig(hide_bar_at=30, show_bar_at=150)
    r.run(140)
    assert r.engine.state == GameState.RANGE_NOT_VISIBLE
    assert "not visible" in titles(r).lower()
    r.run(30)
    assert r.engine.state == GameState.TRAINING
    r.stop()


def test_garbled_ocr_never_produces_impossible_readings(rig):
    r = rig(ocr_garble=0.3, ocr_fail=0.1, seed=3)
    seen = []
    for _ in range(30):
        r.run(5)
        cur = range_info(r).get("current")
        if cur is not None:
            seen.append(cur)
    assert len(seen) > 20
    assert all(b >= a - 1 for a, b in zip(seen, seen[1:], strict=False)), seen        # never goes backwards
    assert max(seen) <= r.game.range + 1                                 # never ahead of the game
    assert r.engine.stats.get("stalls") == 0
    r.stop()


def _sample_fill(r):
    frame = r.platform.capture(r.platform.window())
    bx, by, bw, bh = r.game.o.bar_rect
    px, py = int((bx + 0.01) * frame.image.shape[1]), int((by + bh * 0.2) * frame.image.shape[0])
    return cal.sample_color(frame, px, py)


def test_bar_reader_without_ocr_after_tight_manual_selection(rig):
    r = rig(ocr_available=False, calibrate=False)
    with pytest.raises(cal.CalibrationError):
        cal.auto_calibrate_range(r.platform, r.profile)
    frame = r.platform.capture(r.platform.window())
    c = cal.manual_range_region(r.platform, r.profile, frame, Region(*r.game.o.bar_rect))
    cal.apply_range_calibration(r.profile, c)
    r.profile.range.fill_color = _sample_fill(r)
    assert r.profile.range.bar_extent == [0.0, 1.0]
    r.run(120)
    info = range_info(r)
    assert info["source"] == "bar"
    assert info["fraction"] == pytest.approx(r.game.range / r.game.gate()[1], abs=0.04)
    assert r.engine.stats.get("readings_ok") >= 30
    r.stop()


def test_bar_reader_takes_over_when_ocr_stops(rig):
    r = rig()                                   # auto-calibrated: a loose box around the text
    r.profile.range.fill_color = _sample_fill(r)
    assert r.profile.range.bar_extent is None
    r.run(40)                                   # the bar's ends are learned from OCR frames
    r.game.o.ocr_available = False
    r.run(40)
    info = range_info(r)
    assert info["source"] == "bar" and info["estimated"]
    assert r.game.range < 750                         # still in the first area
    assert info["gate"] == 750                        # scaled to the gate OCR last read
    assert info["current"] == pytest.approx(r.game.range, abs=750 * 0.03)
    assert info["rate_per_min"] == pytest.approx(400, rel=0.15) and info["eta_s"] > 0
    assert r.engine.stats.get("stalls") == 0
    r.stop()


def test_bar_reader_notices_a_gate_without_ocr(rig):
    r = rig(start_range=560)
    r.profile.range.fill_color = _sample_fill(r)
    r.run(20)                                         # extent learned from OCR
    r.game.o.ocr_available = False
    r.run(60)                                         # bar fills, empties: next area
    info = range_info(r)
    assert r.game.area_index == 1
    assert r.engine.stats.get("gates") == 1
    assert "unlocked" in titles(r) and "not known" in titles(r)
    assert info["gate"] == 1.0 and info["fraction"] == pytest.approx(r.game.range / 3000, abs=0.04)
    assert r.engine.stats.get("stalls") == 0
    r.stop()


def test_bar_reader_is_not_guessed_without_extent(rig):
    r = rig()
    r.profile.range.fill_color = _sample_fill(r)
    r.game.o.ocr_available = False              # OCR gone before any extent was learned
    r.run(90)
    assert r.engine.state == GameState.RANGE_NOT_VISIBLE   # says so, rather than reading 0 %
    r.stop()


def test_disconnect_detected_without_clicking(rig):
    r = rig(disconnect_at=40)
    r.run(70)
    assert r.engine.state == GameState.DISCONNECTED
    assert r.engine.stats.get("disconnects") == 1
    assert "idle" in titles(r).lower() or "disconnect" in titles(r).lower()
    assert r.platform.input_log == []                 # never clicks Reconnect
    r.run(60)
    assert r.engine.stats.get("disconnects") == 1     # notified once, no loop
    r.stop()


def test_minimized_roblox_waits_and_resumes(rig):
    r = rig(minimize_at=30, restore_at=90)
    r.run(60)
    assert r.engine.state == GameState.MINIMIZED and r.engine.is_alive()
    r.run(60)
    assert r.engine.state == GameState.TRAINING
    assert r.engine.stats.get("stalls") == 0
    r.stop()


def test_closed_roblox_stops_after_grace(rig):
    r = rig(close_at=20)
    r.run(60)
    assert not r.engine.is_alive() or r.engine.status == EngineStatus.STOPPED
    assert "Roblox" in r.engine.last_reason
    assert r.platform.input_log == []


def _popup_rule(r, action):
    r.game.popup_visible = True
    w = r.platform.window()
    frames = [r.platform.capture(w)]
    px, py, pw, ph = r.game.popup_rect_pt()
    W, H = r.game.o.width_pt, r.game.o.height_pt
    region = Region(px / W, py / H, pw / W, ph / H)
    ref = cal.save_template(r.library, "popup", frames, region)
    r.game.popup_visible = False
    rule = WatcherRule(name="New dummy", template=ref, action=action, cooldown_s=5, check_interval_s=1)
    r.profile.watchers.rules.append(rule)
    return rule


def test_watcher_notifies_and_respects_hourly_cap(rig):
    r = rig(popup_at=20)
    rule = _popup_rule(r, "notify")
    rule.max_actions_per_hour = 3
    r.run(200)
    assert r.engine.stats.get("watcher_actions") == 3                    # popup stays up: capped
    assert r.platform.input_log == []
    r.stop()


def test_click_watcher_closes_popup_inside_window_only(rig):
    from tests.conftest import inputs_inside_window
    r = rig(popup_at=20)
    _popup_rule(r, "click")
    r.run(60)
    assert r.game.popups_closed == 1
    assert inputs_inside_window(r.platform)
    assert r.engine.stats.get("clicks") >= 1
    r.stop()


def test_click_watcher_waits_while_user_uses_the_mouse(rig):
    r = rig(popup_at=20)
    _popup_rule(r, "click")
    for i in range(20):              # the user keeps moving the mouse every 2 s
        r.platform.user_moves_mouse(300 + i * 7, 300)
        r.run(2)
    assert r.game.popups_closed == 0
    assert not [k for _, k, _ in r.platform.input_log if k == "down"]
    assert r.engine.status == EngineStatus.RUNNING        # monitoring continues
    r.run(30)                         # user stops: the click happens
    assert r.game.popups_closed == 1
    r.stop()


def test_click_watcher_needs_roblox_in_front(rig):
    r = rig(popup_at=20)
    _popup_rule(r, "click")
    r.game.focused = False
    r.run(60)
    assert r.game.popups_closed == 0 and r.platform.input_log == []
    assert r.engine.stats.get("readings_ok") > 10          # observation works in the background
    r.game.focused = True
    r.run(20)
    assert r.game.popups_closed == 1
    r.stop()


def test_pause_watcher(rig):
    r = rig(popup_at=20)
    _popup_rule(r, "pause")
    r.run(60)
    assert r.engine.status == EngineStatus.PAUSED
    r.stop()


def test_emergency_stop_releases_and_stops(rig):
    r = rig()
    r.run(10)
    r.engine.emergency_stop()
    r.clock.limit = None
    import time
    end = time.time() + 2
    while r.engine.is_alive() and time.time() < end:
        time.sleep(0.01)
    assert r.engine.last_reason == "EMERGENCY STOP"
    assert not r.engine.is_alive()


def test_detection_report(rig):
    r = rig(popup_at=0)
    _popup_rule(r, "notify")
    r.game.popup_visible = True
    rep = cal.detection_report(r.platform, r.profile, r.library)
    assert rep.lines()
    assert rep.range_reading is not None and rep.range_reading.gate == 750
    assert rep.watchers and rep.watchers[0][0] == "New dummy" and rep.watchers[0][2] > 0.85


# ------------------------------------------------------------- audit regressions
def _monitor(r):
    return [m for m in r.engine.modules if m.name == "Training Monitor"][0]


def _feed(m, items):
    from sfa_macro.vision.rangebar import parse_range_text
    for t, text in items:
        m._accept(t, parse_range_text(text))


def test_one_high_misread_does_not_lock_the_monitor(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    _feed(m, [(0, "DINO 2.51M / 10M"), (2, "DINO 2.52M / 10M"), (4, "DINO 251M / 10M")])
    assert m.last.reading.current == pytest.approx(2.52e6)            # the lost decimal point is held back
    _feed(m, [(6 + 2 * i, f"DINO {2.53 + i / 100:.2f}M / 10M") for i in range(10)])
    assert m.last.reading.current == pytest.approx(2.62e6)
    assert m.notified_gates == set() and r.engine.stats.get("gates") == 0
    m.reset()
    _feed(m, [(0, "351/750"), (2, "353/750"), (4, "851/750"), (6, "355/750"), (8, "357/750")])
    assert m.last.reading.current == 357 and m.notified_gates == set()


def test_one_misread_gate_is_not_a_new_area(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    _feed(m, [(0, "351/750"), (2, "352/7500"), (4, "353/750")])
    assert r.engine.stats.get("gates") == 0 and m.last.reading.gate == 750
    _feed(m, [(6, "500/750"), (8, "749/750"), (10, "751/3K")])   # a real gate: Range reached the old one
    assert r.engine.stats.get("gates") == 1 and m.last.reading.gate == 3000


def test_a_wrong_accepted_value_is_corrected_once_the_right_one_holds(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    _feed(m, [(0, "351/750"), (2, "451/750")])        # plausible-looking misread 3 → 4 got in
    _feed(m, [(4 + 2 * i, f"{355 + i}/750") for i in range(5)])
    assert m.last.reading.current == 451              # 8 s: not yet believed
    _feed(m, [(14 + 2 * i, f"{360 + i}/750") for i in range(6)])
    assert m.last.reading.current == 365              # held for 20 s: corrected


# ---- the misread seen in the real game (diagnostics from a 2560×1417 window) ----
# Range rose about 18M a minute from 265M; OCR read the leading "2" as "4" in
# stretches of 5–10 s, so 288M showed as 488M, 293M as 493M, and so on. The old
# rule believed any two agreeing readings and flipped between the two values.
REAL_RATE = 18e6 / 60          # Range per second

def _real_series(t0, t1, misread_blocks):
    out = []
    for t in range(t0, t1, 2):
        v = 265e6 + REAL_RATE * t
        text = f"{v / 1e6:.0f}M / 750M"
        if any(a <= t < b for a, b in misread_blocks):
            text = "4" + text[1:]
        out.append((t, text))
    return out


def test_real_game_digit_misread_stretches_are_not_believed(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    blocks = [(76, 88), (94, 102), (110, 118), (126, 134), (142, 152), (160, 168)]
    shown = []
    for t, text in _real_series(0, 200, blocks):
        _feed(m, [(t, text)])
        shown.append(m.last.reading.current)
        assert m.last.reading.current <= 265e6 + REAL_RATE * t + 1e6, (t, text)   # never the 4xxM misread
    assert all(b >= a for a, b in zip(shown, shown[1:], strict=False))
    assert r.engine.stats.get("readings_rejected") > 0
    assert m.rate_per_min() == pytest.approx(18e6, rel=0.1)


def test_session_that_starts_on_a_misread_is_corrected(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    blocks = [(0, 8), (20, 26), (44, 50), (68, 74)]   # the first readings are the misread
    for t, text in _real_series(0, 120, blocks):
        _feed(m, [(t, text)])
    assert m.last.reading.current == pytest.approx(265e6 + REAL_RATE * 118, abs=1e6)


def test_a_real_jump_is_accepted_after_it_holds(rig):
    r = rig()
    m = _monitor(r)
    m.reset()
    _feed(m, [(2 * i, f"{300 + i}M / 750M") for i in range(20)])
    _feed(m, [(40 + 2 * i, f"{600 + i}M / 750M") for i in range(5)])      # e.g. a boost: 8 s
    assert m.last.reading.current == 319e6
    _feed(m, [(50 + 2 * i, f"{605 + i}M / 750M") for i in range(8)])
    assert m.last.reading.current == 612e6


def _watch(r, n=40):
    """Run 3 s at a time; the shown Range is never ahead of the game and never goes down."""
    shown = []
    for _ in range(n):
        r.run(3)
        cur = range_info(r).get("current")
        if cur is not None:
            assert cur <= r.game.range + 1e6, (cur, r.game.range)
            shown.append(cur)
    assert len(shown) > n // 2
    assert all(b >= a for a, b in zip(shown, shown[1:], strict=False))
    return shown


def _misread_rig(rig, **kw):
    # Range in the 200Ms rising ~18M a minute, against a 750M gate, as on the real PC.
    return rig(gates=[("RIVER", 7.5e8), ("PEAK", 2e9)], start_range=2.65e8, per_shot=180_000.0,
               ocr_misread=("2", "4"), ocr_misread_off_s=10.0, ocr_misread_on_s=8.0, **kw)


def test_colour_image_misread_does_not_reach_the_monitor(rig):
    r = _misread_rig(rig)          # only colour images are misread; the solid-text image is tried first
    _watch(r)
    assert r.engine.stats.get("readings_rejected") == 0
    r.stop()


def test_misread_in_one_image_version_is_fixed_by_the_next(rig):
    import numpy as np

    from sfa_macro.platform.base import OcrResult
    from sfa_macro.vision.rangebar import parse_range_text
    r = rig()
    m = _monitor(r)
    m.reset()
    for i in range(12):                                     # an established series, rate known
        m._accept(2 * i, parse_range_text(f"{266 + 0.6 * i:.0f}M / 750M"))
    m._now = 24
    reads = iter(["473M / 750M", "273M / 750M", "273M / 750M"])
    r.platform.ocr = lambda img: [OcrResult(next(reads), (0, 0, 100, 20))]
    got = m.read_crop(np.zeros((40, 300, 3), np.uint8))
    assert got.current == 273e6
    assert r.engine.stats.get("readings_corrected") == 1


def test_misread_in_every_image_is_held_back_and_saved_for_diagnostics(rig):
    from sfa_macro import paths
    r = _misread_rig(rig, ocr_misread_all_images=True)
    _watch(r)
    assert r.engine.stats.get("readings_rejected") > 0
    assert range_info(r)["rate_per_min"] == pytest.approx(18e6, rel=0.15)
    saved = sorted(paths.diagnostics_dir().glob("*.json"))
    assert 1 <= len(saved) <= 10
    assert "did not fit" in saved[0].read_text()
    r.stop()


def test_covered_bar_in_bar_mode_is_not_a_new_area(rig):
    r = rig(ocr_available=False, calibrate=False, start_range=660, hide_bar_at=10, stop_training_at=10,
            show_bar_at=80)
    frame = r.platform.capture(r.platform.window())
    cal.apply_range_calibration(r.profile, cal.manual_range_region(r.platform, r.profile, frame,
                                                                    Region(*r.game.o.bar_rect)))
    r.profile.range.fill_color = _sample_fill(r)
    r.run(9.5)
    assert range_info(r)["fraction"] >= 0.85
    r.run(90)
    assert r.engine.stats.get("gates") == 0                       # hidden ≠ emptied
    assert "not visible" in titles(r).lower()
    r.stop()


def test_stall_alert_not_delayed_by_an_unreadable_stretch(rig):
    r = rig(hide_bar_at=30, show_bar_at=630, stop_training_at=700)
    r.run(1000, until=lambda x: x.engine.stats.get("stalls") >= 1)
    assert r.engine.stats.get("stalls") == 1
    assert r.sim_elapsed <= 700 + r.profile.range.stall_after_s * 2.5, r.sim_elapsed
    r.stop()


def test_earlier_mouse_use_does_not_cancel_a_later_click(rig):
    r = rig(popup_at=30)
    _popup_rule(r, "click")
    r.run(4)
    r.platform.user_moves_mouse(400, 300)                         # once, long before the pop-up
    r.run(36)
    assert r.game.popups_closed == 1, r.engine.stats.get("skipped_inputs")
    assert r.engine.stats.get("skipped_inputs") == 0
    r.stop()


def test_chat_text_is_not_a_disconnect(rig):
    r = rig(chat_text="Player123: brb reconnecting, got disconnected lol (error code 277)")
    r.run(40)
    assert r.engine.stats.get("disconnects") == 0 and r.engine.state == GameState.TRAINING
    r.stop()
