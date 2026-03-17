"""
Position Tracker for CopyTrail
Tracks positions, calculates P&L, and persists state to JSON file.
"""

import os
import json
import math
import logging
from datetime import datetime
from typing import Dict, Optional, List, Any

logger = logging.getLogger(__name__)


class PositionTracker:
    """Tracks copy-traded positions with P&L calculation."""

    def __init__(self, state_file: str):
        self.state_file = state_file
        self.positions: Dict[str, Dict] = {}  # {token_id: position_data}
        self.trade_history: List[Dict] = []   # Completed trades for P&L
        self.starting_balance: float = 0.0
        self.hidden_positions: set = set()    # token_ids hidden from GUI
        self._load_state()

    def _load_state(self):
        """Load state from JSON file."""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r') as f:
                    data = json.load(f)
                    self.positions = data.get('positions', {})
                    self.trade_history = data.get('trade_history', [])
                    self.starting_balance = data.get('starting_balance', 0.0)
                    self.hidden_positions = set(data.get('hidden_positions', []))
                    logger.info(f"Loaded state: {len(self.positions)} positions, {len(self.trade_history)} trades")
            except Exception as e:
                logger.error(f"Error loading state: {e}")
                self.positions = {}
                self.trade_history = []

    def _save_state(self):
        """Save state to JSON file (atomic write). Preserves other keys like wallet_monitor_last_seen."""
        try:
            # Read existing data to preserve other components' state
            data = {}
            if os.path.exists(self.state_file):
                try:
                    with open(self.state_file, 'r') as f:
                        data = json.load(f)
                except:
                    pass

            # Update with our data
            data['positions'] = self.positions
            data['trade_history'] = self.trade_history
            data['starting_balance'] = self.starting_balance
            data['hidden_positions'] = list(self.hidden_positions)
            data['last_updated'] = datetime.now().isoformat()

            # Atomic write: write to temp file, then rename
            temp_file = self.state_file + '.tmp'
            with open(temp_file, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(temp_file, self.state_file)

        except Exception as e:
            logger.error(f"Error saving state: {e}")

    def set_starting_balance(self, balance: float):
        """Set the starting balance for P&L calculation."""
        self.starting_balance = balance
        self._save_state()

    def has_position(self, token_id: str) -> bool:
        """Check if we have a position in this market."""
        return token_id in self.positions and self.positions[token_id].get('shares', 0) > 0

    def add_position(self, token_id: str, shares: float, entry_price: float,
                     usdc_spent: float, market_title: str, outcome: str,
                     copied_from: str, market_slug: str = ""):
        """Record a new position with full tracking data."""
        # Round to 2 decimals
        shares = math.floor(shares * 100) / 100
        usdc_spent = round(usdc_spent, 2)

        self.positions[token_id] = {
            'shares': shares,
            'entry_price': entry_price,
            'usdc_spent': usdc_spent,
            'market_title': market_title,
            'outcome': outcome,
            'copied_from': copied_from,
            'market_slug': market_slug,
            'entry_time': datetime.now().isoformat()
        }
        self._save_state()
        logger.info(f"Added position: {market_title} ({outcome}) - {shares} shares @ {entry_price:.2%}")

    def get_position(self, token_id: str) -> Optional[Dict]:
        """Get position data for a token."""
        return self.positions.get(token_id)

    def get_shares(self, token_id: str) -> float:
        """Get shares for a token from local state."""
        pos = self.positions.get(token_id)
        return pos.get('shares', 0) if pos else 0

    def get_actual_shares(self, token_id: str, clob_client) -> float:
        """Query ACTUAL shares from blockchain before selling."""
        try:
            from py_clob_client.clob_types import BalanceAllowanceParams, AssetType

            balance_info = clob_client.get_balance_allowance(
                BalanceAllowanceParams(asset_type=AssetType.CONDITIONAL, token_id=token_id)
            )

            if balance_info:
                raw = float(balance_info.get('balance', 0))
                # Handle unit conversion if needed (raw units vs actual)
                actual = raw / 1e6 if raw > 1_000_000 else raw
                return math.floor(actual * 100) / 100  # Max 2 decimals

        except Exception as e:
            logger.warning(f"Error querying shares for {token_id}: {e}")

        # Fallback to stored value
        return self.get_shares(token_id)

    def close_position(self, token_id: str, exit_price: float, usdc_received: float) -> float:
        """Close a position and calculate REAL profit."""
        if token_id not in self.positions:
            logger.warning(f"Attempted to close non-existent position: {token_id}")
            return 0.0

        pos = self.positions[token_id]
        usdc_received = round(usdc_received, 2)
        profit = usdc_received - pos['usdc_spent']

        # Record in trade history
        trade_record = {
            'token_id': token_id,
            'market_title': pos['market_title'],
            'outcome': pos.get('outcome', ''),
            'copied_from': pos['copied_from'],
            'entry_price': pos['entry_price'],
            'exit_price': exit_price,
            'shares': pos['shares'],
            'usdc_spent': pos['usdc_spent'],
            'usdc_received': usdc_received,
            'profit': round(profit, 2),
            'entry_time': pos['entry_time'],
            'exit_time': datetime.now().isoformat()
        }
        self.trade_history.append(trade_record)

        # Remove position
        del self.positions[token_id]
        self._save_state()

        logger.info(f"Closed position: {pos['market_title']} - P&L: ${profit:+.2f}")
        return profit

    def hide_position(self, token_id: str):
        """Hide a position from the GUI (e.g. stuck/unresolvable positions)."""
        self.hidden_positions.add(token_id)
        if token_id in self.positions:
            del self.positions[token_id]
        self._save_state()
        logger.info(f"Hidden position: {token_id[:20]}...")

    def get_all_positions(self) -> Dict[str, Dict]:
        """Get all open positions."""
        return self.positions.copy()

    def get_trade_history(self, limit: int = 50) -> List[Dict]:
        """Get recent trade history."""
        return self.trade_history[-limit:][::-1]  # Most recent first

    def get_stats_by_wallet(self) -> Dict[str, Dict]:
        """P&L breakdown by copied wallet."""
        stats = {}
        for trade in self.trade_history:
            wallet = trade['copied_from']
            if wallet not in stats:
                stats[wallet] = {'trades': 0, 'wins': 0, 'losses': 0, 'profit': 0.0}

            stats[wallet]['trades'] += 1
            stats[wallet]['profit'] += trade['profit']

            if trade['profit'] > 0:
                stats[wallet]['wins'] += 1
            else:
                stats[wallet]['losses'] += 1

        # Calculate win rate
        for wallet in stats:
            total = stats[wallet]['trades']
            stats[wallet]['win_rate'] = (stats[wallet]['wins'] / total * 100) if total > 0 else 0

        return stats

    def get_total_stats(self) -> Dict[str, Any]:
        """Get overall statistics."""
        total_profit = sum(t['profit'] for t in self.trade_history)
        total_trades = len(self.trade_history)
        wins = sum(1 for t in self.trade_history if t['profit'] > 0)

        return {
            'total_trades': total_trades,
            'wins': wins,
            'losses': total_trades - wins,
            'win_rate': (wins / total_trades * 100) if total_trades > 0 else 0,
            'total_profit': round(total_profit, 2),
            'open_positions': len(self.positions),
            'starting_balance': self.starting_balance
        }

    def calculate_unrealized_pnl(self, current_prices: Dict[str, float]) -> Dict[str, float]:
        """Calculate unrealized P&L for all positions given current prices.

        Args:
            current_prices: {token_id: current_price}

        Returns:
            {token_id: unrealized_pnl}
        """
        unrealized = {}
        for token_id, pos in self.positions.items():
            if token_id in current_prices:
                current_value = current_prices[token_id] * pos['shares']
                unrealized[token_id] = round(current_value - pos['usdc_spent'], 2)
            else:
                unrealized[token_id] = 0.0
        return unrealized

    def get_total_unrealized_pnl(self, current_prices: Dict[str, float]) -> float:
        """Get total unrealized P&L across all positions."""
        unrealized = self.calculate_unrealized_pnl(current_prices)
        return sum(unrealized.values())
