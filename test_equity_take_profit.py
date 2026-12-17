import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import paper_dashboard_server as server


class RemovedFeatureCompatibilityTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text(
            '{"equity_take_profit_enabled": true, "previous_day_equity_usdt": 100, '
            '"equity_take_profit_usdt": 10, "max_daily_profit_enabled": true, '
            '"max_daily_profit_usdt": 1, "max_daily_loss_enabled": true, '
            '"max_daily_loss_usdt": 1, "high_pullback_short_enabled": true, '
            '"telegram_enabled": true, "daily_excel_report_enabled": true}',
            encoding="utf-8",
        )
        return server.PaperBot(config_path, state_path)

    def test_legacy_account_limits_do_not_close_positions_or_stop_scanning(self):
        bot = self.make_bot()
        bot.state["exchange_account_mode"] = bot.exchange_mode()
        bot.state["account_equity_usdt"] = 120.0
        bot.state["positions"] = [{"symbol": "BTCUSDT", "side": "LONG", "quantity": 0.01}]
        bot.exchange_close_position = lambda pos: self.fail("removed account TP must not close a position")
        bot.fetch_tickers = lambda: [{"symbol": "BTCUSDT", "lastPrice": "100"}]
        bot.update_signal_future_returns = lambda price_map: None
        bot.sync_exchange_state = lambda: None
        bot.build_signals = lambda tickers, open_symbols: []
        bot.record_signal_review_scan = lambda signals: None
        calls = []
        bot.open_from_signals = lambda signals: calls.append(len(signals)) or 0
        bot.scan_once()
        self.assertEqual(len(bot.state["positions"]), 1)
        self.assertEqual(calls, [0])

    def test_legacy_settings_are_not_exposed_in_active_config(self):
        bot = self.make_bot()
        for key in (
            "high_pullback_short_enabled", "equity_take_profit_enabled", "previous_day_equity_usdt",
            "equity_take_profit_usdt", "max_daily_profit_enabled", "max_daily_loss_enabled",
            "telegram_enabled", "daily_excel_report_enabled",
        ):
            self.assertNotIn(key, bot.config)

    def test_stats_cover_recorded_trades_instead_of_only_today(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "closed_at": "2020-01-01T00:00:00+00:00", "pnl_usdt": 5},
            {"symbol": "ETHUSDT", "closed_at": server.iso_now(), "pnl_usdt": -2},
        ]
        snapshot = bot.snapshot()
        self.assertEqual(snapshot["state"]["realized_pnl_usdt"], 3)
        self.assertEqual(snapshot["metrics"]["win_rate_pct"], 50)
        self.assertNotIn("daily_realized_pnl_usdt", snapshot["metrics"])

    def test_removed_high_pullback_signal_is_rejected_before_order(self):
        bot = self.make_bot()
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "high_pullback_short"
        bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
        bot.get_market_exchange_symbols = lambda: {signal.symbol: {"underlyingType": "COIN", "contractType": "PERPETUAL"}}
        bot.exchange_open_position = lambda *args: self.fail("removed pool must not submit an order")
        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("已移除", signal.reject_reason)


class RemovedAnalyzerCompatibilityTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text(
            '{"confirmation_mode":"analyzer","analyzer_min_confidence_pct":90,'
            '"analyzer_realtime_before_open":true,"pending_open_queue_enabled":true}',
            encoding="utf-8",
        )
        state_path.write_text(
            '{"pending_open_signals":{"OLDUSDT":{"queued_at":1,"signal":{}}},'
            '"analyzer_cache":{"OLDUSDT":{"direction":"做多","confidence":99}},'
            '"candidates":[{"symbol":"OLDUSDT","analyzer_direction":"做多",'
            '"analyzer_confidence_pct":95},{"symbol":"NEWUSDT",'
            '"analyzer_direction":"市场确认","analyzer_confidence_pct":70}]}',
            encoding="utf-8",
        )
        return server.PaperBot(config_path, state_path)

    def test_old_analyzer_settings_and_pending_orders_cannot_survive_upgrade(self):
        bot = self.make_bot()

        self.assertNotIn("confirmation_mode", bot.config)
        self.assertNotIn("analyzer_min_confidence_pct", bot.config)
        self.assertNotIn("analyzer_realtime_before_open", bot.config)
        self.assertNotIn("pending_open_queue_enabled", bot.config)
        self.assertNotIn("pending_open_signals", bot.state)
        self.assertNotIn("analyzer_cache", bot.state)
        self.assertEqual([row["symbol"] for row in bot.state["candidates"]], ["NEWUSDT"])

    def test_old_analyzer_mode_uses_market_confirmation_instead(self):
        bot = self.make_bot()
        bot.config["market_regime_filter_enabled"] = False
        bot.config["short_structure_confirmation_enabled"] = False
        bot.kline_short_metrics = lambda symbol, price, change: {
            "short_move": -2.0, "change_1h": -2.0, "change_4h": -4.0,
            "volume_ratio": 2.0, "trend": "down", "price": price, "enriched": True,
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0, "open_interest_24h_pct": -5.0,
            "open_interest_4h_pct": -4.0, "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.0, "long_short_ratio": 1.6,
            "volume_4h_ratio": 2.0, "taker_long_short_ratio": 0.8,
            "oi_volume_ratio": 0.1,
        }
        bot.market_confirmation_score = lambda *args: {"score": 2.0, "label": "不足", "reason": "量价不足"}
        bot.analyzer_confirmation = lambda *args: self.fail("旧分析器不能影响新信号")

        signals = bot.build_signals(
            [{"symbol": "DROPUSDT", "lastPrice": "91", "priceChangePercent": "-12", "quoteVolume": "50000000"}],
            set(),
        )

        self.assertEqual(len(signals), 1)
        self.assertIn("市场确认分", signals[0].reject_reason)
        self.assertEqual(signals[0].analyzer_confidence_pct, 20.0)


class HedgeModeCloseOrderTest(unittest.TestCase):
    def test_hedge_mode_close_order_omits_reduce_only(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text("{}", encoding="utf-8")
        bot = server.PaperBot(config_path, state_path)
        bot.position_mode_cache = {"mode": "hedge", "synced_at_ms": 9999999999999}
        calls = []
        bot.signed_exchange_request = lambda method, path, payload: calls.append((method, path, payload)) or {}

        bot.exchange_close_position({"symbol": "BTCUSDT", "side": "LONG", "quantity": 0.01})

        self.assertEqual(calls[0][1], "/fapi/v1/order")
        self.assertEqual(calls[0][2]["positionSide"], "LONG")
        self.assertNotIn("reduceOnly", calls[0][2])


class MarginTypeSettingTest(unittest.TestCase):
    def test_ensure_exchange_settings_uses_global_margin_type(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text('{"margin_type": "CROSSED"}', encoding="utf-8")
        bot = server.PaperBot(config_path, state_path)
        calls = []
        bot.signed_exchange_request = lambda method, path, payload: calls.append((method, path, payload)) or {}

        bot.ensure_exchange_settings("BTCUSDT", target_leverage=5)

        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "/fapi/v1/marginType")
        self.assertEqual(calls[0][2]["marginType"], "CROSSED")
        self.assertEqual(calls[1][1], "/fapi/v1/leverage")
        self.assertEqual(calls[1][2]["leverage"], 5)

    def test_pool_modes_inherit_global_when_missing_and_can_be_saved_separately(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        config_path.write_text('{"margin_type": "CROSSED"}', encoding="utf-8")
        bot = server.PaperBot(config_path, root / "state.json")
        self.assertEqual(bot.config["pre_start_margin_type"], "CROSSED")
        self.assertEqual(bot.config["old_rebound_short_margin_type"], "CROSSED")

        bot.update_settings({"pre_start_margin_type": "ISOLATED", "old_rebound_short_margin_type": "CROSSED"})
        self.assertEqual(bot.config["pre_start_margin_type"], "ISOLATED")
        self.assertEqual(bot.config["old_rebound_short_margin_type"], "CROSSED")
        self.assertEqual(bot.config["margin_type"], "CROSSED")

    def test_order_sets_each_pool_margin_type_before_entry(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        config_path.write_text(
            '{"margin_type": "ISOLATED", "pre_start_margin_type": "CROSSED", '
            '"old_rebound_short_margin_type": "ISOLATED"}', encoding="utf-8"
        )
        bot = server.PaperBot(config_path, root / "state.json")
        bot.get_available_balance = lambda: 100.0
        bot.exposure_pct = lambda extra_notional=0.0: 0.0
        calls = []

        def request(method, path, payload):
            calls.append((path, payload))
            return {}

        def order(method, path, payload, side):
            calls.append((path, payload))
            return {"orderId": "entry"} if path == "/fapi/v1/order" else {"algoId": "protection"}

        bot.signed_exchange_request = request
        bot.signed_exchange_request_position_aware = order
        symbol_info = {"filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
        ]}
        for mode, expected in (
            ("pre_start_long", "CROSSED"),
            ("old_rebound_short", "ISOLATED"),
            ("strong_momentum", "ISOLATED"),
        ):
            calls.clear()
            signal = ReverseOrdersTest().make_signal()
            signal.signal_mode = mode
            record = bot.exchange_open_position(signal, symbol_info)
            self.assertEqual(calls[0][0], "/fapi/v1/marginType")
            self.assertEqual(calls[0][1]["marginType"], expected)
            self.assertEqual(record["margin_type"], expected)

        bot.config["margin_type"] = "CROSSED"
        calls.clear()
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "old_rebound_short"
        bot.exchange_open_position(signal, symbol_info)
        self.assertEqual(calls[0][1]["marginType"], "ISOLATED")

    def test_rejected_margin_mode_stops_before_market_entry(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text('{"pre_start_margin_type": "CROSSED"}', encoding="utf-8")
        bot = server.PaperBot(root / "config.json", root / "state.json")
        bot.get_available_balance = lambda: 100.0
        bot.signed_exchange_request = lambda method, path, payload: (_ for _ in ()).throw(RuntimeError("mode rejected"))
        bot.signed_exchange_request_position_aware = lambda *_: self.fail("market order must not be sent")
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "pre_start_long"

        with self.assertRaisesRegex(RuntimeError, "mode rejected"):
            bot.exchange_open_position(signal, {"filters": []})


class ReverseOrdersTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text("{}", encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def make_signal(self) -> server.Signal:
        return server.Signal(
            symbol="BTCUSDT",
            side="LONG",
            score=8.0,
            price=100.0,
            quote_volume=50_000_000.0,
            change_24h_pct=10.0,
            change_4h_pct=2.0,
            change_1h_pct=1.0,
            short_move_pct=0.8,
            volume_ratio=2.0,
            open_interest_usdt=1_000_000.0,
            open_interest_24h_pct=5.0,
            open_interest_4h_pct=2.0,
            open_interest_1h_pct=1.0,
            funding_rate_pct=0.01,
            long_short_ratio=1.1,
            volume_4h_ratio=1.5,
            taker_long_short_ratio=1.1,
            oi_volume_ratio=0.2,
            signal_mode="strong_momentum",
            signal_heat_level="normal",
            market_regime_score=8.0,
            market_regime_label="正常",
            market_regime_reason="",
            risk_level="正常",
            analyzer_direction="市场确认",
            analyzer_confidence_pct=80.0,
            analyzer_reason="",
            trigger_reason="测试信号",
            reject_reason="",
            decision_summary="待开仓",
            decision_steps=[],
            priority="高",
        )

    def test_signal_review_updates_index_without_recreating_jsonl(self):
        bot = self.make_bot()
        signal = self.make_signal()
        scan_time = (server.utc_now() - server.timedelta(hours=5)).isoformat(timespec="seconds")
        bot.state["scan_count"] = 1
        bot.state["last_scan_at"] = scan_time
        review_state_path = bot.state_path.parent / "signal_review_state.json"
        review_log_path = bot.state_path.parent / "signal_review.jsonl"

        with patch.object(server, "SIGNAL_REVIEW_STATE_PATH", review_state_path), patch.object(
            server, "SIGNAL_REVIEW_PATH", review_log_path, create=True
        ):
            bot.record_signal_review_scan([signal])
            bot.mark_signal_review_opened(signal, {"entry_order_id": "order-1", "entry_price": 100})
            bot.mark_signal_review_closed(
                {"signal_review_id": "scan-1-BTCUSDT", "entry_order_id": "order-1"},
                {"close_reason": "止盈", "pnl_usdt": 2.0, "roi_pct": 20.0},
            )
            bot.update_signal_future_returns({"BTCUSDT": 90.0})

        review = server.load_json(review_state_path, {})["signals"]["scan-1-BTCUSDT"]
        self.assertTrue(review["opened"])
        self.assertTrue(review["closed"])
        self.assertAlmostEqual(review["future_return_240m_pct"], -10.0)
        self.assertFalse(review_log_path.exists())

    def test_reverse_orders_settings_are_independent_and_ignore_legacy_global(self):
        bot = self.make_bot()
        bot.config_path.write_text('{"reverse_orders_enabled": true}', encoding="utf-8")
        bot.config = bot.load_config()
        self.assertNotIn("reverse_orders_enabled", bot.config)
        self.assertEqual(bot.execution_side("SHORT", "old_rebound_short"), "SHORT")
        self.assertEqual(bot.execution_side("LONG", "pre_start_long"), "LONG")
        bot.update_settings({"old_rebound_short_reverse_orders_enabled": "true"})
        self.assertEqual(bot.execution_side("SHORT", "old_rebound_short"), "LONG")
        self.assertEqual(bot.execution_side("LONG", "pre_start_long"), "LONG")
        bot.update_settings({"pre_start_long_reverse_orders_enabled": "true",
                             "old_rebound_short_reverse_orders_enabled": "false"})
        bot.config = bot.load_config()
        self.assertEqual(bot.execution_side("SHORT", "old_rebound_short"), "SHORT")
        self.assertEqual(bot.execution_side("LONG", "pre_start_long"), "SHORT")
        for mode in ("strong_momentum", "tradfi_us_equity", "top_account_long"):
            self.assertEqual(bot.execution_side("LONG", mode), "LONG")

    def test_pre_start_without_reverse_keeps_market_order_and_long_protection(self):
        bot = self.make_bot()
        bot.config.update({"pre_start_stop_loss_roi_pct": 10, "pre_start_take_profit_roi_pct": 20})
        bot.get_available_balance = lambda: 100.0
        bot.ensure_exchange_settings = lambda symbol, target_leverage, target_margin_type=None: target_leverage
        bot.exposure_pct = lambda extra_notional=0.0: 0.0
        calls = []

        def submit(method, path, params, signal_side):
            calls.append((method, path, params, signal_side))
            if path == "/fapi/v1/order":
                return {"orderId": "entry-1"}
            return {"algoId": f"algo-{len(calls)}"}

        bot.signed_exchange_request_position_aware = submit
        signal = self.make_signal()
        signal.signal_mode = "pre_start_long"
        symbol_info = {
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001"},
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            ]
        }

        record = bot.exchange_open_position_with_sizing(
            signal,
            symbol_info,
            {"margin_usdt": 10.0, "target_leverage": 2, "tier": "fixed", "margin_multiplier": 1.0, "reason": "test"},
        )

        self.assertEqual((calls[0][2]["type"], calls[0][2]["side"], calls[0][3]), ("MARKET", "BUY", "LONG"))
        self.assertEqual(calls[1][2]["side"], "SELL")
        self.assertEqual(calls[2][2]["side"], "SELL")
        self.assertEqual(record["side"], "LONG")
        self.assertEqual(record["original_side"], "LONG")
        self.assertFalse(record["reverse_order"])
        self.assertAlmostEqual(float(record["stop_price"]), 95.0, delta=0.01)
        self.assertAlmostEqual(float(record["take_profit"]), 110.0, delta=0.01)


class PreStartProtectionRoiTest(unittest.TestCase):
    def make_bot(self, config: str = "{}") -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text(config, encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def prepare_order(self, bot: server.PaperBot):
        bot.get_available_balance = lambda: 100.0
        bot.ensure_exchange_settings = lambda symbol, target_leverage, target_margin_type=None: 4
        bot.exposure_pct = lambda extra_notional=0.0: 0.0
        calls = []
        def submit(method, path, params, side):
            calls.append((path, params, side))
            return {"orderId": "entry-1"} if path == "/fapi/v1/order" else {"algoId": f"algo-{len(calls)}"}
        bot.signed_exchange_request_position_aware = submit
        symbol_info = {"filters": [
            {"filterType": "LOT_SIZE", "stepSize": "0.001"},
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
        ]}
        return calls, symbol_info

    def test_protection_trigger_prices_default_to_mark_price(self):
        bot = self.make_bot()
        calls, info = self.prepare_order(bot)
        signal = ReverseOrdersTest().make_signal()

        bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 4})

        self.assertEqual(calls[1][1]["workingType"], "MARK_PRICE")
        self.assertEqual(calls[2][1]["workingType"], "MARK_PRICE")

    def test_protection_trigger_prices_are_independent_across_pools_and_accounts(self):
        for live_trading in (False, True):
            for signal_mode in ("pre_start_long", "old_rebound_short", "strong_volatility"):
                with self.subTest(live_trading=live_trading, signal_mode=signal_mode):
                    bot = self.make_bot()
                    bot.update_settings({
                        "stop_loss_trigger_price_type": "MARK_PRICE",
                        "take_profit_trigger_price_type": "CONTRACT_PRICE",
                    })
                    bot.config["live_trading_enabled"] = live_trading
                    calls, info = self.prepare_order(bot)
                    signal = ReverseOrdersTest().make_signal()
                    signal.signal_mode = signal_mode

                    bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 4})

                    self.assertEqual(calls[1][1]["workingType"], "MARK_PRICE")
                    self.assertEqual(calls[2][1]["workingType"], "CONTRACT_PRICE")
                    reloaded = server.PaperBot(bot.config_path, bot.state_path)
                    self.assertEqual(reloaded.config["take_profit_trigger_price_type"], "CONTRACT_PRICE")
                    self.assertEqual(reloaded.config["stop_loss_trigger_price_type"], "MARK_PRICE")

    def test_protection_trigger_prices_can_be_swapped(self):
        bot = self.make_bot()
        bot.update_settings({
            "stop_loss_trigger_price_type": "CONTRACT_PRICE",
            "take_profit_trigger_price_type": "MARK_PRICE",
        })
        calls, info = self.prepare_order(bot)

        bot.exchange_open_position_with_sizing(ReverseOrdersTest().make_signal(), info, {"margin_usdt": 5, "target_leverage": 4})

        self.assertEqual(calls[1][1]["workingType"], "CONTRACT_PRICE")
        self.assertEqual(calls[2][1]["workingType"], "MARK_PRICE")

    def test_protection_trigger_prices_are_snapshotted_for_each_new_order(self):
        bot = self.make_bot()
        bot.update_settings({
            "stop_loss_trigger_price_type": "MARK_PRICE",
            "take_profit_trigger_price_type": "CONTRACT_PRICE",
        })
        calls, info = self.prepare_order(bot)

        def submit(method, path, params, side):
            calls.append((path, params, side))
            if path == "/fapi/v1/order":
                return {"orderId": "entry-1"}
            if params["type"] == "STOP_MARKET":
                bot.config["stop_loss_trigger_price_type"] = "CONTRACT_PRICE"
                bot.config["take_profit_trigger_price_type"] = "MARK_PRICE"
            return {"algoId": f"algo-{len(calls)}"}

        bot.signed_exchange_request_position_aware = submit
        record = bot.exchange_open_position_with_sizing(
            ReverseOrdersTest().make_signal(), info, {"margin_usdt": 5, "target_leverage": 4}
        )

        self.assertEqual(calls[1][1]["workingType"], "MARK_PRICE")
        self.assertEqual(calls[2][1]["workingType"], "CONTRACT_PRICE")
        self.assertEqual(record["stop_loss_trigger_price_type"], "MARK_PRICE")
        self.assertEqual(record["take_profit_trigger_price_type"], "CONTRACT_PRICE")

    def test_legacy_config_inherits_current_global_roi_at_load(self):
        bot = self.make_bot('{"take_profit_roi_pct": 120, "stop_loss_roi_pct": 55}')
        self.assertEqual(bot.config["pre_start_take_profit_roi_pct"], 120)
        self.assertEqual(bot.config["pre_start_stop_loss_roi_pct"], 55)

    def test_pre_start_roi_can_be_saved_independently_of_global_settings(self):
        bot = self.make_bot('{"take_profit_roi_pct": 120, "stop_loss_roi_pct": 55}')
        bot.update_settings({"pre_start_take_profit_roi_pct": 65, "pre_start_stop_loss_roi_pct": 35})
        self.assertEqual(bot.config["pre_start_take_profit_roi_pct"], 65)
        self.assertEqual(bot.config["pre_start_stop_loss_roi_pct"], 35)
        self.assertEqual(bot.config["take_profit_roi_pct"], 120)
        self.assertEqual(bot.config["stop_loss_roi_pct"], 55)

    def test_pre_start_order_uses_its_own_roi_and_actual_leverage(self):
        bot = self.make_bot('{"take_profit_roi_pct": 120, "stop_loss_roi_pct": 55, "pre_start_take_profit_roi_pct": 80, "pre_start_stop_loss_roi_pct": 40}')
        calls, info = self.prepare_order(bot)
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "pre_start_long"
        record = bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 8})
        self.assertEqual(float(calls[1][1]["triggerPrice"]), 90.0)
        self.assertEqual(float(calls[2][1]["triggerPrice"]), 120.0)
        self.assertEqual(record["stop_loss_roi_pct"], 40)
        self.assertEqual(record["take_profit_roi_pct"], 80)
        self.assertEqual(record["leverage"], 4)

    def test_other_pool_still_uses_global_roi(self):
        bot = self.make_bot('{"take_profit_roi_pct": 120, "stop_loss_roi_pct": 55, "pre_start_take_profit_roi_pct": 80, "pre_start_stop_loss_roi_pct": 40}')
        calls, info = self.prepare_order(bot)
        signal = ReverseOrdersTest().make_signal()
        record = bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 8})
        self.assertEqual(float(calls[1][1]["triggerPrice"]), 86.25)
        self.assertEqual(float(calls[2][1]["triggerPrice"]), 130.0)
        self.assertNotIn("stop_loss_roi_pct", record)
        self.assertNotIn("take_profit_roi_pct", record)

    def test_pre_start_position_uses_order_snapshot_not_subsequent_global_settings(self):
        bot = self.make_bot('{"take_profit_roi_pct": 120, "stop_loss_roi_pct": 55, "pre_start_take_profit_roi_pct": 80, "pre_start_stop_loss_roi_pct": 40}')
        pos = {"symbol": "BTCUSDT", "side": "LONG", "entry_price": 100, "last_price": 100,
               "quantity": 0.05, "margin_usdt": 5, "signal_mode": "pre_start_long",
               "take_profit_roi_pct": 80, "stop_loss_roi_pct": 40}
        bot.state["positions"] = [pos]
        bot.config["pre_start_take_profit_roi_pct"] = 60
        bot.config["pre_start_stop_loss_roi_pct"] = 30
        closed = []
        bot.close_position = lambda p, price, reason: closed.append(reason)
        bot.refresh_positions({"BTCUSDT": 150})
        self.assertEqual(closed, [])
        bot.refresh_positions({"BTCUSDT": 190})
        self.assertEqual(closed, ["止盈平仓"])
        bot.state["positions"] = [pos]
        bot.refresh_positions({"BTCUSDT": 55})
        self.assertEqual(closed, ["止盈平仓", "止损平仓"])

    def test_exchange_position_sync_preserves_pre_start_roi_snapshot(self):
        bot = self.make_bot()
        bot.state["open_order_history"] = [{
            "symbol": "BTCUSDT", "side": "LONG", "time": server.iso_now(),
            "execution_mode": bot.exchange_mode(), "entry_order_id": "entry-1",
            "signal_mode": "pre_start_long", "take_profit_roi_pct": 80,
            "stop_loss_roi_pct": 40,
        }]
        bot.signed_exchange_request = lambda method, path, params=None: [{
            "symbol": "BTCUSDT", "positionAmt": "0.05", "entryPrice": "100", "markPrice": "101",
            "unRealizedProfit": "0.05", "isolatedMargin": "5", "leverage": "4", "updateTime": 0,
        }]
        bot.fetch_today_position_history = lambda history: []
        bot.get_account_balance_snapshot = lambda: {
            "equity_usdt": 100, "available_balance_usdt": 80, "wallet_balance_usdt": 100,
            "unrealized_pnl_usdt": 0.05,
        }
        bot.sync_exchange_state()
        position = bot.state["positions"][0]
        self.assertEqual(position["signal_mode"], "pre_start_long")
        self.assertEqual(position["take_profit_roi_pct"], 80)
        self.assertEqual(position["stop_loss_roi_pct"], 40)

    def test_pre_start_invalid_stop_trigger_rejected_before_entry(self):
        bot = self.make_bot('{"pre_start_stop_loss_roi_pct": 500}')
        calls, info = self.prepare_order(bot)
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "pre_start_long"
        with self.assertRaises(RuntimeError):
            bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 8})
        self.assertEqual(calls, [])

    def test_pre_start_stop_rounded_to_zero_is_rejected_before_entry(self):
        bot = self.make_bot('{"pre_start_stop_loss_roi_pct": 50}')
        calls, info = self.prepare_order(bot)
        bot.ensure_exchange_settings = lambda symbol, target_leverage, target_margin_type=None: 1
        info["filters"][1]["tickSize"] = "0.01"
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "pre_start_long"
        signal.price = 0.01
        with self.assertRaises(RuntimeError):
            bot.exchange_open_position_with_sizing(signal, info, {"margin_usdt": 5, "target_leverage": 1})
        self.assertEqual(calls, [])


class ClosedTradeCooldownTest(unittest.TestCase):
    def make_bot(self, take_profit_cooldown_enabled=True) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text(
            (
                '{"stop_loss_cooldown_enabled": true, '
                '"stop_loss_cooldown_minutes": 60, '
                f'"take_profit_cooldown_enabled": {str(take_profit_cooldown_enabled).lower()}'
                '}'
            ),
            encoding="utf-8",
        )
        return server.PaperBot(config_path, state_path)

    def test_profitable_close_trade_enters_cooldown_when_enabled(self):
        bot = self.make_bot(take_profit_cooldown_enabled=True)
        bot.state["trade_history"] = [
            {
                "symbol": "BTCUSDT",
                "closed_at": server.iso_now(),
                "close_reason": "take profit close",
                "pnl_usdt": 12.0,
                "roi_pct": 30.0,
            }
        ]

        reason = bot.stop_loss_cooldown_reason("BTCUSDT")

        self.assertTrue(reason)

    def test_profitable_close_trade_skips_cooldown_when_disabled(self):
        bot = self.make_bot(take_profit_cooldown_enabled=False)
        bot.state["trade_history"] = [
            {
                "symbol": "BTCUSDT",
                "closed_at": server.iso_now(),
                "close_reason": "take profit close",
                "pnl_usdt": 12.0,
                "roi_pct": 30.0,
            }
        ]

        reason = bot.stop_loss_cooldown_reason("BTCUSDT")

        self.assertEqual(reason, "")

    def test_losing_close_trade_still_enters_cooldown_when_take_profit_disabled(self):
        bot = self.make_bot(take_profit_cooldown_enabled=False)
        bot.state["trade_history"] = [
            {
                "symbol": "BTCUSDT",
                "closed_at": server.iso_now(),
                "close_reason": "stop loss close",
                "pnl_usdt": -5.0,
                "roi_pct": -12.0,
            }
        ]

        reason = bot.stop_loss_cooldown_reason("BTCUSDT")

        self.assertTrue(reason)

    def test_cooldown_minutes_can_be_updated_from_settings(self):
        bot = self.make_bot()

        bot.update_settings({"stop_loss_cooldown_minutes": 15})

        self.assertEqual(bot.config["stop_loss_cooldown_minutes"], 15)

    def test_cooldown_tracks_each_closed_position_side(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "SHORT", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        self.assertTrue(bot.stop_loss_cooldown_reason("BTCUSDT", "SHORT"))
        self.assertEqual(bot.stop_loss_cooldown_reason("BTCUSDT", "LONG"), "")
        self.assertEqual([row["side"] for row in bot.active_stop_loss_cooldowns()], ["SHORT"])
        bot.state["trade_history"].append(
            {"symbol": "BTCUSDT", "side": "LONG", "closed_at": server.iso_now(),
             "close_reason": "止盈平仓", "pnl_usdt": 2.0}
        )
        self.assertEqual({row["side"] for row in bot.active_stop_loss_cooldowns()}, {"LONG", "SHORT"})

    def test_legacy_close_without_side_cools_both_sides(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        self.assertTrue(bot.stop_loss_cooldown_reason("BTCUSDT", "LONG"))
        self.assertTrue(bot.stop_loss_cooldown_reason("BTCUSDT", "SHORT"))
        self.assertEqual(bot.active_stop_loss_cooldowns()[0]["side"], "BOTH")

    def test_manual_clear_only_releases_selected_side(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": side, "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0}
            for side in ("LONG", "SHORT")
        ]
        self.assertTrue(bot.clear_stop_loss_cooldown("BTCUSDT", "SHORT")["ok"])
        self.assertEqual(bot.stop_loss_cooldown_reason("BTCUSDT", "SHORT"), "")
        self.assertTrue(bot.stop_loss_cooldown_reason("BTCUSDT", "LONG"))

    def test_candidate_pool_keeps_opposite_side_and_excludes_dual_cooldown(self):
        bot = self.make_bot()
        bot.config.update({"pre_start_long_enabled": True, "old_rebound_short_enabled": True,
                           "pre_start_volume_auto_trade_enabled": True,
                           "shared_pool_max_candidates": 4})
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "SHORT", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        ticker = {"symbol": "BTCUSDT", "lastPrice": "10", "priceChangePercent": "8",
                  "quoteVolume": "50000000"}
        candidate = bot.build_candidate_pool([ticker])[0]
        self.assertEqual(candidate["signal_modes"], ["pre_start_long"])
        bot.update_settings({"old_rebound_short_reverse_orders_enabled": "true",
                             "pre_start_long_reverse_orders_enabled": "true"})
        self.assertEqual(bot.build_candidate_pool([ticker])[0]["signal_modes"], ["old_rebound_short"])
        bot.state["trade_history"].append(
            {"symbol": "BTCUSDT", "side": "LONG", "closed_at": server.iso_now(),
             "close_reason": "止盈平仓", "pnl_usdt": 2.0}
        )
        self.assertEqual(bot.build_candidate_pool([ticker]), [])

    def test_long_close_still_allows_old_rebound_short_candidate(self):
        bot = self.make_bot()
        bot.config.update({"pre_start_long_enabled": True, "old_rebound_short_enabled": True,
                           "pre_start_volume_auto_trade_enabled": True})
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "LONG", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        ticker = {"symbol": "BTCUSDT", "lastPrice": "10", "priceChangePercent": "8",
                  "quoteVolume": "50000000"}
        self.assertEqual(bot.build_candidate_pool([ticker])[0]["signal_modes"], ["old_rebound_short"])

    def test_expired_direction_does_not_keep_symbol_cooling(self):
        bot = self.make_bot()
        closed_at = (server.utc_now() - server.timedelta(minutes=61)).isoformat(timespec="seconds")
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": side, "closed_at": closed_at,
             "close_reason": "止损平仓", "pnl_usdt": -2.0}
            for side in ("LONG", "SHORT")
        ]
        self.assertEqual(bot.cooldown_sides_by_symbol(), {})

    def test_legacy_symbol_override_still_suppresses_previous_closes(self):
        bot = self.make_bot()
        closed_at = server.iso_now()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "SHORT", "closed_at": closed_at,
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        bot.state["stop_loss_cooldown_overrides"]["BTCUSDT"] = server.parse_time_ms(closed_at)
        self.assertEqual(bot.stop_loss_cooldown_reason("BTCUSDT", "SHORT"), "")

    def test_zero_change_watchlist_uses_long_cooldown(self):
        bot = self.make_bot()
        bot.config["manual_watchlist"] = ["BTCUSDT"]
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "LONG", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        ticker = {"symbol": "BTCUSDT", "lastPrice": "10", "priceChangePercent": "0",
                  "quoteVolume": "1000000"}
        self.assertEqual(bot.build_candidate_pool([ticker]), [])

    def test_reverse_order_cooldown_checks_actual_order_side(self):
        bot = self.make_bot()
        bot.config.update({"pre_start_long_enabled": True, "pre_start_volume_auto_trade_enabled": True,
                           "pre_start_long_reverse_orders_enabled": True})
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "SHORT", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "pre_start_long"
        signal.signal_model = "sustained_volume_v1"
        bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
        bot.get_market_exchange_symbols = lambda: {signal.symbol: {
            "underlyingType": "COIN", "contractType": "PERPETUAL"}}
        bot.exchange_open_position = lambda *_: self.fail("cooling actual short reached order")
        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("冷静期", signal.reject_reason)

    def test_opposite_direction_can_open_while_short_is_cooling(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "SHORT", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        signal = ReverseOrdersTest().make_signal()
        bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
        bot.get_market_exchange_symbols = lambda: {signal.symbol: {
            "underlyingType": "COIN", "contractType": "PERPETUAL"}}
        bot.exchange_open_position = lambda *_: {"entry_order_id": "1", "side": "LONG", "margin_usdt": 3.0}
        bot.mark_signal_review_opened = lambda *_: None
        bot.publish_square_open_position_async = lambda *_: None
        self.assertEqual(bot.open_from_signals([signal]), 1)

    def test_strong_signal_selects_non_cooling_direction(self):
        bot = self.make_bot()
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "side": "LONG", "closed_at": server.iso_now(),
             "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]
        bot.score_side = lambda side, *_: (10.0, "test") if side == "LONG" else (8.0, "test")
        metrics = {"price": 10.0, "short_move": -1.0, "change_1h": -1.0,
                   "change_4h": -1.0, "volume_ratio": 2.0, "trend": "neutral"}
        bot.kline_short_metrics = lambda *args, **kwargs: metrics
        bot.fetch_signal_market_stats = lambda *args: {
            "funding_rate_pct": 0.0, "open_interest_24h_pct": 0.0,
            "open_interest_4h_pct": 0.0, "open_interest_1h_pct": 0.0,
            "open_interest_usdt": 1.0, "long_short_ratio": 1.0,
            "volume_4h_ratio": 1.0, "taker_long_short_ratio": 1.0, "oi_volume_ratio": 0.0,
        }
        bot.market_confirmation_score = lambda *args: {"score": 10.0, "label": "test", "reason": "test"}
        bot.config.update({"market_regime_filter_enabled": False,
                           "long_structure_confirmation_enabled": False,
                           "short_structure_confirmation_enabled": False})
        ticker = {"symbol": "BTCUSDT", "lastPrice": "10", "quoteVolume": "50000000",
                  "priceChangePercent": "-12"}
        candidate = {"item": ticker, "signal_mode": "strong_momentum"}
        regime = {"score": 10.0, "label": "test", "reason": ""}
        signal = bot.build_signals([ticker], set(), candidate, (regime, regime))[0]
        self.assertEqual(signal.side, "SHORT")


class MarketScanTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text('{"market_base_url": "https://fapi.binance.com"}', encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def test_strong_long_floor_preserves_zero_across_repeated_saves(self):
        bot = self.make_bot()
        key = "strong_long_24h_min_change_pct"
        bot.update_settings({key: "0"})
        bot.update_settings({key: str(bot.load_config()[key])})
        self.assertEqual(bot.load_config()[key], 0)

    def test_fetch_tickers_only_returns_coin_contracts_and_keeps_existing_position_quotes(self):
        bot = self.make_bot()
        bot.state["positions"] = [{"symbol": "AAPLUSDT"}]
        bot.config["pre_start_long_enabled"] = True
        bot.config["old_rebound_short_enabled"] = True
        ticker_payload = [
            {"symbol": "BTCUSDT", "lastPrice": "100", "priceChangePercent": "10", "quoteVolume": "50000000"},
            {"symbol": "AAPLUSDT", "lastPrice": "200", "priceChangePercent": "10", "quoteVolume": "50000000"},
            {"symbol": "0700USDT", "lastPrice": "300", "priceChangePercent": "10", "quoteVolume": "50000000"},
            {"symbol": "UNKNOWNUSDT", "lastPrice": "400", "priceChangePercent": "10", "quoteVolume": "50000000"},
        ]
        exchange_info = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "quoteAsset": "USDT", "underlyingType": "COIN", "contractType": "PERPETUAL"},
            {"symbol": "AAPLUSDT", "status": "TRADING", "quoteAsset": "USDT", "underlyingType": "EQUITY", "contractType": "TRADIFI_PERPETUAL"},
            {"symbol": "0700USDT", "status": "TRADING", "quoteAsset": "USDT", "underlyingType": "HK_EQUITY", "contractType": "TRADIFI_PERPETUAL"},
            {"symbol": "STOCKLIKEUSDT", "status": "TRADING", "quoteAsset": "USDT", "underlyingType": "COIN", "underlyingSubType": ["TradFi"], "contractType": "TRADIFI_PERPETUAL"},
            {"symbol": "MISSINGTYPEUSDT", "status": "TRADING", "quoteAsset": "USDT", "contractType": "PERPETUAL"},
        ]}

        with patch.object(server, "http_get_json", side_effect=[ticker_payload, exchange_info]):
            tickers = bot.fetch_tickers()

        self.assertEqual({item["symbol"] for item in tickers}, {"BTCUSDT", "AAPLUSDT"})
        self.assertEqual(bot.crypto_symbols, {"BTCUSDT"})
        self.assertEqual([row["item"]["symbol"] for row in bot.build_candidate_pool(tickers)], ["BTCUSDT"])

    def test_fetch_tickers_fails_closed_when_contract_classification_is_unavailable(self):
        bot = self.make_bot()
        bot.state["positions"] = [{"symbol": "AAPLUSDT"}]

        with patch.object(server, "http_get_json", side_effect=[
            [{"symbol": "BTCUSDT", "lastPrice": "100"}, {"symbol": "AAPLUSDT", "lastPrice": "200"}],
            RuntimeError("exchangeInfo unavailable"),
        ]):
            tickers = bot.fetch_tickers()

        self.assertEqual([item["symbol"] for item in tickers], ["AAPLUSDT"])
        self.assertFalse(tickers[0]["_crypto_candidate_allowed"])
        self.assertIn("exchangeInfo unavailable", bot.crypto_classification_error)

    def test_fetch_tickers_scan_failure_does_not_build_or_open_signals(self):
        bot = self.make_bot()
        bot.state["positions"] = [{"symbol": "AAPLUSDT", "last_price": 100.0}]
        bot.update_signal_future_returns = lambda price_map: None
        bot.sync_exchange_state = lambda: None
        bot.build_signals = lambda tickers, open_symbols: self.fail("signals must not be built without contract classification")
        bot.open_from_signals = lambda signals: self.fail("orders must not be opened without contract classification")

        with patch.object(server, "http_get_json", side_effect=[
            [{"symbol": "AAPLUSDT", "lastPrice": "200"}],
            RuntimeError("metadata timeout"),
        ]):
            bot.scan_once()

        self.assertEqual(bot.state["market_source"], "binance_public")
        self.assertIn("metadata timeout", bot.state["last_error"])
        self.assertEqual(bot.state["positions"][0]["last_price"], 200.0)

    def test_open_from_signals_rejects_non_crypto_contract_as_final_guard(self):
        bot = self.make_bot()
        bot.get_exchange_symbols = lambda: {
            "AAPLUSDT": {
                "symbol": "AAPLUSDT",
                "status": "TRADING",
                "quoteAsset": "USDT",
                "underlyingType": "EQUITY",
                "contractType": "TRADIFI_PERPETUAL",
            }
        }
        bot.get_market_exchange_symbols = bot.get_exchange_symbols
        bot.exchange_open_position = lambda signal, symbol_info: self.fail("stock contract must not reach exchange order")
        signal = ReverseOrdersTest().make_signal()
        signal.symbol = "AAPLUSDT"

        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("非加密货币合约", signal.reject_reason)

class LongStructureConfirmationTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text('{"long_structure_min_score": 2.5}', encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def test_broken_long_structure_fails_threshold(self):
        bot = self.make_bot()

        result = bot.long_structure_confirmation(
            change_4h=-2.0,
            change_1h=-1.5,
            short_move=-1.8,
            trend="down",
            volume_ratio=2.0,
            stats={"taker_long_short_ratio": 0.88, "open_interest_1h_pct": -15.0},
        )

        self.assertFalse(result["passed"])
        self.assertLess(result["score"], 2.5)

    def test_healthy_long_structure_passes_threshold(self):
        bot = self.make_bot()

        result = bot.long_structure_confirmation(
            change_4h=4.0,
            change_1h=2.0,
            short_move=1.5,
            trend="up",
            volume_ratio=2.0,
            stats={"taker_long_short_ratio": 1.12, "open_interest_1h_pct": 5.0},
        )

        self.assertTrue(result["passed"])
        self.assertGreaterEqual(result["score"], 2.5)

    def test_short_structure_uses_configured_threshold(self):
        bot = self.make_bot()
        bot.config["short_structure_min_score"] = 5.0

        result = bot.short_structure_confirmation(
            change_4h=-2.0,
            change_1h=-2.0,
            short_move=-1.8,
            trend="down",
            volume_ratio=2.0,
            stats={
                "taker_long_short_ratio": 1.0,
                "open_interest_1h_pct": -2.0,
                "long_short_ratio": 1.0,
            },
        )

        self.assertLess(result["score"], 5.0)
        self.assertFalse(result["passed"])

    def test_short_structure_threshold_can_be_updated_from_settings(self):
        bot = self.make_bot()

        bot.update_settings({"short_structure_min_score": 4.8})

        self.assertEqual(bot.config["short_structure_min_score"], 4.8)

    def test_short_structure_confirmation_toggle_can_be_updated_from_settings(self):
        bot = self.make_bot()

        bot.update_settings({"short_structure_confirmation_enabled": "false"})

        self.assertFalse(bot.config["short_structure_confirmation_enabled"])

    def test_pre_start_settings_can_be_updated(self):
        bot = self.make_bot()

        bot.update_settings(
            {
                "pre_start_long_enabled": "true",
                "shared_pool_max_candidates": 6,
                "pre_start_24h_min_pct": 2.0,
                "pre_start_market_confirm_min_score": 6.8,
            }
        )

        self.assertTrue(bot.config["pre_start_long_enabled"])
        self.assertEqual(bot.config["shared_pool_max_candidates"], 6)
        self.assertEqual(bot.config["pre_start_24h_min_pct"], 2.0)
        self.assertEqual(bot.config["pre_start_market_confirm_min_score"], 6.8)

    def test_old_rebound_short_settings_can_be_updated(self):
        bot = self.make_bot()

        bot.update_settings(
            {
                "old_rebound_short_enabled": "true",
                "shared_pool_max_candidates": 5,
                "shared_pool_24h_min_pct": 8.0,
                "old_rebound_short_confirm_min_score": 6.9,
            }
        )

        self.assertTrue(bot.config["old_rebound_short_enabled"])
        self.assertEqual(bot.config["shared_pool_max_candidates"], 5)
        self.assertEqual(bot.config["shared_pool_24h_min_pct"], 8.0)
        self.assertEqual(bot.config["old_rebound_short_confirm_min_score"], 6.9)

    def test_old_rebound_15m_drop_limit_changes_latest_candle_rejection(self):
        bot = self.make_bot()
        bot.config["old_rebound_short_15m_min_pct"] = -3.0
        klines = [[0, "0", "0", str(close * .999), str(close), "0", 0, "1000"]
                  for close in [100.0] * 29 + [96.0]]
        metrics = {"closed_15m_count": 30, "closed_1h_count": 30,
                   "price": 96.0, "closed_15m_previous_low": 99.0,
                   "trend_1h": "neutral"}
        reason = lambda: bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -4.0, -4.0, 1.1, "down", metrics,
            high_24h=100, low_24h=90, current_price=96)
        self.assertIn("15m", reason())

        bot.update_settings({"old_rebound_short_15m_min_pct": "-5.0"})
        self.assertEqual(bot.config["old_rebound_short_15m_min_pct"], -5.0)
        self.assertEqual(reason(), "")
        bot.fetch_klines_interval = lambda symbol, interval, limit: (
            klines if interval == "15m" else
            [[0, "0", "0", "99", "100", "0", 0, "1000"] for _ in range(30)]
        )
        enriched = bot.kline_short_metrics("OLDUSDT", 96, 10, old_rebound=True)
        self.assertEqual(enriched["short_move"], -4.0)
        self.assertNotIn("old_rebound_shock", enriched)

        for value in ("-51", "1", "nan"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bot.update_settings({"old_rebound_short_15m_min_pct": value})
            self.assertEqual(bot.config["old_rebound_short_15m_min_pct"], -5.0)


class DirectionalVolumeConfirmationTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text("{}", encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def base_stats(self, taker_ratio: float, volume_1h_ratio: float = 1.2) -> dict[str, float]:
        return {
            "funding_rate_pct": 0.0,
            "open_interest_1h_pct": 8.0,
            "open_interest_24h_pct": 20.0,
            "long_short_ratio": 1.2,
            "taker_long_short_ratio": taker_ratio,
            "volume_1h_ratio": volume_1h_ratio,
        }

    def test_market_confirmation_rejects_long_volume_when_taker_is_selling(self):
        bot = self.make_bot()

        result = bot.market_confirmation_score(
            "LONG",
            "strong_momentum",
            change_24h=8.0,
            change_4h=2.0,
            change_1h=2.0,
            short_move=1.0,
            volume_ratio=2.0,
            trend="up",
            stats=self.base_stats(taker_ratio=0.88),
        )

        self.assertLess(result["score"], 6.0)

    def test_market_confirmation_rewards_long_volume_when_taker_and_1h_volume_align(self):
        bot = self.make_bot()

        result = bot.market_confirmation_score(
            "LONG",
            "strong_momentum",
            change_24h=8.0,
            change_4h=2.0,
            change_1h=2.0,
            short_move=1.0,
            volume_ratio=2.0,
            trend="up",
            stats=self.base_stats(taker_ratio=1.12, volume_1h_ratio=1.2),
        )

        self.assertGreaterEqual(result["score"], 7.0)

    def test_short_structure_only_rewards_volume_when_taker_is_selling(self):
        bot = self.make_bot()

        selling = bot.short_structure_confirmation(
            change_4h=-2.0,
            change_1h=-2.0,
            short_move=-1.8,
            trend="down",
            volume_ratio=2.0,
            stats={
                "taker_long_short_ratio": 0.88,
                "open_interest_1h_pct": 5.0,
                "long_short_ratio": 1.6,
            },
        )
        buying = bot.short_structure_confirmation(
            change_4h=-2.0,
            change_1h=-2.0,
            short_move=-1.8,
            trend="down",
            volume_ratio=2.0,
            stats={
                "taker_long_short_ratio": 1.12,
                "open_interest_1h_pct": 5.0,
                "long_short_ratio": 1.6,
            },
        )

        self.assertGreater(selling["score"] - buying["score"], 2.0)


class KlineShortMetricsTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text('{"max_kline_enriched_candidates": 2}', encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def test_old_rebound_24h_low_distance_can_be_configured_and_disabled(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        bot.update_settings({"old_rebound_short_min_low_distance_pct": 10})
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=9.2, current_price=10.0)
        self.assertIn("24h低点", reason)
        self.assertEqual(bot.config["old_rebound_short_min_low_distance_pct"], 10)
        bot.update_settings({"old_rebound_short_min_low_distance_pct": 0})
        self.assertEqual(bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=10.0, current_price=10.0), "")

    def test_old_rebound_kline_filter_does_not_fetch_daily_history(self):
        bot = self.make_bot()
        bot.fetch_klines_interval = lambda *_: self.fail("daily history must not be requested")
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "price": 10.0, "closed_15m_previous_low": 10.1,
                   "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=8.0, current_price=10.0)
        self.assertEqual(reason, "")

    def test_removed_old_rebound_history_setting_is_ignored(self):
        bot = self.make_bot()
        bot.config_path.write_text('{"old_rebound_short_min_history_days": 365}', encoding="utf-8")
        reloaded = server.PaperBot(bot.config_path, bot.state_path)
        self.assertNotIn("old_rebound_short_min_history_days", reloaded.config)
        reloaded.update_settings({"old_rebound_short_min_history_days": 10})
        self.assertNotIn("old_rebound_short_min_history_days", reloaded.config)

    def kline(self, close: float, quote_volume: float = 1000.0, close_time: int = 0) -> list[object]:
        return [0, "0", "0", "0", str(close), "0", close_time, str(quote_volume)]

    def rebound_klines(self, closes: list[float]) -> list[list[object]]:
        return [[0, "0", "0", str(close * 0.999), str(close), "0", 0, "1000"]
                for close in closes]

    def test_old_rebound_only_latest_closed_15m_drop_blocks_entry(self):
        bot = self.make_bot()
        bot.config["old_rebound_short_15m_min_pct"] = -5.0
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "price": 90.0, "closed_15m_previous_low": 91.0,
                   "trend_1h": "down",
                   "old_rebound_shock": {"status": "waiting", "reason": "历史急跌"}}
        def reject(move):
            return bot.old_rebound_short_kline_reject_reason(
                "OLDUSDT", move, -15.3, 1.1, "down", metrics,
                high_24h=110.0, low_24h=80.0, current_price=90.0)
        self.assertEqual(reject(-1.0), "")
        self.assertIn("15m", reject(-5.1))

    def test_old_rebound_old_drop_limits_are_not_active_settings(self):
        bot = self.make_bot()
        self.assertEqual(bot.config["old_rebound_short_15m_min_pct"], -5.0)
        bot.config_path.write_text(
            '{"old_rebound_short_1h_min_pct": -6, "old_rebound_short_2h_min_pct": -8}',
            encoding="utf-8",
        )
        reloaded = server.PaperBot(bot.config_path, bot.state_path)
        self.assertNotIn("old_rebound_short_1h_min_pct", reloaded.config)
        self.assertNotIn("old_rebound_short_2h_min_pct", reloaded.config)

    def test_old_rebound_previous_shock_does_not_block_current_mild_break(self):
        bot = self.make_bot()
        closes = [100.0] * 35 + [90, 94, 93, 92, 91]
        bot.fetch_klines_interval = lambda symbol, interval, limit: (
            self.rebound_klines(closes) if interval == "15m" else self.rebound_klines([100] * 30))
        metrics = bot.kline_short_metrics("OLDUSDT", 91, 10, old_rebound=True)
        self.assertAlmostEqual(metrics["short_move"], (91 / 92 - 1) * 100)
        self.assertNotIn("old_rebound_shock", metrics)
        self.assertEqual(bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", metrics["short_move"], -15.3, 1.1, "down", metrics,
            high_24h=110, low_24h=80, current_price=91), "")

    def test_old_rebound_unclosed_15m_does_not_set_main_drop(self):
        bot = self.make_bot()
        future = int(server.time.time() * 1000) + 60_000
        closes = [100.0] * 35 + [90, 94, 93, 92, 91]
        live_drop = self.rebound_klines([86])[0]
        live_drop[6] = future
        bot.fetch_klines_interval = lambda symbol, interval, limit: (
            self.rebound_klines(closes) + [live_drop] if interval == "15m"
            else self.rebound_klines([100] * 30))
        metrics = bot.kline_short_metrics("OLDUSDT", 91, 10, old_rebound=True)
        self.assertEqual(metrics["price"], 91)
        self.assertAlmostEqual(metrics["short_move"], (91 / 92 - 1) * 100)
        self.assertLess(metrics["live_short_move"], -5)

    def test_old_rebound_requests_enough_closed_1h_bars_and_keeps_separate_trends(self):
        bot = self.make_bot()
        bot.config["kline_1h_limit"] = 8
        calls = []
        future = int(server.time.time() * 1000) + 60_000

        def fetch(symbol, interval, limit):
            calls.append((interval, limit))
            if interval == "1h":
                return [self.kline(120 - i) for i in range(30)] + [self.kline(99, close_time=future)]
            return [self.kline(100 + i * .2) for i in range(40)] + [self.kline(109, close_time=future)]

        bot.fetch_klines_interval = fetch
        metrics = bot.kline_short_metrics("OLDUSDT", 100, 12, old_rebound=True)
        self.assertGreaterEqual(dict(calls)["1h"], 31)
        self.assertEqual(metrics["closed_1h_count"], 30)
        self.assertEqual(metrics["trend_1h"], "down")
        self.assertEqual(metrics["trend_15m"], "up")

    def test_old_rebound_flat_candle_needs_closed_15m_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_15m": "neutral", "trend_1h": "neutral", "closed_15m_previous_low": 9.8,
                   "price": 10.0}
        reason = bot.old_rebound_short_kline_reject_reason("OLDUSDT", 0.0, -0.2, 1.1, "neutral", metrics)
        self.assertIn("15m", reason)
        self.assertIn("转弱", reason)

    def test_old_rebound_no_1h_klines_does_not_use_24h_fallback(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 0, "price": 10,
                   "closed_15m_previous_low": 11}
        reason = bot.old_rebound_short_kline_reject_reason("OLDUSDT", -1, -1, 1.1, "down", metrics)
        self.assertIn("1h", reason)
        self.assertIn("不足", reason)

    def test_old_rebound_rejects_latest_15m_waterfall_but_allows_fresh_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30, "trend_15m": "down",
                   "trend_1h": "neutral", "closed_15m_previous_low": 10.1, "price": 10.0}
        def reason(move15, move1h, price=10, high=12, low=8):
            return bot.old_rebound_short_kline_reject_reason(
                "OLDUSDT", move15, move1h, 1.1, "down", {**metrics, "price": price},
                high_24h=high, low_24h=low)
        self.assertEqual(reason(-0.8, -1), "")
        self.assertIn("追空", reason(-5.1, -1))
        self.assertEqual(reason(-0.8, -9), "")
        self.assertIn("24h高点", reason(-0.8, -1, high=20))
        self.assertIn("24h低点", reason(-0.8, -1, low=9.9))

    def test_old_rebound_uses_real_closed_lows_for_break_check(self):
        bot = self.make_bot()
        future = int(server.time.time() * 1000) + 60_000
        def candle(close, low, close_time=0):
            return [0, "0", "0", str(low), str(close), "0", close_time, "1000"]
        def fetch(symbol, interval, limit):
            if interval == "15m":
                return [candle(10.5, 10.2) for _ in range(36)] + [
                    candle(10.4, 10.2), candle(10.3, 10.15), candle(10.2, 10.1),
                    candle(10.0, 9.9), candle(9.95, 9.8, future)]
            return [candle(10.5, 10.2) for _ in range(30)] + [candle(10.5, 10.2, future)]
        bot.fetch_klines_interval = fetch
        metrics = bot.kline_short_metrics("OLDUSDT", 10, 10, old_rebound=True)
        self.assertEqual(metrics["closed_15m_previous_low"], 10.1)
        self.assertEqual(metrics["closed_15m_count"], 40)
        self.assertEqual(bot.old_rebound_short_kline_reject_reason("OLDUSDT", metrics["short_move"], 0, 1, metrics["trend"], metrics), "")

    def test_old_rebound_checks_live_ticker_location_not_only_closed_price(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=8.0, current_price=8.2)
        self.assertIn("24h低点", reason)

    def test_old_rebound_requires_valid_24h_high_and_low(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics, high_24h=12.0, low_24h=0.0)
        self.assertIn("24h", reason)
        self.assertIn("缺失", reason)
        no_extremes = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics, current_price=10.0)
        self.assertIn("24h", no_extremes)

    def test_old_rebound_rejects_ticker_reclaim_after_closed_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=8.0, current_price=10.2)
        self.assertIn("站回破位线", reason)

    def test_old_rebound_requires_closed_down_candle_even_if_low_comparison_passes(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", 0.1, -1.0, 1.1, "down", metrics)
        self.assertIn("15m", reason)
        self.assertIn("转弱", reason)

    def test_old_rebound_first_closed_candle_can_break_but_does_not_wait_for_retest(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=8.0, current_price=10.0)
        self.assertEqual(reason, "")

    def test_old_rebound_rejects_live_waterfall_after_mild_closed_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "closed_15m_previous_low": 10.1, "price": 10.0, "trend_1h": "neutral"}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, -1.0, 1.1, "down", metrics,
            high_24h=12.0, low_24h=8.0, current_price=9.49)
        self.assertIn("实时", reason)
        self.assertIn("追空", reason)

    def test_old_rebound_upward_1h_trend_and_live_reclaim_block_entry(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_15m": "down", "trend_1h": "up", "closed_15m_previous_low": 10.1,
                   "price": 10.0}
        reason = bot.old_rebound_short_kline_reject_reason("OLDUSDT", -0.8, -1, 1.1, "neutral", metrics)
        self.assertIn("1h", reason)
        self.assertIn("上行", reason)
        metrics["trend_1h"] = "neutral"
        metrics["live_short_move"] = 2.0
        reason = bot.old_rebound_short_kline_reject_reason("OLDUSDT", -0.8, -1, 1.1, "neutral", metrics)
        self.assertIn("反抽", reason)

    def test_old_rebound_early_1h_weakness_requires_closed_15m_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_15m": "down", "trend_1h": "neutral",
                   "closed_15m_previous_low": 10.1, "price": 10.0,
                   "live_short_move": -0.7, "live_change_1h": -2.6}

        def reject():
            return bot.old_rebound_short_kline_reject_reason(
                "OLDUSDT", -0.8, 0.9, 1.1, "down", metrics,
                high_24h=12, low_24h=8, current_price=10)

        self.assertEqual(reject(), "")
        metrics["closed_15m_previous_low"] = 9.9
        self.assertIn("15m未确认破位", reject())
        metrics["closed_15m_previous_low"] = 10.1
        metrics["live_short_move"] = 1.1
        self.assertIn("实时反抽", reject())

    def test_old_rebound_early_1h_weakness_rejects_weak_live_or_strong_closed_uptrend(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_15m": "down", "trend_1h": "neutral",
                   "closed_15m_previous_low": 10.1, "price": 10.0,
                   "live_short_move": -0.7, "live_change_1h": -0.5}

        def reject(closed_move):
            return bot.old_rebound_short_kline_reject_reason(
                "OLDUSDT", -0.8, closed_move, 1.1, "down", metrics,
                high_24h=12, low_24h=8, current_price=10)

        self.assertIn("1h未转弱", reject(0.9))
        metrics["live_change_1h"] = -3.0
        self.assertIn("1h未转弱", reject(2.0))
        metrics["trend_1h"] = "up"
        self.assertIn("1h", reject(0.9))

    def test_old_rebound_early_1h_weakness_contributes_partial_confirmation(self):
        bot = self.make_bot()
        stats = {"taker_long_short_ratio": 0.88, "open_interest_1h_pct": 2.0,
                 "funding_rate_pct": 0.03, "long_short_ratio": 1.8}
        live = {"live_short_move": -0.7, "live_change_1h": -2.6, "trend_1h": "neutral"}
        early = bot.old_rebound_short_confirmation_score(
            18.0, 0.9, -0.8, 2.0, "down", stats, live, "OLDUSDT")
        closed = bot.old_rebound_short_confirmation_score(
            18.0, -0.8, -0.8, 2.0, "down", stats, live, "OLDUSDT")

        self.assertIn("1h实时转弱", early["reason"])
        self.assertGreaterEqual(early["score"], bot.config["old_rebound_short_confirm_min_score"])
        self.assertLess(early["score"], closed["score"])

    def test_old_rebound_uptrend_early_path_needs_closed_15m_lower_highs_and_break(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_1h": "up", "closed_15m_lower_highs": True,
                   "closed_15m_previous_low": 10.1, "price": 10.0,
                   "live_short_move": -0.7, "live_change_1h": -2.6}

        def reject():
            return bot.old_rebound_short_kline_reject_reason(
                "OLDUSDT", -0.8, 0.9, 1.2, "up", metrics,
                high_24h=12, low_24h=8, current_price=10)

        self.assertEqual(reject(), "")
        metrics["closed_15m_lower_highs"] = False
        self.assertIn("15m未形成连续更低高点", reject())
        metrics["closed_15m_lower_highs"] = True
        metrics["closed_15m_previous_low"] = 9.9
        self.assertIn("15m未确认破位", reject())
        metrics["closed_15m_previous_low"] = 10.1
        metrics["live_short_move"] = 1.1
        self.assertIn("实时反抽", reject())

    def test_old_rebound_uptrend_early_path_rejects_weak_live_1h(self):
        bot = self.make_bot()
        metrics = {"closed_15m_count": 40, "closed_1h_count": 30,
                   "trend_1h": "up", "closed_15m_lower_highs": True,
                   "closed_15m_previous_low": 10.1, "price": 10.0,
                   "live_short_move": -0.7, "live_change_1h": -0.8}
        reason = bot.old_rebound_short_kline_reject_reason(
            "OLDUSDT", -0.8, 0.9, 1.2, "up", metrics,
            high_24h=12, low_24h=8, current_price=10)
        self.assertIn("1h", reason)

    def test_old_rebound_lower_highs_come_only_from_closed_15m_candles(self):
        bot = self.make_bot()
        future = int(server.time.time() * 1000) + 60_000
        closed = [[0, "10", "11", "9.5", "10", "0", 0, "1000"] for _ in range(27)]
        closed.extend([
            [0, "10", "10.9", "10.1", "10.4", "0", 0, "1000"],
            [0, "10", "10.7", "10.1", "10.3", "0", 0, "1000"],
            [0, "10", "10.5", "10.1", "10.2", "0", 0, "1000"],
            [0, "10", "10.3", "9.9", "10.0", "0", 0, "1000"],
        ])
        live = [0, "10", "12", "9.8", "9.9", "0", future, "1000"]
        bot.fetch_klines_interval = lambda symbol, interval, limit: (
            closed + [live] if interval == "15m" else
            [[0, "10", "11", "9", "10", "0", 0, "1000"] for _ in range(30)])

        metrics = bot.kline_short_metrics("OLDUSDT", 10, 10, old_rebound=True)
        self.assertTrue(metrics["closed_15m_lower_highs"])
        self.assertEqual(metrics["closed_15m_previous_low"], 10.1)
        closed[-2][2] = "10.8"
        metrics = bot.kline_short_metrics("OLDUSDT", 10, 10, old_rebound=True)
        self.assertFalse(metrics["closed_15m_lower_highs"])

    def test_old_rebound_uptrend_early_path_requires_real_taker_and_oi(self):
        bot = self.make_bot()
        stats = {"taker_long_short_ratio": 0.8, "open_interest_1h_pct": 1.0,
                 "funding_rate_pct": 0.01, "long_short_ratio": 1.8}
        self.assertIn("真实", bot.old_rebound_short_market_stats_reject_reason(
            stats, early_uptrend=True))
        stats["taker_ratio_available"] = True
        self.assertIn("真实", bot.old_rebound_short_market_stats_reject_reason(
            stats, early_uptrend=True))
        stats["open_interest_1h_available"] = True
        self.assertEqual(bot.old_rebound_short_market_stats_reject_reason(
            stats, early_uptrend=True), "")

    def test_old_rebound_uptrend_early_path_gets_partial_confirmation(self):
        bot = self.make_bot()
        stats = {"taker_long_short_ratio": 0.88, "open_interest_1h_pct": 2.0,
                 "funding_rate_pct": 0.03, "long_short_ratio": 1.8}
        live = {"live_short_move": -0.7, "live_change_1h": -2.6,
                "trend_1h": "up", "closed_15m_lower_highs": True,
                "closed_15m_previous_low": 10.1, "price": 10.0}
        early = bot.old_rebound_short_confirmation_score(
            18.0, 0.9, -0.8, 2.0, "up", stats, live, "OLDUSDT")
        self.assertIn("1h上行背景下提前转弱", early["reason"])
        self.assertGreaterEqual(early["score"], bot.config["old_rebound_short_confirm_min_score"])
        closed_weak_but_trend_up = bot.old_rebound_short_confirmation_score(
            18.0, -0.5, -0.8, 2.0, "up", stats, live, "OLDUSDT")
        self.assertIn("1h上行背景下提前转弱", closed_weak_but_trend_up["reason"])
        self.assertNotIn("1h反弹衰竭", closed_weak_but_trend_up["reason"])

    def test_old_rebound_uptrend_early_path_reaches_signal_only_with_real_flow(self):
        bot = self.make_bot()
        bot.config["old_rebound_short_enabled"] = True
        bot.config["market_regime_filter_enabled"] = False
        bot.config["short_structure_confirmation_enabled"] = False
        bot.kline_short_metrics = lambda *args, **kwargs: {
            "closed_15m_count": 40, "closed_1h_count": 30,
            "trend_15m": "down", "trend_1h": "up", "trend": "up",
            "closed_15m_lower_highs": True, "closed_15m_previous_low": 10.1,
            "price": 10.0, "short_move": -0.8, "change_1h": 0.9,
            "change_4h": 2.0, "volume_ratio": 2.0,
            "live_short_move": -0.7, "live_change_1h": -2.6,
        }
        stats = {"taker_long_short_ratio": 0.88, "open_interest_1h_pct": 2.0,
                 "open_interest_24h_pct": 2.0, "open_interest_4h_pct": 2.0,
                 "open_interest_usdt": 1000000.0,
                 "funding_rate_pct": 0.03, "long_short_ratio": 1.8,
                 "volume_4h_ratio": 1.0, "oi_volume_ratio": 0.1,
                 "funding_rate_available": True, "taker_ratio_available": True,
                 "open_interest_1h_available": True}
        bot.fetch_signal_market_stats = lambda *args: dict(stats)
        ticker = {"symbol": "OLDUSDT", "lastPrice": "10", "highPrice": "12",
                  "lowPrice": "8", "priceChangePercent": "18", "quoteVolume": "10000000"}
        candidate = {"item": ticker, "signal_mode": "old_rebound_short"}
        regimes = ({"score": 10}, {"score": 10})

        signal = bot.build_signals([ticker], set(), candidate, regimes)[0]
        self.assertEqual(signal.reject_reason, "")
        self.assertIn("1h上行背景下提前转弱", signal.analyzer_reason)
        stats["taker_ratio_available"] = False
        signal = bot.build_signals([ticker], set(), candidate, regimes)[0]
        self.assertIn("真实", signal.reject_reason)

    def test_old_rebound_taker_availability_reflects_exchange_response(self):
        bot = self.make_bot()
        ticker = {"lastPrice": "10", "quoteVolume": "10000000", "priceChangePercent": "18"}

        def exchange_data(base, path, params=None, timeout=None):
            if path.endswith("/openInterest"):
                return {"openInterest": "1000"}
            if path.endswith("/premiumIndex"):
                return {"lastFundingRate": "0.0001"}
            if path.endswith("/openInterestHist"):
                return [{"sumOpenInterestValue": "10000"}, {"sumOpenInterestValue": "10100"}]
            if path.endswith("/globalLongShortAccountRatio"):
                return [{"longShortRatio": "1.8"}]
            if path.endswith("/takerlongshortRatio"):
                return [{"buyVol": "80", "sellVol": "100"}]
            raise AssertionError(path)

        with patch.object(server, "http_get_json", side_effect=exchange_data):
            stats = bot.fetch_signal_market_stats("OLDUSDT", ticker)
        self.assertTrue(stats["taker_ratio_available"])
        self.assertTrue(stats["open_interest_1h_available"])
        self.assertAlmostEqual(stats["taker_long_short_ratio"], 0.8)

        def missing_taker(base, path, params=None, timeout=None):
            if path.endswith("/takerlongshortRatio"):
                raise TimeoutError("taker endpoint unavailable")
            return exchange_data(base, path, params, timeout)

        with patch.object(server, "http_get_json", side_effect=missing_taker):
            stats = bot.fetch_signal_market_stats("OLDUSDT", ticker)
        self.assertFalse(stats["taker_ratio_available"])

        def missing_buy(base, path, params=None, timeout=None):
            if path.endswith("/takerlongshortRatio"):
                return [{"sellVol": "100"}]
            return exchange_data(base, path, params, timeout)

        with patch.object(server, "http_get_json", side_effect=missing_buy):
            stats = bot.fetch_signal_market_stats("OLDUSDT", ticker)
        self.assertFalse(stats["taker_ratio_available"])
        self.assertEqual(stats["taker_long_short_ratio"], 0.0)

    def test_stale_scan_in_progress_is_released_on_next_scan(self):
        bot = self.make_bot()
        bot.config["max_scan_runtime_sec"] = 60
        bot.state["scan_in_progress"] = True
        bot.state["last_scan_at"] = (server.utc_now() - server.timedelta(minutes=5)).isoformat(timespec="seconds")
        bot.fetch_tickers = lambda: [{"symbol": "FREEUSDT", "lastPrice": "10", "priceChangePercent": "-12", "quoteVolume": "50000000"}]
        bot.update_signal_future_returns = lambda price_map: None
        bot.sync_exchange_state = lambda: None
        bot.build_signals = lambda tickers, open_symbols: []
        bot.record_signal_review_scan = lambda signals: None
        bot.open_from_signals = lambda signals: 0
        bot.update_risk_state = lambda: None

        bot.scan_once()

        self.assertFalse(bot.state["scan_in_progress"])
        self.assertEqual(bot.state["scan_stage"], "idle")
        self.assertIsNotNone(bot.state["last_scan_finished_at"])

    def test_short_metrics_use_real_15m_and_1h_klines(self):
        bot = self.make_bot()
        calls = []
        one_minute_calls = []
        bot.fetch_klines = lambda symbol: one_minute_calls.append(symbol) or []

        def fetch_interval(symbol, interval, limit):
            calls.append((symbol, interval, limit))
            if interval == "15m":
                return [self.kline(100.0, 1000.0) for _ in range(39)] + [self.kline(94.0, 4500.0)]
            if interval == "1h":
                return [self.kline(110.0 - idx * 0.5, 1000.0) for idx in range(30)] + [
                    self.kline(95.0, 1000.0),
                    self.kline(91.0, 1000.0),
                ]
            raise AssertionError(interval)

        bot.fetch_klines_interval = fetch_interval

        metrics = bot.kline_short_metrics("4USDT", 100.0, -12.0)

        self.assertIn(("4USDT", "15m", 40), calls)
        self.assertIn(("4USDT", "1h", 10), calls)
        self.assertEqual(one_minute_calls, [])
        self.assertTrue(metrics["enriched"])
        self.assertAlmostEqual(metrics["short_move"], -6.0, places=2)
        self.assertAlmostEqual(metrics["change_1h"], server.pct(91.0, 95.0), places=2)
        self.assertEqual(metrics["trend"], "down")

    def test_short_metrics_kline_limits_can_be_configured(self):
        bot = self.make_bot()
        bot.config["kline_15m_limit"] = 32
        bot.config["kline_1h_limit"] = 12
        calls = []

        def fetch_interval(symbol, interval, limit):
            calls.append((symbol, interval, limit))
            return [self.kline(100.0, 1000.0) for _ in range(limit)]

        bot.fetch_klines_interval = fetch_interval

        bot.kline_short_metrics("4USDT", 100.0, -12.0)

        self.assertIn(("4USDT", "15m", 32), calls)
        self.assertIn(("4USDT", "1h", 12), calls)

    def test_short_metrics_calculate_1h_volume_ratio_from_real_klines(self):
        bot = self.make_bot()
        bot.config["kline_1h_limit"] = 12

        def fetch_interval(symbol, interval, limit):
            if interval == "15m":
                return [self.kline(100.0, 1000.0) for _ in range(limit)]
            if interval == "1h":
                return [self.kline(100.0 + idx, 1000.0) for idx in range(11)] + [self.kline(112.0, 2400.0)]
            raise AssertionError(interval)

        bot.fetch_klines_interval = fetch_interval

        metrics = bot.kline_short_metrics("VOLUSDT", 100.0, 8.0)

        self.assertAlmostEqual(metrics["volume_1h_ratio"], 2.4, places=2)

    def test_short_metrics_ignore_unclosed_1h_kline_for_structure(self):
        bot = self.make_bot()
        future_close_time = int(server.time.time() * 1000) + 30 * 60 * 1000

        def fetch_interval(symbol, interval, limit):
            if interval == "15m":
                return [self.kline(100.0, 1000.0) for _ in range(39)] + [self.kline(101.0, 1500.0)]
            if interval == "1h":
                return [
                    self.kline(100.0, 1000.0),
                    self.kline(101.0, 1000.0),
                    self.kline(102.0, 1000.0),
                    self.kline(103.0, 1000.0),
                    self.kline(104.0, 1000.0),
                    self.kline(98.0, 5000.0, close_time=future_close_time),
                ]
            raise AssertionError(interval)

        bot.fetch_klines_interval = fetch_interval

        metrics = bot.kline_short_metrics("LIVE1HUSDT", 100.0, 8.0)

        self.assertAlmostEqual(metrics["change_1h"], server.pct(104.0, 103.0), places=2)
        self.assertAlmostEqual(metrics["change_4h"], server.pct(104.0, 100.0), places=2)
        self.assertEqual(metrics["price"], 101.0)

    def test_short_metrics_ignore_unclosed_15m_kline_for_short_move(self):
        bot = self.make_bot()
        future_close_time = int(server.time.time() * 1000) + 8 * 60 * 1000

        def fetch_interval(symbol, interval, limit):
            if interval == "15m":
                return [
                    self.kline(100.0, 1000.0),
                    self.kline(102.0, 1200.0),
                    self.kline(96.0, 8000.0, close_time=future_close_time),
                ]
            if interval == "1h":
                return [self.kline(100.0, 1000.0) for _ in range(5)]
            raise AssertionError(interval)

        bot.fetch_klines_interval = fetch_interval

        metrics = bot.kline_short_metrics("LIVE15MUSDT", 100.0, 8.0)

        self.assertAlmostEqual(metrics["short_move"], server.pct(102.0, 100.0), places=2)
        self.assertEqual(metrics["price"], 102.0)

    def test_short_metrics_expose_unclosed_klines_as_live_auxiliary_only(self):
        bot = self.make_bot()
        future_close_time = int(server.time.time() * 1000) + 8 * 60 * 1000

        def fetch_interval(symbol, interval, limit):
            if interval == "15m":
                return [
                    self.kline(100.0, 1000.0),
                    self.kline(102.0, 1200.0),
                    self.kline(98.0, 8000.0, close_time=future_close_time),
                ]
            if interval == "1h":
                return [
                    self.kline(100.0, 1000.0),
                    self.kline(101.0, 1000.0),
                    self.kline(102.0, 1000.0),
                    self.kline(104.0, 1000.0),
                    self.kline(99.0, 5000.0, close_time=future_close_time),
                ]
            raise AssertionError(interval)

        bot.fetch_klines_interval = fetch_interval

        metrics = bot.kline_short_metrics("LIVEAUXUSDT", 100.0, 8.0)

        self.assertAlmostEqual(metrics["short_move"], server.pct(102.0, 100.0), places=2)
        self.assertAlmostEqual(metrics["change_1h"], server.pct(104.0, 102.0), places=2)
        self.assertAlmostEqual(metrics["live_short_move"], server.pct(98.0, 102.0), places=2)
        self.assertAlmostEqual(metrics["live_change_1h"], server.pct(99.0, 104.0), places=2)

    def test_old_rebound_short_live_drop_cannot_override_unclosed_main_confirmation(self):
        bot = self.make_bot()

        reject = bot.old_rebound_short_kline_reject_reason(
            "LIVEONLYUSDT",
            short_move=1.0,
            change_1h=1.2,
            volume_ratio=2.0,
            trend="up",
            live_metrics={"live_short_move": -2.0, "live_change_1h": -1.5,
                          "closed_15m_count": 40, "closed_1h_count": 30, "price": 10,
                          "closed_15m_previous_low": 9.5},
        )

        self.assertIn("未转弱", reject)
        self.assertIn("实时转弱观察中", reject)

    def test_old_rebound_short_live_auxiliary_adjusts_confirmation_score(self):
        bot = self.make_bot()
        stats = {
            "taker_long_short_ratio": 0.88,
            "open_interest_1h_pct": 2.0,
            "funding_rate_pct": 0.03,
            "long_short_ratio": 1.8,
        }

        continuing = bot.old_rebound_short_confirmation_score(
            change_24h=18.0,
            change_1h=-0.8,
            short_move=-0.6,
            volume_ratio=2.0,
            trend="down",
            stats=stats,
            live_metrics={"live_short_move": -0.7, "live_change_1h": -0.4},
        )
        rebounding = bot.old_rebound_short_confirmation_score(
            change_24h=18.0,
            change_1h=-0.8,
            short_move=-0.6,
            volume_ratio=2.0,
            trend="down",
            stats=stats,
            live_metrics={"live_short_move": 0.8, "live_change_1h": 0.7},
        )

        self.assertGreater(continuing["score"], rebounding["score"])
        self.assertIn("实时继续下压", continuing["reason"])
        self.assertIn("实时反抽", rebounding["reason"])

    def test_strong_candidates_are_not_enriched_in_candidate_pool(self):
        bot = self.make_bot()
        bot.kline_short_metrics = lambda symbol, price, change: (_ for _ in ()).throw(AssertionError("candidate pool should not fetch Klines"))

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "4USDT", "lastPrice": "91", "priceChangePercent": "-12", "quoteVolume": "50000000"},
                {"symbol": "BTCUSDT", "lastPrice": "100", "priceChangePercent": "8", "quoteVolume": "40000000"},
            ]
        )

        first = next(candidate for candidate in candidates if candidate["item"]["symbol"] == "4USDT")
        self.assertEqual(first["signal_mode"], "strong_momentum")
        self.assertNotIn("metrics", first)

    def test_strong_long_candidates_respect_configured_24h_gain_floor(self):
        bot = self.make_bot()
        bot.config["trade_direction_mode"] = "long_only"
        bot.config["strong_long_24h_min_change_pct"] = 20.0

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "LOWUSDT", "lastPrice": "10", "priceChangePercent": "18", "quoteVolume": "50000000"},
                {"symbol": "HIGHUSDT", "lastPrice": "10", "priceChangePercent": "25", "quoteVolume": "50000000"},
            ]
        )

        symbols = {candidate["item"]["symbol"] for candidate in candidates}
        self.assertNotIn("LOWUSDT", symbols)
        self.assertIn("HIGHUSDT", symbols)

    def test_strong_long_gain_floor_does_not_filter_pre_start_pool(self):
        bot = self.make_bot()
        bot.config["trade_direction_mode"] = "long_only"
        bot.config["pre_start_long_enabled"] = True
        bot.config["strong_long_24h_min_change_pct"] = 20.0

        candidates = bot.build_candidate_pool(
            [{"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"}]
        )

        pre_start = next(candidate for candidate in candidates if candidate["item"]["symbol"] == "CALMUSDT")
        self.assertEqual(pre_start["signal_mode"], "pre_start_long")

    def test_pre_start_long_candidates_are_added_when_enabled(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["shared_pool_max_candidates"] = 8

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"},
                {"symbol": "HOTUSDT", "lastPrice": "10", "priceChangePercent": "16", "quoteVolume": "60000000"},
            ]
        )

        pre_start = next(candidate for candidate in candidates if candidate["item"]["symbol"] == "CALMUSDT")
        self.assertEqual(pre_start["signal_mode"], "pre_start_long")
        self.assertIn("持续放量", pre_start["mode_reason"])

    def test_pre_start_long_candidates_are_disabled_by_default(self):
        bot = self.make_bot()

        candidates = bot.build_candidate_pool(
            [{"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"}]
        )

        self.assertEqual(candidates, [])

    def test_old_rebound_short_candidates_are_added_when_enabled(self):
        bot = self.make_bot()
        bot.config["old_rebound_short_enabled"] = True
        bot.config["shared_pool_max_candidates"] = 4

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "18", "quoteVolume": "25000000"},
                {"symbol": "NEWUSDT", "lastPrice": "10", "priceChangePercent": "55", "quoteVolume": "50000000"},
            ]
        )

        old_short = next(candidate for candidate in candidates if candidate["item"]["symbol"] == "OLDUSDT")
        self.assertEqual(old_short["signal_mode"], "old_rebound_short")
        self.assertEqual(old_short["mode_reason"], "老币反弹衰竭做空池")

    def test_old_rebound_short_candidates_are_disabled_by_default(self):
        bot = self.make_bot()

        candidates = bot.build_candidate_pool(
            [{"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "18", "quoteVolume": "25000000"}]
        )

        self.assertTrue(candidates)
        self.assertNotIn("old_rebound_short", {candidate["signal_mode"] for candidate in candidates})

    def test_strong_short_candidates_can_be_disabled(self):
        bot = self.make_bot()
        bot.config["strong_short_enabled"] = False
        bot.config["trade_direction_mode"] = "short_only"

        candidates = bot.build_candidate_pool(
            [
                {
                    "symbol": "DROPUSDT",
                    "lastPrice": "1",
                    "priceChangePercent": "-28",
                    "quoteVolume": "50000000",
                }
            ]
        )

        self.assertEqual(candidates, [])

    def test_legacy_global_direction_does_not_restrict_enabled_pools(self):
        bot = self.make_bot()
        bot.config.update({"trade_direction_mode": "long_only", "old_rebound_short_enabled": True,
                           "pre_start_long_enabled": True, "strong_short_enabled": True})
        candidates = bot.build_candidate_pool([
            {"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "8", "quoteVolume": "50000000"},
            {"symbol": "DROPUSDT", "lastPrice": "10", "priceChangePercent": "-12", "quoteVolume": "50000000"},
        ])
        self.assertIn("old_rebound_short", {row["signal_mode"] for row in candidates})
        self.assertIn("strong_momentum", {row["signal_mode"] for row in candidates})

    def test_legacy_direction_cannot_be_saved_again(self):
        bot = self.make_bot()
        bot.config_path.write_text('{"trade_direction_mode": "long_only"}', encoding="utf-8")
        bot = server.PaperBot(bot.config_path, bot.state_path)
        self.assertNotIn("trade_direction_mode", bot.config)
        bot.update_settings({"trade_direction_mode": "short_only"})
        self.assertNotIn("trade_direction_mode", bot.config)

    def test_watchlist_does_not_bypass_disabled_strong_short(self):
        bot = self.make_bot()
        bot.config["strong_short_enabled"] = False
        bot.config["manual_watchlist"] = ["DROPUSDT"]
        candidates = bot.build_candidate_pool([
            {"symbol": "DROPUSDT", "lastPrice": "10", "priceChangePercent": "-12",
             "quoteVolume": "50000000"},
        ])
        self.assertEqual(candidates, [])

    def test_strong_signal_uses_only_enabled_side(self):
        bot = self.make_bot()
        bot.config["strong_long_enabled"] = False
        bot.config["strong_short_enabled"] = True
        bot.score_side = lambda side, *_: (10.0, "test") if side == "LONG" else (2.0, "test")
        item = {"symbol": "DROPUSDT", "lastPrice": "10", "priceChangePercent": "-12",
                "quoteVolume": "50000000"}
        candidate = {"item": item, "signal_mode": "strong_momentum", "mode_reason": "test"}
        regime = {"score": 10.0, "label": "test", "reason": ""}
        signal = bot.build_signals([item], set(), candidate, (regime, regime))[0]
        self.assertEqual(signal.side, "SHORT")

    def test_disabled_strategy_is_rechecked_before_order(self):
        for mode, side, flag in (("strong_momentum", "SHORT", "strong_short_enabled"),
                                 ("pre_start_long", "LONG", "pre_start_long_enabled"),
                                 ("old_rebound_short", "SHORT", "old_rebound_short_enabled")):
            with self.subTest(mode=mode):
                bot = self.make_bot()
                bot.config[flag] = False
                signal = ReverseOrdersTest().make_signal()
                signal.signal_mode = mode
                signal.side = side
                bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
                bot.get_market_exchange_symbols = lambda: {signal.symbol: {
                    "underlyingType": "COIN", "contractType": "PERPETUAL"}}
                bot.exchange_open_position = lambda *_: self.fail("disabled strategy reached order")
                self.assertEqual(bot.open_from_signals([signal]), 0)
                self.assertIn("关闭", signal.reject_reason)

    def test_strong_long_toggle_filters_positive_candidates_without_affecting_shorts_or_watchlist(self):
        bot = self.make_bot()
        bot.config["strong_long_enabled"] = False
        bot.config["manual_watchlist"] = ["WATCHUSDT"]

        candidates = bot.build_candidate_pool([
            {"symbol": "UPUSDT", "lastPrice": "10", "priceChangePercent": "20", "quoteVolume": "50000000"},
            {"symbol": "WATCHUSDT", "lastPrice": "10", "priceChangePercent": "8", "quoteVolume": "1000000"},
            {"symbol": "DOWNUSDT", "lastPrice": "10", "priceChangePercent": "-12", "quoteVolume": "50000000"},
        ])

        self.assertEqual([(row["item"]["symbol"], row["signal_mode"]) for row in candidates],
                         [("DOWNUSDT", "strong_momentum")])

    def test_strong_long_toggle_respects_long_only_mode(self):
        bot = self.make_bot()
        bot.config["trade_direction_mode"] = "long_only"
        tickers = [{"symbol": "UPUSDT", "lastPrice": "10", "priceChangePercent": "20", "quoteVolume": "50000000"}]
        self.assertEqual(bot.build_candidate_pool(tickers)[0]["signal_mode"], "strong_momentum")
        bot.config["strong_long_enabled"] = False
        self.assertEqual(bot.build_candidate_pool(tickers), [])

    def test_strong_long_toggle_does_not_disable_pre_start_long_pool(self):
        bot = self.make_bot()
        bot.config["strong_long_enabled"] = False
        bot.config["pre_start_long_enabled"] = True
        candidates = bot.build_candidate_pool([
            {"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "10000000"},
        ])
        self.assertEqual([(row["item"]["symbol"], row["signal_mode"]) for row in candidates],
                         [("CALMUSDT", "pre_start_long")])

    def test_strong_long_toggle_blocks_old_signal_at_order_gate(self):
        bot = self.make_bot()
        bot.config["strong_long_enabled"] = False
        signal = ReverseOrdersTest().make_signal()
        signal.signal_mode = "strong_momentum"
        bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
        bot.get_market_exchange_symbols = lambda: {signal.symbol: {"underlyingType": "COIN", "contractType": "PERPETUAL"}}
        bot.exchange_open_position = lambda *_: self.fail("strong long must not reach exchange order")

        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("强波动池做多", signal.reject_reason)

    def test_strong_long_toggle_can_be_saved_without_disabling_strong_short(self):
        bot = self.make_bot()
        bot.update_settings({"strong_long_enabled": "false"})
        self.assertFalse(bot.config["strong_long_enabled"])
        self.assertTrue(bot.config["strong_short_enabled"])

    def test_blocked_symbols_are_filtered_before_candidate_pool(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["old_rebound_short_enabled"] = True
        bot.config["blocked_symbols"] = ["BTCUSDT", "CALMUSDT", "OLDUSDT"]

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "BTCUSDT", "lastPrice": "100", "priceChangePercent": "12", "quoteVolume": "90000000"},
                {"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"},
                {"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "18", "quoteVolume": "25000000"},
                {"symbol": "FREEUSDT", "lastPrice": "10", "priceChangePercent": "-12", "quoteVolume": "50000000"},
            ]
        )

        symbols = {candidate["item"]["symbol"] for candidate in candidates}
        self.assertNotIn("BTCUSDT", symbols)
        self.assertNotIn("CALMUSDT", symbols)
        self.assertNotIn("OLDUSDT", symbols)
        self.assertIn("FREEUSDT", symbols)

    def test_cooldown_symbols_are_filtered_before_candidate_pool(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["old_rebound_short_enabled"] = True
        bot.config["stop_loss_cooldown_minutes"] = 60
        bot.state["trade_history"] = [
            {"symbol": "BTCUSDT", "closed_at": server.iso_now(), "close_reason": "止盈平仓", "pnl_usdt": 5.0},
            {"symbol": "CALMUSDT", "closed_at": server.iso_now(), "close_reason": "止盈平仓", "pnl_usdt": 4.0},
            {"symbol": "OLDUSDT", "closed_at": server.iso_now(), "close_reason": "止损平仓", "pnl_usdt": -2.0},
        ]

        candidates = bot.build_candidate_pool(
            [
                {"symbol": "BTCUSDT", "lastPrice": "100", "priceChangePercent": "12", "quoteVolume": "90000000"},
                {"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"},
                {"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "18", "quoteVolume": "25000000"},
                {"symbol": "FREEUSDT", "lastPrice": "10", "priceChangePercent": "-12", "quoteVolume": "50000000"},
            ]
        )

        symbols = {candidate["item"]["symbol"] for candidate in candidates}
        self.assertNotIn("BTCUSDT", symbols)
        self.assertNotIn("CALMUSDT", symbols)
        self.assertNotIn("OLDUSDT", symbols)
        self.assertIn("FREEUSDT", symbols)

    def test_build_signals_enriches_only_after_coarse_score_passes(self):
        bot = self.make_bot()
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        calls = []

        def enrich(symbol, price, change):
            calls.append(symbol)
            return {
                "short_move": -5.0,
                "change_1h": -4.0,
                "change_4h": -8.0,
                "volume_ratio": 2.0,
                "trend": "down",
                "price": price,
                "enriched": True,
            }

        bot.kline_short_metrics = enrich
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": -5.0,
            "open_interest_4h_pct": -4.0,
            "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.0,
            "long_short_ratio": 1.6,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 0.8,
            "oi_volume_ratio": 0.1,
        }

        signals = bot.build_signals(
            [
                {"symbol": "PASSUSDT", "lastPrice": "91", "priceChangePercent": "-12", "quoteVolume": "50000000"},
                {"symbol": "FAILUSDT", "lastPrice": "100", "priceChangePercent": "6", "quoteVolume": "50000000"},
            ],
            set(),
        )

        self.assertEqual(calls, ["PASSUSDT"])
        passed = next(signal for signal in signals if signal.symbol == "PASSUSDT")
        failed = next(signal for signal in signals if signal.symbol == "FAILUSDT")
        self.assertEqual(passed.change_1h_pct, -4.0)
        self.assertEqual(passed.side, "SHORT")
        self.assertEqual(failed.change_1h_pct, 0.5)

    def test_pre_start_long_enriches_before_score_reject(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        calls = []

        def enrich(symbol, price, change, pre_start=False):
            calls.append(symbol)
            return {
                "short_move": 2.0,
                "change_1h": 3.0,
                "change_4h": 5.0,
                "volume_ratio": 2.0,
                "trend": "up",
                "price": price,
                "enriched": True,
                "pre_start_volume": bot.pre_start_volume_metrics(PreStartVolumeStrategyTest().sustained_candles(), 101.3),
            }

        bot.kline_short_metrics = enrich
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": 10.0,
            "open_interest_4h_pct": 5.0,
            "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.01,
            "long_short_ratio": 1.2,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 1.1,
            "oi_volume_ratio": 0.1,
        }

        signals = bot.build_signals(
            [{"symbol": "CALMUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"}],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "CALMUSDT")
        self.assertEqual(calls, ["CALMUSDT"])
        self.assertEqual(signal.signal_mode, "pre_start_long")
        self.assertEqual(signal.side, "LONG")
        self.assertIn("观察", signal.reject_reason)
        self.assertEqual(signal.analyzer_direction, "持续放量确认")

    def test_pre_start_long_does_not_reject_on_strong_pool_score_after_enrichment(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.kline_short_metrics = lambda symbol, price, change, pre_start=False: {
            "short_move": 0.5,
            "change_1h": 1.0,
            "change_4h": 1.5,
            "volume_ratio": 1.6,
            "trend": "up",
            "price": price,
            "enriched": True,
            "pre_start_volume": bot.pre_start_volume_metrics(PreStartVolumeStrategyTest().sustained_candles(), 101.3),
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": 5.0,
            "open_interest_4h_pct": 2.0,
            "open_interest_1h_pct": 1.0,
            "funding_rate_pct": 0.01,
            "long_short_ratio": 1.2,
            "volume_4h_ratio": 1.6,
            "taker_long_short_ratio": 1.1,
            "oi_volume_ratio": 0.1,
        }

        signals = bot.build_signals(
            [
                {
                    "symbol": "EARLYSLOWUSDT",
                    "lastPrice": "10",
                    "highPrice": "10.4",
                    "priceChangePercent": "5",
                    "quoteVolume": "50000000",
                }
            ],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "EARLYSLOWUSDT")
        self.assertEqual(signal.signal_mode, "pre_start_long")
        self.assertLess(signal.score, float(bot.config["signal_score_threshold"]))
        self.assertIn("观察", signal.reject_reason)
        self.assertGreaterEqual(signal.analyzer_confidence_pct, 65.0)

    def test_pre_start_long_rejects_overheated_15m_move(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.kline_short_metrics = lambda symbol, price, change, pre_start=False: {
            "short_move": 6.0,
            "change_1h": 7.0,
            "change_4h": 8.0,
            "volume_ratio": 2.0,
            "trend": "up",
            "price": price,
            "enriched": True,
            "pre_start_volume": {**bot.pre_start_volume_metrics(PreStartVolumeStrategyTest().sustained_candles(), 101.3), "price_advance_pct": 9.0},
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": 10.0,
            "open_interest_4h_pct": 5.0,
            "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.01,
            "long_short_ratio": 1.2,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 1.1,
            "oi_volume_ratio": 0.1,
        }

        signals = bot.build_signals(
            [{"symbol": "FASTUSDT", "lastPrice": "10", "priceChangePercent": "5", "quoteVolume": "50000000"}],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "FASTUSDT")
        self.assertIn("价格", signal.reject_reason)

    def test_pre_start_long_uses_independent_confirmation_score(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.kline_short_metrics = lambda symbol, price, change, pre_start=False: {
            "short_move": 1.5,
            "change_1h": 2.5,
            "change_4h": 3.0,
            "volume_ratio": 2.2,
            "trend": "up",
            "price": price,
            "enriched": True,
            "pre_start_volume": bot.pre_start_volume_metrics(PreStartVolumeStrategyTest().sustained_candles(), 101.3),
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": 8.0,
            "open_interest_4h_pct": 4.0,
            "open_interest_1h_pct": 2.0,
            "funding_rate_pct": 0.01,
            "long_short_ratio": 1.2,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 1.1,
            "oi_volume_ratio": 0.1,
        }
        bot.market_confirmation_score = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("generic market confirmation should be skipped"))

        signals = bot.build_signals(
            [
                {
                    "symbol": "EARLYUSDT",
                    "lastPrice": "10",
                    "highPrice": "10.5",
                    "priceChangePercent": "5",
                    "quoteVolume": "50000000",
                }
            ],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "EARLYUSDT")
        self.assertIn("观察", signal.reject_reason)
        self.assertEqual(signal.analyzer_direction, "持续放量确认")
        self.assertGreaterEqual(signal.analyzer_confidence_pct, 65.0)

    def test_short_signal_rejects_late_waterfall_after_large_24h_high_drawdown(self):
        bot = self.make_bot()
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.config["short_max_24h_high_drawdown_pct"] = 75.0
        bot.kline_short_metrics = lambda symbol, price, change: {
            "short_move": -5.0,
            "change_1h": -4.0,
            "change_4h": -8.0,
            "volume_ratio": 2.0,
            "trend": "down",
            "price": price,
            "enriched": True,
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": -5.0,
            "open_interest_4h_pct": -4.0,
            "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.0,
            "long_short_ratio": 1.6,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 0.8,
            "oi_volume_ratio": 0.1,
        }

        signals = bot.build_signals(
            [
                {
                    "symbol": "TACUSDT",
                    "lastPrice": "20",
                    "highPrice": "100",
                    "priceChangePercent": "-80",
                    "quoteVolume": "50000000",
                }
            ],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "TACUSDT")
        self.assertEqual(signal.side, "SHORT")
        self.assertIn("24h", signal.reject_reason)
        self.assertIn("80.0%", signal.reject_reason)

    def test_build_signals_skips_short_structure_when_disabled(self):
        bot = self.make_bot()
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.config["short_structure_confirmation_enabled"] = False
        bot.kline_short_metrics = lambda symbol, price, change: {
            "short_move": -5.0,
            "change_1h": -4.0,
            "change_4h": -8.0,
            "volume_ratio": 2.0,
            "trend": "down",
            "price": price,
            "enriched": True,
        }
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": -5.0,
            "open_interest_4h_pct": -4.0,
            "open_interest_1h_pct": 3.0,
            "funding_rate_pct": 0.0,
            "long_short_ratio": 1.6,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 0.8,
            "oi_volume_ratio": 0.1,
        }
        bot.short_structure_confirmation = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("short structure should be skipped"))

        signals = bot.build_signals(
            [{"symbol": "DROPUSDT", "lastPrice": "91", "highPrice": "130", "priceChangePercent": "-12", "quoteVolume": "50000000"}],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "DROPUSDT")
        self.assertNotIn("结构破坏", signal.reject_reason)


    def test_old_rebound_short_forces_kline_and_uses_independent_confirmation(self):
        bot = self.make_bot()
        bot.config["old_rebound_short_enabled"] = True
        bot.config["confirmation_mode"] = "market_score"
        bot.config["market_regime_filter_enabled"] = False
        bot.config["short_structure_confirmation_enabled"] = False
        calls = []

        def enrich(symbol, price, change, old_rebound=False):
            calls.append(symbol)
            return {
                "short_move": -0.8,
                "change_1h": -15.3,
                "change_4h": 3.0,
                "volume_ratio": 2.0,
                "trend": "down",
                "price": price,
                "enriched": True,
                "closed_15m_count": 40,
                "closed_1h_count": 30,
                "closed_15m_previous_low": price * 1.01,
                "trend_15m": "down",
                "trend_1h": "neutral",
            }

        bot.kline_short_metrics = enrich
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1000000.0,
            "open_interest_24h_pct": 15.0,
            "open_interest_4h_pct": 6.0,
            "open_interest_1h_pct": 2.0,
            "funding_rate_pct": 0.03,
            "long_short_ratio": 1.8,
            "volume_4h_ratio": 2.0,
            "taker_long_short_ratio": 0.88,
            "oi_volume_ratio": 0.1,
        }
        bot.market_confirmation_score = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("generic market confirmation should be skipped"))

        signals = bot.build_signals(
            [
                {
                    "symbol": "OLDUSDT",
                    "lastPrice": "10",
                    "highPrice": "12",
                    "lowPrice": "8",
                    "priceChangePercent": "18",
                    "quoteVolume": "25000000",
                }
            ],
            set(),
        )

        signal = next(signal for signal in signals if signal.symbol == "OLDUSDT")
        self.assertEqual(calls, ["OLDUSDT"])
        self.assertEqual(signal.signal_mode, "old_rebound_short")
        self.assertEqual(signal.side, "SHORT")
        self.assertEqual(signal.reject_reason, "")
        self.assertEqual(signal.analyzer_direction, "老币反弹确认")


class PreStartVolumeStrategyTest(unittest.TestCase):
    def make_bot(self) -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text("{}", encoding="utf-8")
        return server.PaperBot(root / "config.json", root / "state.json")

    def test_shared_pool_has_one_candidate_and_no_volume_ceiling(self):
        bot = self.make_bot()
        bot.config.update({"old_rebound_short_enabled": True, "pre_start_long_enabled": True,
                           "shared_pool_max_candidates": 1, "shared_pool_24h_min_pct": 1,
                           "shared_pool_24h_max_pct": 100, "shared_pool_min_quote_volume_usdt": 5_000_000,
                           "shared_pool_priority": "old_rebound_short"})
        rows = bot.build_candidate_pool([
            {"symbol": "OLDUSDT", "lastPrice": "10", "priceChangePercent": "20", "quoteVolume": "200000000"},
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["signal_modes"], ["old_rebound_short", "pre_start_long"])

    def test_shared_pool_checks_second_strategy_only_after_first_rejects(self):
        bot = self.make_bot()
        bot.config.update({"old_rebound_short_enabled": True, "pre_start_long_enabled": True,
                           "pre_start_volume_auto_trade_enabled": True,
                           "shared_pool_priority": "old_rebound_short", "market_regime_filter_enabled": False,
                           "short_structure_confirmation_enabled": False})
        bot.market_regime_score = lambda *_: {"score": 10.0, "label": "顺风", "reason": "test"}
        calls = []

        def metrics(symbol, price, change, old_rebound=False, pre_start=False):
            calls.append("short" if old_rebound else "long")
            return {"price": price, "short_move": -0.5, "change_1h": -0.5,
                    "change_4h": -1, "volume_ratio": 1.5, "volume_1h_ratio": 1,
                    "trend": "neutral", "pre_start_volume": {"valid": True}}

        bot.kline_short_metrics = metrics
        bot.fetch_signal_market_stats = lambda *_: {
            "open_interest_usdt": 1_000_000, "open_interest_24h_pct": 1,
            "open_interest_4h_pct": 1, "open_interest_1h_pct": 1,
            "funding_rate_pct": 0, "long_short_ratio": 1.5,
            "volume_4h_ratio": 1, "taker_long_short_ratio": .9,
            "oi_volume_ratio": .1, "funding_rate_available": True,
            "open_interest_1h_available": True,
        }
        bot.old_rebound_short_market_stats_reject_reason = lambda *_args, **_kwargs: ""
        bot.pre_start_market_stats_reject_reason = lambda *_: ""
        bot.pre_start_volume_reject_reason = lambda *_: ""
        bot.old_rebound_short_confirmation_score = lambda *_: {"score": 8, "label": "通过", "reason": "test"}
        bot.pre_start_volume_confirmation_score = lambda *_: {"score": 8, "label": "通过", "reason": "test"}
        ticker = {"symbol": "OLDUSDT", "lastPrice": "10", "highPrice": "12", "lowPrice": "8",
                  "priceChangePercent": "20", "quoteVolume": "200000000"}

        bot.old_rebound_short_kline_reject_reason = lambda *_args, **_kwargs: ""
        signals = bot.build_signals([ticker], set())
        self.assertEqual(len(signals), 1)
        signal = signals[0]
        self.assertEqual((signal.signal_mode, signal.reject_reason, calls), ("old_rebound_short", "", ["short"]))

        calls.clear()
        bot.old_rebound_short_kline_reject_reason = lambda *_args, **_kwargs: "15m未破位"
        signal = bot.build_signals([ticker], set())[0]
        self.assertEqual((signal.signal_mode, signal.reject_reason, calls), ("pre_start_long", "", ["short", "long"]))

        calls.clear()
        bot.config["shared_pool_priority"] = "pre_start_long"
        signal = bot.build_signals([ticker], set())[0]
        self.assertEqual((signal.signal_mode, signal.reject_reason, calls), ("pre_start_long", "", ["long"]))

        calls.clear()
        bot.config["shared_pool_priority"] = "old_rebound_short"
        bot.pre_start_volume_reject_reason = lambda *_: "15m未持续放量"
        signal = bot.build_signals([ticker], set())[0]
        self.assertEqual(calls, ["short", "long"])
        self.assertIn("15m未破位", signal.reject_reason)
        self.assertIn("15m未持续放量", signal.reject_reason)

    def test_shared_pool_settings_replace_legacy_candidate_keys(self):
        bot = self.make_bot()
        bot.update_settings({
            "shared_pool_max_candidates": 12,
            "shared_pool_24h_min_pct": -2,
            "shared_pool_24h_max_pct": 100,
            "shared_pool_min_quote_volume_usdt": 8_000_000,
            "shared_pool_priority": "pre_start_long",
            "old_rebound_short_max_quote_volume_usdt": 90_000_000,
        })
        self.assertEqual(bot.config["shared_pool_priority"], "pre_start_long")
        self.assertEqual(bot.config["shared_pool_max_candidates"], 12)
        self.assertEqual(bot.config["shared_pool_24h_min_pct"], -2)
        self.assertEqual(bot.config["shared_pool_min_quote_volume_usdt"], 8_000_000)
        self.assertNotIn("old_rebound_short_max_quote_volume_usdt", bot.config)

        with self.assertRaisesRegex(ValueError, "下限不能高于上限"):
            bot.update_settings({"shared_pool_24h_min_pct": 110})
        self.assertEqual(bot.config["shared_pool_24h_min_pct"], -2)

    @staticmethod
    def candle(close: float, volume: float, buy_share: float = .56, close_time: int = 0) -> list[object]:
        return [0, str(close * .998), str(close * 1.005), str(close * .995), str(close), "0",
                close_time, str(volume), "0", "0", str(volume * buy_share), "0"]

    def sustained_candles(self) -> list[list[object]]:
        base = [self.candle(100, 100_000) for _ in range(20)]
        active = [self.candle(100.3, 320_000), self.candle(100.6, 340_000),
                  self.candle(100.9, 360_000), self.candle(101.3, 390_000)]
        return base + active

    def test_sustained_closed_volume_and_buying_confirms_start(self):
        bot = self.make_bot()
        metrics = bot.pre_start_volume_metrics(self.sustained_candles(), 101.3)
        self.assertEqual(metrics["confirmed_bars"], 4)
        self.assertEqual(bot.pre_start_volume_reject_reason(metrics), "")

    def test_one_or_two_zero_quote_baseline_bars_do_not_block_valid_volume(self):
        bot = self.make_bot()
        for zero_count in (1, 2):
            candles = self.sustained_candles()
            for row in candles[:zero_count]:
                row[7] = "0"
                row[10] = "0"
            metrics = bot.pre_start_volume_metrics(candles, 101.3)
            self.assertTrue(metrics["valid"])
            self.assertEqual(metrics["baseline_volume"], 100_000)
            self.assertEqual(metrics["confirmed_bars"], 4)
            self.assertEqual(bot.pre_start_volume_reject_reason(metrics), "")

    def test_three_zero_baseline_bars_still_fail_closed_with_specific_reason(self):
        bot = self.make_bot()
        candles = self.sustained_candles()
        for row in candles[:3]:
            row[7] = "0"
            row[10] = "0"
        reason = bot.pre_start_volume_reject_reason(bot.pre_start_volume_metrics(candles, 101.3))
        self.assertIn("基准", reason)
        self.assertIn("3/20", reason)

    def test_zero_quote_volume_in_recent_confirmation_bars_still_fails_closed(self):
        bot = self.make_bot()
        candles = self.sustained_candles()
        candles[-2][7] = "0"
        candles[-2][10] = "0"
        reason = bot.pre_start_volume_reject_reason(bot.pre_start_volume_metrics(candles, 101.3))
        self.assertIn("最近4根", reason)

    def test_unclosed_spike_does_not_complete_sustained_volume(self):
        bot = self.make_bot()
        future = int(server.time.time() * 1000) + 900_000
        candles = [self.candle(100, 100_000) for _ in range(21)] + [
            self.candle(100.3, 320_000), self.candle(100.6, 340_000),
            self.candle(101, 4_000_000, close_time=future)]
        metrics = bot.pre_start_volume_metrics(candles, 101)
        self.assertIn("已收盘", bot.pre_start_volume_reject_reason(metrics))
        self.assertIn("23/24", bot.pre_start_volume_reject_reason(metrics))

    def test_high_volume_without_price_progress_or_buying_is_not_a_long_signal(self):
        bot = self.make_bot()
        stalled = self.sustained_candles()
        stalled[-1] = self.candle(100, 390_000)
        metrics = bot.pre_start_volume_metrics(stalled, 100)
        self.assertIn("价格", bot.pre_start_volume_reject_reason(metrics))
        selling = [row.copy() for row in self.sustained_candles()]
        for row in selling[-4:]:
            row[10] = str(float(row[7]) * .43)
        metrics = bot.pre_start_volume_metrics(selling, 101.3)
        self.assertIn("主动买入", bot.pre_start_volume_reject_reason(metrics))

    def test_missing_kline_buy_volume_fails_closed(self):
        bot = self.make_bot()
        candles = self.sustained_candles()
        candles[-1] = candles[-1][:8]
        metrics = bot.pre_start_volume_metrics(candles, 101.3)
        self.assertIn("主动买入", bot.pre_start_volume_reject_reason(metrics))

    def test_pre_start_kline_timeout_is_reported_without_bypassing_volume_gate(self):
        bot = self.make_bot()
        def timeout(symbol, interval, limit):
            raise TimeoutError("15m public request timed out")
        bot.fetch_klines_interval = timeout
        metrics = bot.kline_short_metrics("DOODUSDT", 100, 8, pre_start=True)
        reason = bot.pre_start_volume_reject_reason(metrics["pre_start_volume"])
        self.assertIn("请求失败", reason)
        self.assertIn("TimeoutError", reason)

    def test_pool_samples_lower_24h_volume_and_precedes_strong_pool(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["pre_start_volume_auto_trade_enabled"] = True
        bot.config["shared_pool_max_candidates"] = 1
        tickers = [
            {"symbol": "FRESHUSDT", "lastPrice": "1", "priceChangePercent": "8", "quoteVolume": "10000000"},
            {"symbol": "BUSYUSDT", "lastPrice": "1", "priceChangePercent": "8", "quoteVolume": "200000000"},
        ]
        candidates = bot.build_candidate_pool(tickers)
        self.assertEqual(next(row for row in candidates if row["item"]["symbol"] == "FRESHUSDT")["signal_mode"], "pre_start_long")
        bot.state["scan_count"] = 1
        candidates = bot.build_candidate_pool(tickers)
        self.assertEqual(next(row for row in candidates if row["item"]["symbol"] == "BUSYUSDT")["signal_mode"], "pre_start_long")

    def test_observation_does_not_steal_strong_pool_candidates(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        tickers = [
            {"symbol": "HOTUSDT", "lastPrice": "1", "priceChangePercent": "8", "quoteVolume": "30000000"},
            {"symbol": "CALMUSDT", "lastPrice": "1", "priceChangePercent": "4", "quoteVolume": "10000000"},
        ]
        candidates = bot.build_candidate_pool(tickers)
        modes = {row["item"]["symbol"]: row["signal_mode"] for row in candidates}
        self.assertEqual(modes["HOTUSDT"], "strong_momentum")
        self.assertEqual(modes["CALMUSDT"], "pre_start_long")

    def test_build_signals_records_new_model_without_placing_orders_by_default(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        bot.config["market_regime_filter_enabled"] = False
        bot.config["pre_start_long_reverse_orders_enabled"] = True
        calls = []
        def fetch(symbol, interval, limit):
            calls.append(interval)
            self.assertEqual(interval, "15m")
            return self.sustained_candles()
        bot.fetch_klines_interval = fetch
        bot.fetch_signal_market_stats = lambda symbol, item: {
            "open_interest_usdt": 1_000_000.0, "open_interest_24h_pct": 2.0,
            "open_interest_4h_pct": 1.0, "open_interest_1h_pct": 1.0,
            "funding_rate_pct": 0.01, "long_short_ratio": 1.1,
            "volume_4h_ratio": 1.0, "taker_long_short_ratio": 1.2, "oi_volume_ratio": 0.1,
            "funding_rate_available": True, "open_interest_1h_available": True,
        }
        ticker = {"symbol": "FRESHUSDT", "lastPrice": "101.3", "highPrice": "102",
                  "priceChangePercent": "8", "quoteVolume": "10000000"}
        signal = bot.build_signals([ticker], set())[0]
        self.assertEqual(calls, ["15m"])
        self.assertEqual(signal.signal_mode, "pre_start_long")
        self.assertEqual(signal.signal_model, "sustained_volume_v1")
        self.assertEqual(signal.analyzer_direction, "持续放量确认")
        self.assertIn("观察", signal.reject_reason)
        self.assertIn("15m", signal.analyzer_reason)
        bot.config["pre_start_volume_auto_trade_enabled"] = True
        signal = bot.build_signals([ticker], set())[0]
        self.assertEqual(signal.reject_reason, "")
        self.assertEqual(signal.side, "LONG")

    def test_reverse_toggle_does_not_bypass_observation_or_allow_legacy_signal(self):
        bot = self.make_bot()
        bot.config["pre_start_long_enabled"] = True
        signal = RemovedStrategyControlsTest().make_signal()
        signal.signal_mode = "pre_start_long"
        signal.side = "LONG"
        bot.get_exchange_symbols = lambda: {signal.symbol: {"symbol": signal.symbol}}
        bot.get_market_exchange_symbols = lambda: {signal.symbol: {"underlyingType": "COIN", "contractType": "PERPETUAL"}}
        bot.exchange_open_position = lambda *args: self.fail("observation or legacy signal must not open")
        bot.config["pre_start_long_reverse_orders_enabled"] = True
        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("观察", signal.reject_reason)
        bot.config["pre_start_volume_auto_trade_enabled"] = True
        signal.reject_reason = ""
        self.assertEqual(bot.open_from_signals([signal]), 0)
        self.assertIn("旧", signal.reject_reason)
        signal.signal_model = "sustained_volume_v1"
        signal.reject_reason = ""
        bot.exchange_open_position = lambda item, _: {
            "entry_order_id": "1", "side": bot.execution_side(item.side, item.signal_mode), "margin_usdt": 3.0}
        recorded_sides = []
        bot.mark_signal_review_opened = lambda _, record: recorded_sides.append(record["side"])
        bot.publish_square_open_position_async = lambda *_: None
        rows = [{"shortAccount": "0.50", "timestamp": int(server.utc_now().timestamp() * 1000)}]
        with patch("paper_dashboard_server.http_get_json_once", return_value=rows):
            self.assertEqual(bot.open_from_signals([signal]), 1)
        self.assertEqual(recorded_sides, ["SHORT"])

    def test_sustained_volume_settings_are_saved_and_signed_24h_floor_is_allowed(self):
        bot = self.make_bot()
        bot.update_settings({
            "pre_start_volume_auto_trade_enabled": "true",
            "shared_pool_24h_min_pct": -8,
            "shared_pool_min_quote_volume_usdt": 8_000_000,
            "pre_start_volume_15m_min_usdt": 350_000,
            "pre_start_volume_relative_min": 1.4,
            "pre_start_volume_growth_min": 1.15,
            "pre_start_volume_taker_min": 1.1,
        })
        self.assertEqual(bot.config["shared_pool_24h_min_pct"], -8)
        self.assertTrue(bot.config["pre_start_volume_auto_trade_enabled"])
        self.assertEqual(bot.config["pre_start_volume_15m_min_usdt"], 350_000)

    def test_auto_trade_requires_real_funding_and_oi_data(self):
        bot = self.make_bot()
        bot.config["pre_start_volume_auto_trade_enabled"] = True
        missing = {"funding_rate_pct": 0.0, "open_interest_1h_pct": 0.0}
        self.assertIn("资金面", bot.pre_start_market_stats_reject_reason(missing))
        valid = {**missing, "funding_rate_available": True, "open_interest_1h_available": True}
        self.assertEqual(bot.pre_start_market_stats_reject_reason(valid), "")


class RemovedStrategyControlsTest(unittest.TestCase):
    def make_bot(self, config: str = "{}") -> server.PaperBot:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config_path = root / "config.json"
        state_path = root / "state.json"
        config_path.write_text(config, encoding="utf-8")
        return server.PaperBot(config_path, state_path)

    def make_signal(self) -> server.Signal:
        return server.Signal(
            symbol="4USDT",
            side="SHORT",
            score=6.0,
            price=100.0,
            quote_volume=50000000.0,
            change_24h_pct=-12.0,
            change_4h_pct=-5.0,
            change_1h_pct=-2.0,
            short_move_pct=-1.5,
            volume_ratio=2.0,
            open_interest_usdt=0.0,
            open_interest_24h_pct=0.0,
            open_interest_4h_pct=0.0,
            open_interest_1h_pct=0.0,
            funding_rate_pct=0.0,
            long_short_ratio=1.0,
            volume_4h_ratio=1.0,
            taker_long_short_ratio=0.8,
            oi_volume_ratio=0.0,
            signal_mode="strong_momentum",
            signal_heat_level="normal",
            market_regime_score=10.0,
            market_regime_label="",
            market_regime_reason="",
            risk_level="",
            analyzer_direction="市场确认",
            analyzer_confidence_pct=80.0,
            analyzer_reason="",
            trigger_reason="test",
            reject_reason="",
            decision_summary="待开仓",
            decision_steps=[],
            priority="高",
        )

    def test_early_breakout_pool_no_longer_adds_candidates(self):
        bot = self.make_bot('{"early_breakout_enabled": true, "max_candidates_per_scan": 18}')
        bot.kline_short_metrics = lambda symbol, price, change: {
            "short_move": 2.0,
            "change_1h": 2.0,
            "change_4h": 4.0,
            "volume_ratio": 2.0,
            "trend": "up",
            "price": price,
            "enriched": True,
        }

        candidates = bot.build_candidate_pool(
            [{"symbol": "TESTUSDT", "lastPrice": "10", "priceChangePercent": "4", "quoteVolume": "50000000"}]
        )

        self.assertEqual(candidates, [])

    def test_position_plan_uses_fixed_margin_without_entry_timing_sizing(self):
        bot = self.make_bot(
            '{"margin_per_trade_usdt": 9, "leverage": 5, "entry_timing_enabled": true, "entry_timing_small_multiplier": 0.1}'
        )

        plan = bot.position_plan(self.make_signal(), available=20.0)

        self.assertEqual(plan["margin_usdt"], 9.0)
        self.assertEqual(plan["target_leverage"], 5)
        self.assertEqual(plan["tier"], "fixed")

    def test_position_plan_uses_pre_start_margin_and_leverage(self):
        bot = self.make_bot(
            '{"margin_per_trade_usdt": 9, "leverage": 5, "pre_start_margin_per_trade_usdt": 3, "pre_start_leverage": 2}'
        )
        signal = self.make_signal()
        signal.signal_mode = "pre_start_long"

        plan = bot.position_plan(signal, available=20.0)

        self.assertEqual(plan["margin_usdt"], 3.0)
        self.assertEqual(plan["target_leverage"], 2)
        self.assertEqual(plan["tier"], "pre_start_fixed")

    def test_position_plan_uses_old_rebound_short_margin_and_leverage(self):
        bot = self.make_bot(
            '{"margin_per_trade_usdt": 9, "leverage": 5, "old_rebound_short_margin_per_trade_usdt": 4, "old_rebound_short_leverage": 2}'
        )
        signal = self.make_signal()
        signal.signal_mode = "old_rebound_short"

        plan = bot.position_plan(signal, available=20.0)

        self.assertEqual(plan["margin_usdt"], 4.0)
        self.assertEqual(plan["target_leverage"], 2)
        self.assertEqual(plan["tier"], "old_rebound_short_fixed")

    def test_pre_start_margin_and_leverage_can_be_updated(self):
        bot = self.make_bot("{}")

        bot.update_settings({"pre_start_margin_per_trade_usdt": 4.5, "pre_start_leverage": 3})

        self.assertEqual(bot.config["pre_start_margin_per_trade_usdt"], 4.5)
        self.assertEqual(bot.config["pre_start_leverage"], 3)

    def test_old_rebound_short_margin_and_leverage_can_be_updated(self):
        bot = self.make_bot("{}")

        bot.update_settings({"old_rebound_short_margin_per_trade_usdt": 4.5, "old_rebound_short_leverage": 3})

        self.assertEqual(bot.config["old_rebound_short_margin_per_trade_usdt"], 4.5)
        self.assertEqual(bot.config["old_rebound_short_leverage"], 3)

    def test_removed_strategy_controls_are_ignored_by_settings_update(self):
        bot = self.make_bot(
            '{"btc_strategy_enabled": false, "early_breakout_enabled": false, "entry_timing_enabled": false}'
        )

        bot.update_settings(
            {
                "btc_strategy_enabled": "true",
                "early_breakout_enabled": "true",
                "entry_timing_enabled": "true",
                "entry_timing_small_multiplier": 0.1,
            }
        )

        self.assertFalse(bot.config.get("btc_strategy_enabled"))
        self.assertFalse(bot.config.get("early_breakout_enabled"))
        self.assertFalse(bot.config.get("entry_timing_enabled"))
        self.assertNotEqual(bot.config.get("entry_timing_small_multiplier"), 0.1)


if __name__ == "__main__":
    unittest.main()
