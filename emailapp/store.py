"""The local mail database (SQLite).

Every account, folder, message header, cached message, contact, calendar event, rule,
category and setting lives here, so EMail opens instantly and works offline. Each thread
gets its own connection; the database runs in WAL mode so the window can read while the
sync threads write.
"""

import json
import sqlite3
import threading
import time

from .paths import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    display_name TEXT DEFAULT '',
    provider TEXT NOT NULL,
    auth TEXT NOT NULL,
    imap_host TEXT DEFAULT '', imap_port INTEGER DEFAULT 993,
    smtp_host TEXT DEFAULT '', smtp_port INTEGER DEFAULT 587, smtp_security TEXT DEFAULT 'starttls',
    username TEXT DEFAULT '',
    signature TEXT DEFAULT '',
    server_saves_sent INTEGER DEFAULT 0,
    caldav_url TEXT DEFAULT '', carddav_url TEXT DEFAULT '',
    sort INTEGER DEFAULT 0,
    status TEXT DEFAULT '',
    created REAL
);
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    parent_path TEXT DEFAULT '',
    delimiter TEXT DEFAULT '/',
    role TEXT DEFAULT 'other',
    selectable INTEGER DEFAULT 1,
    uidvalidity INTEGER DEFAULT 0,
    last_uid INTEGER DEFAULT 0,
    UNIQUE(account_id, path)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    folder_id INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    uid INTEGER NOT NULL,
    message_id TEXT DEFAULT '',
    in_reply_to TEXT DEFAULT '',
    refs TEXT DEFAULT '',
    thread_key TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    sender_name TEXT DEFAULT '',
    sender_email TEXT DEFAULT '',
    to_addrs TEXT DEFAULT '',
    cc_addrs TEXT DEFAULT '',
    reply_to TEXT DEFAULT '',
    date REAL DEFAULT 0,
    seen INTEGER DEFAULT 0,
    flagged INTEGER DEFAULT 0,
    answered INTEGER DEFAULT 0,
    has_attachments INTEGER DEFAULT 0,
    bulk INTEGER DEFAULT 0,
    focused INTEGER DEFAULT 1,
    categories TEXT DEFAULT '',
    snippet TEXT DEFAULT '',
    body_text TEXT DEFAULT '',
    body_html TEXT DEFAULT '',
    body_loaded INTEGER DEFAULT 0,
    size INTEGER DEFAULT 0,
    UNIQUE(folder_id, uid)
);
CREATE INDEX IF NOT EXISTS ix_messages_folder_date ON messages(folder_id, date DESC);
CREATE INDEX IF NOT EXISTS ix_messages_thread ON messages(thread_key);
CREATE INDEX IF NOT EXISTS ix_messages_flagged ON messages(flagged);
CREATE TABLE IF NOT EXISTS message_raw (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    raw BLOB
);
CREATE TABLE IF NOT EXISTS categories (
    name TEXT PRIMARY KEY,
    color TEXT DEFAULT '#0078D4',
    sort INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    account_id INTEGER DEFAULT 0,
    field TEXT NOT NULL,
    op TEXT NOT NULL,
    value TEXT NOT NULL,
    action TEXT NOT NULL,
    action_value TEXT DEFAULT '',
    stop INTEGER DEFAULT 0,
    sort INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sender_focus (
    email TEXT PRIMARY KEY,
    focused INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    account_id INTEGER DEFAULT 0,
    remote_id TEXT DEFAULT '',
    etag TEXT DEFAULT '',
    name TEXT DEFAULT '',
    email TEXT DEFAULT '',
    email2 TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    mobile TEXT DEFAULT '',
    company TEXT DEFAULT '',
    address TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    birthday TEXT DEFAULT '',
    dirty INTEGER DEFAULT 0,
    deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_contacts_email ON contacts(email);
CREATE TABLE IF NOT EXISTS calendars (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    remote_id TEXT NOT NULL,
    name TEXT DEFAULT '',
    color TEXT DEFAULT '',
    can_write INTEGER DEFAULT 1,
    is_default INTEGER DEFAULT 0,
    UNIQUE(account_id, remote_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    calendar_id INTEGER NOT NULL REFERENCES calendars(id) ON DELETE CASCADE,
    remote_id TEXT DEFAULT '',
    etag TEXT DEFAULT '',
    title TEXT DEFAULT '',
    start REAL NOT NULL,
    end REAL NOT NULL,
    all_day INTEGER DEFAULT 0,
    location TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    reminder_minutes INTEGER DEFAULT 15,
    organizer TEXT DEFAULT '',
    attendees TEXT DEFAULT '',
    dirty INTEGER DEFAULT 0,
    deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_events_start ON events(start);
CREATE TABLE IF NOT EXISTS trusted_senders (
    email TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    raw BLOB NOT NULL,
    recipients TEXT NOT NULL,
    created REAL,
    last_error TEXT DEFAULT ''
);
"""

DEFAULT_SETTINGS = {
    "shortcut_scheme": "windows_mail",   # or "outlook"
    "conversation_view": "0",
    "focused_inbox": "0",
    "reading_pane": "right",              # right, bottom, off
    "plain_text": "0",                    # show messages as plain text instead of formatted
    "simple_view": "0",                   # 1 = the old text-box message view instead of the web document
    "mark_read": "on_open",               # on_open, immediately, after_5_seconds, never
    "sync_minutes": "2",
    "notify_new_mail": "1",
    "announce_new_mail": "1",
    "play_sound": "1",
    "confirm_delete": "0",
    "list_format": "sender_first",        # sender_first or subject_first
    "show_preview": "1",
    "compose_html": "1",
    "close_to_tray": "1",                 # closing the window keeps EMail running in the system tray
    "start_with_windows": "1",            # once an account is added, EMail starts in the tray when you sign in
    "default_account": "",                # account id used for new messages; empty = the first account
    "google_client_id": "",
    "google_client_secret": "",
    "microsoft_client_id": "",
    "yahoo_client_id": "",
    "yahoo_client_secret": "",
    "yahoo_redirect_uri": "",
}

DEFAULT_CATEGORIES = [
    ("Red category", "#E81123"), ("Orange category", "#F7630C"), ("Yellow category", "#FFB900"),
    ("Green category", "#16C60C"), ("Blue category", "#0078D4"), ("Purple category", "#881798"),
]

_local = threading.local()
_init_lock = threading.Lock()
_initialized = set()


def connect():
    """The calling thread's connection to the database."""
    path = db_path()
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    with _init_lock:
        if path not in _initialized:
            conn.executescript(SCHEMA)
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
            # Settings that changed their default in a later build are moved to the new default once.
            version = conn.execute("SELECT value FROM settings WHERE key='settings_version'").fetchone()
            old = int(version["value"] or 0) if version else 0
            if old < 5:
                conn.execute("UPDATE settings SET value=? WHERE key='mark_read'", (DEFAULT_SETTINGS["mark_read"],))
            if old < 7:
                # Build 7 shows messages as formatted documents (like classic Outlook) by default.
                conn.execute("UPDATE settings SET value=? WHERE key='plain_text'", (DEFAULT_SETTINGS["plain_text"],))
            if old < 7:
                conn.execute("INSERT INTO settings(key, value) VALUES ('settings_version', '7') "
                             "ON CONFLICT(key) DO UPDATE SET value='7'")
            if not conn.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
                for i, (name, color) in enumerate(DEFAULT_CATEGORIES):
                    conn.execute("INSERT INTO categories(name, color, sort) VALUES (?, ?, ?)", (name, color, i))
            conn.commit()
            _initialized.add(path)
    _local.conn = conn
    _local.path = path
    return conn


def q(sql, params=()):
    return connect().execute(sql, params).fetchall()


def q1(sql, params=()):
    return connect().execute(sql, params).fetchone()


def run(sql, params=()):
    conn = connect()
    cur = conn.execute(sql, params)
    conn.commit()
    return cur.lastrowid


def run_many(sql, rows):
    conn = connect()
    conn.executemany(sql, rows)
    conn.commit()


# ---------------------------------------------------------------- settings

def setting(key, default=None):
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    if row is None:
        return DEFAULT_SETTINGS.get(key, default)
    return row["value"]


def setting_bool(key):
    return str(setting(key, "0")) == "1"


def set_setting(key, value):
    if isinstance(value, bool):
        value = "1" if value else "0"
    run("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)))


def setting_json(key, default):
    raw = setting(key, None)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


# ---------------------------------------------------------------- accounts

def accounts():
    return q("SELECT * FROM accounts ORDER BY sort, id")


def account(account_id):
    return q1("SELECT * FROM accounts WHERE id=?", (account_id,))


def add_account(**fields):
    fields.setdefault("created", time.time())
    fields.setdefault("sort", (q1("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM accounts")["s"]))
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    return run(f"INSERT INTO accounts({cols}) VALUES ({marks})", tuple(fields.values()))


def update_account(account_id, **fields):
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    run(f"UPDATE accounts SET {sets} WHERE id=?", tuple(fields.values()) + (account_id,))


def default_account_id():
    """The account new messages are sent from: the one chosen in Settings, else the first one added."""
    real = [a for a in accounts() if a["provider"] != "local"] or list(accounts())
    if not real:
        return None
    chosen = setting("default_account")
    for a in real:
        if str(a["id"]) == str(chosen):
            return a["id"]
    return real[0]["id"]


def remove_account(account_id):
    run("DELETE FROM accounts WHERE id=?", (account_id,))
    run("DELETE FROM contacts WHERE account_id=?", (account_id,))


# ---------------------------------------------------------------- folders

def folders(account_id):
    return q("SELECT * FROM folders WHERE account_id=? ORDER BY path", (account_id,))


def folder(folder_id):
    return q1("SELECT * FROM folders WHERE id=?", (folder_id,))


def folder_by_role(account_id, role):
    return q1("SELECT * FROM folders WHERE account_id=? AND role=? ORDER BY id LIMIT 1", (account_id, role))


def inbox_ids():
    return [r["id"] for r in q("SELECT id FROM folders WHERE role='inbox'")]


def unread_count(folder_ids):
    if not folder_ids:
        return 0
    marks = ",".join("?" for _ in folder_ids)
    return q1(f"SELECT COUNT(*) AS n FROM messages WHERE seen=0 AND folder_id IN ({marks})", tuple(folder_ids))["n"]


def message(message_id):
    return q1("SELECT * FROM messages WHERE id=?", (message_id,))


def raw_message(message_id):
    row = q1("SELECT raw FROM message_raw WHERE message_id=?", (message_id,))
    return bytes(row["raw"]) if row and row["raw"] is not None else None


def categories():
    return q("SELECT * FROM categories ORDER BY sort, name")


def message_categories(row):
    return [c for c in (row["categories"] or "").split("\n") if c]


def set_message_categories(message_id, names):
    run("UPDATE messages SET categories=? WHERE id=?", ("\n".join(names), message_id))


def sender_focus(email_addr):
    row = q1("SELECT focused FROM sender_focus WHERE email=?", ((email_addr or "").lower(),))
    return None if row is None else bool(row["focused"])


def set_sender_focus(email_addr, focused):
    email_addr = (email_addr or "").lower()
    run("INSERT INTO sender_focus(email, focused) VALUES (?, ?) "
        "ON CONFLICT(email) DO UPDATE SET focused=excluded.focused", (email_addr, 1 if focused else 0))
    run("UPDATE messages SET focused=? WHERE lower(sender_email)=?", (1 if focused else 0, email_addr))
