"""Stable Gmail search links, not unreliable API-thread-ID browser links."""
from urllib.parse import quote
from .config import web_account_index


def link(rfc_message_id, thread_id="", account_index=None):
    """Return (url, link_kind, caveat). Caller must open correct Gmail account."""
    if account_index is None:
        account_index = web_account_index()
    base = f"https://mail.google.com/mail/u/{int(account_index)}/"
    msgid = (rfc_message_id or "").strip().strip("<>")
    if msgid:
        return base+"#search/"+quote("rfc822msgid:"+msgid,safe=""), "message_id_search", "Search result may need one click to open"
    if thread_id and all(c in "0123456789abcdefABCDEF" for c in thread_id):
        return base+"#all/"+thread_id, "best_effort_thread", "Gmail UI may not resolve API thread IDs; no RFC Message-ID available"
    return base, "gmail_home", "No durable link available; message lacks RFC Message-ID"
