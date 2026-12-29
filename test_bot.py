#!/usr/bin/env python3
"""Unit tests for the pure logic in bot.py and bind.py (stdlib unittest)."""

import gzip
import re
import unittest
from datetime import datetime, timezone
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


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestPredictedPrice(unittest.TestCase):
    def test_last_point_fresh(self):
        doc = {"points": [{"at": _iso(NOW - 300), "price": "49000.5"},
                          {"at": _iso(NOW - 30), "price": "49128.7"}],
               "source": "Kraken", "window": "1d"}
        self.assertEqual(bot.parse_predicted_price(doc, NOW),
                         (49128.7, 49128.7, 49128.7))

    def test_stale_point_rejected(self):
        doc = {"points": [{"at": _iso(NOW - 3600), "price": "49128.7"}]}
        self.assertIsNone(bot.parse_predicted_price(doc, NOW))

    def test_future_point_rejected(self):
        doc = {"points": [{"at": _iso(NOW + 3600), "price": "49128.7"}]}
        self.assertIsNone(bot.parse_predicted_price(doc, NOW))

    def test_empty_and_malformed(self):
        self.assertIsNone(bot.parse_predicted_price({"points": []}, NOW))
        self.assertIsNone(bot.parse_predicted_price({}, NOW))
        self.assertIsNone(bot.parse_predicted_price(None, NOW))
        self.assertIsNone(bot.parse_predicted_price(
            {"points": [{"at": "not-a-time", "price": "1"}]}, NOW))
        self.assertIsNone(bot.parse_predicted_price(
            {"points": [{"at": _iso(NOW), "price": "0"}]}, NOW))
        self.assertIsNone(bot.parse_predicted_price(
            {"points": [{"at": _iso(NOW)}]}, NOW))


class TestKrakenTicker(unittest.TestCase):
    def test_bid_ask_mid(self):
        doc = {"result": {"BTC/USD": {"a": ["49101.2", "1", "1.000"],
                                      "b": ["49100.6", "1", "1.000"]}},
               "error": []}
        bid, ask, mid = bot.parse_kraken_ticker(doc)
        self.assertEqual((bid, ask), (49100.6, 49101.2))
        self.assertAlmostEqual(mid, 49100.9)

    def test_crossed_and_malformed(self):
        crossed = {"result": {"BTC/USD": {"a": ["1"], "b": ["2"]}}}
        self.assertIsNone(bot.parse_kraken_ticker(crossed))
        self.assertIsNone(bot.parse_kraken_ticker({"result": {}}))
        self.assertIsNone(bot.parse_kraken_ticker(None))
        self.assertIsNone(bot.parse_kraken_ticker(
            {"result": {"BTC/USD": {"a": ["x"], "b": ["1"]}}}))


class TestProxyForUrl(unittest.TestCase):
    URL = "https://api.kraken.com/0/public/Ticker"

    def test_https_proxy_with_auth_split_out(self):
        env = {"HTTPS_PROXY": "http://user:p%40ss@proxy.example:3128"}
        clean, user, password = bot.proxy_for_url(self.URL, env)
        self.assertEqual(clean, "http://proxy.example:3128")
        self.assertEqual((user, password), ("user", "p@ss"))

    def test_lowercase_and_all_proxy_fallback(self):
        env = {"https_proxy": "http://proxy.example:8080"}
        self.assertEqual(bot.proxy_for_url(self.URL, env)[0],
                         "http://proxy.example:8080")
        env = {"ALL_PROXY": "proxy.example:1080"}
        self.assertEqual(bot.proxy_for_url(self.URL, env)[0],
                         "http://proxy.example:1080")

    def test_scheme_specific_wins_over_all(self):
        env = {"HTTPS_PROXY": "http://https.example:1",
               "ALL_PROXY": "http://all.example:2"}
        self.assertEqual(bot.proxy_for_url(self.URL, env)[0],
                         "http://https.example:1")

    def test_no_proxy_bypass(self):
        base = {"HTTPS_PROXY": "http://proxy.example:3128"}
        for no_proxy in ("api.kraken.com", "kraken.com", ".kraken.com",
                         "localhost,api.kraken.com", "*"):
            env = dict(base, NO_PROXY=no_proxy)
            self.assertIsNone(bot.proxy_for_url(self.URL, env), no_proxy)
        env = dict(base, NO_PROXY="example.com")
        self.assertIsNotNone(bot.proxy_for_url(self.URL, env))

    def test_no_env_no_proxy(self):
        self.assertIsNone(bot.proxy_for_url(self.URL, {}))
        # Unrelated *_proxy variables must not be treated as a proxy.
        self.assertIsNone(bot.proxy_for_url(
            self.URL, {"NODE_USE_ENV_PROXY": "1"}))


class TestDecodeBody(unittest.TestCase):
    def test_gzip_by_header_and_magic(self):
        raw = gzip.compress(b'{"ok": true}')
        self.assertEqual(bot.decode_body(raw, "gzip"), '{"ok": true}')
        self.assertEqual(bot.decode_body(raw, ""), '{"ok": true}')

    def test_plain(self):
        self.assertEqual(bot.decode_body(b'{"ok": true}', ""),
                         '{"ok": true}')


class TestNonce(unittest.TestCase):
    def test_shape_and_determinism(self):
        nonce = bind.bind_nonce("predicted-crypto-week-02", "acct-1", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.bind_nonce("predicted-crypto-week-02", "acct-1", "agt_x"))
        self.assertNotEqual(nonce, bind.bind_nonce("predicted-crypto-week-02", "acct-2", "agt_x"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
