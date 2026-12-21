from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import paper_dashboard_server as server
import test_equity_take_profit


class DirectionalEntriesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.bot = server.PaperBot(root / "config.json", root / "state.json")
        self.bot.update_settings({"top_account_long_enabled": True, "top_account_short_enabled": True,
                                  "strong_long_enabled": False, "strong_short_enabled": False})
        base = test_equity_take_profit.ReverseOrdersTest().make_signal()
        self.long = replace(base, side="LONG", price=1, signal_mode="top_account_long", decision_steps=[])
        self.short = replace(base, side="SHORT", price=1, signal_mode="top_account_short", decision_steps=[])
        symbol = self.long.symbol
        self.bot.crypto_symbols = {symbol}
        self.ticker = {"symbol": symbol, "lastPrice": "1", "priceChangePercent": "15", "quoteVolume": "50000000"}
        self.info = {"underlyingType": "COIN", "contractType": "PERPETUAL",
                     "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.001"},
                                 {"filterType": "LOT_SIZE", "stepSize": "0.001"}]}
        self.bot.get_exchange_symbols = Mock(return_value={symbol: self.info})
        self.bot.get_market_exchange_symbols = self.bot.get_exchange_symbols
        self.bot.get_available_balance = Mock(return_value=100)
        self.bot.latest_contract_price = Mock(return_value=1)
        self.bot.exposure_pct = Mock(return_value=0)
        self.bot.position_mode = Mock(return_value="hedge")
        self.bot.ensure_exchange_settings = Mock(return_value=4)
        self.bot.mark_signal_review_opened = Mock()
        self.bot.publish_square_open_position_async = Mock()
        self.bot.signed_exchange_request_position_aware = Mock(
            side_effect=lambda method, path, params, side: (
                {"algoId": 10} if path.endswith("algoOrder") else {"orderId": 20, "status": "NEW"}
            )
        )
        self.position = {"symbol": symbol, "side": "LONG", "leverage": 4, "margin_type": "CROSSED"}

    def test_position_blocks_same_direction_scans_and_uses_actual_reverse_direction(self):
        self.bot.state["positions"] = [self.position]
        self.bot.fetch_top_account_ratio_rows = Mock(return_value=([], "mock unavailable"))
        self.assertFalse(self.bot.build_top_account_signals([self.ticker], None, "top_account_long"))
        self.bot.fetch_top_account_ratio_rows.assert_not_called()
        self.assertEqual(len(self.bot.build_top_account_signals([self.ticker], None, "top_account_short")), 1)
        self.bot.update_settings({"top_account_short_reverse_orders_enabled": True})
        self.assertFalse(self.bot.build_top_account_signals([self.ticker], None, "top_account_short"))

    def test_shared_and_stock_candidates_keep_only_unoccupied_signal_direction(self):
        self.bot.state["positions"] = [self.position]
        self.bot.update_settings({"pre_start_long_enabled": True, "old_rebound_short_enabled": True})
        candidate, = self.bot.build_candidate_pool([self.ticker])
        self.assertEqual(candidate["signal_modes"], ["old_rebound_short"])
        self.bot.get_market_exchange_symbols.return_value = {
            self.long.symbol: {"underlyingType": "EQUITY", "contractType": "TRADIFI_PERPETUAL"}
        }
        self.bot.update_settings({"tradfi_enabled": True})
        with patch.object(server.tradfi_strategy, "is_equity_contract", return_value=True):
            candidate, = self.bot.build_tradfi_candidate_pool([self.ticker])
        self.assertEqual(candidate["modes"], ["SHORT"])

    def test_opposite_market_entry_preserves_existing_leverage_and_uses_explicit_side(self):
        self.bot.state["positions"] = [self.position]
        self.assertEqual(self.bot.open_from_signals([self.long, self.short]), 1)
        self.assertIn("已有持仓", self.long.reject_reason)
        self.bot.ensure_exchange_settings.assert_not_called()
        requests = self.bot.signed_exchange_request_position_aware.call_args_list
        self.assertEqual([(call.args[2]["side"], call.args[2]["positionSide"]) for call in requests],
                         [("SELL", "SHORT"), ("BUY", "SHORT"), ("BUY", "SHORT")])
        record, = self.bot.state["open_order_history"]
        self.assertEqual((record["leverage"], record["margin_type"]), (4, "CROSSED"))

    def test_two_opposite_limits_can_rest_and_pending_snapshot_keeps_other_side(self):
        self.bot.update_settings({"top_account_long_entry_type": "LIMIT", "top_account_short_entry_type": "LIMIT"})
        self.assertEqual(self.bot.open_from_signals([self.long]), 0)
        self.bot.state["candidates"] = [self.short.__dict__]
        self.assertEqual([row["side"] for row in self.bot.snapshot()["state"]["candidates"]], ["LONG", "SHORT"])
        self.bot.fetch_top_account_ratio_rows = Mock(return_value=([], "mock unavailable"))
        self.assertFalse(self.bot.build_top_account_signals([self.ticker], set(), "top_account_long"))
        self.assertEqual(len(self.bot.build_top_account_signals([self.ticker], set(), "top_account_short")), 1)
        self.assertEqual(self.bot.open_from_signals([self.short]), 0)
        self.assertEqual({row["side"] for row in self.bot.tracked_limit_entries()}, {"LONG", "SHORT"})
        self.bot.ensure_exchange_settings.assert_called_once()
        short_order = self.bot.signed_exchange_request_position_aware.call_args.args[2]
        self.assertEqual((short_order["price"], short_order["positionSide"]), ("1.05", "SHORT"))
        self.bot.signed_exchange_request = Mock(side_effect=[
            {"orderId": 20, "status": "NEW", "executedQty": "0"},
            {"orderId": 21, "status": "FILLED", "executedQty": "1"},
            [{"symbol": self.short.symbol, "positionAmt": "-1"}],
        ])
        self.bot.signed_exchange_request_position_aware.reset_mock()
        self.bot.reconcile_limit_entries()
        self.assertEqual([(row["side"], row["status"]) for row in self.bot.tracked_limit_entries()],
                         [("LONG", "NEW"), ("SHORT", "PROTECTED")])
        self.assertEqual(
            [call.args[2]["positionSide"] for call in self.bot.signed_exchange_request_position_aware.call_args_list],
            ["SHORT", "SHORT"],
        )

    def test_one_way_account_never_submits_an_opposite_order(self):
        self.bot.state["positions"] = [self.position]
        self.bot.position_mode.return_value = "one_way"
        self.assertEqual(self.bot.open_from_signals([self.short]), 0)
        self.assertIn("双向持仓", self.short.reject_reason)
        self.bot.signed_exchange_request_position_aware.assert_not_called()
        self.bot.ensure_exchange_settings.assert_not_called()

    def test_synced_cross_margin_position_allows_opposite_order_without_reconfiguration(self):
        self.bot.signed_exchange_request = Mock(return_value=[
            {"symbol": self.long.symbol, "positionAmt": "10", "entryPrice": "1", "markPrice": "1",
             "leverage": "4", "marginType": "cross"},
        ])
        self.bot.fetch_today_position_history = Mock(return_value=[])
        self.bot.get_account_balance_snapshot = Mock(return_value={
            "equity_usdt": 100, "available_balance_usdt": 100, "wallet_balance_usdt": 100,
            "unrealized_pnl_usdt": 0,
        })
        self.bot.sync_exchange_state()
        self.assertEqual(self.bot.state["positions"][0]["margin_type"], "CROSSED")
        self.assertEqual(self.bot.open_from_signals([self.short]), 1)
        self.bot.ensure_exchange_settings.assert_not_called()

    def test_opposite_signals_can_open_in_same_scan_and_count_as_two_entries(self):
        self.assertEqual(self.bot.open_from_signals([self.long, self.short]), 2)
        self.bot.ensure_exchange_settings.assert_called_once()
        self.assertEqual([row["side"] for row in self.bot.state["open_order_history"]], ["SHORT", "LONG"])
