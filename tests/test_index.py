import base64
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from gmail_local_mcp import db
from gmail_local_mcp.parse import extract_body, normalize_message
from gmail_local_mcp.deeplink import link
from gmail_local_mcp.sync import sync, HistoryExpired

ACCOUNT="demo@gmail.com"

def entry(mid, subject="Invoice 2026", labels=None, thread=None):
    return {
      "id":mid,"threadId":thread or mid,"internalDate":"1760000000000",
      "labelIds":labels if labels is not None else ["INBOX"],
      "snippet":"A short snippet", "payload":{"mimeType":"text/plain",
        "headers":[{"name":"Subject","value":subject},
          {"name":"From","value":"Sender <sender@example.com>"},
          {"name":"To","value":"demo@gmail.com"},
          {"name":"Message-ID","value":f"<{mid}@example.com>"}],
        "body":{"data":base64.urlsafe_b64encode(b"Factuur betaald 12345").decode()}}
    }

class Req:
    def __init__(self,fn):self.fn=fn
    def execute(self,**kwargs):return self.fn()

class FakeError(Exception):
    def __init__(self,status):self.resp=SimpleNamespace(status=status)

class FakeGmail:
    def __init__(self):
        self.messages_data={"abc123":entry("abc123")}
        self.history_id="100"
        self.events=[]
        self.fail_on_list=False
        self.expire=False
    def users(self):return self
    def getProfile(self,userId):return Req(lambda:{"emailAddress":ACCOUNT,"historyId":self.history_id})
    def messages(self):return self
    def history(self):return self
    def list(self,**kw):
        if "startHistoryId" in kw:
            def run():
                if self.expire:raise FakeError(404)
                return {"history":self.events,"historyId":self.history_id}
            return Req(run)
        def run():
            if self.fail_on_list:raise RuntimeError("Network interrupted")
            ids=sorted(self.messages_data)
            i=int(kw.get("pageToken","0"))
            selected=ids[i:i+500]
            data={"messages":[{"id":v} for v in selected]}
            if i+500<len(ids):data["nextPageToken"]=str(i+500)
            return data
        return Req(run)
    def get(self,**kw):
        def run():
            mid=kw["id"]
            if mid not in self.messages_data:raise FakeError(404)
            return self.messages_data[mid]
        return Req(run)

@pytest.fixture
def con(tmp_path):
    c=db.connect(tmp_path/"mail.sqlite3")
    yield c
    c.close()

def test_initial_full_and_search(con):
    api=FakeGmail()
    result=sync(con,api,log=lambda _:None)
    assert result["full"] and result["new"]==1
    rows=db.search(con,"factuur 12345")
    assert len(rows)==1 and rows[0]["gmail_id"]=="abc123"
    assert len(db.search(con,"Invoice"))==1
    assert len(db.search(con,"unrelated"))==0
    assert len(db.search(con,"",sender="sender@example.com",label="INBOX"))==1
    assert db.get(con,"gmail:demo@gmail.com:abc123")["subject"]=="Invoice 2026"

def test_changed_labels_stable_id(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    api.messages_data["abc123"]["labelIds"]=["STARRED"]
    api.history_id="105"
    api.events=[{"labelsRemoved":[{"message":{"id":"abc123"}}]}]
    assert not sync(con,api,log=lambda _:None)["full"]
    assert len(db.search(con,"Invoice",label="STARRED"))==1
    assert len(db.search(con,"Invoice",label="INBOX"))==0
    assert db.get(con,"gmail:demo@gmail.com:abc123") is not None

def test_deleted_message_is_removed_from_fts(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    del api.messages_data["abc123"]
    api.history_id="110"
    api.events=[{"messagesDeleted":[{"message":{"id":"abc123"}}]}]
    sync(con,api,log=lambda _:None)
    assert db.stats(con)["total_messages"]==0
    assert db.search(con,"factuur")==[]

def test_full_resumes_after_crash(con):
    api=FakeGmail()
    api.fail_on_list=True
    with pytest.raises(RuntimeError):sync(con,api,log=lambda _:None)
    assert db.account_state(con,ACCOUNT)["scan_active"]==1
    api.fail_on_list=False
    sync(con,api,log=lambda _:None)
    assert db.stats(con)["total_messages"]==1
    assert db.account_state(con,ACCOUNT)["scan_active"]==0

def test_history_expiry_no_accidental_purge(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    api.expire=True
    with pytest.raises(RuntimeError, match="History expired"):
        sync(con,api,log=lambda _:None)
    assert db.stats(con)["total_messages"]==1
    assert db.account_state(con,ACCOUNT)["scan_active"]==1

def test_full_reconcile_retains_old_and_finds_new(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    api.messages_data["def456"]=entry("def456","Contract")
    api.history_id="123"
    sync(con,api,force_full=True,log=lambda _:None)
    assert db.stats(con)["total_messages"]==2
    assert db.account_state(con,ACCOUNT)["scan_active"]==0

def test_deeplink_uses_message_id_not_api_thread_id():
    url,kind,_=link("<my-id@example.com>","deadbeef",account_index=1)
    assert "/u/1/#search/" in url
    assert "rfc822msgid%3Amy-id%40example.com" in url
    assert "deadbeef" not in url and kind=="message_id_search"
    assert link("","deadbeef",account_index=0)[1]=="best_effort_thread"

def test_simple_query_is_safe(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    assert db.search(con,'subject:malicious OR NEAR(foo)')==[]
    with pytest.raises(ValueError):db.search(con,'"unterminated',syntax="fts")

def test_date_filters(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    assert len(db.search(con,"",before="2026-01-01"))==1
    assert db.search(con,"",after="2026-01-01")==[]
    with pytest.raises(ValueError):db.search(con,"",after="yesterday")

def test_html_fallback_excludes_scripts():
    payload={"mimeType":"text/html","body":{"data":base64.urlsafe_b64encode(b"<p>Hello <b>Gmail</b></p><script>evil()</script>").decode()}}
    result=extract_body(payload)
    assert "Hello Gmail" in result and "evil" not in result


def test_mass_deletion_guard(con):
    # Simulate 1,100 old records, then a truncated full enumeration. No purge.
    api=FakeGmail()
    api.messages_data={f"{i:04x}":entry(f"{i:04x}") for i in range(1100)}
    sync(con,api,log=lambda _:None)
    api.messages_data={"abc123":entry("abc123")}
    api.history_id="200"
    with pytest.raises(RuntimeError,match="Safety stop"):
        sync(con,api,force_full=True,log=lambda _:None)
    assert db.stats(con)["total_messages"]==1101  # newly fetched row is safe to retain
    assert db.get(con, "gmail:demo@gmail.com:0000") is not None
    assert db.account_state(con,ACCOUNT)["scan_active"]==1


def test_no_history_requests_when_only_searching(con):
    api=FakeGmail();sync(con,api,log=lambda _:None)
    assert len(db.search(con,'invoice'))==1
    assert db.get(con,'gmail:demo@gmail.com:abc123')["gmail_id"]=='abc123'
