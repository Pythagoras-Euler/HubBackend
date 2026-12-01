"""Durable TruckersHub notifications, independent of historical reward handling."""

import asyncio
import hashlib
import json
import time
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tracker_notification_start (
        provider VARCHAR(32) PRIMARY KEY, enabled_at BIGINT NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS truckershub_notification (
        logid INT PRIMARY KEY, payload MEDIUMTEXT NOT NULL, created_at BIGINT NOT NULL,
        next_attempt BIGINT NOT NULL, attempts INT NOT NULL DEFAULT 0,
        sent_at BIGINT NULL, message_id VARCHAR(32) NULL, last_error VARCHAR(64) NOT NULL DEFAULT '',
        KEY notification_pending(sent_at,next_attempt)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS truckershub_webhook_attempt (
        receipt_id BIGINT PRIMARY KEY, attempts INT NOT NULL DEFAULT 0,
        next_attempt BIGINT NOT NULL DEFAULT 0, last_error VARCHAR(64) NOT NULL DEFAULT ''
    ) ENGINE=InnoDB""",
)


async def prepare(app):
    rid = "truckershub-notification-schema"
    await app.db.new_conn(rid, db_name=app.config.db_name)
    try:
        for sql in SCHEMA:
            await app.db.execute(rid, sql)
        # Never reset the activation boundary on restart or replay old inbox rows.
        await app.db.execute(
            rid,
            "INSERT IGNORE INTO tracker_notification_start VALUES ('truckershub',%s)",
            (int(time.time()),),
        )
        await app.db.commit(rid)
    finally:
        await app.db.close_conn(rid)


def recent_completion(completed_at, enabled_at, now):
    return enabled_at <= completed_at <= now + 300 and now - completed_at <= 86400


def build_payload(config, public_id, username, data, distance, revenue, translate):
    def text(value):
        return str(value if value is not None and value != "" else "—")[:1024]

    def named(key):
        return text((data.get(key) or {}).get("name"))

    imperial = config.distance_unit == "imperial"
    fuel = data.get("fuel_used")
    fuel_text = (
        "—"
        if fuel is None
        else f"{fuel * 0.26417205 if imperial else fuel:,.1f} {'gal' if imperial else 'L'}"
    )
    dist = distance * 0.621371 if imperial else distance
    truck = data.get("truck") or {}
    truck_name = " ".join(
        str(x) for x in [(truck.get("brand") or {}).get("name"), truck.get("name")] if x
    )
    cargo = data.get("cargo") or {}
    cargo_text = named("cargo")
    if cargo.get("mass") is not None:
        cargo_text += f" ({cargo['mass'] / 1000:,.1f} t)"
    currency = (
        "€" if (data.get("game") or {}).get("short_name", "").startswith("e") else "$"
    )
    values = [
        ("driver", username),
        ("truck", truck_name or "—"),
        ("cargo", cargo_text),
        ("from", f"{named('source_company')}, {named('source_city')}"),
        ("to", f"{named('destination_company')}, {named('destination_city')}"),
        ("distance", f"{dist:,.1f} {'mi' if imperial else 'km'}"),
        ("fuel", fuel_text),
        ("net_profit", f"{currency}{revenue:,.0f}"),
    ]
    return {
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": f"{translate('delivery')} #{public_id}"[:256],
                "url": config.frontend_urls.delivery.replace(
                    "{logid}", "public/" + public_id
                ),
                "color": int(config.hex_color, 16),
                "fields": [
                    {"name": translate(key), "value": text(value), "inline": True}
                    for key, value in values
                ],
                "footer": {"text": "TruckersHub"},
                "timestamp": data["stop_time"],
            }
        ],
    }


async def enqueue(request, logid, public_id, username, data, distance, revenue):
    """Called inside the delivery INSERT transaction; no separate commit here."""
    from truckershub_routes import timestamp
    import multilang as ml

    app, rid = request.app, request.state.dhrid
    await app.db.execute(
        rid,
        "SELECT enabled_at FROM tracker_notification_start WHERE provider='truckershub'",
    )
    start = await app.db.fetchone(rid)
    completed = timestamp(data.get("stop_time"))
    now = int(time.time())
    if (
        not start
        or completed is None
        or not recent_completion(completed, start[0], now)
    ):
        return
    payload = build_payload(
        app.config,
        public_id,
        username,
        data,
        distance,
        revenue,
        lambda key: ml.ctr(request, key),
    )
    await app.db.execute(
        rid,
        """INSERT IGNORE INTO truckershub_notification
        (logid,payload,created_at,next_attempt) VALUES (%s,%s,%s,%s)""",
        (logid, json.dumps(payload, ensure_ascii=False), now, now),
    )


def destination(config):
    hook = config.hook_delivery_log
    if hook.channel_id:
        if not str(hook.channel_id).isascii() or not str(hook.channel_id).isdigit():
            raise ValueError("Invalid notification channel")
        if not config.discord_bot_token:
            raise ValueError("Missing Discord bot token")
        return (
            "https://discord.com/api/v10/channels/"
            + str(hook.channel_id)
            + "/messages",
            {"Authorization": "Bot " + config.discord_bot_token},
            True,
        )
    if hook.webhook_url:
        url = urlparse(hook.webhook_url)
        if (
            url.scheme != "https"
            or url.hostname not in ("discord.com", "discordapp.com")
            or not url.path.startswith("/api/webhooks/")
            or url.username
            or url.password
        ):
            raise ValueError("Invalid Discord webhook")
        query = dict(parse_qsl(url.query))
        query["wait"] = "true"
        return urlunparse(url._replace(query=urlencode(query))), {}, False
    raise ValueError("Notification target is not configured")


def nonce(database, logid):
    return str(
        int(
            hashlib.sha256(f"{database}:truckershub:{logid}".encode()).hexdigest()[:19],
            16,
        )
    )


async def send(config, logid, payload):
    import aiohttp

    url, headers, channel = destination(config)
    body = dict(payload)
    if channel:
        body.update(nonce=nonce(config.db_name, logid), enforce_nonce=True)
    headers = {**headers, "User-Agent": "DriversHub/TruckersHubNotifications"}
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=15)
    ) as session:
        async with session.post(
            url, json=body, headers=headers, allow_redirects=False
        ) as response:
            if response.status == 429:
                result = await response.json()
                return (
                    None,
                    max(1, min(float(result.get("retry_after", 60)), 86400)),
                    "Discord HTTP 429",
                )
            if response.status // 100 != 2:
                # No URL, headers, token or upstream response body in persisted errors.
                return None, 300, f"Discord HTTP {response.status}"
            result = await response.json()
            if not isinstance(result, dict) or not result.get("id"):
                raise ValueError("Missing Discord message receipt")
            return str(result["id"]), 0, ""


async def drain(app, rid):
    target = hashlib.sha256(
        json.dumps(
            [
                str(app.config.hook_delivery_log.channel_id),
                app.config.hook_delivery_log.webhook_url,
                app.config.discord_bot_token,
            ],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    cooldown = json.loads(app.redis.get("truckershub-notification-cooldown") or "{}")
    if cooldown.get("target") == target and cooldown.get("until", 0) > time.time():
        return
    lock = app.redis.lock("truckershub-notification-send", timeout=60, blocking=False)
    if not lock.acquire(blocking=False):
        return
    try:
        await app.db.execute(
            rid,
            """SELECT logid,payload,attempts FROM truckershub_notification
            WHERE sent_at IS NULL AND next_attempt<=%s ORDER BY next_attempt,logid LIMIT 10""",
            (int(time.time()),),
        )
        rows = await app.db.fetchall(rid)
        await app.db.commit(rid)
        for logid, raw, attempts in rows:
            if not lock.owned():
                break
            # Each HTTP request has a 15s total timeout. Keep enough lease for its receipt.
            lock.extend(60, replace_ttl=True)
            await app.db.execute(rid, "SELECT logid FROM dlog WHERE logid=%s", (logid,))
            if not await app.db.fetchone(rid):
                await app.db.execute(
                    rid, "DELETE FROM truckershub_notification WHERE logid=%s", (logid,)
                )
                await app.db.commit(rid)
                continue
            try:
                await app.db.extend_conn(rid, 20)
                message, delay, error = await send(app.config, logid, json.loads(raw))
            except Exception as exc:
                message, delay, error = (
                    None,
                    min(30 * 2 ** min(attempts, 5), 900),
                    type(exc).__name__,
                )
            now = int(time.time())
            if message:
                await app.db.execute(
                    rid,
                    """UPDATE truckershub_notification SET sent_at=%s,
                    message_id=%s,attempts=attempts+1,last_error='' WHERE logid=%s AND sent_at IS NULL""",
                    (now, message, logid),
                )
            else:
                await app.db.execute(
                    rid,
                    """UPDATE truckershub_notification SET next_attempt=%s,
                    attempts=attempts+1,last_error=%s WHERE logid=%s AND sent_at IS NULL""",
                    (now + int(delay) + 1, error[:64], logid),
                )
            await app.db.commit(rid)
            app.redis.hset(
                "truckershub-notification-status",
                mapping={
                    "last_attempt_at": now,
                    "status": "sent" if message else "retrying",
                    "last_error": error[:64],
                    "next_attempt_at": 0 if message else now + int(delay) + 1,
                },
            )
            # Do not hammer one invalid target for every pending job in the same pass.
            if not message:
                app.redis.set(
                    "truckershub-notification-cooldown",
                    json.dumps({"target": target, "until": now + delay + 1}),
                    ex=max(1, int(delay) + 1),
                )
                break
    finally:
        if lock.owned():
            lock.release()


async def notification_loop(app):
    from functions.general import genrid
    from logger import logger

    while True:
        rid = genrid()
        try:
            await app.db.new_conn(rid, db_name=app.config.db_name)
            await drain(app, rid)
        except Exception as exc:
            logger.warning("TruckersHub notification worker: %s", type(exc).__name__)
        finally:
            await app.db.close_conn(rid)
        await asyncio.sleep(5)
