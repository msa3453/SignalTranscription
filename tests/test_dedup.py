"""Unit tests for the decentralized multi-bot deduplication state machine."""

from __future__ import annotations

import unittest

from signal_transcriber.dedup import (
    TRANSCRIPT_PREFIX,
    DedupCoordinator,
    TriggerRequest,
    is_transcript_message,
    tie_rank,
)


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def make_trigger(key: str = "carol:1000", *, mine: bool = False, undo=None) -> TriggerRequest:
    author, ts_s = key.split(":")
    return TriggerRequest(
        key=key,
        author=author,
        ts=int(ts_s),
        att_id="att-1",
        chat=("group", "grp-1"),
        undo=undo,
        mine=mine,
    )


class TestDedupCoordinator(unittest.TestCase):
    def test_is_transcript_message(self) -> None:
        self.assertTrue(is_transcript_message(TRANSCRIPT_PREFIX + "hello world"))
        self.assertTrue(is_transcript_message("  🤖 Automatic transcript: test"))
        self.assertFalse(is_transcript_message("Hello, normal message"))
        self.assertFalse(is_transcript_message(""))
        self.assertFalse(is_transcript_message(None))

    def test_trigger_owner_gets_faster_delay_than_others(self) -> None:
        clock = FakeClock()
        idx = {"carol:1000": {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 1000}}
        coord = DedupCoordinator("alice-uuid", "inst-1", idx, clock=clock)

        d_mine = coord.compute_delay(1000, mine=True, is_backlog=False)
        d_other = coord.compute_delay(1000, mine=False, is_backlog=False)
        d_backlog = coord.compute_delay(1000, mine=True, is_backlog=True)

        self.assertLess(d_mine, 0.5)
        self.assertGreaterEqual(d_other, 1.5)
        self.assertGreater(d_other, d_mine)
        self.assertGreaterEqual(d_backlog, d_mine + 2.5)

    def test_remote_claim_causes_backoff_and_prevents_transcription(self) -> None:
        clock = FakeClock()
        key = "carol:1000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 1000}}
        bob = DedupCoordinator("bob-uuid", "inst-b", idx, clock=clock)

        act1 = bob.on_trigger(make_trigger(key, mine=False))
        self.assertEqual(act1.kind, "schedule_claim")
        old_gen = act1.timer_gen

        # Alice claims before Bob's timer fires
        act2 = bob.on_remote_claim(key, ts=1000, claimer_id="alice-uuid", is_remove=False)
        self.assertEqual(act2.kind, "schedule_failover")

        # Bob's stale claim timer fires -> must be ignored!
        act3 = bob.on_claim_timer(key, old_gen)
        self.assertEqual(act3.kind, "noop")
        self.assertFalse(bob.can_publish(key))

    def test_simultaneous_collision_deterministic_tie_break(self) -> None:
        clock = FakeClock()
        key = "carol:2000"
        idx_a = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 2000}}
        idx_b = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 2000}}

        alice = DedupCoordinator("alice-uuid", "inst-a", idx_a, clock=clock)
        bob = DedupCoordinator("bob-uuid", "inst-b", idx_b, clock=clock)

        # Both schedule and fire their claim timers before seeing each other's ⏳
        t_a = alice.on_trigger(make_trigger(key, mine=False))
        t_b = bob.on_trigger(make_trigger(key, mine=False))
        s_a = alice.on_claim_timer(key, t_a.timer_gen)
        s_b = bob.on_claim_timer(key, t_b.timer_gen)
        self.assertEqual(s_a.kind, "start_transcription")
        self.assertEqual(s_b.kind, "start_transcription")

        # Now both receive each other's ⏳ reaction
        r_a = alice.on_remote_claim(key, ts=2000, claimer_id="bob-uuid", is_remove=False)
        r_b = bob.on_remote_claim(key, ts=2000, claimer_id="alice-uuid", is_remove=False)

        # Exactly one must keep_claim and the other must yield_claim
        kinds = {r_a.kind, r_b.kind}
        self.assertEqual(kinds, {"keep_claim", "yield_claim"})

        if tie_rank("alice-uuid", 2000) < tie_rank("bob-uuid", 2000):
            self.assertTrue(alice.can_publish(key))
            self.assertFalse(bob.can_publish(key))
            self.assertTrue(r_b.remove_claim_reaction)
        else:
            self.assertTrue(bob.can_publish(key))
            self.assertFalse(alice.can_publish(key))
            self.assertTrue(r_a.remove_claim_reaction)

    def test_passive_transcript_observation_marks_done_and_aborts_local(self) -> None:
        clock = FakeClock()
        key = "carol:3000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 3000}}
        bob = DedupCoordinator("bob-uuid", "inst-b", idx, clock=clock)

        undo = ("reaction", "carol", 3000)
        act1 = bob.on_trigger(make_trigger(key, mine=True, undo=undo))
        act2 = bob.on_claim_timer(key, act1.timer_gen)
        self.assertEqual(act2.kind, "start_transcription")
        self.assertTrue(bob.can_publish(key))

        # Before Bob finishes transcribing, an older bot posts the transcript directly
        obs = bob.on_transcript_observed(key)
        self.assertEqual(obs.kind, "observed_done")
        self.assertTrue(obs.remove_claim_reaction)
        self.assertEqual(obs.undo, undo)
        self.assertFalse(bob.can_publish(key))
        self.assertTrue(idx[key]["done"])

        # Subsequent triggers are skipped immediately
        again = bob.on_trigger(make_trigger(key, mine=True, undo=undo))
        self.assertEqual(again.kind, "already_done")
        self.assertEqual(again.undo, undo)

    def test_failover_when_remote_removes_claim(self) -> None:
        clock = FakeClock()
        key = "carol:4000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 4000}}
        bob = DedupCoordinator("bob-uuid", "inst-b", idx, clock=clock)

        bob.on_trigger(make_trigger(key, mine=False))
        bob.on_remote_claim(key, ts=4000, claimer_id="alice-uuid", is_remove=False)

        # Alice errors out and removes her ⏳ reaction
        takeover = bob.on_remote_claim(key, ts=4000, claimer_id="alice-uuid", is_remove=True)
        self.assertEqual(takeover.kind, "schedule_claim")
        start = bob.on_claim_timer(key, takeover.timer_gen)
        self.assertEqual(start.kind, "start_transcription")
        self.assertTrue(bob.can_publish(key))

    def test_failover_when_remote_claim_times_out(self) -> None:
        clock = FakeClock()
        key = "carol:5000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 5000}}
        bob = DedupCoordinator("bob-uuid", "inst-b", idx, claim_timeout=60.0, clock=clock)

        bob.on_trigger(make_trigger(key, mine=False))
        fo = bob.on_remote_claim(key, ts=5000, claimer_id="alice-uuid", is_remove=False)
        self.assertEqual(fo.kind, "schedule_failover")

        # Too early: still waiting
        clock.advance(30.0)
        self.assertEqual(bob.on_failover_timer(key, fo.timer_gen).kind, "noop")

        # Timeout reached: Bob takes over!
        clock.advance(31.0)
        takeover = bob.on_failover_timer(key, fo.timer_gen)
        self.assertEqual(takeover.kind, "schedule_claim")

    def test_same_account_second_device_backs_off(self) -> None:
        clock = FakeClock()
        key = "carol:6000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 6000}}
        phone_bot = DedupCoordinator("user-uuid", "phone-inst", idx, clock=clock)

        act1 = phone_bot.on_trigger(make_trigger(key, mine=True))
        self.assertEqual(act1.kind, "schedule_claim")

        # Desktop bot (same account UUID!) claims first; phone receives syncMessage ⏳
        act2 = phone_bot.on_remote_claim(key, ts=6000, claimer_id="user-uuid", is_remove=False)
        self.assertEqual(act2.kind, "schedule_failover")
        self.assertEqual(phone_bot.on_claim_timer(key, act1.timer_gen).kind, "noop")

    def test_claim_settle_time(self) -> None:
        clock = FakeClock(10.0)
        key = "carol:7000"
        idx = {key: {"id": "att-1", "chat": ["group", "grp-1"], "author": "carol", "ts": 7000}}
        alice = DedupCoordinator("alice-uuid", "inst-a", idx, claim_settle_seconds=1.5, clock=clock)

        t = alice.on_trigger(make_trigger(key, mine=True))
        alice.on_claim_timer(key, t.timer_gen)
        self.assertAlmostEqual(alice.time_until_publish_ready(key), 1.5, places=3)

        clock.advance(1.0)
        self.assertAlmostEqual(alice.time_until_publish_ready(key), 0.5, places=3)

        clock.advance(0.6)
        self.assertEqual(alice.time_until_publish_ready(key), 0.0)


if __name__ == "__main__":
    unittest.main()
