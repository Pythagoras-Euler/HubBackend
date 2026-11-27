"""Bilingual announcement metadata; original rows remain backwards compatible."""
import json

SCHEMA = """CREATE TABLE IF NOT EXISTS announcement_language (
    announcementid INT PRIMARY KEY, language VARCHAR(2) NOT NULL,
    translations MEDIUMTEXT NOT NULL)"""
LANGUAGES = ("zh", "en")
TITLE_LIMIT = 200
CONTENT_LIMIT = 10000


class AnnouncementValidationError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.details = {"error": message, "error_code": code, **details}


def validate_text(title, content, language=None):
    for field, value, limit in (("title", title, TITLE_LIMIT), ("content", content, CONTENT_LIMIT)):
        if not isinstance(value, str) or not value.strip():
            raise AnnouncementValidationError(f"announcement_{field}_required", f"Announcement {field} is required", field=field, language=language)
        if len(value) > limit:
            raise AnnouncementValidationError(f"announcement_{field}_too_long", f"Announcement {field} exceeds {limit} characters", field=field, language=language, limit=limit)


def validate_integer(value, field):
    if isinstance(value, bool) or not str(value).removeprefix('-').isdigit() or abs(int(value)) > 2147483647:
        raise AnnouncementValidationError(f"announcement_{field}_invalid", f"Announcement {field} must be an integer between -2147483647 and 2147483647")
    return int(value)


def normalize_language(value):
    return "zh" if str(value or "").lower().replace("_", "-").split("-")[0] == "zh" else "en"


def validate_versions(data, default_language, existing=None):
    language = data.get("language", default_language)
    if language not in LANGUAGES:
        raise AnnouncementValidationError("announcement_language_invalid", "Announcement language must be zh or en")
    translations = dict(existing or {})
    incoming = data.get("translations", {})
    if not isinstance(incoming, dict) or any(k not in LANGUAGES for k in incoming):
        raise AnnouncementValidationError("announcement_translations_invalid", "Translations must be keyed by zh or en")
    for lang, version in incoming.items():
        if lang == language or not isinstance(version, dict):
            raise AnnouncementValidationError("announcement_translations_invalid", "Translation must use a different language", language=lang)
        title, content = version.get("title"), version.get("content")
        validate_text(title, content, lang)
        translations[lang] = {"title": title, "content": content}
    translations.pop(language, None)
    return language, translations


async def load_metadata(db, rid, ids, for_update=False):
    if not ids:
        return {}
    marks = ",".join("%s" for _ in ids)
    lock = " FOR UPDATE" if for_update else ""
    await db.execute(rid, f"SELECT announcementid, language, translations FROM announcement_language WHERE announcementid IN ({marks}){lock}", tuple(ids))
    return {row[0]: {"language": row[1], "translations": json.loads(row[2])} for row in await db.fetchall(rid)}


async def save_metadata(db, rid, aid, language, translations):
    await db.execute(rid, "INSERT INTO announcement_language (announcementid,language,translations) VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE language=VALUES(language),translations=VALUES(translations)",
                     (aid, language, json.dumps(translations, ensure_ascii=False)))


def localize(item, metadata, preferred, default):
    language = metadata.get("language") if metadata else None
    translations = metadata.get("translations", {}) if metadata else {}
    original = {"title": item["title"], "content": item["content"]}
    selected = normalize_language(preferred or default)
    item.update(language=language, translations=translations, original=original,
                available_languages=([language] if language else []) + list(translations))
    if selected in translations:
        item.update(translations[selected])
        item["display_language"] = selected
    else:
        item["display_language"] = language
    return item


def matching_forwards(rules, versions, is_private, default_language):
    """An unconfigured legacy route inherits the site's language, never all languages."""
    seen = set()
    for rule in rules:
        language = rule.get("language") or normalize_language(default_language)
        if language not in versions:
            continue
        privacy = rule.get("is_private")
        if privacy is not None and int(privacy) != int(is_private):
            continue
        destination = rule.get("channel_id") or rule.get("webhook_url")
        key = (destination, language)
        if not destination or key in seen:
            continue
        seen.add(key)
        yield rule, language, versions[language]
