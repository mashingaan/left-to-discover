"""Read-only mainnet verification for non-custodial sponsorship payments."""

import json
import re
from hashlib import sha256

import requests


BTC_GENESIS = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
SOL_GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
TRON_GENESIS = "00000000000000001ebf88508a03865c71d452e25f4d51194196a1d22b6653dc"
SPL_TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class VerificationError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def decode_base58(value):
    number = 0
    for char in value:
        number = number * 58 + BASE58.index(char)
    return b"\0" * (len(value) - len(value.lstrip("1"))) + number.to_bytes((number.bit_length() + 7) // 8, "big")


def tron_hex(address):
    if not re.fullmatch(f"T[{BASE58}]{{33}}", address):
        raise VerificationError("Invalid Tron address")
    raw = decode_base58(address)
    if len(raw) != 25 or raw[0] != 0x41 or sha256(sha256(raw[:-4]).digest()).digest()[:4] != raw[-4:]:
        raise VerificationError("Invalid Tron address checksum")
    return raw[:-4].hex()


def transaction_id(chain, value):
    if chain == "solana":
        if re.fullmatch(f"[{BASE58}]{{64,88}}", value) and len(decode_base58(value)) == 64:
            return value
    else:
        prefix = "0x" if chain == "evm" else ""
        text = value.lower().removeprefix(prefix) if prefix else value.lower()
        if re.fullmatch(r"[0-9a-f]{64}", text):
            return prefix + text
    raise VerificationError("Enter a transaction ID for the selected network")


class ChainClient:
    def __init__(self, endpoint):
        self.endpoint = endpoint

    def request(self, path="", payload=None, as_text=False):
        method = "GET" if payload is None else "POST"
        try:
            with requests.request(method, self.endpoint + path, json=payload, timeout=(3, 5),
                                  stream=True, allow_redirects=False) as response:
                require(response.status_code == 200, "The blockchain provider is unavailable or has no record of this transaction")
                data = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    data.extend(chunk)
                    require(len(data) <= 2 * 1024 * 1024, "The blockchain provider response is too large")
        except requests.RequestException as error:
            raise VerificationError("The blockchain provider is unavailable") from error
        return data.decode().strip() if as_text else json.loads(data)

    def rpc(self, method, *params):
        response = self.request(payload={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        require(response.get("id") == 1 and response.get("error") is None and "result" in response,
                "The blockchain provider could not answer the verification request")
        return response["result"]


def token_credit(logs, address, contract):
    amount = 0
    for log in logs:
        topics = [topic.lower().removeprefix("0x") for topic in log["topics"]]
        data = log["data"].removeprefix("0x")
        if (log["address"].lower().removeprefix("0x") == contract and len(topics) == 3 and
                topics[0] == TRANSFER_TOPIC[2:] and not log.get("removed", False) and re.fullmatch(r"[0-9a-fA-F]{64}", data)):
            amount += int(data, 16) * ((topics[2] == address) - (topics[1] == address))
    return amount


def evm(client, chain_id, tx_hash, address, contract):
    require(int(client.rpc("eth_chainId"), 16) == chain_id, "The provider is connected to the wrong network")
    address = address.lower()
    receipt = client.rpc("eth_getTransactionReceipt", tx_hash)
    require(receipt and receipt["status"] == "0x1" and receipt["transactionHash"].lower() == tx_hash,
            "No successful matching transaction receipt")
    block = client.rpc("eth_getBlockByNumber", receipt["blockNumber"], False)
    finalized = client.rpc("eth_getBlockByNumber", "finalized", False)
    require(block and finalized and block["hash"] == receipt["blockHash"], "The transaction is not in the canonical chain")
    height = int(block["number"], 16)
    depth = int(finalized["number"], 16) - height + 1
    require(depth > 0, "The transaction has not finalized")
    if contract:
        amount = token_credit(receipt["logs"], address[2:].rjust(64, "0"), contract.lower()[2:])
    else:
        tx = client.rpc("eth_getTransactionByHash", tx_hash)
        require(tx and tx["hash"].lower() == tx_hash and tx["blockHash"] == receipt["blockHash"] and
                (tx["to"] or "").lower() == address and tx["from"].lower() != address,
                "The native transfer must go directly to the receiving address")
        amount = int(tx["value"], 16)
    return amount, height, depth


def bitcoin(client, tx_hash, address, confirmations):
    require(client.request("/block-height/0", as_text=True) == BTC_GENESIS, "Bitcoin mainnet is required")
    tx = client.request(f"/tx/{tx_hash}")
    status = tx["status"]
    require(tx["txid"] == tx_hash and status["confirmed"], "Bitcoin transaction is unconfirmed")
    height = int(status["block_height"])
    tip = int(client.request("/blocks/tip/height", as_text=True))
    require(tip - height + 1 >= confirmations and
            client.request(f"/block-height/{height}", as_text=True) == status["block_hash"],
            "Bitcoin transaction needs more confirmations on the canonical chain")
    require(tx["vin"] and not any(item.get("is_coinbase") or (item.get("prevout") or {}).get("scriptpubkey_address") == address for item in tx["vin"]),
            "Bitcoin transfers spending from the receiving address are ineligible")
    amount = sum(item["value"] for item in tx["vout"] if item.get("scriptpubkey_address") == address)
    return amount, height, tip - height + 1


def solana(client, tx_hash, address, mint, decimals):
    require(client.rpc("getGenesisHash") == SOL_GENESIS, "Solana mainnet is required")
    result = client.rpc("getTransaction", tx_hash, {"commitment": "finalized", "encoding": "jsonParsed",
                                                     "maxSupportedTransactionVersion": 0})
    require(result and result["meta"] and result["meta"]["err"] is None and
            result["transaction"]["signatures"][0] == tx_hash, "No successful finalized Solana transaction")
    meta = result["meta"]
    if mint:
        def total(balances):
            return sum(int(item["uiTokenAmount"]["amount"]) for item in balances
                       if item.get("owner") == address and item["mint"] == mint and
                       item.get("programId") == SPL_TOKEN and item["uiTokenAmount"]["decimals"] == decimals)
        amount = total(meta["postTokenBalances"]) - total(meta["preTokenBalances"])
    else:
        message = result["transaction"]["message"]
        keys = [key["pubkey"] for key in message["accountKeys"]]
        require(address in keys, "The SOL transfer must go to the receiving address")
        index = keys.index(address)
        amount = meta["postBalances"][index] - meta["preBalances"][index]
        direct = 0
        for instruction in message["instructions"]:
            if instruction["programId"] == "1" * 32 and instruction.get("parsed", {}).get("type") == "transfer":
                info = instruction["parsed"]["info"]
                if info["destination"] == address and info["source"] != address:
                    direct += info["lamports"]
        require(amount == direct, "Only direct SOL transfers are accepted")
    return amount, result["slot"], None


def tron(client, tx_hash, address, contract):
    genesis = client.request("/walletsolidity/getblockbynum", payload={"num": 0})
    require(genesis["blockID"] == TRON_GENESIS, "Tron mainnet is required")
    key = {"value": tx_hash}
    receipt = client.request("/walletsolidity/gettransactioninfobyid", payload=key)
    require(receipt and receipt["id"].lower() == tx_hash and receipt.get("result") != "FAILED",
            "No successful solidified Tron receipt")
    recipient = tron_hex(address)
    if contract:
        require(receipt["receipt"]["result"] == "SUCCESS", "The TRC-20 transaction failed")
        amount = token_credit(receipt["log"], recipient[2:].rjust(64, "0"), tron_hex(contract)[2:])
    else:
        tx = client.request("/walletsolidity/gettransactionbyid", payload=key)
        moves = tx["raw_data"]["contract"]
        require(tx["txID"].lower() == tx_hash and tx["ret"][0]["contractRet"] == "SUCCESS" and
                len(moves) == 1 and moves[0]["type"] == "TransferContract", "Only direct TRX transfers are accepted")
        move = moves[0]["parameter"]["value"]
        require(move["to_address"].lower() == recipient and move["owner_address"].lower() != recipient,
                "The TRX transfer must go to the receiving address")
        amount = move["amount"]
    return amount, receipt["blockNumber"], None
