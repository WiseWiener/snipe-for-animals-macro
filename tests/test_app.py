"""The packaged app's built-in checks (the release build runs these from the .exe)."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_self_test_passes(tmp_path, isolated_home):
    from sfa_macro.app import run_self_test
    report = tmp_path / "self.json"
    assert run_self_test(str(report)) == 0
    r = json.loads(report.read_text())
    names = {c["name"]: c for c in r["checks"]}
    for required in ("libraries", "bundled resources", "data folders", "profiles", "simulated monitoring",
                     "emergency stop"):
        assert names[required]["ok"], names[required]
    perf = names["performance"]["detail"]
    assert perf["simulated monitoring, 1080p, default settings: CPU % of one core"] < 25
    assert (isolated_home / "profiles").is_dir()


def test_smoke_test_uses_its_own_data_folder(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SFA_MACRO_HOME="")
    env.pop("SFA_MACRO_HOME")
    home = tmp_path / "userhome"
    env.update(HOME=str(home), XDG_DATA_HOME=str(home / "data"), APPDATA=str(home / "appdata"),
               LOCALAPPDATA=str(home / "local"))
    report = tmp_path / "smoke.json"
    p = subprocess.run([sys.executable, "-m", "sfa_macro", "--smoke-test", str(report)], cwd=ROOT, env=env,
                       timeout=180, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads(report.read_text())
    assert r["passed"], [s for s in r["steps"] if not s["ok"]]
    if sys.platform == "win32":
        base = home / "appdata" / "Snipe for Animals Macro"
    else:
        base = home / "data" / "snipe-for-animals-macro"
    assert (base / "simulator" / "profiles").is_dir()            # the simulator's own profiles
    assert not (base / "profiles").exists()                     # the real profiles were not touched
