#!/usr/bin/env python3
"""
CopyTrail Auto-Claim Service
Automatically redeems winnings from resolved markets.
Uses COPYTRAIL_* environment variables.

"""
import asyncio
import requests
import os
import time
import logging
from datetime import datetime, timezone
from dotenv import load_dotenv
from web3 import Web3
from eth_account import Account

# Load .env from project root
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

# =============================================================================
# CONFIGURATION - COPYTRAIL WALLET
# =============================================================================
WALLET_ADDRESS = os.getenv("COPYTRAIL_WALLET_ADDRESS", "")
PRIVATE_KEY = os.getenv("COPYTRAIL_PRIVATE_KEY", "")
DISCORD_WEBHOOK = os.getenv("COPYTRAIL_WEBHOOK_CLAIMS", "")

# Claim Settings
CLAIM_INTERVAL = 1800  # 30 minutes
MIN_CLAIM_VALUE = 0.10  # Minimum $0.10 to claim (skip dust)

# Contract Addresses (Polygon Mainnet)
CTF_ADDRESS = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"
USDC_ADDRESS = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"

# Multiple RPCs for fallback
RPC_URLS = [
    "https://polygon.drpc.org",
    "https://1rpc.io/matic",
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.llamarpc.com",
    "https://polygon-rpc.com"
]

# API Endpoints
DATA_API = "https://data-api.polymarket.com"

# Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('copytrail_claim.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# CTF ABI
CTF_ABI = [
    {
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
    }
]


def send_alert(message, alert_type="info"):
    """Send Discord alert."""
    if not DISCORD_WEBHOOK:
        return

    colors = {"claim": 0xFFD700, "error": 0xFF0000, "info": 0x0099FF}
    try:
        payload = {
            "embeds": [{
                "title": "CopyTrail Claim",
                "description": message,
                "color": colors.get(alert_type, 0x808080),
            }]
        }
        requests.post(DISCORD_WEBHOOK, json=payload, timeout=10)
    except:
        pass


class CopyTrailClaimService:
    def __init__(self):
        self.wallet = WALLET_ADDRESS
        self.w3 = self._connect_rpc()
        self.account = Account.from_key(PRIVATE_KEY)
        self.ctf = self.w3.eth.contract(address=CTF_ADDRESS, abi=CTF_ABI)

    def _connect_rpc(self) -> Web3:
        """Connect to first available RPC."""
        for rpc_url in RPC_URLS:
            try:
                w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={'timeout': 15}))
                if w3.is_connected():
                    logger.info(f"Connected to RPC: {rpc_url}")
                    return w3
            except:
                continue
        raise Exception("Could not connect to any Polygon RPC")

    def clear_stuck_nonces(self) -> int:
        """Detect and clear any stuck transactions before claiming."""
        try:
            pending = self.w3.eth.get_transaction_count(self.account.address, 'pending')
            confirmed = self.w3.eth.get_transaction_count(self.account.address, 'latest')
            stuck = pending - confirmed

            if stuck == 0:
                return 0

            logger.warning(f"Found {stuck} stuck transactions, clearing...")
            gas_price = int(self.w3.eth.gas_price * 3)  # 3x gas to override

            cleared = 0
            for i in range(min(stuck, 10)):  # Max 10 at a time
                nonce = confirmed + i
                tx = {
                    'to': self.account.address,
                    'value': 0,
                    'gas': 21000,
                    'gasPrice': gas_price,
                    'nonce': nonce,
                    'chainId': 137
                }
                try:
                    signed = self.w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
                    tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
                    self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)
                    cleared += 1
                    logger.info(f"Cleared stuck nonce {nonce}")
                except Exception as e:
                    logger.error(f"Failed to clear nonce {nonce}: {str(e)[:50]}")
                time.sleep(1)

            return cleared
        except Exception as e:
            logger.error(f"Error checking stuck nonces: {e}")
            return 0

    def get_redeemable_positions(self) -> list:
        """Get all redeemable positions from Polymarket API."""
        try:
            response = requests.get(
                f"{DATA_API}/positions",
                params={"user": self.wallet, "redeemable": "true", "limit": "1000"},
                timeout=15
            )
            if response.status_code == 200:
                return response.json()
        except Exception as e:
            logger.error(f"Error fetching positions: {e}")
        return []

    def redeem_position(self, condition_id: str, title: str, outcome_index: int = None) -> tuple:
        """Execute redeemPositions directly via EOA."""
        try:
            logger.info(f"Claiming directly via EOA...")

            # Convert condition_id to bytes32
            if condition_id.startswith("0x"):
                condition_bytes = bytes.fromhex(condition_id[2:])
            else:
                condition_bytes = bytes.fromhex(condition_id)

            parent_collection_id = bytes(32)  # 0x0

            if outcome_index is not None:
                index_sets = [1 << outcome_index]
            else:
                index_sets = [1, 2]

            usdc_checksum = self.w3.to_checksum_address(USDC_ADDRESS)

            # Get nonce
            nonce = self.w3.eth.get_transaction_count(self.account.address)

            # Get gas price
            gas_price = max(self.w3.eth.gas_price, self.w3.to_wei('50', 'gwei'))

            # Build transaction
            tx = self.ctf.functions.redeemPositions(
                usdc_checksum,
                parent_collection_id,
                condition_bytes,
                index_sets
            ).build_transaction({
                'from': self.account.address,
                'gas': 300000,
                'gasPrice': gas_price,
                'nonce': nonce,
                'chainId': 137
            })

            # Sign and send
            signed_tx = self.w3.eth.account.sign_transaction(tx, PRIVATE_KEY)
            tx_hash = self.w3.eth.send_raw_transaction(signed_tx.raw_transaction)

            logger.info(f"TX submitted: {tx_hash.hex()}")

            # Wait for receipt with retry on rate limit
            receipt = None
            for attempt in range(5):
                try:
                    receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)
                    break
                except Exception as e:
                    if "rate limit" in str(e).lower() or "-32090" in str(e):
                        logger.warning(f"Rate limit, waiting 10s... (attempt {attempt+1}/5)")
                        time.sleep(10)
                        # Try switching RPC
                        self.w3 = self._connect_rpc()
                        self.ctf = self.w3.eth.contract(address=CTF_ADDRESS, abi=CTF_ABI)
                    else:
                        raise

            if receipt is None:
                logger.error(f"Could not get receipt after retries, TX may still be pending: {tx_hash.hex()}")
                return False, tx_hash.hex()

            if receipt.status == 1:
                logger.info(f"Claim SUCCESS: {tx_hash.hex()}")
                return True, tx_hash.hex()
            else:
                logger.error(f"Claim FAILED: {tx_hash.hex()}")
                return False, tx_hash.hex()

        except Exception as e:
            logger.error(f"Error claiming: {e}")
            return False, None

    async def claim_all(self):
        """Claim all redeemable positions."""
        # Clear any stuck transactions first
        cleared = self.clear_stuck_nonces()
        if cleared > 0:
            logger.info(f"Cleared {cleared} stuck transactions before claiming")
            time.sleep(2)  # Wait for nonces to settle

        positions = self.get_redeemable_positions()

        if not positions:
            logger.info("No redeemable positions")
            return

        logger.info(f"Found {len(positions)} redeemable positions")

        for pos in positions:
            condition_id = pos.get("conditionId", "")
            title = pos.get("title", "Unknown")[:40]
            value = float(pos.get("currentValue", 0))
            outcome_index = pos.get("outcomeIndex")

            if value < MIN_CLAIM_VALUE:
                logger.info(f"Skipping dust: ${value:.2f}")
                continue

            logger.info(f"Claiming: {title} (${value:.2f})")

            success, tx_hash = self.redeem_position(condition_id, title, outcome_index)

            if success:
                send_alert(f"💰 Claimed ${value:.2f}\n{title}\nTX: {tx_hash[:20]}...", "claim")
            else:
                send_alert(f"❌ Claim failed: {title}", "error")

            await asyncio.sleep(3)

    async def run_service(self):
        """Main service loop."""
        logger.info("=" * 50)
        logger.info("COPYTRAIL AUTO-CLAIM SERVICE STARTING")
        logger.info(f"Wallet: {self.wallet[:15]}...")
        logger.info(f"Interval: {CLAIM_INTERVAL}s ({CLAIM_INTERVAL//60} min)")
        logger.info(f"Min claim value: ${MIN_CLAIM_VALUE}")
        logger.info("=" * 50)

        send_alert(f"🟢 CopyTrail Claim Service Started\nWallet: {self.wallet[:15]}...", "info")

        while True:
            try:
                logger.info("Checking for claims...")
                await self.claim_all()

                logger.info(f"Next check in {CLAIM_INTERVAL//60} min")
                await asyncio.sleep(CLAIM_INTERVAL)
            except Exception as e:
                logger.error(f"Error: {e}")
                await asyncio.sleep(60)


if __name__ == "__main__":
    import sys

    if not WALLET_ADDRESS or not PRIVATE_KEY:
        logger.error("Missing COPYTRAIL_WALLET_ADDRESS or COPYTRAIL_PRIVATE_KEY")
        sys.exit(1)

    if len(sys.argv) > 1 and sys.argv[1] == "--once":
        # Run once and exit
        service = CopyTrailClaimService()
        asyncio.run(service.claim_all())
    else:
        # Run as service
        service = CopyTrailClaimService()
        asyncio.run(service.run_service())
