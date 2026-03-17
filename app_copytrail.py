#!/usr/bin/env python3
"""
CopyTrail GUI - Dashboard and Manual Trading Interface
Runs on port 8081, styled to match app_nicegui.py
"""

import asyncio
import os
import sys
import json
import math
import time
import logging
import requests
from datetime import datetime
from typing import Dict, List, Optional

# Ensure we run in the script's directory
try:
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
except:
    pass

# Load environment
from dotenv import load_dotenv

app_dir = os.path.dirname(os.path.abspath(__file__))
external_env = os.path.join(app_dir, '.env')
if os.path.exists(external_env):
    load_dotenv(external_env, override=True)
else:
    load_dotenv()

# Setup logging with timestamps
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)

from nicegui import ui, app, run

# Import CopyTrail components
from src.position_tracker import PositionTracker
from src.wallet_monitor import get_token_price, get_multiple_token_prices, WalletMonitor

# =============================================================================
# CONFIGURATION
# =============================================================================
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(PROJECT_ROOT, 'config', 'copytrail.json')
STATE_PATH = os.path.join(PROJECT_ROOT, 'data', 'copytrail_state.json')
PNL_HISTORY_PATH = os.path.join(PROJECT_ROOT, 'data', 'copytrail_pnl_history.json')

# Environment
WALLET_ADDRESS = os.getenv('COPYTRAIL_WALLET_ADDRESS', '')
PRIVATE_KEY = os.getenv('COPYTRAIL_PRIVATE_KEY', '')
API_KEY = os.getenv('COPYTRAIL_API_KEY', '')
API_SECRET = os.getenv('COPYTRAIL_API_SECRET', '')
API_PASSPHRASE = os.getenv('COPYTRAIL_API_PASSPHRASE', '')

# Log credentials status at startup
logger.info(f"[ENV] WALLET: {'SET' if WALLET_ADDRESS else 'MISSING'} ({WALLET_ADDRESS[:10]}...)" if WALLET_ADDRESS else "[ENV] WALLET: MISSING")
logger.info(f"[ENV] PRIVATE_KEY: {'SET' if PRIVATE_KEY else 'MISSING'}")
logger.info(f"[ENV] API_KEY: {'SET' if API_KEY else 'MISSING'}")
logger.info(f"[ENV] API_SECRET: {'SET' if API_SECRET else 'MISSING'} (len={len(API_SECRET)})" if API_SECRET else "[ENV] API_SECRET: MISSING")
logger.info(f"[ENV] API_PASSPHRASE: {'SET' if API_PASSPHRASE else 'MISSING'}")

# Colors (matching app_nicegui.py)
COLORS = {
    'bg_primary': '#0F1112',
    'bg_secondary': '#1C2526',
    'bg_card': '#2C3435',
    'text_primary': '#FFFFFF',
    'text_secondary': '#9CA3AF',
    'accent_green': '#10B981',
    'accent_red': '#EF4444',
    'accent_blue': '#3B82F6',
    'accent_purple': '#8B5CF6',
    'border': '#374151'
}

# =============================================================================
# ON-CHAIN CONSTANTS (for Close Losses / Redeem)
# =============================================================================
CTF_ADDRESS = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"
USDC_CONTRACT = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"
CTF_ABI = [{
    "constant": False,
    "inputs": [
        {"name": "collateralToken", "type": "address"},
        {"name": "parentCollectionId", "type": "bytes32"},
        {"name": "conditionId", "type": "bytes32"},
        {"name": "indexSets", "type": "uint256[]"}
    ],
    "name": "redeemPositions",
    "outputs": [],
    "type": "function"
}]
RPC_URLS = [
    "https://polygon.drpc.org",
    "https://1rpc.io/matic",
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.llamarpc.com",
    "https://polygon-rpc.com"
]


def redeem_position_onchain(condition_id: str) -> tuple:
    """
    Close a losing position by calling redeemPositions on CTF contract.
    Burns the worthless tokens and removes the position from the portfolio.
    Returns: (success: bool, tx_hash: str or None)
    """
    from web3 import Web3
    from eth_account import Account

    if not PRIVATE_KEY:
        logger.error("[CLOSE] No PRIVATE_KEY configured")
        return False, None

    try:
        # Connect to RPC
        w3 = None
        for rpc_url in RPC_URLS:
            try:
                w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={'timeout': 15}))
                if w3.is_connected():
                    break
            except:
                continue

        if not w3 or not w3.is_connected():
            logger.error("[CLOSE] Could not connect to any Polygon RPC")
            return False, None

        account = Account.from_key(PRIVATE_KEY)
        ctf = w3.eth.contract(address=CTF_ADDRESS, abi=CTF_ABI)

        # Parse condition_id
        if condition_id.startswith("0x"):
            condition_bytes = bytes.fromhex(condition_id[2:])
        else:
            condition_bytes = bytes.fromhex(condition_id)

        parent_collection_id = bytes(32)  # 0x0
        index_sets = [1, 2]  # Both outcomes
        usdc_checksum = w3.to_checksum_address(USDC_CONTRACT)

        nonce = w3.eth.get_transaction_count(account.address)
        gas_price = max(w3.eth.gas_price, w3.to_wei('50', 'gwei'))

        tx = ctf.functions.redeemPositions(
            usdc_checksum,
            parent_collection_id,
            condition_bytes,
            index_sets
        ).build_transaction({
            'from': account.address,
            'gas': 300000,
            'gasPrice': gas_price,
            'nonce': nonce,
            'chainId': 137
        })

        signed_tx = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
        tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
        logger.info(f"[CLOSE] TX submitted: {tx_hash.hex()}")

        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)

        if receipt.status == 1:
            logger.info(f"[CLOSE] Redeem SUCCESS: {tx_hash.hex()}")
            return True, tx_hash.hex()
        else:
            logger.error(f"[CLOSE] Redeem FAILED: {tx_hash.hex()}")
            return False, tx_hash.hex()

    except Exception as e:
        logger.error(f"[CLOSE] Error redeeming position: {e}")
        return False, None


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def load_config() -> Dict:
    """Load configuration from JSON file."""
    try:
        with open(CONFIG_PATH, 'r') as f:
            data = json.load(f)
            logger.info(f"[CONFIG] Loaded {len(data.get('wallets', []))} wallets")
            return data
    except Exception as e:
        logger.error(f"[CONFIG] Error loading config: {e}")
        return {"wallets": [], "settings": {"starting_balance": 200}, "filters": {}}


def save_config(config: Dict):
    """Save configuration to JSON file."""
    try:
        with open(CONFIG_PATH, 'w') as f:
            json.dump(config, f, indent=2)
    except Exception as e:
        logger.error(f"Error saving config: {e}")


# Cached CLOB client
_clob_client = None

# Cache last known good balance
_last_good_balance = 0.0

def get_clob_client():
    """Get or create cached CLOB client for trading operations."""
    global _clob_client

    if _clob_client is not None:
        return _clob_client

    try:
        from py_clob_client.client import ClobClient
        from py_clob_client.clob_types import ApiCreds

        if not PRIVATE_KEY:
            logger.error("[CLOB] No PRIVATE_KEY set")
            return None

        if not API_KEY or not API_SECRET or not API_PASSPHRASE:
            logger.error("[CLOB] Missing API credentials")
            return None

        logger.info(f"[CLOB] Creating client with wallet: {WALLET_ADDRESS[:10]}...")

        _clob_client = ClobClient(
            "https://clob.polymarket.com",
            key=PRIVATE_KEY,
            chain_id=137,
            creds=ApiCreds(
                api_key=API_KEY,
                api_secret=API_SECRET,
                api_passphrase=API_PASSPHRASE
            )
        )
        logger.info("[CLOB] Client created successfully")
        return _clob_client
    except Exception as e:
        logger.error(f"[CLOB] Client error: {e}")
        import traceback
        traceback.print_exc()
        return None


def get_usdc_balance() -> float:
    """Get USDC balance directly from Polygon blockchain (same as app_nicegui).

    Returns cached balance if all RPCs fail.
    """
    global _last_good_balance

    try:
        from web3 import Web3

        RPC_URLS = [
            "https://polygon.llamarpc.com",
            "https://polygon-rpc.com",
            "https://rpc.ankr.com/polygon",
            "https://rpc-mainnet.matic.quiknode.pro",
            "https://polygon-mainnet.public.blastapi.io",
        ]

        # USDC.e on Polygon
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

                # Cache successful result
                _last_good_balance = total_balance
                return total_balance

            except Exception as e:
                logger.debug(f"[BALANCE] RPC {rpc_url} failed: {e}")
                continue

        # All RPCs failed - return cached balance
        logger.warning(f"[BALANCE] All RPCs failed, using cached: ${_last_good_balance:.2f}")
        return _last_good_balance

    except Exception as e:
        logger.error(f"[BALANCE] Error: {e}")
        return _last_good_balance


# CTF Approval cache
_ctf_approved = False


def ensure_ctf_approved() -> bool:
    """Ensure CTF tokens are approved for all Polymarket exchange contracts (on-chain).

    Uses cache to avoid repeated RPC calls.
    """
    global _ctf_approved

    # Return immediately if already approved this session
    if _ctf_approved:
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

        # Connect to Polygon
        RPC_URLS = ["https://polygon.llamarpc.com", "https://polygon-rpc.com", "https://rpc.ankr.com/polygon"]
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

        nonce = w3.eth.get_transaction_count(account.address, 'pending')

        for name, spender in CONTRACTS_TO_APPROVE:
            try:
                spender_checksum = w3.to_checksum_address(spender)

                # Check if already approved
                is_approved = ctf.functions.isApprovedForAll(account.address, spender_checksum).call()

                if is_approved:
                    logger.info(f"[CTF] {name} already approved ✓")
                    continue

                logger.info(f"[CTF] {name} needs approval, submitting tx...")

                gas_price = max(w3.eth.gas_price, w3.to_wei('50', 'gwei'))

                tx = ctf.functions.setApprovalForAll(spender_checksum, True).build_transaction({
                    'from': account.address,
                    'gas': 80000,
                    'gasPrice': gas_price,
                    'nonce': nonce,
                    'chainId': 137
                })

                signed_tx = w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
                tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
                logger.info(f"[CTF] TX submitted: {tx_hash.hex()[:20]}...")

                receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=60)
                if receipt.status == 1:
                    logger.info(f"[CTF] {name} approved ✓")
                else:
                    logger.error(f"[CTF] {name} tx reverted")

                nonce += 1
                time.sleep(1)

            except Exception as e:
                logger.error(f"[CTF] Error for {name}: {e}")

        # Mark as approved for this session
        _ctf_approved = True
        logger.info("[CTF] All contracts checked/approved ✓")
        return True

    except Exception as e:
        logger.error(f"[CTF] Approval failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def search_market(query: str) -> Optional[Dict]:
    """Search for a market by slug, URL, or condition ID."""
    logger.debug(f"[SEARCH] Input: {query}")

    try:
        slug = None
        condition_id = None

        # Parse URL if provided
        if 'polymarket.com' in query:
            # Handle: https://polymarket.com/event/slug or /event/slug/condition_id
            parts = query.rstrip('/').split('/')
            logger.debug(f"[SEARCH] URL parts: {parts}")

            for i, p in enumerate(parts):
                if p == 'event' and i + 1 < len(parts):
                    slug = parts[i + 1].split('?')[0]
                    # Check if there's a condition ID after slug
                    if i + 2 < len(parts) and parts[i + 2] and '?' not in parts[i + 2]:
                        potential_cid = parts[i + 2].split('?')[0]
                        if potential_cid.startswith('0x') or len(potential_cid) > 40:
                            condition_id = potential_cid
                    break
        else:
            # Could be a slug or condition ID directly
            query = query.strip()
            if query.startswith('0x') and len(query) > 40:
                condition_id = query
            else:
                slug = query

        logger.debug(f"[SEARCH] Parsed: slug={slug}, condition_id={condition_id}")

        if slug:
            # FIRST: Try as an EVENT (events contain multiple markets)
            logger.debug(f"[SEARCH] Trying events API with slug: {slug}")
            resp = requests.get(
                "https://gamma-api.polymarket.com/events",
                params={"slug": slug},
                timeout=15
            )
            logger.debug(f"[SEARCH] Events response: {resp.status_code}")

            if resp.status_code == 200:
                events = resp.json()
                if events and len(events) > 0:
                    event = events[0]
                    logger.debug(f"[SEARCH] Found event: {event.get('title', 'Unknown')}")

                    # Get markets from the event
                    event_markets = event.get('markets', [])
                    if event_markets and len(event_markets) > 0:
                        # Parse all markets
                        parsed_markets = []
                        for m in event_markets:
                            parsed_markets.append(parse_market_fields(m))

                        logger.debug(f"[SEARCH] Event has {len(parsed_markets)} markets")

                        # Return event info with all markets
                        return {
                            '_is_event': True,
                            '_event_title': event.get('title', 'Unknown Event'),
                            '_markets': parsed_markets
                        }

            # SECOND: Try as a direct market slug
            logger.debug(f"[SEARCH] Trying markets API with slug: {slug}")
            resp = requests.get(
                "https://gamma-api.polymarket.com/markets",
                params={"slug": slug},
                timeout=15
            )
            logger.debug(f"[SEARCH] Markets response (exact): {resp.status_code}")

            if resp.status_code == 200:
                markets = resp.json()
                logger.debug(f"[SEARCH] Found {len(markets)} markets")
                if markets:
                    market = markets[0]
                    market = parse_market_fields(market)
                    return market

        # Try by condition ID
        if condition_id:
            logger.debug(f"[SEARCH] Trying CLOB API with condition_id: {condition_id}")

            resp = requests.get(f"https://clob.polymarket.com/markets/{condition_id}", timeout=15)
            logger.debug(f"[SEARCH] CLOB response: {resp.status_code}")

            if resp.status_code == 200:
                market = resp.json()
                if market:
                    market = parse_market_fields(market)
                    return market

        logger.debug("[SEARCH] No market found")
        return None

    except Exception as e:
        logger.debug(f"[SEARCH] Error: {e}")
        import traceback
        traceback.print_exc()
        return None


def parse_market_fields(market: Dict) -> Dict:
    """Parse JSON string fields from gamma API response."""
    # clobTokenIds is often a JSON string
    clob_tokens = market.get('clobTokenIds', [])
    if isinstance(clob_tokens, str):
        try:
            clob_tokens = json.loads(clob_tokens)
            market['clobTokenIds'] = clob_tokens
        except:
            pass

    # outcomePrices is often a JSON string
    prices = market.get('outcomePrices', [])
    if isinstance(prices, str):
        try:
            prices = json.loads(prices)
            market['outcomePrices'] = prices
        except:
            pass

    # outcomes is often a JSON string
    outcomes = market.get('outcomes', [])
    if isinstance(outcomes, str):
        try:
            outcomes = json.loads(outcomes)
            market['outcomes'] = outcomes
        except:
            pass

    logger.debug(f"[SEARCH] Parsed tokens: {market.get('clobTokenIds')}")
    logger.debug(f"[SEARCH] Parsed prices: {market.get('outcomePrices')}")

    return market


def get_real_positions() -> List[Dict]:
    """Get actual positions from Polymarket API (source of truth)."""
    if not WALLET_ADDRESS:
        return []

    try:
        monitor = WalletMonitor()
        positions = monitor.get_wallet_positions(WALLET_ADDRESS)
        logger.debug(f"[POSITIONS] Fetched {len(positions)} positions from Polymarket API")
        return positions
    except Exception as e:
        logger.error(f"[POSITIONS] Error fetching real positions: {e}")
        return []


def load_pnl_history() -> List[Dict]:
    """Load P&L history for chart."""
    try:
        if os.path.exists(PNL_HISTORY_PATH):
            with open(PNL_HISTORY_PATH, 'r') as f:
                return json.load(f)
    except:
        pass
    return []


def save_pnl_history(history: List[Dict]):
    """Save P&L history."""
    try:
        os.makedirs(os.path.dirname(PNL_HISTORY_PATH), exist_ok=True)
        with open(PNL_HISTORY_PATH, 'w') as f:
            json.dump(history[-100:], f)  # Keep last 100 points
    except:
        pass


# =============================================================================
# MAIN PAGE
# =============================================================================

@ui.page('/')
async def main_page():
    """Main CopyTrail dashboard page."""

    # Load state
    tracker = PositionTracker(STATE_PATH)
    config = load_config()
    starting_balance = config.get('settings', {}).get('starting_balance', 200.0)

    # Pre-fetched data cache — positions_display reads from here
    # so DOM rebuild doesn't block on API calls (eliminates flicker)
    _cached_positions = {'real': None, 'local': None}

    # Page styling - dark theme
    ui.add_head_html(f'''
        <style>
            body {{ background-color: {COLORS['bg_primary']}; color: {COLORS['text_primary']}; }}
            .q-tab {{ color: {COLORS['text_secondary']} !important; }}
            .q-tab--active {{ color: {COLORS['accent_blue']} !important; }}
            .q-table {{ background-color: {COLORS['bg_card']} !important; }}
            .q-table th {{ background-color: {COLORS['bg_secondary']} !important; color: {COLORS['text_secondary']} !important; }}
            .q-table tbody tr {{ background-color: {COLORS['bg_card']} !important; }}
            .q-table tbody tr:hover {{ background-color: {COLORS['bg_secondary']} !important; }}
            .q-field--outlined .q-field__control {{ background-color: {COLORS['bg_secondary']} !important; }}
            .q-field__native, .q-field__input {{ color: {COLORS['text_primary']} !important; }}
            .nicegui-content {{ padding: 0 !important; }}
        </style>
    ''')

    # ============ HEADER ============
    with ui.header().classes('w-full items-center p-4').style(f'background-color: {COLORS["bg_secondary"]}; border-bottom: 1px solid {COLORS["border"]}'):
        with ui.row().classes('items-center gap-3'):
            # Logo
            with ui.row().classes('items-center justify-center rounded-lg p-2').style(f'background: linear-gradient(135deg, {COLORS["accent_purple"]} 0%, {COLORS["accent_blue"]} 100%);'):
                ui.html('''
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M12 2L21 7V17L12 22L3 17V7L12 2Z" stroke="white" stroke-width="2" stroke-linejoin="round"/>
                        <path d="M12 22V12" stroke="white" stroke-width="2" stroke-linejoin="round"/>
                        <path d="M12 12L21 7" stroke="white" stroke-width="2" stroke-linejoin="round"/>
                        <path d="M12 12L3 7" stroke="white" stroke-width="2" stroke-linejoin="round"/>
                        <circle cx="12" cy="7" r="2" fill="white"/>
                    </svg>
                ''', sanitize=False)

            with ui.column().classes('gap-0'):
                ui.label('COPYTRAIL').classes('text-2xl font-bold tracking-widest text-white leading-none')
                ui.label('WALLET MIRRORING').classes('text-[10px] font-medium tracking-[0.2em] text-gray-400 leading-tight')

        ui.space()

        # Balance display
        with ui.row().classes('items-center gap-4'):
            balance_label = ui.label(f'Balance: $0.00').classes('text-lg font-semibold')
            refresh_indicator = ui.label('').classes('text-xs text-green-400')

    # Tabs
    with ui.tabs().classes('w-full').style(f'background-color: {COLORS["bg_secondary"]}') as tabs:
        dashboard_tab = ui.tab('Dashboard')
        positions_tab = ui.tab('Positions')
        manual_tab = ui.tab('Manual Trade')
        history_tab = ui.tab('History')
        config_tab = ui.tab('Config')

    # Refresh displays when switching tabs
    async def on_tab_change(e):
        tab_name = e.value
        try:
            if tab_name == 'Dashboard':
                wallet_stats_display.refresh()
            elif tab_name == 'Positions':
                await positions_display.refresh()
            elif tab_name == 'History':
                history_display.refresh()
            elif tab_name == 'Config':
                config_display.refresh()
        except Exception:
            pass

    tabs.on('update:model-value', on_tab_change)

    with ui.tab_panels(tabs, value=dashboard_tab).classes('w-full flex-grow'):

        # ============ DASHBOARD TAB ============
        with ui.tab_panel(dashboard_tab).style(f'background-color: {COLORS["bg_primary"]};'):
            with ui.column().classes('w-full gap-4 p-4'):

                # Stats cards row
                with ui.row().classes('w-full gap-4 flex-wrap'):
                    # Current Balance Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Current Balance').classes('text-xs text-gray-500')
                        balance_value = ui.label('$0.00').classes('text-2xl font-bold text-white')

                    # Positions Value Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Positions Value').classes('text-xs text-gray-500')
                        positions_value_label = ui.label('$0.00').classes('text-2xl font-bold text-white')

                    # Total Value Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Total Value').classes('text-xs text-gray-500')
                        total_value_label = ui.label('$0.00').classes('text-2xl font-bold text-white')

                    # Global P&L Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label(f'Global P&L (base: ${starting_balance:.0f})').classes('text-xs text-gray-500')
                        global_pnl_value = ui.label('$0.00').classes('text-2xl font-bold')

                # Second row of stats
                with ui.row().classes('w-full gap-4 flex-wrap'):
                    # Realized P&L Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Realized P&L').classes('text-xs text-gray-500')
                        realized_pnl_value = ui.label('$0.00').classes('text-2xl font-bold')

                    # Win Rate Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Win Rate').classes('text-xs text-gray-500')
                        with ui.row().classes('items-baseline gap-2'):
                            winrate_value = ui.label('0%').classes('text-2xl font-bold text-white')
                            winrate_detail = ui.label('(0W/0L)').classes('text-sm text-gray-400')

                    # Open Positions Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Open Positions').classes('text-xs text-gray-500')
                        positions_count = ui.label('0').classes('text-2xl font-bold text-white')

                    # Total Trades Card
                    with ui.card().classes('p-4 flex-1').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]}; min-width: 180px;'):
                        ui.label('Total Trades').classes('text-xs text-gray-500')
                        total_trades_label = ui.label('0').classes('text-2xl font-bold text-white')

                # P&L Chart
                with ui.card().classes('w-full p-4').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'):
                    ui.label('P&L History').classes('text-lg font-bold text-white mb-2')

                    initial_opts = {
                        'backgroundColor': 'transparent',
                        'grid': {'left': '50', 'right': '20', 'top': '20', 'bottom': '30'},
                        'xAxis': {
                            'type': 'category',
                            'data': ['Start'],
                            'axisLine': {'lineStyle': {'color': '#374151'}},
                            'axisLabel': {'color': '#9CA3AF', 'fontSize': 10}
                        },
                        'yAxis': {
                            'type': 'value',
                            'axisLine': {'lineStyle': {'color': '#374151'}},
                            'axisLabel': {'color': '#9CA3AF', 'formatter': '${value}'},
                            'splitLine': {'lineStyle': {'color': '#374151', 'type': 'dashed'}}
                        },
                        'series': [{
                            'data': [0],
                            'type': 'line',
                            'smooth': True,
                            'symbol': 'circle',
                            'symbolSize': 6,
                            'lineStyle': {'color': '#10B981', 'width': 2},
                            'itemStyle': {'color': '#10B981'},
                            'areaStyle': {'color': 'rgba(16, 185, 129, 0.1)'}
                        }]
                    }
                    pnl_chart = ui.echart(initial_opts).classes('w-full h-48')

                # P&L by Wallet table
                with ui.card().classes('w-full p-4').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'):
                    ui.label('Performance by Followed Wallet').classes('text-lg font-bold text-white mb-4')

                    @ui.refreshable
                    def wallet_stats_display():
                        cfg = load_config()
                        config_wallets = cfg.get('wallets', [])
                        wallet_stats = tracker.get_stats_by_wallet()

                        logger.debug(f"[UI] wallet_stats_display: {len(config_wallets)} wallets in config")

                        # Create header
                        with ui.row().classes('w-full p-2').style(f'background-color: {COLORS["bg_secondary"]}; border-radius: 4px 4px 0 0;'):
                            ui.label('Wallet').classes('text-xs text-gray-400 font-bold').style('width: 140px;')
                            ui.label('Trades').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('W').classes('text-xs text-gray-400 font-bold w-12 text-center')
                            ui.label('L').classes('text-xs text-gray-400 font-bold w-12 text-center')
                            ui.label('Win%').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Net P&L').classes('text-xs text-gray-400 font-bold w-24 text-right')

                        if not config_wallets:
                            with ui.row().classes('w-full p-4'):
                                ui.label(f'No wallets configured (path: {CONFIG_PATH})').classes('text-gray-400 text-xs')
                        else:
                            # Create rows for each wallet
                            for w in config_wallets:
                                name = w.get('name', 'Unknown')
                                data = wallet_stats.get(name, {'trades': 0, 'wins': 0, 'losses': 0, 'win_rate': 0, 'profit': 0})

                                profit = data.get('profit', 0)
                                profit_color = COLORS['accent_green'] if profit >= 0 else COLORS['accent_red']

                                with ui.row().classes('w-full p-2 items-center').style(f'background-color: {COLORS["bg_card"]}; border-bottom: 1px solid {COLORS["border"]};'):
                                    ui.label(name).classes('text-sm text-white').style('width: 140px;')
                                    ui.label(str(data.get('trades', 0))).classes('text-sm text-white w-16 text-center')
                                    ui.label(str(data.get('wins', 0))).classes('text-sm text-white w-12 text-center')
                                    ui.label(str(data.get('losses', 0))).classes('text-sm text-white w-12 text-center')
                                    ui.label(f"{data.get('win_rate', 0):.0f}%").classes('text-sm text-white w-16 text-center')
                                    ui.label(f'${profit:+.2f}').classes('text-sm font-bold w-24 text-right').style(f'color: {profit_color}')

                    wallet_stats_display()

        # ============ POSITIONS TAB ============
        with ui.tab_panel(positions_tab).style(f'background-color: {COLORS["bg_primary"]};'):
            with ui.column().classes('w-full gap-4 p-4'):
                with ui.row().classes('w-full items-center justify-between'):
                    ui.label('Open Positions').classes('text-xl font-bold text-white')

                async def sell_position(token_id: str, pos: dict, current_price: float):
                    """Sell a specific position."""
                    ui.notify(f'Selling {pos["outcome"]} position...', type='info')
                    try:
                        from src.copytrail import CopyTrail
                        bot = CopyTrail()

                        # Get actual shares from blockchain
                        client = bot.get_clob_client()
                        if client:
                            actual_shares = tracker.get_actual_shares(token_id, client)
                        else:
                            actual_shares = pos['shares']

                        if actual_shares <= 0:
                            ui.notify('No shares to sell', type='warning')
                            return

                        success, usdc_received = bot.execute_sell(
                            token_id=token_id,
                            shares=actual_shares,
                            price=current_price,
                            market_title=pos['market_title']
                        )

                        if success:
                            profit = tracker.close_position(
                                token_id=token_id,
                                exit_price=current_price,
                                usdc_received=usdc_received
                            )
                            ui.notify(f'Sold for ${usdc_received:.2f} (P&L: ${profit:+.2f})', type='positive')
                            positions_display.refresh()
                        else:
                            ui.notify('Sell failed', type='negative')

                    except Exception as e:
                        logger.error(f"Sell error: {e}")
                        ui.notify(f'Error: {e}', type='negative')

                async def close_loss(token_id: str, pos: dict, condition_id: str):
                    """Close a losing position by redeeming worthless tokens on-chain."""
                    ui.notify(f'Closing loss: {pos["market_title"][:40]}...', type='info')
                    try:
                        success, tx_hash = await run.io_bound(redeem_position_onchain, condition_id)

                        if success:
                            # Record the loss in trade history
                            cost_basis = pos.get('usdc_spent', pos.get('entry_price', 0) * pos.get('shares', 0))
                            profit = tracker.close_position(
                                token_id=token_id,
                                exit_price=0.0,
                                usdc_received=0.0
                            )
                            ui.notify(f'Closed loss: ${profit:+.2f} (TX: {tx_hash[:12]}...)', type='warning')
                            await positions_display.refresh()
                        else:
                            ui.notify('Close failed — market may not be resolved yet', type='negative')

                    except Exception as e:
                        logger.error(f"Close loss error: {e}")
                        ui.notify(f'Error: {e}', type='negative')

                @ui.refreshable
                async def positions_display():
                    # Use pre-fetched data if available (from update_dashboard timer)
                    # This avoids blocking API call during DOM rebuild → no flicker
                    if _cached_positions['real'] is not None:
                        real_positions = _cached_positions['real']
                        local_positions = _cached_positions['local'] or {}
                    else:
                        # First load — no cache yet, fetch directly
                        real_positions = await run.io_bound(get_real_positions)
                        local_positions = tracker.get_all_positions()

                    # Filter positions with actual shares > 0, excluding hidden ones
                    active_positions = [
                        p for p in real_positions
                        if float(p.get('size', 0)) > 0.01
                        and p.get('asset', '') not in tracker.hidden_positions
                    ]

                    if not active_positions:
                        ui.label('No open positions').classes('text-gray-400')
                    else:
                        # Header
                        with ui.row().classes('w-full p-2').style(f'background-color: {COLORS["bg_secondary"]}; border-radius: 4px 4px 0 0;'):
                            ui.label('Market').classes('text-xs text-gray-400 font-bold flex-grow')
                            ui.label('Outcome').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Shares').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Avg Price').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Current').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Value').classes('text-xs text-gray-400 font-bold w-20 text-center')
                            ui.label('P&L').classes('text-xs text-gray-400 font-bold w-20 text-right')
                            ui.label('Source').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Action').classes('text-xs text-gray-400 font-bold w-28 text-center')

                        for pos in active_positions:
                            # Extract data from Polymarket API response
                            token_id = pos.get('asset', '')
                            shares = float(pos.get('size', 0))
                            avg_price = float(pos.get('avgPrice', 0))
                            current_price = float(pos.get('curPrice', avg_price))
                            title = pos.get('title', pos.get('market', 'Unknown'))
                            outcome = pos.get('outcome', 'Yes' if pos.get('outcomeIndex', 0) == 0 else 'No')

                            # Get local data if available (for copied_from tracking)
                            local_pos = local_positions.get(token_id, {})
                            copied_from = local_pos.get('copied_from', '-')

                            # Calculate values
                            current_value = current_price * shares
                            cost_basis = avg_price * shares
                            unrealized = current_value - cost_basis
                            pnl_color = COLORS['accent_green'] if unrealized >= 0 else COLORS['accent_red']

                            with ui.row().classes('w-full p-2 items-center').style(f'background-color: {COLORS["bg_card"]}; border-bottom: 1px solid {COLORS["border"]};'):
                                # Full title with tooltip and ellipsis overflow
                                ui.label(title).classes('text-sm text-white flex-grow').style('white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;').tooltip(title)
                                ui.label(outcome).classes('text-sm text-white w-16 text-center')
                                ui.label(f'{shares:.2f}').classes('text-sm text-white w-16 text-center')
                                ui.label(f'{avg_price:.1%}').classes('text-sm text-white w-16 text-center')
                                ui.label(f'{current_price:.1%}').classes('text-sm text-white w-16 text-center')
                                ui.label(f'${current_value:.2f}').classes('text-sm text-white w-20 text-center')
                                ui.label(f'${unrealized:+.2f}').classes('text-sm font-bold w-20 text-right').style(f'color: {pnl_color}')
                                ui.label(copied_from).classes('text-sm text-gray-400 w-16 text-center')

                                # Action buttons
                                pos_data = {
                                    'market_title': title,
                                    'outcome': outcome,
                                    'shares': shares,
                                    'entry_price': avg_price,
                                    'usdc_spent': cost_basis,
                                    'copied_from': copied_from
                                }

                                with ui.row().classes('gap-1 w-28 justify-center'):
                                    if current_price <= 0.03:
                                        # Losing position — show CLOSE button (on-chain redeem)
                                        cond_id = pos.get('conditionId', pos.get('condition_id', ''))
                                        close_btn = ui.button('CLOSE', color='orange').props('dense size=sm')
                                        close_btn.on('click', lambda t=token_id, p=pos_data, c=cond_id: close_loss(t, p, c))
                                    else:
                                        # Normal position — show SELL button
                                        sell_btn = ui.button('SELL', color='red').props('dense size=sm')
                                        sell_btn.on('click', lambda t=token_id, p=pos_data, c=current_price: sell_position(t, p, c))

                                    async def do_hide(t=token_id):
                                        tracker.hide_position(t)
                                        ui.notify('Position hidden', type='info')
                                        await positions_display.refresh()

                                    ui.button(icon='visibility_off', color='grey').props('dense size=sm flat').tooltip('Hide from GUI').on('click', do_hide)

                await positions_display()

        # ============ MANUAL TRADE TAB ============
        with ui.tab_panel(manual_tab).style(f'background-color: {COLORS["bg_primary"]};'):
            with ui.column().classes('w-full gap-4 p-4'):

                # Manual Buy Section
                with ui.card().classes('w-full p-6').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'):
                    ui.label('Manual Trade').classes('text-xl font-bold text-white mb-4')

                    with ui.column().classes('w-full gap-4'):
                        with ui.row().classes('w-full gap-4 items-end'):
                            market_input = ui.input('Market URL or Slug').classes('flex-grow').props('dark outlined dense')
                            search_btn = ui.button('Search', color='blue', icon='search')

                        search_status = ui.label('').classes('text-sm text-gray-400')

                        # Market info (hidden initially)
                        market_info_container = ui.column().classes('w-full mt-4 p-4 rounded').style(f'background-color: {COLORS["bg_secondary"]}; border: 1px solid {COLORS["border"]};')
                        market_info_container.set_visibility(False)

                        with market_info_container:
                            market_title_label = ui.label('').classes('text-lg font-bold text-white')
                            market_slug_label = ui.label('').classes('text-xs text-gray-500 mb-4')

                            with ui.row().classes('gap-6 items-center'):
                                outcome_select = ui.select(['Yes', 'No'], label='Outcome', value='Yes').props('dark outlined dense').classes('w-32')

                                with ui.column().classes('gap-1'):
                                    ui.label('Prices').classes('text-xs text-gray-500')
                                    price_label = ui.label('Yes: -- | No: --').classes('text-sm text-white')

                                amount_input = ui.number('Amount ($)', value=10, min=1, max=1000).props('dark outlined dense').classes('w-32')

                            with ui.row().classes('mt-6 gap-4'):
                                buy_btn = ui.button('BUY', color='green', icon='shopping_cart').classes('px-8')
                                sell_btn = ui.button('SELL', color='red', icon='sell').classes('px-8')

                        # Store market data
                        market_data = {'market': None, 'yes_token': None, 'no_token': None, 'event_markets': []}

                        # Event market selector container
                        event_selector_container = ui.column().classes('w-full mt-4 p-4 rounded').style(f'background-color: {COLORS["bg_secondary"]}; border: 1px solid {COLORS["accent_blue"]};')
                        event_selector_container.set_visibility(False)

                        with event_selector_container:
                            event_title_label = ui.label('').classes('text-lg font-bold text-white mb-2')
                            ui.label('Select a market from this event:').classes('text-sm text-gray-400 mb-3')
                            event_markets_container = ui.column().classes('w-full gap-2')

                        def select_market_from_event(idx: int):
                            """Select a market by index from the event markets list"""
                            if idx < 0 or idx >= len(market_data['event_markets']):
                                return

                            selected_market = market_data['event_markets'][idx]
                            market_data['market'] = selected_market

                            # Update display
                            market_title_label.text = selected_market.get('question', 'Unknown')[:100]
                            market_slug_label.text = f"Slug: {selected_market.get('slug', 'N/A')}"

                            # Get tokens
                            tokens = selected_market.get('clobTokenIds', [])
                            if isinstance(tokens, list) and len(tokens) >= 2:
                                market_data['yes_token'] = str(tokens[0])
                                market_data['no_token'] = str(tokens[1])
                            elif isinstance(tokens, list) and len(tokens) == 1:
                                market_data['yes_token'] = str(tokens[0])
                                market_data['no_token'] = None

                            # Get prices
                            prices = selected_market.get('outcomePrices', [])
                            if isinstance(prices, list) and len(prices) >= 2:
                                yes_price = float(prices[0]) if prices[0] else 0.5
                                no_price = float(prices[1]) if prices[1] else 0.5
                                price_label.text = f'Yes: {yes_price:.1%} | No: {no_price:.1%}'
                            else:
                                price_label.text = 'Yes: -- | No: --'

                            # Hide event selector, show market info
                            event_selector_container.set_visibility(False)
                            market_info_container.set_visibility(True)
                            ui.notify(f'Selected: {selected_market.get("question", "")[:50]}...', type='info')

                        async def do_search():
                            query = market_input.value
                            if not query:
                                ui.notify('Enter a market URL', type='warning')
                                return

                            search_status.text = 'Searching...'
                            search_status.style(f'color: {COLORS["text_secondary"]}')
                            search_btn.disable()
                            event_selector_container.set_visibility(False)
                            market_info_container.set_visibility(False)

                            try:
                                result = await run.io_bound(search_market, query)

                                if result:
                                    # Check if it's an event with multiple markets
                                    if result.get('_is_event'):
                                        event_markets = result.get('_markets', [])
                                        event_title = result.get('_event_title', 'Event')

                                        market_data['event_markets'] = event_markets
                                        event_title_label.text = event_title

                                        # Clear and populate event markets container with buttons
                                        event_markets_container.clear()
                                        with event_markets_container:
                                            for idx, m in enumerate(event_markets):
                                                question = m.get('question', 'Unknown')[:80]
                                                prices = m.get('outcomePrices', [])
                                                if isinstance(prices, list) and len(prices) >= 2:
                                                    try:
                                                        yes_p = float(prices[0]) if prices[0] else 0.5
                                                        no_p = float(prices[1]) if prices[1] else 0.5
                                                        price_str = f'Yes: {yes_p:.0%} | No: {no_p:.0%}'
                                                    except:
                                                        price_str = ''
                                                else:
                                                    price_str = ''

                                                # Create a clickable card for each market
                                                with ui.card().classes('w-full p-3 cursor-pointer hover:bg-gray-700').style(
                                                    f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'
                                                ).on('click', lambda i=idx: select_market_from_event(i)):
                                                    with ui.row().classes('w-full items-center justify-between'):
                                                        ui.label(question).classes('text-sm text-white flex-grow')
                                                        if price_str:
                                                            ui.label(price_str).classes('text-xs text-gray-400')

                                        event_selector_container.set_visibility(True)
                                        search_status.text = f'Event found with {len(event_markets)} markets - select one below'
                                        search_status.style(f'color: {COLORS["accent_green"]}')
                                        ui.notify(f'Event found with {len(event_markets)} markets!', type='positive')
                                    else:
                                        # Single market
                                        market_data['market'] = result
                                        market_data['event_markets'] = []

                                        title = result.get('question', result.get('title', 'Unknown'))
                                        market_title_label.text = title[:100]
                                        market_slug_label.text = f"Slug: {result.get('slug', 'N/A')}"

                                        tokens = result.get('clobTokenIds', [])
                                        if isinstance(tokens, list) and len(tokens) >= 2:
                                            market_data['yes_token'] = str(tokens[0])
                                            market_data['no_token'] = str(tokens[1])
                                        elif isinstance(tokens, list) and len(tokens) == 1:
                                            market_data['yes_token'] = str(tokens[0])
                                            market_data['no_token'] = None

                                        prices = result.get('outcomePrices', [])
                                        if isinstance(prices, list) and len(prices) >= 2:
                                            yes_price = float(prices[0]) if prices[0] else 0.5
                                            no_price = float(prices[1]) if prices[1] else 0.5
                                            price_label.text = f'Yes: {yes_price:.1%} | No: {no_price:.1%}'
                                        else:
                                            price_label.text = 'Yes: -- | No: --'

                                        market_info_container.set_visibility(True)
                                        search_status.text = 'Market found!'
                                        search_status.style(f'color: {COLORS["accent_green"]}')
                                        ui.notify('Market found!', type='positive')
                                else:
                                    search_status.text = 'Market not found'
                                    search_status.style(f'color: {COLORS["accent_red"]}')
                                    ui.notify('Market not found. Try using the full URL.', type='negative')
                            except Exception as e:
                                logger.debug(f"[UI] Search error: {e}")
                                import traceback
                                traceback.print_exc()
                                search_status.text = f'Error: {e}'
                                search_status.style(f'color: {COLORS["accent_red"]}')
                            finally:
                                search_btn.enable()

                        search_btn.on('click', do_search)

                        async def do_buy():
                            if not market_data['market']:
                                ui.notify('Search for a market first', type='warning')
                                return

                            outcome = outcome_select.value
                            amount = amount_input.value
                            token_id = market_data['yes_token'] if outcome == 'Yes' else market_data['no_token']

                            if not token_id:
                                ui.notify('Invalid token for this outcome', type='negative')
                                return

                            ui.notify(f'Buying ${amount} of {outcome}...', type='info')

                            try:
                                from src.copytrail import CopyTrail
                                bot = CopyTrail()
                                success, order_id, filled_usdc, filled_shares = bot.execute_buy(
                                    token_id=token_id,
                                    amount=amount,
                                    market_title=market_data['market'].get('question', market_data['market'].get('title', ''))
                                )

                                if success:
                                    prices = market_data['market'].get('outcomePrices', [0.5, 0.5])
                                    price = float(prices[0]) if outcome == 'Yes' else float(prices[1]) if len(prices) > 1 else 0.5

                                    bot.positions.add_position(
                                        token_id=token_id,
                                        shares=filled_shares,
                                        entry_price=price,
                                        usdc_spent=filled_usdc,
                                        market_title=market_data['market'].get('question', market_data['market'].get('title', '')),
                                        outcome=outcome,
                                        copied_from='Manual',
                                        market_slug=market_data['market'].get('slug', '')
                                    )

                                    ui.notify(f'Bought {filled_shares:.2f} shares for ${filled_usdc:.2f}', type='positive')
                                else:
                                    ui.notify('Buy failed', type='negative')

                            except Exception as e:
                                ui.notify(f'Error: {e}', type='negative')

                        buy_btn.on('click', do_buy)

                        async def do_sell():
                            if not market_data['market']:
                                ui.notify('Search for a market first', type='warning')
                                return

                            outcome = outcome_select.value
                            token_id = market_data['yes_token'] if outcome == 'Yes' else market_data['no_token']

                            if not token_id:
                                ui.notify('Invalid token for this outcome', type='negative')
                                return

                            pos = tracker.get_position(token_id)
                            if not pos:
                                ui.notify(f'No position to sell for {outcome}', type='warning')
                                return

                            ui.notify(f'Selling {outcome} position...', type='info')

                            try:
                                from src.copytrail import CopyTrail
                                bot = CopyTrail()
                                success, order_id, filled_usdc = bot.execute_sell(
                                    token_id=token_id,
                                    market_title=market_data['market'].get('question', market_data['market'].get('title', ''))
                                )

                                if success:
                                    prices = market_data['market'].get('outcomePrices', [0.5, 0.5])
                                    price = float(prices[0]) if outcome == 'Yes' else float(prices[1]) if len(prices) > 1 else 0.5

                                    profit = bot.positions.close_position(
                                        token_id=token_id,
                                        exit_price=price,
                                        usdc_received=filled_usdc
                                    )

                                    ui.notify(f'Sold for ${filled_usdc:.2f} (P&L: ${profit:+.2f})', type='positive')
                                else:
                                    ui.notify('Sell failed', type='negative')

                            except Exception as e:
                                ui.notify(f'Error: {e}', type='negative')

                        sell_btn.on('click', do_sell)

        # ============ HISTORY TAB ============
        with ui.tab_panel(history_tab).style(f'background-color: {COLORS["bg_primary"]};'):
            with ui.column().classes('w-full gap-4 p-4'):
                ui.label('Trade History').classes('text-xl font-bold text-white')
                ui.label('Closed positions with realized P&L').classes('text-sm text-gray-400 mb-4')

                @ui.refreshable
                def history_display():
                    history = tracker.get_trade_history(limit=30)

                    if not history:
                        ui.label('No trade history').classes('text-gray-400')
                    else:
                        # Header
                        with ui.row().classes('w-full p-2').style(f'background-color: {COLORS["bg_secondary"]}; border-radius: 4px 4px 0 0;'):
                            ui.label('Time').classes('text-xs text-gray-400 font-bold w-24')
                            ui.label('Market').classes('text-xs text-gray-400 font-bold flex-grow')
                            ui.label('Outcome').classes('text-xs text-gray-400 font-bold w-16 text-center')
                            ui.label('Spent').classes('text-xs text-gray-400 font-bold w-20 text-center')
                            ui.label('Received').classes('text-xs text-gray-400 font-bold w-20 text-center')
                            ui.label('P&L').classes('text-xs text-gray-400 font-bold w-20 text-right')
                            ui.label('Source').classes('text-xs text-gray-400 font-bold w-20 text-center')

                        for trade in history:
                            exit_time = trade.get('exit_time', '')
                            if exit_time:
                                try:
                                    dt = datetime.fromisoformat(exit_time)
                                    time_str = dt.strftime('%m/%d %H:%M')
                                except:
                                    time_str = exit_time[:16]
                            else:
                                time_str = ''

                            profit = trade['profit']
                            pnl_color = COLORS['accent_green'] if profit >= 0 else COLORS['accent_red']

                            with ui.row().classes('w-full p-2 items-center').style(f'background-color: {COLORS["bg_card"]}; border-bottom: 1px solid {COLORS["border"]};'):
                                ui.label(time_str).classes('text-sm text-gray-400 w-24')
                                title = trade['market_title']
                                ui.label(title[:35] + '...' if len(title) > 35 else title).classes('text-sm text-white flex-grow')
                                ui.label(trade.get('outcome', '')).classes('text-sm text-white w-16 text-center')
                                ui.label(f'${trade["usdc_spent"]:.2f}').classes('text-sm text-white w-20 text-center')
                                ui.label(f'${trade["usdc_received"]:.2f}').classes('text-sm text-white w-20 text-center')
                                ui.label(f'${profit:+.2f}').classes('text-sm font-bold w-20 text-right').style(f'color: {pnl_color}')
                                ui.label(trade['copied_from']).classes('text-sm text-gray-400 w-20 text-center')

                history_display()

        # ============ CONFIG TAB ============
        with ui.tab_panel(config_tab).style(f'background-color: {COLORS["bg_primary"]};'):
            with ui.column().classes('w-full gap-4 p-4'):
                ui.label('Followed Wallets Configuration').classes('text-xl font-bold text-white mb-4')

                @ui.refreshable
                def config_display():
                    cfg = load_config()
                    wallets = cfg.get('wallets', [])
                    settings = cfg.get('settings', {})

                    # CTF Approval section
                    with ui.card().classes('w-full p-4 mb-4').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'):
                        ui.label('CTF Contract Approvals').classes('text-lg font-bold text-white mb-3')
                        ui.label('Approve CTF contracts for trading (done automatically by copytrail bot)').classes('text-sm text-gray-400 mb-3')

                        approval_status = ui.label('').classes('text-sm mb-2')

                        async def run_approvals():
                            approval_status.text = 'Running CTF approvals...'
                            approval_status.classes(remove='text-green-400 text-red-400', add='text-yellow-400')

                            try:
                                ctf_ok = await run.io_bound(ensure_ctf_approved)

                                if ctf_ok:
                                    approval_status.text = 'CTF approvals completed ✓'
                                    approval_status.classes(remove='text-yellow-400 text-red-400', add='text-green-400')
                                else:
                                    approval_status.text = 'CTF approval failed - check logs'
                                    approval_status.classes(remove='text-yellow-400 text-green-400', add='text-red-400')
                            except Exception as e:
                                approval_status.text = f'Error: {e}'
                                approval_status.classes(remove='text-yellow-400 text-green-400', add='text-red-400')

                        ui.button('Run CTF Approvals', on_click=run_approvals).classes('bg-blue-600 text-white')

                    # Settings section
                    with ui.card().classes('w-full p-4 mb-4').style(f'background-color: {COLORS["bg_card"]}; border: 1px solid {COLORS["border"]};'):
                        ui.label('Settings').classes('text-lg font-bold text-white mb-3')
                        with ui.row().classes('gap-4 items-center'):
                            ui.label(f"Starting Balance: ${settings.get('starting_balance', 200)}").classes('text-white')
                            ui.label(f"Poll Interval: {settings.get('poll_interval', 5)}s").classes('text-white')
                            dry_run = settings.get('dry_run', True)
                            mode = "DRY RUN" if dry_run else "LIVE"
                            mode_color = COLORS['accent_blue'] if dry_run else COLORS['accent_green']
                            ui.html(f'<span style="background-color: {mode_color}; color: white; padding: 2px 8px; border-radius: 4px; font-weight: bold;">{mode}</span>', sanitize=False)

                    # Wallets section
                    if not wallets:
                        ui.label('No wallets configured').classes('text-gray-400')
                    else:
                        for w in wallets:
                            enabled = w.get('enabled', False)
                            border_color = COLORS['accent_green'] if enabled else COLORS['border']

                            with ui.card().classes('w-full p-4 mb-2').style(f'background-color: {COLORS["bg_card"]}; border: 2px solid {border_color};'):
                                with ui.row().classes('w-full items-center justify-between'):
                                    with ui.column().classes('gap-1'):
                                        ui.label(w.get('name', 'Unknown')).classes('text-lg font-bold text-white')
                                        ui.label(w.get('address', '')).classes('text-xs text-gray-500 font-mono')

                                    with ui.row().classes('gap-4 items-center'):
                                        ui.html(f'<span style="color: {COLORS["accent_green"]}; font-weight: bold;">${w.get("bet_amount", 10)}/trade</span>', sanitize=False)

                                        if w.get('copy_sells', False):
                                            ui.html(f'<span style="background-color: {COLORS["accent_purple"]}; color: white; padding: 2px 6px; border-radius: 4px; font-size: 0.75rem;">COPY SELLS</span>', sanitize=False)

                                        status_color = COLORS['accent_green'] if enabled else COLORS['accent_red']
                                        status_text = 'ENABLED' if enabled else 'DISABLED'
                                        ui.html(f'<span style="background-color: {status_color}; color: white; padding: 2px 8px; border-radius: 4px; font-weight: bold;">{status_text}</span>', sanitize=False)

                config_display()

    # ============ UPDATE FUNCTIONS ============

    async def update_dashboard():
        """Update all dashboard data."""
        try:
            # Reload tracker state
            tracker._load_state()
            cfg = load_config()

            # Update balance (handle None case)
            balance = await run.io_bound(get_usdc_balance)
            if balance is None:
                balance = 0.0
            balance_label.text = f'Balance: ${balance:.2f}'
            balance_value.text = f'${balance:.2f}'

            # Get REAL positions from Polymarket API
            real_positions = await run.io_bound(get_real_positions)

            # Cache for positions_display (so refresh() doesn't re-fetch)
            _cached_positions['real'] = real_positions
            _cached_positions['local'] = tracker.get_all_positions()

            # Calculate positions value from real data
            positions_val = 0.0
            for pos in real_positions:
                shares = float(pos.get('size', 0))
                current_price = float(pos.get('curPrice', 0))
                if shares > 0.01:
                    positions_val += current_price * shares

            positions_value_label.text = f'${positions_val:.2f}'

            # Total value
            total_val = balance + positions_val
            total_value_label.text = f'${total_val:.2f}'

            # Global P&L = Total Value - Starting Balance
            sb = cfg.get('settings', {}).get('starting_balance', 200.0)
            global_pnl = total_val - sb
            global_pnl_color = COLORS['accent_green'] if global_pnl >= 0 else COLORS['accent_red']
            global_pnl_value.text = f'${global_pnl:+.2f}'
            global_pnl_value.style(f'color: {global_pnl_color}')

            # Get stats - use real positions count
            stats = tracker.get_total_stats()
            real_positions_count = sum(1 for p in real_positions if float(p.get('size', 0)) > 0.01)
            positions_count.text = str(real_positions_count)
            total_trades_label.text = str(stats['total_trades'])

            # Realized P&L (from closed trades)
            realized_pnl = stats['total_profit']
            realized_color = COLORS['accent_green'] if realized_pnl >= 0 else COLORS['accent_red']
            realized_pnl_value.text = f'${realized_pnl:+.2f}'
            realized_pnl_value.style(f'color: {realized_color}')

            # Win rate
            winrate_value.text = f'{stats["win_rate"]:.0f}%'
            winrate_detail.text = f'({stats["wins"]}W/{stats["losses"]}L)'

            # Update P&L chart
            pnl_history = load_pnl_history()
            now = datetime.now()

            # Save current P&L point (max once per minute)
            should_save = len(pnl_history) == 0
            if pnl_history:
                try:
                    last_ts = datetime.fromisoformat(pnl_history[-1]['timestamp'])
                    if (now - last_ts).seconds >= 300:  # Every 5 minutes
                        should_save = True
                except:
                    should_save = True

            if should_save:
                pnl_history.append({
                    'timestamp': now.isoformat(),
                    'pnl': round(global_pnl, 2)
                })
                save_pnl_history(pnl_history)

            # Update chart
            if pnl_history:
                timestamps = [datetime.fromisoformat(p['timestamp']).strftime('%m/%d %H:%M') for p in pnl_history[-20:]]
                values = [p['pnl'] for p in pnl_history[-20:]]

                line_color = COLORS['accent_green'] if global_pnl >= 0 else COLORS['accent_red']
                area_color = 'rgba(16, 185, 129, 0.1)' if global_pnl >= 0 else 'rgba(239, 68, 68, 0.1)'

                pnl_chart.options['xAxis']['data'] = timestamps
                pnl_chart.options['series'][0]['data'] = values
                pnl_chart.options['series'][0]['lineStyle']['color'] = line_color
                pnl_chart.options['series'][0]['itemStyle']['color'] = line_color
                pnl_chart.options['series'][0]['areaStyle']['color'] = area_color
                pnl_chart.update()

            # Refresh active tab content — preserve scroll to avoid jumping
            try:
                await ui.run_javascript('window.__scrollY = window.scrollY;')

                active = tabs.value
                if active == 'Dashboard':
                    wallet_stats_display.refresh()
                elif active == 'Positions':
                    await positions_display.refresh()
                elif active == 'History':
                    history_display.refresh()

                await ui.run_javascript('window.scrollTo(0, window.__scrollY || 0);')
            except Exception:
                pass

            refresh_indicator.text = f'Updated: {datetime.now().strftime("%H:%M:%S")}'

        except Exception as e:
            logger.error(f"Update error: {e}")
            import traceback
            traceback.print_exc()

    # Get client reference for disconnect handling
    from nicegui import context
    client = context.client

    # Wrapper to safely run updates only if client is still connected
    async def safe_update():
        try:
            if client.has_socket_connection:
                await update_dashboard()
        except Exception:
            pass

    # Create timer BEFORE any async operations to avoid "client deleted" warning
    dashboard_timer = ui.timer(10.0, safe_update)

    def on_disconnect():
        dashboard_timer.active = False

    client.on_disconnect(on_disconnect)

    # Initial update (async - client may disconnect during this)
    await update_dashboard()


# =============================================================================
# MAIN
# =============================================================================

if __name__ in {"__main__", "__mp_main__"}:
    logger.info("=" * 50)
    logger.info("CopyTrail GUI Starting...")
    logger.info("=" * 50)

    ui.run(
        title='CopyTrail',
        port=8081,
        host='0.0.0.0',
        reload=False,
        show=False
    )
