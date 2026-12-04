"""Automatic replies (out of office): Outlook through Microsoft Graph, Gmail's vacation responder."""

import datetime as dt
import time

import requests

from . import oauth
from .providers import preset

GRAPH = "https://graph.microsoft.com/v1.0"
GMAIL = "https://gmail.googleapis.com/gmail/v1"


def supported(acct):
    return preset(acct["provider"]).get("autoreply") in ("graph", "google")


def _headers(acct):
    return {"Authorization": f"Bearer {oauth.access_token(acct, 'api')}"}


def get(acct):
    """{'enabled', 'message', 'start', 'end', 'contacts_only'}; start/end are timestamps or 0."""
    kind = preset(acct["provider"]).get("autoreply")
    if kind == "graph":
        resp = requests.get(f"{GRAPH}/me/mailboxSettings/automaticRepliesSetting", headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        d = resp.json()
        scheduled = d.get("status") == "scheduled"

        def ts(part):
            v = (d.get(part) or {}).get("dateTime")
            return dt.datetime.fromisoformat(v[:19]).replace(tzinfo=dt.timezone.utc).timestamp() if v and scheduled else 0
        return {"enabled": d.get("status") in ("alwaysEnabled", "scheduled"),
                "message": _strip(d.get("externalReplyMessage") or d.get("internalReplyMessage") or ""),
                "start": ts("scheduledStartDateTime"), "end": ts("scheduledEndDateTime"),
                "contacts_only": d.get("externalAudience") == "contactsOnly"}
    if kind == "google":
        resp = requests.get(f"{GMAIL}/users/me/settings/vacation", headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        d = resp.json()
        return {"enabled": d.get("enableAutoReply", False),
                "message": d.get("responseBodyPlainText") or _strip(d.get("responseBodyHtml", "")),
                "subject": d.get("responseSubject", ""),
                "start": int(d.get("startTime", 0)) / 1000, "end": int(d.get("endTime", 0)) / 1000,
                "contacts_only": d.get("restrictToContacts", False)}
    raise RuntimeError("This account's provider doesn't let other apps change automatic replies.")


def apply(acct, enabled, message, start=0, end=0, contacts_only=False, subject=""):
    kind = preset(acct["provider"]).get("autoreply")
    if kind == "graph":
        body = {"status": "disabled"}
        if enabled:
            body = {"status": "scheduled" if start and end else "alwaysEnabled",
                    "internalReplyMessage": message, "externalReplyMessage": message,
                    "externalAudience": "contactsOnly" if contacts_only else "all"}
            if start and end:
                fmt = lambda t: {"dateTime": dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                                 "timeZone": "UTC"}
                body["scheduledStartDateTime"] = fmt(start)
                body["scheduledEndDateTime"] = fmt(end)
        resp = requests.patch(f"{GRAPH}/me/mailboxSettings", json={"automaticRepliesSetting": body},
                              headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        return
    if kind == "google":
        body = {"enableAutoReply": bool(enabled), "responseBodyPlainText": message,
                "responseSubject": subject or "Automatic reply", "restrictToContacts": bool(contacts_only)}
        if start:
            body["startTime"] = str(int(start * 1000))
        if end:
            body["endTime"] = str(int(end * 1000))
        resp = requests.put(f"{GMAIL}/users/me/settings/vacation", json=body, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        return
    raise RuntimeError("This account's provider doesn't let other apps change automatic replies.")


def _strip(markup):
    from .mime import html_to_text
    return html_to_text(markup)


def now():
    return time.time()
