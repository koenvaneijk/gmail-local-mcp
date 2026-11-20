"""SQLite stores raw metadata/body locally and maintains FTS5 via triggers."""
import json
import re
import sqlite3
from datetime import datetime, timezone
from .config import db_path


def connect(path=None):
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
          email TEXT PRIMARY KEY, history_id TEXT,
          generation INTEGER NOT NULL DEFAULT 0,
          scan_token TEXT, scan_history_id TEXT,
          scan_active INTEGER NOT NULL DEFAULT 0,
          last_full_at TEXT, last_delta_at TEXT
        );
        CREATE TABLE IF NOT EXISTS messages (
          account TEXT NOT NULL, gmail_id TEXT NOT NULL,
          thread_id TEXT NOT NULL, rfc_message_id TEXT NOT NULL,
          subject TEXT NOT NULL, sender TEXT NOT NULL,
          recipient TEXT NOT NULL, date_ms INTEGER NOT NULL,
          labels_json TEXT NOT NULL, body TEXT NOT NULL,
          snippet TEXT NOT NULL, seen_generation INTEGER NOT NULL,
          PRIMARY KEY(account, gmail_id)
        );
        CREATE INDEX IF NOT EXISTS ix_messages_date ON messages(account, date_ms DESC);
        CREATE INDEX IF NOT EXISTS ix_messages_thread ON messages(account, thread_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
          subject, sender, recipient, body,
          content='messages', content_rowid='rowid', tokenize='unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS message_ai AFTER INSERT ON messages BEGIN
          INSERT INTO messages_fts(rowid,subject,sender,recipient,body)
          VALUES(new.rowid,new.subject,new.sender,new.recipient,new.body);
        END;
        CREATE TRIGGER IF NOT EXISTS message_ad AFTER DELETE ON messages BEGIN
          INSERT INTO messages_fts(messages_fts,rowid,subject,sender,recipient,body)
          VALUES('delete',old.rowid,old.subject,old.sender,old.recipient,old.body);
        END;
        CREATE TRIGGER IF NOT EXISTS message_au AFTER UPDATE OF subject,sender,recipient,body ON messages BEGIN
          INSERT INTO messages_fts(messages_fts,rowid,subject,sender,recipient,body)
          VALUES('delete',old.rowid,old.subject,old.sender,old.recipient,old.body);
          INSERT INTO messages_fts(rowid,subject,sender,recipient,body)
          VALUES(new.rowid,new.subject,new.sender,new.recipient,new.body);
        END;
    """)
    return con


def ensure_account(con, account):
    con.execute("INSERT OR IGNORE INTO accounts(email) VALUES(?)", (account,))


def account_state(con, account):
    return con.execute("SELECT * FROM accounts WHERE email=?", (account,)).fetchone()


def begin_scan(con, account, history_id):
    ensure_account(con, account)
    con.execute("""UPDATE accounts SET generation=generation+1, scan_token='',
                 scan_history_id=?,scan_active=1 WHERE email=?""", (str(history_id),account))
    return account_state(con, account)["generation"]


def save_page(con, account, next_page):
    con.execute("UPDATE accounts SET scan_token=? WHERE email=?", (next_page or "", account))


def set_history(con, account, history_id):
    con.execute("UPDATE accounts SET history_id=?,last_delta_at=datetime('now') WHERE email=?", (str(history_id),account))


def complete_scan(con, account, generation, history_id, allow_large_deletions=False):
    # Only called after fully paginating messages and successfully replaying history.
    existing = con.execute("SELECT count(*) FROM messages WHERE account=?",(account,)).fetchone()[0]
    unseen = con.execute("SELECT count(*) FROM messages WHERE account=? AND seen_generation!=?",(account,generation)).fetchone()[0]
    if unseen >= 1000 and unseen > existing * 0.30 and not allow_large_deletions:
        raise RuntimeError(f"Safety stop: {unseen:,} of {existing:,} indexed messages disappeared "
                           "in one full scan. Check API access, or explicitly use "
                           "gmail-local full --allow-large-deletions to accept this.")
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("DELETE FROM messages WHERE account=? AND seen_generation!=?", (account, generation))
        con.execute("""UPDATE accounts SET scan_active=0,scan_token=NULL,
                   scan_history_id=NULL,history_id=?,last_full_at=datetime('now'),
                   last_delta_at=datetime('now') WHERE email=?""", (str(history_id), account))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def known_message(con, account, gmail_id):
    return con.execute("SELECT rowid FROM messages WHERE account=? AND gmail_id=?",(account,gmail_id)).fetchone() is not None


def mark_seen(con, account, gmail_id, generation):
    # Don't rewrite text/FTS on a no-op full scan.
    con.execute("UPDATE messages SET seen_generation=? WHERE account=? AND gmail_id=?", (generation,account,gmail_id))


def upsert(con, data):
    con.execute("""INSERT INTO messages
          (account,gmail_id,thread_id,rfc_message_id,subject,sender,recipient,date_ms,
           labels_json,body,snippet,seen_generation)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(account,gmail_id) DO UPDATE SET
           thread_id=excluded.thread_id,rfc_message_id=excluded.rfc_message_id,
           subject=excluded.subject,sender=excluded.sender,recipient=excluded.recipient,
           date_ms=excluded.date_ms,labels_json=excluded.labels_json,
           body=excluded.body,snippet=excluded.snippet,seen_generation=excluded.seen_generation""",
        (data["account"],data["gmail_id"],data["thread_id"],data["rfc_message_id"],
         data["subject"],data["sender"],data["recipient"],data["date_ms"],
         json.dumps(data["labels"]),data["body"],data["snippet"],data["generation"]))


def delete(con, account, gmail_id):
    con.execute("DELETE FROM messages WHERE account=? AND gmail_id=?",(account,gmail_id))


def row_ref(row):
    return f'gmail:{row["account"]}:{row["gmail_id"]}'


def get(con, ref):
    if not ref.startswith("gmail:"):
        return None
    try:
        _, account, gmail_id = ref.split(":",2)
    except ValueError:
        return None
    if not account or not re.fullmatch(r"[0-9a-fA-F]+", gmail_id):
        return None
    return con.execute("SELECT * FROM messages WHERE account=? AND gmail_id=?", (account,gmail_id)).fetchone()


def _date_ms(text):
    if not text:
        return None
    try:
        return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()*1000)
    except ValueError as e:
        raise ValueError("Dates must use YYYY-MM-DD") from e


def simple_match(text):
    # Each whitespace-separated term (or quoted group) is an FTS5 exact phrase.
    # No untrusted MATCH operators are allowed in this default mode.
    terms = re.findall(r'"([^"]+)"|(\S+)', text.strip())
    return " AND ".join('"'+ (a or b).replace('"','""')+'"' for a,b in terms)


def search(con, query="", account="", sender="", after="", before="", label="", limit=20, offset=0, syntax="simple"):
    limit = max(1,min(int(limit),100))
    offset = max(0,min(int(offset),100_000))
    if syntax not in ("simple","fts"):
        raise ValueError("syntax must be 'simple' or 'fts'")
    match = simple_match(query) if syntax == "simple" else query.strip()
    params=[]
    clauses=[]
    if match:
        frm = "messages m JOIN messages_fts ON messages_fts.rowid=m.rowid"
        clauses.append("messages_fts MATCH ?")
        params.append(match)
    else:
        frm = "messages m"
    if account:
        clauses.append("m.account=?"); params.append(account)
    if sender:
        clauses.append("m.sender LIKE ? ESCAPE '\\'")
        params.append("%"+sender.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%")
    if after:
        clauses.append("m.date_ms>=?"); params.append(_date_ms(after))
    if before:
        clauses.append("m.date_ms<?"); params.append(_date_ms(before))
    if label:
        clauses.append("EXISTS (SELECT 1 FROM json_each(m.labels_json) WHERE value=?)")
        params.append(label)
    where = " WHERE "+" AND ".join(clauses) if clauses else ""
    order = "bm25(messages_fts, 4.0, 2.0, 1.0, 1.0), m.date_ms DESC" if match else "m.date_ms DESC"
    stmt = ("SELECT m.account,m.gmail_id,m.thread_id,m.rfc_message_id,m.subject,"
            "m.sender,m.recipient,m.date_ms,m.labels_json,m.snippet FROM "+frm+where+
            " ORDER BY "+order+" LIMIT ? OFFSET ?")
    try:
        rows = con.execute(stmt, params+[limit,offset]).fetchall()
    except sqlite3.OperationalError as e:
        if any(t in str(e).lower() for t in ("fts5", "syntax error", "unterminated", "no such column")):
            raise ValueError(f"Invalid FTS query: {e}") from e
        raise
    return rows


def stats(con):
    return {
        "total_messages":con.execute("SELECT count(*) FROM messages").fetchone()[0],
        "accounts":[dict(r) for r in con.execute("""SELECT a.email,a.history_id,a.scan_active,a.last_full_at,
           a.last_delta_at,COUNT(m.gmail_id) message_count FROM accounts a
           LEFT JOIN messages m ON m.account=a.email GROUP BY a.email""")],
    }
