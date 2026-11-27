import ast
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from fleet_population import identity, population

STEAM = '76561198000000001'
OTHER = '76561198000000002'


class PopulationTests(unittest.TestCase):
    def test_cross_platform_and_registration_do_not_inflate_count(self):
        rosters = [[{'steam': STEAM, 'tmp': 10}], [{'steam': STEAM}, {'steam': OTHER}]]
        self.assertEqual(population([], rosters), {'tot': 2, 'registered': 0, 'external': 2})
        self.assertEqual(population([{'account': 1, 'steam': STEAM}], rosters),
                         {'tot': 2, 'registered': 1, 'external': 1})

    def test_transitive_identity_and_accounts_without_steam(self):
        accounts = [{'account': 1, 'tmp': 10}, {'account': 2}]
        self.assertEqual(population(accounts, [[{'tmp': 10, 'steam': STEAM}], [{'steam': STEAM}]]),
                         {'tot': 1, 'registered': 1, 'external': 0})

    def test_invalid_identifiers_never_merge(self):
        for value in [None, '', 0, -1, True, 1.0, 'unknown']:
            self.assertIsNone(identity(value))
        self.assertEqual(population([{'account': 1}, {'account': 2}], [])['tot'], 0)


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = SRC / 'functions/fleet_population.py'
        nodes = [node for node in ast.parse(path.read_text()).body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.ns = dict(asyncio=asyncio, json=json, time=time,
                       identity=identity, population=population, logger=Mock())
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), self.ns)
        self.cache = {}
        self.db = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(),
                                  fetchone=AsyncMock(return_value=(json.dumps({'truckersmp_vtc_id': 42}),)),
                                  fetchall=AsyncMock(return_value=[(0, STEAM, 10)]))
        self.app = SimpleNamespace(db=self.db, config=SimpleNamespace(trackers=[]),
                                   redis=SimpleNamespace(get=self.cache.get, set=self.cache.__setitem__))
        self.fetch = AsyncMock(return_value=[{'steam': STEAM, 'tmp': 10}, {'steam': OTHER}])
        self.ns['tmp_roster'] = self.fetch

    async def test_success_failure_then_departure(self):
        await self.ns['refresh'](self.app, 'test')
        result = self.ns['public_population'](self.app)
        self.assertEqual((result['tot'], result['external']), (2, 1))
        self.fetch.side_effect = RuntimeError('unavailable')
        await self.ns['refresh'](self.app, 'test')
        result = self.ns['public_population'](self.app)
        self.assertEqual(result['tot'], 2)
        self.assertTrue(result['stale'])
        self.fetch.side_effect = None
        self.fetch.return_value = []
        await self.ns['refresh'](self.app, 'test')
        self.assertEqual(self.ns['public_population'](self.app)['tot'], 0)

    async def test_initial_failure_is_not_a_complete_count(self):
        self.fetch.side_effect = ValueError('bad response')
        await self.ns['refresh'](self.app, 'test')
        result = self.ns['public_population'](self.app)
        self.assertIsNone(result['tot'])
        self.assertFalse(result['complete'])

    async def test_existing_configuration_change_selects_new_vtc(self):
        await self.ns['refresh'](self.app, 'test')
        self.fetch.assert_awaited_once_with(self.app, 'test', '42')
        self.fetch.reset_mock()
        self.db.fetchone.return_value = (json.dumps({'truckersmp_vtc_id': '99'}),)
        self.fetch.return_value = []
        await self.ns['refresh'](self.app, 'test')
        self.fetch.assert_awaited_once_with(self.app, 'test', '99')
        self.assertEqual(self.ns['public_population'](self.app)['tot'], 0)

    async def test_removed_configuration_excludes_old_roster(self):
        await self.ns['refresh'](self.app, 'test')
        self.db.fetchone.return_value = ('{}',)
        await self.ns['refresh'](self.app, 'test')
        self.assertIsNone(self.ns['public_population'](self.app)['tot'])

    async def test_test_accounts_and_other_platform_snapshots_are_excluded(self):
        self.db.fetchall.return_value += [(1, None, None), (2, '76561198000000099', None)]
        self.cache['fleet-roster:trucky:42'] = json.dumps({'rows': [{'steam': '76561198000000099'}]})
        await self.ns['refresh'](self.app, 'test')
        result = self.ns['public_population'](self.app)
        self.assertEqual((result['tot'], result['registered'], result['external']), (2, 1, 1))
        self.assertEqual(result['basis'], 'tmp')

    async def test_tmp_rejects_incomplete_list(self):
        # Use the real adapter rather than the refresh fixture.
        path = SRC / 'functions/fleet_population.py'
        node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'tmp_roster')
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), self.ns)
        payload = {'error': False, 'response': {'members_count': 2, 'members': [{'user_id': 10}]}}
        self.ns['arequests'] = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: payload)))
        with self.assertRaises(ValueError):
            await self.ns['tmp_roster'](self.app, 'test', '42')

    def test_missing_identity_is_rejected_instead_of_double_counted(self):
        with self.assertRaises(ValueError):
            self.ns['roster_row']({'id': 1, 'name': 'Same name'})
        self.assertEqual(self.ns['roster_row']({'user_id': 10}), {'tmp': '10'})


if __name__ == '__main__':
    unittest.main()
