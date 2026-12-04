"""Importing an Outlook data file (.pst or .ost) into an "On this PC" account.

Uses libpff (pypff). The messages keep their folders, and the whole message is kept, so
attachments can be opened and saved just like mail from a server.
"""

import time
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
import datetime as dt

from . import imapsync, mime, store

ROLE_BY_NAME = {"inbox": "inbox", "sent items": "sent", "deleted items": "trash", "drafts": "drafts",
                "junk email": "junk", "junk e-mail": "junk", "archive": "archive"}


def available():
    try:
        import pypff  # noqa: F401
        return True
    except ImportError:
        return False


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return value.decode(enc)
            except UnicodeDecodeError:
                continue
    return str(value)


def _raw_for(item):
    """The original message if the file kept its headers, otherwise one rebuilt from its parts."""
    headers = _text(getattr(item, "transport_headers", None))
    plain = _text(getattr(item, "plain_text_body", None))
    html = _text(getattr(item, "html_body", None))
    msg = EmailMessage()
    parsed_headers = {}
    if headers:
        for line in headers.replace("\r\n", "\n").split("\n"):
            if ":" in line and not line.startswith((" ", "\t")):
                k, v = line.split(":", 1)
                parsed_headers.setdefault(k.strip().lower(), v.strip())
    msg["Subject"] = _text(item.subject)
    sender = _text(getattr(item, "sender_name", ""))
    msg["From"] = parsed_headers.get("from") or (sender or "unknown@localhost")
    for key in ("to", "cc", "message-id", "in-reply-to", "references"):
        if key in parsed_headers:
            msg[key.title() if key != "message-id" else "Message-ID"] = parsed_headers[key]
    when = getattr(item, "delivery_time", None) or getattr(item, "client_submit_time", None)
    if isinstance(when, dt.datetime):
        msg["Date"] = format_datetime(when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc))
    elif "date" in parsed_headers:
        msg["Date"] = parsed_headers["date"]
    msg.set_content(plain or mime.html_to_text(html))
    if html:
        msg.add_alternative(html, subtype="html")
    for i in range(getattr(item, "number_of_attachments", 0) or 0):
        try:
            att = item.get_attachment(i)
            size = att.get_size()
            data = att.read_buffer(size) if size else b""
            name = _text(getattr(att, "name", None)) or f"attachment{i + 1}"
            msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
        except Exception:
            continue
    return msg.as_bytes()


def import_file(path, progress=None, cancelled=lambda: False):
    """Imports the file into a new On this PC account. Returns (account id, number of messages)."""
    import os
    import pypff

    pst = pypff.file()
    pst.open(path)
    label = os.path.splitext(os.path.basename(path))[0]
    account_id = store.add_account(name=f"Outlook data: {label}", email=label, provider="local", auth="none")
    count = 0

    def walk(folder, parent_path):
        nonlocal count
        name = _text(folder.name) or "Folder"
        path_here = f"{parent_path}/{name}" if parent_path else name
        role = ROLE_BY_NAME.get(name.lower(), "other") if parent_path.count("/") <= 1 else "other"
        if store.folder_by_role(account_id, role) is not None:
            role = "other"
        folder_id = store.run("INSERT OR IGNORE INTO folders(account_id, path, name, parent_path, delimiter, role) "
                              "VALUES (?,?,?,?,?,?)", (account_id, path_here, name, parent_path, "/", role))
        for i in range(folder.number_of_sub_messages):
            if cancelled():
                return
            try:
                item = folder.get_sub_message(i)
                raw = _raw_for(item)
            except Exception:
                continue
            parsed = mime.parse(raw)
            sender = parsed["from"][0] if parsed["from"] else ("", "")
            mid = store.run(
                "INSERT INTO messages(account_id, folder_id, uid, message_id, in_reply_to, refs, thread_key, subject, "
                "sender_name, sender_email, to_addrs, cc_addrs, date, seen, has_attachments, focused) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,1)",
                (account_id, folder_id, i + 1, parsed["message_id"], parsed["in_reply_to"], parsed["references"],
                 mime.thread_key(parsed["message_id"], parsed["in_reply_to"], parsed["references"], parsed["subject"]),
                 parsed["subject"], sender[0], sender[1], mime.format_addresses(parsed["to"]),
                 mime.format_addresses(parsed["cc"]), parsed["date"] or time.time(),
                 int(bool(parsed["attachments"]))))
            imapsync.save_body(mid, raw)
            count += 1
            if progress and count % 25 == 0:
                progress(count, name)
        for j in range(folder.number_of_sub_folders):
            walk(folder.get_sub_folder(j), path_here)

    root = pst.get_root_folder()
    for j in range(root.number_of_sub_folders):
        top = root.get_sub_folder(j)
        # Outlook keeps the mail inside "Top of Personal Folders" (or similar); go straight into it.
        if top.number_of_sub_messages == 0 and top.number_of_sub_folders:
            for k in range(top.number_of_sub_folders):
                walk(top.get_sub_folder(k), "")
        else:
            walk(top, "")
    pst.close()
    return account_id, count
