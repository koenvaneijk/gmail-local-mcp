"""Resumable paged full sync and Gmail history-based incremental sync.

The history anchor is captured *before* full listing. No stale rows are deleted
until that history is successfully replayed; 404 means retry a fresh full sync.
"""
import sys
import time
from . import db
from .parse import normalize_message

class HistoryExpired(Exception):
    pass


def _execute(request):
    return request.execute(num_retries=5)


def _status(exception):
    return getattr(getattr(exception,"resp",None),"status",None)


def _message_get(api, gmail_id):
    try:
        return _execute(api.users().messages().get(userId="me", id=gmail_id, format="full"))
    except Exception as e:
        if _status(e) == 404:
            return None
        raise


def _refresh(con, api, email, message_id, generation):
    info = _message_get(api, message_id)
    if info is None:
        db.delete(con, email, message_id)
        return False
    db.upsert(con, normalize_message(info, email, generation))
    return True


def history_sync(con, api, email, cursor, generation):
    """Safe to replay: upserts and deletes are idempotent. Returns new cursor."""
    if not cursor:
        raise HistoryExpired("No history cursor")
    token = None
    latest = str(cursor)
    updated = 0
    deleted = 0
    while True:
        kw = {"userId":"me","startHistoryId":str(cursor),"maxResults":500}
        if token:
            kw["pageToken"] = token
        try:
            page = _execute(api.users().history().list(**kw))
        except Exception as e:
            if _status(e) == 404:
                raise HistoryExpired("Gmail history expired; full sync needed") from e
            raise
        changed = set()
        removed = set()
        for item in page.get("history",[]):
            for x in item.get("messagesAdded",[]):
                if x.get("message",{}).get("id"):
                    changed.add(x["message"]["id"])
            for x in item.get("messagesDeleted",[]):
                if x.get("message",{}).get("id"):
                    removed.add(x["message"]["id"])
            for typ in ("labelsAdded","labelsRemoved"):
                for x in item.get(typ,[]):
                    if x.get("message",{}).get("id"):
                        changed.add(x["message"]["id"])
        # Re-fetch changed/deleted IDs to establish *current* state. This handles
        # out-of-order event mixes within a page; delete only on actual 404.
        for msg_id in changed | removed:
            if _refresh(con,api,email,msg_id,generation):
                updated += 1
            else:
                deleted += 1
        latest = str(page.get("historyId") or latest)
        token = page.get("nextPageToken")
        if not token:
            break
    return latest, updated, deleted


def full_sync(con, api, email, *, log=print, delay=0.0, allow_large_deletions=False):
    db.ensure_account(con,email)
    state = db.account_state(con,email)
    if not state["scan_active"]:
        profile = _execute(api.users().getProfile(userId="me"))
        gen = db.begin_scan(con,email,profile["historyId"])
        state = db.account_state(con,email)
        log(f"Full scan started for {email} (generation {gen})")
    else:
        gen = state["generation"]
        log(f"Resuming full scan for {email} (generation {gen})")
    count_new = 0
    count_skipped = 0
    token = state["scan_token"]
    if token != "__DONE__":
        while True:
            kwargs = {"userId":"me","maxResults":500,"includeSpamTrash":True}
            if token:
                kwargs["pageToken"] = token
            page = _execute(api.users().messages().list(**kwargs))
            for item in page.get("messages",[]):
                msg_id = item["id"]
                if db.known_message(con,email,msg_id):
                    db.mark_seen(con,email,msg_id,gen)
                    count_skipped += 1
                else:
                    count_new += int(_refresh(con,api,email,msg_id,gen))
                    if delay:
                        time.sleep(delay)
            token = page.get("nextPageToken")
            # Only checkpoint once all messages in this page were indexed.
            db.save_page(con,email,token or "__DONE__")
            if (count_new+count_skipped) % 500 == 0 and (count_new+count_skipped):
                log(f"Full scan: {count_new:,} fetched, {count_skipped:,} already indexed")
            if not token:
                break
    # Must replay changes since the *start* of the full listing to cover races.
    try:
        new_cursor,updated,deleted = history_sync(con,api,email,state["scan_history_id"],gen)
    except HistoryExpired as exc:
        # Without this reset, a fully-listed mailbox may be stuck forever on
        # the same expired anchor. Never purge on an expired history cursor.
        fresh_profile = _execute(api.users().getProfile(userId="me"))
        db.begin_scan(con,email,fresh_profile["historyId"])
        raise RuntimeError("History expired while listing; reset page checkpoint "
                           "to a fresh anchor. Run sync again to safely re-enumerate.") from exc
    db.complete_scan(con,email,gen,new_cursor,allow_large_deletions=allow_large_deletions)
    log(f"Full scan complete: {count_new:,} new, {count_skipped:,} reused; "
        f"history: {updated} updated, {deleted} deleted")
    return {"full":True,"new":count_new,"reused":count_skipped,"history_updated":updated,"history_deleted":deleted}


def sync(con,api, *, force_full=False, log=print, delay=0.0, allow_large_deletions=False):
    profile = _execute(api.users().getProfile(userId="me"))
    email = profile["emailAddress"].lower()
    db.ensure_account(con,email)
    state = db.account_state(con,email)
    if force_full or state["scan_active"] or not state["history_id"]:
        return full_sync(con,api,email,log=log,delay=delay,allow_large_deletions=allow_large_deletions)
    try:
        new_cursor,updated,deleted = history_sync(con,api,email,state["history_id"],state["generation"])
    except HistoryExpired:
        log("Gmail history cursor expired; starting full reconciliation")
        return full_sync(con,api,email,log=log,delay=delay,allow_large_deletions=allow_large_deletions)
    db.set_history(con,email,new_cursor)
    log(f"Incremental sync: {updated} updated, {deleted} deleted ({email})")
    return {"full":False,"updated":updated,"deleted":deleted}
