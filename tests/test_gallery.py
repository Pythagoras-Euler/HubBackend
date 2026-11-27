import ast
import asyncio
import json
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from PIL import Image

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from gallery import MAX_BYTES, image_id, normalize_gallery, validate_image


def endpoints():
    # Isolate endpoint behavior from the project's production database/service imports.
    tree = ast.parse((SRC / 'functions/gallery.py').read_text())
    functions = ast.Module(body=[node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)], type_ignores=[])
    scope = dict(Request=object, Response=lambda **kw: SimpleNamespace(**kw), Header=lambda value: value,
                 asyncio=asyncio, json=json, re=__import__('re'), image_id=image_id, MAX_BYTES=MAX_BYTES,
                 auth=AsyncMock(return_value={'error': False, 'uid': 3}),
                 ratelimit=AsyncMock(return_value=(False, {})))
    exec(compile(functions, 'gallery endpoints', 'exec'), scope)
    return scope


class ValidationTests(unittest.TestCase):
    def test_middleware_binary_exception_is_scoped_to_gallery_upload(self):
        tree = ast.parse((SRC / 'api.py').read_text())
        node = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == 'gallery_upload' for target in node.targets))
        code = compile(ast.Module(body=[node], type_ignores=[]), 'upload middleware', 'exec')
        cases = [('/client/gallery/images', 'POST', 'upload', 'application/octet-stream', True),
                 ('/client/gallery/images', 'POST', 'external', 'application/octet-stream', False),
                 ('/client/gallery/images', 'PATCH', 'upload', 'application/octet-stream', False),
                 ('/client/config/global', 'POST', 'upload', 'application/octet-stream', False),
                 ('/client/gallery/images', 'POST', 'upload', 'text/plain', False)]
        for path, method, source, content_type, expected in cases:
            scope = {'real_path': path, 'request': SimpleNamespace(method=method, query_params={'source': source}, headers={'content-type': content_type})}
            exec(code, scope)
            self.assertEqual(scope['gallery_upload'], expected)

    def test_legacy_description_and_stable_id(self):
        original = {'url': 'https://example.com/image.png', 'title': '旧描述', 'cols': 2}
        first = normalize_gallery([original], '/api')[0]
        second = normalize_gallery([{**first, 'description': '新描述', 'pinned': True, 'visible': False}], '/api')[0]
        self.assertEqual(first['description'], '旧描述')
        self.assertEqual(first['id'], second['id'])
        self.assertTrue(second['visible'])
        self.assertEqual(second['cols'], 2)

    def test_reject_invalid_metadata(self):
        for change in ({'url': 'javascript:alert(1)'}, {'url': 'https://127.0.0.1/x'},
                       {'description': 'a' * 2001}, {'pinned': 'yes'}, {'cols': 0}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                normalize_gallery([{'url': 'https://example.com/image.png', **change}], '/api')
        with self.assertRaises(ValueError):
            normalize_gallery([{'url': 'https://example.com/i.png'}] * 2, '/api')

    def test_raster_and_size_validation(self):
        output = BytesIO()
        Image.new('RGB', (2, 2)).save(output, format='PNG')
        self.assertEqual(validate_image(output.getvalue()), 'image/png')
        for data in (b'<svg></svg>', b'not an image', b'x' * (MAX_BYTES + 1)):
            with self.assertRaises(ValueError): validate_image(data)
        # The full inclusive 30 MiB boundary is accepted for a valid raster.
        png = output.getvalue()
        self.assertEqual(validate_image(png + b'\0' * (MAX_BYTES - len(png))), 'image/png')


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = endpoints()
        self.db = SimpleNamespace(new_conn=AsyncMock(), execute=AsyncMock(), commit=AsyncMock(),
                                  fetchone=AsyncMock(), fetchall=AsyncMock())
        self.request = SimpleNamespace(app=SimpleNamespace(db=self.db, config=SimpleNamespace(db_name='test')),
                                       state=SimpleNamespace(dhrid='test'), json=AsyncMock())
        self.scope['read_gallery'] = AsyncMock(return_value=[{'url': 'https://example.com/i.png', 'visible': True}])

    async def test_public_list_filters_hidden_and_returns_counts(self):
        self.scope['read_gallery'].return_value += [{'url': 'https://example.com/hidden.png', 'visible': False}]
        identity = image_id('https://example.com/i.png')
        self.db.fetchall.return_value = [(identity, 4, 0)]
        data = await self.scope['get_gallery'](self.request, SimpleNamespace(), None)
        self.assertEqual(len(data['images']), 1)
        self.assertEqual(data['images'][0]['favorites'], 4)
        self.assertFalse(data['images'][0]['favorited'])

    async def test_favorite_is_idempotent_and_uses_authenticated_uid(self):
        self.request.json.return_value = {'favorite': True, 'uid': 999}
        self.db.fetchone.return_value = (1,)
        identity = image_id('https://example.com/i.png')
        for _ in range(2):
            result = await self.scope['favorite_gallery_image'](self.request, SimpleNamespace(), identity, 'Bearer test')
            self.assertEqual(result, {'favorites': 1, 'favorited': True})
        inserts = [call for call in self.db.execute.call_args_list if call.args[1].startswith('INSERT')]
        self.assertEqual(len(inserts), 2)
        self.assertTrue(all('INSERT IGNORE' in call.args[1] and call.args[2] == (identity, 3) for call in inserts))

    async def test_unfavorite_and_missing_image(self):
        self.request.json.return_value = {'favorite': False}
        self.db.fetchone.return_value = (0,)
        identity = image_id('https://example.com/i.png')
        result = await self.scope['favorite_gallery_image'](self.request, SimpleNamespace(), identity, 'Bearer test')
        self.assertFalse(result['favorited'])
        response = SimpleNamespace()
        await self.scope['favorite_gallery_image'](self.request, response, 'a' * 64, 'Bearer test')
        self.assertEqual(response.status_code, 404)

    async def test_upload_permissions_and_stream_limit(self):
        self.scope['auth'].return_value = {'error': 'denied', 'code': 403}
        response = SimpleNamespace()
        await self.scope['upload_gallery_image'](self.request, response, 'upload', 'Bearer test')
        self.assertEqual(response.status_code, 403)
        self.scope['auth'].return_value = {'error': False, 'uid': 3}
        async def stream():
            yield b'x' * MAX_BYTES
            yield b'x'
        self.request.stream = stream
        await self.scope['upload_gallery_image'](self.request, response, 'upload', 'Bearer test')
        self.assertEqual(response.status_code, 413)

    async def test_invalid_favorite_value(self):
        self.request.json.return_value = {'favorite': 'true'}
        response = SimpleNamespace()
        await self.scope['favorite_gallery_image'](self.request, response, 'a' * 64, 'Bearer test')
        self.assertEqual(response.status_code, 422)
        self.db.commit.assert_not_awaited()

    async def test_internal_upload_survives_reopen_and_external_keeps_url(self):
        import hashlib
        import uuid
        import aiohttp
        output = BytesIO()
        Image.new('RGB', (3, 3)).save(output, format='PNG')
        png = output.getvalue()
        self.scope.update(hashlib=hashlib, uuid=uuid, aiohttp=aiohttp, validate_image=validate_image,
                          _decode_slots=asyncio.Semaphore(2), fetch_image=AsyncMock(return_value=png))
        self.request.app.config.prefix = '/api'
        async def stream(): yield png
        self.request.stream = stream
        with tempfile.TemporaryDirectory() as directory:
            self.scope['upload_directory'] = lambda: Path(directory)
            result = await self.scope['upload_gallery_image'](self.request, SimpleNamespace(), 'upload', 'Bearer test')
            digest = hashlib.sha256(png).hexdigest()
            self.assertEqual(result['url'], '/api/client/gallery/assets/' + digest)
            self.assertEqual((Path(directory) / digest).read_bytes(), png)
            asset = await self.scope['get_gallery_asset'](self.request, digest)
            self.assertEqual(asset.content, png)
            self.assertEqual(asset.media_type, 'image/png')
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])
        async def external_stream(): yield json.dumps({'url': 'https://example.com/i.png'}).encode()
        self.request.stream = external_stream
        result = await self.scope['upload_gallery_image'](self.request, SimpleNamespace(), 'external', 'Bearer test')
        self.assertEqual(result['url'], 'https://example.com/i.png')
        self.scope['fetch_image'].assert_awaited_once_with('https://example.com/i.png', max_bytes=MAX_BYTES)

    async def test_save_preserves_concurrent_global_config_and_omits_client_counts(self):
        tree = ast.parse((SRC / 'external_plugins/client-config.py').read_text())
        node = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == 'patch_client_global_config_gallery')
        self.scope.update(normalize_gallery=normalize_gallery, validate_new_images=AsyncMock())
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'gallery save', 'exec'), self.scope)
        self.request.app.config.prefix = '/api'
        self.request.app.redis = SimpleNamespace(set=lambda *args: None, expire=lambda *args: None)
        self.db.extend_conn = AsyncMock()
        self.db.fetchall.return_value = [(json.dumps({'name': 'old', 'gallery': []}),)]
        self.db.fetchone.return_value = (json.dumps({'name': 'concurrent update', 'gallery': []}),)
        self.request.json.return_value = {'gallery': [{'url': 'https://example.com/i.png', 'description': '',
                                                       'pinned': True, 'visible': False, 'favorites': 999}]}
        response = SimpleNamespace(headers={})
        result = await self.scope['patch_client_global_config_gallery'](self.request, response, 'Bearer test')
        self.assertEqual(result.status_code, 204)
        update = next(call for call in self.db.execute.call_args_list if call.args[1].startswith('UPDATE settings'))
        stored = json.loads(update.args[2][0])
        self.assertEqual(stored['name'], 'concurrent update')
        self.assertTrue(stored['gallery'][0]['visible'])
        self.assertNotIn('favorites', stored['gallery'][0])


if __name__ == '__main__': unittest.main()
