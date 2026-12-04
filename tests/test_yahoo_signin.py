"""Yahoo browser sign-in, with Yahoo's servers and the browser simulated."""

import os
import sys
import tempfile
import threading
import urllib.request
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data


def test_yahoo_sign_in_and_refresh(monkeypatch):
    os.environ["EMAIL_DATA_DIR"] = tempfile.mkdtemp()
    from emailapp import oauth, store
    import requests
    import webbrowser

    store.set_setting("yahoo_client_id", "cid")
    store.set_setting("yahoo_client_secret", "secret")
    store.set_setting("yahoo_redirect_uri", "http://localhost:18642/yahoo")
    assert oauth.yahoo_ready()

    def fake_open(url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["client_id"] == "cid" and "mail-w" in q["scope"]
        back = f"{q['redirect_uri']}?code=abc&state={q['state']}"
        threading.Timer(0.3, lambda: urllib.request.urlopen(back.replace("localhost", "127.0.0.1"))).start()
    monkeypatch.setattr(webbrowser, "open", fake_open)
    posts = []

    def fake_post(url, data=None, auth=None, timeout=None):
        posts.append(data)
        assert auth == ("cid", "secret")
        if data["grant_type"] == "authorization_code":
            assert data["code"] == "abc"
            return FakeResponse({"access_token": "at1", "refresh_token": "rt1", "expires_in": 3600})
        assert data["refresh_token"] == "rt1"
        return FakeResponse({"access_token": "at2", "expires_in": 3600})
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse({"email": "luis@yahoo.com", "name": "Luis"}))

    email_addr, name, token, first = oauth.yahoo_sign_in("luis@yahoo.com")
    assert email_addr == "luis@yahoo.com" and token["refresh_token"] == "rt1" and first[0] == "at1"
    acct_id = store.add_account(name="Yahoo", email=email_addr, provider="yahoo", auth="oauth_yahoo",
                                imap_host="imap.mail.yahoo.com")
    oauth.save_sign_in(acct_id, "oauth_yahoo", token, first)
    assert oauth.access_token(store.account(acct_id)) == "at1"   # the first token is reused
    oauth.forget(acct_id)
    oauth.save_sign_in(acct_id, "oauth_yahoo", token)
    assert oauth.access_token(store.account(acct_id)) == "at2"   # then renewed with the refresh token
