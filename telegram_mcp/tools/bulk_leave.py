"""Additive, guarded batch wrapper for the existing Telegram MCP leave_chat tool."""
from typing import Optional, List

from mcp.types import ToolAnnotations
from telegram_mcp.runtime import mcp, with_account, flood_category
from telegram_mcp.tools.groups import leave_chat


@mcp.tool(annotations=ToolAnnotations(
    title="Leave Chats Bulk", openWorldHint=True,
    destructiveHint=True, idempotentHint=False
))
@with_account(readonly=False)
@flood_category("channel_lifecycle")
async def leave_chats_bulk(
    chat_ids: List[int], account: Optional[str] = None, dry_run: bool = True
) -> dict:
    """Preview or leave explicit channel IDs sequentially using the existing guarded tool.

    Defaults to preview. Preview validates the request, not membership or ownership.
    Stops on the first non-success or exception, including FloodGate/FloodWait.
    Resume only after the indicated cooldown with the returned remaining_ids.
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
    left = []
    for pos, chat_id in enumerate(ids):
        try:
            reply = await leave_chat(chat_id=chat_id, account=account)
        except Exception:
            return {"status": "stopped", "left_ids": left,
                    "remaining_ids": ids[pos:], "stopped_at": chat_id,
                    "reason": "Operation raised an exception; verify membership before resuming."}
        if not (isinstance(reply, str) and reply.startswith("Left channel/supergroup ")
                and reply.endswith(f" (ID: {chat_id}).")):
            limited = isinstance(reply, str) and ("flood" in reply.lower() or
                       "rate limit" in reply.lower() or "Do NOT retry immediately" in reply)
            return {"status": "rate_limited" if limited else "stopped",
                    "left_ids": left, "remaining_ids": ids[pos:], "stopped_at": chat_id,
                    "reason": reply if limited else "Non-success response; verify membership before resuming."}
        left.append(chat_id)
    return {"status": "completed", "left_ids": left, "remaining_ids": [],
            "membership_verified": False}


__all__ = ["leave_chats_bulk"]
