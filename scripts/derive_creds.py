#!/usr/bin/env python3
"""
Derive Polymarket CLOB API credentials from your wallet's private key.

Reads COPYTRAIL_PRIVATE_KEY and COPYTRAIL_WALLET_ADDRESS from .env,
derives (or creates) API credentials, and saves them back to .env.

Usage:
    python scripts/derive_creds.py
"""

import os
import sys
import re

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ENV_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env')


def read_env(path: str) -> dict:
    """Read .env file into a dict."""
    values = {}
    if os.path.exists(path):
        with open(path, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, _, val = line.partition('=')
                    values[key.strip()] = val.strip()
    return values


def update_env(path: str, updates: dict):
    """Update specific keys in .env file, preserving comments and structure."""
    if not os.path.exists(path):
        print(f"Error: {path} not found")
        sys.exit(1)

    with open(path, 'r') as f:
        lines = f.readlines()

    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith('#') and '=' in stripped:
            key = stripped.split('=', 1)[0].strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}\n")
                continue
        new_lines.append(line)

    with open(path, 'w') as f:
        f.writelines(new_lines)


def main():
    print("=" * 60)
    print("Polymarket CopyTrail - API Credential Setup")
    print("=" * 60)

    # Read existing .env
    env = read_env(ENV_PATH)

    wallet = env.get('COPYTRAIL_WALLET_ADDRESS', '')
    private_key = env.get('COPYTRAIL_PRIVATE_KEY', '')

    # If not in .env, ask interactively
    if not private_key:
        print("\nNo COPYTRAIL_PRIVATE_KEY found in .env")
        private_key = input("Enter your Polygon wallet private key (0x...): ").strip()
        if not private_key:
            print("Error: Private key is required")
            sys.exit(1)

    if not wallet:
        print("\nNo COPYTRAIL_WALLET_ADDRESS found in .env")
        wallet = input("Enter your Polygon wallet address (0x...): ").strip()
        if not wallet:
            print("Error: Wallet address is required")
            sys.exit(1)

    # Ensure 0x prefix
    if not private_key.startswith('0x'):
        private_key = '0x' + private_key

    print(f"\nWallet: {wallet[:10]}...{wallet[-6:]}")
    print("Deriving CLOB API credentials...\n")

    try:
        from py_clob_client.client import ClobClient

        client = ClobClient(
            "https://clob.polymarket.com",
            key=private_key,
            chain_id=137
        )

        # Try to derive existing credentials first
        try:
            creds = client.derive_api_key()
            print("Found existing API credentials!")
        except Exception:
            print("No existing credentials found, creating new ones...")
            creds = client.create_api_key()
            print("New API credentials created!")

        # Save everything to .env
        updates = {
            'COPYTRAIL_WALLET_ADDRESS': wallet,
            'COPYTRAIL_PRIVATE_KEY': private_key,
            'COPYTRAIL_API_KEY': creds.api_key,
            'COPYTRAIL_API_SECRET': creds.api_secret,
            'COPYTRAIL_API_PASSPHRASE': creds.api_passphrase,
        }
        update_env(ENV_PATH, updates)

        print("\n" + "=" * 60)
        print("SUCCESS - Credentials saved to .env")
        print("=" * 60)
        print(f"  API Key:        {creds.api_key[:12]}...")
        print(f"  API Secret:     {creds.api_secret[:12]}...")
        print(f"  API Passphrase: {creds.api_passphrase[:12]}...")
        print("\nYou can now run the bot with: python src/copytrail.py")
        print("Or start the dashboard with:  python app_copytrail.py")

    except ImportError:
        print("Error: py-clob-client not installed.")
        print("Run: pip install py-clob-client")
        sys.exit(1)
    except Exception as e:
        print(f"\nError deriving credentials: {e}")
        print("\nMake sure your private key is correct and your wallet")
        print("has been used on Polymarket at least once.")
        sys.exit(1)


if __name__ == "__main__":
    main()
