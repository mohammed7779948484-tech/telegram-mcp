"""Additive, guarded batch wrapper for the existing Telegram MCP leave_chat tool."""
import re
from decimal import Decimal, ROUND_CEILING
from math import ceil
from time import monotonic
from typing import Optional, List

from mcp.types import ToolAnnotations
from telegram_mcp.runtime import (
    mcp, with_account, flood_category, bulk_leave_scope, canonical_account_label,
)
from telegram_mcp.tools.groups import leave_chat

# Per-account state: no global gate mutation, parallel batches, or automatic retry.
_ACTIVE_ACCOUNTS: set[str] = set()
_TELEGRAM_COOLDOWNS: dict[str, float] = {}


@mcp.tool(annotations=ToolAnnotations(
    title="Leave Chats Bulk", openWorldHint=True,
    destructiveHint=True, idempotentHint=False
))
@with_account(readonly=False)
# This is an orchestration call, not a Telegram lifecycle RPC. Each call to
# leave_chat keeps its validation and breaker; the scoped local budget is separate.
@flood_category("default")
async def leave_chats_bulk(
    chat_ids: List[int], account: Optional[str] = None, dry_run: bool = True
) -> dict:
    """Preview or leave explicit channel IDs sequentially using the existing guarded tool.

    Defaults to preview. Preview validates the request, not membership or ownership.
    The batch wrapper uses the default orchestration budget. Nested leave_chat
    uses a dedicated bounded local budget (120 operations per 300 seconds),
    retains its original validation and circuit breaker, and stops on FloodWait.
    Ordinary leave_chat calls retain their original category.
    Stops on the first non-success or exception, including FloodGate/FloodWait.
    Rate-limited results include retry_after_seconds when the duration is known.
    Local rounded waits are conservatively rounded up. Resume only after the
    indicated cooldown with the returned remaining_ids, after verifying membership.
    Never retry automatically, never unwrap leave_chat, never use direct Telegram RPC.
    Result statuses describe tool responses, not independent membership verification.
    """
    if not account or not isinstance(account, str) or not account.strip():
        return {"status": "invalid", "error": "An explicit account is required."}
    if not isinstance(chat_ids, list) or not 1 <= len(chat_ids) <= 120 or any(
        type(i) is not int or not str(i).startswith("-100") or i >= -1000000000000
        for i in chat_ids
    ):
        return {"status": "invalid", "error": "Supply 1–120 explicit marked channel IDs (-100...)."}
    ids = list(dict.fromkeys(chat_ids))
    if dry_run:
        return {"status": "preview", "account": account, "count": len(ids),
                "chat_ids": ids, "left_ids": [], "remaining_ids": ids,
                "membership_verified": False}
    label = canonical_account_label(account)
    if label in _ACTIVE_ACCOUNTS:
        return {"status": "busy", "left_ids": [], "remaining_ids": ids,
                "reason": "Another bulk leave is active for this account.",
                "membership_verified": False}
    deadline = _TELEGRAM_COOLDOWNS.get(label)
    if deadline is not None:
        remaining = ceil(deadline - monotonic())
        if remaining > 0:
            return {"status": "rate_limited", "left_ids": [], "remaining_ids": ids,
                    "reason": "Previous Telegram FloodWait cooldown is still active.",
                    "rate_limit_source": "telegram_floodwait",
                    "retry_after_seconds": remaining, "membership_verified": False}
        _TELEGRAM_COOLDOWNS.pop(label, None)
    _ACTIVE_ACCOUNTS.add(label)
    try:
        return await _execute_bulk_leave(ids, account, label)
    finally:
        _ACTIVE_ACCOUNTS.discard(label)


async def _execute_bulk_leave(ids: List[int], account: str, label: str) -> dict:
    left = []
    for pos, chat_id in enumerate(ids):
        try:
            with bulk_leave_scope(account):
                reply = await leave_chat(chat_id=chat_id, account=account)
        except Exception:
            return {"status": "stopped", "left_ids": left,
                    "remaining_ids": ids[pos:], "stopped_at": chat_id,
                    "reason": "Operation raised an exception; verify membership before resuming.",
                    "membership_verified": False}
        if not (isinstance(reply, str) and reply.startswith("Left channel/supergroup ")
                and reply.endswith(f" (ID: {chat_id}).")):
            source = _rate_limit_source(reply)
            limited = source is not None
            retry_after = _retry_after_seconds(reply, source)
            if source == "telegram_floodwait" and retry_after is not None:
                _TELEGRAM_COOLDOWNS[label] = monotonic() + retry_after
            return {"status": "rate_limited" if limited else "stopped",
                    "left_ids": left, "remaining_ids": ids[pos:], "stopped_at": chat_id,
                    "reason": reply if limited else "Non-success response; verify membership before resuming.",
                    "rate_limit_source": source,
                    "retry_after_seconds": retry_after,
                    "membership_verified": False}
        left.append(chat_id)
    return {"status": "completed", "left_ids": left, "remaining_ids": [],
            "membership_verified": False}


def _rate_limit_source(reply: object) -> Optional[str]:
    """Distinguish trusted error prefixes; never infer a flood from a chat title."""
    if not isinstance(reply, str):
        return None
    if reply.startswith("Rate limit exceeded (FloodGate):"):
        return "local_floodgate"
    if reply.startswith(("Rate limit exceeded (FloodWait):", "FloodWait:")):
        return "telegram_floodwait"
    if reply.startswith("Rate limit exceeded") or "Do NOT retry immediately" in reply:
        return "unspecified"
    return None


def _retry_after_seconds(reply: object, source: Optional[str]) -> Optional[int]:
    """Convert known runtime wait formats without understating rounded waits."""
    if not isinstance(reply, str):
        return None
    if source == "local_floodgate":
        pattern = r"^Rate limit exceeded \(FloodGate\): local pacing requires waiting ([0-9]{1,9}(?:\.[0-9])?) (seconds|minutes)\b"
    elif source == "telegram_floodwait":
        pattern = r"^(?:Rate limit exceeded \(FloodWait\)|FloodWait): Telegram requires waiting ([0-9]{1,9}) (seconds)\b"
    else:
        return None
    match = re.match(pattern, reply)
    if not match:
        return None
    value = Decimal(match[1])
    if source == "local_floodgate":
        # runtime.py rounds seconds to integers, minutes to one decimal place.
        # Include the maximum rounding error and a one-second safety margin.
        value = value * 60 + 4 if match[2] == "minutes" else value + 2
    if value <= 0:
        return None
    return int(value.to_integral_value(rounding=ROUND_CEILING))


__all__ = ["leave_chats_bulk"]
