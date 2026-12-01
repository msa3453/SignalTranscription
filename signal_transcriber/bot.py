"""Transcribe Signal voice messages in the chat, on request.

Runs signal-cli as a linked device on your account. When anyone in a chat reacts
to a voice message with the trigger emoji (default 📝), or you quote-reply to it
with "/t", this posts a quoted reply with the transcript that everyone in the
chat can see. Your own trigger reaction/message is removed afterwards.

Multi-user deduplication:
If two or more people in the same Signal chat run this bot, they coordinate
automatically (staggered backoff + temporary ⏳ claim reaction + deterministic
tie-breaker + passive transcript detection) so each voice message is transcribed
only once.

Usage:
  signal-transcriber link      # one-time: link to your account (scan a QR code)
  signal-transcriber bot       # run the bot
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .dedup import (
    DEFAULT_CLAIM_EMOJI,
    TRANSCRIPT_PREFIX,
    DedupAction,
    DedupCoordinator,
    TriggerRequest,
    canonical_actor,
    is_transcript_message,
)
from .paths import (
    build_signal_cli_cmd,
    disable_windows_quick_edit,
    ensure_private_dir,
    get_data_dir,
    get_signal_cli_dir,
    is_termux,
)
from . import transcribe as tr

TEXT_TRIGGERS = {"/t", "/transcribe"}
PREFIX = TRANSCRIPT_PREFIX
INDEX_LIMIT = 2000


def signal_cli_cmd(
    *args: str,
    data_dir: Path | None = None,
    signal_cli_dir: Path | None = None,
) -> list[str]:
    return build_signal_cli_cmd(*args, data_dir=data_dir, signal_cli_dir=signal_cli_dir)


def signal_cli(
    *args: str,
    data_dir: Path | None = None,
    signal_cli_dir: Path | None = None,
    **kw: Any,
) -> subprocess.Popen:
    return subprocess.Popen(
        signal_cli_cmd(*args, data_dir=data_dir, signal_cli_dir=signal_cli_dir),
        **kw,
    )


def _load_or_create_instance_id(data_dir: Path) -> str:
    id_file = data_dir / "instance_id"
    if id_file.is_file():
        val = id_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    val = uuid.uuid4().hex
    try:
        id_file.write_text(val + "\n", encoding="utf-8")
    except OSError:
        pass
    return val


def _open_file_cross_platform(path: Path) -> bool:
    """Open an image file with the OS default viewer if a desktop GUI is available."""
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            if shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------- linking

def link(
    device_name: str,
    *,
    data_dir: Path | None = None,
    signal_cli_dir: Path | None = None,
    open_url: bool = False,
    show_uri: bool = False,
) -> None:
    import segno

    cfg_dir = ensure_private_dir(get_data_dir(data_dir))
    proc = signal_cli(
        "link",
        "-n",
        device_name,
        data_dir=cfg_dir,
        signal_cli_dir=signal_cli_dir,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    uri = proc.stdout.readline().strip()
    if not uri.startswith("sgnl://"):
        sys.exit(f"Unexpected output from signal-cli: {uri!r}")

    qr_obj = segno.make(uri, error="m")

    # Always show a compact QR code in the terminal (works on Linux, macOS, Windows, SSH, Docker, Termux)
    print("\nScan this QR code in Signal > Settings > Linked devices > Link new device:\n")
    try:
        qr_obj.terminal(compact=True)
    except Exception:
        pass

    # Save temporary QR inside private data_dir (never inside the git repo!)
    qr_path = cfg_dir / f"link-qr-{int(time.time())}.png"
    opened_png = False
    try:
        qr_obj.save(qr_path, scale=10, border=4)
        opened_png = _open_file_cross_platform(qr_path)
    except Exception:
        pass

    if opened_png:
        print(f"\nOpened QR image: {qr_path.name}")

    # On Android (Termux) or if --open-url is passed, try opening the sgnl:// deep link directly
    if open_url or is_termux():
        if shutil.which("termux-open-url"):
            try:
                subprocess.run(["termux-open-url", uri], check=False, timeout=5)
                print("Opened Signal linking URI via termux-open-url.")
            except OSError:
                pass
        elif shutil.which("am"):
            try:
                subprocess.run(
                    ["am", "start", "-a", "android.intent.action.VIEW", "-d", uri],
                    check=False,
                    timeout=5,
                )
            except OSError:
                pass

    if show_uri:
        print(f"\nLinking URI (keep private, expires shortly):\n{uri}\n")

    print("Waiting for Signal to complete linking...")
    proc.wait()
    try:
        qr_path.unlink(missing_ok=True)  # the code grants account access; don't leave it around
    except PermissionError:
        print(f"Delete {qr_path} once you've closed it.")
    if proc.returncode != 0:
        sys.exit(
            f"Linking failed (exit {proc.returncode}). The code may have expired; run link again."
        )
    print("Linked successfully.")


def own_account_info(
    *,
    account: str | None = None,
    data_dir: Path | None = None,
    signal_cli_dir: Path | None = None,
) -> tuple[str, str]:
    """Return `(account_number, canonical_actor_id)` for the linked account."""
    cfg_dir = get_data_dir(data_dir)
    proc = subprocess.run(
        signal_cli_cmd("-o", "json", "listAccounts", data_dir=cfg_dir, signal_cli_dir=signal_cli_dir),
        capture_output=True,
        text=True,
    )
    accounts = json.loads(proc.stdout or "[]")
    if not accounts:
        sys.exit("No linked account. Run: signal-transcriber link (or python signal_bot.py link)")
    chosen = accounts[0]
    if account:
        for acc in accounts:
            if acc.get("number") == account or acc.get("uuid") == account:
                chosen = acc
                break
    number = chosen.get("number") or chosen.get("uuid") or ""
    actor_id = canonical_actor(
        chosen.get("uuid") or chosen.get("aci"),
        chosen.get("number"),
    )
    return number, actor_id


# ---------------------------------------------------------------- transcriber

def _isolated_popen_kwargs() -> dict[str, Any]:
    """Keep child processes out of our console Ctrl+C group on Windows so Python
    coordinates clean shutdown (closing stdin before terminating) without deadlocking."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


def _terminate_process(proc: subprocess.Popen, *, wait_timeout: float = 5.0) -> None:
    """Ask a subprocess to exit via stdin EOF, then terminate/kill if it lingers."""
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except OSError:
        pass
    try:
        try:
            proc.wait(timeout=wait_timeout)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
        except OSError:
            return
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
    finally:
        for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            try:
                if stream and not stream.closed:
                    stream.close()
            except OSError:
                pass


class Transcriber:
    """Runs Whisper in a helper process that is started on demand and stopped
    after `idle` seconds without work, so GPU/RAM is completely free between uses."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.idle = args.idle_unload
        self.proc: subprocess.Popen | None = None
        self.last_used = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        cmd = [
            sys.executable,
            "-m",
            "signal_transcriber.transcribe",
            "--serve",
            "--model",
            self.args.model,
            "--device",
            self.args.device,
            "--backend",
            getattr(self.args, "backend", "auto"),
        ]
        if getattr(self.args, "local_only", False):
            cmd.append("--local-only")
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            **_isolated_popen_kwargs(),
        )
        assert proc.stdout is not None
        for line in proc.stdout:  # pass through "Loaded Whisper ..." etc.
            if line.strip() == "READY":
                with self._lock:
                    self.proc = proc
                    self.last_used = time.time()
                return
            print(line.rstrip())
        _terminate_process(proc, wait_timeout=2.0)
        with self._lock:
            self.proc = None
        raise RuntimeError("Whisper helper failed to start")

    def transcribe(self, path: str | Path, language: str | None) -> tuple[str, str]:
        if not self.proc or self.proc.poll() is not None:
            self.start()
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps({"path": str(path), "language": language}) + "\n")
        self.proc.stdin.flush()
        raw = self.proc.stdout.readline()
        if not raw:
            self.stop()
            raise RuntimeError("Whisper helper exited unexpectedly")
        reply = json.loads(raw)
        self.last_used = time.time()
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["text"], reply["lang"]

    def stop(self) -> bool:
        """Stop the helper process if running. Returns True if a live process was unloaded."""
        with self._lock:
            proc = self.proc
            self.proc = None
        if proc is None:
            return False
        was_running = proc.poll() is None
        _terminate_process(proc, wait_timeout=5.0)
        return was_running

    def maybe_stop(self) -> None:
        with self._lock:
            proc = self.proc
            last_used = self.last_used
        if proc is None:
            return
        if proc.poll() is not None:
            with self._lock:
                if self.proc is proc:
                    self.proc = None
            return
        if self.idle >= 0 and time.time() - last_used > self.idle:
            if self.stop():
                print("Unloaded Whisper (idle); memory freed.")


# ---------------------------------------------------------------- bot

class Bot:
    def __init__(
        self,
        account: str,
        actor_id: str,
        transcriber: Any,
        args: argparse.Namespace,
        *,
        data_dir: Path | None = None,
        signal_cli_dir: Path | None = None,
        start_process: bool = True,
        clock=time.monotonic,
        wall_clock=time.time,
    ) -> None:
        self.account = account
        self.actor_id = actor_id
        self.transcriber = transcriber
        self.args = args
        self.data_dir = ensure_private_dir(get_data_dir(data_dir or getattr(args, "data_dir", None)))
        self.signal_cli_dir = signal_cli_dir or get_signal_cli_dir(getattr(args, "signal_cli_dir", None))
        self.index_file = self.data_dir / "voice_index.json"
        self.clock = clock
        self.wall_clock = wall_clock
        self.started_at = self.clock()

        self.index: dict[str, dict[str, Any]] = (
            json.loads(self.index_file.read_text(encoding="utf-8"))
            if self.index_file.is_file()
            else {}
        )
        for hit in self.index.values():
            hit.pop("queued", None)  # clean up legacy field if present

        self.claim_emoji: str = "" if getattr(args, "no_claim_emoji", False) else getattr(args, "claim_emoji", DEFAULT_CLAIM_EMOJI)
        instance_id = _load_or_create_instance_id(self.data_dir)
        self.dedup = DedupCoordinator(
            my_actor_id=actor_id,
            instance_id=instance_id,
            index=self.index,
            use_claim_emoji=bool(self.claim_emoji),
            claim_settle_seconds=getattr(args, "claim_settle", 1.5),
            claim_timeout=getattr(args, "claim_timeout", 90.0),
            clock=clock,
        )

        self.jobs: queue.Queue[TriggerRequest] = queue.Queue()
        self.req_id = 0
        self.rpc_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self._timers: dict[str, threading.Timer] = {}
        self._stop_event = threading.Event()
        self.proc: subprocess.Popen | None = None
        if start_process:
            self.proc = signal_cli(
                "-a",
                account,
                "jsonRpc",
                data_dir=self.data_dir,
                signal_cli_dir=self.signal_cli_dir,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                **_isolated_popen_kwargs(),
            )

    # --- persistence
    def _save_index(self) -> None:
        tmp = self.index_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.index), encoding="utf-8")
        tmp.replace(self.index_file)

    # --- sending
    def call(self, method: str, **params: Any) -> None:
        if self._stop_event.is_set():
            return
        with self.rpc_lock:
            proc = self.proc
            if proc is None or proc.stdin is None or proc.stdin.closed:
                return
            self.req_id += 1
            msg = {"jsonrpc": "2.0", "id": self.req_id, "method": method, "params": params}
            try:
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    @staticmethod
    def chat_params(chat: tuple[str, str | None] | list[Any]) -> dict[str, Any]:
        kind, value = chat[0], chat[1]
        if kind == "group":
            return {"groupId": value}
        if kind == "self":
            return {"noteToSelf": True}
        return {"recipient": [value]}

    def undo_params(self, undo: tuple[str, str | None, int]) -> dict[str, Any]:
        kind, author, ts = undo
        if kind == "reaction":
            return {"emoji": self.args.emoji, "targetAuthor": author, "targetTimestamp": ts, "remove": True}
        return {"targetTimestamp": ts}

    def _send_undo(self, undo: tuple[str, str | None, int] | None, chat: tuple[str, str | None]) -> None:
        if not undo:
            return
        method = "sendReaction" if undo[0] == "reaction" else "remoteDelete"
        self.call(method, **self.undo_params(undo), **self.chat_params(chat))

    def _send_claim_reaction(
        self,
        author: str,
        ts: int,
        chat: tuple[str, str | None],
        *,
        remove: bool = False,
    ) -> None:
        if not self.claim_emoji:
            return
        params: dict[str, Any] = {
            "emoji": self.claim_emoji,
            "targetAuthor": author,
            "targetTimestamp": ts,
        }
        if remove:
            params["remove"] = True
        self.call("sendReaction", **params, **self.chat_params(chat))

    # --- timers (overridable in tests)
    def _cancel_timer_locked(self, key: str) -> None:
        old = self._timers.pop(key, None)
        if old is not None:
            old.cancel()

    def _schedule_timer_locked(self, key: str, delay: float, fn) -> None:
        self._cancel_timer_locked(key)
        t = threading.Timer(max(0.0, delay), fn)
        t.daemon = True
        self._timers[key] = t
        t.start()

    def _execute_dedup_action(
        self,
        key: str,
        action: DedupAction,
        chat: tuple[str, str | None],
        author: str,
        ts: int,
    ) -> None:
        if action.kind == "already_done":
            print(f"Already transcribed {ts}; skipping.")
            self._send_undo(action.undo, chat)
            return

        if action.kind == "observed_done":
            with self.state_lock:
                self._cancel_timer_locked(key)
                self._save_index()
            if action.remove_claim_reaction:
                self._send_claim_reaction(author, ts, chat, remove=True)
            if action.undo:
                self._send_undo(action.undo, chat)
            return

        if action.kind == "schedule_claim":
            gen = action.timer_gen
            with self.state_lock:
                self._schedule_timer_locked(
                    key,
                    action.delay,
                    lambda k=key, g=gen: self._on_claim_timer_fired(k, g),
                )
            return

        if action.kind == "schedule_failover":
            gen = action.timer_gen
            with self.state_lock:
                self._schedule_timer_locked(
                    key,
                    action.delay,
                    lambda k=key, g=gen: self._on_failover_timer_fired(k, g),
                )
            return

        if action.kind == "backoff":
            with self.state_lock:
                self._cancel_timer_locked(key)
            print(f"Another transcriber claimed {ts}; backing off.")
            return

        if action.kind == "yield_claim":
            with self.state_lock:
                if action.delay > 0:
                    gen = action.timer_gen
                    self._schedule_timer_locked(
                        key,
                        action.delay,
                        lambda k=key, g=gen: self._on_failover_timer_fired(k, g),
                    )
                else:
                    self._cancel_timer_locked(key)
            print(f"Yielding claim on {ts} to another transcriber (tie-break).")
            if action.remove_claim_reaction:
                self._send_claim_reaction(author, ts, chat, remove=True)
            return

        if action.kind == "start_transcription" and action.trigger is not None:
            if action.send_claim_reaction:
                self._send_claim_reaction(author, ts, chat, remove=False)
            self.jobs.put(action.trigger)

    def _on_claim_timer_fired(self, key: str, timer_gen: int) -> None:
        with self.state_lock:
            self._timers.pop(key, None)
            entry = self.index.get(key)
            if not entry:
                return
            action = self.dedup.on_claim_timer(key, timer_gen)
            chat = (entry["chat"][0], entry["chat"][1])
            author = entry["author"]
            ts = int(entry.get("ts") or key.rsplit(":", 1)[-1])
        self._execute_dedup_action(key, action, chat, author, ts)

    def _on_failover_timer_fired(self, key: str, timer_gen: int) -> None:
        with self.state_lock:
            self._timers.pop(key, None)
            entry = self.index.get(key)
            if not entry:
                return
            action = self.dedup.on_failover_timer(key, timer_gen)
            chat = (entry["chat"][0], entry["chat"][1])
            author = entry["author"]
            ts = int(entry.get("ts") or key.rsplit(":", 1)[-1])
        if action.kind == "schedule_claim":
            print(f"Previous transcriber timed out on {ts}; taking over.")
        self._execute_dedup_action(key, action, chat, author, ts)

    # --- remembering voice notes
    def remember(
        self,
        author: str,
        ts: int,
        attachment: dict[str, Any],
        chat: tuple[str, str | None],
        *,
        alt_author: str | None = None,
        message_text: str | None = None,
    ) -> str:
        key = f"{author}:{ts}"
        ctype = (attachment.get("contentType") or "").split(";", 1)[0].strip().lower()
        fname = (attachment.get("fileName") or attachment.get("filename") or "").strip()
        is_voice_note = bool(attachment.get("isVoiceNote"))
        caption = (message_text or "").strip()
        with self.state_lock:
            existing = self.index.get(key)
            entry: dict[str, Any] = {
                "id": attachment["id"],
                "chat": list(chat),
                "author": author,
                "ts": ts,
            }
            if alt_author and alt_author != author:
                entry["alt_author"] = alt_author
            if ctype:
                entry["content_type"] = ctype
            if fname:
                entry["filename"] = fname
            if is_voice_note:
                entry["is_voice_note"] = True
            if caption:
                entry["quote_message"] = caption
            if existing and existing.get("done"):
                entry["done"] = True
            self.index[key] = entry
            if len(self.index) > INDEX_LIMIT:
                for k in list(self.index)[: len(self.index) - INDEX_LIMIT]:
                    del self.index[k]
            self._save_index()
        return key

    def lookup(
        self,
        *author_candidates: str | None,
        ts: int,
        chat: tuple[str, str | None] | None = None,
    ) -> tuple[str, dict[str, Any]] | None:
        with self.state_lock:
            for a in author_candidates:
                if not a:
                    continue
                k = f"{a}:{ts}"
                if k in self.index:
                    return k, self.index[k]
                k_low = f"{a.lower()}:{ts}"
                for idx_key, hit in self.index.items():
                    if idx_key.lower() == k_low:
                        return idx_key, hit
                    if hit.get("alt_author") and f"{hit['alt_author']}:{ts}".lower() == k_low:
                        return idx_key, hit
            # Fallback: match by timestamp within the same chat (handles phone-number privacy)
            if chat is not None:
                chat_list = list(chat)
                for idx_key, hit in self.index.items():
                    hit_ts = hit.get("ts")
                    if hit_ts is None:
                        try:
                            hit_ts = int(idx_key.rsplit(":", 1)[-1])
                        except ValueError:
                            continue
                    if hit_ts == ts and hit.get("chat") == chat_list:
                        return idx_key, hit
        return None

    # --- incoming events
    @staticmethod
    def shape(value: Any, key: str | None = None) -> Any:
        """Structure of an event with all content removed: keys, booleans and
        attachment content types only. Safe to share for debugging."""
        if isinstance(value, dict):
            return {k: Bot.shape(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [Bot.shape(v, key) for v in value[:3]]
        if isinstance(value, bool) or value is None:
            return value
        if key == "contentType":
            return value
        return "<num>" if isinstance(value, (int, float)) else "<str>"

    def _is_backlog_event(self, event_ts_ms: int | None) -> bool:
        if self.clock() - self.started_at < 2.5:
            return True
        if event_ts_ms:
            age_s = self.wall_clock() - (event_ts_ms / 1000.0)
            if age_s > 5.0:
                return True
        return False

    def handle_envelope(self, env: dict[str, Any]) -> None:
        if getattr(self.args, "debug_shapes", False):
            with open(self.data_dir / "debug-shapes.log", "a", encoding="utf-8") as f:
                f.write(json.dumps(self.shape(env)) + "\n")

        source_uuid = env.get("sourceUuid")
        source_num = env.get("sourceNumber")
        source = source_uuid or source_num
        env_ts = env.get("timestamp")

        if "dataMessage" in env:  # message someone sent to a chat you're in
            dm = env["dataMessage"]
            group = (dm.get("groupInfo") or {}).get("groupId")
            chat: tuple[str, str | None] = ("group", group) if group else ("user", source)
            self._process_message(
                source=source,
                alt_source=source_num if source_uuid else None,
                dm=dm,
                chat=chat,
                mine=False,
                event_ts=dm.get("timestamp") or env_ts,
            )

        sent = (env.get("syncMessage") or {}).get("sentMessage")
        if sent:  # message you sent from another device (phone, desktop)
            if source_uuid:
                with self.state_lock:
                    self.actor_id = canonical_actor(source_uuid, source_num)
                    self.dedup.update_actor_id(self.actor_id)
            dm = sent.get("dataMessage") or sent
            group = (dm.get("groupInfo") or {}).get("groupId")
            dest = sent.get("destinationUuid") or sent.get("destinationNumber") or sent.get("destination")
            if group:
                chat = ("group", group)
            elif dest in (self.account, source_uuid) or not dest:
                chat = ("self", None)
            else:
                chat = ("user", dest)
            self._process_message(
                source=source,
                alt_source=source_num if source_uuid else None,
                dm=dm,
                chat=chat,
                mine=True,
                event_ts=dm.get("timestamp") or sent.get("timestamp") or env_ts,
            )

    def _process_message(
        self,
        *,
        source: str | None,
        alt_source: str | None,
        dm: dict[str, Any],
        chat: tuple[str, str | None],
        mine: bool,
        event_ts: int | None,
    ) -> None:
        # 1. Check if this message IS a transcript posted by another participant/device
        self._check_existing_transcript(dm, chat)

        # 2. Check if this message is a claim reaction (⏳) from another transcriber
        self._check_claim_reaction(source, dm, chat)

        # 3. Record any voice attachments (and trigger if --auto is enabled)
        if source:
            self.note_voice(source, dm, chat, mine=mine, alt_author=alt_source, event_ts=event_ts)

        # 4. Check for explicit trigger (📝 reaction or /t quote-reply)
        self.check_trigger(dm, chat, mine=mine, event_ts=event_ts)

    def _check_existing_transcript(self, dm: dict[str, Any], chat: tuple[str, str | None]) -> None:
        q = dm.get("quote")
        if not q or not is_transcript_message(dm.get("message")):
            return
        ts = q.get("id")
        if not ts:
            return
        found = self.lookup(q.get("authorUuid"), q.get("authorNumber"), ts=ts, chat=chat)
        if not found:
            return
        key, hit = found
        with self.state_lock:
            action = self.dedup.on_transcript_observed(key)
            author = hit["author"]
        print(f"Saw existing transcript for {ts}; marking done.")
        self._execute_dedup_action(key, action, chat, author, ts)

    def _check_claim_reaction(
        self,
        source: str | None,
        dm: dict[str, Any],
        chat: tuple[str, str | None],
    ) -> None:
        if not self.claim_emoji:
            return
        r = dm.get("reaction")
        if not r or r.get("emoji") != self.claim_emoji:
            return
        ts = r.get("targetSentTimestamp")
        if not ts or not source:
            return
        found = self.lookup(
            r.get("targetAuthorUuid"),
            r.get("targetAuthorNumber"),
            ts=ts,
            chat=chat,
        )
        if not found:
            return
        key, hit = found
        with self.state_lock:
            action = self.dedup.on_remote_claim(
                key,
                ts=ts,
                claimer_id=canonical_actor(source),
                is_remove=bool(r.get("isRemove")),
            )
            author = hit["author"]
        self._execute_dedup_action(key, action, chat, author, ts)

    _EXT_MIME = {
        ".aac": "audio/aac",
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".webm": "audio/webm",
        ".flac": "audio/flac",
    }

    @staticmethod
    def _is_audio_attachment(att: dict[str, Any]) -> bool:
        if att.get("isVoiceNote"):
            return True
        ctype = (att.get("contentType") or "").lower()
        if ctype.startswith("audio/") or ctype == "application/ogg":
            return True
        if ctype and ctype != "application/octet-stream":
            return False
        fname = att.get("fileName") or att.get("filename") or ""
        return bool(fname) and Path(fname).suffix.lower() in tr.AUDIO_EXTS

    @classmethod
    def _infer_audio_content_type(
        cls,
        content_type: str | None,
        filename: str | None,
        path: Path | None,
    ) -> str:
        ctype = (content_type or "").split(";", 1)[0].strip().lower()
        if ctype and ":" not in ctype and (ctype.startswith("audio/") or ctype == "application/ogg"):
            return ctype
        for candidate in (filename, path.name if path else None):
            if candidate:
                ext = Path(candidate).suffix.lower()
                if ext in cls._EXT_MIME:
                    return cls._EXT_MIME[ext]
        if path and path.is_file():
            try:
                hdr = path.read_bytes()[:12]
                if hdr.startswith((b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"ID3")):
                    return "audio/mpeg"
                if hdr.startswith((b"\xff\xf1", b"\xff\xf9")):
                    return "audio/aac"
                if hdr.startswith(b"OggS"):
                    return "audio/ogg"
                if len(hdr) >= 12 and hdr[4:8] == b"ftyp":
                    return "audio/mp4"
                if hdr.startswith(b"RIFF"):
                    return "audio/wav"
                if hdr.startswith(b"fLaC"):
                    return "audio/flac"
            except OSError:
                pass
        return "audio/aac"

    @classmethod
    def _build_quote_attachment(cls, job: TriggerRequest, path: Path | None) -> str:
        """Format a signal-cli `quoteAttachment` spec (`contentType[:filename]`)."""
        ctype = cls._infer_audio_content_type(job.content_type, job.filename, path)
        if not job.is_voice_note and job.filename:
            safe_name = job.filename.replace(":", "_").replace("\r", "").replace("\n", "").strip()
            if safe_name:
                return f"{ctype}:{safe_name}"
        return ctype

    def note_voice(
        self,
        author: str,
        dm: dict[str, Any],
        chat: tuple[str, str | None],
        *,
        mine: bool = False,
        alt_author: str | None = None,
        event_ts: int | None = None,
    ) -> None:
        caption = (dm.get("message") or "").strip() or None
        for att in dm.get("attachments") or []:
            if self._is_audio_attachment(att):
                ts = dm["timestamp"]
                key = self.remember(
                    author,
                    ts,
                    att,
                    chat,
                    alt_author=alt_author,
                    message_text=caption,
                )
                is_voice_note = bool(att.get("isVoiceNote"))
                kind = "voice" if is_voice_note else "audio"
                print(f"Saw {kind} message {key}")
                if self.args.auto:
                    print(f"Auto-transcribing {key} (--all-audio)")
                    self._request_transcription(
                        key=key,
                        author=author,
                        ts=ts,
                        att_id=att["id"],
                        chat=chat,
                        undo=None,
                        mine=mine,
                        event_ts=event_ts,
                        content_type=(att.get("contentType") or "").split(";", 1)[0].strip().lower() or None,
                        filename=(att.get("fileName") or att.get("filename") or "").strip() or None,
                        is_voice_note=is_voice_note,
                        quote_message=caption,
                    )

    def check_trigger(
        self,
        dm: dict[str, Any],
        chat: tuple[str, str | None],
        *,
        mine: bool,
        event_ts: int | None = None,
    ) -> None:
        """Reactions work for anyone in the chat; '/t' replies only for you
        (the bot can't delete other people's messages afterwards)."""
        r = dm.get("reaction")
        if r and not r.get("isRemove") and r.get("emoji") == self.args.emoji:
            ts = r["targetSentTimestamp"]
            found = self.lookup(
                r.get("targetAuthorUuid"),
                r.get("targetAuthorNumber"),
                ts=ts,
                chat=chat,
            )
            if not found:
                print(
                    f"Trigger on {ts}, but that isn't a voice message I've seen "
                    "(only ones received since linking can be transcribed)."
                )
                return
            key, hit = found
            print(f"Trigger ({self.args.emoji} reaction) on {key}")
            undo = (
                ("reaction", r.get("targetAuthorUuid") or r.get("targetAuthorNumber") or hit["author"], ts)
                if mine
                else None
            )
            self._request_transcription(
                key=key,
                author=hit["author"],
                ts=ts,
                att_id=hit["id"],
                chat=chat,
                undo=undo,
                mine=mine,
                event_ts=event_ts,
                content_type=hit.get("content_type"),
                filename=hit.get("filename"),
                is_voice_note=bool(hit.get("is_voice_note")),
                quote_message=hit.get("quote_message"),
            )
            return

        q = dm.get("quote")
        if mine and q and (dm.get("message") or "").strip().lower() in TEXT_TRIGGERS:
            ts = q["id"]
            found = self.lookup(q.get("authorUuid"), q.get("authorNumber"), ts=ts, chat=chat)
            if not found:
                print(
                    f"Trigger on {ts}, but that isn't a voice message I've seen "
                    "(only ones received since linking can be transcribed)."
                )
                return
            key, hit = found
            print(f"Trigger (/t reply) on {key}")
            undo = ("message", None, dm["timestamp"])
            self._request_transcription(
                key=key,
                author=hit["author"],
                ts=ts,
                att_id=hit["id"],
                chat=chat,
                undo=undo,
                mine=True,
                event_ts=event_ts,
                content_type=hit.get("content_type"),
                filename=hit.get("filename"),
                is_voice_note=bool(hit.get("is_voice_note")),
                quote_message=hit.get("quote_message"),
            )

    def _request_transcription(
        self,
        *,
        key: str,
        author: str,
        ts: int,
        att_id: str,
        chat: tuple[str, str | None],
        undo: tuple[str, str | None, int] | None,
        mine: bool,
        event_ts: int | None,
        content_type: str | None = None,
        filename: str | None = None,
        is_voice_note: bool = False,
        quote_message: str | None = None,
    ) -> None:
        req = TriggerRequest(
            key=key,
            author=author,
            ts=ts,
            att_id=att_id,
            chat=chat,
            undo=undo,
            mine=mine,
            content_type=content_type,
            filename=filename,
            is_voice_note=is_voice_note,
            quote_message=quote_message,
        )
        is_backlog = self._is_backlog_event(event_ts)
        with self.state_lock:
            action = self.dedup.on_trigger(req, is_backlog=is_backlog)
        self._execute_dedup_action(key, action, chat, author, ts)

    # --- work
    def find_attachment(self, att_id: str) -> Path | None:
        attachments_dir = self.data_dir / "attachments"
        for _ in range(60):  # the download may still be finishing
            for p in attachments_dir.glob(f"{att_id}*"):
                return p
            time.sleep(0.5)
        return None

    def process_job(self, job: TriggerRequest) -> bool:
        """Transcribe a claimed job and publish if we still hold the claim."""
        published = False
        try:
            with self.state_lock:
                can_run = self.dedup.can_publish(job.key)
            if not can_run:
                print(f"Skipping {job.ts}; another transcriber already handled it.")
                return False

            path = self.find_attachment(job.att_id)
            if not path:
                print(f"Attachment {job.att_id} not found on disk.")
                return False

            start = self.clock()
            text, lang = self.transcriber.transcribe(path, self.args.language)
            print(f"[{lang}, {self.clock() - start:.1f}s] {text}")

            # Wait for any remaining claim-settle time (usually 0s since Whisper took longer)
            with self.state_lock:
                settle = self.dedup.time_until_publish_ready(job.key)
            if settle > 0:
                time.sleep(settle)

            with self.state_lock:
                if not self.dedup.can_publish(job.key):
                    aborted = True
                    had_claim = False
                else:
                    aborted = False
                    # Mark done atomically before releasing the lock
                    had_claim = self.dedup.on_finish_local(job.key, published=True)
                    self._save_index()
                    published = True
            if aborted:
                print(f"Aborting send for {job.ts}; another transcriber won/finished first.")
                return False

            where = self.chat_params(job.chat)
            send_params: dict[str, Any] = {
                "message": PREFIX + (text or "(no speech detected)"),
                "quoteTimestamp": job.ts,
                "quoteAuthor": job.author,
                "quoteAttachment": [self._build_quote_attachment(job, path)],
                **where,
            }
            if job.quote_message:
                send_params["quoteMessage"] = job.quote_message
            self.call("send", **send_params)
            if had_claim:
                self._send_claim_reaction(job.author, job.ts, job.chat, remove=True)
            if job.undo:
                self._send_undo(job.undo, job.chat)
            return True
        except Exception as e:
            print(f"Failed on {job.key}: {e}")
            return False
        finally:
            if not published:
                with self.state_lock:
                    had_claim = self.dedup.on_finish_local(job.key, published=False)
                if had_claim:
                    self._send_claim_reaction(job.author, job.ts, job.chat, remove=True)

    def worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self.jobs.get(timeout=1.0)
            except queue.Empty:
                self.transcriber.maybe_stop()
                continue
            if self._stop_event.is_set():
                break
            self.process_job(job)

    def shutdown(self) -> None:
        """Cleanly cancel timers and terminate signal-cli and Whisper helper processes."""
        self._stop_event.set()
        with self.state_lock:
            for timer in list(self._timers.values()):
                timer.cancel()
            self._timers.clear()
        if hasattr(self.transcriber, "stop"):
            self.transcriber.stop()
        with self.rpc_lock:
            proc = self.proc
            self.proc = None
        if proc is not None:
            _terminate_process(proc, wait_timeout=5.0)

    def run(self) -> bool:
        assert self.proc is not None and self.proc.stdout is not None
        threading.Thread(target=self.worker, daemon=True).start()

        lines: queue.Queue[str | None] = queue.Queue()

        def _read_stdout(stream) -> None:
            try:
                for raw_line in stream:
                    lines.put(raw_line)
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        threading.Thread(target=_read_stdout, args=(self.proc.stdout,), daemon=True).start()

        claim_note = f" (claim reaction: {self.claim_emoji})" if self.claim_emoji else " (passive dedup only)"
        if self.args.auto:
            mode_note = (
                f"Auto-transcribing ALL incoming audio messages "
                f"(you can also react {self.args.emoji} or quote-reply '/t')."
            )
        else:
            mode_note = f"React {self.args.emoji} to a voice message or quote-reply '/t' to transcribe it."
        print(f"Listening as {self.account}{claim_note}. {mode_note} Ctrl+C to stop.")

        clean_exit = True
        with disable_windows_quick_edit():
            try:
                while not self._stop_event.is_set():
                    try:
                        line = lines.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    if line is None:
                        if not self._stop_event.is_set():
                            print("signal-cli exited.")
                            clean_exit = False
                        break
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("method") == "receive":
                        params = msg["params"]
                        env = params.get("envelope") or (params.get("result") or {}).get("envelope")
                        if env:
                            self.handle_envelope(env)
                    elif "error" in msg:
                        print("signal-cli error:", msg["error"].get("message"))
            except KeyboardInterrupt:
                print("\nShutting down...")
            finally:
                self.shutdown()
        return clean_exit


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Transcribe Signal voice messages in the chat.")
    ap.add_argument("command", nargs="?", default="run", choices=["run", "link"])
    ap.add_argument("--device-name", default="Voice transcriber", help="name shown in Linked devices")
    ap.add_argument("--open-url", action="store_true", help="open sgnl:// linking URI on mobile (Termux)")
    ap.add_argument("--show-uri", action="store_true", help="print raw sgnl:// linking URI to terminal")
    ap.add_argument("--account", default=None, help="Signal account number/UUID (if multiple are linked)")
    ap.add_argument("--data-dir", default=None, help="directory for Signal keys, attachments, and index")
    ap.add_argument("--signal-cli-dir", default=None, help="directory containing signal-cli/lib")
    ap.add_argument("--emoji", default="📝", help="reaction that triggers a transcript (default 📝)")
    ap.add_argument(
        "--claim-emoji",
        default=DEFAULT_CLAIM_EMOJI,
        help=f"temporary reaction used to coordinate across multiple bots (default {DEFAULT_CLAIM_EMOJI})",
    )
    ap.add_argument(
        "--no-claim-emoji",
        action="store_true",
        help="disable temporary claim reaction (rely on staggered delay + passive transcript detection only)",
    )
    ap.add_argument(
        "--claim-settle",
        type=float,
        default=1.5,
        metavar="SECONDS",
        help="minimum settle time after claiming before sending transcript (default 1.5)",
    )
    ap.add_argument(
        "--claim-timeout",
        type=float,
        default=90.0,
        metavar="SECONDS",
        help="seconds before taking over if another bot's claim stalls (default 90)",
    )
    ap.add_argument(
        "--all-audio",
        "--auto",
        dest="auto",
        action="store_true",
        default=os.environ.get("SIGNAL_TRANSCRIBER_ALL_AUDIO", "").strip().lower() in ("1", "true", "yes"),
        help="automatically transcribe every incoming voice/audio message without waiting for a reaction or /t",
    )
    ap.add_argument("--model", default=tr.DEFAULT_MODEL, help="Whisper model name or 'auto' (default: auto)")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument(
        "--backend",
        default="auto",
        choices=["auto", "faster-whisper", "whisper-cpp"],
        help="local open-source transcription backend (default: auto)",
    )
    ap.add_argument("--language", default=None)
    ap.add_argument(
        "--offline",
        "--local-only",
        dest="local_only",
        action="store_true",
        help="never download weights from Hugging Face (cached weights are already loaded offline by default)",
    )
    ap.add_argument(
        "--idle-unload",
        type=int,
        default=300,
        metavar="SECONDS",
        help="free GPU/RAM after this many idle seconds (default 300; -1 keeps it loaded)",
    )
    ap.add_argument(
        "--debug-shapes",
        action="store_true",
        help="log the structure (no content) of each event to debug-shapes.log in data-dir",
    )
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")

    if args.command == "link":
        link(
            args.device_name,
            data_dir=args.data_dir,
            signal_cli_dir=args.signal_cli_dir,
            open_url=args.open_url,
            show_uri=args.show_uri,
        )
        return

    backend_err = tr.check_backend_available(args.backend, args.model)
    if backend_err:
        sys.exit(backend_err)

    account, actor_id = own_account_info(
        account=args.account,
        data_dir=args.data_dir,
        signal_cli_dir=args.signal_cli_dir,
    )
    bot = Bot(account, actor_id, Transcriber(args), args)
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        def _handle_sigterm(_signum, _frame):
            print("\nShutting down...")
            bot._stop_event.set()
        signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        clean_exit = bot.run()
    except KeyboardInterrupt:
        bot.shutdown()
        clean_exit = True
    if not clean_exit:
        sys.exit(1)


if __name__ == "__main__":
    main()
