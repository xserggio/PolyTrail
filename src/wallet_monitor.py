"""
Wallet Monitor for CopyTrail
Monitors target wallets for new trades using Polymarket Activity API.
"""

import os
import json
import time
import logging
import requests
from dataclasses import dataclass
from typing import List, Dict, Optional
from datetime import datetime

logger = logging.getLogger(__name__)

# Polymarket Data API
DATA_API = "https://data-api.polymarket.com"


@dataclass
class Trade:
    """Represents a detected trade from a monitored wallet."""
    id: str                # Unique ID (timestamp + token_id)
    wallet: str            # Wallet address
    wallet_name: str       # Friendly name from config
    side: str              # BUY or SELL
    token_id: str          # CLOB token ID
    price: float           # Trade price (0-1)
    shares: float          # Number of shares
    usdc_amount: float     # Dollar amount
    timestamp: int         # Unix timestamp
    market_title: str      # Market question
    market_slug: str       # Market slug for URL
    outcome: str           # Yes or No


class WalletMonitor:
    """Monitors target wallets for new trades."""

    def __init__(self, state_file: str = None):
        self.last_seen: Dict[str, int] = {}  # {wallet_address: last_timestamp}
        self.state_file = state_file

        if state_file:
            self._load_state()

    def _load_state(self):
        """Load last seen timestamps from state file."""
        if self.state_file and os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r') as f:
                    data = json.load(f)
                    self.last_seen = data.get('wallet_monitor_last_seen', {})
            except Exception as e:
                logger.warning(f"Could not load wallet monitor state: {e}")

    def _save_state(self):
        """Save last seen timestamps to state file."""
        if not self.state_file:
            return

        try:
            # Read existing state
            data = {}
            if os.path.exists(self.state_file):
                with open(self.state_file, 'r') as f:
                    data = json.load(f)

            # Update with our data
            data['wallet_monitor_last_seen'] = self.last_seen

            # Write atomically
            temp_file = self.state_file + '.tmp'
            with open(temp_file, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(temp_file, self.state_file)

        except Exception as e:
            logger.warning(f"Could not save wallet monitor state: {e}")

    def get_new_trades(self, wallet_address: str, wallet_name: str = "") -> List[Trade]:
        """
        Fetch new trades for a wallet since last check.

        Args:
            wallet_address: The wallet address to monitor
            wallet_name: Friendly name for logging/tracking

        Returns:
            List of new Trade objects
        """
        try:
            response = requests.get(
                f"{DATA_API}/activity",
                params={
                    "user": wallet_address,
                    "type": "TRADE",
                    "limit": 50,
                    "sortBy": "TIMESTAMP",
                    "sortDirection": "DESC"
                },
                timeout=30
            )

            if response.status_code != 200:
                logger.warning(f"Activity API returned {response.status_code} for {wallet_name}")
                return []

            activities = response.json()

            if not activities:
                return []

            trades = []
            last_ts = self.last_seen.get(wallet_address, None)

            # FIRST TIME seeing this wallet? Initialize to NOW to only copy FUTURE trades
            if last_ts is None:
                # Use the most recent trade's timestamp as baseline (skip all historical)
                if activities:
                    ts_raw = activities[0].get('timestamp', 0)
                    if isinstance(ts_raw, str):
                        try:
                            dt = datetime.fromisoformat(ts_raw.replace('Z', '+00:00'))
                            last_ts = int(dt.timestamp())
                        except:
                            last_ts = int(ts_raw) if ts_raw.isdigit() else int(time.time())
                    else:
                        last_ts = int(ts_raw)
                else:
                    last_ts = int(time.time())

                self.last_seen[wallet_address] = last_ts
                self._save_state()
                logger.info(f"[{wallet_name}] First check - initialized baseline timestamp, will only copy future trades")
                return []  # Don't copy anything on first check

            max_ts = last_ts

            for activity in activities:
                # Parse timestamp (can be int or string)
                ts_raw = activity.get('timestamp', 0)
                if isinstance(ts_raw, str):
                    try:
                        # Try parsing ISO format
                        dt = datetime.fromisoformat(ts_raw.replace('Z', '+00:00'))
                        ts = int(dt.timestamp())
                    except:
                        ts = int(ts_raw) if ts_raw.isdigit() else 0
                else:
                    ts = int(ts_raw)

                # Skip already processed trades
                if ts <= last_ts:
                    continue

                # Track max timestamp for this batch
                max_ts = max(max_ts, ts)

                # Parse trade data
                token_id = activity.get('asset', '')
                if not token_id:
                    continue

                trade = Trade(
                    id=f"{ts}_{token_id}",
                    wallet=wallet_address,
                    wallet_name=wallet_name or wallet_address[:10],
                    side=activity.get('side', 'BUY'),
                    token_id=token_id,
                    price=float(activity.get('price', 0)),
                    shares=float(activity.get('size', 0)),
                    usdc_amount=float(activity.get('usdcSize', 0)),
                    timestamp=ts,
                    market_title=activity.get('title', 'Unknown Market'),
                    market_slug=activity.get('slug', ''),
                    outcome=activity.get('outcome', '')
                )
                trades.append(trade)

            # Update last seen timestamp
            if max_ts > last_ts:
                self.last_seen[wallet_address] = max_ts
                self._save_state()

            if trades:
                logger.info(f"[{wallet_name}] Found {len(trades)} new trade(s)")

            return trades

        except requests.Timeout:
            logger.warning(f"Timeout fetching trades for {wallet_name}")
            return []
        except Exception as e:
            logger.error(f"Error fetching trades for {wallet_name}: {e}")
            return []

    def get_wallet_positions(self, wallet_address: str) -> List[Dict]:
        """
        Get current positions for a wallet.

        Args:
            wallet_address: The wallet address

        Returns:
            List of position dictionaries
        """
        try:
            response = requests.get(
                f"{DATA_API}/positions",
                params={
                    "user": wallet_address,
                    "limit": 200
                },
                timeout=30
            )

            if response.status_code == 200:
                return response.json()

        except Exception as e:
            logger.error(f"Error fetching positions: {e}")

        return []

    def reset_wallet_state(self, wallet_address: str):
        """Reset the last seen timestamp for a wallet (useful for testing)."""
        if wallet_address in self.last_seen:
            del self.last_seen[wallet_address]
            self._save_state()
            logger.info(f"Reset state for {wallet_address}")


def get_market_info(market_slug: str) -> Optional[Dict]:
    """
    Get market information from Polymarket.

    Args:
        market_slug: Market slug or condition ID

    Returns:
        Market info dict or None
    """
    try:
        # Try gamma API first
        response = requests.get(
            f"https://gamma-api.polymarket.com/markets",
            params={"slug": market_slug},
            timeout=10
        )

        if response.status_code == 200:
            markets = response.json()
            if markets:
                return markets[0]

    except Exception as e:
        logger.warning(f"Error fetching market info: {e}")

    return None


def get_token_price(token_id: str) -> Optional[float]:
    """
    Get current price for a token.

    Args:
        token_id: CLOB token ID

    Returns:
        Current price (0-1) or None
    """
    try:
        response = requests.get(
            f"https://clob.polymarket.com/price",
            params={"token_id": token_id, "side": "sell"},
            timeout=10
        )

        if response.status_code == 200:
            data = response.json()
            return float(data.get('price', 0))

    except Exception as e:
        logger.debug(f"Error fetching token price: {e}")

    return None


def get_multiple_token_prices(token_ids: List[str]) -> Dict[str, float]:
    """
    Get current prices for multiple tokens.

    Args:
        token_ids: List of CLOB token IDs

    Returns:
        Dict of {token_id: price}
    """
    prices = {}
    for token_id in token_ids:
        price = get_token_price(token_id)
        if price is not None:
            prices[token_id] = price
        time.sleep(0.1)  # Small delay to avoid rate limiting
    return prices
