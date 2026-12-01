"""End-to-end simulated multi-bot Signal chat tests.

Simulates 2 or 3 independent Bot instances sharing an in-memory Signal group
chat (with realistic RPC broadcast of send & sendReaction) and verifies that
every voice message is transcribed at most once across all race conditions.
"""

from __future__ import annotations

import argparse
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from signal_transcriber.bot import Bot, PREFIX
from signal_transcriber.dedup import DEFAULT_CLAIM_EMOJI


class FakeTranscriber:
    def __init__(self, text: str = "Hello from voice note", delay: float = 0.05, fail: bool = False) -> None:
        self.text = text
        self.delay = delay
        self.fail = fail
        self.calls: list[str] = []

    def transcribe(self, path: str | Path, language: str | None) -> tuple[str, str]:
        self.calls.append(str(path))
        if self.delay > 0:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("simulated whisper failure")
        return self.text, "en"

    def maybe_stop(self) -> None:
        pass


class SimulatedChatBus:
    """In-memory Signal group chat that routes bot RPC calls to all participants."""

    def __init__(self, group_id: str = "group-test") -> None:
        self.group_id = group_id
        self.bots: list[SimulatedBot] = []
        self.posted_transcripts: list[tuple[str, str]] = []
        self.sent_rpcs: list[tuple[str, dict[str, Any]]] = []
        self.active_claims: dict[tuple[str, int], set[str]] = {}
        self.lock = threading.Lock()
        self.next_ts = int(time.time() * 1000)

    def register(self, bot: SimulatedBot) -> None:
        self.bots.append(bot)

    def broadcast_envelope(self, sender_uuid: str, dm: dict[str, Any]) -> None:
        for bot in list(self.bots):
            if bot.actor_id == sender_uuid:
                env = {
                    "sourceUuid": sender_uuid,
                    "timestamp": dm.get("timestamp", int(time.time() * 1000)),
                    "syncMessage": {"sentMessage": dm},
                }
            else:
                env = {
                    "sourceUuid": sender_uuid,
                    "timestamp": dm.get("timestamp", int(time.time() * 1000)),
                    "dataMessage": dm,
                }
            bot.handle_envelope(env)

    def handle_rpc(self, sender_bot: SimulatedBot, method: str, params: dict[str, Any]) -> None:
        with self.lock:
            self.next_ts += 1
            ts = self.next_ts
        if method == "send":
            msg = params["message"]
            with self.lock:
                self.posted_transcripts.append((sender_bot.actor_id, msg))
                self.sent_rpcs.append((sender_bot.actor_id, dict(params)))
            dm = {
                "timestamp": ts,
                "message": msg,
                "groupInfo": {"groupId": self.group_id},
                "quote": {
                    "id": params["quoteTimestamp"],
                    "authorUuid": params["quoteAuthor"],
                },
            }
            self.broadcast_envelope(sender_bot.actor_id, dm)
        elif method == "sendReaction":
            emoji = params["emoji"]
            target_ts = params["targetTimestamp"]
            target_author = params["targetAuthor"]
            is_remove = bool(params.get("remove", False))
            if emoji == DEFAULT_CLAIM_EMOJI:
                with self.lock:
                    holders = self.active_claims.setdefault((target_author, target_ts), set())
                    if is_remove:
                        holders.discard(sender_bot.actor_id)
                    else:
                        holders.add(sender_bot.actor_id)
            dm = {
                "timestamp": ts,
                "groupInfo": {"groupId": self.group_id},
                "reaction": {
                    "emoji": emoji,
                    "targetAuthorUuid": target_author,
                    "targetSentTimestamp": target_ts,
                    "isRemove": is_remove,
                },
            }
            self.broadcast_envelope(sender_bot.actor_id, dm)


class SimulatedBot(Bot):
    def __init__(
        self,
        bus: SimulatedChatBus,
        actor_id: str,
        data_dir: Path,
        transcriber: FakeTranscriber,
        *,
        auto: bool = False,
        claim_emoji: str = DEFAULT_CLAIM_EMOJI,
        claim_settle: float = 0.15,
        claim_timeout: float = 2.0,
    ) -> None:
        self.bus = bus
        args = argparse.Namespace(
            emoji="📝",
            claim_emoji=claim_emoji,
            no_claim_emoji=not bool(claim_emoji),
            claim_settle=claim_settle,
            claim_timeout=claim_timeout,
            auto=auto,
            language="en",
            idle_unload=300,
            debug_shapes=False,
            data_dir=str(data_dir),
            signal_cli_dir=None,
        )
        super().__init__(
            account=actor_id,
            actor_id=actor_id,
            transcriber=transcriber,
            args=args,
            data_dir=data_dir,
            start_process=False,
        )
        # Fast timers for snappy tests (still preserving ordering & settle semantics)
        self.dedup.other_base_delay = 0.15
        self.dedup.jitter_window = 0.25
        self.dedup.mine_jitter_window = 0.03
        self.dedup.backlog_grace = 0.05
        # Pretend bot started >5s ago so live tests aren't treated as startup backlog
        self.started_at = self.clock() - 10.0

        # Ensure fake attachment file exists on disk
        att_dir = self.data_dir / "attachments"
        att_dir.mkdir(parents=True, exist_ok=True)
        (att_dir / "att-voice-1.aac").write_bytes(b"fake-audio")

        self._stop = threading.Event()
        self._rpc_queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()
        self._rpc_thread = threading.Thread(target=self._run_rpc, daemon=True)
        self._rpc_thread.start()
        self._worker_thread = threading.Thread(target=self._run_worker, daemon=True)
        self._worker_thread.start()
        bus.register(self)

    def _run_rpc(self) -> None:
        while True:
            item = self._rpc_queue.get()
            if item is None:
                return
            method, params = item
            self.bus.handle_rpc(self, method, params)

    def _run_worker(self) -> None:
        while not self._stop.is_set():
            try:
                job = self.jobs.get(timeout=0.05)
            except Exception:
                continue
            self.process_job(job)

    def stop(self) -> None:
        self._stop.set()
        with self.state_lock:
            for t in list(self._timers.values()):
                t.cancel()
            self._timers.clear()
        self._rpc_queue.put(None)
        self._worker_thread.join(timeout=2.0)
        self._rpc_thread.join(timeout=2.0)

    def call(self, method: str, **params: Any) -> None:
        # Deliver asynchronously in FIFO order per bot (like a real jsonRpc pipe)
        self._rpc_queue.put((method, params))


def wait_until(predicate, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestMultiBotIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bots: list[SimulatedBot] = []

    def tearDown(self) -> None:
        for b in self.bots:
            b.stop()
        self.tmp.cleanup()

    def _make_bot(self, bus: SimulatedChatBus, name: str, **kw) -> tuple[SimulatedBot, FakeTranscriber]:
        tr = FakeTranscriber(
            delay=kw.pop("delay", 0.05),
            fail=kw.pop("fail", False),
        )
        bot = SimulatedBot(bus, name, self.root / name, tr, **kw)
        self.bots.append(bot)
        return bot, tr

    def _send_voice(self, bus: SimulatedChatBus, author: str, ts: int) -> None:
        bus.broadcast_envelope(
            author,
            {
                "timestamp": ts,
                "groupInfo": {"groupId": bus.group_id},
                "attachments": [{"id": "att-voice-1", "isVoiceNote": True, "contentType": "audio/aac"}],
            },
        )

    def _send_trigger(self, bus: SimulatedChatBus, reactor: str, author: str, voice_ts: int) -> None:
        bus.broadcast_envelope(
            reactor,
            {
                "timestamp": int(time.time() * 1000),
                "groupInfo": {"groupId": bus.group_id},
                "reaction": {
                    "emoji": "📝",
                    "targetAuthorUuid": author,
                    "targetSentTimestamp": voice_ts,
                    "isRemove": False,
                },
            },
        )

    def test_two_bots_third_party_triggers_only_one_transcript(self) -> None:
        bus = SimulatedChatBus()
        _, tr_a = self._make_bot(bus, "alice-uuid")
        _, tr_b = self._make_bot(bus, "bob-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "carol-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.5)  # give the other bot plenty of time to mistakenly double-post

        self.assertEqual(len(bus.posted_transcripts), 1)
        self.assertEqual(len(tr_a.calls) + len(tr_b.calls), 1)
        self.assertEqual(bus.active_claims.get(("carol-uuid", voice_ts), set()), set())

    def test_owner_trigger_prioritizes_owners_bot_and_other_never_runs_whisper(self) -> None:
        bus = SimulatedChatBus()
        _, tr_a = self._make_bot(bus, "alice-uuid")
        _, tr_b = self._make_bot(bus, "bob-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        # Alice herself reacts 📝 -> Alice's bot should win immediately
        self._send_trigger(bus, "alice-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.5)

        self.assertEqual(len(bus.posted_transcripts), 1)
        self.assertEqual(bus.posted_transcripts[0][0], "alice-uuid")
        self.assertEqual(len(tr_a.calls), 1)
        self.assertEqual(len(tr_b.calls), 0)

    def test_two_bots_auto_mode_transcribes_only_once(self) -> None:
        bus = SimulatedChatBus()
        self._make_bot(bus, "alice-uuid", auto=True)
        self._make_bot(bus, "bob-uuid", auto=True)

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.5)

        self.assertEqual(len(bus.posted_transcripts), 1)

    def test_all_audio_is_off_by_default(self) -> None:
        import os
        from unittest import mock
        from signal_transcriber.bot import build_parser

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SIGNAL_TRANSCRIBER_ALL_AUDIO", None)
            parsed = build_parser().parse_args(["run"])
        self.assertFalse(parsed.auto)

        # Without --all-audio, receiving a voice or audio message must NOT auto-transcribe.
        bus = SimulatedChatBus()
        _, tr_a = self._make_bot(bus, "alice-uuid", auto=False)
        ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", ts)
        time.sleep(0.4)
        self.assertEqual(len(tr_a.calls), 0)
        self.assertEqual(len(bus.posted_transcripts), 0)

    def test_is_audio_attachment_ignores_video_mp4(self) -> None:
        self.assertTrue(Bot._is_audio_attachment({"isVoiceNote": True, "contentType": "audio/aac"}))
        self.assertTrue(Bot._is_audio_attachment({"isVoiceNote": False, "contentType": "audio/mpeg", "filename": "a.mp3"}))
        self.assertTrue(Bot._is_audio_attachment({"isVoiceNote": False, "contentType": "application/octet-stream", "filename": "clip.m4a"}))
        self.assertTrue(Bot._is_audio_attachment({"isVoiceNote": False, "contentType": "application/octet-stream", "fileName": "clip.mp3"}))
        self.assertFalse(Bot._is_audio_attachment({"isVoiceNote": False, "contentType": "video/mp4", "filename": "movie.mp4"}))
        self.assertFalse(Bot._is_audio_attachment({"isVoiceNote": False, "contentType": "image/jpeg", "filename": "pic.jpg"}))

    def test_reply_quotes_voice_note_and_audio_attachment_metadata(self) -> None:
        bus = SimulatedChatBus()
        bot, _ = self._make_bot(bus, "alice-uuid")

        # 1. Voice note reply includes quoteTimestamp, quoteAuthor, and quoteAttachment=['audio/aac']
        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "alice-uuid", "carol-uuid", voice_ts)
        self.assertTrue(wait_until(lambda: len(bus.sent_rpcs) >= 1))

        _, params = bus.sent_rpcs[0]
        self.assertEqual(params["quoteTimestamp"], voice_ts)
        self.assertEqual(params["quoteAuthor"], "carol-uuid")
        self.assertEqual(params["quoteAttachment"], ["audio/aac"])
        self.assertNotIn("quoteMessage", params)

        # 2. Non-voice audio attachment with camelCase fileName and caption includes both
        (bot.data_dir / "attachments" / "att-mp3-2").write_bytes(b"\xff\xfb\x98\xc4" + b"\x00" * 16)
        audio_ts = voice_ts + 5000
        bus.broadcast_envelope(
            "carol-uuid",
            {
                "timestamp": audio_ts,
                "message": "Meeting clip",
                "groupInfo": {"groupId": bus.group_id},
                "attachments": [
                    {
                        "id": "att-mp3-2",
                        "isVoiceNote": False,
                        "contentType": "application/octet-stream",
                        "fileName": "team:notes.mp3",
                    }
                ],
            },
        )
        self._send_trigger(bus, "alice-uuid", "carol-uuid", audio_ts)
        self.assertTrue(wait_until(lambda: len(bus.sent_rpcs) >= 2))

        _, params2 = bus.sent_rpcs[1]
        self.assertEqual(params2["quoteTimestamp"], audio_ts)
        self.assertEqual(params2["quoteAuthor"], "carol-uuid")
        self.assertEqual(params2["quoteAttachment"], ["audio/mpeg:team_notes.mp3"])
        self.assertEqual(params2["quoteMessage"], "Meeting clip")

        # 3. Magic-byte MIME inference fallback for extensionless MP3 without contentType
        mp3_path = bot.data_dir / "attachments" / "att-mp3-2"
        self.assertEqual(Bot._infer_audio_content_type(None, None, mp3_path), "audio/mpeg")

    def test_failed_transcriber_start_does_not_print_idle_unload(self) -> None:
        import io
        import subprocess
        from contextlib import redirect_stdout
        from unittest import mock
        from signal_transcriber.bot import Transcriber

        args = argparse.Namespace(model="auto", device="cpu", backend="auto", local_only=False, idle_unload=0)
        tr_inst = Transcriber(args)

        class _DeadProc:
            def __init__(self) -> None:
                self.stdin = io.StringIO()
                self.stdout = io.StringIO("")

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

            def terminate(self):
                pass

            def kill(self):
                pass

        with mock.patch.object(subprocess, "Popen", return_value=_DeadProc()):
            with self.assertRaises(RuntimeError):
                tr_inst.start()

        self.assertIsNone(tr_inst.proc)
        buf = io.StringIO()
        with redirect_stdout(buf):
            tr_inst.maybe_stop()
        self.assertEqual(buf.getvalue(), "")

    def test_bot_run_exits_cleanly_and_closes_subprocess_on_stop(self) -> None:
        import subprocess
        import sys
        from signal_transcriber.bot import Bot

        # Spawn a dummy child process that waits for stdin EOF (like `signal-cli jsonRpc`)
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        args = argparse.Namespace(
            emoji="📝",
            claim_emoji=DEFAULT_CLAIM_EMOJI,
            no_claim_emoji=False,
            claim_settle=0.1,
            claim_timeout=2.0,
            auto=False,
            language="en",
            idle_unload=300,
            debug_shapes=False,
            data_dir=str(self.root / "shutdown-test"),
            signal_cli_dir=None,
        )
        bot = Bot(
            account="alice",
            actor_id="alice-uuid",
            transcriber=FakeTranscriber(),
            args=args,
            data_dir=self.root / "shutdown-test",
            start_process=False,
        )
        bot.proc = child

        # Request shutdown shortly after run() starts
        threading.Timer(0.2, bot._stop_event.set).start()
        t0 = time.monotonic()
        clean = bot.run()
        elapsed = time.monotonic() - t0

        self.assertTrue(clean)
        self.assertIsNone(bot.proc)
        self.assertIsNotNone(child.poll())
        self.assertLess(elapsed, 3.0)

    def test_all_audio_flag_parses_and_handles_non_voicenote_audio(self) -> None:
        from signal_transcriber.bot import build_parser

        parsed = build_parser().parse_args(["run", "--all-audio"])
        self.assertTrue(parsed.auto)
        parsed_alias = build_parser().parse_args(["run", "--auto"])
        self.assertTrue(parsed_alias.auto)

        bus = SimulatedChatBus()
        self._make_bot(bus, "alice-uuid", auto=True)

        ts = int(time.time() * 1000)
        bus.broadcast_envelope(
            "carol-uuid",
            {
                "timestamp": ts,
                "groupInfo": {"groupId": bus.group_id},
                "attachments": [
                    {"id": "att-voice-1", "isVoiceNote": False, "contentType": "audio/mpeg", "filename": "clip.mp3"}
                ],
            },
        )
        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        self.assertEqual(len(bus.posted_transcripts), 1)

    def test_three_bots_in_group_transcribe_only_once(self) -> None:
        bus = SimulatedChatBus()
        self._make_bot(bus, "alice-uuid")
        self._make_bot(bus, "bob-uuid")
        self._make_bot(bus, "dave-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "carol-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.6)

        self.assertEqual(len(bus.posted_transcripts), 1)

    def test_forced_simultaneous_collision_still_posts_once(self) -> None:
        bus = SimulatedChatBus()
        bot_a, _ = self._make_bot(bus, "alice-uuid", claim_settle=0.25, delay=0.05)
        bot_b, _ = self._make_bot(bus, "bob-uuid", claim_settle=0.25, delay=0.05)
        # Force identical zero delay to guarantee a head-on claim collision!
        bot_a.dedup.other_base_delay = 0.0
        bot_a.dedup.jitter_window = 0.0
        bot_b.dedup.other_base_delay = 0.0
        bot_b.dedup.jitter_window = 0.0

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "carol-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.5)

        self.assertEqual(len(bus.posted_transcripts), 1)
        self.assertEqual(bus.active_claims.get(("carol-uuid", voice_ts), set()), set())

    def test_failover_when_first_bot_fails_to_transcribe(self) -> None:
        bus = SimulatedChatBus()
        # Alice reacts 📝 (gets priority), but her Whisper fails -> Bob must take over!
        self._make_bot(bus, "alice-uuid", fail=True)
        _, tr_b = self._make_bot(bus, "bob-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "alice-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1, timeout=4.0))
        time.sleep(0.4)

        self.assertEqual(len(bus.posted_transcripts), 1)
        self.assertEqual(bus.posted_transcripts[0][0], "bob-uuid")
        self.assertEqual(len(tr_b.calls), 1)

    def test_repeat_trigger_after_transcript_is_ignored_by_all_bots(self) -> None:
        bus = SimulatedChatBus()
        self._make_bot(bus, "alice-uuid")
        self._make_bot(bus, "bob-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "alice-uuid", "carol-uuid", voice_ts)

        self.assertTrue(wait_until(lambda: len(bus.posted_transcripts) >= 1))
        time.sleep(0.3)

        # Someone else reacts 📝 later
        self._send_trigger(bus, "dave-uuid", "carol-uuid", voice_ts)
        time.sleep(0.5)

        self.assertEqual(len(bus.posted_transcripts), 1)

    def test_interop_with_legacy_bot_without_claim_emoji(self) -> None:
        bus = SimulatedChatBus()
        # Bob runs new bot, while an older/legacy bot posts a transcript directly without ⏳
        self._make_bot(bus, "bob-uuid")

        voice_ts = int(time.time() * 1000)
        self._send_voice(bus, "carol-uuid", voice_ts)
        self._send_trigger(bus, "carol-uuid", "carol-uuid", voice_ts)

        # Immediately simulate legacy bot posting a transcript before Bob's timer fires
        bus.broadcast_envelope(
            "legacy-uuid",
            {
                "timestamp": int(time.time() * 1000),
                "message": PREFIX + "Legacy transcript",
                "groupInfo": {"groupId": bus.group_id},
                "quote": {"id": voice_ts, "authorUuid": "carol-uuid"},
            },
        )
        time.sleep(0.5)
        self.assertEqual(len(bus.posted_transcripts), 0)


if __name__ == "__main__":
    unittest.main()
