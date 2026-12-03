import os
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from event_slot_schema import prepare, prepare_startup


class SchemaStartupTests(unittest.IsolatedAsyncioTestCase):
    def app(self):
        db = SimpleNamespace(**{name: AsyncMock() for name in (
            "new_conn", "execute", "commit", "close_conn",
        )})
        return SimpleNamespace(db=db, config=SimpleNamespace(db_name="existing_hub"))

    async def test_existing_instance_is_prepared_without_database_initializer(self):
        app = self.app()
        await prepare_startup(app)
        app.db.new_conn.assert_awaited_once_with(
            "event-slot-schema-startup", db_name="existing_hub",
        )
        tables = [call.args[1] for call in app.db.execute.await_args_list]
        self.assertTrue(any("event_slot_state" in sql for sql in tables))
        self.assertTrue(any("event_slot_audit" in sql for sql in tables))
        self.assertTrue(all(sql.startswith("CREATE TABLE IF NOT EXISTS") for sql in tables))
        app.db.commit.assert_awaited_once()
        app.db.close_conn.assert_awaited_once()

    async def test_schema_failure_aborts_startup_and_releases_connection(self):
        app = self.app()
        app.db.execute.side_effect = RuntimeError("DDL permission denied")
        with self.assertRaisesRegex(RuntimeError, "DDL permission denied"):
            await prepare_startup(app)
        app.db.commit.assert_not_awaited()
        app.db.close_conn.assert_awaited_once_with("event-slot-schema-startup")


@unittest.skipUnless(os.environ.get("HUB_EVENT_SLOT_TEST_DB") == "1", "opt-in local InnoDB test")
class SchemaInnoDBTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import pymysql
        self.conn = pymysql.connect(
            host="127.0.0.1", port=int(os.environ.get("HUB_EVENT_SLOT_TEST_PORT", "13317")),
            user="root", password=os.environ.get("HUB_EVENT_SLOT_TEST_PASSWORD", ""), autocommit=False,
        )
        self.cursor = self.conn.cursor()
        self.database = "hub_slot_schema_test_" + uuid.uuid4().hex
        self.cursor.execute(f"CREATE DATABASE {self.database}")
        self.cursor.execute(f"USE {self.database}")
        db = SimpleNamespace(
            new_conn=AsyncMock(), close_conn=AsyncMock(),
            execute=AsyncMock(side_effect=lambda rid, sql: self.cursor.execute(sql)),
            commit=AsyncMock(side_effect=lambda rid: self.conn.commit()),
        )
        self.app = SimpleNamespace(db=db, config=SimpleNamespace(db_name=self.database))

    def tearDown(self):
        self.conn.rollback()
        self.cursor.execute(f"DROP DATABASE {self.database}")
        self.cursor.close()
        self.conn.close()

    async def test_startup_adds_tables_to_an_existing_database(self):
        await prepare_startup(self.app)
        self.cursor.execute("INSERT INTO event_slot_state VALUES (1, '{\"version\":1}')")
        self.cursor.execute("INSERT INTO event_slot_audit(eventid,actor,action,details,created) VALUES (1,'discord:test','configure','{}',1)")
        self.conn.commit()
        self.cursor.execute("SELECT COUNT(*) FROM event_slot_audit")
        self.assertEqual(self.cursor.fetchone()[0], 1)

    async def test_repeat_startup_and_initializer_preserve_existing_bookings_and_audit(self):
        prepare(self.cursor)
        payload = '{"version":7,"bookings":{"1":{"vtc_name":"Existing fleet"}}}'
        self.cursor.execute("INSERT INTO event_slot_state VALUES (1,%s)", (payload,))
        self.cursor.execute("INSERT INTO event_slot_audit(eventid,actor,action,details,created) VALUES (1,'discord:test','book','{}',1)")
        self.conn.commit()
        await prepare_startup(self.app)
        await prepare_startup(self.app)
        prepare(self.cursor)
        self.cursor.execute("SELECT state_json FROM event_slot_state WHERE eventid=1")
        self.assertEqual(self.cursor.fetchone()[0], payload)
        self.cursor.execute("SELECT COUNT(*) FROM event_slot_audit")
        self.assertEqual(self.cursor.fetchone()[0], 1)
