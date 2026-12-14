import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import paper_dashboard_server as server
import tradfi_strategy


class TradfiStrategyTest(unittest.TestCase):
    def make_bot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        return server.PaperBot(root / "config.json", root / "state.json")

    @staticmethod
    def depth_book(bid_qty="1", ask_qty="1", ask_price="100.1"):
        return {"bids": [["100", bid_qty]], "asks": [[ask_price, ask_qty]]}

    @staticmethod
    def stock_signal(side="SHORT"):
        return server.Signal(
            symbol="TSLAUSDT", side=side, score=9, price=100, quote_volume=1_000_000,
            change_24h_pct=0, change_4h_pct=0, change_1h_pct=0, short_move_pct=0,
            volume_ratio=1, open_interest_usdt=0, open_interest_24h_pct=0,
            open_interest_4h_pct=0, open_interest_1h_pct=0, funding_rate_pct=0,
            long_short_ratio=0, volume_4h_ratio=0, taker_long_short_ratio=0,
            oi_volume_ratio=0, signal_mode="tradfi_us_equity", signal_heat_level="normal",
            market_regime_score=0, market_regime_label="", market_regime_reason="",
            risk_level="注意", analyzer_direction="", analyzer_confidence_pct=0,
            analyzer_reason="", trigger_reason="", reject_reason="", decision_summary="",
            decision_steps=[], priority="中", signal_model="tradfi_us_v1",
        )

    def test_direction_switches_limit_candidate_modes(self):
        bot = self.make_bot()
        bot.config["tradfi_enabled"] = True
        bot.config["tradfi_priority"] = "SHORT"
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {
            "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"}}
        ticker = {"symbol": "TSLAUSDT", "lastPrice": "100", "quoteVolume": "10000000",
                  "priceChangePercent": "2"}
        bot.config.update({"tradfi_long_enabled": True, "tradfi_short_enabled": False})
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker])[0]["modes"], ["LONG"])
        bot.config.update({"tradfi_long_enabled": False, "tradfi_short_enabled": True})
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker])[0]["modes"], ["SHORT"])
        bot.config["tradfi_long_enabled"] = True
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker])[0]["modes"], ["SHORT", "LONG"])
        bot.config["tradfi_short_enabled"] = False
        bot.config["tradfi_long_enabled"] = False
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker]), [])

    def test_stock_candidate_keeps_only_side_without_cooldown(self):
        bot = self.make_bot()
        bot.config["tradfi_enabled"] = True
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {
            "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"}}
        bot.state["trade_history"] = [{
            "symbol": "TSLAUSDT", "side": "SHORT", "closed_at": server.iso_now(),
            "close_reason": "止损平仓", "pnl_usdt": -1.0,
        }]
        ticker = {"symbol": "TSLAUSDT", "lastPrice": "100", "quoteVolume": "10000000",
                  "priceChangePercent": "2"}
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker])[0]["modes"], ["LONG"])
        bot.state["trade_history"].append({
            "symbol": "TSLAUSDT", "side": "LONG", "closed_at": server.iso_now(),
            "close_reason": "止盈平仓", "pnl_usdt": 1.0,
        })
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker]), [])

    def test_legacy_global_direction_does_not_restrict_stock_sides(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_long_enabled": True,
                           "tradfi_short_enabled": True, "trade_direction_mode": "long_only"})
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {
            "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"}}
        ticker = {"symbol": "TSLAUSDT", "lastPrice": "100", "quoteVolume": "10000000",
                  "priceChangePercent": "2"}
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker])[0]["modes"], ["SHORT", "LONG"])

    def test_direction_settings_and_legacy_sizing_migrate(self):
        bot = self.make_bot()
        bot.config_path.write_text(
            '{"tradfi_margin_per_trade_usdt": 7, "tradfi_leverage": 4, '
            '"tradfi_margin_type": "CROSSED", "tradfi_take_profit_roi_pct": 11, '
            '"tradfi_stop_loss_roi_pct": 9}', encoding="utf-8")
        bot = server.PaperBot(bot.config_path, bot.state_path)
        for side in ("long", "short"):
            self.assertEqual(bot.config[f"tradfi_{side}_margin_per_trade_usdt"], 7)
            self.assertEqual(bot.config[f"tradfi_{side}_leverage"], 4)
            self.assertEqual(bot.config[f"tradfi_{side}_margin_type"], "CROSSED")
            self.assertEqual(bot.config[f"tradfi_{side}_take_profit_roi_pct"], 11)
            self.assertEqual(bot.config[f"tradfi_{side}_stop_loss_roi_pct"], 9)
        bot.update_settings({"tradfi_long_enabled": False, "tradfi_short_enabled": True,
                             "tradfi_short_margin_per_trade_usdt": 12,
                             "tradfi_short_leverage": 3,
                             "tradfi_short_take_profit_roi_pct": 16,
                             "tradfi_short_stop_loss_roi_pct": 6,
                             "tradfi_short_margin_type": "ISOLATED"})
        bot = server.PaperBot(bot.config_path, bot.state_path)
        self.assertFalse(bot.config["tradfi_long_enabled"])
        self.assertTrue(bot.config["tradfi_short_enabled"])
        self.assertEqual(bot.position_plan(self.stock_signal("SHORT"), 100)["margin_usdt"], 12)
        self.assertEqual(bot.position_plan(self.stock_signal("SHORT"), 100)["target_leverage"], 3)
        self.assertEqual(bot.margin_type_for_signal(self.stock_signal("SHORT")), "ISOLATED")
        self.assertEqual(bot.position_plan(self.stock_signal("LONG"), 100)["margin_usdt"], 7)
        self.assertEqual(bot.margin_type_for_signal(self.stock_signal("LONG")), "CROSSED")

    def test_preopen_rejects_disabled_direction(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_auto_trade_enabled": True,
                           "tradfi_long_enabled": True, "tradfi_short_enabled": False})
        info = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY"}
        with patch.object(server, "http_get_json") as request:
            self.assertIn("未启用", bot.tradfi_open_reject_reason(self.stock_signal("SHORT"), info))
            request.assert_not_called()

    def test_only_equity_tradfi_contract_is_eligible(self):
        stock = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": ["TradFi"]}
        hk_stock = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "HK_EQUITY", "underlyingSubType": ["TradFi"]}
        metal = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "COMMODITY", "underlyingSubType": ["TradFi"]}
        crypto = {"contractType": "PERPETUAL", "underlyingType": "COIN"}
        self.assertTrue(tradfi_strategy.is_equity_contract(stock))
        self.assertTrue(tradfi_strategy.is_equity_contract(hk_stock))
        self.assertTrue(tradfi_strategy.is_equity_contract({"contractType": "TRADIFI_PERPETUAL", "underlyingType": "HK_EQUITY"}))
        self.assertTrue(tradfi_strategy.is_equity_contract({"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": None}))
        self.assertFalse(tradfi_strategy.is_equity_contract(metal))
        self.assertFalse(tradfi_strategy.is_equity_contract(crypto))

    def test_priority_and_fallback_use_one_stock_candidate(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_priority": "SHORT", "tradfi_max_candidates": 3})
        tickers = [{"symbol": name, "lastPrice": "100", "quoteVolume": "10000000", "priceChangePercent": "3"}
                   for name in ("TSLAUSDT", "0700USDT", "XAUUSDT", "BTCUSDT")]
        info = {name: {"contractType": "TRADIFI_PERPETUAL", "underlyingType": kind,
                       "underlyingSubType": ["TradFi"]}
                for name, kind in (("TSLAUSDT", "EQUITY"), ("0700USDT", "HK_EQUITY"),
                                   ("XAUUSDT", "COMMODITY"))}
        info["BTCUSDT"] = {"contractType": "PERPETUAL", "underlyingType": "COIN"}
        bot.get_market_exchange_symbols = lambda: info
        pool = bot.build_tradfi_candidate_pool(tickers)
        self.assertEqual({entry["item"]["symbol"] for entry in pool}, {"TSLAUSDT", "0700USDT"})
        self.assertEqual(pool[0]["modes"], ["SHORT", "LONG"])

    def test_tradfi_24h_change_floor_filters_candidate(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_min_24h_change_pct": -10})
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {
            "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": ["TradFi"]}}
        ticker = {"symbol": "TSLAUSDT", "lastPrice": "100", "quoteVolume": "10000000",
                  "priceChangePercent": "-11"}
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker]), [])
        ticker["priceChangePercent"] = "-9"
        self.assertEqual(len(bot.build_tradfi_candidate_pool([ticker])), 1)
        ticker["priceChangePercent"] = "nan"
        self.assertEqual(bot.build_tradfi_candidate_pool([ticker]), [])

    def test_closed_session_pattern_rejects_live_candle_and_accepts_retest(self):
        now = datetime(2026, 7, 6, 16, 45, tzinfo=timezone.utc)
        opens = [datetime(2026, 7, 6, 15, 0, tzinfo=timezone.utc).timestamp() * 1000 + i * 900_000 for i in range(9)]
        prices = [(99.2, 100, 99, 99.3), (99.3, 100, 99, 99.6), (99.6, 101, 99, 100.3),
                  (100.3, 101, 99, 100), (100, 100, 98, 98.5), (98.5, 99.1, 98, 98.4),
                  (98.4, 98.5, 97.5, 97.7), (97.7, 98, 97, 97.5), (97.5, 98, 97, 97.5)]
        klines = []
        for i, (op, hi, lo, close) in enumerate(prices):
            opened = int(opens[i])
            klines.append([opened, str(op), str(hi), str(lo), str(close), "0", opened + 899_999, "100000"])
        result = tradfi_strategy.evaluate(klines[:7], "SHORT", 97.7, now)
        self.assertTrue(result["passed"])
        live_open = int(datetime(2026, 7, 6, 16, 45, tzinfo=timezone.utc).timestamp() * 1000)
        live = [live_open, "97.7", "101", "90", "95", "0", live_open + 899_999, "900000"]
        self.assertTrue(tradfi_strategy.evaluate(klines[:7] + [live], "SHORT", 97.7, now)["passed"])
        self.assertTrue(tradfi_strategy.evaluate(klines[:8], "SHORT", 97.7, now)["passed"])
        self.assertFalse(tradfi_strategy.evaluate(klines[:7], "LONG", 97.7, now)["passed"])
        self.assertFalse(tradfi_strategy.evaluate(klines[:7], "SHORT", 97.7,
                                                  datetime(2026, 7, 6, 17, 30, tzinfo=timezone.utc))["passed"])

    def test_premarket_needs_fresh_contiguous_liquid_candles(self):
        start = int(datetime(2026, 7, 6, 11, 0, tzinfo=timezone.utc).timestamp() * 1000)
        now = datetime(2026, 7, 6, 12, 46, tzinfo=timezone.utc)
        prices = [(99.2, 100, 99, 99.3), (99.3, 100, 99, 99.6), (99.6, 101, 99, 100.3),
                  (100.3, 101, 99, 100), (100, 100, 98, 98.5),
                  (98.5, 99.1, 98, 98.4), (98.4, 98.5, 97.5, 97.7)]
        bars = [[start + i * 900_000, str(op), str(hi), str(lo), str(close), "0",
                 start + (i + 1) * 900_000 - 1, "100000"]
                for i, (op, hi, lo, close) in enumerate(prices)]
        self.assertTrue(tradfi_strategy.evaluate(bars, "SHORT", 97.7, now, 50_000)["passed"])
        bars[-1][7] = "1000"
        self.assertIn("成交额", tradfi_strategy.evaluate(bars, "SHORT", 97.7, now, 50_000)["reason"])
        bars[-1][7] = "100000"
        bars[-2][0] += 900_000
        self.assertIn("不连续", tradfi_strategy.evaluate(bars, "SHORT", 97.7, now, 50_000)["reason"])

    def test_long_requires_volume_at_breakout_and_confirmation_but_allows_quiet_retest(self):
        start = datetime(2026, 7, 6, 15, 0, tzinfo=timezone.utc)
        now = start + server.timedelta(minutes=105)
        start_ms = int(start.timestamp() * 1000)
        prices = [(100, 101, 99, 100)] * 4 + [(100, 102, 99.5, 101.5),
                                               (101.5, 101.8, 101.1, 101.2),
                                               (101.2, 102.4, 101.1, 102.2)]
        for breakout_volume, confirm_volume, expected in ((150_000, 140_000, True),
                                                         (100_000, 140_000, False),
                                                         (150_000, 100_000, False)):
            with self.subTest(breakout=breakout_volume, confirm=confirm_volume):
                volumes = [100_000] * 4 + [breakout_volume, 40_000, confirm_volume]
                bars = [[start_ms + i * 900_000, op, hi, lo, close, 0,
                         start_ms + (i + 1) * 900_000 - 1, volumes[i]]
                        for i, (op, hi, lo, close) in enumerate(prices)]
                result = tradfi_strategy.evaluate(bars, "LONG", 102.2, now)
                self.assertEqual(result["passed"], expected)
                self.assertIn("放量", result["reason"])

    def test_long_confirmation_must_close_above_breakout_close(self):
        start = datetime(2026, 7, 6, 15, 0, tzinfo=timezone.utc)
        now = start + server.timedelta(minutes=105)
        start_ms = int(start.timestamp() * 1000)
        prices = [(100, 101, 99, 100)] * 4 + [(100, 102, 99.5, 101.7),
                                               (101.5, 101.6, 101.1, 101.2),
                                               (101.2, 101.8, 101.1, 101.65)]
        volumes = [100_000] * 4 + [150_000, 40_000, 140_000]
        bars = [[start_ms + i * 900_000, op, hi, lo, close, 0,
                 start_ms + (i + 1) * 900_000 - 1, volumes[i]]
                for i, (op, hi, lo, close) in enumerate(prices)]
        result = tradfi_strategy.evaluate(bars, "LONG", 101.65, now)
        self.assertFalse(result["passed"])
        self.assertIn("未超过突破收盘价", result["reason"])

    def test_short_rejects_breakdown_without_prior_rebound(self):
        start = datetime(2026, 7, 6, 15, 0, tzinfo=timezone.utc)
        now = start + server.timedelta(minutes=105)
        prices = [(100, 101, 99, 100)] * 4 + [(100, 100, 98, 98.5),
                                               (98.5, 99.1, 98, 98.4),
                                               (98.4, 98.5, 97.5, 97.7)]
        start_ms = int(start.timestamp() * 1000)
        bars = [[start_ms + i * 900_000, op, hi, lo, close, 0,
                 start_ms + (i + 1) * 900_000 - 1, 100_000]
                for i, (op, hi, lo, close) in enumerate(prices)]
        result = tradfi_strategy.evaluate(bars, "SHORT", 97.7, now)
        self.assertFalse(result["passed"])
        self.assertIn("反弹", result["reason"])

    def test_four_hour_change_uses_sixteen_closed_trading_bars(self):
        start = int(datetime(2026, 7, 6, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
        now = datetime(2026, 7, 6, 14, 1, tzinfo=timezone.utc)
        bars = [[start + i * 900_000, "100", "110", "90", "108" if i == 15 else "100",
                 "0", start + (i + 1) * 900_000 - 1, "100000"] for i in range(16)]
        self.assertAlmostEqual(tradfi_strategy.four_hour_change_pct(bars, now), 8.0)

    def test_fetch_tickers_discovers_stock_tradfi_without_whitelist(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True})
        payload = [{"symbol": name, "lastPrice": "100", "quoteVolume": "10000000"}
                   for name in ("BTCUSDT", "TSLAUSDT", "NVDAUSDT", "0700USDT", "XAUUSDT")]
        kinds = {"BTCUSDT": ("PERPETUAL", "COIN"), "TSLAUSDT": ("TRADIFI_PERPETUAL", "EQUITY"),
                 "NVDAUSDT": ("TRADIFI_PERPETUAL", "EQUITY"),
                 "0700USDT": ("TRADIFI_PERPETUAL", "HK_EQUITY"),
                 "XAUUSDT": ("TRADIFI_PERPETUAL", "COMMODITY")}
        info = {name: {"contractType": contract, "underlyingType": kind,
                       "underlyingSubType": ["TradFi"] if contract.startswith("TRADIFI") else []}
                for name, (contract, kind) in kinds.items()}
        bot.get_market_exchange_symbols = lambda: info
        with patch.object(server, "http_get_json", return_value=payload):
            rows = bot.fetch_tickers()
        self.assertEqual({row["symbol"] for row in rows}, {"BTCUSDT", "TSLAUSDT", "NVDAUSDT", "0700USDT"})
        self.assertEqual([row["item"]["symbol"] for row in bot.build_candidate_pool(rows)], [])

    def test_short_priority_falls_back_to_long_once(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_auto_trade_enabled": True,
                           "tradfi_priority": "SHORT"})
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {
            "contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": ["TradFi"]}}
        now = datetime(2026, 7, 6, 16, 45, tzinfo=timezone.utc)
        start = int(datetime(2026, 7, 6, 12, 45, tzinfo=timezone.utc).timestamp() * 1000)
        prices = [(100, 101, 99, 100)] * 13 + [(100, 102, 99.5, 101.5),
                                               (101.5, 101.8, 101.1, 101.2),
                                               (101.2, 102.4, 101.1, 102.2)]
        bars = [[start + i * 900_000, str(op), str(hi), str(lo), str(close), "0",
                 start + (i + 1) * 900_000 - 1, "100000"]
                for i, (op, hi, lo, close) in enumerate(prices)]
        for row, volume in zip(bars[-3:], ("150000", "80000", "140000")):
            row[7] = volume
        bot.fetch_klines_interval = lambda symbol, interval, limit: bars
        ticker = {"symbol": "TSLAUSDT", "lastPrice": "102.2", "quoteVolume": "10000000", "priceChangePercent": "2"}
        with patch.object(server, "utc_now", return_value=now):
            signals = bot.build_tradfi_signals([ticker], set())
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].side, "LONG")
        self.assertEqual(signals[0].reject_reason, "")
        self.assertIn("SHORT", signals[0].decision_steps[1])
        self.assertEqual(signals[0].planned_stop_price, 0)
        self.assertEqual(signals[0].planned_take_profit_price, 0)
        bars[0][1] = "80"
        with patch.object(server, "utc_now", return_value=now):
            self.assertEqual(bot.build_tradfi_signals([ticker], set()), [])

    def test_tradfi_roi_settings_are_independent(self):
        bot = self.make_bot()
        bot.update_settings({"tradfi_take_profit_roi_pct": 10, "tradfi_stop_loss_roi_pct": 8})
        self.assertEqual(bot.config["tradfi_take_profit_roi_pct"], 10)
        self.assertEqual(bot.config["tradfi_stop_loss_roi_pct"], 8)
        self.assertEqual(bot.config["take_profit_roi_pct"], 90)
        self.assertEqual(bot.config["stop_loss_roi_pct"], 86)

    def test_tradfi_quality_filters_can_be_saved(self):
        bot = self.make_bot()
        bot.update_settings({"tradfi_min_24h_change_pct": -12,
                             "tradfi_max_4h_change_pct": 7,
                             "tradfi_min_15m_quote_volume_usdt": 60_000})
        self.assertEqual(bot.config["tradfi_min_24h_change_pct"], -12)
        self.assertEqual(bot.config["tradfi_max_4h_change_pct"], 7)
        self.assertEqual(bot.config["tradfi_min_15m_quote_volume_usdt"], 60_000)
        bot.update_settings({"tradfi_max_4h_change_pct": "nan"})
        self.assertEqual(bot.config["tradfi_max_4h_change_pct"], 10)

    def test_invalid_saved_quality_limits_fail_closed(self):
        bot = self.make_bot()
        bot.config_path.write_text(
            '{"tradfi_max_4h_change_pct": NaN}',
            encoding="utf-8",
        )
        reloaded = server.PaperBot(bot.config_path, bot.state_path)
        self.assertEqual(reloaded.config["tradfi_max_4h_change_pct"], 10)

    def test_removed_order_book_settings_are_ignored(self):
        bot = self.make_bot()
        bot.config_path.write_text(
            '{"tradfi_max_spread_pct": 0.05, "tradfi_min_depth_multiple": 10}',
            encoding="utf-8",
        )
        reloaded = server.PaperBot(bot.config_path, bot.state_path)
        for key in ("tradfi_max_spread_pct", "tradfi_min_depth_multiple"):
            self.assertNotIn(key, reloaded.config.keys())
        reloaded.update_settings({"tradfi_max_spread_pct": 0.05, "tradfi_min_depth_multiple": 10})
        for key in ("tradfi_max_spread_pct", "tradfi_min_depth_multiple"):
            self.assertNotIn(key, reloaded.config.keys())

    def test_tradfi_entry_settings_are_independent_and_persist(self):
        bot = self.make_bot()
        for side in ("long", "short"):
            self.assertEqual(bot.config.get(f"tradfi_{side}_entry_type"), "MARKET")
            self.assertEqual(bot.config.get(f"tradfi_{side}_limit_offset_pct"), 5)
        bot.update_settings({"tradfi_long_entry_type": " limit ", "tradfi_long_limit_offset_pct": "2.125"})
        config = bot.load_config()
        self.assertEqual((config["tradfi_long_entry_type"], config["tradfi_long_limit_offset_pct"]), ("LIMIT", 2.125))
        self.assertEqual((config["tradfi_short_entry_type"], config["tradfi_short_limit_offset_pct"]), ("MARKET", 5))
        for key, value in (
            ("tradfi_long_entry_type", "STOP"), ("tradfi_long_limit_offset_pct", "100"),
            ("tradfi_short_limit_offset_pct", "-1"), ("tradfi_short_limit_offset_pct", "nan"),
        ):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "股票"):
                bot.update_settings({key: value})

    def test_tradfi_limit_entries_protect_from_the_limit_not_fill_price(self):
        for side, limit, opening_side, closing_side, fill, position_qty, stop, take in (
            ("LONG", "95", "BUY", "SELL", "94", "1", "93.1", "97.37"),
            ("SHORT", "107.25", "SELL", "BUY", "108", "-1", "108.85", "104.03"),
        ):
            with self.subTest(side=side):
                bot = self.make_bot()
                bot.update_settings({"tradfi_long_take_profit_roi_pct": 10, "tradfi_long_stop_loss_roi_pct": 8,
                                     "tradfi_short_take_profit_roi_pct": 12, "tradfi_short_stop_loss_roi_pct": 6,
                                     f"tradfi_{side.lower()}_entry_type": "LIMIT",
                                     "tradfi_short_limit_offset_pct": 7.25})
                bot.get_available_balance = lambda: 100
                bot.ensure_exchange_settings = lambda *args, **kwargs: 4
                bot.latest_contract_price = lambda _: 100
                bot.exposure_pct = lambda extra_notional=0: 0
                signal = self.stock_signal(side)
                signal.price = 99
                rules = {"filters": [{"filterType": "LOT_SIZE", "stepSize": "0.001"},
                                     {"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}
                with patch.object(bot, "signed_exchange_request_position_aware", return_value={"orderId": 1, "status": "NEW"}) as submit:
                    record = bot.exchange_open_position_with_sizing(signal, rules, {"margin_usdt": 3, "target_leverage": 8})
                    submit.assert_called_once()
                    params, actual_side = submit.call_args.args[2:]
                    self.assertEqual((params["type"], params["side"], params["price"], params["timeInForce"], actual_side),
                                     ("LIMIT", opening_side, limit, "GTC", side))
                self.assertTrue(record.get("pending_limit_entry"))
                self.assertFalse(bot.state["open_order_history"])
                with (
                    patch.object(bot, "signed_exchange_request", side_effect=[
                        {"orderId": 1, "status": "FILLED", "executedQty": "1", "avgPrice": fill},
                        [{"symbol": signal.symbol, "positionAmt": position_qty}],
                    ]),
                    patch.object(bot, "signed_exchange_request_position_aware", side_effect=[{"algoId": 2}, {"algoId": 3}]) as protect,
                    patch.object(bot, "mark_signal_review_opened"),
                    patch.object(bot, "publish_square_open_position_async"),
                ):
                    bot.reconcile_limit_entries()
                self.assertEqual([(args[2]["side"], args[2]["triggerPrice"], args[3]) for args, _ in protect.call_args_list],
                                 [(closing_side, stop, side), (closing_side, take, side)])
                self.assertEqual(bot.state["open_order_history"][0]["entry_price"], float(fill))

    def test_tradfi_protection_orders_use_position_roi_not_structural_prices(self):
        for side, expected_stop, expected_take, expected_stop_roi, expected_take_roi in (
            ("LONG", 98, 102.5, 8, 10), ("SHORT", 101.5, 97, 6, 12)
        ):
            with self.subTest(side=side):
                bot = self.make_bot()
                bot.config.update({"tradfi_long_take_profit_roi_pct": 10, "tradfi_long_stop_loss_roi_pct": 8,
                                   "tradfi_short_take_profit_roi_pct": 12, "tradfi_short_stop_loss_roi_pct": 6})
                bot.get_available_balance = lambda: 100
                bot.ensure_exchange_settings = lambda symbol, target_leverage, target_margin_type=None: 4
                bot.exposure_pct = lambda extra_notional=0: 0
                calls = []

                def submit(method, path, params, signal_side):
                    calls.append((path, params))
                    return {"orderId": "entry-1"} if path == "/fapi/v1/order" else {"algoId": "protection-1"}

                bot.signed_exchange_request_position_aware = submit
                signal = server.Signal(
                    symbol="TSLAUSDT", side=side, score=9, price=100, quote_volume=1_000_000,
                    change_24h_pct=0, change_4h_pct=0, change_1h_pct=0, short_move_pct=0,
                    volume_ratio=1, open_interest_usdt=0, open_interest_24h_pct=0,
                    open_interest_4h_pct=0, open_interest_1h_pct=0, funding_rate_pct=0,
                    long_short_ratio=0, volume_4h_ratio=0, taker_long_short_ratio=0,
                    oi_volume_ratio=0, signal_mode="tradfi_us_equity", signal_heat_level="normal",
                    market_regime_score=0, market_regime_label="", market_regime_reason="",
                    risk_level="注意", analyzer_direction="", analyzer_confidence_pct=0,
                    analyzer_reason="", trigger_reason="", reject_reason="", decision_summary="",
                    decision_steps=[], priority="中", planned_stop_price=50,
                    planned_take_profit_price=150, signal_model="tradfi_us_v1")
                info = {"filters": [{"filterType": "LOT_SIZE", "stepSize": "0.001"},
                                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}
                record = bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 3, "target_leverage": 8})
                self.assertEqual(calls[0][1]["type"], "MARKET")
                self.assertAlmostEqual(float(calls[1][1]["triggerPrice"]), expected_stop, delta=0.011)
                self.assertAlmostEqual(float(calls[2][1]["triggerPrice"]), expected_take, delta=0.011)
                self.assertEqual(record["stop_loss_roi_pct"], expected_stop_roi)
                self.assertEqual(record["take_profit_roi_pct"], expected_take_roi)
                self.assertEqual(record["leverage"], 4)
                if side == "LONG":
                    bot.config["tradfi_long_stop_loss_roi_pct"] = 500
                    with self.assertRaisesRegex(RuntimeError, "ROI"):
                        bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 3, "target_leverage": 8})
                    self.assertEqual(len(calls), 3)

    def test_tradfi_paper_position_uses_its_opening_roi_snapshot(self):
        bot = self.make_bot()
        pos = {"symbol": "TSLAUSDT", "side": "LONG", "entry_price": 100, "last_price": 100,
               "quantity": 0.06, "margin_usdt": 3, "signal_mode": "tradfi_us_equity",
               "take_profit_roi_pct": 10, "stop_loss_roi_pct": 8}
        bot.state["positions"] = [pos]
        bot.config.update({"tradfi_take_profit_roi_pct": 90, "tradfi_stop_loss_roi_pct": 86})
        closed = []
        bot.close_position = lambda p, price, reason: closed.append(reason)
        bot.refresh_positions({"TSLAUSDT": 104})
        self.assertEqual(closed, [])
        bot.refresh_positions({"TSLAUSDT": 105})
        self.assertEqual(closed, ["止盈平仓"])

    def test_preopen_checks_best_quotes_and_price_drift_not_spread_or_depth(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_auto_trade_enabled": True})
        info = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": ["TradFi"]}
        signal = server.Signal(
            symbol="TSLAUSDT", side="SHORT", score=9, price=100, quote_volume=1_000_000,
            change_24h_pct=0, change_4h_pct=0, change_1h_pct=0, short_move_pct=0,
            volume_ratio=1, open_interest_usdt=0, open_interest_24h_pct=0,
            open_interest_4h_pct=0, open_interest_1h_pct=0, funding_rate_pct=0,
            long_short_ratio=0, volume_4h_ratio=0, taker_long_short_ratio=0,
            oi_volume_ratio=0, signal_mode="tradfi_us_equity", signal_heat_level="normal",
            market_regime_score=0, market_regime_label="", market_regime_reason="",
            risk_level="注意", analyzer_direction="美股结构确认", analyzer_confidence_pct=90,
            analyzer_reason="", trigger_reason="", reject_reason="", decision_summary="",
            decision_steps=[], priority="中", planned_stop_price=0, planned_take_profit_price=0,
            signal_model="tradfi_us_v1")
        premarket = datetime(2026, 7, 6, 12, 0, tzinfo=timezone.utc)
        with patch.object(server, "utc_now", return_value=premarket), patch.object(server, "http_get_json", return_value=self.depth_book(ask_price="100.5")):
            self.assertEqual(bot.tradfi_open_reject_reason(signal, info), "")
            self.assertIn("偏离", bot.tradfi_open_reject_reason(self.stock_signal("LONG"), info))
        with patch.object(server, "utc_now", return_value=premarket), patch.object(server, "http_get_json", return_value=self.depth_book(bid_qty="0.01")):
            self.assertEqual(bot.tradfi_open_reject_reason(signal, info), "")
        broken_book = {"bids": [None], "asks": [["100.1", "1"]]}
        with patch.object(server, "utc_now", return_value=premarket), patch.object(server, "http_get_json", return_value=broken_book):
            self.assertIn("盘口", bot.tradfi_open_reject_reason(signal, info))
        missing_quantity = {"bids": [["100"]], "asks": [["100.1", "1"]]}
        with patch.object(server, "utc_now", return_value=premarket), patch.object(server, "http_get_json", return_value=missing_quantity):
            self.assertIn("盘口", bot.tradfi_open_reject_reason(signal, info))
        with patch.object(server, "utc_now", return_value=premarket), patch.object(server, "http_get_json", return_value=self.depth_book()):
            self.assertEqual(bot.tradfi_open_reject_reason(signal, info), "")
            self.assertEqual(bot.tradfi_open_reject_reason(signal, {**info, "underlyingType": "HK_EQUITY"}), "")
            self.assertIn("合约类型", bot.tradfi_open_reject_reason(signal, {**info, "underlyingType": "COMMODITY"}))
            self.assertIn("合约类型", bot.tradfi_open_reject_reason(signal, {**info, "contractType": "PERPETUAL", "underlyingType": "COIN"}))

    def test_legacy_tradfi_symbols_are_ignored_on_load(self):
        bot = self.make_bot()
        bot.config_path.write_text('{"tradfi_symbols": ["TSLAUSDT"]}', encoding="utf-8")
        reloaded = server.PaperBot(bot.config_path, bot.state_path)
        self.assertNotIn("tradfi_symbols", reloaded.config)

    def test_open_path_allows_only_verified_equity_signal(self):
        bot = self.make_bot()
        bot.config.update({"tradfi_enabled": True, "tradfi_auto_trade_enabled": True,
                           "square_publish_on_open": False})
        info = {"contractType": "TRADIFI_PERPETUAL", "underlyingType": "EQUITY", "underlyingSubType": ["TradFi"]}
        bot.get_exchange_symbols = lambda: {"TSLAUSDT": info}
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": info}
        bot.exchange_open_position = lambda signal, symbol_info: {
            "entry_order_id": "123", "side": "SHORT", "margin_usdt": 3.0}
        signal = server.Signal(
            symbol="TSLAUSDT", side="SHORT", score=9, price=100, quote_volume=1_000_000,
            change_24h_pct=0, change_4h_pct=0, change_1h_pct=0, short_move_pct=0,
            volume_ratio=1, open_interest_usdt=0, open_interest_24h_pct=0,
            open_interest_4h_pct=0, open_interest_1h_pct=0, funding_rate_pct=0,
            long_short_ratio=0, volume_4h_ratio=0, taker_long_short_ratio=0,
            oi_volume_ratio=0, signal_mode="tradfi_us_equity", signal_heat_level="normal",
            market_regime_score=0, market_regime_label="", market_regime_reason="",
            risk_level="注意", analyzer_direction="美股结构确认", analyzer_confidence_pct=90,
            analyzer_reason="", trigger_reason="", reject_reason="", decision_summary="",
            decision_steps=[], priority="中", planned_stop_price=0, planned_take_profit_price=0,
            signal_model="tradfi_us_v1")
        after_hours = datetime(2026, 7, 6, 21, 0, tzinfo=timezone.utc)
        with patch.object(server, "utc_now", return_value=after_hours), patch.object(server, "http_get_json", return_value=self.depth_book()):
            self.assertEqual(bot.open_from_signals([signal]), 1)
        signal.reject_reason = ""
        bot.get_market_exchange_symbols = lambda: {"TSLAUSDT": {**info, "underlyingType": "COMMODITY"}}
        with patch.object(server, "utc_now", return_value=after_hours):
            self.assertEqual(bot.open_from_signals([signal]), 0)


if __name__ == "__main__":
    unittest.main()
