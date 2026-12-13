import contextlib
import threading

import pytest

from sfa_macro.clock import VirtualClock
from sfa_macro.config import SafetyConfig
from sfa_macro.core.safety import Control, RateLimiter, SafeInput
from sfa_macro.core.state import InputBlocked, StopRequested, UserOverride
from sfa_macro.platform.sim import SimGame, SimOptions, SimPlatform


@pytest.fixture
def setup():
    clock = VirtualClock()
    game = SimGame(clock, SimOptions())
    plat = SimPlatform(game)
    ctrl = Control()
    si = SafeInput(plat, clock, SafetyConfig(), ctrl)
    si.bind_window(plat.window())
    si.rebaseline_cursor()
    return clock, game, plat, ctrl, si


def test_rate_limiter():
    clock = VirtualClock()
    rl = RateLimiter(clock, 5.0)
    granted = sum(rl.try_acquire() for _ in range(20))
    assert granted == 5
    clock.wait(1.0)
    assert sum(rl.try_acquire() for _ in range(20)) == 5


def test_click_inside_window(setup):
    clock, game, plat, ctrl, si = setup
    w = plat.window()
    si.click_at(*w.frac_to_point(0.5, 0.5))
    kinds = [k for _, k, _ in plat.input_log]
    assert kinds == ["move", "down", "up"]


def test_refuses_outside_window(setup):
    clock, game, plat, ctrl, si = setup
    w = plat.window()
    with pytest.raises(InputBlocked):
        si.click_at(w.x - 10, w.y + 10)
    with pytest.raises(InputBlocked):
        si.click_at(w.x + w.w + 1, w.y + 10)
    assert plat.input_log == []


def test_refuses_when_not_focused(setup):
    clock, game, plat, ctrl, si = setup
    game.focused = False
    with pytest.raises(InputBlocked):
        si.click_at(*plat.window().frac_to_point(0.5, 0.5))
    with pytest.raises(InputBlocked):
        si.tap_key("w", 0.1)
    assert plat.input_log == []


def test_user_override_detected(setup):
    clock, game, plat, ctrl, si = setup
    w = plat.window()
    si.move_to(*w.frac_to_point(0.5, 0.5))
    plat.user_moves_mouse(w.x + 10, w.y + 10)
    with pytest.raises(UserOverride):
        si.click_here()
    assert [k for _, k, _ in plat.input_log] == ["move"]


def test_halt_blocks_input(setup):
    clock, game, plat, ctrl, si = setup
    ctrl.request_pause()
    with pytest.raises(StopRequested):
        si.click_at(*plat.window().frac_to_point(0.5, 0.5))
    assert plat.input_log == []


def test_click_rate_limit(setup):
    clock, game, plat, ctrl, si = setup
    p = plat.window().frac_to_point(0.5, 0.5)

    def burst():
        ok = 0
        for _ in range(10):
            try:
                si.click_at(*p, settle_s=0, hold_s=0)
                ok += 1
            except InputBlocked:
                pass
        return ok
    assert burst() == 2                       # default: at most 2 clicks per second
    si.configure(SafetyConfig(max_clicks_per_sec=3))
    assert burst() == 0                       # raising the limit grants no extra burst
    clock.wait(1.0)
    assert burst() == 3


def test_key_released_when_interrupted(setup):
    clock, game, plat, ctrl, si = setup
    ctrl.halt_event.set()     # interrupt during the hold

    class Boom(Exception):
        pass

    # Directly exercise: guard passes before halt, then the hold is interrupted.
    ctrl.halt_event.clear()
    orig_wait = clock.wait

    def wait(seconds, event=None):
        ctrl.request_stop()
        return orig_wait(seconds, event)

    clock.wait = wait
    with pytest.raises(StopRequested):
        si.tap_key("w", 1.0)
    kinds = [k for _, k, _ in plat.input_log]
    assert kinds == ["kdown", "kup"]


def test_release_all_from_other_thread(setup):
    clock, game, plat, ctrl, si = setup
    si.move_to(*plat.window().frac_to_point(0.5, 0.5))
    plat.mouse_down()
    si._mouse_down = True
    t = threading.Thread(target=si.release_all)
    t.start()
    t.join()
    assert plat.input_log[-1][1] == "up"
    assert si._mouse_down is False


@pytest.mark.parametrize("action", ["click", "key"])
def test_no_second_release_after_release_all(setup, monkeypatch, action):
    """An emergency stop during a click/key hold releases once; the action's own
    cleanup must not send a stray second mouse-up/key-up afterwards."""
    clock, game, plat, ctrl, si = setup
    si.move_to(*plat.window().frac_to_point(0.5, 0.5))
    real_wait = clock.wait

    def wait_and_emergency_stop(seconds, event=None):
        ctrl.request_stop()
        si.release_all()
        return real_wait(seconds, event)

    monkeypatch.setattr(clock, "wait", wait_and_emergency_stop)
    with pytest.raises(StopRequested) if action == "key" else contextlib.nullcontext():
        if action == "click":
            si.click_here(0.02)
        else:
            si.tap_key("w", 0.1)
    kinds = [k for _, k, _ in plat.input_log]
    if action == "click":
        assert kinds.count("down") == 1 and kinds.count("up") == 1
    else:
        assert kinds.count("kdown") == 1 and kinds.count("kup") == 1


def test_stop_cannot_be_lost_to_resume():
    ctrl = Control()
    ctrl.request_pause()
    ctrl.request_stop()
    ctrl.clear_pause()               # a resume racing with the stop
    assert ctrl.halted
    ctrl.halt_event.clear()          # even if the halt flag were cleared...
    assert ctrl.halted               # ...the stop flag still halts input
