import ast
import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock

source = Path(__file__).resolve().parents[1] / "src/apis/map_info.py"
nodes = [n for n in ast.parse(source.read_text(encoding="utf-8")).body
         if not isinstance(n, (ast.Import, ast.ImportFrom))]


class MapInfoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.metadata = dict(x1=-100, x2=100, y1=-200, y2=200, minZoom=0, maxZoom=8)
        self.fetch = AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: self.metadata))
        self.ns = dict(asyncio=asyncio, math=math, time=time, Request=object, Response=object,
                       arequests=SimpleNamespace(get=self.fetch))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), self.ns)
        self.response = SimpleNamespace(status_code=200, headers={})

    async def test_only_allowlisted_maps_can_trigger_upstream_request(self):
        for game, variant in [("http:", "internal"), ("ats", "promods-classic"), ("ets2", "../secret")]:
            result = await self.ns["get_map_info"](None, self.response, game, variant)
            self.assertEqual(self.response.status_code, 404)
            self.assertIn("error", result)
        self.fetch.assert_not_awaited()

    async def test_concurrent_requests_share_one_cached_validated_result(self):
        result = await asyncio.gather(*[self.ns["get_map_info"](None, self.response, "ets2", "base") for _ in range(5)])
        self.assertTrue(all(r == self.metadata for r in result))
        self.fetch.assert_awaited_once()
        self.assertEqual(self.fetch.call_args.args[1], "https://map.charlws.com/ets2/base/info/TileMapInfo.json")
        self.assertEqual(self.response.headers["Cache-Control"], "public, max-age=3600")

    async def test_upstream_failure_is_not_cached_as_success(self):
        self.fetch.side_effect = TimeoutError()
        result = await self.ns["get_map_info"](None, self.response, "ats", "base")
        self.assertEqual(self.response.status_code, 502)
        self.assertIn("error", result)
        self.assertEqual(self.ns["_cache"], {})

    def test_rejects_nonfinite_or_reversed_bounds(self):
        for changes in [dict(x1=float("nan")), dict(y2=-300), dict(minZoom=-1), dict(maxZoom=99), dict(x1=True)]:
            with self.assertRaises(ValueError):
                self.ns["validate_metadata"]({**self.metadata, **changes})

    def test_server_online_count_preserves_zero_and_map_id(self):
        base = dict(id=4, name="Simulation 1", game="ETS2", online=True, mapid=2)
        for players in [0, 1140, None, -1, True, "100"]:
            result = self.ns["normalize_servers"]({"response": [{**base, "players": players}]})
            self.assertEqual(result[0]["mapid"], 2)
            expected = players if type(players) is int and players >= 0 else None
            self.assertEqual(result[0]["players"], expected)

    async def test_server_count_is_shared_and_refreshed_after_thirty_seconds(self):
        self.fetch.return_value = SimpleNamespace(status_code=200, json=lambda: {
            "response": [dict(id=4, name="Simulation 1", game="ETS2", mapid=2, players=100)]})
        first = await self.ns["get_tmp_servers"](None, self.response)
        self.assertEqual(first["servers"][0]["players"], 100)
        await self.ns["get_tmp_servers"](None, self.response)
        self.fetch.assert_awaited_once()
        self.assertLessEqual(self.ns["_server_cache"][0] - time.monotonic(), 30)
        self.ns["_server_cache"] = (time.monotonic() - 1, first["servers"])
        await self.ns["get_tmp_servers"](None, self.response)
        self.assertEqual(self.fetch.await_count, 2)


if __name__ == "__main__":
    unittest.main()
