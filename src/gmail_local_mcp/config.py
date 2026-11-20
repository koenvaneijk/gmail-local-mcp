"""Per-user storage. Never put OAuth tokens or the mail database in the source tree."""
import os
from pathlib import Path


def home() -> Path:
    override = os.environ.get("GMAIL_LOCAL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "GmailLocalMCP"
    return Path.home() / ".local" / "share" / "gmail-local-mcp"


def db_path() -> Path:
    return Path(os.environ["GMAIL_LOCAL_DB"]).expanduser().resolve() if "GMAIL_LOCAL_DB" in os.environ else home() / "gmail.sqlite3"


def token_path() -> Path:
    return home() / "token.json"


def lock_path() -> Path:
    return home() / "sync.lock"


def web_account_index() -> int:
    value = int(os.environ.get("GMAIL_WEB_ACCOUNT_INDEX", "0"))
    if not 0 <= value <= 20:
        raise ValueError("GMAIL_WEB_ACCOUNT_INDEX must be between 0 and 20")
    return value
