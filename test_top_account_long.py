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
        self.assertEqual(path, "/futures/data/topLongShortAccountRatio")
        self.assertEqual(params, {"symbol": "FIGHTUSDT", "period": "5m", "limit": 30})
        rows = [{"timestamp": start - (29-i) * period, "longShortRatio":
                 "0.407" if i == 5 else "0.21"} for i in range(30)]
        rows[-1].update(longAccount="0.1736", shortAccount="0.8264")
        return list(reversed(rows))

    def enable(self):
        self.bot.update_settings({"top_account_long_enabled": "true"})

    def evaluate(self, market=None, *, mode="top_account_long"):
        now = server.datetime.fromtimestamp(self.now / 1000, server.timezone.utc)
        with (
            patch.object(server, "http_get_json_once", side_effect=market or self.market) as request,
            patch.object(server, "utc_now", return_value=now),
            patch.object(self.bot, "fetch_top_account_funding_rate", return_value=(0.01, "")),
        ):
            result = self.bot.build_top_account_signals([self.ticker], set(), mode)
        return result, request

    def short_market(self, base, path, params, timeout):
        self.assertEqual(path, "/futures/data/topLongShortAccountRatio")
        self.assertEqual(params, {"symbol": "FIGHTUSDT", "period": "5m", "limit": 20})
        # Neither the most recent historical sample nor the highest ratio is the baseline.
        ratios = ["0", "1.00", *["1.50"] * 17, "1.21"]
        rows = [{"timestamp": self.now - (19 - i) * 300_000, "longShortRatio": ratio}
                for i, ratio in reversed(list(enumerate(ratios)))]
        rows[0].update(longAccount="0.5475", shortAccount="0.4525")
        return rows

    def test_latest_side_account_share_is_a_second_strict_gate(self):
        for mode, market, field, label, ratio in (
            ("top_account_long", self.market, "shortAccount", "空仓", "0.21"),
            ("top_account_short", self.short_market, "longAccount", "多仓", "1.21"),
        ):
            with self.subTest(mode=mode):
                self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_reverse_orders_enabled": True})

                def rows_with_share(*args, **kwargs):
                    rows = market(*args, **kwargs)
                    latest = rows[0]
                    latest["longShortRatio"] = ratio
                    latest.pop(field)
                    rows[-1][field] = "0.99"
                    if share is not None:
                        latest[field] = share
                    return list(reversed(rows))

                for share, expected in (("0.50", f"{label}账户占比"), ("0.49", f"{label}账户占比"),
                                        (None, field), ("NaN", field), ("1.01", field), ("0.5001", "")):
                    with self.subTest(share=share):
                        signals, request = self.evaluate(rows_with_share, mode=mode)
                        if expected:
                            self.assertIn(expected, signals[0].reject_reason)
                        else:
                            self.assertEqual(signals[0].reject_reason, "")
                            self.assertIn("50.01%", signals[0].analyzer_reason)
                        request.assert_called_once()

    def test_ratio_rejection_does_not_run_share_check(self):
        self.enable()
        self.bot.update_settings({"top_account_long_min_drop_pct": 99})

        def missing_share(*args, **kwargs):
            rows = self.market(*args, **kwargs)
            del rows[0]["shortAccount"]
            return rows

        signal = self.evaluate(missing_share)[0][0]
        self.assertIn("降幅不足", signal.reject_reason)
        self.assertNotIn("账户占比", signal.reject_reason)

    def test_long_rejects_screenshot_example_when_only_long_share_exceeds_threshold(self):
        self.enable()
        self.bot.update_settings({"top_account_long_min_drop_pct": 20, "top_account_long_min_side_account_pct": 55})

        def market(*args, **kwargs):
            rows = self.market(*args, **kwargs)
            rows[1]["longShortRatio"] = "2.50"
            rows[0].update(longShortRatio="1.75", longAccount="0.6359", shortAccount="0.3641")
            return rows

        signal = self.evaluate(market)[0][0]
        self.assertIn("降幅达标", signal.reject_reason)
        self.assertIn("空仓账户占比 36.41%，需 > 55%，未达标", signal.reject_reason)

    def test_share_threshold_settings_are_independent_and_applied(self):
        long_key = "top_account_long_min_side_account_pct"
        short_key = "top_account_short_min_side_account_pct"
        self.assertEqual((self.bot.config[long_key], self.bot.config[short_key]), (50, 50))
        self.enable()
        self.bot.update_settings({long_key: "82.64", short_key: "58.5"})
        self.bot.config = self.bot.load_config()
        self.assertEqual((self.bot.config[long_key], self.bot.config[short_key]), (82.64, 58.5))
        self.assertIn("82.64%", self.evaluate()[0][0].reject_reason)
        self.bot.update_settings({long_key: "82.63"})
        self.assertEqual(self.evaluate()[0][0].reject_reason, "")
        for invalid in ("-1", "101", "NaN"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "账户占比"):
                self.bot.update_settings({short_key: invalid})

    def test_short_rise_uses_lowest_positive_baseline_and_includes_threshold(self):
        mode = "top_account_short"
        result, request = self.evaluate(self.short_market, mode=mode)
        self.assertEqual(result, [])
        request.assert_not_called()
        self.bot.update_settings({f"{mode}_enabled": True})
        signals, request = self.evaluate(self.short_market, mode=mode)
        self.assertEqual((signals[0].side, signals[0].signal_mode, signals[0].reject_reason), ("SHORT", mode, ""))
        self.assertIn("21.00%", signals[0].analyzer_reason)
        self.assertIn("前 19 条最低", signals[0].analyzer_reason)
        request.assert_called_once()

        def exact(*args, **kwargs):
            rows = self.short_market(*args, **kwargs)
            rows[0]["longShortRatio"] = "1.20"
            return rows

        self.assertEqual(self.evaluate(exact, mode=mode)[0][0].reject_reason, "")
        self.bot.update_settings({f"{mode}_min_rise_pct": 20.01})
        self.assertIn("涨幅不足", self.evaluate(exact, mode=mode)[0][0].reject_reason)

    def test_short_ratio_rise_or_latest_long_account_rise_can_pass_first_gate(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_min_rise_pct": 20,
                                  f"{mode}_min_long_account_rise_pct": 8})
        rows = self.short_market(None, "/futures/data/topLongShortAccountRatio", {"symbol": "FIGHTUSDT", "period": "5m", "limit": 20}, 2.5)
        rows[0].update(longShortRatio="1.05", longAccount="0.54", shortAccount="0.46")
        rows[1].update(longShortRatio="1.00", longAccount="0.50", shortAccount="0.50")
        rows[2].update(longAccount="0.35", shortAccount="0.65")
        rows[3].update(longAccount="0.38", shortAccount="0.62")

        signal, = self.evaluate(lambda *args, **kwargs: rows, mode=mode)[0]
        self.assertEqual(signal.reject_reason, "")
        self.assertIn("多空比涨幅不足", signal.analyzer_reason)
        self.assertIn("最新多仓账户占比较上一根上涨 8.00%", signal.analyzer_reason)

    def test_short_first_gate_fails_when_both_ratio_and_account_rises_miss_threshold(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_min_rise_pct": 20,
                                  f"{mode}_min_long_account_rise_pct": 8})
        rows = self.short_market(None, "/futures/data/topLongShortAccountRatio", {"symbol": "FIGHTUSDT", "period": "5m", "limit": 20}, 2.5)
        rows[0].update(longShortRatio="1.05", longAccount="0.535", shortAccount="0.465")
        rows[1].update(longShortRatio="1.00", longAccount="0.50", shortAccount="0.50")

        signal, = self.evaluate(lambda *args, **kwargs: rows, mode=mode)[0]
        self.assertIn("两项均未达标", signal.reject_reason)
        self.assertIn("7.00%", signal.reject_reason)

    def test_short_long_account_rise_threshold_saves_and_is_inclusive(self):
        mode = "top_account_short"
        key = f"{mode}_min_long_account_rise_pct"
        self.assertEqual(self.bot.config[key], 8)
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_min_rise_pct": 50, key: 8})
        self.assertEqual(self.bot.load_config()[key], 8)

        def exactly_eight(*args, **kwargs):
            rows = self.short_market(*args, **kwargs)
            rows[0].update(longShortRatio="1.05", longAccount="0.54", shortAccount="0.46")
            rows[1].update(longShortRatio="1.00", longAccount="0.50", shortAccount="0.50")
            return rows

        self.assertEqual(self.evaluate(exactly_eight, mode=mode)[0][0].reject_reason, "")
        self.bot.update_settings({key: 8.01})
        self.assertIn("两项均未达标", self.evaluate(exactly_eight, mode=mode)[0][0].reject_reason)

        for invalid in ("-0.01", "NaN"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "账户占比涨幅"):
                self.bot.update_settings({key: invalid})

    def test_short_long_account_rise_uses_adjacent_rows_and_reports_missing_values(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_min_rise_pct": 50,
                                  f"{mode}_min_long_account_rise_pct": 8})
        rows = self.short_market(None, "/futures/data/topLongShortAccountRatio", {"symbol": "FIGHTUSDT", "period": "5m", "limit": 20}, 2.5)
        rows[0].update(longShortRatio="1.05", longAccount="0.54", shortAccount="0.46")
        rows[1].update(longShortRatio="1.00", longAccount="0.50", shortAccount="0.50")
        rows[2].update(longAccount="0.10", shortAccount="0.90")

        signal, = self.evaluate(lambda *args, **kwargs: rows, mode=mode)[0]
        self.assertEqual(signal.reject_reason, "")
        self.assertIn("8.00%", signal.analyzer_reason)

        rows[1].pop("longAccount")
        signal, = self.evaluate(lambda *args, **kwargs: rows, mode=mode)[0]
        self.assertIn("涨幅数据无效", signal.reject_reason)

    def test_long_and_short_share_one_request_for_the_same_symbol_and_history_count(self):
        self.enable()
        self.bot.update_settings({"top_account_short_enabled": True, "top_account_long_ratio_limit": 20})
        now = server.datetime.fromtimestamp(self.now / 1000, server.timezone.utc)
        request_cache = {}
        with (
            patch.object(server, "http_get_json_once", side_effect=self.short_market) as request,
            patch.object(server, "utc_now", return_value=now),
            patch.object(self.bot, "fetch_top_account_funding_rate", return_value=(0.01, "")),
        ):
            long, = self.bot.build_top_account_signals([self.ticker], set(), "top_account_long", request_cache)
            short, = self.bot.build_top_account_signals([self.ticker], set(), "top_account_short", request_cache)
        request.assert_called_once()
        self.assertIn("降幅不足", long.reject_reason)
        self.assertEqual(short.reject_reason, "")

    def test_funding_rate_is_a_separate_absolute_cap_for_each_mode(self):
        long_key = "top_account_long_funding_abs_max_pct"
        short_key = "top_account_short_funding_abs_max_pct"
        self.assertEqual((self.bot.config[long_key], self.bot.config[short_key]), (1, 1))
        self.bot.update_settings({"top_account_long_enabled": True, "top_account_short_enabled": True,
                                  long_key: "1.5", short_key: "1"})
        self.bot.config = self.bot.load_config()
        self.assertEqual((self.bot.config[long_key], self.bot.config[short_key]), (1.5, 1))
        now = server.datetime.fromtimestamp(self.now / 1000, server.timezone.utc)
        for raw, long_passed, short_passed in (("0.01", True, True), ("-0.01", True, True),
                                               ("0.015", True, False), ("-0.015", True, False),
                                               ("-0.01501", False, False), ("NaN", False, False),
                                               (None, False, False), (TimeoutError(), False, False)):
            with self.subTest(raw=raw):
                def market(base, path, params, timeout):
                    if path == "/fapi/v1/premiumIndex":
                        self.assertEqual(params, {"symbol": self.ticker["symbol"]})
                        if isinstance(raw, Exception):
                            raise raw
                        return {"lastFundingRate": raw}
                    source = self.market if params["limit"] == 30 else self.short_market
                    return source(base, path, params, timeout)

                with (patch.object(server, "http_get_json_once", side_effect=market) as request,
                      patch.object(server, "utc_now", return_value=now)):
                    cache = {}
                    for mode, passed in (("top_account_long", long_passed), ("top_account_short", short_passed)):
                        signal, = self.bot.build_top_account_signals([self.ticker], set(), mode, funding_cache=cache)
                        self.assertEqual(not signal.reject_reason, passed)
                        self.assertIn("资金费率", signal.analyzer_reason)
                        if not passed:
                            self.assertIn("资金费率", signal.reject_reason)
                        if raw is None or raw == "NaN" or isinstance(raw, Exception):
                            self.assertIsNone(signal.funding_rate_pct)
                        else:
                            self.assertAlmostEqual(signal.funding_rate_pct, float(raw) * 100)
                    self.assertEqual(sum(call.args[1] == "/fapi/v1/premiumIndex" for call in request.call_args_list), 1)
        for invalid in ("-0.01", "nan"):
            with self.assertRaisesRegex(ValueError, "资金费率"):
                self.bot.update_settings({short_key: invalid})

    def test_funding_rate_is_not_requested_when_either_existing_gate_fails(self):
        self.enable()
        now = server.datetime.fromtimestamp(self.now / 1000, server.timezone.utc)
        with (patch.object(server, "http_get_json_once", side_effect=self.market) as request,
              patch.object(server, "utc_now", return_value=now)):
            self.bot.update_settings({"top_account_long_min_drop_pct": 99})
            signal, = self.bot.build_top_account_signals([self.ticker], set(), "top_account_long")
            self.assertIn("降幅不足", signal.reject_reason)
            self.bot.update_settings({"top_account_long_min_drop_pct": 30, "top_account_long_min_side_account_pct": 90})
            signal, = self.bot.build_top_account_signals([self.ticker], set(), "top_account_long")
            self.assertIn("占比", signal.reject_reason)
            self.assertEqual([call.args[1] for call in request.call_args_list], ["/futures/data/topLongShortAccountRatio"] * 2)

    def test_scan_displays_eligible_other_mode_without_evaluating_it_outside_budget(self):
        self.bot.update_settings({
            "top_account_long_enabled": True, "top_account_short_enabled": True,
            "top_account_long_min_quote_volume_usdt": 20_000_000,
            "top_account_short_min_quote_volume_usdt": 500_000,
            "top_account_long_max_24h_pct": 50, "max_candidates_per_scan": 1,
        })
        focus = {**self.ticker, "quoteVolume": "30000000"}
        other = {**self.ticker, "symbol": "OTHERUSDT", "quoteVolume": "60000000", "priceChangePercent": "100"}
        invisible = {**self.ticker, "symbol": "SMALLUSDT", "quoteVolume": "8000000"}
        self.bot.crypto_symbols.update({"OTHERUSDT", "SMALLUSDT"})
        self.bot.fetch_tickers = Mock(return_value=[focus, other, invisible])
        self.bot.sync_exchange_state = Mock()
        self.bot.update_signal_future_returns = Mock()
        self.bot.build_signals = Mock(return_value=[])
        self.bot.record_signal_review_scan = Mock()
        self.bot.open_from_signals = Mock(return_value=0)
        self.bot.fetch_top_account_ratio_rows = Mock(
            side_effect=lambda symbol, limit: ([], f"{symbol} {limit} 条大户数据拉取失败")
        )

        self.bot.scan_once()

        self.assertEqual([call.args for call in self.bot.fetch_top_account_ratio_rows.call_args_list],
                         [("FIGHTUSDT", 30), ("OTHERUSDT", 20)])
        rows = {(row["symbol"], row["signal_mode"]): row for row in self.bot.snapshot()["state"]["candidates"]}
        self.assertEqual(set(rows), {("FIGHTUSDT", "top_account_long"), ("FIGHTUSDT", "top_account_short"),
                                     ("OTHERUSDT", "top_account_short")})
        long = rows["FIGHTUSDT", "top_account_long"]
        self.assertIn("拉取失败", long["reject_reason"])
        self.assertIn("30 条", long["analyzer_reason"])
        short = rows["FIGHTUSDT", "top_account_short"]
        self.assertTrue(short["scan_deferred"])
        self.assertIn("本轮未扫描", short["reject_reason"])
        self.assertIn("符合", short["analyzer_reason"])
        for callback in (self.bot.record_signal_review_scan, self.bot.open_from_signals):
            self.assertEqual([(row.symbol, row.signal_mode) for row in callback.call_args.args[0]],
                             [("FIGHTUSDT", "top_account_long"), ("OTHERUSDT", "top_account_short")])

    def test_short_settings_save_independently_and_filter_before_request(self):
        self.enable()
        mode = "top_account_short"
        settings = {"enabled": "true", "reverse_orders_enabled": "true", "ratio_limit": "20",
                    "min_rise_pct": "19.5", "min_24h_pct": "1", "max_24h_pct": "12",
                    "min_quote_volume_usdt": "4000000", "max_quote_volume_usdt": "5000000",
                    "margin_per_trade_usdt": "11", "leverage": "4", "entry_type": "LIMIT",
                    "limit_offset_pct": "6", "take_profit_roi_pct": "20", "stop_loss_roi_pct": "12"}
        self.bot.update_settings({f"{mode}_{key}": value for key, value in settings.items()})
        self.bot.config = self.bot.load_config()
        self.assertEqual([self.bot.config[f"{mode}_{key}"] for key in settings],
                         [True, True, 20, 19.5, 1, 12, 4_000_000, 5_000_000, 11, 4, "LIMIT", 6, 20, 12])
        self.assertEqual(self.bot.config["top_account_long_ratio_limit"], 30)
        self.assertEqual(self.bot.config["top_account_long_max_quote_volume_usdt"], 0)
        self.assertFalse(self.bot.config["top_account_long_reverse_orders_enabled"])
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        self.assertEqual(self.bot.execution_side(signal.side, signal.signal_mode), "LONG")
        self.bot.cooldown_sides_by_symbol = Mock(return_value={signal.symbol: {"LONG"}})
        self.evaluate(self.short_market, mode=mode)[1].assert_not_called()
        self.bot.cooldown_sides_by_symbol.return_value[signal.symbol] = {"SHORT"}
        self.assertEqual(self.evaluate(self.short_market, mode=mode)[0][0].reject_reason, "")
        self.ticker["quoteVolume"] = "5000000.01"
        self.evaluate(self.short_market, mode=mode)[1].assert_not_called()

    def test_short_market_and_reversed_limit_use_strategy_sizing_and_protection(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_margin_per_trade_usdt": 12,
                                  f"{mode}_leverage": 4, f"{mode}_take_profit_roi_pct": 20,
                                  f"{mode}_stop_loss_roi_pct": 12})
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        info = {"underlyingType": "COIN", "contractType": "PERPETUAL",
                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                            {"filterType": "LOT_SIZE", "stepSize": "0.001"}]}
        self.bot.get_exchange_symbols = Mock(return_value={signal.symbol: info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.get_available_balance = Mock(return_value=1000)
        self.bot.ensure_exchange_settings = Mock(return_value=4)
        self.bot.exposure_pct = Mock(return_value=0)
        self.bot.publish_square_open_position_async = Mock()
        self.bot.mark_signal_review_opened = Mock()
        submit = Mock(side_effect=[{"orderId": 1}, {"algoId": 2}, {"algoId": 3}])
        self.bot.signed_exchange_request_position_aware = submit
        signal.price = 100
        self.assertEqual(self.bot.open_from_signals([signal]), 1)
        self.bot.ensure_exchange_settings.assert_called_once_with(signal.symbol, 4, target_margin_type="ISOLATED")
        self.assertEqual(submit.call_args_list[0].args[2]["side"], "SELL")
        self.assertEqual([float(call.args[2]["triggerPrice"]) for call in submit.call_args_list[1:]], [103, 95])
        self.assertEqual(self.bot.state["open_order_history"][0]["margin_usdt"], 12)

        self.bot.update_settings({f"{mode}_entry_type": "LIMIT", f"{mode}_reverse_orders_enabled": True})
        self.bot.latest_contract_price = Mock(return_value=200)
        self.bot.signed_exchange_request_position_aware = Mock(return_value={"orderId": 4, "status": "NEW"})
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        self.assertEqual(self.bot.open_from_signals([signal]), 0)
        entry, = self.bot.tracked_limit_entries()
        self.assertEqual((entry["side"], entry["limit_price"], entry["stop_price"], entry["take_profit"]),
                         ("LONG", "190", "184.3", "199.5"))
        self.assertTrue(entry["reverse_order"])

    def test_short_historical_low_distance_is_an_independent_setting(self):
        mode = "top_account_short"
        key = f"{mode}_min_historical_low_distance_pct"
        self.assertEqual(self.bot.config[key], 60)
        self.bot.update_settings({key: "72.5"})
        self.assertEqual(self.bot.load_config()[key], 72.5)
        for invalid in ("-1", "100.1", "nan"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "历史低价距离"):
                self.bot.update_settings({key: invalid})

    def test_short_historical_low_check_runs_at_final_gate_only_for_actual_short(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True,
                                  f"{mode}_min_historical_low_distance_pct": 60})
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        signal.price = 1.2
        info = {"symbol": signal.symbol, "baseAsset": "FIGHT", "underlyingType": "COIN",
                "contractType": "PERPETUAL"}
        self.bot.get_exchange_symbols = Mock(return_value={signal.symbol: info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.coingecko_historical_low = Mock(return_value=({"price": 0.6, "id": "fight"}, ""))
        self.bot.latest_contract_price = Mock(return_value=1.2)
        self.bot.exchange_open_position = Mock(return_value={"entry_order_id": 1, "side": "SHORT", "margin_usdt": 3})
        self.bot.publish_square_open_position_async = Mock()
        self.bot.mark_signal_review_opened = Mock()

        self.assertEqual(self.bot.open_from_signals([signal]), 0)
        self.assertIn("历史低点过近 50.0%/60.0%", signal.reject_reason)
        self.bot.coingecko_historical_low.assert_called_once_with(info)
        self.bot.exchange_open_position.assert_not_called()

        self.bot.config[f"{mode}_reverse_orders_enabled"] = True
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        self.bot.coingecko_historical_low.reset_mock()
        self.assertEqual(self.bot.open_from_signals([signal]), 1)
        self.bot.coingecko_historical_low.assert_not_called()

    def test_short_historical_low_check_is_fail_open_and_zero_disables_it(self):
        mode = "top_account_short"
        self.bot.update_settings({f"{mode}_enabled": True, f"{mode}_min_historical_low_distance_pct": 60})
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        info = {"symbol": signal.symbol, "baseAsset": "FIGHT", "underlyingType": "COIN",
                "contractType": "PERPETUAL"}
        self.bot.get_exchange_symbols = Mock(return_value={signal.symbol: info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.coingecko_historical_low = Mock(return_value=(None, "接口超时"))
        self.bot.exchange_open_position = Mock(return_value={"entry_order_id": 1, "side": "SHORT", "margin_usdt": 3})
        self.bot.publish_square_open_position_async = Mock()
        self.bot.mark_signal_review_opened = Mock()
        self.assertEqual(self.bot.open_from_signals([signal]), 1)
        self.assertIn("历史低价检查跳过：接口超时", " ".join(signal.decision_steps))

        self.bot.config[f"{mode}_min_historical_low_distance_pct"] = 0
        signal = self.evaluate(self.short_market, mode=mode)[0][0]
        self.bot.coingecko_historical_low.reset_mock()
        self.assertEqual(self.bot.open_from_signals([signal]), 1)
        self.bot.coingecko_historical_low.assert_not_called()
        self.assertNotEqual(self.bot.signal_review_id(1, signal.symbol, mode),
                            self.bot.signal_review_id(1, signal.symbol, "top_account_long"))

    def test_32_percent_drop_passes_on_ratio_alone(self):
        self.enable()
        signals, request = self.evaluate(self.mid_band_market)
        self.assertEqual(len(signals), 1)
        self.assertEqual((signals[0].side, signals[0].reject_reason), ("LONG", ""))
        detail = " ".join(signals[0].decision_steps)
        self.assertNotIn("15m", detail)
        self.assertIn("32.00%", detail)
        self.assertIn("5m", detail)
        self.assertNotIn("K线", detail)
        self.assertNotIn("上涨", signals[0].trigger_reason)
        self.assertEqual(request.call_count, 1)

    def mid_band_market(self, base, path, params, timeout):
        rows = self.market(base, path, params, timeout)
        rows[0]["longShortRatio"] = "0.2125"
        rows[24]["longShortRatio"] = "0.3125"
        return rows

    def test_legacy_kline_bypass_threshold_is_ignored(self):
        key = "top_account_long_bypass_kline_drop_pct"
        self.bot.config_path.write_text('{"top_account_long_bypass_kline_drop_pct": 90}', encoding="utf-8")
        self.bot.config = self.bot.load_config()
        self.assertNotIn(key, self.bot.config)
        self.bot.update_settings({key: "70"})
        self.assertNotIn(key, self.bot.config)

    def test_configured_ratio_history_count_is_saved_and_used(self):
        self.enable()
        key = "top_account_long_ratio_limit"
        self.bot.update_settings({key: "2"})
        self.bot.config = self.bot.load_config()
        self.assertEqual(self.bot.config.get(key), 2)

        rows = [
            {"timestamp": self.now - 300_000, "longShortRatio": "0.4"},
            {"timestamp": self.now, "longShortRatio": "0.2", "shortAccount": "0.8333"},
        ]
        signals, request = self.evaluate(lambda *args, **kwargs: rows)
        self.assertEqual(request.call_args.args[2], {"symbol": "FIGHTUSDT", "period": "5m", "limit": 2})
        self.assertEqual(signals[0].reject_reason, "")
        self.assertIn("前 1 条最高", signals[0].analyzer_reason)
        self.assertIn("50.00%", signals[0].analyzer_reason)

        signals, _ = self.evaluate(lambda *args, **kwargs: rows[1:])
        self.assertIn("只返回 1 条，需要 2 条", signals[0].reject_reason)

    def test_ratio_history_count_requires_at_least_two_whole_rows(self):
        key = "top_account_long_ratio_limit"
        for invalid in ("1", "2.5", "nan", True):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "拉取条数"):
                self.bot.update_settings({key: invalid})

        self.bot.config_path.write_text('{"top_account_long_ratio_limit": 1}', encoding="utf-8")
        self.assertEqual(self.bot.load_config().get(key), 30)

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
        self.bot.config.update({"old_rebound_short_reverse_orders_enabled": True,
                                "pre_start_long_reverse_orders_enabled": True})
        signal = self.evaluate()[0][0]
        self.assertEqual(self.bot.execution_side(signal.side, signal.signal_mode), "LONG")
        self.assertTrue(self.bot.strategy_direction_reject_reason(signal.signal_mode, "SHORT"))

    def test_max_volume_is_optional_and_includes_the_boundary(self):
        self.enable()
        key = "top_account_long_max_quote_volume_usdt"
        self.assertEqual(self.bot.config[key], 0)
        self.bot.update_settings({key: "5000000"})
        self.assertEqual(self.bot.load_config()[key], 5_000_000)
        self.assertEqual(self.evaluate()[0][0].reject_reason, "")
        self.ticker["quoteVolume"] = "5000000.01"
        signals, request = self.evaluate()
        self.assertEqual(signals, [])
        request.assert_not_called()
        self.bot.update_settings({key: "0"})
        self.assertEqual(self.evaluate()[0][0].reject_reason, "")
        for invalid in ("-1", "nan", "4999999"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "成交额|有效数字"):
                self.bot.update_settings({key: invalid})

    def test_reverse_setting_persists_and_filters_the_actual_side_for_cooldown(self):
        self.enable()
        key = "top_account_long_reverse_orders_enabled"
        self.assertFalse(self.bot.config[key])
        self.bot.update_settings({key: "true"})
        self.bot.config = self.bot.load_config()
        self.assertTrue(self.bot.config[key])
        cooling = Mock(return_value={self.ticker["symbol"]: {"LONG"}})
        self.bot.cooldown_sides_by_symbol = cooling
        signals, _ = self.evaluate()
        self.assertEqual((signals[0].side, signals[0].reject_reason), ("LONG", ""))
        self.assertEqual(self.bot.execution_side(signals[0].side, signals[0].signal_mode), "SHORT")
        cooling.return_value[self.ticker["symbol"]] = {"SHORT"}
        signals, request = self.evaluate()
        self.assertEqual(signals, [])
        request.assert_not_called()
        self.bot.update_settings({key: "false"})
        self.assertEqual(self.evaluate()[0][0].reject_reason, "")

    def test_reverse_market_and_limit_orders_use_short_side_and_protection(self):
        self.enable()
        self.bot.update_settings({
            "top_account_long_reverse_orders_enabled": "true",
            "top_account_long_take_profit_roi_pct": 20,
            "top_account_long_stop_loss_roi_pct": 12,
            "top_account_long_limit_offset_pct": 5,
        })
        self.bot.get_available_balance = Mock(return_value=1000)
        self.bot.ensure_exchange_settings = Mock(return_value=4)
        self.bot.exposure_pct = Mock(return_value=0)
        self.bot.latest_contract_price = Mock(return_value=200)
        info = {"underlyingType": "COIN", "contractType": "PERPETUAL",
                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                            {"filterType": "LOT_SIZE", "stepSize": "0.001"}]}
        self.bot.get_exchange_symbols = Mock(return_value={self.ticker["symbol"]: info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.publish_square_open_position_async = Mock()
        self.bot.stop_loss_cooldown_reason = Mock(return_value="")

        signal = self.evaluate()[0][0]
        signal.price = 100
        submit = Mock(side_effect=[{"orderId": 1}, {"algoId": 2}, {"algoId": 3}])
        self.bot.signed_exchange_request_position_aware = submit
        self.assertEqual(self.bot.open_from_signals([signal]), 1)
        self.bot.stop_loss_cooldown_reason.assert_called_once_with(signal.symbol, "SHORT")
        calls = submit.call_args_list
        self.assertEqual((calls[0].args[2]["side"], calls[0].args[2]["type"]), ("SELL", "MARKET"))
        self.assertEqual([(call.args[2]["side"], float(call.args[2]["triggerPrice"])) for call in calls[1:]],
                         [("BUY", 103), ("BUY", 95)])
        record = self.bot.state["open_order_history"][0]
        self.assertEqual((record["original_side"], record["side"], record["reverse_order"]), ("LONG", "SHORT", True))
        self.bot.latest_contract_price.assert_not_called()

        self.bot.update_settings({"top_account_long_entry_type": "LIMIT"})
        signal = self.evaluate()[0][0]
        submit = Mock(return_value={"orderId": 4, "status": "NEW"})
        self.bot.signed_exchange_request_position_aware = submit
        self.assertEqual(self.bot.open_from_signals([signal]), 0)
        submit.assert_called_once()
        params = submit.call_args.args[2]
        self.assertEqual((params["side"], params["type"], params["price"]), ("SELL", "LIMIT", "210"))
        entry, = self.bot.tracked_limit_entries()
        self.assertEqual((entry["side"], entry["stop_price"], entry["take_profit"]), ("SHORT", "216.3", "199.5"))
        self.assertTrue(entry["reverse_order"])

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
                rows[24]["longShortRatio"] = "0.3"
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
