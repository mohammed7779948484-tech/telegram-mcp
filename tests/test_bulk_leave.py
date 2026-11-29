"""Offline contract tests for the guarded bulk leave tool."""
import asyncio
import importlib.util
from contextlib import nullcontext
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
rt.bulk_leave_scope = lambda account: nullcontext()
rt.canonical_account_label = lambda account: account.strip().lower().replace('-', '_')
categories = {}


def register_category(category):
    def decorator(fn):
        categories[fn.__name__] = category
        return fn
    return decorator


rt.flood_category = register_category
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
        bulk._ACTIVE_ACCOUNTS.clear()
        bulk._TELEGRAM_COOLDOWNS.clear()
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
        self.assertEqual(r["rate_limit_source"], "local_floodgate")
        self.assertEqual(r["retry_after_seconds"], 304)
        self.assertFalse(r["membership_verified"])
        self.assertEqual(bulk.leave_chat.await_count, 2)

    async def test_telegram_floodwait(self):
        bulk.leave_chat.side_effect = [
            "FloodWait: Telegram requires waiting 60 seconds. Do NOT retry immediately."
        ]
        r = await bulk.leave_chats_bulk([A, B], "default", False)
        self.assertEqual(r["status"], "rate_limited")
        self.assertEqual(r["rate_limit_source"], "telegram_floodwait")
        self.assertEqual(r["retry_after_seconds"], 60)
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


    async def test_orchestrator_does_not_charge_lifecycle(self):
        self.assertEqual(categories["leave_chats_bulk"], "default")
        D = -1004567890123
        slots = 3

        async def guarded_leave(chat_id, account):
            nonlocal slots
            if slots == 0:
                return "Rate limit exceeded (FloodGate): local pacing requires waiting 5 minutes."
            slots -= 1
            return success(chat_id, account)

        bulk.leave_chat.side_effect = guarded_leave
        preview = await bulk.leave_chats_bulk([A, B, C, D], account="default")
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(slots, 3)
        r = await bulk.leave_chats_bulk([A, B, C, D], account="default", dry_run=False)
        self.assertEqual(r["left_ids"], [A, B, C])
        self.assertEqual(r["remaining_ids"], [D])
        self.assertEqual(r["rate_limit_source"], "local_floodgate")
        self.assertEqual(slots, 0)
        self.assertEqual(bulk.leave_chat.await_count, 4)

    async def test_real_floodwait_prefix(self):
        bulk.leave_chat.side_effect = [
            "Rate limit exceeded (FloodWait): Telegram requires waiting 300 seconds."
        ]
        r = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(r["rate_limit_source"], "telegram_floodwait")
        self.assertEqual(r["remaining_ids"], [A, B])
        bulk.leave_chat.assert_awaited_once()

    async def test_generic_deferral_is_not_attributed_to_telegram(self):
        bulk.leave_chat.side_effect = ["Rate limit exceeded: Do NOT retry immediately."]
        r = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(r["rate_limit_source"], "unspecified")
        self.assertIsNone(r["retry_after_seconds"])
        self.assertEqual(r["remaining_ids"], [A, B])
        bulk.leave_chat.assert_awaited_once()

    async def test_unrelated_flood_word_is_not_a_rate_limit(self):
        bulk.leave_chat.side_effect = ["Error: flood channel unavailable"]
        r = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(r["status"], "stopped")
        self.assertIsNone(r["rate_limit_source"])

    async def test_success_title_may_contain_flood(self):
        bulk.leave_chat.side_effect = [f"Left channel/supergroup FloodGate (ID: {A})."]
        r = await bulk.leave_chats_bulk([A], account="default", dry_run=False)
        self.assertEqual(r["status"], "completed")
        self.assertFalse(r["membership_verified"])

    async def test_non_string_reply_stops(self):
        bulk.leave_chat.side_effect = [{"unexpected": True}]
        r = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(r["remaining_ids"], [A, B])
        self.assertFalse(r["membership_verified"])

    async def test_maximum_preview_is_non_destructive(self):
        ids = [A + i for i in range(120)]
        r = await bulk.leave_chats_bulk(ids, account="default")
        self.assertEqual(r["count"], 120)
        self.assertEqual(r["remaining_ids"], ids)
        bulk.leave_chat.assert_not_awaited()


    def test_retry_after_runtime_formats(self):
        for wait, expected in (("5.1 minutes", 310), ("5.2 minutes", 316),
                               ("89 seconds", 91), ("0 seconds", 2)):
            reply = f"Rate limit exceeded (FloodGate): local pacing requires waiting {wait} before repeating leave_chat."
            self.assertEqual(bulk._retry_after_seconds(reply, "local_floodgate"), expected)
        reply = "Rate limit exceeded (FloodWait): Telegram requires waiting 600 seconds before repeating this operation."
        self.assertEqual(bulk._retry_after_seconds(reply, "telegram_floodwait"), 600)

    def test_unknown_and_invalid_waits_remain_unknown(self):
        for reply, source in (
            ("Rate limit exceeded (FloodWait): Telegram requires waiting an unknown duration", "telegram_floodwait"),
            ("FloodWait: Telegram requires waiting 0 seconds", "telegram_floodwait"),
            ("Rate limit exceeded (FloodGate): local pacing requires waiting -1 seconds", "local_floodgate"),
            ("Rate limit exceeded: 1 seconds", "unspecified"),
            (None, "local_floodgate"),
        ):
            self.assertIsNone(bulk._retry_after_seconds(reply, source))


    async def test_full_batch_delegates_to_guarded_leave(self):
        ids = [A + i for i in range(120)]
        r = await bulk.leave_chats_bulk(ids, account="default", dry_run=False)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["left_ids"], ids)
        self.assertEqual(bulk.leave_chat.await_count, 120)
        self.assertEqual(bulk._ACTIVE_ACCOUNTS, set())

    async def test_real_wait_prevents_immediate_reentry(self):
        bulk.leave_chat.side_effect = ["FloodWait: Telegram requires waiting 60 seconds."]
        r = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(r["status"], "rate_limited")
        again = await bulk.leave_chats_bulk([A, B], account=" DEFAULT ", dry_run=False)
        self.assertEqual(again["rate_limit_source"], "telegram_floodwait")
        self.assertGreater(again["retry_after_seconds"], 0)
        self.assertEqual(again["remaining_ids"], [A, B])
        bulk.leave_chat.assert_awaited_once()
        bulk._TELEGRAM_COOLDOWNS["default"] = bulk.monotonic() - 1
        bulk.leave_chat.side_effect = success
        resumed = await bulk.leave_chats_bulk([A, B], account="default", dry_run=False)
        self.assertEqual(resumed["left_ids"], [A, B])

    async def test_concurrent_bulk_same_account_rejected(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def hold(chat_id, account):
            entered.set()
            await release.wait()
            return success(chat_id, account)

        bulk.leave_chat.side_effect = hold
        first = asyncio.create_task(bulk.leave_chats_bulk([A], account="default", dry_run=False))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            second = await bulk.leave_chats_bulk([B], account=" DEFAULT ", dry_run=False)
            self.assertEqual(second["status"], "busy")
            self.assertEqual(second["remaining_ids"], [B])
        finally:
            release.set()
            await first
        self.assertEqual(bulk._ACTIVE_ACCOUNTS, set())

    async def test_cancelled_batch_releases_account(self):
        entered = asyncio.Event()

        async def hold(chat_id, account):
            entered.set()
            await asyncio.Event().wait()

        bulk.leave_chat.side_effect = hold
        task = asyncio.create_task(bulk.leave_chats_bulk([A], account="default", dry_run=False))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(bulk._ACTIVE_ACCOUNTS, set())
        bulk.leave_chat.side_effect = success
        r = await bulk.leave_chats_bulk([A], account="default", dry_run=False)
        self.assertEqual(r["status"], "completed")
