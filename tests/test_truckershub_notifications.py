"""Exercise the actual outbox module without importing the production service."""

import importlib.util
import ast
import json
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
spec = importlib.util.spec_from_file_location(
    "truckershub_notify_tested", SRC / "functions/truckershub_notify.py"
)
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)
from truckershub_import import convert_job
from test_truckershub_import import fixture


def config():
    return SimpleNamespace(
        db_name="test",
        distance_unit="metric",
        hex_color="336699",
        discord_bot_token="private-fixture-token",
        hook_delivery_log=SimpleNamespace(
            channel_id="123456789012345678", webhook_url=""
        ),
        frontend_urls=SimpleNamespace(delivery="https://hub.example/delivery/{logid}"),
    )


class PayloadTests(unittest.TestCase):
    def test_pre_activation_and_history_are_silent(self):
        self.assertFalse(notify.recent_completion(99, 100, 110))
        self.assertFalse(notify.recent_completion(100, 90, 90000))
        self.assertFalse(notify.recent_completion(500, 100, 110))
        self.assertTrue(notify.recent_completion(100, 100, 110))

    def test_missing_optional_fuel_truck_and_mass_do_not_drop_notification(self):
        raw = fixture()
        raw.pop("fuel")
        raw.pop("truck")
        raw["cargo"].pop("mass")
        data = convert_job(raw)["data"]["object"]
        body = notify.build_payload(
            config(), "ABC123XY", "@everyone", data, 120, -50, lambda key: key
        )
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertEqual(
            body["embeds"][0]["url"], "https://hub.example/delivery/public/ABC123XY"
        )
        fields = {f["name"]: f["value"] for f in body["embeds"][0]["fields"]}
        self.assertEqual(fields["fuel"], "—")
        self.assertEqual(fields["truck"], "—")
        self.assertEqual(fields["net_profit"], "€-50")

    def test_channel_precedence_and_webhook_wait_receipt(self):
        cfg = config()
        cfg.hook_delivery_log.webhook_url = "https://discord.com/api/webhooks/1/fixture"
        self.assertTrue(notify.destination(cfg)[2])
        cfg.hook_delivery_log.channel_id = ""
        self.assertIn("wait=true", notify.destination(cfg)[0])
        self.assertFalse(notify.destination(cfg)[2])
        cfg.hook_delivery_log.webhook_url = (
            "https://untrusted.invalid/api/webhooks/1/fixture"
        )
        with self.assertRaises(ValueError):
            notify.destination(cfg)

    def test_nonce_is_stable_short_and_distinct(self):
        self.assertEqual(notify.nonce("test", 1), notify.nonce("test", 1))
        self.assertNotEqual(notify.nonce("test", 1), notify.nonce("test", 2))
        self.assertLessEqual(len(notify.nonce("test", 1)), 25)


class OutboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = {}

        def set_value(key, value, **kwargs):
            self.cache[key] = value

        self.lock = SimpleNamespace(
            acquire=Mock(return_value=True),
            owned=Mock(return_value=True),
            extend=Mock(),
            release=Mock(),
        )
        self.db = SimpleNamespace(
            execute=AsyncMock(),
            fetchall=AsyncMock(return_value=[(1, "{}", 0)]),
            fetchone=AsyncMock(return_value=(1,)),
            commit=AsyncMock(),
            new_conn=AsyncMock(),
            close_conn=AsyncMock(),
            extend_conn=AsyncMock(),
        )
        self.app = SimpleNamespace(
            config=config(),
            db=self.db,
            redis=SimpleNamespace(
                get=self.cache.get,
                set=set_value,
                hset=Mock(),
                lock=lambda *a, **kw: self.lock,
            ),
        )

    async def test_success_persists_message_receipt(self):
        with patch.object(
            notify, "send", AsyncMock(return_value=("discord-message", 0, ""))
        ) as send:
            await notify.drain(self.app, "test")
        send.assert_awaited_once()
        update = next(
            c for c in self.db.execute.await_args_list if "SET sent_at=" in c.args[1]
        )
        self.assertEqual(update.args[2][1:], ("discord-message", 1))

    async def test_missing_channel_keeps_pending_and_obeys_shared_cooldown(self):
        self.db.fetchall.return_value = [(1, "{}", 0), (2, "{}", 0)]
        with patch.object(
            notify, "send", AsyncMock(return_value=(None, 300, "Discord HTTP 404"))
        ) as send:
            await notify.drain(self.app, "test")
            await notify.drain(self.app, "test")
        self.assertEqual(send.await_count, 1)
        self.assertFalse(
            any("SET sent_at=" in c.args[1] for c in self.db.execute.await_args_list)
        )
        self.assertTrue(
            any(
                "SET next_attempt=" in c.args[1]
                for c in self.db.execute.await_args_list
            )
        )

    async def test_configuration_change_bypasses_old_target_cooldown(self):
        with patch.object(
            notify, "send", AsyncMock(return_value=(None, 300, "Discord HTTP 404"))
        ):
            await notify.drain(self.app, "test")
        self.app.config.hook_delivery_log.channel_id = "223456789012345678"
        with patch.object(
            notify, "send", AsyncMock(return_value=("ok", 0, ""))
        ) as send:
            await notify.drain(self.app, "test")
        send.assert_awaited_once()

    async def test_timeout_is_retryable_and_does_not_store_credentials(self):
        with patch.object(
            notify, "send", AsyncMock(side_effect=TimeoutError("private-fixture-token"))
        ):
            await notify.drain(self.app, "test")
        update = next(
            c
            for c in self.db.execute.await_args_list
            if "SET next_attempt=" in c.args[1]
        )
        self.assertEqual(update.args[2][1], "TimeoutError")

    async def test_deleted_delivery_is_not_sent(self):
        self.db.fetchone.return_value = None
        with patch.object(notify, "send", AsyncMock()) as send:
            await notify.drain(self.app, "test")
        send.assert_not_awaited()

    async def test_another_worker_owns_lease(self):
        self.lock.acquire.return_value = False
        await notify.drain(self.app, "test")
        self.db.execute.assert_not_awaited()

    async def test_activation_is_insert_once_and_persistent(self):
        await notify.prepare(self.app)
        self.assertTrue(
            any(
                "INSERT IGNORE INTO tracker_notification_start" in c.args[1]
                for c in self.db.execute.await_args_list
            )
        )
        self.db.close_conn.assert_awaited_once()

    async def test_enqueue_shares_delivery_transaction_and_has_unique_logid(self):
        self.db.fetchone.return_value = (int(time.time()) - 10,)
        data = convert_job(fixture())["data"]["object"]
        data["stop_time"] = (
            __import__("datetime")
            .datetime.now(__import__("datetime").timezone.utc)
            .isoformat()
        )
        req = SimpleNamespace(app=self.app, state=SimpleNamespace(dhrid="test"))
        with patch.dict(
            sys.modules, {"multilang": SimpleNamespace(ctr=lambda req, key: key)}
        ):
            await notify.enqueue(req, 1, "ABC123XY", "Driver", data, 100, 1000)
        self.assertTrue(
            any(
                "INSERT IGNORE INTO truckershub_notification" in c.args[1]
                for c in self.db.execute.await_args_list
            )
        )
        self.db.commit.assert_not_awaited()


class DeliveryTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def run_import(self, cancelled=False, external=False):
        source = SRC / "functions/tracker.py"
        nodes = [
            node
            for node in ast.parse(source.read_text(encoding="utf8")).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in ("_handle_new_job", "get_job_timestamp")
        ]
        order = []

        async def enqueue(*args):
            order.append("enqueue")

        async def commit(*args):
            order.append("commit")

        db = SimpleNamespace(
            execute=AsyncMock(),
            extend_conn=AsyncMock(),
            commit=AsyncMock(side_effect=commit),
            fetchone=AsyncMock(return_value=(10,)),
            fetchall=AsyncMock(
                side_effect=[
                    [] if external else [(1, "Driver", 1, "discord", 6, "")],
                    [],
                    [],
                ]
            ),
        )
        req = SimpleNamespace(
            app=SimpleNamespace(db=db, config=SimpleNamespace(), config_dict={}),
            state=SimpleNamespace(dhrid="test"),
        )
        ns = dict(
            datetime=datetime,
            timezone=timezone,
            json=json,
            TRACKER_MAP={"truckershub": 6},
            checkPerm=lambda *args: True,
            str2list=lambda value: [],
            insert_delivery=AsyncMock(return_value="ABC123XY"),
            business_date=lambda value: value,
            compress=lambda value: value,
            convertQuotation=lambda value: value,
            notification=AsyncMock(),
            process_economy=AsyncMock(),
            process_challenge=AsyncMock(),
        )
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), ns)
        raw = fixture()
        if cancelled:
            raw["status"] = "cancelled"
        with patch.dict(
            sys.modules,
            {
                "functions.tracker_sources": SimpleNamespace(save_source=AsyncMock()),
                "functions.truckershub_notify": SimpleNamespace(enqueue=enqueue),
            },
        ):
            result = await ns["_handle_new_job"](
                req,
                raw,
                convert_job(raw),
                "truckershub",
                bypass_tracker_check=True,
                allow_external_driver=True,
                historical=True,
            )
        self.assertEqual(len(result), 4)
        ns["notification"].assert_not_awaited()
        ns["process_challenge"].assert_not_awaited()
        ns["process_economy"].assert_not_awaited()
        return order

    async def test_history_mode_keeps_rewards_silent_but_commits_outbox_with_job(self):
        self.assertEqual(await self.run_import(), ["enqueue", "commit"])

    async def test_cancelled_and_external_jobs_do_not_queue(self):
        self.assertEqual(await self.run_import(cancelled=True), ["commit"])
        self.assertEqual(await self.run_import(external=True), ["commit"])


class DiscordTransportTests(unittest.IsolatedAsyncioTestCase):
    async def transport(self, status, result):
        response = SimpleNamespace(status=status, json=AsyncMock(return_value=result))

        class Reply:
            async def __aenter__(self):
                return response

            async def __aexit__(self, *args):
                pass

        post = Mock(return_value=Reply())

        class Session:
            async def __aenter__(self):
                return SimpleNamespace(post=post)

            async def __aexit__(self, *args):
                pass

        aio = SimpleNamespace(
            ClientSession=lambda **kw: Session(), ClientTimeout=lambda **kw: None
        )
        with patch.dict(sys.modules, {"aiohttp": aio}):
            value = await notify.send(config(), 5, {"embeds": []})
        return value, post

    async def test_success_uses_nonce_and_does_not_follow_redirects(self):
        result, post = await self.transport(200, {"id": "123"})
        self.assertEqual(result, ("123", 0, ""))
        self.assertTrue(post.call_args.kwargs["json"]["enforce_nonce"])
        self.assertEqual(
            post.call_args.kwargs["json"]["nonce"], notify.nonce("test", 5)
        )
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    async def test_rate_limit_and_missing_channel_stay_retryable(self):
        result, _ = await self.transport(429, {"retry_after": 5.5})
        self.assertEqual(result, (None, 5.5, "Discord HTTP 429"))
        result, _ = await self.transport(404, {"message": "secret fixture"})
        self.assertEqual(result, (None, 300, "Discord HTTP 404"))


if __name__ == "__main__":
    unittest.main()
