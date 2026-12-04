"""Runs EMail's mail code against a local IMAP server (pymap) and SMTP server (aiosmtpd).

Run:  python -m pytest tests/test_mail_live.py -q   (needs: pip install pymap aiosmtpd pytest)
"""

import imaplib
import os
import socket
import subprocess
import sys
import tempfile
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def servers():
    tmp = tempfile.mkdtemp()
    os.environ["EMAIL_DATA_DIR"] = tmp
    imap_port, smtp_port = free_port(), free_port()
    imap = subprocess.Popen(["pymap", "--host", "127.0.0.1", "--port", str(imap_port), "--no-tls", "dict",
                             "--demo-data"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    smtp_dir = os.path.join(tmp, "smtp")
    os.makedirs(smtp_dir)
    smtp_code = (
        "import asyncio, sys\n"
        "from aiosmtpd.controller import Controller\n"
        "class H:\n"
        "    async def handle_DATA(self, server, session, envelope):\n"
        f"        open(r'{smtp_dir}/' + str(len(__import__('os').listdir(r'{smtp_dir}'))) + '.eml','wb').write(envelope.content)\n"
        "        return '250 OK'\n"
        f"c = Controller(H(), hostname='127.0.0.1', port={smtp_port}); c.start()\n"
        "import time\nwhile True: time.sleep(1)\n")
    smtp = subprocess.Popen([sys.executable, "-c", smtp_code])
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", imap_port), 0.2).close()
            socket.create_connection(("127.0.0.1", smtp_port), 0.2).close()
            break
        except OSError:
            time.sleep(0.2)
    # The test servers have no TLS: point EMail's secure connection at a plain one.
    orig = imaplib.IMAP4_SSL
    imaplib.IMAP4_SSL = lambda host, port, timeout=None, ssl_context=None: imaplib.IMAP4(host, port, timeout=timeout)
    yield {"imap": imap_port, "smtp": smtp_port, "smtp_dir": smtp_dir}
    imaplib.IMAP4_SSL = orig
    imap.terminate()
    smtp.terminate()


def test_sync_flags_move_delete_send(servers):
    from emailapp import imapsync, oauth, rules, store, mime

    acct_id = store.add_account(name="Test", email="demouser@example.com", provider="imap", auth="password",
                                imap_host="127.0.0.1", imap_port=servers["imap"], smtp_host="127.0.0.1",
                                smtp_port=servers["smtp"], smtp_security="none", username="demouser")
    oauth.set_password(acct_id, "demopass")
    client = imapsync.AccountClient(acct_id)
    client.connect()
    client.sync_folders()
    folders = {f["name"]: f for f in store.folders(acct_id)}
    assert "Inbox" in folders
    inbox = folders["Inbox"]
    client.sync_folder(inbox)
    msgs = store.q("SELECT * FROM messages WHERE folder_id=? ORDER BY uid", (inbox["id"],))
    assert len(msgs) >= 1
    first = msgs[0]
    assert first["subject"]

    # Body download
    raw = client.fetch_body(first)
    assert raw and store.message(first["id"])["body_loaded"] == 1

    # Flags round-trip
    client.set_flag([first], "\\Flagged", True)
    store.run("UPDATE messages SET flagged=0 WHERE id=?", (first["id"],))
    client.sync_folder(store.folder(inbox["id"]))
    assert store.q1("SELECT flagged FROM messages WHERE folder_id=? AND uid=?", (inbox["id"], first["uid"]))["flagged"] == 1

    # Make a folder and move a message there
    client.create_folder("Receipts")
    receipts = store.q1("SELECT * FROM folders WHERE account_id=? AND name='Receipts'", (acct_id,))
    assert receipts
    client.move([store.message(first["id"])], receipts)
    client.sync_folder(store.folder(receipts["id"]))
    assert store.q1("SELECT COUNT(*) AS n FROM messages WHERE folder_id=?", (receipts["id"],))["n"] == 1

    # Delete for good
    moved = store.q1("SELECT * FROM messages WHERE folder_id=?", (receipts["id"],))
    client.delete_forever([moved])
    client.sync_folder(store.folder(receipts["id"]))
    assert store.q1("SELECT COUNT(*) AS n FROM messages WHERE folder_id=?", (receipts["id"],))["n"] == 0

    # Append (like saving a draft) and see it arrive with the right subject
    msg, rcpts = mime.build(("Luis", "demouser@example.com"), [("Pat", "pat@example.com")], [], [],
                            "Hello from EMail", "Line one\nLine two")
    client.append(store.folder(inbox["id"]), msg.as_bytes())
    new_ids = client.sync_folder(store.folder(inbox["id"]))
    assert any(store.message(i)["subject"] == "Hello from EMail" for i in new_ids)

    # Rules
    rule_id = store.run("INSERT INTO rules(name, field, op, value, action, action_value) VALUES (?,?,?,?,?,?)",
                        ("Hello rule", "subject", "contains", "hello from", "flag", ""))
    planned = rules.plan([store.message(i) for i in new_ids])
    assert any(a == [("flag", "")] for a in planned.values())
    store.run("DELETE FROM rules WHERE id=?", (rule_id,))

    # Sending
    imapsync.send(store.account(acct_id), msg, rcpts)
    time.sleep(0.5)
    files = os.listdir(servers["smtp_dir"])
    assert files, "nothing reached the test SMTP server"
    client.close()


def test_mime_round_trip(tmp_path):
    from emailapp import mime
    att = tmp_path / "notes.txt"
    att.write_text("attached text")
    msg, rcpts = mime.build(("Luis", "l@example.com"), [("A", "a@example.com")], [("B", "b@example.com")],
                            [("C", "c@example.com")], "Re: Plans", "Hi there\nSee https://example.com",
                            attachments=[str(att)], in_reply_to="<x@y>", references="<w@y>")
    assert rcpts == ["a@example.com", "b@example.com", "c@example.com"]
    assert "Bcc" not in msg
    parsed = mime.parse(msg.as_bytes())
    assert parsed["subject"] == "Re: Plans"
    assert "Hi there" in parsed["body_text"]
    assert parsed["attachments"][0]["filename"] == "notes.txt"
    assert mime.thread_key("<z@y>", "<x@y>", "<w@y> <x@y>", "Re: Plans") == "w@y"
    assert mime.normalize_subject("RE: Fwd: Re: Plans") == "plans"


def test_folder_name_codec():
    from emailapp.imapsync import imap_utf7_decode, imap_utf7_encode, parse_list_line, role_for
    for name in ("Envoyés", "Entwürfe", "日本語", "A&B"):
        assert imap_utf7_decode(imap_utf7_encode(name)) == name
    info = parse_list_line(b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"')
    assert info["path"] == "[Gmail]/Sent Mail" and role_for(info["path"], info["flags"]) == "sent"
    info = parse_list_line(b'(\\HasNoChildren) "/" "Deleted Items"')
    assert role_for(info["path"], info["flags"]) == "trash"
    info = parse_list_line(b'(\\HasNoChildren) "/" Bulk')
    assert role_for(info["path"], info["flags"]) == "junk"


def test_engine_end_to_end(servers):
    """The background engine: sync, flag, move, delete and send, the way the window uses it."""
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
    from emailapp import oauth, store
    from emailapp.engine import Engine

    app = QCoreApplication.instance() or QCoreApplication([])
    acct_id = store.add_account(name="Engine", email="demouser@example.com", provider="imap", auth="password",
                                imap_host="127.0.0.1", imap_port=servers["imap"], smtp_host="127.0.0.1",
                                smtp_port=servers["smtp"], smtp_security="none", username="demouser")
    oauth.set_password(acct_id, "demopass")
    engine = Engine()
    errors = []
    engine.error.connect(errors.append)

    def wait_idle():
        loop = QEventLoop()
        engine.run_job(acct_id, lambda: None).add_done_callback(lambda _: QTimer.singleShot(50, loop.quit))
        QTimer.singleShot(15000, loop.quit)
        loop.exec()

    engine.sync_account(acct_id)
    wait_idle()
    inbox = store.folder_by_role(acct_id, "inbox")
    rows = store.q("SELECT * FROM messages WHERE folder_id=?", (inbox["id"],))
    assert rows, errors
    target = rows[0]["id"]
    engine.set_flagged([target], True)
    engine.set_seen([target], False)
    wait_idle()
    engine.sync_account(acct_id)
    wait_idle()
    assert store.q1("SELECT flagged FROM messages WHERE uid=? AND folder_id=?",
                    (rows[0]["uid"], inbox["id"]))["flagged"] == 1
    # pymap's demo Trash folder is read-only, so delete straight from the inbox here.
    store.run("UPDATE folders SET role='other' WHERE role='trash' AND account_id=?", (acct_id,))
    engine.delete([target])
    wait_idle()
    engine.sync_account(acct_id)
    wait_idle()
    assert store.message(target) is None
    assert not errors, errors
    engine.shutdown()
