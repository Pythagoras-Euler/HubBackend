# Bilingual announcements

Announcements support `zh` and `en`. Each announcement retains one original title,
body, author, visibility, type, pin and order; translations share these properties.
Translation is manually authored, not machine generated.

## API

POST/PATCH `/announcements` (PATCH uses `/announcements/{id}`) accepts:

```json
{
  "title": "中文标题",
  "content": "中文正文",
  "type": 0,
  "language": "zh",
  "translations": {
    "en": {"title": "English title", "content": "English body"}
  }
}
```

Language defaults to the author's account language, normalized to zh/en. Unsupported
account languages use en. Explicit unsupported publishing languages are rejected.
Each title/body is required and limited to 200/2000 characters respectively.
PATCH merges supplied translations; omission preserves existing translations.
An assigned original language cannot be changed into another language, preventing
an existing translation from being overwritten. Unlabelled historical articles can
be assigned a language during editing without guessing from their content.

List/detail responses add `language`, `translations`, `original`,
`available_languages`, and `display_language`. Top-level title/content use the
reader's account language (request language for guests), falling back to the
original. The editor must use `original` when editing an existing article, rather
than sending a localized display title/body as the original.

Existing announcement management and announcement-type permissions protect writes.
Private detail responses require membership, matching list visibility.

## Discord routing

Each `announcement_forwarding` rule can set `language` to zh or en. Configure the
Chinese channel with zh and the English channel with en. A legacy rule without
this setting inherits the normalized site language; it never means all languages.
No matching version means no message, rather than a fallback in the wrong language.
Existing privacy filters still apply. Duplicate destination/language rules enqueue
only once per publication. `{content}` and `{description}` both resolve to the
selected body; `{language}` resolves to the selected language.

Creating an announcement queues its available versions to matching routes.
Adding a previously absent translation queues only that language. Editing an
existing version, pin/order changes, and tagging a historical original do not
rebroadcast or edit old Discord messages. The existing in-memory Discord queue
still provides delivery; this is not a durable delivery receipt/outbox.
Personal Discord and Hub notification recipients are filtered by account language.

## Storage and rollout

The new `announcement_language` table stores one metadata row per announcement.
It is created idempotently by backend startup and database initialization. Existing
announcement rows are not rewritten, and no text-based language inference occurs.
The database account requires CREATE TABLE on startup. Editing locks the original
row and metadata so simultaneous first-translation edits do not both enqueue it.

Deploy backend before frontend. Back up the database and runtime configuration.
In the configuration UI, choose a language for each announcement forwarding rule
under Discord other notifications; existing rules inherit the site language until
explicitly set. Verify Bot credentials independently; this feature does not change
tokens or repair invalid credentials. Keep the server environment Token in sync
with runtime configuration when deploying.

Rollback can restore the old backend/frontend while leaving the metadata table in
place. Original content remains compatible; old software will not display translations.

## Verification

Run `python -m unittest discover -s tests -p test_announcement_languages.py` and
the frontend `npx vitest run src/routes/announcement.test.jsx`, then `npx vite build`.
Tests isolate endpoint dependencies and external messaging; they do not publish
real announcements or contact Discord.
