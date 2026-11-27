"""Publish the configured TMP VTC roster count, independently of site accounts."""
import asyncio
import json
import time

from fleet_population import identity, population
from functions.arequests import arequests
from functions.general import genrid
from logger import logger


def roster_row(row):
    result = {}
    tmp = identity(row.get('user_id'))
    steam = identity(row.get('steam_id') or row.get('steamID') or row.get('steamID64'))
    if tmp:
        result['tmp'] = tmp
    if steam and len(steam) == 17:
        result['steam'] = steam
    if not result:
        raise ValueError('TMP member has no stable identity')
    return result


async def tmp_roster(app, rid, company):
    response = await arequests.get(app, f'https://api.truckersmp.com/v2/vtc/{company}/members', dhrid=rid, timeout=20)
    if response.status_code != 200:
        raise RuntimeError('TMP roster unavailable')
    raw = response.json()
    if raw.get('error') or not isinstance(raw.get('response'), dict):
        raise ValueError('Invalid TMP response')
    rows = raw['response'].get('members')
    if not isinstance(rows, list):
        raise ValueError('Invalid TMP roster')
    if 'members_count' in raw['response'] and raw['response']['members_count'] != len(rows):
        raise ValueError('Incomplete TMP roster')
    return [roster_row(row) for row in rows]


async def refresh(app, rid):
    await app.db.execute(rid, "SELECT sval FROM settings WHERE skey='client-config/meta'")
    row = await app.db.fetchone(rid)
    client = json.loads(row[0]) if row else {}
    # Reuse the existing configuration page's single TMP VTC ID setting.
    company = identity(client.get('truckersmp_vtc_id'))
    await app.db.commit(rid)
    snapshot, ok = None, False
    if company:
        cache_key = f'fleet-roster:tmp:{company}'
        raw = app.redis.get(cache_key)
        snapshot = json.loads(raw) if raw else None
        try:
            rows = await asyncio.wait_for(tmp_roster(app, rid, company), timeout=90)
            snapshot = {'rows': rows, 'updated_at': int(time.time())}
            app.redis.set(cache_key, json.dumps(snapshot))
            ok = True
        except Exception as exc:
            logger.warning('TMP population refresh deferred: %s', type(exc).__name__)

    await app.db.execute(rid, 'SELECT uid,steamid,truckersmpid FROM user WHERE uid>=0 AND userid>=-1')
    accounts = [{'account': uid + 1, 'steam': steam, 'tmp': tmp} for uid, steam, tmp in await app.db.fetchall(rid)]
    result = population(accounts, [snapshot['rows']] if snapshot else [])
    result.update(basis='tmp', updated_at=int(time.time()), complete=snapshot is not None,
                  stale=not ok, sources=[{'provider': 'tmp', 'configured': company is not None,
                  'available': snapshot is not None, 'stale': not ok,
                  'updated_at': snapshot['updated_at'] if snapshot else None}])
    if snapshot is None:
        # No fallback to test accounts or another provider's member count.
        result.update(tot=None, registered=None, external=None)
    app.redis.set('fleet-population', json.dumps(result))


def public_population(app):
    raw = app.redis.get('fleet-population')
    if not raw:
        return {'tot': None, 'basis': 'tmp', 'complete': False, 'stale': True, 'updated_at': None}
    result = json.loads(raw)
    result['stale'] = result['stale'] or time.time() - result['updated_at'] > 900
    return result


async def sync_loop(app):
    while True:
        rid = genrid()
        lock = app.redis.lock('fleet-population-lock', timeout=180, blocking=False)
        acquired = False
        try:
            acquired = lock.acquire(blocking=False)
            if acquired:
                await app.db.new_conn(rid, db_name=app.config.db_name)
                await asyncio.wait_for(refresh(app, rid), timeout=150)
        except Exception as exc:
            logger.warning('Fleet population refresh deferred: %s', type(exc).__name__)
        finally:
            if acquired:
                await app.db.close_conn(rid)
                if lock.owned():
                    lock.release()
        await asyncio.sleep(300)
