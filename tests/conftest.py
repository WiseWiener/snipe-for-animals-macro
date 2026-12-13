import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SFA_MACRO_HOME", str(tmp_path / "home"))
    yield tmp_path / "home"


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: long-running soak tests")


class SimRig:
    """A calibrated simulator + engine on a virtual clock."""

    STEP = 0.25
    KEEP_EVENTS = 200

    def __init__(self, tmp_path, calibrate=True, platform_factory=None, profile_edit=None, **sim_kw):
        from sfa_macro import calibration as cal
        from sfa_macro.clock import VirtualClock
        from sfa_macro.config import Profile, ProfileStore
        from sfa_macro.core.engine import MacroEngine
        from sfa_macro.platform.sim import SimGame, SimOptions, SimPlatform
        from sfa_macro.vision.templates import TemplateLibrary

        self.clock = VirtualClock()
        self.game = SimGame(self.clock, SimOptions(**sim_kw))
        self.platform = platform_factory(self.game) if platform_factory else SimPlatform(self.game)
        self.profile = Profile()
        self.store = ProfileStore(tmp_path / "profiles")
        self.store.save(self.profile)
        self.tdir = self.store.templates_dir(self.profile.name)
        self.library = TemplateLibrary(self.tdir)
        if profile_edit is not None:
            profile_edit(self.profile)
        self.cal = None
        if calibrate:
            ocr = self.game.o.ocr_available
            self.game.o.ocr_available = True        # calibrate with OCR, then run as configured
            self.cal = cal.auto_calibrate_range(self.platform, self.profile)
            cal.apply_range_calibration(self.profile, self.cal)
            self.game.o.ocr_available = ocr
        self.engine = MacroEngine(self.platform, self.profile, self.tdir, clock=self.clock)
        self.events = []

    @property
    def sim_elapsed(self):
        return self.clock.now() - self.game.t0

    def run(self, sim_seconds, until=None, max_wall=240.0, stop_on_pause=True):
        """Run the engine until *sim_seconds* of virtual time pass (or a condition)."""
        from sfa_macro.core.state import EngineStatus
        eng = self.engine
        if not eng.is_alive():
            eng.start()
        end = self.clock.now() + sim_seconds
        wall_end = time.time() + max_wall
        try:
            while eng.is_alive() and self.clock.now() < end and time.time() < wall_end:
                # Let the engine run at most STEP virtual seconds ahead of these checks.
                self.clock.limit = min(end, self.clock.now() + self.STEP)
                if eng.status == EngineStatus.PAUSED:
                    if stop_on_pause:
                        break
                    self.clock.advance(0.05)     # paused engine does not advance virtual time
                    time.sleep(0.002)
                    continue
                if until is not None and until(self):
                    break
                time.sleep(0.002)
                self._drain()
        finally:
            self.clock.limit = self.clock.now()   # hold the engine until the next run()/stop()
            self._drain()
        return eng

    def _drain(self):
        # The GUI drains the event bus continuously; do the same here.
        self.events.extend(self.engine.events.drain())
        del self.events[:-self.KEEP_EVENTS]

    def resume(self, timeout=3.0):
        """Resume and wait until the engine thread has actually left PAUSED."""
        from sfa_macro.core.state import EngineStatus
        self.engine.resume()
        end = time.time() + timeout
        while self.engine.status == EngineStatus.PAUSED and time.time() < end:
            self.clock.limit = self.clock.now() + self.STEP
            time.sleep(0.002)

    def stop(self):
        self.clock.limit = None
        self.engine.stop()


@pytest.fixture
def rig_factory(tmp_path):
    rigs = []

    def make(**kw):
        r = SimRig(tmp_path / f"rig{len(rigs)}", **kw)
        rigs.append(r)
        return r

    yield make
    for r in rigs:
        r.engine.stop()


def inputs_inside_window(platform) -> bool:
    w = platform.window()
    for _, kind, args in platform.input_log:
        if kind in ("move", "down", "up"):
            x, y = args
            if not w.contains(x, y):
                return False
    return True
