"""Browser sign-in for Google and Microsoft accounts.

When you add a Gmail or Outlook account, EMail opens the provider's own sign-in page in
your web browser. If you are already signed in there, you only choose the account and
press Allow. EMail then keeps a renewable token (encrypted, see secrets.py), so you are
not asked again. EMail never sees your Google or Microsoft password.

The program's sign-in registration (its "client ID") comes from client_ids.json, which
the GitHub build writes from the repository's secrets, or from Settings > Advanced.
"""

import json
import threading
import time

from . import secrets, store
from .paths import resource_path
from .providers import GOOGLE_SCOPES, MICROSOFT_GRAPH_SCOPES, MICROSOFT_MAIL_SCOPES

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
SUCCESS_PAGE = ("<html><head><title>EMail</title></head><body><h1>You're signed in.</h1>"
                "<p>You can close this browser tab and go back to EMail.</p></body></html>")


class SignInNeeded(Exception):
    """The saved sign-in no longer works; the account has to sign in again."""


class NotConfigured(Exception):
    """This copy of EMail has no sign-in registration for that provider yet."""


_memory_tokens = {}
_lock = threading.Lock()


def _bundled_ids():
    try:
        with open(resource_path("client_ids.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def client_ids():
    bundled = _bundled_ids()
    return {
        "google_client_id": store.setting("google_client_id") or bundled.get("google_client_id", ""),
        "google_client_secret": store.setting("google_client_secret") or bundled.get("google_client_secret", ""),
        "microsoft_client_id": store.setting("microsoft_client_id") or bundled.get("microsoft_client_id", ""),
    }


def google_ready():
    ids = client_ids()
    return bool(ids["google_client_id"] and ids["google_client_secret"])


def microsoft_ready():
    return bool(client_ids()["microsoft_client_id"])


# ------------------------------------------------------------------ Google

def google_sign_in(login_hint=""):
    """Opens Google's sign-in page in the browser. Returns (email, display name, saved token data)."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    import requests

    ids = client_ids()
    if not google_ready():
        raise NotConfigured("Google sign-in is not set up in this copy of EMail yet.")
    config = {"installed": {
        "client_id": ids["google_client_id"], "client_secret": ids["google_client_secret"],
        "auth_uri": GOOGLE_AUTH_URI, "token_uri": GOOGLE_TOKEN_URI,
        "redirect_uris": ["http://localhost"],
    }}
    flow = InstalledAppFlow.from_client_config(config, scopes=GOOGLE_SCOPES)
    kwargs = {"prompt": "consent", "access_type": "offline"}
    if login_hint:
        kwargs["login_hint"] = login_hint
    creds = flow.run_local_server(port=0, open_browser=True, success_message=SUCCESS_PAGE,
                                  authorization_prompt_message="", timeout_seconds=600, **kwargs)
    info = requests.get("https://www.googleapis.com/oauth2/v3/userinfo",
                        headers={"Authorization": f"Bearer {creds.token}"}, timeout=30).json()
    token = {"refresh_token": creds.refresh_token, "scopes": list(creds.scopes or GOOGLE_SCOPES)}
    return info.get("email", login_hint), info.get("name", ""), token, (creds.token, time.time() + 3000)


def _google_access_token(account_id):
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    data = secrets.get(f"account:{account_id}:google")
    if not data or not data.get("refresh_token"):
        raise SignInNeeded("Google sign-in is missing.")
    ids = client_ids()
    creds = Credentials(token=None, refresh_token=data["refresh_token"], token_uri=GOOGLE_TOKEN_URI,
                        client_id=ids["google_client_id"], client_secret=ids["google_client_secret"],
                        scopes=data.get("scopes"))
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise SignInNeeded(f"Google asked EMail to sign in again ({exc}).") from exc
    if creds.refresh_token and creds.refresh_token != data["refresh_token"]:
        data["refresh_token"] = creds.refresh_token
        secrets.put(f"account:{account_id}:google", data)
    return creds.token


# --------------------------------------------------------------- Microsoft

def _msal_app(cache_text=None):
    import msal

    if not microsoft_ready():
        raise NotConfigured("Microsoft sign-in is not set up in this copy of EMail yet.")
    cache = msal.SerializableTokenCache()
    if cache_text:
        cache.deserialize(cache_text)
    app = msal.PublicClientApplication(client_ids()["microsoft_client_id"],
                                       authority="https://login.microsoftonline.com/common",
                                       token_cache=cache)
    return app, cache


def microsoft_sign_in(login_hint=""):
    """Opens Microsoft's sign-in page. Returns (email, display name, saved token data, first token)."""
    app, cache = _msal_app()
    result = app.acquire_token_interactive(
        scopes=MICROSOFT_MAIL_SCOPES, extra_scopes_to_consent=MICROSOFT_GRAPH_SCOPES,
        login_hint=login_hint or None, prompt="select_account", timeout=600,
        success_template=SUCCESS_PAGE)
    if "access_token" not in result:
        raise RuntimeError(result.get("error_description") or result.get("error") or "Microsoft sign-in did not finish.")
    claims = result.get("id_token_claims") or {}
    email_addr = claims.get("preferred_username") or claims.get("email") or login_hint
    return email_addr, claims.get("name", ""), {"cache": cache.serialize(), "username": email_addr}, \
        (result["access_token"], time.time() + int(result.get("expires_in", 3000)) - 120)


def _microsoft_token(account_id, scopes):
    data = secrets.get(f"account:{account_id}:microsoft")
    if not data:
        raise SignInNeeded("Microsoft sign-in is missing.")
    app, cache = _msal_app(data.get("cache"))
    accounts = app.get_accounts(username=data.get("username")) or app.get_accounts()
    result = app.acquire_token_silent(scopes, account=accounts[0]) if accounts else None
    if not result or "access_token" not in result:
        raise SignInNeeded("Microsoft asked EMail to sign in again.")
    if cache.has_state_changed:
        data["cache"] = cache.serialize()
        secrets.put(f"account:{account_id}:microsoft", data)
    return result["access_token"], time.time() + int(result.get("expires_in", 3000)) - 120


# ----------------------------------------------------------------- common

def save_sign_in(account_id, provider_auth, token_data, first_token=None):
    key = "google" if provider_auth == "oauth_google" else "microsoft"
    secrets.put(f"account:{account_id}:{key}", token_data)
    if first_token and key == "microsoft":
        with _lock:
            _memory_tokens[(account_id, "mail")] = first_token


def access_token(account, purpose="mail"):
    """A fresh access token for this account. purpose is "mail" or "api" (calendar, contacts...)."""
    account_id = account["id"]
    with _lock:
        cached = _memory_tokens.get((account_id, purpose))
        if cached and cached[1] > time.time() + 60:
            return cached[0]
    if account["auth"] == "oauth_google":
        token, expires = _google_access_token(account_id), time.time() + 3000
        with _lock:
            _memory_tokens[(account_id, "mail")] = (token, expires)
            _memory_tokens[(account_id, "api")] = (token, expires)
        return token
    if account["auth"] == "oauth_microsoft":
        scopes = MICROSOFT_MAIL_SCOPES if purpose == "mail" else MICROSOFT_GRAPH_SCOPES
        token, expires = _microsoft_token(account_id, scopes)
        with _lock:
            _memory_tokens[(account_id, purpose)] = (token, expires)
        return token
    raise ValueError("This account does not use browser sign-in.")


def forget(account_id):
    with _lock:
        for key in [k for k in _memory_tokens if k[0] == account_id]:
            del _memory_tokens[key]
    secrets.delete(f"account:{account_id}")


def password(account_id):
    return secrets.get(f"account:{account_id}:password", "")


def set_password(account_id, value):
    secrets.put(f"account:{account_id}:password", value)
