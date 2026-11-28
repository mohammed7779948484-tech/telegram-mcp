"""Offline contract tests for the guarded bulk leave tool."""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock

modules = {n: types.ModuleType(n) for n in (
    "mcp", "mcp.types", "telegram_mcp", "telegram_mcp.runtime",
    "telegram_mcp.tools", "telegram_mcp.tools.groups",
)}
modules["mcp.types"].ToolAnnotations = lambda **kwargs: kwargs
rt = modules["telegram_mcp.runtime"]
rt.mcp = types.SimpleNamespace(tool=lambda **kwargs: lambda f: f)
rt.with_account = lambda **kwargs: lambda f: f
rt.flood_category = lambda category: lambda f: f
modules["telegram_mcp.tools.groups"].leave_chat = AsyncMock()
previous = {k: sys.modules.get(k) for k in modules}
sys.modules.update(modules)
try:
    path = pathlib.Path(__file__).resolve().parents[1] / "telegram_mcp/tools/bulk_leave.py"
    spec = importlib.util.spec_from_file_location("bulk_leave_under_test", path)
    bulk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bulk)
finally:
    for k, v in previous.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v

A, B, C = -1001234567890, -1002345678901, -1003456789012


def success(chat_id, account):
    return f"Left channel/supergroup Example (ID: {chat_id})."


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        bulk.leave_chat = AsyncMock(side_effect=success)

    async def test_preview_default(self):
        r = await bulk.leave_chats_bulk([A, B, A], account="default")
        self.assertEqual(r["chat_ids"], [A, B])
        self.assertEqual(r["status"], "preview")
        bulk.leave_chat.assert_not_awaited()

    async def test_explicit_account(self):
        r = await bulk.leave_chats_bulk([A], dry_run=False)
        self.assertEqual(r["status"], "invalid")
        bulk.leave_chat.assert_not_awaited()

    async def test_invalid_ids(self):
        for ids in ([], [True], [123], ["-1001234567890"], [A] * 121):
            r = await bulk.leave_chats_bulk(ids, "default", False)
            self.assertEqual(r["status"], "invalid")
        bulk.leave_chat.assert_not_awaited()

    async def test_success_and_dedup(self):
        r = await bulk.leave_chats_bulk([A, B, A], account="default", dry_run=False)
        self.assertEqual(r["left_ids"], [A, B])
        self.assertEqual(r["remaining_ids"], [])
        self.assertEqual(bulk.leave_chat.await_count, 2)
        self.assertEqual(bulk.leave_chat.await_args_list[0].kwargs,
                         {"chat_id": A, "account": "default"})

    async def test_local_rate_limit(self):
        bulk.leave_chat.side_effect = [
            success(A, "default"),
            "Rate limit exceeded (FloodGate): local pacing requires waiting 5.0 minutes. Do NOT retry immediately.",
        ]
        r = await bulk.leave_chats_bulk([A, B, C], "default", False)
        self.assertEqual(r["status"], "rate_limited")
        self.assertEqual(r["left_ids"], [A])
        self.assertEqual(r["remaining_ids"], [B, C])
        self.assertEqual(bulk.leave_chat.await_count, 2)

    async def test_telegram_floodwait(self):
        bulk.leave_chat.side_effect = [
            "FloodWait: Telegram requires waiting 60 seconds. Do NOT retry immediately."
        ]
        r = await bulk.leave_chats_bulk([A, B], "default", False)
        self.assertEqual(r["status"], "rate_limited")
        self.assertEqual(bulk.leave_chat.await_count, 1)

    async def test_error_stops(self):
        bulk.leave_chat.side_effect = ["Error: access denied"]
        r = await bulk.leave_chats_bulk([A, B], "default", False)
        self.assertEqual(r["remaining_ids"], [A, B])
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(bulk.leave_chat.await_count, 1)

    async def test_exception_stops(self):
        bulk.leave_chat.side_effect = RuntimeError("test exception")
        r = await bulk.leave_chats_bulk([A, B], "default", False)
        self.assertEqual(r["remaining_ids"], [A, B])
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(bulk.leave_chat.await_count, 1)

    async def test_wrong_id_not_success(self):
        bulk.leave_chat.side_effect = [success(B, "default")]
        r = await bulk.leave_chats_bulk([A, B], "default", False)
        self.assertEqual(r["left_ids"], [])
        self.assertEqual(r["status"], "stopped")
