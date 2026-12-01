"""Cross-platform path, Java, signal-cli, and hardware detection helpers."""

from __future__ import annotations

import contextlib
import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

APP_NAME = "signal-transcriber"
DEFAULT_SIGNAL_CLI_VERSION = "0.14.9"
MIN_JAVA_VERSION = 25


def repo_root() -> Path | None:
    """Return the repository root if running from a source checkout, else None."""
    candidate = Path(__file__).resolve().parent.parent
    if (candidate / "pyproject.toml").is_file() or (candidate / "signal_bot.py").is_file():
        return candidate
    return None


def user_data_root() -> Path:
    """Return the OS-standard per-user data directory (outside any git repo)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / APP_NAME


def get_data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve the Signal account data directory.

    Priority:
      1. Explicit CLI flag (`--data-dir`)
      2. `SIGNAL_TRANSCRIBER_DATA_DIR` environment variable
      3. Existing `signal-data/` in a source checkout or current directory
         (preserves existing personal installations seamlessly)
      4. OS per-user data directory (kept outside git repos by default)
    """
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("SIGNAL_TRANSCRIBER_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    root = repo_root()
    if root and (root / "signal-data").is_dir():
        return root / "signal-data"
    cwd_data = Path.cwd() / "signal-data"
    if cwd_data.is_dir():
        return cwd_data
    return user_data_root() / "signal-data"


def ensure_private_dir(path: Path) -> Path:
    """Create directory with owner-only permissions on POSIX systems."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def get_signal_cli_dir(explicit: str | Path | None = None) -> Path:
    """Resolve where a locally downloaded signal-cli bundle lives."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("SIGNAL_CLI_DIR")
    if env:
        return Path(env).expanduser().resolve()
    root = repo_root()
    if root and (root / "signal-cli" / "lib").is_dir():
        return root / "signal-cli"
    cwd_cli = Path.cwd() / "signal-cli"
    if (cwd_cli / "lib").is_dir():
        return cwd_cli
    return user_data_root() / "signal-cli"


def get_java_major_version(java_path: str | Path) -> int | None:
    """Return the major Java version (e.g. 25) for `java_path`, or None if unknown."""
    try:
        proc = subprocess.run(
            [str(java_path), "-version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = (proc.stderr or "") + "\n" + (proc.stdout or "")
    m = re.search(r'version\s+"(\d+)(?:\.(\d+))?', output)
    if not m:
        m = re.search(r"openjdk\s+(\d+)", output, re.IGNORECASE)
    if not m:
        return None
    major = int(m.group(1))
    if major == 1 and m.lastindex and m.lastindex >= 2 and m.group(2):
        return int(m.group(2))
    return major


def _candidate_java_paths() -> list[Path]:
    exe = "java.exe" if os.name == "nt" else "java"
    candidates: list[Path] = []

    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(Path(java_home) / "bin" / exe)

    if os.name == "nt":
        for base in [
            Path(r"C:\Program Files\Eclipse Adoptium"),
            Path(r"C:\Program Files\Java"),
            Path(r"C:\Program Files\Microsoft"),
            Path(r"C:\Program Files\Zulu"),
        ]:
            if base.is_dir():
                for pattern in ("jre-25*", "jdk-25*", "jre-*", "jdk-*"):
                    candidates.extend(sorted((p / "bin" / exe for p in base.glob(pattern)), reverse=True))
    elif sys.platform == "darwin":
        for args in (["-v", "25+"], []):
            try:
                out = subprocess.run(
                    ["/usr/libexec/java_home", *args],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if out.returncode == 0 and out.stdout.strip():
                    candidates.append(Path(out.stdout.strip()) / "bin" / "java")
            except (OSError, subprocess.SubprocessError):
                pass
        for brew_base in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):
            if brew_base.is_dir():
                for pattern in ("openjdk@25", "openjdk", "openjdk@*"):
                    for p in sorted(brew_base.glob(pattern), reverse=True):
                        candidates.append(p / "bin" / "java")
                        candidates.append(p / "libexec" / "openjdk.jdk" / "Contents" / "Home" / "bin" / "java")
    else:
        for jvm_dir in (Path("/usr/lib/jvm"), Path("/opt/java")):
            if jvm_dir.is_dir():
                for p in sorted(jvm_dir.iterdir(), reverse=True):
                    candidates.append(p / "bin" / "java")
        prefix = os.environ.get("PREFIX")
        if prefix:
            candidates.append(Path(prefix) / "bin" / "java")

    which_java = shutil.which("java")
    if which_java:
        candidates.append(Path(which_java))

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[Path] = []
    for p in candidates:
        key = str(p)
        if key not in seen and p.is_file():
            seen.add(key)
            unique.append(p)
    return unique


def find_java(min_version: int = MIN_JAVA_VERSION) -> str:
    """Locate the best Java executable on this system (preferring >= `min_version`)."""
    candidates = _candidate_java_paths()
    best_any: tuple[int, str] | None = None
    for path in candidates:
        ver = get_java_major_version(path)
        if ver is not None and ver >= min_version:
            return str(path)
        if ver is not None and (best_any is None or ver > best_any[0]):
            best_any = (ver, str(path))
    if best_any:
        return best_any[1]
    if candidates:
        return str(candidates[0])
    return "java"


def build_signal_cli_cmd(
    *args: str,
    data_dir: Path | None = None,
    signal_cli_dir: Path | None = None,
) -> list[str]:
    """Construct a cross-platform command to run signal-cli.

    Uses a local `signal-cli/lib` bundle via `java -cp ... org.asamk.signal.Main`
    (avoiding Windows cmd.exe line-length limits in signal-cli.bat), or falls
    back to a system-installed `signal-cli` binary on PATH.
    """
    cfg = data_dir or get_data_dir()
    cli_dir = signal_cli_dir or get_signal_cli_dir()
    lib_dir = cli_dir / "lib"

    if lib_dir.is_dir() and any(lib_dir.glob("signal-cli*.jar")):
        java = find_java()
        return [
            java,
            "--enable-native-access=ALL-UNNAMED",
            "-cp",
            str(lib_dir / "*"),
            "org.asamk.signal.Main",
            "--config",
            str(cfg),
            *args,
        ]

    system_cli = shutil.which("signal-cli")
    if system_cli:
        return [system_cli, "--config", str(cfg), *args]

    raise FileNotFoundError(
        "signal-cli was not found. Run 'signal-transcriber setup' (or setup.bat / ./setup.sh) "
        "to download open-source signal-cli automatically, or install it on PATH."
    )


def is_termux() -> bool:
    """True when running natively inside Android Termux."""
    return bool(os.environ.get("TERMUX_VERSION")) or Path("/data/data/com.termux").exists()


def is_android_environment() -> bool:
    """True on native Android/Termux or Linux proot running on Android."""
    if is_termux():
        return True
    if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_DATA"):
        return True
    if os.environ.get("SIGNAL_TRANSCRIBER_MOBILE") == "1":
        return True
    return False


def total_memory_gb() -> float | None:
    """Return total system RAM in GiB, or None if unavailable."""
    try:
        if sys.platform == "win32":
            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatus()
            stat.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.ullTotalPhys / (1024 ** 3)
        elif hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                return (pages * page_size) / (1024 ** 3)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return kb / (1024 ** 2)
    except (OSError, ValueError):
        pass
    return None


def has_nvidia_gpu() -> bool:
    """Fast heuristic check for an NVIDIA GPU (without importing heavy ML libs)."""
    if sys.platform == "darwin":
        return False
    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                ["nvidia-smi", "-L"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return proc.returncode == 0 and "GPU " in proc.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def recommended_model(device: str = "auto") -> str:
    """Choose a sensible local Whisper model for the current hardware."""
    env_model = os.environ.get("SIGNAL_TRANSCRIBER_MODEL")
    if env_model:
        return env_model
    if device == "cuda" or (device == "auto" and has_nvidia_gpu()):
        return "large-v3-turbo"
    mem = total_memory_gb()
    machine = platform.machine().lower()
    if is_android_environment() or (mem is not None and mem < 6.0):
        return "base"
    if machine.startswith(("arm", "aarch64")) and sys.platform != "darwin":
        return "base"
    return "small"


@contextlib.contextmanager
def disable_windows_quick_edit():
    """Disable Windows Console QuickEdit mode for the duration of the block.

    In Windows Command Prompt, clicking inside the console window enters
    QuickEdit 'Select' mode, which blocks all stdout `print()` calls until the
    user presses Esc/Enter. Disabling QuickEdit while the bot/watcher runs
    prevents accidental clicks from silently freezing event processing.
    """
    if sys.platform != "win32":
        yield
        return

    STD_INPUT_HANDLE = -10
    ENABLE_QUICK_EDIT_MODE = 0x0040
    ENABLE_EXTENDED_FLAGS = 0x0080
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    windll = getattr(ctypes, "windll", None)
    kernel32 = getattr(windll, "kernel32", None) if windll is not None else None
    if kernel32 is None:
        yield
        return

    handle = None
    orig_mode = ctypes.c_uint32()
    changed = False
    try:
        handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        if handle not in (None, 0, -1, INVALID_HANDLE_VALUE):
            if kernel32.GetConsoleMode(handle, ctypes.byref(orig_mode)):
                if orig_mode.value & ENABLE_QUICK_EDIT_MODE:
                    new_mode = (orig_mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
                    if kernel32.SetConsoleMode(handle, new_mode):
                        changed = True
    except Exception:
        changed = False

    try:
        yield
    finally:
        if changed and handle not in (None, 0, -1, INVALID_HANDLE_VALUE):
            try:
                kernel32.SetConsoleMode(handle, orig_mode.value)
            except Exception:
                pass
