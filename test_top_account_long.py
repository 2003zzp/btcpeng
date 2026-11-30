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
        period = 300_000
        start = self.now // period * period
        if path == "/futures/data/topLongShortAccountRatio":
            self.assertEqual(params, {"symbol": "FIGHTUSDT", "period": "5m", "limit": 30})
            rows = [{"timestamp": start - (29-i) * period, "longShortRatio":
                     "4.07" if i == 5 else "2.1"} for i in range(30)]
            return list(reversed(rows))
        self.assertEqual(path, "/fapi/v1/klines")
        self.assertEqual(params, {"symbol": "FIGHTUSDT", "interval": "5m", "limit": 1})
        return [[start, "0.49", "0.51", "0.48", "0.5", "0", start + period - 1]]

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

    def test_middle_band_checks_only_five_minute_ratio_and_live_candle(self):
        self.enable()
        signals, request = self.evaluate(self.mid_band_market)
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0].side, signals[0].reject_reason), ("LONG", ""))
        detail = " ".join(signals[0].decision_steps)
        self.assertNotIn("15m", detail)
        self.assertIn("32.00%", detail)
        self.assertIn("5m", detail)
        self.assertEqual(request.call_count, 2)

    def mid_band_market(self, base, path, params, timeout):
        rows = self.market(base, path, params, timeout)
        if path.endswith("Ratio"):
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
        self.assertEqual(request.call_count, 1)

    def test_exact_bypass_threshold_requires_candles(self):
        self.enable()
        self.bot.update_settings({"top_account_long_bypass_kline_drop_pct": "32"})
        signals, request = self.evaluate(self.mid_band_market)
        self.assertEqual(signals[0].reject_reason, "")
        self.assertEqual(request.call_count, 2)

        self.bot.update_settings({"top_account_long_bypass_kline_drop_pct": "31.99"})
        self.assertEqual(self.bot.load_config()["top_account_long_bypass_kline_drop_pct"], 31.99)
        signals, request = self.evaluate(self.mid_band_market)
        self.assertIn("跳过", signals[0].analyzer_reason)
        self.assertEqual(request.call_count, 1)

    def test_ratio_rise_or_missing_history_does_not_fetch_candles(self):
        self.enable()

        def rising(base, path, params, timeout):
            rows = self.market(base, path, params, timeout)
            rows[0]["longShortRatio"] = "8"
            return rows

        def incomplete(*args, **kwargs):
            return self.market(*args, **kwargs)[:-1]

        for market, expected in ((rising, "拉取成功，但多空比降幅不足"),
                                 (incomplete, "只返回 29 条，需要 30 条")):
            with self.subTest(market=market.__name__):
                signals, request = self.evaluate(market)
                self.assertIn(expected, signals[0].reject_reason)
                self.assertEqual(request.call_count, 1)

    def test_ratio_request_failure_reports_specific_error(self):
        self.enable()
        for error, expected in (
            (TimeoutError(), "请求超时"),
            (server.urllib.error.HTTPError("", 429, "", {}, None), "HTTP 429"),
            (server.urllib.error.URLError("unreachable"), "网络连接异常"),
            (server.json.JSONDecodeError("invalid", "", 0), "返回的不是有效 JSON"),
        ):
            with self.subTest(error=type(error).__name__):
                signals, request = self.evaluate(error)
                self.assertIn(expected, signals[0].reject_reason)
                self.assertEqual(request.call_count, 1)

    def test_ratio_response_reports_bad_data(self):
        self.enable()
        for malformed, expected in (
            (None, "返回格式错误"),
            ([], "返回 0 条"),
            ("invalid ratio", "多空比字段无效"),
            ("invalid timestamp", "时间戳字段无效"),
            ("duplicate timestamp", "时间戳重复"),
            ("zero baseline", "没有正数基准"),
        ):
            with self.subTest(malformed=malformed):
                def market(*args, **kwargs):
                    rows = self.market(*args, **kwargs)
                    if not isinstance(malformed, str):
                        return malformed
                    if malformed == "invalid ratio":
                        rows[0].pop("longShortRatio")
                    elif malformed == "invalid timestamp":
                        rows[0]["timestamp"] = "unknown"
                    elif malformed == "duplicate timestamp":
                        rows[0]["timestamp"] = rows[1]["timestamp"]
                    else:
                        for row in rows[1:]:
                            row["longShortRatio"] = "0"
                    return rows

                signals, request = self.evaluate(market)
                self.assertIn(expected, signals[0].reject_reason)
                self.assertEqual(request.call_count, 1)

    def test_closed_green_bar_does_not_pass_live_condition(self):
        self.enable()

        def closed(base, path, params, timeout):
            rows = self.mid_band_market(base, path, params, timeout)
            if path.endswith("/klines"):
                rows[0][0] -= 300_000
                rows[0][6] -= 300_000
            return rows

        signals, _ = self.evaluate(closed)
        self.assertIn("实时K线", signals[0].reject_reason)

    def test_flat_or_falling_live_candle_fails_in_middle_band(self):
        self.enable()
        for latest in ("0.49", "0.48"):
            with self.subTest(latest=latest):
                def market(base, path, params, timeout):
                    rows = self.mid_band_market(base, path, params, timeout)
                    if path.endswith("/klines"):
                        rows[0][4] = latest
                    return rows

                signals, request = self.evaluate(market)
                self.assertIn("5m实时K线", signals[0].reject_reason)
                self.assertEqual(request.call_count, 2)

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
        self.assertIn("48.40%", signals[0].reject_reason)
        self.assertIn("49%", signals[0].reject_reason)
        self.assertEqual(signals[0].decision_summary, signals[0].reject_reason)
        self.assertEqual(request.call_count, 1)

        def exactly_thirty(base, path, params, timeout):
            rows = self.market(base, path, params, timeout)
            if path.endswith("Ratio"):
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
            for row in rows:
                row["timestamp"] -= 300_000
            return rows

        signals, request = self.evaluate(stale)
        self.assertIn("过期", signals[0].reject_reason)
        self.assertIn("已过去", signals[0].reject_reason)
        self.assertEqual(request.call_count, 1)

    def test_execution_settings_inherit_then_save_independently(self):
        self.bot.config_path.write_text(
            '{"margin_per_trade_usdt": 7, "leverage": 4, "take_profit_roi_pct": 15, "stop_loss_roi_pct": 9}',
            encoding="utf-8",
        )
        self.bot = server.PaperBot(self.bot.config_path, self.bot.state_path)
        fields = ("margin_per_trade_usdt", "leverage", "take_profit_roi_pct", "stop_loss_roi_pct")
        keys = [f"top_account_long_{field}" for field in fields]
        self.assertEqual([self.bot.config.get(key) for key in keys], [7, 4, 15, 9])
        self.bot.update_settings(dict(zip(keys, ["12.5", "25", "22.5", "10.5"])))
        config = self.bot.load_config()
        self.assertEqual([config[key] for key in keys], [12.5, 25, 22.5, 10.5])
        self.assertEqual([config[field] for field in fields], [7, 4, 15, 9])
        for key, invalid in ((keys[0], "nan"), (keys[1], "2.5"), (keys[2], "0"), (keys[3], "-1")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.bot.update_settings({key: invalid})

    def test_open_uses_own_sizing_and_roi_with_exchange_leverage(self):
        self.enable()
        signal = self.evaluate()[0][0]
        signal.price = 100
        self.bot.update_settings({"top_account_long_margin_per_trade_usdt": 12,
                                  "top_account_long_leverage": 25,
                                  "top_account_long_take_profit_roi_pct": 20,
                                  "top_account_long_stop_loss_roi_pct": 12})
        self.bot.get_available_balance = Mock(return_value=1000)
        self.bot.ensure_exchange_settings = Mock(return_value=4)
        self.bot.exposure_pct = Mock(return_value=0)
        submit = Mock(side_effect=[{"orderId": 1}, {"algoId": 2}, {"algoId": 3}])
        self.bot.signed_exchange_request_position_aware = submit
        info = {"filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                            {"filterType": "LOT_SIZE", "stepSize": "0.001"}]}
        record = self.bot.exchange_open_position(signal, info)
        self.bot.ensure_exchange_settings.assert_called_once_with(signal.symbol, 25, target_margin_type="ISOLATED")
        self.assertEqual((record["margin_usdt"], record["leverage"]), (12, 4))
        self.assertEqual((record["take_profit_roi_pct"], record["stop_loss_roi_pct"]), (20, 12))
        self.assertEqual([float(call.args[2]["triggerPrice"]) for call in submit.call_args_list[1:]], [97, 105])
        self.bot.update_settings({"top_account_long_stop_loss_roi_pct": 400})
        with self.assertRaisesRegex(RuntimeError, "ROI"):
            self.bot.exchange_open_position(signal, info)
        self.assertEqual(submit.call_count, 3)

    def test_existing_position_keeps_opening_roi(self):
        self.bot.state["positions"] = [
            {"symbol": "FIGHTUSDT", "side": "LONG", "entry_price": 100,
             "quantity": 1, "margin_usdt": 25, "signal_mode": "top_account_long",
             "take_profit_roi_pct": 20, "stop_loss_roi_pct": 12}
        ]
        self.bot.close_position = Mock()
        self.bot.update_settings({"top_account_long_take_profit_roi_pct": 80})
        self.bot.refresh_positions({"FIGHTUSDT": 105})
        self.bot.close_position.assert_called_once()
        self.assertEqual(self.bot.close_position.call_args.args[2], "止盈平仓")
