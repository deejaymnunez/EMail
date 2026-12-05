"""Talking to mail servers: IMAP for reading, SMTP for sending."""

import base64
import imaplib
import re
import smtplib
import socket
import ssl
import time
from email.parser import BytesHeaderParser

from . import mime, oauth, store

imaplib._MAXLINE = 10_000_000

HEADER_FIELDS = ("FROM TO CC REPLY-TO SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES CONTENT-TYPE "
                 "LIST-UNSUBSCRIBE LIST-ID PRECEDENCE AUTO-SUBMITTED")
FIRST_SYNC_LIMIT = {"inbox": 2000, "sent": 500, "drafts": 200, "other": 500, "trash": 200, "junk": 200,
                    "archive": 500, "all": 0}
ROLE_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk",
              "\\archive": "archive", "\\all": "all", "\\flagged": "flagged_server"}
ROLE_NAMES = {
    "sent": ("sent", "sent items", "sent mail", "sent messages", "[gmail]/sent mail"),
    "drafts": ("drafts", "draft", "[gmail]/drafts"),
    "trash": ("trash", "deleted items", "deleted messages", "deleted", "bin", "[gmail]/trash", "[gmail]/bin"),
    "junk": ("junk", "junk email", "junk e-mail", "spam", "bulk", "bulk mail", "[gmail]/spam"),
    "archive": ("archive", "archives"),
}


class MailError(Exception):
    """A problem worth telling the person about, already in plain words."""


# ----------------------------------------------------------- folder names

def imap_utf7_decode(name):
    def repl(m):
        chunk = m.group(1)
        if chunk == "":
            return "&"
        b64 = chunk.replace(",", "/")
        b64 += "=" * (-len(b64) % 4)
        return base64.b64decode(b64).decode("utf-16-be")
    return re.sub(r"&([^-]*)-", repl, name)


def imap_utf7_encode(name):
    out, buf = [], []

    def flush():
        if buf:
            data = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(data).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()
    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


LIST_RE = re.compile(r'\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:\\.|[^"])*"|NIL)\s+(?P<name>.+)$')


def parse_list_line(line):
    if isinstance(line, tuple):  # name sent as a literal
        head, literal = line
        line = head.decode("utf-8", "replace")
        name = literal.decode("utf-8", "replace")
        m = LIST_RE.match(line.rsplit("{", 1)[0].strip() + ' ""')
        if not m:
            return None
        flags, delim = m.group("flags"), m.group("delim")
    else:
        line = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        m = LIST_RE.match(line)
        if not m:
            return None
        flags, delim, name = m.group("flags"), m.group("delim"), m.group("name").strip()
        if name.startswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    delim = "" if delim == "NIL" else delim.strip('"').replace("\\\\", "\\")
    return {"flags": [f.lower() for f in flags.split()], "delimiter": delim or "/", "path": name}


def role_for(path, flags):
    if path.upper() == "INBOX":
        return "inbox"
    for flag in flags:
        if flag in ROLE_FLAGS:
            return ROLE_FLAGS[flag]
    lowered = imap_utf7_decode(path).lower()
    for role, names in ROLE_NAMES.items():
        if lowered in names or lowered.split("/")[-1] in names or lowered.split(".")[-1] in names:
            return role
    return "other"


# ------------------------------------------------------------ connection

class AccountClient:
    """One account's connection to its mail server. Used from one worker thread only."""

    def __init__(self, account_id):
        self.account_id = account_id
        self.imap = None
        self.selected = None
        self.capabilities = set()
        self.connected_at = 0

    @property
    def account(self):
        return store.account(self.account_id)

    def close(self):
        if self.imap is not None:
            try:
                self.imap.logout()
            except Exception:
                pass
        self.imap = None
        self.selected = None

    def _auth_string(self, user, token):
        return f"user={user}\x01auth=Bearer {token}\x01\x01".encode()

    def connect(self):
        acct = self.account
        if self.imap is not None and acct and acct["auth"].startswith("oauth") and \
                time.time() - self.connected_at > 40 * 60:
            # Sign-in tokens last about an hour; Microsoft ends the session when one runs out. Start fresh first.
            self.close()
        if self.imap is not None:
            try:
                self.imap.noop()
                return self.imap
            except Exception:
                self.close()
        acct = self.account
        if acct["provider"] == "local":
            raise MailError("This account is kept on this PC only.")
        try:
            imap = imaplib.IMAP4_SSL(acct["imap_host"], acct["imap_port"] or 993, timeout=60,
                                     ssl_context=ssl.create_default_context())
        except (OSError, socket.timeout) as exc:
            raise MailError(f"Couldn't reach {acct['imap_host']}. Check your internet connection. ({exc})") from exc
        user = acct["username"] or acct["email"]
        try:
            if acct["auth"] in ("oauth_google", "oauth_microsoft", "oauth_yahoo"):
                token = oauth.access_token(acct, "mail")
                imap.authenticate("XOAUTH2", lambda _: self._auth_string(user, token))
            else:
                imap.login(user, oauth.password(self.account_id))
        except imaplib.IMAP4.error as exc:
            text = str(exc)
            if acct["auth"] == "password":
                raise MailError(f"{acct['email']}: the server didn't accept the password. "
                                "If this is Yahoo or iCloud, make sure you used an app password. "
                                f"Server said: {text}") from exc
            raise oauth.SignInNeeded(f"{acct['email']}: the sign-in was refused ({text}).") from exc
        self.imap = imap
        self.connected_at = time.time()
        try:
            typ, data = imap.capability()
            self.capabilities = set(data[0].decode().upper().split()) if data and data[0] else set()
        except Exception:
            self.capabilities = set()
        if "ID" in self.capabilities:  # some servers (Yahoo, 163) like to be told who is connecting
            try:
                imap._simple_command("ID", '("name" "EMail" "version" "26.0")')
            except Exception:
                pass
        return imap

    def _check(self, result, what):
        typ, data = result
        if typ != "OK":
            detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else data
            raise MailError(f"The server couldn't {what}: {detail}")
        return data

    def select(self, path, readonly=False):
        imap = self.connect()
        if self.selected == (path, readonly):
            return
        self._check(imap.select(quote(path), readonly=readonly), f"open the folder {imap_utf7_decode(path)}")
        self.selected = (path, readonly)

    # ------------------------------------------------------------ folders

    def sync_folders(self):
        imap = self.connect()
        data = self._check(imap.list(), "list your folders")
        seen_paths = set()
        for line in data:
            if line is None:
                continue
            info = parse_list_line(line)
            if not info:
                continue
            path = info["path"]
            seen_paths.add(path)
            selectable = 0 if ("\\noselect" in info["flags"] or "\\nonexistent" in info["flags"]) else 1
            delim = info["delimiter"]
            parent = path.rsplit(delim, 1)[0] if delim and delim in path else ""
            name = imap_utf7_decode(path.rsplit(delim, 1)[-1] if delim and delim in path else path)
            if path.upper() == "INBOX":
                name = "Inbox"
            role = role_for(path, info["flags"])
            existing = store.q1("SELECT id FROM folders WHERE account_id=? AND path=?", (self.account_id, path))
            if existing:
                store.run("UPDATE folders SET name=?, parent_path=?, delimiter=?, role=?, selectable=? WHERE id=?",
                          (name, parent, delim, role, selectable, existing["id"]))
            else:
                store.run("INSERT INTO folders(account_id, path, name, parent_path, delimiter, role, selectable) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)", (self.account_id, path, name, parent, delim, role, selectable))
        for row in store.folders(self.account_id):
            if row["path"] not in seen_paths:
                store.run("DELETE FROM folders WHERE id=?", (row["id"],))
        # Only one folder per special role (the first wins), so "Sent" always means one place.
        for role in ("sent", "drafts", "trash", "junk", "archive", "all"):
            rows = store.q("SELECT id FROM folders WHERE account_id=? AND role=? ORDER BY "
                           "CASE WHEN path LIKE '[Gmail]%' THEN 0 ELSE 1 END, id", (self.account_id, role))
            for extra in rows[1:]:
                store.run("UPDATE folders SET role='other' WHERE id=?", (extra["id"],))

    def create_folder(self, name, parent_path=""):
        imap = self.connect()
        delim = "/"
        row = store.q1("SELECT delimiter FROM folders WHERE account_id=? LIMIT 1", (self.account_id,))
        if row:
            delim = row["delimiter"] or "/"
        path = (parent_path + delim if parent_path else "") + imap_utf7_encode(name)
        self._check(imap.create(quote(path)), f"create the folder {name}")
        try:
            imap.subscribe(quote(path))
        except Exception:
            pass
        self.sync_folders()

    def rename_folder(self, folder_row, new_name):
        imap = self.connect()
        parent = folder_row["parent_path"]
        new_path = (parent + folder_row["delimiter"] if parent else "") + imap_utf7_encode(new_name)
        if self.selected and self.selected[0] == folder_row["path"]:
            imap.close()
            self.selected = None
        self._check(imap.rename(quote(folder_row["path"]), quote(new_path)), "rename the folder")
        self.sync_folders()

    def delete_folder(self, folder_row):
        imap = self.connect()
        if self.selected and self.selected[0] == folder_row["path"]:
            imap.close()
            self.selected = None
        self._check(imap.delete(quote(folder_row["path"])), "delete the folder")
        self.sync_folders()

    # ----------------------------------------------------------- messages

    def _fetch(self, uid_set, items):
        imap = self.imap
        typ, data = imap.uid("FETCH", uid_set, items)
        if typ != "OK":
            raise MailError("The server couldn't send the messages.")
        results = []
        current = None
        for part in data:
            if isinstance(part, tuple):
                meta = part[0].decode("utf-8", "replace")
                if re.match(r"^\d+ \(", meta):
                    current = {"meta": meta, "literals": [part[1]]}
                    results.append(current)
                elif current is not None:
                    current["meta"] += " " + meta
                    current["literals"].append(part[1])
            elif isinstance(part, bytes):
                text = part.decode("utf-8", "replace")
                if re.match(r"^\d+ \(", text):
                    current = {"meta": text, "literals": []}
                    results.append(current)
                elif current is not None:
                    current["meta"] += " " + text
        for item in results:
            m = re.search(r"UID (\d+)", item["meta"])
            item["uid"] = int(m.group(1)) if m else None
            m = re.search(r"FLAGS \(([^)]*)\)", item["meta"])
            item["flags"] = set(m.group(1).lower().split()) if m else None
            m = re.search(r"RFC822\.SIZE (\d+)", item["meta"])
            item["size"] = int(m.group(1)) if m else 0
            m = re.search(r'INTERNALDATE "([^"]+)"', item["meta"])
            item["internaldate"] = m.group(1) if m else None
        return [r for r in results if r["uid"] is not None]

    def _search(self, *criteria):
        typ, data = self.imap.uid("SEARCH", *criteria)
        if typ != "OK":
            return []
        return [int(x) for x in b" ".join(d for d in data if d).split()]

    def sync_folder(self, folder_row, full_flags=True):
        """Brings one folder up to date. Returns the ids of new messages."""
        folder_id = folder_row["id"]
        role = folder_row["role"]
        self.select(folder_row["path"], readonly=True)
        uidvalidity = int((self.imap.response("UIDVALIDITY")[1] or [b"0"])[0] or 0)
        if folder_row["uidvalidity"] and uidvalidity and uidvalidity != folder_row["uidvalidity"]:
            store.run("DELETE FROM messages WHERE folder_id=?", (folder_id,))
            store.run("UPDATE folders SET last_uid=0 WHERE id=?", (folder_id,))
            folder_row = store.folder(folder_id)
        store.run("UPDATE folders SET uidvalidity=? WHERE id=?", (uidvalidity, folder_id))
        last_uid = folder_row["last_uid"] or 0
        if last_uid:
            new_uids = [u for u in self._search("UID", f"{last_uid + 1}:*") if u > last_uid]
        else:
            limit = FIRST_SYNC_LIMIT.get(role, 500)
            all_uids = self._search("ALL")
            new_uids = all_uids[-limit:] if limit else []
        new_ids = self._store_headers(folder_row, new_uids)
        if new_uids:
            store.run("UPDATE folders SET last_uid=? WHERE id=?", (max(new_uids + [last_uid]), folder_id))
        if full_flags:
            self._refresh_flags(folder_row)
        return new_ids

    def _store_headers(self, folder_row, uids):
        new_ids = []
        parser = BytesHeaderParser()
        for start in range(0, len(uids), 200):
            chunk = uids[start:start + 200]
            uid_set = ",".join(str(u) for u in chunk)
            items = f"(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])"
            for item in self._fetch(uid_set, items):
                raw_headers = item["literals"][0] if item["literals"] else b""
                headers = parser.parsebytes(raw_headers)
                new_id = self._insert_header(folder_row, item, headers)
                if new_id:
                    new_ids.append(new_id)
        return new_ids

    def _insert_header(self, folder_row, item, headers):
        senders = mime.addresses(headers.get("From"))
        name, addr = senders[0] if senders else ("", "")
        subject = mime.decode(headers.get("Subject"))
        message_id = (headers.get("Message-ID") or "").strip()
        in_reply_to = (headers.get("In-Reply-To") or "").strip()
        refs = " ".join((headers.get("References") or "").split())
        flags = item["flags"] or set()
        ctype = (headers.get("Content-Type") or "").lower()
        bulk = mime.is_bulk(headers)
        remembered = store.sender_focus(addr)
        focused = remembered if remembered is not None else not bulk
        date = mime.parse_date(headers.get("Date")) or time.time()
        cur = store.connect().execute(
            "INSERT OR IGNORE INTO messages(account_id, folder_id, uid, message_id, in_reply_to, refs, thread_key, "
            "subject, sender_name, sender_email, to_addrs, cc_addrs, reply_to, date, seen, flagged, answered, "
            "has_attachments, bulk, focused, size) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.account_id, folder_row["id"], item["uid"], message_id, in_reply_to, refs,
             mime.thread_key(message_id, in_reply_to, refs, subject), subject, name, addr,
             mime.format_addresses(mime.addresses(headers.get("To"))),
             mime.format_addresses(mime.addresses(headers.get("Cc"))),
             mime.format_addresses(mime.addresses(headers.get("Reply-To"))),
             date, int("\\seen" in flags), int("\\flagged" in flags), int("\\answered" in flags),
             int("multipart/mixed" in ctype or "multipart/report" in ctype), int(bulk), int(focused), item["size"]))
        store.connect().commit()
        return cur.lastrowid if cur.rowcount else None

    def _refresh_flags(self, folder_row):
        rows = store.q("SELECT id, uid, seen, flagged, answered FROM messages WHERE folder_id=?", (folder_row["id"],))
        if not rows:
            return
        local = {r["uid"]: r for r in rows}
        low = min(local)
        server = {}
        for item in self._fetch(f"{low}:*", "(UID FLAGS)"):
            server[item["uid"]] = item["flags"] or set()
        updates, gone = [], []
        for uid, row in local.items():
            if uid not in server:
                gone.append((row["id"],))
                continue
            flags = server[uid]
            seen, flagged, answered = int("\\seen" in flags), int("\\flagged" in flags), int("\\answered" in flags)
            if (seen, flagged, answered) != (row["seen"], row["flagged"], row["answered"]):
                updates.append((seen, flagged, answered, row["id"]))
        if updates:
            store.run_many("UPDATE messages SET seen=?, flagged=?, answered=? WHERE id=?", updates)
        if gone:
            store.run_many("DELETE FROM messages WHERE id=?", gone)

    def fetch_body(self, row):
        """Downloads the whole message, keeps it, and fills in its text."""
        folder_row = store.folder(row["folder_id"])
        self.select(folder_row["path"], readonly=True)
        items = self._fetch(str(row["uid"]), "(UID BODY.PEEK[])")
        if not items or not items[0]["literals"]:
            raise MailError("That message is no longer on the server.")
        raw = items[0]["literals"][0]
        save_body(row["id"], raw)
        return raw

    def _uid_set(self, rows):
        return ",".join(str(r["uid"]) for r in rows)

    def set_flag(self, rows, flag, on):
        by_folder = {}
        for r in rows:
            by_folder.setdefault(r["folder_id"], []).append(r)
        for folder_id, items in by_folder.items():
            self.select(store.folder(folder_id)["path"])
            self._check(self.imap.uid("STORE", self._uid_set(items), "+FLAGS.SILENT" if on else "-FLAGS.SILENT",
                                      f"({flag})"), "change the message")

    def move(self, rows, dest_folder):
        by_folder = {}
        for r in rows:
            by_folder.setdefault(r["folder_id"], []).append(r)
        for folder_id, items in by_folder.items():
            if folder_id == dest_folder["id"]:
                continue
            self.select(store.folder(folder_id)["path"])
            uid_set = self._uid_set(items)
            if "MOVE" in self.capabilities:
                self._check(self.imap.uid("MOVE", uid_set, quote(dest_folder["path"])), "move the messages")
            else:
                self._check(self.imap.uid("COPY", uid_set, quote(dest_folder["path"])), "copy the messages")
                self._check(self.imap.uid("STORE", uid_set, "+FLAGS.SILENT", "(\\Deleted)"), "move the messages")
                self._expunge(uid_set)
        store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])

    def _expunge(self, uid_set):
        if "UIDPLUS" in self.capabilities:
            self.imap.uid("EXPUNGE", uid_set)
        else:
            self.imap.expunge()

    def delete_forever(self, rows):
        by_folder = {}
        for r in rows:
            by_folder.setdefault(r["folder_id"], []).append(r)
        for folder_id, items in by_folder.items():
            self.select(store.folder(folder_id)["path"])
            uid_set = self._uid_set(items)
            self._check(self.imap.uid("STORE", uid_set, "+FLAGS.SILENT", "(\\Deleted)"), "delete the messages")
            self._expunge(uid_set)
        store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])

    def append(self, folder_row, raw, flags="(\\Seen)"):
        imap = self.connect()
        self._check(imap.append(quote(folder_row["path"]), flags, imaplib.Time2Internaldate(time.time()), raw),
                    f"save the message in {folder_row['name']}")

    def empty_folder(self, folder_row):
        self.select(folder_row["path"])
        uids = self._search("ALL")
        if uids:
            self._check(self.imap.uid("STORE", "1:*", "+FLAGS.SILENT", "(\\Deleted)"), "empty the folder")
            self.imap.expunge()
        store.run("DELETE FROM messages WHERE folder_id=?", (folder_row["id"],))

    def server_search(self, folder_row, text):
        """Asks the server to search one folder (finds older mail not yet on this PC)."""
        self.select(folder_row["path"], readonly=True)
        acct = self.account
        if acct["provider"] == "gmail":
            uids = self._search("X-GM-RAW", quote(text))
        else:
            self.imap.literal = text.encode("utf-8")
            typ, data = self.imap.uid("SEARCH", "CHARSET", "UTF-8", "TEXT")
            uids = [int(x) for x in b" ".join(d for d in data if d).split()] if typ == "OK" else []
        have = {r["uid"] for r in store.q("SELECT uid FROM messages WHERE folder_id=?", (folder_row["id"],))}
        missing = [u for u in uids if u not in have][-300:]
        self._store_headers(folder_row, missing)
        return uids


def save_body(message_id, raw):
    parsed = mime.parse(raw)
    real_attachments = [a for a in parsed["attachments"] if not a["inline"]]
    store.run("INSERT OR REPLACE INTO message_raw(message_id, raw) VALUES (?, ?)", (message_id, raw))
    store.run("UPDATE messages SET body_text=?, body_html=?, body_loaded=1, snippet=?, has_attachments=? WHERE id=?",
              (parsed["body_text"], parsed["body_html"], mime.snippet_of(parsed["body_text"]),
               int(bool(real_attachments)), message_id))
    return parsed


# ------------------------------------------------------------------ SMTP

def send(account_row, msg, recipients):
    acct = account_row
    host, port, security = acct["smtp_host"], acct["smtp_port"] or 587, acct["smtp_security"]
    user = acct["username"] or acct["email"]
    try:
        if security == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=60, context=ssl.create_default_context())
            server.ehlo()   # say hello before signing in (Gmail refuses otherwise)
        else:
            server = smtplib.SMTP(host, port, timeout=60)
            server.ehlo()
            if security == "starttls":
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
    except (OSError, socket.timeout) as exc:
        raise MailError(f"Couldn't reach the sending server {host}. ({exc})") from exc
    try:
        if acct["auth"] in ("oauth_google", "oauth_microsoft", "oauth_yahoo"):
            token = oauth.access_token(acct, "mail")
            auth = base64.b64encode(f"user={user}\x01auth=Bearer {token}\x01\x01".encode()).decode()
            code, resp = server.docmd("AUTH", "XOAUTH2 " + auth)
            if code == 334:
                code, resp = server.docmd("")
            if code != 235:
                raise MailError(f"The sending server refused the sign-in: {resp.decode('utf-8', 'replace')}")
        elif acct["auth"] == "password" and server.has_extn("auth"):
            server.login(user, oauth.password(acct["id"]))
        server.send_message(msg, from_addr=acct["email"], to_addrs=recipients)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError(f"The sending server didn't accept the password for {acct['email']}.") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        bad = ", ".join(exc.recipients)
        raise MailError(f"These addresses were refused: {bad}") from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"The message couldn't be sent: {exc}") from exc
    finally:
        try:
            server.quit()
        except Exception:
            pass
