"""People: contacts from Google, Outlook (Microsoft Graph) and CardDAV (Yahoo, iCloud, others),
plus contacts kept only on this PC (account 0). Also used to fill in addresses as you type."""

import uuid

import requests

from . import oauth, store
from .dav import Dav
from .providers import preset

GRAPH = "https://graph.microsoft.com/v1.0"
PEOPLE = "https://people.googleapis.com/v1"
GOOGLE_FIELDS = "names,emailAddresses,phoneNumbers,organizations,addresses,biographies,birthdays"
FIELDS = ("name", "email", "email2", "phone", "mobile", "company", "address", "notes", "birthday")


def kind(acct):
    return preset(acct["provider"]).get("contacts")


def _headers(acct):
    return {"Authorization": f"Bearer {oauth.access_token(acct, 'api')}"}


def _replace(account_id, people):
    conn = store.connect()
    conn.execute("DELETE FROM contacts WHERE account_id=? AND dirty=0", (account_id,))
    conn.executemany(
        "INSERT INTO contacts(account_id, remote_id, etag, name, email, email2, phone, mobile, company, address, "
        "notes, birthday) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(account_id, p["remote_id"], p.get("etag", "")) + tuple(p.get(f, "") for f in FIELDS) for p in people])
    conn.commit()


def sync(acct):
    k = kind(acct)
    if k == "google":
        _replace(acct["id"], _google_list(acct))
    elif k == "graph":
        _replace(acct["id"], _graph_list(acct))
    elif k == "carddav":
        people = _carddav_list(acct)
        if people is not None:
            _replace(acct["id"], people)


# ---------------------------------------------------------------- Google

def _google_list(acct):
    out, page = [], None
    while True:
        params = {"personFields": GOOGLE_FIELDS, "pageSize": 1000}
        if page:
            params["pageToken"] = page
        resp = requests.get(f"{PEOPLE}/people/me/connections", params=params, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        data = resp.json()
        for p in data.get("connections", []):
            emails = [e.get("value", "") for e in p.get("emailAddresses", [])]
            phones = p.get("phoneNumbers", [])
            mobile = next((x.get("value", "") for x in phones if x.get("type") == "mobile"), "")
            phone = next((x.get("value", "") for x in phones if x.get("type") != "mobile"), "")
            bday = (p.get("birthdays") or [{}])[0].get("date") or {}
            out.append({
                "remote_id": p["resourceName"], "etag": p.get("etag", ""),
                "name": (p.get("names") or [{}])[0].get("displayName", ""),
                "email": emails[0] if emails else "", "email2": emails[1] if len(emails) > 1 else "",
                "phone": phone, "mobile": mobile,
                "company": (p.get("organizations") or [{}])[0].get("name", ""),
                "address": (p.get("addresses") or [{}])[0].get("formattedValue", ""),
                "notes": (p.get("biographies") or [{}])[0].get("value", ""),
                "birthday": "-".join(str(bday[k]).zfill(2) for k in ("year", "month", "day") if k in bday),
            })
        page = data.get("nextPageToken")
        if not page:
            return out


def _google_body(c):
    body = {"names": [{"unstructuredName": c["name"]}] if c["name"] else [],
            "emailAddresses": [{"value": e} for e in (c["email"], c["email2"]) if e],
            "phoneNumbers": ([{"value": c["phone"], "type": "home"}] if c["phone"] else []) +
                            ([{"value": c["mobile"], "type": "mobile"}] if c["mobile"] else []),
            "organizations": [{"name": c["company"]}] if c["company"] else [],
            "addresses": [{"formattedValue": c["address"]}] if c["address"] else [],
            "biographies": [{"value": c["notes"]}] if c["notes"] else []}
    return body


# ----------------------------------------------------------------- Graph

def _graph_list(acct):
    out = []
    url = f"{GRAPH}/me/contacts"
    params = {"$top": 500}
    while url:
        resp = requests.get(url, params=params, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
        data = resp.json()
        params = None
        for p in data.get("value", []):
            emails = [e.get("address", "") for e in p.get("emailAddresses", [])]
            addr = p.get("homeAddress") or p.get("businessAddress") or {}
            out.append({
                "remote_id": p["id"], "etag": p.get("@odata.etag", ""), "name": p.get("displayName", ""),
                "email": emails[0] if emails else "", "email2": emails[1] if len(emails) > 1 else "",
                "phone": (p.get("homePhones") or p.get("businessPhones") or [""])[0],
                "mobile": p.get("mobilePhone") or "", "company": p.get("companyName") or "",
                "address": ", ".join(v for v in (addr.get("street"), addr.get("city"), addr.get("state"),
                                                 addr.get("postalCode"), addr.get("countryOrRegion")) if v),
                "notes": p.get("personalNotes") or "", "birthday": (p.get("birthday") or "")[:10],
            })
        url = data.get("@odata.nextLink")
    return out


def _graph_body(c):
    parts = c["name"].split(" ", 1)
    return {"givenName": parts[0], "surname": parts[1] if len(parts) > 1 else "", "displayName": c["name"],
            "emailAddresses": [{"address": e, "name": c["name"]} for e in (c["email"], c["email2"]) if e],
            "homePhones": [c["phone"]] if c["phone"] else [], "mobilePhone": c["mobile"] or None,
            "companyName": c["company"] or None, "personalNotes": c["notes"] or "",
            "homeAddress": {"street": c["address"]} if c["address"] else {}}


# --------------------------------------------------------------- CardDAV

def _dav(acct):
    url = acct["carddav_url"] or preset(acct["provider"]).get("carddav_url")
    if not url:
        return None
    if acct["auth"] == "oauth_yahoo":
        return Dav(url, acct["username"] or acct["email"], bearer=oauth.access_token(acct, "api"))
    return Dav(url, acct["username"] or acct["email"], oauth.password(acct["id"]))


def _carddav_list(acct):
    import vobject

    client = _dav(acct)
    if client is None:
        return None
    home = client.home("card")
    if not home:
        return None
    out = []
    for book in client.collections(home, "card"):
        for obj in client.address_objects(book["url"]):
            try:
                card = vobject.readOne(obj["data"])
            except Exception:
                continue
            emails = [e.value for e in card.contents.get("email", [])]
            tels = card.contents.get("tel", [])
            mobile = next((t.value for t in tels if "CELL" in str(t.params.get("TYPE", "")).upper()), "")
            phone = next((t.value for t in tels if t.value != mobile), "")
            org = card.contents.get("org", [None])[0]
            adr = card.contents.get("adr", [None])[0]
            out.append({
                "remote_id": obj["href"], "etag": obj["etag"],
                "name": card.fn.value if hasattr(card, "fn") else "",
                "email": emails[0] if emails else "", "email2": emails[1] if len(emails) > 1 else "",
                "phone": phone, "mobile": mobile,
                "company": (org.value[0] if org and isinstance(org.value, list) and org.value else ""),
                "address": str(adr.value).replace("\n", ", ").strip(", ") if adr else "",
                "notes": card.note.value if hasattr(card, "note") else "",
                "birthday": card.bday.value if hasattr(card, "bday") else "",
                "_book": book["url"],
            })
    return out


def _vcard(c, uid):
    import vobject

    card = vobject.vCard()
    card.add("uid").value = uid
    card.add("fn").value = c["name"] or c["email"]
    parts = (c["name"] or "").split(" ", 1)
    card.add("n").value = vobject.vcard.Name(family=parts[1] if len(parts) > 1 else "", given=parts[0])
    for e in (c["email"], c["email2"]):
        if e:
            card.add("email").value = e
    if c["phone"]:
        card.add("tel").value = c["phone"]
    if c["mobile"]:
        tel = card.add("tel")
        tel.value = c["mobile"]
        tel.type_param = "CELL"
    if c["company"]:
        card.add("org").value = [c["company"]]
    if c["notes"]:
        card.add("note").value = c["notes"]
    return card.serialize()


# ------------------------------------------------------------- changing

def save(contact):
    """contact is a dict with id (0 for new), account_id and FIELDS. account_id 0 means on this PC only."""
    account_id = contact.get("account_id") or 0
    if not account_id:
        if contact.get("id"):
            sets = ", ".join(f"{f}=?" for f in FIELDS)
            store.run(f"UPDATE contacts SET {sets} WHERE id=?", tuple(contact.get(f, "") for f in FIELDS) + (contact["id"],))
        else:
            store.run(f"INSERT INTO contacts(account_id, {', '.join(FIELDS)}) VALUES (0, {', '.join('?' for _ in FIELDS)})",
                      tuple(contact.get(f, "") for f in FIELDS))
        return
    acct = store.account(account_id)
    k = kind(acct)
    remote_id = contact.get("remote_id")
    if k == "google":
        body = _google_body(contact)
        if remote_id:
            body["etag"] = contact.get("etag", "")
            resp = requests.patch(f"{PEOPLE}/{remote_id}:updateContact",
                                  params={"updatePersonFields": "names,emailAddresses,phoneNumbers,organizations,addresses,biographies"},
                                  json=body, headers=_headers(acct), timeout=60)
        else:
            resp = requests.post(f"{PEOPLE}/people:createContact", json=body, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
    elif k == "graph":
        body = _graph_body(contact)
        if remote_id:
            resp = requests.patch(f"{GRAPH}/me/contacts/{remote_id}", json=body, headers=_headers(acct), timeout=60)
        else:
            resp = requests.post(f"{GRAPH}/me/contacts", json=body, headers=_headers(acct), timeout=60)
        resp.raise_for_status()
    elif k == "carddav":
        client = _dav(acct)
        uid = str(uuid.uuid4())
        if remote_id:
            url = remote_id
        else:
            home = client.home("card")
            books = client.collections(home, "card") if home else []
            if not books:
                raise RuntimeError("This account has no address book EMail can write to.")
            url = books[0]["url"].rstrip("/") + f"/{uid}.vcf"
        client.put(url, _vcard(contact, uid), "text/vcard; charset=utf-8", contact.get("etag") or None)
    sync(acct)


def delete(contact_row):
    account_id = contact_row["account_id"]
    if account_id:
        acct = store.account(account_id)
        k = kind(acct)
        if k == "google":
            requests.delete(f"{PEOPLE}/{contact_row['remote_id']}:deleteContact", headers=_headers(acct),
                            timeout=60).raise_for_status()
        elif k == "graph":
            requests.delete(f"{GRAPH}/me/contacts/{contact_row['remote_id']}", headers=_headers(acct),
                            timeout=60).raise_for_status()
        elif k == "carddav":
            _dav(acct).delete(contact_row["remote_id"])
    store.run("DELETE FROM contacts WHERE id=?", (contact_row["id"],))


def all_contacts(text=""):
    like = f"%{text.lower()}%"
    return store.q("SELECT * FROM contacts WHERE deleted=0 AND (lower(name) LIKE ? OR lower(email) LIKE ? OR "
                   "lower(company) LIKE ?) ORDER BY CASE WHEN name='' THEN email ELSE lower(name) END", (like, like, like))


def suggestions():
    """Names and addresses for the To, Cc and Bcc boxes: contacts plus everyone you've had mail from."""
    seen, out = set(), []
    for c in store.q("SELECT name, email, email2 FROM contacts WHERE deleted=0"):
        for e in (c["email"], c["email2"]):
            if e and e.lower() not in seen:
                seen.add(e.lower())
                out.append(f"{c['name']} <{e}>" if c["name"] else e)
    for m in store.q("SELECT sender_name, sender_email, COUNT(*) AS n FROM messages WHERE sender_email<>'' "
                     "GROUP BY lower(sender_email) ORDER BY n DESC LIMIT 3000"):
        if m["sender_email"].lower() not in seen:
            seen.add(m["sender_email"].lower())
            out.append(f"{m['sender_name']} <{m['sender_email']}>" if m["sender_name"] else m["sender_email"])
    return out
