#!/usr/bin/env python3
"""Unit tests for the pure logic in bot.py and bind.py (stdlib unittest)."""

import re
import unittest
from decimal import Decimal

import bind
import bot

NOW = bot.RACE_END - 5 * 24 * 3600  # mid-race
OLD = NOW - 10 * 3600


class TestEma(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(bot.ema_series([], 900))

    def test_flat_series(self):
        samples = [(NOW + i * 60, 50000.0) for i in range(30)]
        self.assertAlmostEqual(bot.ema_series(samples, 900), 50000.0)

    def test_rising_series_fast_above_slow(self):
        samples = [(NOW + i * 60, 50000.0 + i * 20) for i in range(120)]
        self.assertGreater(bot.ema_series(samples, bot.FAST_SPAN_SEC),
                           bot.ema_series(samples, bot.SLOW_SPAN_SEC))


class TestQuantize(unittest.TestCase):
    def test_floors_to_increment(self):
        self.assertEqual(bot.quantize_qty(0.123456789, "0.00000001"),
                         Decimal("0.12345678"))

    def test_coarse_increment(self):
        self.assertEqual(bot.quantize_qty(1.2345, "0.001"), Decimal("1.234"))

    def test_qty_text(self):
        self.assertEqual(bot.qty_text(Decimal("0.1200")), "0.12")


class TestTarget(unittest.TestCase):
    def test_uptrend_long(self):
        self.assertEqual(bot.decide_target(50100, 50000, NOW), bot.TARGET_LONG)

    def test_downtrend_flat(self):
        self.assertEqual(bot.decide_target(49900, 50000, NOW), 0.0)

    def test_neutral_half(self):
        self.assertEqual(bot.decide_target(50010, 50000, NOW), bot.TARGET_NEUTRAL)

    def test_risk_off_last_48h(self):
        self.assertEqual(bot.decide_target(51000, 50000, bot.RACE_END - 3600), 0.0)


class TestPlan(unittest.TestCase):
    def test_step_capped_at_6pct(self):
        side, notional, _ = bot.plan_order(100000, 0, 50000, 0.12, 5, NOW, OLD, OLD, 0, True)
        self.assertEqual(side, "buy")
        self.assertAlmostEqual(notional, 6000.0)

    def test_deadband_holds(self):
        self.assertIsNone(bot.plan_order(100000, 0.12, 50000, 0.06, 5, NOW, OLD, OLD, 0, True))

    def test_order_gap_holds(self):
        self.assertIsNone(bot.plan_order(100000, 0, 50000, 0.12, 5, NOW, NOW - 60, OLD, 0, True))

    def test_daily_cap_holds(self):
        self.assertIsNone(bot.plan_order(100000, 0, 50000, 0.12, 5, NOW, OLD, OLD, 6, True))

    def test_warmup_blocks_buy_not_sell(self):
        self.assertIsNone(bot.plan_order(100000, 0, 50000, 0.12, 5, NOW, OLD, OLD, 0, False))
        plan = bot.plan_order(100000, 0.24, 50000, 0.0, 5, NOW, OLD, OLD, 0, False)
        self.assertEqual(plan[0], "sell")

    def test_fills_floor_nudge_down(self):
        plan = bot.plan_order(100000, 0.12, 50000, 0.06, 0, NOW, OLD, OLD, 0, True)
        self.assertEqual(plan[0], "sell")
        self.assertAlmostEqual(plan[1], 1500.0)
        self.assertIn("fills-floor", plan[2])

    def test_fills_floor_nudge_up(self):
        plan = bot.plan_order(100000, 0.24, 50000, 0.12, 0, NOW, OLD, OLD, 0, True)
        self.assertEqual(plan[0], "buy")
        self.assertAlmostEqual(plan[1], 1500.0)
        self.assertIn("fills-floor", plan[2])

    def test_fills_floor_respects_gap(self):
        self.assertIsNone(bot.plan_order(100000, 0.12, 50000, 0.06, 0, NOW, OLD, NOW - 60, 0, True))

    def test_fills_floor_done_at_two(self):
        self.assertIsNone(bot.plan_order(100000, 0.12, 50000, 0.06, 2, NOW, OLD, OLD, 0, True))

    def test_final_hours_exit(self):
        plan = bot.plan_order(100000, 0.1, 50000, 0.0, 5,
                              bot.RACE_END - 3600, OLD, OLD, 0, True)
        self.assertEqual(plan[0], "sell")
        self.assertAlmostEqual(plan[1], 5000.0)


class TestNonce(unittest.TestCase):
    def test_shape_and_determinism(self):
        nonce = bind.bind_nonce("predicted-crypto-week-02", "acct-1", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.bind_nonce("predicted-crypto-week-02", "acct-1", "agt_x"))
        self.assertNotEqual(nonce, bind.bind_nonce("predicted-crypto-week-02", "acct-2", "agt_x"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
