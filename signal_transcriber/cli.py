"""Unified cross-platform CLI for signal-transcriber.

Subcommands:
  signal-transcriber setup       # install open-source signal-cli & check Java
  signal-transcriber link        # link your Signal account (QR code / deep link)
  signal-transcriber bot         # run the Signal transcriber bot
  signal-transcriber watch       # watch a folder (e.g. Downloads) for audio files
  signal-transcriber transcribe  # transcribe one or more local audio files
  signal-transcriber doctor      # inspect environment, hardware, Java, and signal-cli
"""

from __future__ import annotations

import argparse
import platform
import shutil
import sys

from . import __version__, bot, transcribe
from .paths import (
    MIN_JAVA_VERSION,
    build_signal_cli_cmd,
    find_java,
    get_data_dir,
    get_java_major_version,
    get_signal_cli_dir,
    has_nvidia_gpu,
    is_android_environment,
    recommended_model,
    total_memory_gb,
)
from .setup_signal_cli import install_signal_cli, java_install_hint


def run_doctor(data_dir: str | None = None, signal_cli_dir: str | None = None) -> int:
    print(f"signal-transcriber v{__version__}")
    print(f"Platform:          {platform.system()} {platform.release()} ({platform.machine()})")
    print(f"Python:            {platform.python_version()} ({sys.executable})")
    mem = total_memory_gb()
    print(f"RAM:               {f'{mem:.1f} GiB' if mem is not None else 'unknown'}")
    print(f"NVIDIA GPU:        {'yes' if has_nvidia_gpu() else 'no'}")
    print(f"Android/Mobile:    {'yes' if is_android_environment() else 'no'}")
    print(f"Recommended model: {recommended_model('auto')}")
    print(f"Data directory:    {get_data_dir(data_dir)}")
    print(f"signal-cli dir:    {get_signal_cli_dir(signal_cli_dir)}")

    issues = 0

    java = find_java()
    java_ver = get_java_major_version(java)
    if java_ver is not None and java_ver >= MIN_JAVA_VERSION:
        print(f"Java:              OK (Java {java_ver} at {java})")
    else:
        issues += 1
        print(
            f"Java:              MISSING/OLD (found {java_ver or 'none'}; need Java {MIN_JAVA_VERSION}+)\n"
            f"                   Install hint: {java_install_hint()}"
        )

    try:
        cmd = build_signal_cli_cmd("--version", data_dir=get_data_dir(data_dir), signal_cli_dir=get_signal_cli_dir(signal_cli_dir))
        print(f"signal-cli:        OK ({cmd[0]})")
    except FileNotFoundError:
        issues += 1
        print("signal-cli:        MISSING (run 'signal-transcriber setup')")

    backends = []
    try:
        import faster_whisper  # noqa: F401
        backends.append("faster-whisper")
    except ImportError:
        pass
    if shutil.which("whisper-cli") or shutil.which("whisper-cpp"):
        backends.append("whisper-cpp")
    if backends:
        print(f"Whisper backends:  OK ({', '.join(backends)})")
    else:
        issues += 1
        print("Whisper backends:  MISSING (install faster-whisper or whisper.cpp)")

    return 0 if issues == 0 else 1


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list or args_list[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    if args_list[0] in ("-V", "--version"):
        print(f"signal-transcriber {__version__}")
        return

    cmd, rest = args_list[0], args_list[1:]

    if cmd == "setup":
        ap = argparse.ArgumentParser(prog="signal-transcriber setup")
        ap.add_argument("--version", default=None, help="signal-cli release version")
        ap.add_argument("--dest", default=None, help="installation directory for signal-cli")
        ap.add_argument("--sha256", default=None, help="expected SHA-256 of the release tarball")
        ap.add_argument("--verify-gpg", action="store_true", help="verify release .asc signature with gpg")
        ap.add_argument("--force", action="store_true", help="re-download even if already installed")
        parsed = ap.parse_args(rest)
        install_signal_cli(
            version=parsed.version,
            dest_dir=parsed.dest,
            expected_sha256=parsed.sha256,
            verify_gpg=parsed.verify_gpg,
            force=parsed.force,
        )
        return

    if cmd == "doctor":
        ap = argparse.ArgumentParser(prog="signal-transcriber doctor")
        ap.add_argument("--data-dir", default=None)
        ap.add_argument("--signal-cli-dir", default=None)
        parsed = ap.parse_args(rest)
        sys.exit(run_doctor(parsed.data_dir, parsed.signal_cli_dir))

    if cmd == "link":
        bot.main(["link", *rest])
        return

    if cmd == "bot":
        bot.main(["run", *rest])
        return

    if cmd in ("watch", "transcribe"):
        transcribe.main(rest)
        return

    sys.exit(f"Unknown command: {cmd!r}\n\n{__doc__.strip()}")


if __name__ == "__main__":
    main()
