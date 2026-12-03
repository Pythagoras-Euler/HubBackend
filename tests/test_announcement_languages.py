import ast
import copy
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, timezone

# Endpoint unit tests isolate framework transport and external services.
Request = object
def Header(value):
    return value
class Response:
    def __init__(self, status_code=200):
        self.status_code = status_code


SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
from announcement_languages import (validate_versions, normalize_language, localize,
                                   matching_forwards, load_metadata, save_metadata,
                                   validate_text, validate_integer, AnnouncementValidationError,
                                   CONTENT_LIMIT)


class LanguageTests(unittest.TestCase):
    def test_regional_account_language(self):
        self.assertEqual(normalize_language('zh-CN'), 'zh')
        self.assertEqual(normalize_language('en-US'), 'en')

    def test_localization_and_missing_translation(self):
        item = {'title': '原文', 'content': '正文'}
        meta = {'language': 'zh', 'translations': {'en': {'title': 'Title', 'content': 'Body'}}}
        result = localize(item.copy(), meta, 'en-US', 'zh')
        self.assertEqual(result['title'], 'Title')
        self.assertEqual(result['original'], item)
        result = localize(item.copy(), {'language': 'zh'}, 'en', 'zh')
        self.assertEqual(result['title'], '原文')
        self.assertEqual(result['display_language'], 'zh')

    def test_legacy_language_is_not_guessed(self):
        result = localize({'title': 'Old', 'content': 'Body'}, None, 'zh', 'en')
        self.assertIsNone(result['language'])
        self.assertEqual(result['translations'], {})

    def test_language_and_translation_validation(self):
        for data in ({'language': 'fr'}, {'translations': []}, {'translations': {'fr': {}}},
                     {'translations': {'zh': {'title': 'x', 'content': 'y'}}},
                     {'translations': {'en': {'title': '', 'content': 'y'}}},
                     {'translations': {'en': {'title': 'x', 'content': 'y' * (CONTENT_LIMIT + 1)}}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_versions(data, 'zh')

    def test_partial_updates_preserve_translation(self):
        existing = {'en': {'title': 'Title', 'content': 'Body'}}
        self.assertEqual(validate_versions({}, 'zh', existing), ('zh', existing))

    def test_channels_receive_only_exact_language_once(self):
        rules = [{'channel_id': '1', 'language': 'zh'}, {'channel_id': '2', 'language': 'en'},
                 {'channel_id': '1', 'language': 'zh'}, {'channel_id': '3', 'language': 'en', 'is_private': True}]
        versions = {'zh': {'title': '中文'}, 'en': {'title': 'English'}}
        result = list(matching_forwards(rules, versions, False, 'zh'))
        self.assertEqual([(r['channel_id'], lang, v['title']) for r, lang, v in result], [('1', 'zh', '中文'), ('2', 'en', 'English')])
        self.assertEqual(len(list(matching_forwards(rules, {'en': versions['en']}, False, 'zh'))), 1)

    def test_legacy_route_uses_site_language_without_fallback(self):
        self.assertEqual(list(matching_forwards([{'channel_id': '1'}], {'en': {}}, False, 'zh')), [])


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    def setup_endpoint(self, name, payload=None, metadata=None, permitted=True):
        self.db = SimpleNamespace(new_conn=AsyncMock(), execute=AsyncMock(), fetchall=AsyncMock(),
                                  fetchone=AsyncMock(return_value=(12,)), commit=AsyncMock())
        self.au = {'error': False, 'uid': 1, 'userid': 1, 'language': 'zh', 'roles': [], 'discordid': '1', 'name': 'A', 'avatar': ''}
        self.meta = AsyncMock(return_value=metadata or {})
        self.save = AsyncMock()
        self.publish = AsyncMock()
        self.ns = dict(Request=Request, Response=Response, Header=Header, time=time,
            ratelimit=AsyncMock(return_value=(False, {})), auth=AsyncMock(return_value=self.au),
            checkPerm=lambda *a: permitted, ml=SimpleNamespace(tr=lambda *a, **kw: a[1], ctr=lambda *a, **kw: a[1]),
            normalize_language=normalize_language, validate_versions=validate_versions,
            validate_text=validate_text, validate_integer=validate_integer,
            AnnouncementValidationError=AnnouncementValidationError,
            load_metadata=self.meta, save_metadata=self.save, publish_versions=self.publish,
            decompress=lambda v:v, compress=lambda v:v, convertQuotation=lambda v:v,
            AuditLog=AsyncMock())
        tree = ast.parse((SRC / 'plugins/announcement.py').read_text(encoding='utf-8'))
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name], type_ignores=[]), 'endpoint', 'exec'), self.ns)
        self.req = SimpleNamespace(app=SimpleNamespace(db=self.db, config=SimpleNamespace(db_name='test', language='en', announcement_types=[{'id': 0, 'name': 'News', 'staff_role_ids': []}])), state=SimpleNamespace(dhrid='r'), json=AsyncMock(return_value=payload or {}))
        return self.ns[name]

    async def test_create_uses_account_language_and_forwards_both_versions(self):
        fn = self.setup_endpoint('post_announcement', {'title': '原文', 'content': '正文', 'type': 0, 'translations': {'en': {'title': 'Title', 'content': 'Body'}}})
        result = await fn(self.req, Response(), authorization='test')
        self.assertEqual(result, {'announcementid': 12})
        self.assertEqual(self.save.await_args.args[3], 'zh')
        self.assertEqual(set(self.publish.await_args.args[3]), {'zh', 'en'})

    async def test_legacy_add_translation_only_forwards_new_language(self):
        fn = self.setup_endpoint('patch_announcement', {'language': 'zh', 'translations': {'en': {'title': 'Title', 'content': 'Body'}}})
        self.db.fetchall.return_value = [('Old', 'Body', 0, 0, 0, 0)]
        await fn(self.req, Response(), 12, authorization='test')
        self.assertEqual(set(self.publish.await_args.args[3]), {'en'})

    async def test_edit_translation_does_not_rebroadcast(self):
        fn = self.setup_endpoint('patch_announcement', {'translations': {'en': {'title': 'New', 'content': 'New body'}}}, {12: {'language': 'zh', 'translations': {'en': {'title': 'Old', 'content': 'Body'}}}})
        self.db.fetchall.return_value = [('原文', '正文', 0, 0, 0, 0)]
        await fn(self.req, Response(), 12, authorization='test')
        self.publish.assert_not_awaited()
        self.assertEqual(self.save.await_args.args[4]['en']['title'], 'New')

    async def test_unauthorized_translation_does_not_write(self):
        fn = self.setup_endpoint('patch_announcement', {'translations': {'en': {'title': 'X', 'content': 'Y'}}}, permitted=False)
        self.db.fetchall.return_value = [('Old', 'Body', 0, 0, 0, 0)]
        response = Response()
        await fn(self.req, response, 12, authorization='test')
        self.assertEqual(response.status_code, 403)
        self.save.assert_not_awaited()
        self.publish.assert_not_awaited()

    async def test_invalid_translation_rejected_before_write(self):
        fn = self.setup_endpoint('post_announcement', {'title': 'A', 'content': 'B', 'type': 0, 'translations': {'en': {'title': 'x', 'content': ''}}})
        response = Response()
        await fn(self.req, response, authorization='test')
        self.assertEqual(response.status_code, 400)
        self.save.assert_not_awaited()
        self.db.commit.assert_not_awaited()

    async def test_original_language_cannot_overwrite_translation(self):
        fn = self.setup_endpoint('patch_announcement', {'language': 'en'}, {12: {'language': 'zh', 'translations': {'en': {'title': 'English', 'content': 'Body'}}}})
        self.db.fetchall.return_value = [('原文', '正文', 0, 0, 0, 0)]
        response = Response()
        await fn(self.req, response, 12, authorization='test')
        self.assertEqual(response.status_code, 400)
        self.save.assert_not_awaited()

    async def test_anonymous_cannot_read_private_translations(self):
        fn = self.setup_endpoint('get_announcement')
        self.db.fetchall.return_value = [('Private', 'Body', 0, 0, 1, 12, 1, 0, 0)]
        response = Response()
        await fn(self.req, response, 12, authorization=None)
        self.assertEqual(response.status_code, 404)
        self.meta.assert_not_awaited()


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_matching_users_receive_only_their_language(self):
        db = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), fetchall=AsyncMock(side_effect=[
            [(1,), (2,), (3,)],
            [(1, 'new_announcement,discord,drivershub'), (2, 'new_announcement,discord,drivershub'), (3, 'new_announcement,discord,drivershub')],
            [(1, 'dc1'), (2, 'dc2'), (3, 'dc3')],
            [(1, 'zh'), (2, 'en'), (3, 'en-US')],
        ]))
        send = AsyncMock()
        ns = dict(copy=copy, time=time, datetime=datetime, timezone=timezone,
            NOTIFICATION_SETTINGS={'new_announcement': False}, convertQuotation=lambda v:v,
            ml=SimpleNamespace(hspl=lambda request, value, **kw: value), SendDiscordNotification=send)
        tree = ast.parse((SRC/'functions/notification.py').read_text(encoding='utf8'))
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'notification_to_everyone'], type_ignores=[]), 'notification', 'exec'), ns)
        req = SimpleNamespace(state=SimpleNamespace(dhrid='r'), app=SimpleNamespace(db=db, config=SimpleNamespace(language='zh', name='Hub', logo_url='', hex_color='ff0000')))
        await ns['notification_to_everyone'](req, 'new_announcement', 'English title', target_language='en',
            discord_embed={'title': 'English title', 'description': 'English body', 'footer': {'text': 'Author', 'icon_url': ''}})
        self.assertEqual([call.args[1] for call in send.await_args_list], [2, 3])
        writes = [call.args[1] for call in db.execute.await_args_list if 'INSERT INTO user_notification' in call.args[1]]
        self.assertEqual(len(writes), 2)
        self.assertTrue(all('English title' in sql for sql in writes))


if __name__ == '__main__':
    unittest.main()
