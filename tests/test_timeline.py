"""Offline unit tests for game_pilot.timeline (DSL + parallel JSON timeline)."""

from __future__ import annotations

import json
import unittest

from game_pilot.errors import PilotError
from game_pilot.timeline import compile_timeline, parse_dsl


class TestDslParser(unittest.TestCase):
    def test_valid_concurrent_down_up_and_chords(self) -> None:
        script = """
        # Run forward while jumping and looking
        down shift+w
        wait 0.2
        look 180 0 0.3
        tap space 60
        bdown left
        wait 0.1
        bup left
        up shift+w
        shot
        """
        steps = parse_dsl(script)
        ops = [s.op for s in steps]
        self.assertEqual(ops, ["down", "wait", "look", "tap", "bdown", "wait", "bup", "up", "shot"])

    def test_rejects_unclosed_hold_by_default_and_allows_opt_in(self) -> None:
        script = "down w\nwait 0.2\n"
        with self.assertRaises(PilotError) as ctx:
            parse_dsl(script)
        self.assertEqual(ctx.exception.code, "INVALID_DSL")
        self.assertIn("w", ctx.exception.details["dangling_keys"])

        steps = parse_dsl(script, auto_release_dangling=True)
        self.assertEqual(steps[-1].op, "up")
        self.assertEqual(steps[-1].args["keys"], ["w"])

    def test_rejects_unmatched_up_and_double_down(self) -> None:
        with self.assertRaises(PilotError):
            parse_dsl("up w")
        with self.assertRaises(PilotError):
            parse_dsl("down w\ndown w\nup w")
        with self.assertRaises(PilotError):
            parse_dsl("bup left")
        with self.assertRaises(PilotError):
            parse_dsl("bdown left\nbdown left\nbup left")

    def test_rejects_duration_exceeding_cap(self) -> None:
        with self.assertRaises(PilotError) as ctx:
            parse_dsl("wait 20.0", max_duration_ms=5000)
        self.assertEqual(ctx.exception.code, "INVALID_DSL")


class TestParallelTimeline(unittest.TestCase):
    def test_look_delta_conservation_and_overlap(self) -> None:
        spec = {
            "total_ms": 1200,
            "events": [
                {"t_ms": 0, "op": "down", "key": "w"},
                {"t_ms": 100, "op": "look", "dx": 555, "dy": -73, "duration_ms": 600, "rate_hz": 100},
                {"t_ms": 250, "op": "tap", "key": "space", "hold_ms": 80},
                {"t_ms": 1000, "op": "up", "key": "w"},
            ],
        }
        total_ms, batches = compile_timeline(json.dumps(spec))
        self.assertEqual(total_ms, 1200)
        sum_dx = sum(e.payload["dx"] for b in batches for e in b.edges if e.op == "look_delta")
        sum_dy = sum(e.payload["dy"] for b in batches for e in b.edges if e.op == "look_delta")
        self.assertEqual((sum_dx, sum_dy), (555, -73))
        # Ensure timeline timestamps are strictly increasing
        ts = [b.t_ms for b in batches]
        self.assertEqual(ts, sorted(set(ts)))

    def test_ups_ordered_before_downs_at_same_timestamp(self) -> None:
        events = [
            {"t_ms": 0, "op": "down", "key": "w"},
            {"t_ms": 200, "op": "down", "key": "w"},  # valid ONLY because up is also at 200
            {"t_ms": 200, "op": "up", "key": "w"},
            {"t_ms": 400, "op": "up", "key": "w"},
        ]
        _, batches = compile_timeline(events)
        b200 = [b for b in batches if b.t_ms == 200][0]
        self.assertEqual([e.op for e in b200.edges], ["key_up", "key_down"])

    def test_rejects_dangling_and_auto_release_opt_in(self) -> None:
        events = [{"t_ms": 0, "op": "down", "key": "w"}]
        with self.assertRaises(PilotError) as ctx:
            compile_timeline({"total_ms": 500, "events": events})
        self.assertEqual(ctx.exception.code, "INVALID_TIMELINE")

        total_ms, batches = compile_timeline(
            {"total_ms": 500, "events": events},
            auto_release_dangling=True,
        )
        self.assertEqual(total_ms, 500)
        self.assertEqual(batches[-1].t_ms, 500)
        self.assertEqual(batches[-1].edges[0].op, "key_up")

    def test_rejects_event_past_total_ms(self) -> None:
        with self.assertRaises(PilotError) as ctx:
            compile_timeline({"total_ms": 100, "events": [{"t_ms": 0, "op": "down", "key": "w"}, {"t_ms": 200, "op": "up", "key": "w"}]})
        self.assertEqual(ctx.exception.code, "INVALID_TIMELINE")


if __name__ == "__main__":
    unittest.main()
