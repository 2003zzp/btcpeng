from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import paper_dashboard_server as server


class TopAccountLongTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.bot = server.PaperBot(root / "config.json", root / "state.json")
        self.bot.crypto_symbols = {"FIGHTUSDT"}
        self.ticker = {"symbol": "FIGHTUSDT", "lastPrice": "0.5",
                       "priceChangePercent": "10", "quoteVolume": "5000000"}
        self.now = 1_796_019_420_000

    def market(self, base, path, params, timeout):
        period = 300_000 if "5m" in params.values() else 900_000
        start = self.now // period * period
        if path == "/futures/data/topLongShortAccountRatio":
            self.assertEqual(params["limit"], 30)
            rows = [{"timestamp": start - (29-i) * period, "longShortRatio":
                     "4.07" if i == 5 and period == 900_000 else "2.1"} for i in range(30)]
            return list(reversed(rows))
        self.assertEqual(path, "/fapi/v1/klines")
        return [[start, "0.49", "0.51", "0.48", "0.5" if period == 300_000 else "0.48",
                 "0", start + period - 1]]

    def enable(self):
        self.bot.update_settings({"top_account_long_enabled": "true"})

    def evaluate(self, market=None):
        now = server.datetime.fromtimestamp(self.now / 1000, server.timezone.utc)
        with (
            patch.object(server, "http_get_json_once", side_effect=market or self.market) as request,
            patch.object(server, "utc_now", return_value=now),
        ):
            result = self.bot.build_top_account_long_signals([self.ticker], set())
        return result, request

    def test_distinct_periods_can_satisfy_the_two_conditions(self):
        self.enable()
        signals, request = self.evaluate(self.mid_band_market)
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0].side, signals[0].reject_reason), ("LONG", ""))
        detail = " ".join(signals[0].decision_steps)
        self.assertIn("15m", detail)
        self.assertIn("32.00%", detail)
        self.assertIn("5m", detail)
        self.assertEqual(request.call_count, 4)

    def mid_band_market(self, base, path, params, timeout):
        rows = self.market(base, path, params, timeout)
        if path.endswith("Ratio") and params["period"] == "15m":
            rows[0]["longShortRatio"] = "2.125"
            rows[24]["longShortRatio"] = "3.125"
        return rows

    def test_above_default_bypass_does_not_fetch_candles(self):
        self.enable()
        self.assertEqual(self.bot.config.get("top_account_long_bypass_kline_drop_pct"), 40)
        signals, request = self.evaluate()
        self.assertEqual(signals[0].reject_reason, "")
        self.assertIn("跳过", signals[0].analyzer_reason)
        self.assertNotIn("上涨", signals[0].trigger_reason)
        self.assertEqual(request.call_count, 2)

    def test_exact_bypass_threshold_requires_candles(self):
        self.enable()
        self.bot.update_settings({"top_account_long_bypass_kline_drop_pct": "32"})
        signals, request = self.evaluate(self.mid_band_market)
        self.assertEqual(signals[0].reject_reason, "")
        self.assertEqual(request.call_count, 4)

        self.bot.update_settings({"top_account_long_bypass_kline_drop_pct": "31.99"})
        self.assertEqual(self.bot.load_config()["top_account_long_bypass_kline_drop_pct"], 31.99)
        signals, request = self.evaluate(self.mid_band_market)
        self.assertIn("跳过", signals[0].analyzer_reason)
        self.assertEqual(request.call_count, 2)

    def test_absolute_rise_does_not_count_and_missing_history_does_not_pass(self):
        self.enable()

        def incomplete(base, path, params, timeout):
            rows = self.market(base, path, params, timeout)
            if path.endswith("Ratio") and params["period"] == "15m":
                return rows[:-1]
            if path.endswith("Ratio"):
                rows[0]["longShortRatio"] = "8"
            return rows

        signals, request = self.evaluate(incomplete)
        self.assertIn("多空比", signals[0].reject_reason)
        self.assertEqual(request.call_count, 2)

    def test_closed_green_bar_does_not_pass_live_condition(self):
        self.enable()

        def closed(base, path, params, timeout):
            rows = self.mid_band_market(base, path, params, timeout)
            if path.endswith("/klines"):
                duration = 300_000 if params["interval"] == "5m" else 900_000
                rows[0][0] -= duration
                rows[0][6] -= duration
            return rows

        signals, _ = self.evaluate(closed)
        self.assertIn("实时K线", signals[0].reject_reason)

    def test_disabled_or_filtered_symbols_do_not_fetch_data(self):
        self.assertEqual(self.evaluate()[1].call_count, 0)
        self.enable()
        for patch_data in ({"top_account_long_min_24h_pct": 11},
                           {"top_account_long_max_24h_pct": 9},
                           {"top_account_long_min_quote_volume_usdt": 6000000},
                           {"blocked_symbols": "FIGHTUSDT"}):
            with self.subTest(patch=patch_data):
                config = self.bot.config.copy()
                self.bot.update_settings(patch_data)
                self.assertEqual(self.evaluate()[1].call_count, 0)
                self.bot.config = config
        self.bot.crypto_symbols.clear()
        self.assertEqual(self.evaluate()[1].call_count, 0)

    def test_long_only_even_if_reverse_orders_enabled(self):
        self.enable()
        self.bot.config["reverse_orders_enabled"] = True
        signal = self.evaluate()[0][0]
        self.assertEqual(self.bot.execution_side(signal.side, signal.signal_mode), "LONG")
        self.assertTrue(self.bot.strategy_direction_reject_reason(signal.signal_mode, "SHORT"))

    def test_signals_from_two_pools_do_not_duplicate_orders_or_review_ids(self):
        self.enable()
        new_signal = self.evaluate()[0][0]
        existing_signal = replace(new_signal, signal_mode="strong_momentum",
                                  decision_steps=list(new_signal.decision_steps))
        self.assertNotEqual(self.bot.signal_review_payload(new_signal, 1, "")["id"],
                            self.bot.signal_review_payload(existing_signal, 1, "")["id"])
        info = {new_signal.symbol: {"underlyingType": "COIN", "contractType": "PERPETUAL"}}
        self.bot.get_exchange_symbols = Mock(return_value=info)
        self.bot.get_market_exchange_symbols = Mock(return_value=info)
        self.bot.exchange_open_position = Mock(return_value={"entry_order_id": 1, "margin_usdt": 3})
        self.bot.mark_signal_review_opened = Mock()
        self.bot.publish_square_open_position_async = Mock()
        self.assertEqual(self.bot.open_from_signals([existing_signal, new_signal]), 1)
        self.bot.exchange_open_position.assert_called_once()
        self.assertIn("已有持仓", new_signal.reject_reason)

    def test_ratio_threshold_is_percentage_and_strict(self):
        self.enable()
        self.assertEqual(self.bot.config["top_account_long_min_drop_pct"], 30)
        self.assertEqual(self.evaluate()[0][0].reject_reason, "")
        self.bot.update_settings({"top_account_long_min_drop_pct": "49"})
        signals, request = self.evaluate()
        self.assertIn("多空比降幅不足", signals[0].reject_reason)
        self.assertEqual(request.call_count, 2)

        def exactly_thirty(base, path, params, timeout):
            rows = self.market(base, path, params, timeout)
            if path.endswith("Ratio") and params["period"] == "15m":
                rows[24]["longShortRatio"] = "3"
            return rows

        self.bot.update_settings({"top_account_long_min_drop_pct": "30"})
        self.assertIn("多空比降幅不足", self.evaluate(exactly_thirty)[0][0].reject_reason)
        self.bot.update_settings({"top_account_long_min_drop_pct": "29.99"})
        self.assertEqual(self.evaluate(exactly_thirty)[0][0].reject_reason, "")

    def test_legacy_absolute_threshold_is_not_read_as_percentage(self):
        self.bot.config_path.write_text('{"top_account_long_min_drop": 1.5}', encoding="utf-8")
        config = self.bot.load_config()
        self.assertNotIn("top_account_long_min_drop", config)
        self.assertEqual(config["top_account_long_min_drop_pct"], 30)

    def test_stale_ratio_data_cannot_pass(self):
        self.enable()

        def stale(base, path, params, timeout):
            rows = self.market(base, path, params, timeout)
            period = 300_000 if params["period"] == "5m" else 900_000
            for row in rows:
                row["timestamp"] -= period
            return rows

        self.assertIn("过期", self.evaluate(stale)[0][0].analyzer_reason)
