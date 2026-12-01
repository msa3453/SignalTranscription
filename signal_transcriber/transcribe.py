"""100% local, open-source transcriber for Signal voice messages.

Supports:
  - faster-whisper (CTranslate2 + OpenAI Whisper, MIT licensed) — default on
    Windows, macOS, Linux, Docker, and Android Termux (proot).
  - whisper.cpp (`whisper-cli`, MIT licensed) — optional zero-Python-ML backend
    for native Termux, Apple Silicon Metal, or low-RAM ARM devices.

Usage:
  signal-transcriber-watch                 # watch Downloads (default)
  signal-transcriber-watch --watch DIR     # watch another folder
  signal-transcriber-watch FILE [FILE...]  # transcribe specific files and exit
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import site
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .paths import (
    disable_windows_quick_edit,
    ensure_private_dir,
    get_data_dir,
    recommended_model,
    repo_root,
)

AUDIO_EXTS = {".aac", ".m4a", ".ogg", ".opus", ".mp3", ".wav", ".webm", ".flac", ".mp4"}
DEFAULT_MODEL = "auto"
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


def _is_cache_miss_error(exc: Exception) -> bool:
    """Heuristic check for huggingface_hub / faster-whisper local cache miss."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "localentrynotfound" in name or isinstance(exc, FileNotFoundError):
        return True
    needles = (
        "local_files_only",
        "cannot find an appropriate cached snapshot",
        "not found in the local cache",
        "no such file or directory",
        "unable to open file 'model.bin'",
    )
    return any(n in msg for n in needles)


def add_cuda_dlls() -> None:
    """Make pip-installed NVIDIA cuBLAS/cuDNN DLLs visible on Windows."""
    if os.name != "nt":
        return
    site_dirs = list(site.getsitepackages())
    try:
        site_dirs.append(site.getusersitepackages())
    except AttributeError:
        pass
    for sp in site_dirs:
        nvidia_dir = Path(sp) / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for bin_dir in nvidia_dir.glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]


class FasterWhisperBackend:
    """Local transcription via faster-whisper (CTranslate2, MIT).

    Always tries the local Hugging Face cache first (`local_files_only=True`) so
    once model weights are on disk, zero network requests (not even metadata
    checks) are sent to Hugging Face — even across idle unloads/reloads.
    """

    def __init__(self, model_name: str, device: str, local_only: bool = False):
        add_cuda_dlls()
        import numpy as np
        from faster_whisper import WhisperModel

        resolved = recommended_model(device) if model_name == "auto" else model_name
        if device == "auto":
            attempts = [("cuda", "float16"), ("cpu", "int8")]
        else:
            attempts = [(device, "float16" if device == "cuda" else "int8")]

        def _try_attempts(*, offline: bool) -> tuple[WhisperModel | None, str | None, Exception | None, bool]:
            last_err: Exception | None = None
            saw_cache_miss = False
            for dev, compute in attempts:
                try:
                    model = WhisperModel(
                        resolved,
                        device=dev,
                        compute_type=compute,
                        local_files_only=offline,
                    )
                    # Tiny warm-up decode so missing CUDA libraries fail here, not mid-message.
                    list(model.transcribe(np.zeros(16000, dtype=np.float32))[0])
                    mode = "local cache" if offline else "downloaded"
                    print(f"Loaded Whisper '{resolved}' on {dev} ({compute}) [faster-whisper, {mode}]")
                    return model, dev, None, False
                except Exception as e:
                    last_err = e
                    if _is_cache_miss_error(e):
                        saw_cache_miss = True
                        break  # model isn't cached yet; no need to retry other devices offline
                    print(f"Could not use {dev}: {e}")
            return None, None, last_err, saw_cache_miss

        # 1. Local-cache-first: zero Hugging Face requests when weights are already cached.
        model, dev, last_err, saw_cache_miss = _try_attempts(offline=True)
        if model is not None and dev is not None:
            self.model = model
            self.model_name = resolved
            self.device = dev
            return

        # 2. Only hit Hugging Face once on a fresh install when weights are missing from cache.
        offline_enforced = local_only or os.environ.get("HF_HUB_OFFLINE") == "1"
        if saw_cache_miss and not offline_enforced:
            print(
                f"Whisper model '{resolved}' not in local cache; "
                "downloading open-source weights once from Hugging Face..."
            )
            model, dev, last_err, _ = _try_attempts(offline=False)
            if model is not None and dev is not None:
                self.model = model
                self.model_name = resolved
                self.device = dev
                return

        hint = (
            " (offline mode is enabled; run once without --offline to download weights)"
            if saw_cache_miss and offline_enforced
            else ""
        )
        sys.exit(f"Failed to load Whisper model '{resolved}': {last_err}{hint}")

    def transcribe(self, path: str | Path, language: str | None = None) -> tuple[str, str]:
        segments, info = self.model.transcribe(
            str(path), language=language, vad_filter=True, beam_size=5
        )
        text = " ".join(s.text.strip() for s in segments).strip()
        return text, info.language or (language or "unknown")


class WhisperCppBackend:
    """Local transcription via open-source whisper.cpp (`whisper-cli`, MIT)."""

    def __init__(self, model_path: str):
        exe = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
        if not exe:
            sys.exit(
                "whisper.cpp backend requested, but 'whisper-cli' was not found on PATH."
            )
        if not model_path or model_path == "auto":
            env_model = os.environ.get("WHISPER_CPP_MODEL")
            if env_model:
                model_path = env_model
            else:
                sys.exit(
                    "For --backend whisper-cpp, pass --model /path/to/ggml-*.bin "
                    "or set WHISPER_CPP_MODEL."
                )
        if not Path(model_path).is_file():
            sys.exit(f"whisper.cpp model file not found: {model_path}")
        self.exe = exe
        self.model_path = str(Path(model_path).expanduser().resolve())
        print(f"Using whisper.cpp ({self.exe}) with model '{Path(self.model_path).name}'")

    def _ensure_wav(self, path: Path, tmp_dir: Path) -> Path:
        if path.suffix.lower() == ".wav":
            return path
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is required to convert non-WAV audio for whisper.cpp.")
        wav_path = tmp_dir / "input.wav"
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(path), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg conversion failed: {proc.stderr.strip()}")
        return wav_path

    def transcribe(self, path: str | Path, language: str | None = None) -> tuple[str, str]:
        src = Path(path)
        with tempfile.TemporaryDirectory(prefix="whispercpp-") as tmp:
            tmp_dir = Path(tmp)
            wav = self._ensure_wav(src, tmp_dir)
            out_prefix = tmp_dir / "out"
            cmd = [
                self.exe,
                "-m",
                self.model_path,
                "-f",
                str(wav),
                "-oj",
                "-of",
                str(out_prefix),
                "-nt",
            ]
            if language:
                cmd.extend(["-l", language])
            else:
                cmd.extend(["-l", "auto"])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"whisper-cli failed: {proc.stderr.strip()}")
            json_out = out_prefix.with_suffix(".json")
            if json_out.is_file():
                data = json.loads(json_out.read_text(encoding="utf-8"))
                segments = data.get("transcription") or []
                text = " ".join((seg.get("text") or "").strip() for seg in segments).strip()
                lang = (data.get("result") or {}).get("language") or (language or "unknown")
                return text, lang
            return proc.stdout.strip(), language or "unknown"


def has_faster_whisper() -> bool:
    """Fast check for faster-whisper without importing CTranslate2/numpy."""
    return "faster_whisper" in sys.modules or importlib.util.find_spec("faster_whisper") is not None


def _venv_hint() -> str:
    root = repo_root()
    if not root:
        return ""
    venv_py = (
        root / ".venv" / "Scripts" / "python.exe"
        if sys.platform == "win32"
        else root / ".venv" / "bin" / "python"
    )
    if not venv_py.is_file():
        return ""
    try:
        if Path(sys.executable).resolve() == venv_py.resolve():
            return ""
    except OSError:
        pass
    if sys.platform == "win32":
        return (
            f"\nIt looks like you ran system Python ({sys.executable}) instead of this project's .venv.\n"
            "Run the bot using:\n"
            '  "Start Signal bot.bat"\n'
            "or:\n"
            r"  .venv\Scripts\python signal_bot.py"
        )
    return (
        f"\nIt looks like you ran system Python ({sys.executable}) instead of this project's .venv.\n"
        "Run the bot using:\n"
        "  .venv/bin/signal-transcriber bot\n"
        "or:\n"
        "  .venv/bin/python signal_bot.py"
    )


def check_backend_available(backend: str = "auto", model: str = DEFAULT_MODEL) -> str | None:
    """Return an error message if no local Whisper backend is available, else None."""
    has_fw = has_faster_whisper()
    has_cpp = bool(shutil.which("whisper-cli") or shutil.which("whisper-cpp"))

    if backend == "faster-whisper":
        if has_fw:
            return None
        return (
            "faster-whisper is not installed in this Python environment. "
            "Install it (`pip install faster-whisper`) or use `--backend whisper-cpp`."
            + _venv_hint()
        )

    if backend == "whisper-cpp":
        if not has_cpp:
            return "whisper.cpp backend requested, but 'whisper-cli' was not found on PATH."
        if (not model or model == "auto") and not os.environ.get("WHISPER_CPP_MODEL"):
            return (
                "For --backend whisper-cpp, pass --model /path/to/ggml-*.bin "
                "or set WHISPER_CPP_MODEL."
            )
        return None

    # backend == "auto"
    if has_fw or has_cpp:
        return None
    return (
        "No local Whisper backend found. Install faster-whisper (`pip install faster-whisper`) "
        "or install whisper.cpp (`whisper-cli`) and set WHISPER_CPP_MODEL."
        + _venv_hint()
    )


def load_model(
    name: str = DEFAULT_MODEL,
    device: str = "auto",
    backend: str = "auto",
    local_only: bool = False,
):
    """Load the local open-source Whisper backend."""
    if backend == "whisper-cpp":
        return WhisperCppBackend(name)
    if backend == "faster-whisper":
        return FasterWhisperBackend(name, device, local_only=local_only)

    # backend == "auto": prefer faster-whisper, fall back to whisper-cpp if available
    try:
        import faster_whisper  # noqa: F401
        return FasterWhisperBackend(name, device, local_only=local_only)
    except ImportError:
        if shutil.which("whisper-cli") or shutil.which("whisper-cpp"):
            return WhisperCppBackend(name)
        sys.exit(
            "No local Whisper backend found. Install faster-whisper (`pip install faster-whisper`) "
            "or install whisper.cpp (`whisper-cli`) and set WHISPER_CPP_MODEL."
            + _venv_hint()
        )


def transcribe(model, path: str | Path, language: str | None = None) -> tuple[str, str]:
    return model.transcribe(path, language=language)


def wait_until_stable(path: Path, timeout: int = 30) -> bool:
    """Wait for a file that is still being written to stop growing."""
    last = -1
    for _ in range(timeout * 2):
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return False
        if size == last and size > 0:
            return True
        last = size
        time.sleep(0.5)
    return True


def can_show_popup() -> bool:
    """True when a desktop GUI display and tkinter are likely available."""
    if sys.platform in ("win32", "darwin"):
        pass
    elif not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        import tkinter  # noqa: F401
        return True
    except ImportError:
        return False


def copy_to_clipboard(text: str) -> bool:
    """Best-effort cross-platform clipboard copy (works on desktop & Termux)."""
    cmds: list[list[str]] = []
    if sys.platform == "win32":
        cmds = [["clip"]]
    elif sys.platform == "darwin":
        cmds = [["pbcopy"]]
    else:
        cmds = [
            ["termux-clipboard-set"],
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ]
    for cmd in cmds:
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True, timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def show_popup(title: str, text: str) -> None:
    """Small window with the transcript and a Copy button. Copies on open."""
    import tkinter as tk

    root = tk.Tk()
    root.title(title)
    root.geometry("520x260")
    root.attributes("-topmost", True)

    font_family = "Segoe UI" if sys.platform == "win32" else ("Helvetica" if sys.platform == "darwin" else "TkDefaultFont")
    box = tk.Text(root, wrap="word", font=(font_family, 11), padx=10, pady=10)
    box.insert("1.0", text)
    box.pack(fill="both", expand=True)

    def copy():
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()

    bar = tk.Frame(root)
    bar.pack(fill="x")
    tk.Button(bar, text="Copy", command=copy, width=10).pack(side="left", padx=6, pady=6)
    tk.Button(bar, text="Close", command=root.destroy, width=10).pack(side="right", padx=6, pady=6)

    copy()
    root.after(300, lambda: root.attributes("-topmost", False))
    root.mainloop()


def open_popup(title: str, text: str):
    """Show the popup in its own process so it never blocks transcription."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "signal_transcriber.transcribe", "--popup", title],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    proc.stdin.write(text.encode("utf-8"))
    proc.stdin.close()
    return proc


def handle(model, path: Path, args):
    print(f"\n> {path.name}")
    start = time.time()
    text, lang = transcribe(model, path, args.language)
    display = text or "(no speech detected)"
    print(f"[{lang}, {time.time() - start:.1f}s] {display}")

    if args.save_txt:
        path.with_suffix(path.suffix + ".txt").write_text(text, encoding="utf-8")

    data_dir = ensure_private_dir(get_data_dir(args.data_dir))
    with open(data_dir / "transcripts.log", "a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{path.name}\t{text}\n")

    if not args.no_popup and can_show_popup():
        return open_popup(path.name, display)
    if text:
        copy_to_clipboard(text)
    return None


def watch(model, folder: str | Path, args) -> None:
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        sys.exit(f"Watch folder does not exist: {folder}")
    seen = {p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXTS}
    print(f"Watching {folder} for new voice messages. Press Ctrl+C to stop.")
    with disable_windows_quick_edit():
        while True:
            for p in folder.iterdir():
                if p in seen or p.suffix.lower() not in AUDIO_EXTS:
                    continue
                seen.add(p)
                if wait_until_stable(p):
                    try:
                        handle(model, p, args)
                    except Exception as e:
                        print(f"Failed on {p.name}: {e}")
            time.sleep(1)


def serve(model) -> None:
    """Helper-process mode: read {"path", "language"} JSON lines on stdin, answer
    with {"text", "lang"} or {"error"} JSON lines. Exits when stdin closes, which
    frees all GPU memory."""
    sys.stdin.reconfigure(encoding="utf-8")
    print("READY")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            text, lang = transcribe(model, req["path"], req.get("language"))
            print(json.dumps({"text": text, "lang": lang}))
        except Exception as e:
            print(json.dumps({"error": str(e)}))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Transcribe Signal voice messages locally.")
    ap.add_argument("files", nargs="*", help="audio files to transcribe (otherwise watch mode)")
    ap.add_argument("--watch", default=str(Path.home() / "Downloads"), help="folder to watch")
    ap.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help="Whisper model name, path for whisper-cpp, or 'auto' (default: auto)",
    )
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument(
        "--backend",
        default="auto",
        choices=["auto", "faster-whisper", "whisper-cpp"],
        help="local open-source transcription backend (default: auto)",
    )
    ap.add_argument("--language", default=None, help="force a language code, e.g. en (default: auto-detect)")
    ap.add_argument(
        "--offline",
        "--local-only",
        dest="local_only",
        action="store_true",
        help="never download weights from Hugging Face (cached weights are already loaded offline by default)",
    )
    ap.add_argument("--save-txt", action="store_true", help="write a .txt next to each audio file")
    ap.add_argument("--no-popup", action="store_true", help="don't show the transcript window")
    ap.add_argument("--data-dir", default=None, help="override data directory for transcripts.log")
    ap.add_argument("--popup", metavar="TITLE", help=argparse.SUPPRESS)
    ap.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)

    if args.popup:
        show_popup(args.popup, sys.stdin.buffer.read().decode("utf-8"))
        return

    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    model = load_model(args.model, args.device, backend=args.backend, local_only=args.local_only)

    if args.serve:
        serve(model)
        return

    if args.files:
        popups = [handle(model, Path(f), args) for f in args.files]
        for p in popups:
            if p:
                p.wait()
    else:
        try:
            watch(model, args.watch, args)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
