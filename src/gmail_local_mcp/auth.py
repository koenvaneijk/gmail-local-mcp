"""OAuth is performed explicitly via CLI, never inside the MCP server or the tray."""
import os
from pathlib import Path
from .config import token_path

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def authorize(client_file: Path):
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    client_file = Path(client_file).expanduser()
    if not client_file.is_file():
        raise FileNotFoundError(f"OAuth desktop client JSON not found: {client_file}")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    save_token(creds)
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute(num_retries=5)
    return profile["emailAddress"]


def save_token(creds):
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replace; on Windows token is protected by the user's profile ACL.
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(creds.to_json())
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    path = token_path()
    if not path.exists():
        raise RuntimeError("Not authenticated. Run: gmail-local auth --client C:\\path\\to\\client_secret.json")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            save_token(creds)
        else:
            raise RuntimeError("Gmail authorization expired or revoked; run gmail-local auth --client ...")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)
