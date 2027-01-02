"""
Pinned language runtimes for the judge (see runtimes.lock.json).

The judge never runs student code with Satyank's own Python or whatever is on PATH: it uses
these exact builds, so a verdict doesn't depend on what happens to be installed. Each archive
is checked against the sha256 in the lock file before it is unpacked; air-gapped installations
pass a folder that already holds the archives (`--from DIR`).

Layout: <runtimes>/<name>/<version>/ holds the unpacked runtime, plus `.satyank-runtime.json`,
written last, so a folder without it is an interrupted install and is never used.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import sys
import tarfile
import time
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import paths

logger = logging.getLogger(__name__)

LOCK_FILE = Path(__file__).with_name("runtimes.lock.json")
MARKER = ".satyank-runtime.json"
DOWNLOAD_TIMEOUT_S = 60
CHUNK = 1 << 20


class RuntimeInstallError(Exception):
    """A runtime could not be installed or found (message is shown to the admin)."""


@dataclass(frozen=True)
class Part:
    """One archive of a runtime (most runtimes are one archive; Rust is several)."""
    file: str
    url: str
    algo: str          # sha256 or sha512
    digest: str
    size: Optional[int]
    subdirs: tuple     # merge these folders of the unpacked archive (after its top folder); () = all of it


@dataclass(frozen=True)
class Artifact:
    name: str
    title: str
    version: str
    platform: str
    file: str
    url: str
    sha256: str        # the first part's digest (sha256 or sha512): identifies the install
    size: Optional[int]
    home: str  # subfolder of the unpacked archive that is the runtime's root ('' = itself)
    requires: tuple
    parts: tuple = ()
    bin: str = "bin"   # folder of the runtime's programs, relative to home ('' = home itself)
    setup: str = ""    # a step run once after unpacking (see SETUP)

    @property
    def identity(self) -> str:
        return "+".join(p.digest for p in self.parts) if len(self.parts) > 1 else self.sha256


@dataclass(frozen=True)
class SystemRuntime:
    """A runtime this OS provides (on Linux and macOS: PHP, Ruby, R, Bash), found and checked."""
    name: str
    title: str
    programs: tuple    # every program it needs, all in one folder
    paths: tuple       # folders searched, in order
    version_args: tuple
    min_version: str
    hint: str          # how to install it
    readable: tuple = ()   # more folders the sandbox must let it read (Debian's R keeps /etc/R)


def platform_key() -> str:
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    return f"{system}-{arch}"


@lru_cache(maxsize=1)
def load_lock() -> dict:
    with open(LOCK_FILE, encoding="utf-8") as fh:
        lock = json.load(fh)
    if lock.get("version") != 1:
        raise RuntimeInstallError(f"Unsupported runtimes lock version {lock.get('version')!r}")
    return lock


def _digest(spec: dict, name: str) -> Tuple[str, str]:
    for algo in ("sha256", "sha512"):
        if spec.get(algo):
            return algo, spec[algo].lower()
    raise RuntimeInstallError(f"{name}: a pinned file has no checksum")


def _entry(name: str) -> dict:
    entry = load_lock()["runtimes"].get(name)
    if entry is None:
        raise RuntimeInstallError(f"Unknown runtime {name!r}")
    return entry


def artifact(name: str, plat: Optional[str] = None) -> Optional[Artifact]:
    """The pinned build of runtime `name` for this platform, or None if there is none."""
    entry = _entry(name)
    plat = plat or platform_key()
    spec = entry["platforms"].get(plat) or entry["platforms"].get("any")
    if spec is None:
        return None
    raw_parts = spec.get("parts") or [spec]
    parts = []
    for raw in raw_parts:
        algo, digest = _digest(raw, name)
        parts.append(Part(file=raw["file"], url=raw["url"], algo=algo, digest=digest, size=raw.get("size"),
                          subdirs=tuple(raw.get("subdirs", ()))))
    first = parts[0]
    return Artifact(
        name=name, title=entry.get("title", name), version=spec.get("version", entry["version"]),
        platform=plat if plat in entry["platforms"] else "any", file=first.file, url=first.url,
        sha256=first.digest, size=first.size, home=spec.get("home", ""),
        requires=tuple(entry.get("requires", ())), parts=tuple(parts),
        bin=spec.get("bin", entry.get("bin", "bin")), setup=entry.get("setup", ""),
    )


def system_runtime(name: str) -> Optional[SystemRuntime]:
    """How runtime `name` is found on this OS when it isn't a pinned build, or None."""
    entry = _entry(name)
    os_key = platform_key().split("-")[0]
    spec = (entry.get("system") or {}).get(os_key)
    if spec is None:
        return None
    return SystemRuntime(
        name=name, title=entry.get("title", name), programs=tuple(spec["programs"]), paths=tuple(spec["paths"]),
        version_args=tuple(spec.get("version_args", ["--version"])), min_version=spec.get("min_version", ""),
        hint=spec.get("hint", ""), readable=tuple(spec.get("readable", ())),
    )


def unavailable_reason(name: str) -> Optional[str]:
    """Why runtime `name` isn't offered on this OS, when the lock file says."""
    os_key = platform_key().split("-")[0]
    return (_entry(name).get("unavailable") or {}).get(os_key)


def names() -> List[str]:
    return list(load_lock()["runtimes"])


def install_dir(art: Artifact) -> Path:
    return paths.runtimes_dir() / art.name / art.version


def runtime_home(name: str) -> Optional[Path]:
    """Root folder of an installed runtime (e.g. the JDK home), or None if not installed."""
    art = artifact(name)
    if art is None:
        return None
    folder = install_dir(art)
    marker = folder / MARKER
    if not marker.is_file():
        return None
    try:
        info = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if info.get("sha256") != art.identity:
        return None  # installed from another lock file; reinstall
    return folder / art.home if art.home else folder


def status() -> List[dict]:
    rows = []
    for name in names():
        art = artifact(name)
        home = runtime_home(name) if art else None
        system = system_runtime(name) if art is None else None
        rows.append({
            "name": name,
            "title": load_lock()["runtimes"][name].get("title", name),
            "version": art.version if art else ("system" if system else None),
            "available": art is not None,
            "system": system is not None,
            "installed": home is not None,
            "path": str(home) if home else None,
            "note": (system.hint if system else unavailable_reason(name)) if art is None else None,
        })
    return rows


# ---------------------------------------------------------------------------
# Download and verification

def _hash(path: Path, algo: str = "sha256") -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _download(art: Part, dest: Path, progress: Optional[Callable[[int, Optional[int]], None]]) -> None:
    if not art.url.startswith("https://"):
        raise RuntimeInstallError(f"Refusing a non-HTTPS download for {art.file}: {art.url}")
    req = urllib.request.Request(art.url, headers={"User-Agent": "Satyank-runtime-installer"})
    h = hashlib.new(art.algo)
    done = 0
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as resp, open(dest, "wb") as out:
        total = art.size or int(resp.headers.get("Content-Length") or 0) or None
        last = 0.0
        while True:
            block = resp.read(CHUNK)
            if not block:
                break
            done += len(block)
            if art.size and done > art.size:
                raise RuntimeInstallError(f"{art.file} is larger than the pinned size; refusing it.")
            h.update(block)
            out.write(block)
            if progress and time.monotonic() - last > 0.5:
                progress(done, total)
                last = time.monotonic()
    if progress:
        progress(done, done)
    _verify(art, dest, h.hexdigest(), done)


def _verify(art: Part, path: Path, digest: Optional[str] = None, size: Optional[int] = None) -> None:
    size = path.stat().st_size if size is None else size
    if art.size is not None and size != art.size:
        raise RuntimeInstallError(f"{art.file} is {size} bytes, but the pinned build is {art.size} bytes.")
    digest = digest or _hash(path, art.algo)
    if digest != art.digest:
        raise RuntimeInstallError(
            f"{art.file} does not match its pinned {art.algo} (got {digest}, expected {art.digest}). "
            "It was not installed."
        )


# ---------------------------------------------------------------------------
# Safe unpacking

def _safe_member_path(root: Path, name: str) -> Path:
    name = name.replace("\\", "/")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise RuntimeInstallError(f"Archive entry has an absolute path: {name!r}")
    target = (root / name).resolve()
    if target != root and root not in target.parents:
        raise RuntimeInstallError(f"Archive entry escapes the install folder: {name!r}")
    return target


def _extract_zip(archive: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            target = _safe_member_path(root, info.filename)
            # Unix symlinks stored in a zip (S_IFLNK in the high bits) are refused outright.
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeInstallError(f"Archive entry is a symbolic link: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            mode = (info.external_attr >> 16) & 0o777
            if mode and os.name != "nt":
                os.chmod(target, mode)


def _extract_tar(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:*") as tf:
        # The "data" filter refuses absolute paths, '..', links that point outside `dest`,
        # device files, and drops setuid/setgid bits.
        tf.extractall(dest, filter="data")


def _extract_7z(archive: Path, dest: Path) -> None:
    # Python can't read 7z; Windows' own bsdtar (libarchive) can. Every entry is checked first,
    # and bsdtar itself refuses absolute paths and '..' unless -P is given.
    tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
    if os.name != "nt" or not tar.is_file():
        raise RuntimeInstallError(f"{archive.name} is a 7z archive, which only Windows' built-in tar can unpack.")
    import subprocess
    listing = subprocess.run([str(tar), "-tf", str(archive)], capture_output=True, text=True, timeout=600)
    if listing.returncode != 0:
        raise RuntimeInstallError(f"Couldn't read {archive.name}: {listing.stderr.strip()[:300]}")
    root = dest.resolve()
    for line in listing.stdout.splitlines():
        if line.strip():
            _safe_member_path(root, line.strip())
    done = subprocess.run([str(tar), "-xf", str(archive), "-C", str(dest)], capture_output=True, text=True,
                          timeout=1800)
    if done.returncode != 0:
        raise RuntimeInstallError(f"Couldn't unpack {archive.name}: {done.stderr.strip()[:300]}")


def _unpack_one(archive: Path, dest: Path) -> None:
    lower = archive.name.lower()
    if lower.endswith((".zip", ".nupkg")):
        _extract_zip(archive, dest)
    elif lower.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar")):
        _extract_tar(archive, dest)
    elif lower.endswith(".7z"):
        _extract_7z(archive, dest)
    else:
        raise RuntimeInstallError(f"Don't know how to unpack {archive.name}")
    # Most archives hold one top folder (node-v22.../, jdk-21.../, python/, package/): drop it.
    entries = [p for p in dest.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        top = entries[0]
        for child in list(top.iterdir()):
            child.rename(dest / child.name)
        top.rmdir()


def _merge(src: Path, dest: Path) -> None:
    for child in src.iterdir():
        target = dest / child.name
        if child.is_dir() and target.is_dir():
            _merge(child, target)
        elif target.exists():
            raise RuntimeInstallError(f"Two parts of the runtime both hold {target.name}.")
        else:
            child.rename(target)


def _unpack(archive: Path, dest: Path, part: Optional[Part] = None) -> None:
    if part is None or not part.subdirs:
        if not any(dest.iterdir()):
            _unpack_one(archive, dest)
            return
    # Unpack aside, then merge (all of it, or only the named folders) into the runtime
    aside = dest.parent / f"part-{uuid.uuid4().hex[:8]}"
    aside.mkdir()
    try:
        _unpack_one(archive, aside)
        for sub in (part.subdirs if part and part.subdirs else ("",)):
            folder = (aside / sub) if sub else aside
            if not folder.is_dir():
                raise RuntimeInstallError(f"{archive.name} has no {sub} folder.")
            (folder / "manifest.in").unlink(missing_ok=True)   # Rust installer metadata, one per component
            _merge(folder, dest)
    finally:
        shutil.rmtree(aside, ignore_errors=True)


# ---------------------------------------------------------------------------
# Setup steps, run once after a runtime is unpacked (trusted code from the pinned archive)

def _run_setup_command(argv: List[str], env: Dict[str, str], cwd: Path) -> str:
    import subprocess
    done = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=str(cwd), timeout=1800)
    if done.returncode != 0:
        raise RuntimeInstallError(f"{Path(argv[0]).name} failed while setting up: {(done.stderr or done.stdout).strip()[:600]}")
    return done.stdout


def _setup_go(home: Path) -> None:
    """Compile Go's standard library once and list it in importcfg, so programs build with the
    compiler and linker alone: no shared build cache that one student could poison for others."""
    exe = ".exe" if os.name == "nt" else ""
    cache = home.parent / f".gocache-{uuid.uuid4().hex[:8]}"
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "TEMP", "TMP", "PATH", "HOME",
                                                              "USERPROFILE", "LOCALAPPDATA", "APPDATA")}
    env.update({"GOROOT": str(home), "GOCACHE": str(cache), "GOPATH": str(cache / "gopath"), "CGO_ENABLED": "0",
                "GOTOOLCHAIN": "local", "GOTELEMETRY": "off", "GOFLAGS": "-trimpath", "GO111MODULE": "off"})
    go = str(home / "bin" / f"go{exe}")
    try:
        listing = _run_setup_command([go, "list", "-export", "-f", "{{if .Export}}{{.ImportPath}}={{.Export}}{{end}}",
                                      "std"], env, home)
        pkg = home / "satyank-pkg"
        pkg.mkdir(exist_ok=True)
        lines = []
        for line in listing.splitlines():
            if "=" not in line:
                continue
            path, export = line.split("=", 1)
            name = path.replace("/", "%") + ".a"   # one flat folder; % can't appear in an import path
            shutil.copyfile(export, pkg / name)
            lines.append(f"packagefile {path}={pkg / name}")
        if not any(line.startswith("packagefile fmt=") for line in lines):
            raise RuntimeInstallError("Go's standard library didn't build (no fmt package).")
        (home / "satyank-importcfg").write_text("\n".join(lines) + "\n", encoding="utf-8")
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def _setup_dotnet_ref(home: Path) -> None:
    """A C# compiler response file naming every reference assembly of the pinned .NET."""
    refs = sorted(home.glob("ref/net*/*.dll"))
    if not refs:
        raise RuntimeInstallError("The .NET reference pack has no reference assemblies.")
    (home / "satyank-csc.rsp").write_text("\n".join(f'-r:"{r}"' for r in refs) + "\n", encoding="utf-8")


SETUP: Dict[str, Callable[[Path], None]] = {"go": _setup_go, "dotnet-ref": _setup_dotnet_ref}


# ---------------------------------------------------------------------------
# Install

def _prepare_runtimes_root() -> Path:
    # On Windows paths.runtimes_dir() lets every judge AppContainer read and run (never write)
    # what is unpacked below it.
    return paths.runtimes_dir()


def _fetch(part: Part, root: Path, from_dir: Optional[Path],
           progress: Optional[Callable[[int, Optional[int]], None]]) -> Path:
    """The verified archive of one part: from the offline folder, or downloaded."""
    if from_dir is not None:
        archive = Path(from_dir) / part.file
        if not archive.is_file():
            raise RuntimeInstallError(f"{part.file} is not in {from_dir}.")
        _verify(part, archive)
        return archive
    downloads = root / ".downloads"
    downloads.mkdir(exist_ok=True)
    archive = downloads / part.file
    if archive.is_file():
        try:
            _verify(part, archive)
        except RuntimeInstallError:
            archive.unlink()
    if not archive.is_file():
        partial = archive.with_name(archive.name + ".part")
        try:
            _download(part, partial, progress)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(archive)
    return archive


def install(name: str, from_dir: Optional[Path] = None, force: bool = False,
            progress: Optional[Callable[[int, Optional[int]], None]] = None) -> Path:
    """Installs runtime `name` (and what it requires). Returns its home folder."""
    art = artifact(name)
    if art is None:
        system = system_runtime(name)
        if system is not None:
            raise RuntimeInstallError(f"{system.title} comes from this computer, not from Satyank: {system.hint}")
        raise RuntimeInstallError(unavailable_reason(name) or f"{name} has no pinned build for {platform_key()}.")
    for dep in art.requires:
        if runtime_home(dep) is None:
            install(dep, from_dir=from_dir, progress=progress)
    if not force:
        home = runtime_home(name)
        if home is not None:
            return home

    root = _prepare_runtimes_root()
    final = install_dir(art)
    final.parent.mkdir(parents=True, exist_ok=True)
    # Not tempfile.mkdtemp: since Python 3.13 it gives the folder a protected owner-only ACL
    # on Windows, so the unpacked files would not inherit the judge's read access.
    staging = final.parent / f".{name}-{uuid.uuid4().hex[:12]}"
    staging.mkdir()
    fetched: List[Path] = []
    try:
        unpacked = staging / "files"
        unpacked.mkdir()
        for part in art.parts:
            archive = _fetch(part, root, from_dir, progress)
            if from_dir is None:
                fetched.append(archive)
            _unpack(archive, unpacked, part if len(art.parts) > 1 else None)
        if art.home and not (unpacked / art.home).is_dir():
            raise RuntimeInstallError(f"{art.file} has no {art.home} folder.")

        if final.exists():
            old = final.with_name(final.name + f".old-{int(time.time())}")
            final.rename(old)
            shutil.rmtree(old, ignore_errors=True)
        unpacked.rename(final)
        # Setup writes absolute paths (Go's importcfg, the C# references), so it runs in the
        # final folder; the marker comes last, so a failed setup is never taken as installed
        if art.setup:
            SETUP[art.setup](final / art.home if art.home else final)
        (final / MARKER).write_text(json.dumps({
            "name": art.name, "version": art.version, "platform": art.platform,
            "file": art.file, "sha256": art.identity, "installed_at": int(time.time()),
        }, indent=2), encoding="utf-8")
        for archive in fetched:
            archive.unlink(missing_ok=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    home = runtime_home(name)
    if home is None:
        raise RuntimeInstallError(f"{name} was unpacked but could not be found afterwards.")
    logger.info("Installed %s %s at %s", name, art.version, home)
    return home


def remove(name: str) -> bool:
    art = artifact(name)
    if art is None:
        return False
    folder = install_dir(art)
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    return True


def versions() -> Dict[str, str]:
    """name -> version for every installed runtime (recorded with each verdict)."""
    return {row["name"]: row["version"] for row in status() if row["installed"]}
