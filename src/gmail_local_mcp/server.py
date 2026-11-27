"""Local read-only stdio MCP for Local Chat and other MCP clients. Never asks for OAuth interactively."""
import json
import webbrowser
from datetime import datetime, timezone
from . import db
from .deeplink import link


def _result(row):
    url,kind,warning=link(row["rfc_message_id"],row["thread_id"])
    return {
        "ref":db.row_ref(row),"account":row["account"],"subject":row["subject"],
        "from":row["sender"],"to":row["recipient"],
        "date_utc":datetime.fromtimestamp(row["date_ms"]/1000,timezone.utc).isoformat(),
        "snippet":row["snippet"][:300],"labels":json.loads(row["labels_json"]),
        "gmail_url":url,"url_kind":kind,"url_note":warning,
    }


def search_mail(query="",from_addr="",after="",before="",label="",limit=20,offset=0,account="",syntax="simple"):
    """Search local SQLite only; syntax='fts' enables FTS5 phrases, OR, NOT, prefix *."""
    with db.connect() as con:
        return {"results":[_result(r) for r in db.search(con,query,account,from_addr,after,before,label,limit,offset,syntax)]}


def get_mail(ref, max_chars=12000):
    """Read one indexed email body, identified by stable Gmail message ID."""
    with db.connect() as con:
        row=db.get(con,ref)
        if row is None:
            return {"error":"Email not found in local index; it may have been deleted."}
        result=_result(row)
        result["body"]=row["body"][:max(0,min(int(max_chars),100000))]
        return result


def open_mail_in_gmail(ref):
    """Open Gmail's search for the RFC Message-ID in the local default browser."""
    with db.connect() as con:
        row=db.get(con,ref)
        if row is None:
            return {"error":"Email not found in index"}
        url,kind,warning=link(row["rfc_message_id"],row["thread_id"])
    opened=webbrowser.open(url)
    return {"browser_open_requested":bool(opened),"url":url,"kind":kind,"warning":warning,
            "account":row["account"],"note":"Check Gmail's active browser account; URLs use the configured /u/N selector."}


def index_status():
    with db.connect() as con:
        return db.stats(con)


def main():
    from mcp.server.fastmcp import FastMCP
    mcp=FastMCP("Gmail Local Search")
    mcp.tool()(search_mail)
    mcp.tool()(get_mail)
    mcp.tool()(open_mail_in_gmail)
    mcp.tool()(index_status)
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()
