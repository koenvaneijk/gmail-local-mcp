"""Decode Gmail's base64url MIME structure, excluding binary attachments."""
import base64
import html
import re
from email.header import decode_header, make_header
from html.parser import HTMLParser

MAX_BODY_CHARS = 200_000

class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in ("p", "div", "li", "tr"):
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def text_from_html(raw):
    parser = HTMLText()
    parser.feed(raw)
    return re.sub(r"[ \t]+", " ", html.unescape("".join(parser.parts))).strip()


def decode_mime(body, mime="text/plain"):
    encoded = (body or {}).get("data")
    if not encoded:
        return ""
    try:
        data = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (ValueError, TypeError):
        return ""
    # Gmail may supply a charset in MIME headers; UTF-8 replacement is safe for indexing.
    text = data.decode("utf-8", errors="replace")
    return text_from_html(text) if mime == "text/html" else text


def extract_body(payload):
    plain, html_parts = [], []
    def walk(part):
        if part.get("filename") or (part.get("body") or {}).get("attachmentId"):
            return
        typ = (part.get("mimeType") or "").lower()
        if typ in ("text/plain", "text/html"):
            txt = decode_mime(part.get("body"), typ)
            if txt:
                (plain if typ == "text/plain" else html_parts).append(txt)
        for sub in part.get("parts", []):
            walk(sub)
    walk(payload or {})
    result = "\n".join(plain or html_parts)
    return result[:MAX_BODY_CHARS]


def header(headers, name):
    for item in headers or []:
        if item.get("name", "").lower() == name.lower():
            val = item.get("value", "")
            try:
                return str(make_header(decode_header(val)))
            except Exception:
                return val
    return ""


def normalize_message(response, account, generation=0):
    hdr = (response.get("payload") or {}).get("headers", [])
    return {
        "account": account, "gmail_id": response["id"],
        "thread_id": response.get("threadId", ""),
        "rfc_message_id": header(hdr, "Message-ID").strip().strip("<>"),
        "subject": header(hdr, "Subject"),
        "sender": header(hdr, "From"), "recipient": header(hdr, "To"),
        "date_ms": int(response.get("internalDate") or 0),
        "labels": response.get("labelIds") or [],
        "body": extract_body(response.get("payload") or {}),
        "snippet": response.get("snippet", ""),
        "generation": generation,
    }
