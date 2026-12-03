"""Exercise the real config handlers without a live database or administrator account."""
import ast
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlparse


class Response:
    def __init__(self, status_code=200):
        self.status_code = status_code
        self.headers = {}


def handlers():
    source = Path(__file__).resolve().parents[1] / "src/external_plugins/client-config.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    names = {"public_client_config", "get_client_global_config", "patch_client_global_config", "valid_login_hero_url"}
    selected = ast.Module(body=[node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names], type_ignores=[])
    env = {"json": json, "urlparse": urlparse, "Request": object, "Response": Response, "Header": lambda value: value,
           "ratelimit": AsyncMock(return_value=(False, {})), "auth": AsyncMock(return_value={"error": False}),
           "convertQuotation": lambda value: value.replace("'", "''")}
    exec(compile(selected, str(source), "exec"), env)
    return env


class ClientUIStyleTests(unittest.IsolatedAsyncioTestCase):
    async def test_photo_url_saves_and_round_trips_without_changing_other_config(self):
        for url in ("", " https://photos.example.invalid/ets2.jpg "):
            env = handlers()
            original = {"name": "Existing Fleet", "ui_style": "classic", "plugins": ["event"], "gallery": []}
            db = SimpleNamespace(new_conn=AsyncMock(), execute=AsyncMock(), fetchall=AsyncMock(return_value=[(json.dumps(original),)]), commit=AsyncMock())
            redis = MagicMock()
            request = SimpleNamespace(app=SimpleNamespace(db=db, redis=redis, config=SimpleNamespace(db_name="test")), state=SimpleNamespace(dhrid="test"), json=AsyncMock(return_value={"config": {"login_hero_url": url}, "assets": {}}))
            result = await env["patch_client_global_config"](request, Response(), "test-admin")
            self.assertEqual(result.status_code, 204)
            saved = json.loads(redis.set.call_args.args[1])
            self.assertEqual(saved, {**original, "login_hero_url": url.strip()})
            redis.get.return_value = json.dumps(saved)
            public = await env["get_client_global_config"](request, Response())
            self.assertEqual(public["login_hero_url"], url.strip())

    async def test_all_three_styles_save_and_are_exposed_publicly(self):
        for style in ("classic", "dispatch", "deepblue", "classic"):
            with self.subTest(style=style):
                env = handlers()
                original = {"name": "Existing Fleet", "ui_style": "dispatch", "plugins": ["event"], "gallery": []}
                db = SimpleNamespace(new_conn=AsyncMock(), execute=AsyncMock(), fetchall=AsyncMock(return_value=[(json.dumps(original),)]), commit=AsyncMock())
                redis = MagicMock()
                request = SimpleNamespace(app=SimpleNamespace(db=db, redis=redis, config=SimpleNamespace(db_name="test")), state=SimpleNamespace(dhrid="test"), json=AsyncMock(return_value={"config": {"ui_style": style}, "assets": {}}))
                result = await env["patch_client_global_config"](request, Response(), "test-admin")
                self.assertEqual(result.status_code, 204)
                saved = json.loads(redis.set.call_args.args[1])
                self.assertEqual(saved, {**original, "ui_style": style})
                env["auth"].assert_awaited_once_with("test-admin", request, required_permission=["administrator"])
                redis.get.return_value = json.dumps(saved)
                public = await env["get_client_global_config"](request, Response())
                self.assertEqual(public["ui_style"], style)

    async def test_invalid_styles_and_shapes_cannot_write_config(self):
        for config in ({"ui_style": "unknown"}, {"ui_style": None}, {"login_hero_url": None}, {"login_hero_url": "/relative.jpg"}, {"login_hero_url": "javascript:alert(1)"}, {"login_hero_url": "https://user:pass@example.com/i.jpg"}, {"login_hero_url": "x" * 2049}, [], None):
            with self.subTest(config=config):
                env = handlers()
                db = SimpleNamespace(new_conn=AsyncMock(), execute=AsyncMock(), fetchall=AsyncMock(return_value=[("{}",)]), commit=AsyncMock())
                request = SimpleNamespace(app=SimpleNamespace(db=db, redis=MagicMock(), config=SimpleNamespace(db_name="test")), state=SimpleNamespace(dhrid="test"), json=AsyncMock(return_value={"config": config, "assets": {}}))
                response = Response()
                await env["patch_client_global_config"](request, response, "test-admin")
                self.assertEqual(response.status_code, 400)
                db.commit.assert_not_awaited()

    async def test_style_change_still_requires_administrator(self):
        env = handlers()
        env["auth"].return_value = {"error": True, "code": 403}
        db = SimpleNamespace(new_conn=AsyncMock())
        request = SimpleNamespace(app=SimpleNamespace(db=db), state=SimpleNamespace(dhrid="test"))
        response = Response()
        await env["patch_client_global_config"](request, response, "not-admin")
        self.assertEqual(response.status_code, 403)
        db.new_conn.assert_not_awaited()
