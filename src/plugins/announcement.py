# Copyright (C) 2022-2026 CharlesWithC All rights reserved.
# Author: @CharlesWithC

import math
import time
from typing import Optional

from fastapi import Header, Request, Query, Response

import multilang as ml
from functions import *
from announcement_languages import AnnouncementValidationError, validate_text, validate_integer, normalize_language, validate_versions, load_metadata, save_metadata, localize, matching_forwards

async def get_types(request: Request):
    app = request.app

    return app.config.announcement_types

def get_type(request, type_id: int, force_lang: Optional[str] = ""):
    app = request.app
    ret = {"id": type_id, "name": ml.tr(request, "unknown", force_lang = force_lang)}
    for announcement_type in app.config.announcement_types:
        if announcement_type["id"] == type_id:
            ret["name"] = announcement_type["name"]
            break
    return ret

async def get_list(request: Request, response: Response, authorization: str = Header(None), \
        page: Optional[int]= -1, page_size: Optional[int] = 10, \
        order_by: Optional[str] = "orderid", order: Optional[str] = "asc", is_private: Optional[bool] = None, \
        created_by: Optional[int] = None, created_after: Optional[int] = None, created_before: Optional[int] = None, \
        after_announcementid: Optional[int] = None, title: Optional[str] = "", announcement_type: Optional[int] = Query(None, alias='type')):
    app = request.app
    dhrid = request.state.dhrid
    rl = await ratelimit(request, 'GET /announcements/list', 60, 120)
    if rl[0]:
        return rl[1]
    for k in rl[1].keys():
        response.headers[k] = rl[1][k]

    await app.db.new_conn(dhrid, db_name = app.config.db_name)

    userid = -1
    aulanguage = ""
    if authorization is not None:
        au = await auth(authorization, request, check_member = False, allow_application_token = True)
        if au["error"]:
            response.status_code = au["code"]
            del au["code"]
            return au
        else:
            userid = au["userid"]
            aulanguage = au["language"]
            await ActivityUpdate(request, au["uid"], "announcements")

    if page < 1:
        response.status_code = 400
        return {"error": ml.tr(request, "invalid_value", var = {"key": "page"})}
    if page_size < 1 or page_size > 250:
        response.status_code = 400
        return {"error": ml.tr(request, "invalid_value", var = {"key": "page_size"})}

    if order_by not in ["orderid", "announcementid", "title", "timestamp"]:
        response.status_code = 400
        return {"error": ml.tr(request, "invalid_value", var = {"key": "order_by"})}
    order = order.lower()
    if order not in ["asc", "desc"]:
        response.status_code = 400
        return {"error": ml.tr(request, "invalid_value", var = {"key": "order"})}

    limit = ""
    if userid in [-1, None]:
        limit = "AND is_private = 0 "
    if title != "":
        title = convertQuotation(title)
        limit += f"AND title LIKE '%{title}%' "
    if announcement_type is not None:
        limit += f"AND announcement_type = {announcement_type} "
    if created_after is not None:
        limit += f"AND timestamp >= {created_after} "
    if created_before is not None:
        limit += f"AND timestamp <= {created_before} "
    if created_by is not None:
        limit += f"AND userid = {created_by} "
    if is_private is not None:
        if is_private:
            limit += "AND is_private = 1 "
        else:
            limit += "AND is_private = 0 "

    base_rows = 0
    tot = 0
    await app.db.execute(dhrid, f"SELECT announcementid FROM announcement WHERE announcementid >= 0 {limit} ORDER BY is_pinned DESC, {order_by} {order}, announcementid DESC")
    t = await app.db.fetchall(dhrid)
    if len(t) == 0:
        return {"list": [], "total_items": 0, "total_pages": 0}
    tot = len(t)
    if after_announcementid is not None:
        for tt in t:
            if tt[0] == after_announcementid:
                break
            base_rows += 1
        tot -= base_rows

    await app.db.execute(dhrid, f"SELECT title, content, announcement_type, timestamp, userid, announcementid, is_private, orderid, is_pinned FROM announcement WHERE announcementid >= 0 {limit} ORDER BY is_pinned DESC, {order_by} {order}, announcementid DESC LIMIT {base_rows + max(page-1, 0) * page_size}, {page_size}")
    t = await app.db.fetchall(dhrid)
    metadata = await load_metadata(app.db, dhrid, [tt[5] for tt in t])
    ret = []
    for tt in t:
        ret.append(localize({"announcementid": tt[5], "title": tt[0], "content": decompress(tt[1]), "author": await GetUserInfo(request, userid = tt[4]), "type": get_type(request, tt[2], aulanguage), "is_private": TF[tt[6]], "orderid": tt[7], "is_pinned": TF[tt[8]], "timestamp": tt[3]}, metadata.get(tt[5]), aulanguage or ml.get_lang(request), app.config.language))

    await app.db.execute(dhrid, f"SELECT COUNT(*) FROM announcement WHERE announcementid >= 0 {limit}")
    t = await app.db.fetchall(dhrid)
    tot = 0
    if len(t) > 0:
        tot = t[0][0]

    return {"list": ret, "total_items": tot, "total_pages": int(math.ceil(tot / page_size))}

async def get_announcement(request: Request, response: Response, announcementid: int, authorization: str = Header(None)):
    app = request.app
    dhrid = request.state.dhrid
    rl = await ratelimit(request, 'GET /announcements', 60, 120)
    if rl[0]:
        return rl[1]
    for k in rl[1].keys():
        response.headers[k] = rl[1][k]

    await app.db.new_conn(dhrid, db_name = app.config.db_name)

    aulanguage = ""
    if authorization is not None:
        au = await auth(authorization, request, check_member = False, allow_application_token = True)
        if au["error"]:
            response.status_code = au["code"]
            del au["code"]
            return au
        else:
            aulanguage = au["language"]
            await ActivityUpdate(request, au["uid"], "announcements")

    await app.db.execute(dhrid, f"SELECT title, content, announcement_type, timestamp, userid, announcementid, is_private, orderid, is_pinned FROM announcement WHERE announcementid = {announcementid} AND announcementid >= 0")
    t = await app.db.fetchall(dhrid)
    if len(t) == 0:
        response.status_code = 404
        return {"error": ml.tr(request, "announcement_not_found", force_lang = aulanguage)}
    tt = t[0]

    if tt[6] and (authorization is None or au["userid"] is None or au["userid"] < 0):
        response.status_code = 404
        return {"error": ml.tr(request, "announcement_not_found")}
    metadata = await load_metadata(app.db, dhrid, [announcementid])
    return localize({"announcementid": tt[5], "title": tt[0], "content": decompress(tt[1]), "author": await GetUserInfo(request, userid = tt[4]), "type": get_type(request, tt[2], aulanguage), "is_private": TF[tt[6]], "orderid": tt[7], "is_pinned": TF[tt[8]], "timestamp": tt[3]}, metadata.get(announcementid), aulanguage or ml.get_lang(request), app.config.language)

async def publish_versions(request, au, announcementid, versions, tatype, is_private):
    app = request.app
    author = await GetUserInfo(request, userid=au["userid"], is_internal_function=True)
    for language, version in versions.items():
        await notification_to_everyone(request, "new_announcement",
            ml.spl("new_announcement_with_title", var={"title": version["title"]}),
            discord_embed={"title": version["title"], "description": version["content"],
                "footer": {"text": author["name"], "icon_url": author["avatar"]}},
            only_to_members=bool(is_private), target_language=language)
    for meta, language, version in matching_forwards(app.config.announcement_forwarding, versions, is_private, app.config.language):
        variables = {"mention": f"<@{au['discordid']}>", "name": au["name"],
            "userid": au["userid"], "uid": au["uid"], "avatar": validateUrl(au["avatar"]),
            "id": announcementid, "title": version["title"], "content": version["content"],
            "description": version["content"], "type": tatype["name"], "language": language}
        def setvar(message):
            import re
            return re.sub(r"\{([a-z_]+)\}", lambda match: str(variables.get(match[1], match[0])), message)
        await AutoMessage(app, Dict2Obj(meta), setvar)

async def post_announcement(request: Request, response: Response, authorization: str = Header(None)):
    app = request.app
    dhrid = request.state.dhrid
    rl = await ratelimit(request, 'POST /announcements', 60, 30)
    if rl[0]:
        return rl[1]
    for k in rl[1].keys():
        response.headers[k] = rl[1][k]

    await app.db.new_conn(dhrid, db_name = app.config.db_name)

    au = await auth(authorization, request, allow_application_token = True, required_permission = ["administrator","manage_announcements"])
    if au["error"]:
        response.status_code = au["code"]
        del au["code"]
        return au

    data = await request.json()
    try:
        title = data.get("title")
        content = data.get("content")
        validate_text(title, content, data.get("language"))
        announcement_type = validate_integer(data.get("type"), "type")
        if abs(announcement_type) > 2147483647:
            response.status_code = 400
            return {"error": ml.tr(request, "value_too_large", var = {"item": "type", "limit": "2,147,483,647"}, force_lang = au["language"])}
        if "is_private" not in data.keys():
            data["is_private"] = False
        is_private = int(bool(data["is_private"]))
        if "orderid" not in data.keys():
            data["orderid"] = 0
        if "is_pinned" not in data.keys():
            data["is_pinned"] = False
        orderid = validate_integer(data["orderid"], "order")
        if abs(orderid) > 2147483647:
            response.status_code = 400
            return {"error": ml.tr(request, "value_too_large", var = {"item": "orderid", "limit": "2,147,483,647"}, force_lang = au["language"])}
        is_pinned = int(bool(data["is_pinned"]))
    except AnnouncementValidationError as exc:
        response.status_code = 400
        return exc.details
    except (KeyError, TypeError, ValueError, AttributeError):
        response.status_code = 400
        return {"error": ml.tr(request, "bad_json", force_lang = au["language"]), "error_code": "announcement_payload_invalid"}

    tatype = None
    for atype in app.config.announcement_types:
        if atype["id"] == announcement_type:
            tatype = atype
            break
    if tatype is None:
        response.status_code = 400
        return {"error": ml.tr(request, "unknown_announcement_type", force_lang = au["language"]), "error_code": "announcement_type_invalid"}
    ok = False
    for role in au["roles"]:
        if role in tatype["staff_role_ids"]:
            ok = True
    if not ok and not checkPerm(app, au["roles"], "administrator"):
        response.status_code = 403
        return {"error": ml.tr(request, "no_access_to_resource", force_lang = au["language"])}

    try:
        validate_text(title, content, data.get("language"))
        language, translations = validate_versions(data, normalize_language(au["language"] or app.config.language))
    except AnnouncementValidationError as exc:
        response.status_code = 400
        return exc.details

    timestamp = int(time.time())

    await app.db.execute(dhrid, f"INSERT INTO announcement(userid, title, content, announcement_type, timestamp, is_private, orderid, is_pinned) VALUES ({au['userid']}, '{convertQuotation(title)}', '{convertQuotation(compress(content))}', {announcement_type}, {timestamp}, {is_private}, {orderid}, {is_pinned})")
    await app.db.execute(dhrid, "SELECT LAST_INSERT_ID();")
    announcementid = (await app.db.fetchone(dhrid))[0]
    await save_metadata(app.db, dhrid, announcementid, language, translations)
    await app.db.commit(dhrid)
    await AuditLog(request, au["uid"], "announcement", ml.ctr(request, "created_announcement", var = {"id": announcementid}))

    versions = {language: {"title": title, "content": content}, **translations}
    await publish_versions(request, au, announcementid, versions, tatype, is_private)

    return {"announcementid": announcementid}

async def patch_announcement(request: Request, response: Response, announcementid: int, authorization: str = Header(None)):
    app = request.app
    dhrid = request.state.dhrid
    rl = await ratelimit(request, 'PATCH /announcements', 60, 30)
    if rl[0]:
        return rl[1]
    for k in rl[1].keys():
        response.headers[k] = rl[1][k]

    await app.db.new_conn(dhrid, db_name = app.config.db_name)

    au = await auth(authorization, request, allow_application_token = True, required_permission = ["administrator","manage_announcements"])
    if au["error"]:
        response.status_code = au["code"]
        del au["code"]
        return au
    au["roles"]

    await app.db.execute(dhrid, f"SELECT title, content, announcement_type, is_private, orderid, is_pinned FROM announcement WHERE announcementid = {announcementid} AND announcementid >= 0 FOR UPDATE")
    t = await app.db.fetchall(dhrid)
    if len(t) == 0:
        response.status_code = 404
        return {"error": ml.tr(request, "announcement_not_found", force_lang = au["language"])}
    (title, content, announcement_type, is_private, orderid, is_pinned) = t[0]
    content = decompress(content)

    # check if announcement original type can be modified by current staff
    tatype = None
    for atype in app.config.announcement_types:
        if atype["id"] == announcement_type:
            tatype = atype
            break
    if tatype is not None:
        ok = False
        for role in au["roles"]:
            if role in tatype["staff_role_ids"]:
                ok = True
        if not ok and not checkPerm(app, au["roles"], "administrator"):
            response.status_code = 403
            return {"error": ml.tr(request, "no_access_to_resource", force_lang = au["language"])}

    data = await request.json()
    try:
        if "title" in data.keys():
            title = data["title"]
        if "content" in data.keys():
            content = data["content"]
        if "type" in data.keys():
            announcement_type = validate_integer(data.get("type"), "type")
            if abs(announcement_type) > 2147483647:
                response.status_code = 400
                return {"error": ml.tr(request, "value_too_large", var = {"item": "type", "limit": "2,147,483,647"}, force_lang = au["language"])}
        if "is_private" in data.keys():
            is_private = int(bool(data["is_private"]))
        if "orderid" in data.keys():
            orderid = validate_integer(data["orderid"], "order")
            if abs(orderid) > 2147483647:
                response.status_code = 400
                return {"error": ml.tr(request, "value_too_large", var = {"item": "orderid", "limit": "2,147,483,647"}, force_lang = au["language"])}
        if "is_pinned" in data.keys():
            is_pinned = int(bool(data["is_pinned"]))
    except AnnouncementValidationError as exc:
        response.status_code = 400
        return exc.details
    except (KeyError, TypeError, ValueError, AttributeError):
        response.status_code = 400
        return {"error": ml.tr(request, "bad_json", force_lang = au["language"]), "error_code": "announcement_payload_invalid"}

    # check if announcement new type can be modified by current staff
    tatype = None
    for atype in app.config.announcement_types:
        if atype["id"] == announcement_type:
            tatype = atype
            break
    if tatype is None:
        response.status_code = 400
        return {"error": ml.tr(request, "unknown_announcement_type", force_lang = au["language"]), "error_code": "announcement_type_invalid"}
    ok = False
    for role in au["roles"]:
        if role in tatype["staff_role_ids"]:
            ok = True
    if not ok and not checkPerm(app, au["roles"], "administrator"):
        response.status_code = 403
        return {"error": ml.tr(request, "no_access_to_resource", force_lang = au["language"])}

    metadata = (await load_metadata(app.db, dhrid, [announcementid], for_update=True)).get(announcementid, {})
    old_language = metadata.get("language")
    old_translations = metadata.get("translations", {})
    try:
        validate_text(title, content, data.get("language"))
        language, translations = validate_versions(data, old_language or normalize_language(au["language"] or app.config.language), old_translations)
        if old_language and language != old_language:
            raise AnnouncementValidationError("announcement_language_locked", "The original language cannot change after it has been assigned")
    except AnnouncementValidationError as exc:
        response.status_code = 400
        return exc.details
    await save_metadata(app.db, dhrid, announcementid, language, translations)

    await app.db.execute(dhrid, f"UPDATE announcement SET title = '{convertQuotation(title)}', content = '{convertQuotation(compress(content))}', announcement_type = {announcement_type}, is_private = {is_private}, orderid = {orderid}, is_pinned = {is_pinned} WHERE announcementid = {announcementid}")
    await AuditLog(request, au["uid"], "announcement", ml.ctr(request, "updated_announcement", var = {"id": announcementid}))
    await app.db.commit(dhrid)

    # Existing-language edits and legacy language tagging must not rebroadcast.
    added = {lang: version for lang, version in translations.items() if lang not in old_translations}
    if added:
        await publish_versions(request, au, announcementid, added, tatype, is_private)

    return Response(status_code=204)

async def delete_announcement(request: Request, response: Response, announcementid: int, authorization: str = Header(None)):
    app = request.app
    dhrid = request.state.dhrid
    rl = await ratelimit(request, 'DELETE /announcements', 60, 30)
    if rl[0]:
        return rl[1]
    for k in rl[1].keys():
        response.headers[k] = rl[1][k]

    await app.db.new_conn(dhrid, db_name = app.config.db_name)
    au = await auth(authorization, request, allow_application_token = True, required_permission = ["administrator", "manage_announcements"])
    if au["error"]:
        response.status_code = au["code"]
        del au["code"]
        return au

    await app.db.execute(dhrid, f"SELECT announcement_type FROM announcement WHERE announcementid = {announcementid} AND announcementid >= 0")
    t = await app.db.fetchall(dhrid)
    if len(t) == 0:
        response.status_code = 404
        return {"error": ml.tr(request, "announcement_not_found", force_lang = au["language"])}
    announcement_type = t[0][0]

    # check if announcement type can be deleted by current staff
    tatype = None
    for atype in app.config.announcement_types:
        if atype["id"] == announcement_type:
            tatype = atype
            break
    if tatype is not None:
        ok = False
        for role in au["roles"]:
            if role in tatype["staff_role_ids"]:
                ok = True
        if not ok and not checkPerm(app, au["roles"], "administrator"):
            response.status_code = 403
            return {"error": ml.tr(request, "no_access_to_resource", force_lang = au["language"])}

    await app.db.execute(dhrid, f"UPDATE announcement SET announcementid = -announcementid WHERE announcementid = {announcementid}")
    await AuditLog(request, au["uid"], "announcement", ml.ctr(request, "deleted_announcement", var = {"id": announcementid}))
    await app.db.commit(dhrid)

    return Response(status_code=204)
