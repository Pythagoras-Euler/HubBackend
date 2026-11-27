"""Gallery validation, stable identities and bounded raster uploads."""
import hashlib
import json
import os
import re
from io import BytesIO
from pathlib import Path
from PIL import Image
from avatar_images import checked_url

MAX_BYTES = 30 * 1024 * 1024
FAVORITES_SCHEMA = '''CREATE TABLE IF NOT EXISTS gallery_favorite (
    image_id CHAR(64) NOT NULL, uid INT NOT NULL,
    PRIMARY KEY(image_id, uid))'''


def image_id(url):
    return hashlib.sha256(url.encode()).hexdigest()


def upload_directory():
    return Path(os.environ.get('HUB_GALLERY_DIRECTORY', '/app/runtime/gallery'))


def validate_image(data):
    if not data or len(data) > MAX_BYTES:
        raise ValueError('Image must be at most 30 MiB')
    try:
        with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP', 'GIF']) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError('Image exceeds 40 megapixels')
            image.verify()
            return {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp', 'GIF': 'image/gif'}[image.format]
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError('Use a valid JPEG, PNG, WebP or GIF image') from exc


def normalize_gallery(items, prefix):
    if not isinstance(items, list) or len(items) > 200 or len(json.dumps(items)) > 100000:
        raise ValueError('Too many images or gallery metadata too large')
    result, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid gallery image')
        url = item.get('url')
        if not isinstance(url, str):
            raise ValueError('Invalid image URL')
        if not re.fullmatch(re.escape(prefix.rstrip('/') + '/client/gallery/assets/') + r'[a-f0-9]{64}', url):
            checked_url(url)
        identity = image_id(url)
        if identity in seen:
            raise ValueError('Duplicate image URL')
        seen.add(identity)
        description = item.get('description', item.get('title', ''))
        if not isinstance(description, str) or len(description) > 2000:
            raise ValueError('Description must be at most 2000 characters')
        for key in ('visible', 'pinned'):
            if key in item and not isinstance(item[key], bool):
                raise ValueError('Invalid display selection')
        spans = [item.get(key, 1) for key in ('cols', 'rows')]
        if any(type(span) is not int or not 1 <= span <= 4 for span in spans):
            raise ValueError('Rows and columns must be between 1 and 4')
        pinned = item.get('pinned', False)
        result.append(dict(id=identity, url=url, description=description,
                           visible=item.get('visible', True) or pinned, pinned=pinned,
                           cols=spans[0], rows=spans[1]))
    return result
