"""Additive event-slot schema shared by fresh installs and existing instances."""

STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS event_slot_state (eventid INT PRIMARY KEY, state_json LONGTEXT NOT NULL) ENGINE=InnoDB",
    "CREATE TABLE IF NOT EXISTS event_slot_audit (id BIGINT AUTO_INCREMENT PRIMARY KEY, eventid INT NOT NULL, actor VARCHAR(40) NOT NULL, action VARCHAR(20) NOT NULL, details TEXT NOT NULL, created BIGINT NOT NULL, INDEX(eventid)) ENGINE=InnoDB",
)


def prepare(cursor):
    for statement in STATEMENTS:
        cursor.execute(statement)


async def prepare_startup(app):
    rid = "event-slot-schema-startup"
    await app.db.new_conn(rid, db_name=app.config.db_name)
    try:
        for statement in STATEMENTS:
            await app.db.execute(rid, statement)
        await app.db.commit(rid)
    finally:
        await app.db.close_conn(rid)
