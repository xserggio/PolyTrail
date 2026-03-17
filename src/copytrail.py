#!/usr/bin/env python3
"""
CopyTrail Bot for Polymarket
Monitors target wallets and copies their trades automatically.
"""

import os
import sys
import json
import time
import math
import logging
import requests
from datetime import datetime
from typing import Optional, Tuple, Dict
from decimal import Decimal, ROUND_DOWN
from dotenv import load_dotenv

# Add parent directory to path for imports
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

# Load .env from project root
load_dotenv(os.path.join(PROJECT_DIR, '.env'))

from src.wallet_monitor import WalletMonitor, Trade
from src.position_tracker import PositionTracker

# Cache for real positions (refreshed periodically)
_real_positions_cache = {}
_real_positions_cache_time = 0
POSITIONS_CACHE_TTL = 10  # Refresh every 10 seconds

# LOCAL tracking of positions we own (immediate, no API delay)
# This is the SOURCE OF TRUTH for "do we own this token?"
_owned_tokens = set()  # Set of token_ids we own


def invalidate_positions_cache():
    """Invalidate the positions cache after a buy/sell."""
    global _real_positions_cache_time
    _real_positions_cache_time = 0


def mark_token_owned(token_id: str):
    """Mark a token as owned (called after successful buy)."""
    _owned_tokens.add(token_id)


def mark_token_sold(token_id: str):
    """Mark a token as sold (called after successful sell)."""
    _owned_tokens.discard(token_id)


def is_token_owned(token_id: str) -> bool:
    """Check if we own a token (local tracking)."""
    return token_id in _owned_tokens

# =============================================================================
# LOGGING SETUP
# =============================================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('copytrail.log')
    ]
)
logger = logging.getLogger(__name__)

# =============================================================================
# ENVIRONMENT VARIABLES
# =============================================================================
WALLET_ADDRESS = os.getenv('COPYTRAIL_WALLET_ADDRESS', '')
PRIVATE_KEY = os.getenv('COPYTRAIL_PRIVATE_KEY', '')
API_KEY = os.getenv('COPYTRAIL_API_KEY', '')
API_SECRET = os.getenv('COPYTRAIL_API_SECRET', '')
API_PASSPHRASE = os.getenv('COPYTRAIL_API_PASSPHRASE', '')

# Discord Webhooks
DISCORD_WEBHOOK_BUYS = os.getenv('COPYTRAIL_WEBHOOK_BUYS', '')
DISCORD_WEBHOOK_SELLS = os.getenv('COPYTRAIL_WEBHOOK_SELLS', '')
DISCORD_WEBHOOK_CLAIMS = os.getenv('COPYTRAIL_WEBHOOK_CLAIMS', '')
DISCORD_WEBHOOK_LOSSES = os.getenv('COPYTRAIL_WEBHOOK_LOSSES', '')

# =============================================================================
# PATHS
# =============================================================================
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, 'config', 'copytrail.json')
STATE_PATH = os.path.join(PROJECT_ROOT, 'data', 'copytrail_state.json')

# Ensure data directory exists
os.makedirs(os.path.join(PROJECT_ROOT, 'data'), exist_ok=True)


# =============================================================================
# DISCORD ALERTS
# =============================================================================
def send_alert(message: str, channel: str = "default"):
    """Send Discord alert to appropriate channel."""
    webhook_map = {
        "buy": DISCORD_WEBHOOK_BUYS,
        "sell": DISCORD_WEBHOOK_SELLS,
        "claim": DISCORD_WEBHOOK_CLAIMS,
        "loss": DISCORD_WEBHOOK_LOSSES,
    }

    webhook_url = webhook_map.get(channel, DISCORD_WEBHOOK_BUYS)
    if not webhook_url:
        return

    try:
        # Color based on channel
        color_map = {
            "buy": 0x00FF00,    # Green
            "sell": 0x0000FF,   # Blue
            "claim": 0xFFD700,  # Gold
            "loss": 0xFF0000,   # Red
        }
        color = color_map.get(channel, 0x808080)

        payload = {"embeds": [{"description": message, "color": color}]}
        requests.post(webhook_url, json=payload, timeout=10)
    except Exception as e:
        logger.debug(f"Discord alert error: {e}")


# =============================================================================
# COPYTRAIL BOT CLASS
# =============================================================================
class CopyTrail:
    """Main CopyTrail bot that monitors wallets and copies trades."""

    def __init__(self, config_path: str = CONFIG_PATH):
        self.config_path = config_path
        self.config = self._load_config()

        # State file path
        self.state_file = STATE_PATH

        # Initialize components
        self.positions = PositionTracker(self.state_file)
        self.wallet_monitor = WalletMonitor(self.state_file)

        # CLOB client (lazy init)
        self._clob_client = None

        # CTF approval cache
        self._ctf_approved = False

        # Set starting balance from config
        if self.config['settings'].get('starting_balance', 0) > 0:
            if self.positions.starting_balance == 0:
                self.positions.set_starting_balance(self.config['settings']['starting_balance'])

        logger.info(f"CopyTrail initialized with {len(self.config['wallets'])} wallets to monitor")

    def _load_config(self) -> Dict:
        """Load configuration from JSON file."""
        try:
            with open(self.config_path, 'r') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error loading config: {e}")
            return {"wallets": [], "settings": {"poll_interval": 5, "dry_run": True}, "filters": {}}

    def reload_config(self):
        """Reload configuration from file."""
        self.config = self._load_config()
        logger.info("Config reloaded")

    def get_real_positions(self) -> Dict[str, float]:
        """Get actual positions from Polymarket API (cached).

        Returns:
            Dict mapping token_id to shares held
        """
        global _real_positions_cache, _real_positions_cache_time, _owned_tokens

        now = time.time()
        if now - _real_positions_cache_time < POSITIONS_CACHE_TTL and _real_positions_cache:
            return _real_positions_cache

        try:
            positions = self.wallet_monitor.get_wallet_positions(WALLET_ADDRESS)
            # Build dict: token_id -> shares
            _real_positions_cache = {}
            for pos in positions:
                token_id = pos.get('asset', '')
                shares = float(pos.get('size', 0))
                if token_id and shares > 0.01:
                    _real_positions_cache[token_id] = shares
                    # Sync local tracking with API
                    _owned_tokens.add(token_id)

            _real_positions_cache_time = now
            logger.debug(f"Refreshed positions: {len(_real_positions_cache)} from API, {len(_owned_tokens)} in local tracking")
            return _real_positions_cache

        except Exception as e:
            logger.warning(f"Error fetching real positions: {e}")
            return _real_positions_cache  # Return stale cache on error

    def has_real_position(self, token_id: str) -> bool:
        """Check if we have a position for this token.

        Uses LOCAL tracking as primary source (immediate, no API delay).
        Falls back to API check.
        """
        # LOCAL tracking is the source of truth (immediate)
        if is_token_owned(token_id):
            logger.debug(f"[POSITION CHECK] {token_id[:20]}... -> OWNED (local tracking)")
            return True

        # Also check API (in case we have positions from before bot started)
        real_positions = self.get_real_positions()
        in_api = token_id in real_positions and real_positions[token_id] > 0.01
        if in_api:
            # Sync to local tracking
            mark_token_owned(token_id)
            logger.debug(f"[POSITION CHECK] {token_id[:20]}... -> OWNED (from API)")
        return in_api

    def get_clob_client(self):
        """Get or create CLOB client (lazy initialization)."""
        if self._clob_client is None:
            try:
                from py_clob_client.client import ClobClient
                from py_clob_client.clob_types import ApiCreds

                if not WALLET_ADDRESS or not PRIVATE_KEY:
                    logger.error("Missing wallet credentials in environment")
                    return None

                self._clob_client = ClobClient(
                    "https://clob.polymarket.com",
                    key=PRIVATE_KEY,
                    chain_id=137,
                    creds=ApiCreds(
                        api_key=API_KEY,
                        api_secret=API_SECRET,
                        api_passphrase=API_PASSPHRASE
                    ),
                    funder=WALLET_ADDRESS
                )
                logger.info("CLOB client created")
            except Exception as e:
                logger.error(f"Failed to create CLOB client: {e}")
                return None
        return self._clob_client

    def get_usdc_balance(self) -> float:
        """Get USDC balance directly from Polygon blockchain."""
        try:
            from web3 import Web3

            RPC_URLS = [
                "https://polygon.llamarpc.com",
                "https://polygon-rpc.com",
                "https://rpc.ankr.com/polygon",
                "https://rpc-mainnet.matic.quiknode.pro",
                "https://polygon-mainnet.public.blastapi.io",
            ]

            # USDC.e on Polygon (bridged)
            USDC_E = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"
            # Native USDC on Polygon
            USDC_NATIVE = "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359"

            abi = [{'constant': True, 'inputs': [{'name': 'account', 'type': 'address'}], 'name': 'balanceOf', 'outputs': [{'name': '', 'type': 'uint256'}], 'type': 'function'}]

            for rpc_url in RPC_URLS:
                try:
                    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={'timeout': 10}))
                    if not w3.is_connected():
                        continue

                    wallet_checksum = w3.to_checksum_address(WALLET_ADDRESS)
                    total_balance = 0.0

                    # Check USDC.e balance
                    usdc_e = w3.eth.contract(address=USDC_E, abi=abi)
                    balance_e = usdc_e.functions.balanceOf(wallet_checksum).call() / 1e6
                    total_balance += balance_e

                    # Check native USDC balance
                    usdc_native = w3.eth.contract(address=USDC_NATIVE, abi=abi)
                    balance_native = usdc_native.functions.balanceOf(wallet_checksum).call() / 1e6
                    total_balance += balance_native

                    logger.info(f"[BALANCE] USDC.e: ${balance_e:.2f}, USDC: ${balance_native:.2f}, Total: ${total_balance:.2f}")
                    return total_balance

                except Exception as e:
                    logger.debug(f"[BALANCE] RPC {rpc_url} failed: {e}")
                    continue

            logger.error("[BALANCE] All RPCs failed!")
            return 0.0

        except Exception as e:
            logger.error(f"[BALANCE] Error: {e}")
        return 0.0

    def _ensure_ctf_approved(self) -> bool:
        """Ensure CTF tokens are approved for all Polymarket exchange contracts (on-chain).

        Uses cache to avoid repeated RPC calls.
        """
        if self._ctf_approved:
            return True

        try:
            from web3 import Web3
            from eth_account import Account

            # Contract addresses
            CTF_ADDRESS = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"
            CTF_EXCHANGE = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"
            NEG_RISK_EXCHANGE = "0xC5d563A36AE78145C45a50134d48A1215220f80a"
            NEG_RISK_ADAPTER = "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296"

            CTF_ABI = [
                {"constant": False, "inputs": [{"name": "operator", "type": "address"}, {"name": "approved", "type": "bool"}], "name": "setApprovalForAll", "outputs": [], "type": "function"},
                {"constant": True, "inputs": [{"name": "account", "type": "address"}, {"name": "operator", "type": "address"}], "name": "isApprovedForAll", "outputs": [{"name": "", "type": "bool"}], "type": "function"}
            ]

            # Connect to Polygon (multiple RPCs for fallback)
            RPC_URLS = [
                "https://polygon.drpc.org",
                "https://1rpc.io/matic",
                "https://polygon-bor-rpc.publicnode.com",
                "https://polygon.llamarpc.com",
                "https://polygon-rpc.com"
            ]
            w3 = None
            for rpc in RPC_URLS:
                try:
                    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={'timeout': 15}))
                    if w3.is_connected():
                        logger.info(f"[CTF] Connected to {rpc}")
                        break
                except:
                    continue

            if not w3 or not w3.is_connected():
                logger.error("[CTF] Could not connect to Polygon RPC")
                return False

            ctf = w3.eth.contract(address=CTF_ADDRESS, abi=CTF_ABI)
            account = Account.from_key(PRIVATE_KEY)

            CONTRACTS_TO_APPROVE = [
                ("CTF Exchange", CTF_EXCHANGE),
                ("Neg Risk Exchange", NEG_RISK_EXCHANGE),
                ("Neg Risk Adapter", NEG_RISK_ADAPTER),
            ]

            # Get nonce with retry
            nonce = -1
            for _ in range(5):
                try:
                    nonce = w3.eth.get_transaction_count(account.address, 'pending')
                    break
                except Exception as e:
                    if "rate limit" in str(e).lower() or "-32090" in str(e):
                        logger.warning("[CTF] Rate limit getting nonce, waiting 5s...")
                        time.sleep(5)
                    else:
                        raise e

            if nonce == -1:
                logger.error("[CTF] Failed to get nonce after retries")
                return False

            all_approved = True

            for name, spender in CONTRACTS_TO_APPROVE:
                retries = 3
                contract_approved = False

                while retries > 0:
                    try:
                        spender_checksum = w3.to_checksum_address(spender)

                        # Check if already approved
                        is_approved = ctf.functions.isApprovedForAll(account.address, spender_checksum).call()

                        if is_approved:
                            logger.info(f"[CTF] {name} already approved ✓")
                            contract_approved = True
                            break

                        logger.info(f"[CTF] {name} needs approval, submitting tx...")

                        # Use network gas price + 20% to ensure quick confirmation
                        network_gas = w3.eth.gas_price
                        gas_price = int(network_gas * 1.2)  # 20% premium

                        tx = ctf.functions.setApprovalForAll(spender_checksum, True).build_transaction({
                            'from': account.address,
                            'gas': 60000,
                            'gasPrice': gas_price,
                            'nonce': nonce,
                            'chainId': 137
                        })

                        signed_tx = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
                        tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
                        logger.info(f"[CTF] TX submitted: {tx_hash.hex()[:20]}... (gas: {gas_price / 1e9:.0f} gwei)")

                        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
                        if receipt.status == 1:
                            logger.info(f"[CTF] {name} approved ✓")
                            contract_approved = True
                            nonce += 1
                        else:
                            # TX reverted - check if it's actually approved now (race condition)
                            logger.warning(f"[CTF] {name} tx reverted, verifying approval status...")
                            time.sleep(2)
                            is_approved_now = ctf.functions.isApprovedForAll(account.address, spender_checksum).call()
                            if is_approved_now:
                                logger.info(f"[CTF] {name} is approved despite revert ✓")
                                contract_approved = True
                            else:
                                logger.error(f"[CTF] {name} approval FAILED - not approved")
                                retries -= 1
                                continue  # Try again

                        break  # Exit retry loop

                    except Exception as e:
                        error_str = str(e).lower()
                        if "rate limit" in error_str or "-32090" in str(e):
                            logger.warning(f"[CTF] Rate limit for {name}, waiting 5s... (Retries: {retries})")
                            time.sleep(5)
                            retries -= 1
                        elif "not in the chain" in error_str or "timeout" in error_str:
                            logger.warning(f"[CTF] TX timeout for {name}, refreshing nonce...")
                            time.sleep(5)
                            try:
                                nonce = w3.eth.get_transaction_count(account.address, 'pending')
                            except:
                                pass
                            retries -= 1
                        elif "underpriced" in error_str or "replacement" in error_str:
                            logger.warning(f"[CTF] Nonce conflict for {name}, refreshing...")
                            time.sleep(3)
                            try:
                                nonce = w3.eth.get_transaction_count(account.address, 'pending')
                            except:
                                pass
                            retries -= 1
                        else:
                            logger.error(f"[CTF] Error for {name}: {e}")
                            break

                if not contract_approved:
                    all_approved = False
                    logger.error(f"[CTF] Failed to approve {name} after all retries")

            if all_approved:
                self._ctf_approved = True
                logger.info("[CTF] All contracts approved ✓")
                return True
            else:
                logger.error("[CTF] Some contracts failed approval - will retry next trade")
                return False

        except Exception as e:
            logger.error(f"[CTF] Approval failed: {e}")
            return False

    def _ensure_usdc_approved(self) -> bool:
        """Approve USDC.e for Polymarket exchange contracts (on-chain).

        Only approves USDC.e (not native USDC) to 3 contracts.
        """
        time.sleep(5)  # Cooldown after CTF check

        try:
            from web3 import Web3
            from eth_account import Account

            # Constants
            USDC_ADDRESS = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"  # USDC.e (Polygon)

            # Contracts that need USDC spending permission
            CONTRACTS_TO_APPROVE = [
                ("CTF Exchange", "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"),
                ("Neg Risk Exchange", "0xC5d563A36AE78145C45a50134d48A1215220f80a"),
                ("Neg Risk Adapter", "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296")
            ]

            ERC20_ABI = [
                {"constant": False, "inputs": [{"name": "spender", "type": "address"}, {"name": "amount", "type": "uint256"}], "name": "approve", "outputs": [{"name": "", "type": "bool"}], "type": "function"},
                {"constant": True, "inputs": [{"name": "owner", "type": "address"}, {"name": "spender", "type": "address"}], "name": "allowance", "outputs": [{"name": "", "type": "uint256"}], "type": "function"},
                {"constant": True, "inputs": [{"name": "account", "type": "address"}], "name": "balanceOf", "outputs": [{"name": "", "type": "uint256"}], "type": "function"},
                {"constant": True, "inputs": [], "name": "decimals", "outputs": [{"name": "", "type": "uint8"}], "type": "function"}
            ]

            # Connect to Polygon
            RPC_URLS = [
                "https://polygon.drpc.org",
                "https://1rpc.io/matic",
                "https://polygon-bor-rpc.publicnode.com",
                "https://polygon.llamarpc.com",
                "https://polygon-rpc.com"
            ]
            w3 = None
            for rpc in RPC_URLS:
                try:
                    w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={'timeout': 15}))
                    if w3.is_connected():
                        break
                except:
                    continue

            if not w3 or not w3.is_connected():
                logger.error("USDC Approval: Could not connect to Polygon RPC")
                return False

            account = Account.from_key(PRIVATE_KEY)
            usdc = w3.eth.contract(address=USDC_ADDRESS, abi=ERC20_ABI)

            # 1. Log Balance (With Retry)
            retries = 3
            while retries > 0:
                try:
                    bal = usdc.functions.balanceOf(account.address).call()
                    decimals = usdc.functions.decimals().call()
                    human_bal = bal / (10**decimals)
                    logger.info(f"💰 CopyTrail USDC.e Balance: ${human_bal:.2f}")

                    if human_bal < 1.0:
                        logger.warning("⚠️ CRITICAL: Low USDC.e Balance! Fund your wallet.")
                    break
                except Exception as e:
                    if "rate limit" in str(e).lower() or "-32090" in str(e):
                        logger.warning(f"Rate limit hit checking balance, waiting 5s... (Retries left: {retries})")
                        time.sleep(5)
                        retries -= 1
                    else:
                        logger.error(f"Failed to check USDC balance: {e}")
                        break

            # 2. Get Nonce (With Retry)
            nonce = -1
            retries = 5
            while retries > 0:
                try:
                    nonce = w3.eth.get_transaction_count(account.address, 'pending')
                    break
                except Exception as e:
                    if "rate limit" in str(e).lower() or "-32090" in str(e):
                         logger.warning("Rate limit getting nonce, waiting 5s...")
                         time.sleep(5)
                         retries -= 1
                    else:
                        raise e

            if nonce == -1:
                logger.error("Failed to retrieve nonce after retries")
                return False

            # 3. Loop Approvals
            MAX_UINT = 2**256 - 1
            approved_count = 0

            for name, address in CONTRACTS_TO_APPROVE:
                retries = 3
                while retries > 0:
                    try:
                        spender = w3.to_checksum_address(address)

                        # Check Allowance
                        current_allowance = usdc.functions.allowance(account.address, spender).call()

                        if current_allowance > 10000 * 1e6:  # > $10k
                            logger.info(f"USDC Allowance: {name} already approved ✓")
                            approved_count += 1
                            break  # Success, move to next contract

                        logger.info(f"USDC Allowance: Approving {name}...")

                        # Use network gas price + 30% to ensure confirmation
                        network_gas = w3.eth.gas_price
                        gas_price = int(network_gas * 1.3)

                        tx = usdc.functions.approve(spender, MAX_UINT).build_transaction({
                            'from': account.address,
                            'gas': 100000,  # 100k for proxy contracts
                            'gasPrice': gas_price,
                            'nonce': nonce,
                            'chainId': 137
                        })

                        signed_tx = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
                        tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
                        logger.info(f"   -> TX {tx_hash.hex()[:20]}... submitted (gas: {gas_price / 1e9:.0f} gwei)")

                        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
                        if receipt.status == 1:
                            logger.info(f"   -> {name} Success ✓")
                            approved_count += 1
                            nonce += 1  # Increment nonce ONLY on success
                            break
                        else:
                            logger.warning(f"   -> {name} Reverted, retrying... (Retries left: {retries})")
                            time.sleep(3)
                            try:
                                nonce = w3.eth.get_transaction_count(account.address, 'pending')
                            except:
                                pass
                            retries -= 1

                    except Exception as e:
                        err_str = str(e).lower()
                        if "rate limit" in err_str or "-32090" in str(e):
                            logger.warning(f"Rate limit hit for {name}, waiting 10s... (Retries left: {retries})")
                            time.sleep(10)
                            retries -= 1
                        elif "not in the chain" in err_str or "timeout" in err_str:
                            # TX might still be pending - refresh nonce and retry
                            logger.warning(f"TX timeout for {name}, refreshing nonce...")
                            time.sleep(5)
                            try:
                                nonce = w3.eth.get_transaction_count(account.address, 'pending')
                            except:
                                pass
                            retries -= 1
                        elif "underpriced" in err_str or "replacement" in err_str:
                            # Nonce conflict - refresh and retry with higher gas
                            logger.warning(f"Nonce conflict for {name}, refreshing...")
                            time.sleep(3)
                            try:
                                nonce = w3.eth.get_transaction_count(account.address, 'pending')
                            except:
                                pass
                            retries -= 1
                        else:
                            logger.error(f"Error approving {name}: {e}")
                            break

                # Delay between contracts
                time.sleep(2)

            return True  # Return true even if some fail

        except Exception as e:
            logger.error(f"USDC Approval failed: {e}")
            return False

    def execute_buy(self, token_id: str, amount: float, market_title: str = "") -> Tuple[bool, Optional[str], float, float]:
        """
        Execute market buy order with retry logic.

        Returns:
            (success, order_id, filled_usdc, filled_shares)
        """
        from py_clob_client.order_builder.constants import BUY
        from py_clob_client.clob_types import MarketOrderArgs, OrderType

        # Round to 2 decimals
        d_amt = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        rounded_amount = float(d_amt)

        if rounded_amount < 1.0:
            logger.warning(f"Amount too small after rounding: ${rounded_amount}")
            return False, None, 0.0, 0.0

        # Check dry run
        if self.config['settings'].get('dry_run', True):
            logger.info(f"[DRY RUN] Would buy ${rounded_amount} of {market_title}")
            return True, "dry_run_id", rounded_amount, rounded_amount / 0.5

        total_filled_amount = 0.0
        total_filled_shares = 0.0
        last_order_id = None

        for fill_cycle in range(3):  # Max 3 partial fill attempts
            remaining = rounded_amount - total_filled_amount
            if remaining < 1.0:
                break

            if fill_cycle > 0:
                logger.info(f"Partial fill retry {fill_cycle + 1}/3: ${remaining:.2f} remaining")
                time.sleep(1.0)

            for attempt in range(3):  # Network retries
                try:
                    client = self.get_clob_client()
                    if not client:
                        return False, None, total_filled_amount, total_filled_shares

                    if attempt == 0 and fill_cycle == 0:
                        logger.info(f"BUY: ${remaining:.2f} - {market_title[:50]}...")

                    order_args = MarketOrderArgs(
                        token_id=token_id,
                        amount=round(remaining, 2),
                        side=BUY
                    )

                    signed = client.create_market_order(order_args)
                    result = client.post_order(signed, OrderType.FAK)

                    if result and result.get('success'):
                        order_id = result.get('orderID', '')
                        last_order_id = order_id

                        this_fill_amt = float(result.get('makingAmount', 0) or 0)
                        this_fill_shs = float(result.get('takingAmount', 0) or 0)

                        logger.info(f"BUY SUCCESS: {order_id} | ${this_fill_amt:.2f} | {this_fill_shs:.2f} shares")

                        total_filled_amount += this_fill_amt
                        total_filled_shares += this_fill_shs
                        break  # Exit retry loop
                    else:
                        err = result.get('errorMsg') if result else "Unknown error"
                        logger.error(f"BUY FAILED: {err}")
                        break

                except Exception as e:
                    error_msg = str(e)
                    is_retryable = any(x in error_msg.lower() for x in ['500', 'timeout', 'connection'])

                    if is_retryable and attempt < 2:
                        time.sleep(1.5)
                        continue

                    logger.error(f"Buy error: {error_msg}")
                    break

        # Sync balance after buy
        if total_filled_amount > 0:
            try:
                from py_clob_client.clob_types import BalanceAllowanceParams, AssetType
                client = self.get_clob_client()
                if client:
                    client.update_balance_allowance(BalanceAllowanceParams(
                        asset_type=AssetType.CONDITIONAL,
                        token_id=token_id
                    ))
            except:
                pass

            return True, last_order_id, total_filled_amount, total_filled_shares

        return False, None, 0.0, 0.0

    def execute_sell(self, token_id: str, shares: float, price: float, market_title: str = "") -> Tuple[bool, float]:
        """
        Execute sell order.

        Returns:
            (success, usdc_received)
        """
        from py_clob_client.order_builder.constants import SELL
        from py_clob_client.clob_types import MarketOrderArgs, OrderType

        # Round shares to 2 decimals (floor to avoid over-selling)
        shares = math.floor(shares * 100) / 100

        if shares <= 0:
            logger.warning("No shares to sell")
            return False, 0.0

        # Check dry run
        if self.config['settings'].get('dry_run', True):
            estimated_usdc = shares * price
            logger.info(f"[DRY RUN] Would sell {shares:.2f} shares of {market_title}")
            return True, estimated_usdc

        try:
            client = self.get_clob_client()
            if not client:
                return False, 0.0

            logger.info(f"SELL: {shares:.2f} shares @ {price:.2%} - {market_title[:50]}...")

            # Use market sell (FAK)
            order_args = MarketOrderArgs(
                token_id=token_id,
                amount=shares,
                side=SELL
            )

            signed = client.create_market_order(order_args)
            result = client.post_order(signed, OrderType.FAK)

            if result and result.get('success'):
                usdc_received = float(result.get('takingAmount', 0) or 0)
                shares_sold = float(result.get('makingAmount', 0) or 0)

                logger.info(f"SELL SUCCESS: {shares_sold:.2f} shares -> ${usdc_received:.2f}")
                return True, usdc_received
            else:
                err = result.get('errorMsg') if result else "Unknown error"
                logger.error(f"SELL FAILED: {err}")
                return False, 0.0

        except Exception as e:
            logger.error(f"Sell error: {e}")
            return False, 0.0

    def get_price_multiplier(self, price: float) -> float:
        """Get bet size multiplier based on market price.

        Args:
            price: Market price (0.0 to 1.0)

        Returns:
            Multiplier to apply to base bet_amount
        """
        multipliers = self.config.get('price_multipliers', {})
        if not multipliers:
            return 1.0

        # Convert price to percentage (0-100)
        pct = int(price * 100)

        # Determine which bracket (e.g., 25% -> "20-30")
        lower = (pct // 10) * 10
        upper = lower + 10
        bracket = f"{lower}-{upper}"

        multiplier = multipliers.get(bracket, 1.0)
        logger.debug(f"[SIZING] Price {price:.0%} -> bracket {bracket} -> multiplier {multiplier}x")
        return multiplier

    def process_trade(self, trade: Trade, wallet_cfg: Dict):
        """Process a detected trade from a monitored wallet."""

        if trade.side == 'BUY':
            self._process_buy(trade, wallet_cfg)
        elif trade.side == 'SELL':
            self._process_sell(trade, wallet_cfg)

    def _process_buy(self, trade: Trade, wallet_cfg: Dict):
        """Process a BUY trade from monitored wallet."""

        # Check if we already have REAL position on Polymarket (source of truth)
        if self.has_real_position(trade.token_id):
            logger.info(f"[{wallet_cfg['name']}] SKIP BUY: Already own {trade.market_title[:40]}...")
            return

        # Check max price filter
        max_price = self.config['filters'].get('max_price', 0.95)
        if trade.price > max_price:
            logger.info(f"[{wallet_cfg['name']}] SKIP BUY: Price {trade.price:.0%} > max {max_price:.0%}")
            return

        # Check excluded markets
        excluded = self.config['filters'].get('excluded_markets', [])
        if trade.market_slug in excluded:
            logger.info(f"[{wallet_cfg['name']}] SKIP BUY: Market excluded")
            return

        # Check balance and calculate bet amount with price multiplier
        usdc_balance = self.get_usdc_balance()
        base_bet = wallet_cfg.get('bet_amount', 10)
        multiplier = self.get_price_multiplier(trade.price)
        bet_amount = round(base_bet * multiplier, 2)

        if usdc_balance < bet_amount:
            logger.warning(f"SKIP BUY: Balance ${usdc_balance:.2f} < bet ${bet_amount}")
            return

        # Execute buy
        logger.info(f"[{wallet_cfg['name']}] COPY BUY: {trade.market_title[:50]} ({trade.outcome}) @ {trade.price:.0%} | Bet: ${base_bet} x {multiplier} = ${bet_amount}")

        # Mark token as owned BEFORE buy attempt (prevents race condition)
        # If buy fails, we'll remove it from tracking
        mark_token_owned(trade.token_id)

        success, order_id, filled_usdc, filled_shares = self.execute_buy(
            token_id=trade.token_id,
            amount=bet_amount,
            market_title=trade.market_title
        )

        if success and filled_shares > 0:

            # Invalidate positions cache
            invalidate_positions_cache()

            # Record position
            self.positions.add_position(
                token_id=trade.token_id,
                shares=filled_shares,
                entry_price=trade.price,
                usdc_spent=filled_usdc,
                market_title=trade.market_title,
                outcome=trade.outcome,
                copied_from=wallet_cfg['name'],
                market_slug=trade.market_slug
            )

            # Send alert
            send_alert(
                f"**COPY BUY**\n"
                f"From: {wallet_cfg['name']}\n"
                f"Market: {trade.market_title[:60]}\n"
                f"Outcome: {trade.outcome} @ {trade.price:.0%}\n"
                f"Bet: ${filled_usdc:.2f} ({filled_shares:.2f} shares)",
                "buy"
            )
        else:
            # Buy failed - remove from local tracking so we can retry later
            mark_token_sold(trade.token_id)
            logger.warning(f"[{wallet_cfg['name']}] BUY FAILED: Removed {trade.token_id[:20]}... from tracking")

    def _process_sell(self, trade: Trade, wallet_cfg: Dict):
        """Process a SELL trade from monitored wallet."""

        # Check if copy_sells is enabled
        if not wallet_cfg.get('copy_sells', True):
            logger.info(f"[{wallet_cfg['name']}] SKIP SELL: copy_sells disabled")
            return

        # Check if we have REAL position on Polymarket
        if not self.has_real_position(trade.token_id):
            logger.info(f"[{wallet_cfg['name']}] SKIP SELL: No position in {trade.market_title[:40]}...")
            return

        # Only sell if the signal comes from the same wallet that bought
        local_pos = self.positions.get_position(trade.token_id)
        original_wallet = local_pos.get('copied_from', '') if local_pos else ''
        if original_wallet != wallet_cfg['name']:
            if original_wallet:
                logger.info(f"[{wallet_cfg['name']}] SKIP SELL: Position owned by {original_wallet}, not {wallet_cfg['name']}")
            else:
                logger.info(f"[{wallet_cfg['name']}] SKIP SELL: Manual position (no copied_from), ignoring bot sell")
            return

        # Get actual shares from blockchain
        client = self.get_clob_client()
        actual_shares = self.positions.get_actual_shares(trade.token_id, client)

        if actual_shares <= 0:
            logger.warning(f"No shares to sell for {trade.market_title[:40]}")
            return

        # Sell 99.9% to avoid allowance errors, rounded to 2 decimals
        shares_to_sell = math.floor(actual_shares * 0.999 * 100) / 100

        logger.info(f"[{wallet_cfg['name']}] COPY SELL: {trade.market_title[:50]} - {shares_to_sell:.2f} shares")

        success, usdc_received = self.execute_sell(
            token_id=trade.token_id,
            shares=shares_to_sell,
            price=trade.price,
            market_title=trade.market_title
        )

        if success:
            # Mark token as sold IMMEDIATELY (local tracking)
            mark_token_sold(trade.token_id)

            # Invalidate positions cache
            invalidate_positions_cache()

            # Close position and get profit
            profit = self.positions.close_position(
                token_id=trade.token_id,
                exit_price=trade.price,
                usdc_received=usdc_received
            )

            # Send alert
            channel = "sell" if profit >= 0 else "loss"
            emoji = "+" if profit >= 0 else ""

            send_alert(
                f"**COPY SELL**\n"
                f"From: {wallet_cfg['name']}\n"
                f"Market: {trade.market_title[:60]}\n"
                f"P&L: {emoji}${profit:.2f}",
                channel
            )

    def run(self):
        """Main loop - monitor wallets and copy trades."""
        logger.info("=" * 60)
        logger.info("CopyTrail Bot Started")
        logger.info(f"Monitoring {len([w for w in self.config['wallets'] if w.get('enabled')])} wallets")
        logger.info(f"Dry Run: {self.config['settings'].get('dry_run', True)}")
        logger.info("=" * 60)

        # CRITICAL: Initialize _owned_tokens from existing positions BEFORE main loop
        # This prevents re-buying markets we already own from before bot started
        logger.info("[STARTUP] Loading existing positions into local tracking...")
        existing_positions = self.get_real_positions()
        logger.info(f"[STARTUP] Loaded {len(_owned_tokens)} existing positions into tracking")

        # Ensure approvals before starting (only in live mode)
        # BLOCKING INITIALIZATION - retry until permissions confirmed
        if not self.config['settings'].get('dry_run', True):
            while True:
                logger.info("[STARTUP] Checking CTF approvals...")
                ctf_ok = self._ensure_ctf_approved()

                logger.info("[STARTUP] Checking USDC approvals...")
                usdc_ok = self._ensure_usdc_approved()

                if ctf_ok and usdc_ok:
                    logger.info("[STARTUP] All permissions verified ✓")
                    break
                else:
                    logger.warning("[STARTUP] Permissions check failed, retrying in 15s...")
                    time.sleep(15)

        poll_interval = self.config['settings'].get('poll_interval', 5)

        while True:
            try:
                # Track attempted markets THIS cycle to avoid duplicates
                # (e.g., trader buys same market 3 times, we only copy once)
                attempted_this_cycle = set()

                for wallet_cfg in self.config['wallets']:
                    if not wallet_cfg.get('enabled', False):
                        continue

                    # Get new trades
                    trades = self.wallet_monitor.get_new_trades(
                        wallet_address=wallet_cfg['address'],
                        wallet_name=wallet_cfg['name']
                    )

                    # Process each trade
                    for trade in trades:
                        if trade.side == 'BUY':
                            # SKIP if we already have a REAL position on Polymarket
                            if self.has_real_position(trade.token_id):
                                logger.info(f"[{wallet_cfg['name']}] SKIP BUY: Already own {trade.market_title[:40]}...")
                                continue

                            # SKIP if already attempted this cycle (trader made multiple buys)
                            if trade.token_id in attempted_this_cycle:
                                logger.info(f"[{wallet_cfg['name']}] SKIP BUY: Already attempted this cycle")
                                continue

                            # Mark as attempted BEFORE processing (so even if buy fails, we don't retry this cycle)
                            attempted_this_cycle.add(trade.token_id)
                        else:
                            # Log SELL trades detected
                            logger.info(f"[{wallet_cfg['name']}] DETECTED SELL: {trade.market_title[:40]}...")

                        self.process_trade(trade, wallet_cfg)

                time.sleep(poll_interval)

            except KeyboardInterrupt:
                logger.info("Shutting down...")
                break
            except Exception as e:
                logger.error(f"Error in main loop: {e}")
                time.sleep(poll_interval)


# =============================================================================
# MAIN ENTRY POINT
# =============================================================================
def main():
    """Main entry point."""
    # Check credentials
    if not WALLET_ADDRESS or not PRIVATE_KEY:
        print("ERROR: Missing COPYTRAIL_WALLET_ADDRESS or COPYTRAIL_PRIVATE_KEY")
        print("Please set environment variables before running.")
        sys.exit(1)

    bot = CopyTrail()
    bot.run()


if __name__ == "__main__":
    main()
