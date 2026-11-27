import asyncio
import hashlib
import json
import re
import uuid
import aiohttp
from fastapi import Header, Request, Response
from avatar_images import fetch_image
from gallery import MAX_BYTES, image_id, normalize_gallery, upload_directory, validate_image
from functions import auth, ratelimit

_decode_slots = asyncio.Semaphore(2)


async def read_gallery(app, rid):
    await app.db.execute(rid, "SELECT sval FROM settings WHERE skey='client-config/meta'")
    row = await app.db.fetchone(rid)
    return json.loads(row[0]).get('gallery', []) if row else []


async def validate_new_images(items, previous, prefix):
    existing = {item['url'] for item in previous}
    internal_prefix = prefix.rstrip('/') + '/client/gallery/assets/'
    for item in items:
        if item['url'] in existing:
            continue
        if item['url'].startswith(internal_prefix):
            if not (upload_directory() / item['url'].removeprefix(internal_prefix)).is_file():
                raise ValueError('Uploaded image not found')
        else:
            content = await fetch_image(item['url'], max_bytes=MAX_BYTES)
            async with _decode_slots:
                await asyncio.to_thread(validate_image, content)


async def get_gallery(request: Request, response: Response, authorization: str = Header(None)):
    app, rid = request.app, request.state.dhrid
    await app.db.new_conn(rid, db_name=app.config.db_name)
    uid, manage = None, False
    if authorization:
        user = await auth(authorization, request, check_member=False)
        if user['error']:
            response.status_code = user.pop('code'); return user
        uid = user['uid']
        permission = await auth(authorization, request, required_permission=['manage_gallery'])
        manage = not permission['error']
    items = await read_gallery(app, rid)
    await app.db.execute(rid, 'SELECT image_id, COUNT(*), MAX(uid=%s) FROM gallery_favorite GROUP BY image_id', (uid if uid is not None else -1,))
    counts = {row[0]: (int(row[1]), bool(row[2])) for row in await app.db.fetchall(rid)}
    result = []
    for item in items:
        if not manage and not item.get('visible', True) and not item.get('pinned', False):
            continue
        identity = image_id(item['url'])
        count, favorite = counts.get(identity, (0, False))
        result.append({**item, 'id': identity, 'description': item.get('description', item.get('title', '')),
                       'favorites': count, 'favorited': favorite})
    return {'images': result, 'max_bytes': MAX_BYTES}


async def upload_gallery_image(request: Request, response: Response, source: str = 'upload', authorization: str = Header(None)):
    app, rid = request.app, request.state.dhrid
    user = await auth(authorization, request, required_permission=['manage_gallery'])
    if user['error']:
        response.status_code = user.pop('code'); return user
    limited = await ratelimit(request, 'POST /client/gallery/images', 60, 10)
    if limited[0]: return limited[1]
    if source not in ('upload', 'external'):
        response.status_code = 422; return {'error': 'Invalid image source'}
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > (MAX_BYTES if source == 'upload' else 4096):
            response.status_code = 413; return {'error': 'Image must be at most 30 MiB'}
    try:
        url = None
        if source == 'external':
            url = json.loads(content).get('url')
            content = await fetch_image(url, max_bytes=MAX_BYTES)
        async with _decode_slots:
            await asyncio.to_thread(validate_image, bytes(content))
        # Keep external hosting; internally uploaded files live in the persistent runtime volume.
        if source == 'upload':
            digest = hashlib.sha256(content).hexdigest()
            directory = upload_directory()
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / digest
            temporary = directory / (digest + '.' + uuid.uuid4().hex + '.tmp')
            try:
                await asyncio.to_thread(temporary.write_bytes, content)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
            url = app.config.prefix.rstrip('/') + '/client/gallery/assets/' + digest
        return {'url': url, 'id': image_id(url)}
    except (ValueError, AttributeError, TypeError) as exc:
        response.status_code = 422; return {'error': str(exc)}
    except (asyncio.TimeoutError, OSError, aiohttp.ClientError):
        response.status_code = 503; return {'error': 'Image source unavailable'}


async def get_gallery_asset(request: Request, digest: str):
    if not re.fullmatch(r'[a-f0-9]{64}', digest): return Response(status_code=404)
    path = upload_directory() / digest
    if not path.is_file(): return Response(status_code=404)
    data = await asyncio.to_thread(path.read_bytes)
    media = await asyncio.to_thread(validate_image, data)
    return Response(content=data, media_type=media, headers={
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'public, max-age=31536000, immutable',
        'Content-Security-Policy': "default-src 'none'; sandbox"})


async def favorite_gallery_image(request: Request, response: Response, identity: str, authorization: str = Header(None)):
    app, rid = request.app, request.state.dhrid
    user = await auth(authorization, request, check_member=False)
    if user['error']:
        response.status_code = user.pop('code'); return user
    limited = await ratelimit(request, 'PUT /client/gallery/favorite', 60, 60)
    if limited[0]: return limited[1]
    if not re.fullmatch(r'[a-f0-9]{64}', identity):
        response.status_code = 404; return {'error': 'Image not found'}
    data = await request.json()
    if not isinstance(data, dict) or type(data.get('favorite')) is not bool:
        response.status_code = 422; return {'error': 'favorite must be a boolean'}
    await app.db.new_conn(rid, db_name=app.config.db_name)
    items = await read_gallery(app, rid)
    item = next((item for item in items if image_id(item['url']) == identity), None)
    if not item:
        response.status_code = 404; return {'error': 'Image not found'}
    if not item.get('visible', True) and not item.get('pinned', False):
        permission = await auth(authorization, request, required_permission=['manage_gallery'])
        if permission['error']:
            response.status_code = 404; return {'error': 'Image not found'}
    if data['favorite']:
        await app.db.execute(rid, 'INSERT IGNORE INTO gallery_favorite(image_id,uid) VALUES (%s,%s)', (identity, user['uid']))
    else:
        await app.db.execute(rid, 'DELETE FROM gallery_favorite WHERE image_id=%s AND uid=%s', (identity, user['uid']))
    await app.db.commit(rid)
    await app.db.execute(rid, 'SELECT COUNT(*) FROM gallery_favorite WHERE image_id=%s', (identity,))
    row = await app.db.fetchone(rid)
    return {'favorites': int(row[0]), 'favorited': data['favorite']}
