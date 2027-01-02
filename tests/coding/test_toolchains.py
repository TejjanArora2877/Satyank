"""
The runtime installer and the language registry, without the network: archives are made
here and installed from a folder, as an air-gapped installation does.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

from backend.app.services.coding import toolchains as T
from backend.app.services.coding.languages import registry as R

OSES = ("windows", "linux", "macos")


def _tar_xz(path: Path, files: dict) -> Path:
    with tarfile.open(path, "w:xz") as tf:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _digest(path: Path, algo: str = "sha256") -> str:
    return hashlib.new(algo, path.read_bytes()).hexdigest()


@pytest.fixture
def lock(monkeypatch, tmp_path):
    """A lock file of our own, and a runtimes folder in tmp_path."""
    data = {"version": 1, "runtimes": {}}
    monkeypatch.setattr(T, "load_lock", lambda: data)
    monkeypatch.setattr(T.paths, "runtimes_dir", lambda: tmp_path / "runtimes")
    (tmp_path / "runtimes").mkdir()
    (tmp_path / "offline").mkdir()
    return data


def test_a_runtime_in_several_parts_is_merged(lock, tmp_path):
    offline = tmp_path / "offline"
    # Laid out like Rust's archives: a top folder, then the component's own folder
    a = _tar_xz(offline / "rustc.tar.xz", {"rustc-1/rustc/bin/rustc": "compiler", "rustc-1/rustc/manifest.in": "x",
                                           "rustc-1/install.sh": "#!"})
    b = _tar_xz(offline / "std.tar.xz", {"std-1/rust-std-t/lib/rustlib/t/lib/libstd.rlib": "std",
                                         "std-1/rust-std-t/manifest.in": "y"})
    lock["runtimes"]["toy"] = {"title": "Toy", "version": "1", "platforms": {"any": {"parts": [
        {"file": a.name, "url": "https://example.invalid/a", "sha256": _digest(a), "subdirs": ["rustc"]},
        {"file": b.name, "url": "https://example.invalid/b", "sha512": _digest(b, "sha512"), "subdirs": ["rust-std-t"]},
    ]}}}
    home = T.install("toy", from_dir=offline)
    assert (home / "bin" / "rustc").read_text() == "compiler"
    assert (home / "lib" / "rustlib" / "t" / "lib" / "libstd.rlib").read_text() == "std"
    assert not (home / "manifest.in").exists() and not (home / "install.sh").exists()
    assert T.runtime_home("toy") == home
    marker = json.loads((home / T.MARKER).read_text())
    assert marker["sha256"] == T.artifact("toy").identity and "+" in marker["sha256"]


def test_a_wrong_checksum_is_refused(lock, tmp_path):
    offline = tmp_path / "offline"
    a = _tar_xz(offline / "one.tar.xz", {"one/bin/x": "x"})
    lock["runtimes"]["toy"] = {"title": "Toy", "version": "1", "platforms": {"any": {
        "file": a.name, "url": "https://example.invalid/a", "sha512": "0" * 128}}}
    with pytest.raises(T.RuntimeInstallError, match="sha512"):
        T.install("toy", from_dir=offline)
    assert T.runtime_home("toy") is None


def test_a_failed_setup_is_never_taken_as_installed(lock, tmp_path, monkeypatch):
    offline = tmp_path / "offline"
    a = _tar_xz(offline / "one.tar.xz", {"one/bin/x": "x"})
    lock["runtimes"]["toy"] = {"title": "Toy", "version": "1", "setup": "boom", "platforms": {"any": {
        "file": a.name, "url": "https://example.invalid/a", "sha256": _digest(a)}}}
    seen = []

    def boom(home: Path):
        seen.append(home)
        raise T.RuntimeInstallError("setup failed")
    monkeypatch.setitem(T.SETUP, "boom", boom)
    with pytest.raises(T.RuntimeInstallError, match="setup failed"):
        T.install("toy", from_dir=offline)
    # Setup ran in the final folder (it writes absolute paths), and no marker was written
    assert seen and seen[0] == T.install_dir(T.artifact("toy"))
    assert T.runtime_home("toy") is None


def test_a_system_runtime_is_found_and_its_version_checked(lock, monkeypatch):
    os_key = T.platform_key().split("-")[0]
    exe = Path(sys.executable)
    spec = {"programs": [exe.name], "paths": [str(exe.parent)], "version_args": ["--version"], "hint": "install it"}
    lock["runtimes"]["toy"] = {"title": "Toy", "version": "system", "platforms": {}, "system": {os_key: dict(spec, min_version="3.0")}}
    lock["runtimes"]["old"] = {"title": "Old", "version": "system", "platforms": {}, "system": {os_key: dict(spec, min_version="99.0")}}
    lock["runtimes"]["none"] = {"title": "None", "version": "system", "platforms": {},
                                "system": {os_key: dict(spec, programs=["no-such-program"])}}
    R._system_runtime.cache_clear()
    try:
        assert R.runtime_bin("toy") == exe.parent
        assert R.runtime_version("toy").startswith("Python 3")
        with pytest.raises(R.LanguageUnavailable, match="99.0 or later"):
            R.runtime_bin("old")
        with pytest.raises(R.LanguageUnavailable, match="install it"):
            R.runtime_bin("none")
        with pytest.raises(T.RuntimeInstallError, match="comes from this computer"):
            T.install("toy")
    finally:
        R._system_runtime.cache_clear()


def test_every_language_has_a_runtime_or_a_reason_on_every_os():
    """A language can't be silently missing: each runtime it needs has a pinned build, comes
    from the system, or the lock file says why it isn't offered, on each OS."""
    runtimes = T.load_lock()["runtimes"]
    for os_key in OSES:
        for lang_id, spec in R._raw_profiles().items():
            for name in spec.get("runtimes", []):
                if name == "gcc" and os_key != "windows":
                    continue  # the system C compiler, found by registry._system_compiler
                entry = runtimes[name]
                has_build = any(p == "any" or p.startswith(os_key) for p in entry["platforms"])
                has_system = os_key in (entry.get("system") or {})
                has_reason = os_key in (entry.get("unavailable") or {})
                assert has_build or has_system or has_reason, (lang_id, name, os_key)


def test_pinned_files_are_https_and_checksummed():
    for name, entry in T.load_lock()["runtimes"].items():
        for plat, spec in entry["platforms"].items():
            for part in spec.get("parts") or [spec]:
                assert part["url"].startswith("https://"), (name, plat)
                assert len(part.get("sha256") or "") == 64 or len(part.get("sha512") or "") == 128, (name, plat)
        for os_key, spec in (entry.get("system") or {}).items():
            assert os_key in OSES and spec["programs"] and spec["paths"] and spec.get("hint"), name


def test_placeholders_and_environment():
    values = R.placeholder_values("main.go", 256, {"build": "/b"})
    assert values["memhex"] == "10000000"
    assert values["goplat"].split("_")[0] in ("windows", "linux", "darwin")
    lang = R.get("csharp")
    env = R.environment(lang, values)
    assert env["DOTNET_GCHeapHardLimit"] == "10000000" and env["DOTNET_EnableDiagnostics"] == "0"
    # Without values, a variable that needs a placeholder is left out rather than sent unfilled
    assert "DOTNET_GCHeapHardLimit" not in R.environment(lang)
    assert len(R.get("go").compile_steps) == 2 and len(R.get("cpp").compile_steps) == 1
    assert R.get("bash").run_processes > 1 and R.get("python").run_processes == 1
