"""Download and install open-source signal-cli releases cross-platform."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .paths import (
    DEFAULT_SIGNAL_CLI_VERSION,
    MIN_JAVA_VERSION,
    find_java,
    get_java_major_version,
    get_signal_cli_dir,
)

RELEASE_URL_TEMPLATE = (
    "https://github.com/AsamK/signal-cli/releases/download/"
    "v{version}/signal-cli-{version}.tar.gz"
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_extract_tar(tar_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            member_path = (dest_resolved / member.name).resolve()
            if not str(member_path).startswith(str(dest_resolved) + os.sep) and member_path != dest_resolved:
                raise ValueError(f"Unsafe path in archive: {member.name!r}")
            if member.issym() or member.islnk():
                link_target = (member_path.parent / member.linkname).resolve()
                if not str(link_target).startswith(str(dest_resolved)):
                    raise ValueError(f"Unsafe link in archive: {member.name!r} -> {member.linkname!r}")
        if sys.version_info >= (3, 12):
            tf.extractall(dest_resolved, filter="data")
        else:
            tf.extractall(dest_resolved)


def java_install_hint() -> str:
    if sys.platform == "win32":
        return "winget install EclipseAdoptium.Temurin.25.JRE"
    if sys.platform == "darwin":
        return "brew install openjdk@25"
    return (
        "Install Eclipse Temurin 25 JRE (https://adoptium.net) or OpenJDK 25 "
        "via your distro package manager."
    )


def install_signal_cli(
    version: str | None = None,
    dest_dir: Path | None = None,
    expected_sha256: str | None = None,
    verify_gpg: bool = False,
    force: bool = False,
) -> Path:
    """Download and install signal-cli from its official GitHub release."""
    ver = version or os.environ.get("SIGNAL_CLI_VERSION") or DEFAULT_SIGNAL_CLI_VERSION
    target = Path(dest_dir).expanduser().resolve() if dest_dir else get_signal_cli_dir()

    if not force:
        if (target / "lib").is_dir() and any((target / "lib").glob("signal-cli*.jar")):
            print(f"signal-cli is already installed at {target}")
            return target
        system_cli = shutil.which("signal-cli")
        if system_cli:
            print(f"Using system signal-cli at {system_cli}")
            return Path(system_cli)

    url = RELEASE_URL_TEMPLATE.format(version=ver)
    print(f"Downloading signal-cli v{ver} from {url} ...")

    with tempfile.TemporaryDirectory(prefix="signal-cli-install-") as tmp:
        tmp_path = Path(tmp)
        archive = tmp_path / f"signal-cli-{ver}.tar.gz"
        req = urllib.request.Request(url, headers={"User-Agent": "signal-transcriber"})
        with urllib.request.urlopen(req, timeout=120) as resp, archive.open("wb") as out:
            shutil.copyfileobj(resp, out)

        digest = _sha256_file(archive)
        print(f"Downloaded signal-cli-{ver}.tar.gz (SHA-256: {digest})")
        if expected_sha256:
            if digest.lower() != expected_sha256.lower():
                raise RuntimeError(
                    f"SHA-256 mismatch! Expected {expected_sha256}, got {digest}"
                )
            print("SHA-256 verified.")

        if verify_gpg:
            asc_url = url + ".asc"
            asc_path = tmp_path / f"signal-cli-{ver}.tar.gz.asc"
            req_asc = urllib.request.Request(asc_url, headers={"User-Agent": "signal-transcriber"})
            with urllib.request.urlopen(req_asc, timeout=60) as resp, asc_path.open("wb") as out:
                shutil.copyfileobj(resp, out)
            if not shutil.which("gpg"):
                raise RuntimeError("--verify-gpg requested, but 'gpg' is not installed on PATH.")
            proc = subprocess.run(["gpg", "--verify", str(asc_path), str(archive)], text=True)
            if proc.returncode != 0:
                raise RuntimeError(
                    "GPG verification failed. Import AsamK's signing key first, "
                    "or re-run without --verify-gpg."
                )
            print("GPG signature verified.")

        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir()
        _safe_extract_tar(archive, extract_dir)

        inner = extract_dir / f"signal-cli-{ver}"
        if not (inner / "lib").is_dir():
            raise RuntimeError(f"Unexpected signal-cli archive layout in {extract_dir}")

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(inner), str(target))

    print(f"Installed signal-cli v{ver} to {target}")

    java = find_java()
    java_ver = get_java_major_version(java)
    if java_ver is None or java_ver < MIN_JAVA_VERSION:
        print(
            f"\nNOTE: signal-cli v{ver} requires Java {MIN_JAVA_VERSION}+ "
            f"(detected: {java_ver or 'none'}).\n"
            f"Install Java {MIN_JAVA_VERSION}: {java_install_hint()}"
        )
    else:
        print(f"Java {java_ver} detected at {java}.")

    return target
