"""
OKX Agentic Wallet — Python wrapper around the `onchainos` CLI.

The agentic wallet stores private keys in a Trusted Execution Environment (TEE).
No raw private key is ever exposed; signing is done server-side inside the enclave.

CLI commands used:
  onchainos wallet status          — login status + policy
  onchainos wallet addresses       — EVM/Solana addresses
  onchainos wallet balance         — token balances (all chains or specific)
  onchainos wallet send            — native / ERC-20 token transfer
  onchainos wallet contract-call   — interact with a smart contract
  onchainos wallet sign-message    — personalSign or EIP-712 typed-data signing
  onchainos wallet history         — transaction history
"""

import json
import subprocess
import shutil
from typing import Any


# ──────────────────────────────────────────────────────────
# Internal helpers
# ──────────────────────────────────────────────────────────

def _run(*args: str, timeout: int = 30) -> dict:
    """
    Execute `onchainos <args>` and return parsed JSON output.

    Raises RuntimeError if the binary is missing or the call fails.
    The CLI always emits JSON on stdout (exit 0 = success, exit 2 = confirming,
    non-zero = error).
    """
    binary = shutil.which("onchainos") or _local_bin()
    if not binary:
        raise RuntimeError(
            "onchainos binary not found. "
            "Install it from https://github.com/okx/onchainos-skills"
        )

    cmd = [binary] + list(args)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"onchainos timed out after {timeout}s: {' '.join(args)}")

    raw = result.stdout.strip() or result.stderr.strip()

    # Parse JSON
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = {"raw": raw, "returncode": result.returncode}

    # Exit 2 = confirming response — surface as structured dict, not an error
    if result.returncode == 2:
        parsed["_confirming"] = True
        return parsed

    if result.returncode != 0 and "ok" not in parsed:
        error_msg = parsed.get("error") or parsed.get("message") or raw
        raise RuntimeError(f"onchainos error ({result.returncode}): {error_msg}")

    return parsed


def _local_bin() -> str | None:
    """Fallback path used by the installer."""
    import os
    candidate = os.path.expanduser("~/.local/bin/onchainos")
    return candidate if os.path.isfile(candidate) else None


def _data(response: dict) -> Any:
    """Extract the `data` field from a CLI response, or return the full dict."""
    if isinstance(response, dict) and "data" in response:
        return response["data"]
    return response


# ──────────────────────────────────────────────────────────
# Account management
# ──────────────────────────────────────────────────────────

def get_status() -> dict:
    """
    Return current login state and policy settings.

    Keys: loggedIn, email, currentAccountId, currentAccountName, accountCount, policy
    """
    resp = _run("wallet", "status")
    return _data(resp) or resp


def get_addresses(chain: str | None = None) -> dict:
    """
    Return wallet addresses grouped by chain category.

    Pass chain="polygon" (or any CLI-recognized name/ID) to filter.
    Returns dict with evmAddress, solAddress, and full addressList.
    """
    args = ["wallet", "addresses"]
    if chain:
        args += ["--chain", chain]
    resp = _run(*args)
    return _data(resp) or resp


def is_logged_in() -> bool:
    """Quick check — True if a wallet session is active."""
    try:
        status = get_status()
        return bool(status.get("loggedIn"))
    except Exception:
        return False


# ──────────────────────────────────────────────────────────
# Balance
# ──────────────────────────────────────────────────────────

def get_balance(chain: str | None = None, token_address: str | None = None,
                all_accounts: bool = False, force: bool = False) -> dict:
    """
    Query token balances for the authenticated wallet.

    chain          — filter to a specific chain (e.g. "polygon", "137")
    token_address  — single token contract (requires chain)
    all_accounts   — return balances for every account
    force          — bypass cache, re-fetch from API
    """
    args = ["wallet", "balance"]
    if all_accounts:
        args.append("--all")
    if chain:
        args += ["--chain", chain]
    if token_address:
        args += ["--token-address", token_address]
    if force:
        args.append("--force")

    resp = _run(*args, timeout=60)
    return _data(resp) or resp


def get_polygon_usdc_balance(usdc_contract: str = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174") -> float:
    """
    Convenience: return USDC balance on Polygon for the active account.

    Default contract address is USDC (PoS) on Polygon mainnet.
    Returns 0.0 on any error.
    """
    try:
        result = get_balance(chain="polygon", token_address=usdc_contract)
        details = result.get("details", [])
        for group in details:
            for token in group.get("tokenAssets", []):
                if token.get("tokenContractAddress", "").lower() == usdc_contract.lower():
                    return float(token.get("balance", 0))
    except Exception:
        pass
    return 0.0


# ──────────────────────────────────────────────────────────
# Signing
# ──────────────────────────────────────────────────────────

def sign_message(chain: str, from_address: str, message: str,
                 msg_type: str = "personal", force: bool = False) -> str:
    """
    Sign a message using the TEE-backed wallet.

    chain        — chain name or ID (e.g. "polygon", "137", "ethereum", "1")
    from_address — signer's EVM address (0x-prefixed)
    message      — arbitrary string (personal) or JSON string (eip712)
    msg_type     — "personal" (EIP-191, default) or "eip712"
    force        — skip confirmation prompts

    Returns the hex-encoded signature string.
    """
    args = [
        "wallet", "sign-message",
        "--chain", chain,
        "--from", from_address,
        "--message", message,
    ]
    if msg_type == "eip712":
        args += ["--type", "eip712"]
    if force:
        args.append("--force")

    resp = _run(*args, timeout=60)
    data = _data(resp) or resp
    if isinstance(data, dict):
        return data.get("signature", "")
    return str(data)


def sign_eip712(chain: str, from_address: str, typed_data: dict,
                force: bool = False) -> str:
    """
    Sign EIP-712 typed structured data.

    typed_data — dict with keys: types, primaryType, domain, message
    Returns the hex-encoded signature.
    """
    return sign_message(
        chain=chain,
        from_address=from_address,
        message=json.dumps(typed_data),
        msg_type="eip712",
        force=force,
    )


# ──────────────────────────────────────────────────────────
# Token transfer
# ──────────────────────────────────────────────────────────

def send_token(
    chain: str,
    recipient: str,
    amount: str,
    from_address: str | None = None,
    contract_token: str | None = None,
    force: bool = False,
) -> dict:
    """
    Send native or ERC-20/SPL tokens from the agentic wallet.

    chain          — chain name or ID (e.g. "polygon", "137")
    recipient      — destination address
    amount         — human-readable amount (e.g. "0.1", "100")
    from_address   — sender address; defaults to active account on that chain
    contract_token — ERC-20 contract address; omit for native token
    force          — skip backend confirmation (call ONLY after user has confirmed)

    Returns {"txHash": "0x..."} on success.
    Raises RuntimeError on failure.
    For a confirming response (exit 2), returns {"_confirming": True, "message": "..."}
    """
    args = [
        "wallet", "send",
        "--readable-amount", amount,
        "--recipient", recipient,
        "--chain", chain,
    ]
    if from_address:
        args += ["--from", from_address]
    if contract_token:
        args += ["--contract-token", contract_token]
    if force:
        args.append("--force")

    resp = _run(*args, timeout=120)
    return _data(resp) or resp


# ──────────────────────────────────────────────────────────
# Smart contract interaction
# ──────────────────────────────────────────────────────────

def contract_call(
    chain: str,
    to: str,
    input_data: str,
    amount: str = "0",
    from_address: str | None = None,
    gas_limit: str | None = None,
    mev_protection: bool = False,
    force: bool = False,
) -> dict:
    """
    Call a smart contract via the TEE-backed agentic wallet (EVM chains).

    chain       — chain name or ID (e.g. "polygon", "137")
    to          — contract address
    input_data  — hex-encoded calldata (e.g. "0xa9059cbb...")
    amount      — native token value in minimal units (default "0" for non-payable)
    force       — skip confirmation (call ONLY after user has confirmed)

    Returns {"txHash": "0x..."} on success.
    """
    args = [
        "wallet", "contract-call",
        "--to", to,
        "--chain", chain,
        "--input-data", input_data,
        "--amt", amount,
    ]
    if from_address:
        args += ["--from", from_address]
    if gas_limit:
        args += ["--gas-limit", gas_limit]
    if mev_protection:
        args.append("--mev-protection")
    if force:
        args.append("--force")

    resp = _run(*args, timeout=120)
    return _data(resp) or resp


# ──────────────────────────────────────────────────────────
# Transaction history
# ──────────────────────────────────────────────────────────

def get_history(
    chain: str | None = None,
    limit: int = 20,
    account_id: str | None = None,
) -> list[dict]:
    """Return recent transactions for the active (or specified) account."""
    args = ["wallet", "history", "--limit", str(limit)]
    if chain:
        args += ["--chain", chain]
    if account_id:
        args += ["--account-id", account_id]

    resp = _run(*args, timeout=30)
    data = _data(resp) or resp
    if isinstance(data, list) and data:
        first = data[0]
        return first.get("orderList", []) if isinstance(first, dict) else data
    return []


# ──────────────────────────────────────────────────────────
# Wallet info summary (for API endpoint)
# ──────────────────────────────────────────────────────────

def get_wallet_info() -> dict:
    """
    Return a summary dict suitable for the /api/wallet endpoint.
    Combines status + address info without requiring full balance fetch.
    """
    try:
        status = get_status()
        logged_in = bool(status.get("loggedIn"))

        if not logged_in:
            return {
                "configured": False,
                "logged_in": False,
                "address": None,
                "evm_address": None,
                "sol_address": None,
                "account_name": None,
                "provider": "okx_agentic_wallet",
            }

        # Try to get addresses — CLI returns {"evm": [{address, chainIndex, chainName}, ...], "solana": [...]}
        evm_address: str | None = None
        sol_address: str | None = None
        try:
            addr_info = get_addresses()
            evm_list = addr_info.get("evm", [])
            if evm_list:
                evm_address = evm_list[0].get("address")
            sol_list = addr_info.get("solana", [])
            if sol_list:
                sol_address = sol_list[0].get("address")
        except Exception:
            pass

        return {
            "configured": True,
            "logged_in": True,
            "address": evm_address,
            "evm_address": evm_address,
            "sol_address": sol_address,
            "account_name": status.get("currentAccountName"),
            "account_id": status.get("currentAccountId"),
            "account_count": status.get("accountCount", 1),
            "email": status.get("email"),
            "provider": "okx_agentic_wallet",
            "tee_secured": True,
        }
    except Exception as exc:
        return {
            "configured": False,
            "logged_in": False,
            "address": None,
            "evm_address": None,
            "sol_address": None,
            "account_name": None,
            "provider": "okx_agentic_wallet",
            "error": str(exc),
        }
