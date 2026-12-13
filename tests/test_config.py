import json
import zipfile

import pytest

from sfa_macro.config import (Profile, ProfileStore, Region, WatcherRule, from_dict, parse_key_sequence,
                               slugify, to_dict, validate_profile)


def test_roundtrip_defaults():
    p = Profile()
    p.watchers.rules.append(WatcherRule(name="Claim"))
    q = from_dict(Profile, json.loads(json.dumps(to_dict(p))))
    assert to_dict(q) == to_dict(p)
    assert isinstance(q.watchers.rules[0], WatcherRule)


def test_out_of_range_values_are_clamped():
    q = from_dict(Profile, {"safety": {"max_clicks_per_sec": 9999, "mouse_override_px": -5},
                            "general": {"idle_tick_s": 0}})
    assert q.safety.max_clicks_per_sec == 20.0
    assert q.safety.mouse_override_px == 5.0
    assert q.general.idle_tick_s == 0.05


def test_invalid_types_and_choices_fall_back_to_defaults():
    q = from_dict(Profile, {"general": {"theme": "neon", "activity": 7, "idle_tick_s": "fast"},
                            "throw": {"min_interval_s": float("nan")}, "unknown_section": {"x": 1}})
    d = Profile()
    assert q.general.theme == d.general.theme
    assert q.general.activity == d.general.activity
    assert q.general.idle_tick_s == d.general.idle_tick_s
    assert q.throw.min_interval_s == d.throw.min_interval_s


def test_region_pixels_roundtrip():
    r = Region(0.1, 0.2, 0.3, 0.4)
    px = r.to_pixels(1000, 500)
    assert px == (100, 100, 300, 200)
    r2 = Region.from_pixels(*px, 1000, 500)
    assert abs(r2.x - 0.1) < 1e-9 and abs(r2.h - 0.4) < 1e-9
    assert Region(0.9, 0.9, 0.5, 0.5).clamped().w == pytest.approx(0.1)
    assert not Region(0, 0, 0.001, 0.5).is_valid()


def test_key_sequence_parser():
    assert parse_key_sequence("s:0.35, w:0.45") == [("s", 0.35), ("w", 0.45)]
    assert parse_key_sequence("") == []
    for bad in ("s", "s:abc", "s:9", "s:0"):
        with pytest.raises(ValueError):
            parse_key_sequence(bad)


def test_validation_warnings():
    p = Profile()
    w = validate_profile(p)
    assert any("not been calibrated" in x for x in w)
    p.throw.rearm_sequence = "garbage"
    assert any("Re-arm" in x for x in validate_profile(p))


def test_store_crud(tmp_path):
    s = ProfileStore(tmp_path)
    p = Profile(name="My Farm")
    p.throw.min_interval_s = 3.0
    s.save(p)
    assert "My Farm" in s.list()
    assert s.load("My Farm").throw.min_interval_s == 3.0
    s.copy("My Farm", "Copy")
    s.rename("Copy", "Renamed")
    assert set(s.list()) == {"My Farm", "Renamed"}
    s.delete("Renamed")
    assert s.list() == ["My Farm"]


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
    p.meter.target_fraction = 0.9
    s.save(p)
    (s.templates_dir("Share") / "meter.png").write_bytes(b"png")
    z = s.export_zip("Share", tmp_path / "share.zip")
    s2 = ProfileStore(tmp_path / "b")
    q = s2.import_zip(z)
    assert q.meter.target_fraction == 0.9
    assert (s2.templates_dir(q.name) / "meter.png").exists()
    q2 = s2.import_zip(z)                 # name collision → renamed
    assert q2.name != q.name


def test_import_refuses_path_traversal(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("profile.json", json.dumps({"name": "evil"}))
        zf.writestr("../../escape.txt", "x")
    with pytest.raises(ValueError):
        ProfileStore(tmp_path / "s").import_zip(z)


def test_slugify():
    assert slugify("  My/Profile:1 ") == "My-Profile-1"
    assert slugify("///") == "profile"


# ------------------------------------------------------------- audit regressions
@pytest.mark.parametrize("bad", ["../../Documents/x.txt", "/etc/passwd", "a/b.png", "..", "a\\b.png"])
def test_template_file_names_must_stay_in_the_profile(bad):
    q = from_dict(Profile, {"meter": {"template": {"file": bad, "calib_width": 10, "calib_height": 10}}})
    assert q.meter.template.file == ""


def test_list_fields_are_validated():
    q = from_dict(Profile, {"throw": {"click_point": [0.5, 0.5, 0.1]},
                            "training": {"hsv_low": [300, 10, 10], "hsv_high": ["a", 1, 2]},
                            "meter": {"indicator_color": [1, 2, 999]},
                            "general": {"game_owner_names": []}})
    d = Profile()
    assert q.throw.click_point == d.throw.click_point
    assert q.training.hsv_low == [179, 10, 10]          # clamped item-wise
    assert q.training.hsv_high == d.training.hsv_high    # non-numeric → default
    assert q.meter.indicator_color == [1, 2, 255]
    assert q.general.game_owner_names == d.general.game_owner_names
    assert validate_profile(q) is not None               # must not raise


def test_infinite_integer_falls_back():
    q = from_dict(Profile, json.loads('{"throw": {"max_throws": Infinity}}'))
    assert q.throw.max_throws == Profile().throw.max_throws


def test_import_with_long_name_finds_a_free_name(tmp_path):
    store = ProfileStore(tmp_path / "profiles")
    long = "x" * 72
    store.save(Profile(name=long))
    z = store.export_zip(long, tmp_path / "out")          # no ".zip" typed
    assert z == tmp_path / "out.zip"
    a = store.import_zip(z)
    b = store.import_zip(z)
    assert len({slugify(long), slugify(a.name), slugify(b.name)}) == 3


def test_export_keeps_dotted_names(tmp_path):
    store = ProfileStore(tmp_path / "profiles")
    store.save(Profile(name="P"))
    assert store.export_zip("P", tmp_path / "tffa v1.2.zip") == tmp_path / "tffa v1.2.zip"


def test_old_profiles_get_the_safer_meter_threshold(tmp_path):
    import json

    from sfa_macro.config import SCHEMA_VERSION, ProfileStore
    store = ProfileStore(tmp_path / "p")
    store.save(Profile(name="Old"))
    f = store.profile_dir("Old") / "profile.json"
    data = json.loads(f.read_text("utf-8"))
    data["schema"] = 1
    data["meter"]["presence_threshold"] = 0.55
    f.write_text(json.dumps(data), "utf-8")
    p = store.load("Old")
    assert p.meter.presence_threshold == 0.72 and p.schema == SCHEMA_VERSION
    # A threshold the user chose themselves is kept.
    data["meter"]["presence_threshold"] = 0.6
    f.write_text(json.dumps(data), "utf-8")
    assert store.load("Old").meter.presence_threshold == 0.6


@pytest.mark.parametrize("member", ["C:/evil.json", "C:evil.json", "\\\\server\\share\\x", "..\\..\\x.json",
                                    "a\\..\\..\\b"])
def test_import_rejects_windows_style_unsafe_paths(tmp_path, member):
    import zipfile

    from sfa_macro.config import ProfileStore
    src = tmp_path / "bad.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("profile.json", "{}")
        zf.writestr(member, "x")
    with pytest.raises(ValueError, match="unsafe"):
        ProfileStore(tmp_path / "p").import_zip(src)


def test_atomic_write_retries_transient_permission_errors(tmp_path, monkeypatch):
    import os

    from sfa_macro import config as C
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
    calls.clear()
    monkeypatch.setattr(C.os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(PermissionError):
        C._atomic_write(tmp_path / "y.json", "{}")
    assert not [f for f in tmp_path.iterdir() if f.name.startswith(".tmp-")]   # temp file cleaned up


def test_import_limits_size_and_extracts_only_profile_files(tmp_path, monkeypatch):
    import zipfile

    from sfa_macro import config as C
    store = C.ProfileStore(tmp_path / "p")
    src = tmp_path / "shared.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("profile.json", "{}")
        zf.writestr("templates/meter.png", b"png")
        zf.writestr("run_me.command", "#!/bin/sh\necho hi")
        zf.writestr("templates/sub/x.png", b"png")
    p = store.import_zip(src, "Shared")
    d = store.profile_dir(p.name)
    assert (d / "templates" / "meter.png").exists()
    assert not (d / "run_me.command").exists() and not (d / "templates" / "sub").exists()
    monkeypatch.setattr(C, "IMPORT_MAX_BYTES", 10)
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("profile.json", "{}")
        zf.writestr("templates/big.png", b"\0" * 1000)       # compresses tiny, unpacks large
    with pytest.raises(ValueError, match="too large"):
        store.import_zip(src, "Bomb")
