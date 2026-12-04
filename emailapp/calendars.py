"""Calendar syncing: Google Calendar, Outlook (Microsoft Graph), and CalDAV (Yahoo, iCloud, others).

EMail keeps events from a month ago to a year ahead on this PC. Changes you make in EMail
are sent to the server right away, then the calendar is read again.
"""

import datetime as dt
import time
import uuid
from urllib.parse import quote as urlquote

import requests

from . import oauth, store
from .dav import Dav
from .providers import preset

PAST_DAYS = 31
FUTURE_DAYS = 366
GRAPH = "https://graph.microsoft.com/v1.0"
GCAL = "https://www.googleapis.com/calendar/v3"


def kind(account_row):
    return preset(account_row["provider"]).get("calendar")


def _window():
    now = time.time()
    return now - PAST_DAYS * 86400, now + FUTURE_DAYS * 86400


def _iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text):
    if not text:
        return 0.0
    if len(text) == 10:
        return dt.datetime.strptime(text, "%Y-%m-%d").timestamp()  # all-day: local midnight
    text = text.replace("Z", "+00:00")
    if "." in text:
        head, tail = text.split(".", 1)
        frac = "".join(ch for ch in tail if ch.isdigit())[:6]
        zone = tail[len("".join(ch for ch in tail if ch.isdigit())):]
        text = f"{head}.{frac}{zone}"
    value = dt.datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.timestamp()


def _headers(acct):
    return {"Authorization": f"Bearer {oauth.access_token(acct, 'api')}"}


def _get(acct, url, params=None, extra_headers=None):
    h = _headers(acct)
    h.update(extra_headers or {})
    resp = requests.get(url, params=params, headers=h, timeout=60)
    if resp.status_code == 401:
        raise oauth.SignInNeeded("The calendar sign-in expired.")
    resp.raise_for_status()
    return resp.json()


def _save_calendar(account_id, remote_id, name, color="", can_write=True, is_default=False):
    row = store.q1("SELECT id FROM calendars WHERE account_id=? AND remote_id=?", (account_id, remote_id))
    if row:
        store.run("UPDATE calendars SET name=?, color=?, can_write=?, is_default=? WHERE id=?",
                  (name, color, int(can_write), int(is_default), row["id"]))
        return row["id"]
    return store.run("INSERT INTO calendars(account_id, remote_id, name, color, can_write, is_default) "
                     "VALUES (?,?,?,?,?,?)", (account_id, remote_id, name, color, int(can_write), int(is_default)))


def _replace_events(calendar_id, events):
    conn = store.connect()
    conn.execute("DELETE FROM events WHERE calendar_id=? AND dirty=0", (calendar_id,))
    conn.executemany(
        "INSERT INTO events(calendar_id, remote_id, etag, title, start, end, all_day, location, notes, "
        "reminder_minutes, organizer, attendees) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(calendar_id, e["remote_id"], e.get("etag", ""), e["title"], e["start"], e["end"], int(e["all_day"]),
          e.get("location", ""), e.get("notes", ""), e.get("reminder", 15), e.get("organizer", ""),
          e.get("attendees", "")) for e in events])
    conn.commit()


# ----------------------------------------------------------------- sync

def sync(acct):
    k = kind(acct)
    if k == "google":
        _sync_google(acct)
    elif k == "graph":
        _sync_graph(acct)
    elif k == "caldav":
        _sync_caldav(acct)


def _sync_google(acct):
    start, end = _window()
    data = _get(acct, f"{GCAL}/users/me/calendarList")
    keep = []
    for cal in data.get("items", []):
        cal_id = _save_calendar(acct["id"], cal["id"], cal.get("summaryOverride") or cal.get("summary", ""),
                                cal.get("backgroundColor", ""), cal.get("accessRole") in ("owner", "writer"),
                                cal.get("primary", False))
        keep.append(cal_id)
        events, page = [], None
        while True:
            params = {"timeMin": _iso(start), "timeMax": _iso(end), "singleEvents": "true",
                      "maxResults": 2500, "orderBy": "startTime"}
            if page:
                params["pageToken"] = page
            got = _get(acct, f"{GCAL}/calendars/{urlquote(cal['id'], safe='')}/events", params)
            for e in got.get("items", []):
                if e.get("status") == "cancelled":
                    continue
                s, en = e.get("start", {}), e.get("end", {})
                all_day = "date" in s
                reminders = e.get("reminders", {})
                minutes = 15
                if not reminders.get("useDefault", True) and reminders.get("overrides"):
                    minutes = reminders["overrides"][0].get("minutes", 15)
                events.append({
                    "remote_id": e["id"], "etag": e.get("etag", ""), "title": e.get("summary", "(No title)"),
                    "start": _parse_iso(s.get("date") or s.get("dateTime")),
                    "end": _parse_iso(en.get("date") or en.get("dateTime")), "all_day": all_day,
                    "location": e.get("location", ""), "notes": e.get("description", ""), "reminder": minutes,
                    "organizer": (e.get("organizer") or {}).get("email", ""),
                    "attendees": ", ".join(a.get("email", "") for a in e.get("attendees", [])),
                })
            page = got.get("nextPageToken")
            if not page:
                break
        _replace_events(cal_id, events)
    _drop_missing(acct["id"], keep)


def _sync_graph(acct):
    start, end = _window()
    data = _get(acct, f"{GRAPH}/me/calendars")
    keep = []
    for cal in data.get("value", []):
        cal_id = _save_calendar(acct["id"], cal["id"], cal.get("name", ""), cal.get("hexColor", ""),
                                cal.get("canEdit", True), cal.get("isDefaultCalendar", False))
        keep.append(cal_id)
        events = []
        url = f"{GRAPH}/me/calendars/{cal['id']}/calendarView"
        params = {"startDateTime": _iso(start), "endDateTime": _iso(end), "$top": 500}
        while url:
            got = _get(acct, url, params, {"Prefer": 'outlook.timezone="UTC"'})
            params = None
            for e in got.get("value", []):
                if e.get("isCancelled"):
                    continue
                all_day = e.get("isAllDay", False)
                s = e["start"]["dateTime"][:10] if all_day else e["start"]["dateTime"] + "Z"
                en = e["end"]["dateTime"][:10] if all_day else e["end"]["dateTime"] + "Z"
                events.append({
                    "remote_id": e["id"], "etag": e.get("@odata.etag", ""), "title": e.get("subject") or "(No title)",
                    "start": _parse_iso(s), "end": _parse_iso(en), "all_day": all_day,
                    "location": (e.get("location") or {}).get("displayName", ""),
                    "notes": e.get("bodyPreview", ""),
                    "reminder": e.get("reminderMinutesBeforeStart", 15) if e.get("isReminderOn", True) else -1,
                    "organizer": ((e.get("organizer") or {}).get("emailAddress") or {}).get("address", ""),
                    "attendees": ", ".join(((a.get("emailAddress") or {}).get("address", ""))
                                           for a in e.get("attendees", [])),
                })
            url = got.get("@odata.nextLink")
        _replace_events(cal_id, events)
    _drop_missing(acct["id"], keep)


def _dav(acct):
    url = acct["caldav_url"] or preset(acct["provider"]).get("caldav_url")
    if not url:
        return None
    if acct["auth"] == "oauth_yahoo":
        return Dav(url, acct["username"] or acct["email"], bearer=oauth.access_token(acct, "api"))
    return Dav(url, acct["username"] or acct["email"], oauth.password(acct["id"]))


def _sync_caldav(acct):
    import icalendar
    import recurring_ical_events

    client = _dav(acct)
    if client is None:
        return
    home = client.home("cal")
    if not home:
        return
    start, end = _window()
    keep = []
    for i, col in enumerate(client.collections(home, "cal")):
        cal_id = _save_calendar(acct["id"], col["url"], col["name"], col["color"], True, i == 0)
        keep.append(cal_id)
        objects = client.calendar_objects(col["url"], _iso(start).replace("-", "").replace(":", ""),
                                          _iso(end).replace("-", "").replace(":", ""))
        events = []
        for obj in objects:
            try:
                cal = icalendar.Calendar.from_ical(obj["data"])
                occurrences = recurring_ical_events.of(cal).between(
                    dt.datetime.fromtimestamp(start), dt.datetime.fromtimestamp(end))
            except Exception:
                continue
            for ev in occurrences:
                s = ev.get("DTSTART").dt
                en = ev.get("DTEND").dt if ev.get("DTEND") else s
                all_day = not isinstance(s, dt.datetime)
                to_ts = (lambda d: dt.datetime(d.year, d.month, d.day).timestamp()) if all_day else \
                    (lambda d: d.timestamp() if d.tzinfo else d.replace(tzinfo=None).timestamp())
                events.append({
                    "remote_id": obj["href"], "etag": obj["etag"], "title": str(ev.get("SUMMARY", "(No title)")),
                    "start": to_ts(s), "end": to_ts(en), "all_day": all_day,
                    "location": str(ev.get("LOCATION", "")), "notes": str(ev.get("DESCRIPTION", "")),
                    "organizer": str(ev.get("ORGANIZER", "")).replace("mailto:", ""),
                })
        _replace_events(cal_id, events)
    _drop_missing(acct["id"], keep)


def _drop_missing(account_id, keep):
    for row in store.q("SELECT id FROM calendars WHERE account_id=?", (account_id,)):
        if row["id"] not in keep:
            store.run("DELETE FROM calendars WHERE id=?", (row["id"],))


# ------------------------------------------------------------- changing

def save_event(event):
    """Creates or updates an event on its server. event is a dict with calendar_id, title, start, end,
    all_day, location, notes, reminder and, when editing, remote_id/etag."""
    cal = store.q1("SELECT * FROM calendars WHERE id=?", (event["calendar_id"],))
    acct = store.account(cal["account_id"])
    k = kind(acct)
    if k == "google":
        body = {"summary": event["title"], "location": event.get("location", ""),
                "description": event.get("notes", "")}
        if event["all_day"]:
            body["start"] = {"date": time.strftime("%Y-%m-%d", time.localtime(event["start"]))}
            body["end"] = {"date": time.strftime("%Y-%m-%d", time.localtime(max(event["end"], event["start"] + 86400)))}
        else:
            body["start"] = {"dateTime": _iso(event["start"])}
            body["end"] = {"dateTime": _iso(event["end"])}
        if event.get("reminder", 15) >= 0:
            body["reminders"] = {"useDefault": False,
                                 "overrides": [{"method": "popup", "minutes": int(event.get("reminder", 15))}]}
        base = f"{GCAL}/calendars/{urlquote(cal['remote_id'], safe='')}/events"
        if event.get("remote_id"):
            resp = requests.patch(f"{base}/{event['remote_id']}", json=body, headers=_headers(acct), timeout=60)
        else:
            resp = requests.post(base, json=body, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
    elif k == "graph":
        body = {"subject": event["title"], "location": {"displayName": event.get("location", "")},
                "body": {"contentType": "text", "content": event.get("notes", "")},
                "isAllDay": bool(event["all_day"]),
                "isReminderOn": event.get("reminder", 15) >= 0,
                "reminderMinutesBeforeStart": max(0, int(event.get("reminder", 15)))}
        if event["all_day"]:
            s = time.strftime("%Y-%m-%dT00:00:00", time.localtime(event["start"]))
            e = time.strftime("%Y-%m-%dT00:00:00", time.localtime(max(event["end"], event["start"] + 86400)))
            # All-day events are whole dates; Graph wants them as midnight in a named zone.
            body["start"] = {"dateTime": s, "timeZone": "UTC"}
            body["end"] = {"dateTime": e, "timeZone": "UTC"}
        else:
            body["start"] = {"dateTime": _iso(event["start"])[:-1], "timeZone": "UTC"}
            body["end"] = {"dateTime": _iso(event["end"])[:-1], "timeZone": "UTC"}
        if event.get("remote_id"):
            resp = requests.patch(f"{GRAPH}/me/events/{event['remote_id']}", json=body, headers=_headers(acct), timeout=60)
        else:
            resp = requests.post(f"{GRAPH}/me/calendars/{cal['remote_id']}/events", json=body,
                                 headers=_headers(acct), timeout=60)
        resp.raise_for_status()
    elif k == "caldav":
        import icalendar
        client = _dav(acct)
        ical = icalendar.Calendar()
        ical.add("prodid", "-//EMail for Windows//EN")
        ical.add("version", "2.0")
        ev = icalendar.Event()
        uid = event.get("uid") or str(uuid.uuid4())
        ev.add("uid", uid)
        ev.add("summary", event["title"])
        ev.add("dtstamp", dt.datetime.now(dt.timezone.utc))
        if event["all_day"]:
            ev.add("dtstart", dt.date.fromtimestamp(event["start"]))
            ev.add("dtend", dt.date.fromtimestamp(max(event["end"], event["start"] + 86400)))
        else:
            ev.add("dtstart", dt.datetime.fromtimestamp(event["start"], dt.timezone.utc))
            ev.add("dtend", dt.datetime.fromtimestamp(event["end"], dt.timezone.utc))
        if event.get("location"):
            ev.add("location", event["location"])
        if event.get("notes"):
            ev.add("description", event["notes"])
        if event.get("reminder", 15) >= 0:
            alarm = icalendar.Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", event["title"])
            alarm.add("trigger", dt.timedelta(minutes=-int(event.get("reminder", 15))))
            ev.add_component(alarm)
        ical.add_component(ev)
        url = event.get("remote_id") or cal["remote_id"].rstrip("/") + f"/{uid}.ics"
        client.put(url, ical.to_ical(), "text/calendar; charset=utf-8", event.get("etag") or None)
    sync(acct)


def delete_event(event_row):
    cal = store.q1("SELECT * FROM calendars WHERE id=?", (event_row["calendar_id"],))
    acct = store.account(cal["account_id"])
    k = kind(acct)
    if k == "google":
        resp = requests.delete(f"{GCAL}/calendars/{urlquote(cal['remote_id'], safe='')}/events/{event_row['remote_id']}",
                               headers=_headers(acct), timeout=60)
        if resp.status_code not in (200, 204, 404, 410):
            resp.raise_for_status()
    elif k == "graph":
        resp = requests.delete(f"{GRAPH}/me/events/{event_row['remote_id']}", headers=_headers(acct), timeout=60)
        if resp.status_code not in (200, 204, 404):
            resp.raise_for_status()
    elif k == "caldav":
        _dav(acct).delete(event_row["remote_id"])
    store.run("DELETE FROM events WHERE id=?", (event_row["id"],))
    sync(acct)


def events_between(start, end):
    return store.q(
        "SELECT e.*, c.name AS calendar_name, c.account_id FROM events e JOIN calendars c ON c.id=e.calendar_id "
        "WHERE e.deleted=0 AND e.end > ? AND e.start < ? ORDER BY e.all_day DESC, e.start", (start, end))
