import json
import zipfile

import cv2
import numpy as np
import pytest

from sfa_macro import config as C
from sfa_macro.config import (Profile, ProfileStore, Region, TemplateRef, WatcherRule, from_dict, slugify, to_dict,
                              validate_profile)


def png_bytes(w=8, h=6):
    ok, buf = cv2.imencode(".png", np.full((h, w, 3), 120, np.uint8))
    assert ok
    return buf.tobytes()


def test_roundtrip_defaults():
    p = Profile()
    p.watchers.rules.append(WatcherRule(name="Claim"))
    p.range.region = Region(0.3, 0.02, 0.4, 0.06)
    p.range.fill_color = [70, 205, 95]
    q = from_dict(Profile, json.loads(json.dumps(to_dict(p))))
    assert to_dict(q) == to_dict(p)
    assert isinstance(q.watchers.rules[0], WatcherRule) and isinstance(q.range.region, Region)


def test_defaults_are_conservative():
    p = Profile()
    assert p.general.theme == "dark"
    assert p.watchers.rules == []                 # nothing clicks unless the user adds a click rule
    assert WatcherRule().action == "notify"
    assert p.range.pause_on_stall is False
    assert p.safety.max_clicks_per_sec <= 2.0


def test_out_of_range_values_are_clamped():
    q = from_dict(Profile, {"safety": {"max_clicks_per_sec": 9999, "mouse_override_px": -5},
                            "general": {"idle_tick_s": 0}, "range": {"sample_interval_s": 0.01}})
    assert q.safety.max_clicks_per_sec == 10.0
    assert q.safety.mouse_override_px == 2.0
    assert q.general.idle_tick_s == 0.1
    assert q.range.sample_interval_s == 0.5


def test_invalid_types_and_choices_fall_back_to_defaults():
    q = from_dict(Profile, {"general": {"theme": "neon", "idle_tick_s": "fast"},
                            "range": {"reader": "magic", "stall_after_s": float("nan")},
                            "watchers": {"rules": [{"action": "spend_robux"}, "junk"]},
                            "unknown_section": {"x": 1}})
    d = Profile()
    assert q.general.theme == d.general.theme
    assert q.general.idle_tick_s == d.general.idle_tick_s
    assert q.range.reader == "auto" and q.range.stall_after_s == d.range.stall_after_s
    assert [r.action for r in q.watchers.rules] == ["notify"]


def test_list_fields_are_validated():
    q = from_dict(Profile, {"range": {"fill_color": [1, 2, 999]}, "general": {"game_owner_names": []},
                            "disconnect": {"keywords": ["ok", 5, ""]}})
    assert q.range.fill_color == [1, 2, 255]
    assert q.general.game_owner_names == Profile().general.game_owner_names
    assert validate_profile(q) is not None
    q2 = from_dict(Profile, {"range": {"fill_color": ["a", 1, 2]}})
    assert q2.range.fill_color is None


def test_infinite_number_falls_back():
    q = from_dict(Profile, json.loads('{"safety": {"max_consecutive_failures": Infinity}}'))
    assert q.safety.max_consecutive_failures == Profile().safety.max_consecutive_failures


def test_region_pixels_roundtrip():
    r = Region(0.1, 0.2, 0.3, 0.4)
    px = r.to_pixels(1000, 500)
    assert px == (100, 100, 300, 200)
    r2 = Region.from_pixels(*px, 1000, 500)
    assert abs(r2.x - 0.1) < 1e-9 and abs(r2.h - 0.4) < 1e-9
    assert Region(0.9, 0.9, 0.5, 0.5).clamped().w == pytest.approx(0.1)
    assert not Region(0, 0, 0.001, 0.5).is_valid()


def test_validation_warnings():
    p = Profile()
    assert any("not been calibrated" in x for x in validate_profile(p))
    p.range.region = Region(0.3, 0.02, 0.4, 0.06)
    assert validate_profile(p) == []
    p.range.reader = "bar"
    assert any("fill colour" in x for x in validate_profile(p))
    p.range.reader = "auto"
    p.watchers.rules.append(WatcherRule(name="X"))
    assert any("no captured image" in x for x in validate_profile(p))


@pytest.mark.parametrize("bad", ["../../Documents/x.txt", "/etc/passwd", "a/b.png", "..", "a\\b.png",
                                 "C:x.png", "x.png:stream", "CON.png", "a.png."])
def test_template_file_names_must_stay_in_the_profile(bad):
    q = from_dict(Profile, {"disconnect": {"template": {"file": bad, "calib_width": 10, "calib_height": 10}},
                            "watchers": {"rules": [{"template": {"file": bad}}]}})
    assert q.disconnect.template.file == "" and q.watchers.rules[0].template.file == ""


def test_store_crud(tmp_path):
    s = ProfileStore(tmp_path)
    p = Profile(name="Main")
    p.range.stall_after_s = 120
    s.save(p)
    assert "Main" in s.list()
    assert s.load("Main").range.stall_after_s == 120
    s.copy("Main", "Copy")
    s.rename("Copy", "Renamed")
    assert set(s.list()) == {"Main", "Renamed"}
    s.delete("Renamed")
    assert s.list() == ["Main"]


def test_delete_never_leaves_the_profiles_folder(tmp_path):
    s = ProfileStore(tmp_path / "profiles")
    outside = tmp_path / "keep"
    outside.mkdir()
    s.delete("../keep")
    s.delete("..")
    assert outside.exists() and (tmp_path / "profiles").exists()


def test_corrupt_profile_is_backed_up(tmp_path):
    s = ProfileStore(tmp_path)
    s.save(Profile(name="X"))
    f = s.profile_dir("X") / "profile.json"
    f.write_text("{not json")
    p = s.load("X")
    assert p.name == "X"
    assert (s.profile_dir("X") / "profile.corrupt.json").exists()


def test_export_import(tmp_path):
    s = ProfileStore(tmp_path / "a")
    p = Profile(name="Share")
    p.range.target_range = 15000
    s.save(p)
    (s.templates_dir("Share") / "popup.png").write_bytes(png_bytes())
    z = s.export_zip("Share", tmp_path / "share.zip")
    s2 = ProfileStore(tmp_path / "b")
    q = s2.import_zip(z)
    assert q.range.target_range == 15000
    assert (s2.templates_dir(q.name) / "popup.png").exists()
    q2 = s2.import_zip(z)                 # name collision → renamed
    assert q2.name != q.name


def _zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


@pytest.mark.parametrize("member", ["../../escape.txt", "/etc/x", "C:/evil.json", "C:evil.json",
                                    "\\\\server\\share\\x", "..\\..\\x.json", "a\\..\\..\\b"])
def test_import_rejects_unsafe_paths(tmp_path, member):
    src = _zip(tmp_path / "bad.zip", {"profile.json": "{}", member: "x"})
    with pytest.raises(ValueError, match="unsafe"):
        ProfileStore(tmp_path / "p").import_zip(src)
    assert not (tmp_path / "escape.txt").exists()


def test_import_extracts_only_profile_files(tmp_path):
    store = ProfileStore(tmp_path / "p")
    src = _zip(tmp_path / "shared.zip", {"profile.json": "{}", "templates/popup.png": png_bytes(),
                                         "run_me.bat": "echo hi", "templates/sub/x.png": png_bytes(),
                                         "templates/notes.txt": "x"})
    p = store.import_zip(src, "Shared")
    d = store.profile_dir(p.name)
    assert (d / "templates" / "popup.png").exists()
    assert not (d / "run_me.bat").exists() and not (d / "templates" / "sub").exists()
    assert not (d / "templates" / "notes.txt").exists()


def test_import_rejects_bombs_fakes_and_bad_json(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / "p")
    fake = _zip(tmp_path / "fake.zip", {"profile.json": "{}", "templates/a.png": b"MZ\x90\x00 not an image"})
    with pytest.raises(ValueError, match="not a PNG"):
        store.import_zip(fake)
    # A valid PNG header that claims 100000x100000 pixels is refused before decoding.
    big = bytearray(png_bytes())
    big[16:24] = (100000).to_bytes(4, "big") + (100000).to_bytes(4, "big")
    with pytest.raises(ValueError, match="too large"):
        store.import_zip(_zip(tmp_path / "huge.zip", {"profile.json": "{}", "templates/a.png": bytes(big)}))
    for bad in ("[1, 2]", "not json", '"text"'):
        with pytest.raises(ValueError):
            store.import_zip(_zip(tmp_path / "j.zip", {"profile.json": bad}))
    with pytest.raises(ValueError, match="profile.json"):
        store.import_zip(_zip(tmp_path / "none.zip", {"other.json": "{}"}))
    monkeypatch.setattr(C, "IMPORT_MAX_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        store.import_zip(_zip(tmp_path / "bomb.zip", {"profile.json": "{}", "templates/big.png": b"\0" * 1000}))
    monkeypatch.setattr(C, "IMPORT_MAX_BYTES", 100 * 1024 * 1024)
    monkeypatch.setattr(C, "IMPORT_MAX_FILES", 3)
    with pytest.raises(ValueError, match="too many"):
        store.import_zip(_zip(tmp_path / "many.zip", {"profile.json": "{}", **{f"t{i}": "x" for i in range(5)}}))
    assert store.list() == []          # nothing half-imported


def test_import_with_long_name_finds_a_free_name(tmp_path):
    store = ProfileStore(tmp_path / "profiles")
    long = "x" * 72
    store.save(Profile(name=long))
    z = store.export_zip(long, tmp_path / "out")          # no ".zip" typed
    assert z == tmp_path / "out.zip"
    a = store.import_zip(z)
    b = store.import_zip(z)
    assert len({slugify(long), slugify(a.name), slugify(b.name)}) == 3


def test_slugify():
    assert slugify("  My/Profile:1 ") == "My-Profile-1"
    assert slugify("///") == "profile"
    assert slugify("..") == "profile"


def test_template_ref_is_set():
    assert not TemplateRef().is_set()
    assert TemplateRef(file="a.png", calib_width=10, calib_height=10).is_set()


def test_atomic_write_retries_transient_permission_errors(tmp_path, monkeypatch):
    import os
    calls = []
    real = os.replace

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("file in use")
        return real(src, dst)
    monkeypatch.setattr(C.os, "replace", flaky)
    monkeypatch.setattr(C.time, "sleep", lambda s: None)
    target = tmp_path / "x.json"
    C._atomic_write(target, "{}")
    assert target.read_text() == "{}" and len(calls) == 3
    monkeypatch.setattr(C.os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(PermissionError):
        C._atomic_write(tmp_path / "y.json", "{}")
    assert not [f for f in tmp_path.iterdir() if f.name.startswith(".tmp-")]


def test_imported_click_rules_arrive_as_notify(tmp_path):
    data = {"watchers": {"rules": [{"name": "Buy", "action": "click"}, {"name": "Seen", "action": "sound"}]}}
    store = ProfileStore(tmp_path / "p")
    p = store.import_zip(_zip(tmp_path / "c.zip", {"profile.json": json.dumps(data)}), "Shared")
    assert [r.action for r in p.watchers.rules] == ["notify", "sound"]
    assert store.last_import_notes == ["Buy"]
    assert store.load("Shared").watchers.rules[0].action == "notify"


def test_calibration_sizes_are_clamped():
    q = from_dict(Profile, {"watchers": {"rules": [{"template": {"file": "a.png", "calib_width": 1,
                                                                 "calib_height": 10 ** 9, "calib_scale": 1e-9}}]},
                            "range": {"calib_width": -5}})
    t = q.watchers.rules[0].template
    assert t.calib_height == 16384 and t.calib_scale == 0.25 and q.range.calib_width == 0
