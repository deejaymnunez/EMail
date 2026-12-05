"""The background worker: syncing, sending and every server change happen here, one queue
per account, so the window never freezes. Results come back to the window as Qt signals."""

import imaplib
import logging
import socket
import ssl
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from PyQt6.QtCore import QObject, pyqtSignal

from . import imapsync, oauth, rules, store
from .imapsync import MailError

log = logging.getLogger("EMail")


# Errors that mean the server or network dropped the connection, not that something is wrong.
DROPPED = (imaplib.IMAP4.abort, ConnectionError, socket.timeout, ssl.SSLError, EOFError)


class Engine(QObject):
    folders_changed = pyqtSignal(int)            # account id
    messages_changed = pyqtSignal()
    new_mail = pyqtSignal(list)                  # ids of new inbox messages
    body_ready = pyqtSignal(int)                 # message id
    status = pyqtSignal(str)
    error = pyqtSignal(str)
    sign_in_needed = pyqtSignal(int)             # account id
    sent = pyqtSignal(int)                       # account id
    sync_finished = pyqtSignal(int)              # account id
    extra_synced = pyqtSignal(str)               # "calendar" or "contacts"

    def __init__(self):
        super().__init__()
        self._pools = {}
        self._clients = {}
        self._lock = threading.Lock()
        self._busy = set()
        self.closing = False

    # ------------------------------------------------------------ plumbing

    def _pool(self, account_id):
        with self._lock:
            if account_id not in self._pools:
                self._pools[account_id] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"acct{account_id}")
            return self._pools[account_id]

    def client(self, account_id):
        if account_id not in self._clients:
            self._clients[account_id] = imapsync.AccountClient(account_id)
        return self._clients[account_id]

    def submit(self, account_id, fn, *args, quiet=False):
        def job():
            if self.closing:
                return None
            try:
                return fn(*args)
            except Exception:
                if self.closing:
                    # EMail is closing: whatever this was doing was cut off on purpose.
                    return None
                raise
        def guarded():
            try:
                return job()
            except oauth.SignInNeeded as exc:
                log.warning("sign-in needed: %s", exc)
                self.sign_in_needed.emit(account_id)
            except oauth.NotConfigured as exc:
                self.error.emit(str(exc))
            except MailError as exc:
                log.warning("%s", exc)
                self.client(account_id).close()
                if not quiet:
                    self.error.emit(str(exc))
            except Exception as exc:
                log.error("unexpected: %s", traceback.format_exc())
                self.client(account_id).close()
                if not quiet:
                    self.error.emit(f"Something went wrong: {exc}")
            except RuntimeError:
                if not self.closing:
                    raise
        if self.closing:
            from concurrent.futures import Future
            done = Future()
            done.set_result(None)
            return done
        return self._pool(account_id).submit(guarded)

    def shutdown(self):
        """Stops the background work cleanly when EMail closes."""
        self.closing = True
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        for client in self._clients.values():
            client.close()

    def forget_account(self, account_id):
        client = self._clients.pop(account_id, None)
        if client:
            self._pool(account_id).submit(client.close)

    # ---------------------------------------------------------------- sync

    def sync_all(self, quiet=True):
        for acct in store.accounts():
            if acct["provider"] != "local":
                self.sync_account(acct["id"], quiet=quiet)

    def sync_account(self, account_id, quiet=False):
        with self._lock:
            if account_id in self._busy:
                return
            self._busy.add(account_id)
        self.submit(account_id, self._sync, account_id, quiet=quiet)

    def _sync(self, account_id):
        try:
            acct = store.account(account_id)
            if acct is None:
                return
            client = self.client(account_id)
            self.status.emit(f"Syncing {acct['name']}…")
            client.connect()
            first = not store.folders(account_id)
            try:
                client.sync_folders()
            except DROPPED as exc:
                # Dropped or expired session (Microsoft says AccessTokenExpired): sign in afresh and carry on.
                log.info("connection to %s dropped (%s); reconnecting", acct["name"], exc)
                client.close()
                client.connect()
                client.sync_folders()
            self.folders_changed.emit(account_id)
            folders = [f for f in store.folders(account_id) if f["selectable"] and f["role"] != "all"]
            folders.sort(key=lambda f: 0 if f["role"] == "inbox" else 1)
            new_inbox = []
            for f in folders:
                if self.closing:
                    return
                try:
                    new_ids = client.sync_folder(f)
                except DROPPED as exc:
                    # The server dropped the connection part-way through: reconnect and try this folder again.
                    log.info("connection to %s dropped (%s); reconnecting", acct["name"], exc)
                    client.close()
                    client.connect()
                    new_ids = client.sync_folder(f)
                if f["role"] == "inbox" and new_ids and not first:
                    new_inbox.extend(new_ids)
                if f["role"] == "inbox":
                    self.messages_changed.emit()
            remaining = self._run_rules(client, new_inbox)
            store.update_account(account_id, status="")
            self.messages_changed.emit()
            self.folders_changed.emit(account_id)
            unseen = [i for i in remaining if (store.message(i) or {"seen": 1})["seen"] == 0]
            if unseen:
                self.new_mail.emit(unseen)
            self.status.emit(f"{acct['name']} is up to date. Last synced {time.strftime('%I:%M %p').lstrip('0')}.")
        finally:
            with self._lock:
                self._busy.discard(account_id)
            self.sync_finished.emit(account_id)

    def _run_rules(self, client, ids):
        """Runs the rules on new messages. Returns the ids still in the inbox."""
        if not ids:
            return ids
        rows = [store.message(i) for i in ids]
        rows = [r for r in rows if r]
        if any(r["field"] == "body" or r["field"] == "any" for r in rules.all_rules() if r["enabled"]):
            for r in rows:
                if not r["body_loaded"]:
                    try:
                        client.fetch_body(r)
                    except MailError:
                        pass
            rows = [store.message(r["id"]) for r in rows]
        plans = rules.plan(rows)
        kept = []
        for row in rows:
            moved = False
            for action, value in plans.get(row["id"], []):
                current = store.message(row["id"])
                if current is None:
                    moved = True
                    break
                if action == "read":
                    client.set_flag([current], "\\Seen", True)
                    store.run("UPDATE messages SET seen=1 WHERE id=?", (row["id"],))
                elif action == "flag":
                    client.set_flag([current], "\\Flagged", True)
                    store.run("UPDATE messages SET flagged=1 WHERE id=?", (row["id"],))
                elif action == "category":
                    names = store.message_categories(current)
                    if value and value not in names:
                        store.set_message_categories(row["id"], names + [value])
                elif action in ("focused", "other"):
                    store.run("UPDATE messages SET focused=? WHERE id=?", (1 if action == "focused" else 0, row["id"]))
                elif action == "move":
                    folder_id = int(value.split("|", 1)[0]) if value else 0
                    dest = store.folder(folder_id)
                    if dest and dest["account_id"] == row["account_id"]:
                        client.move([current], dest)
                        moved = True
                        break
                elif action == "delete":
                    trash = store.folder_by_role(row["account_id"], "trash")
                    if trash:
                        client.move([current], trash)
                    else:
                        client.delete_forever([current])
                    moved = True
                    break
            if not moved:
                kept.append(row["id"])
        return kept

    def run_rules_on_folder(self, folder_id):
        folder = store.folder(folder_id)
        if not folder:
            return
        ids = [r["id"] for r in store.q("SELECT id FROM messages WHERE folder_id=?", (folder_id,))]

        def job():
            self._run_rules(self.client(folder["account_id"]), ids)
            self.messages_changed.emit()
            self.status.emit("Rules finished.")
        self.submit(folder["account_id"], job)

    # ------------------------------------------------------------- reading

    def load_body(self, message_id):
        row = store.message(message_id)
        if row is None or row["body_loaded"]:
            self.body_ready.emit(message_id)
            return
        acct = store.account(row["account_id"])
        if acct["provider"] == "local":
            self.body_ready.emit(message_id)
            return

        def job():
            current = store.message(message_id)
            if current is None:
                return
            self.client(current["account_id"]).fetch_body(current)
            self.body_ready.emit(message_id)
        self.submit(row["account_id"], job)

    def ensure_raw(self, message_id):
        """Full message bytes, downloading them now if needed (call from a worker or accept the wait)."""
        raw = store.raw_message(message_id)
        if raw is not None:
            return raw
        row = store.message(message_id)
        future = self.submit(row["account_id"], lambda: self.client(row["account_id"]).fetch_body(store.message(message_id)))
        future.result(timeout=120)
        return store.raw_message(message_id)

    # -------------------------------------------------------------- changes

    def _group(self, ids):
        groups = {}
        for i in ids:
            row = store.message(i)
            if row:
                groups.setdefault(row["account_id"], []).append(row)
        return groups

    def _is_local(self, account_id):
        acct = store.account(account_id)
        return acct is not None and acct["provider"] == "local"

    def set_seen(self, ids, seen):
        self._set_flag(ids, "seen", "\\Seen", seen)

    def set_flagged(self, ids, flagged):
        self._set_flag(ids, "flagged", "\\Flagged", flagged)

    def _set_flag(self, ids, column, imap_flag, on):
        store.run_many(f"UPDATE messages SET {column}=? WHERE id=?", [(1 if on else 0, i) for i in ids])
        self.messages_changed.emit()
        for account_id, rows in self._group(ids).items():
            if not self._is_local(account_id):
                self.submit(account_id, lambda c=self.client(account_id), r=rows: c.set_flag(r, imap_flag, on))

    def move(self, ids, dest_folder_id):
        dest = store.folder(dest_folder_id)
        groups = self._group(ids)
        for account_id, rows in groups.items():
            if dest["account_id"] != account_id:
                self.error.emit("Messages can only be moved to folders in the same account.")
                continue
            if self._is_local(account_id):
                store.run_many("UPDATE messages SET folder_id=? WHERE id=?", [(dest["id"], r["id"]) for r in rows])
                continue
            # The messages leave the list at once; the server catches up in the background and the
            # next sync of the destination folder brings them back in their new place.
            store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])
            self.submit(account_id, self._move_job, account_id, rows, dest)
        self.messages_changed.emit()

    def _move_job(self, account_id, rows, dest):
        client = self.client(account_id)
        client.move(rows, dest)
        client.sync_folder(store.folder(dest["id"]), full_flags=False)
        self.messages_changed.emit()

    def delete(self, ids):
        """Moves to Deleted items, or deletes for good when already there."""
        for account_id, rows in self._group(ids).items():
            trash = store.folder_by_role(account_id, "trash")
            in_trash = [r for r in rows if trash and r["folder_id"] == trash["id"]]
            others = [r for r in rows if r not in in_trash]
            if self._is_local(account_id):
                store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])
                continue
            store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])
            client = self.client(account_id)
            if others:
                if trash:
                    self.submit(account_id, client.move, others, trash)
                else:
                    self.submit(account_id, client.delete_forever, others)
            if in_trash:
                self.submit(account_id, client.delete_forever, in_trash)
        self.messages_changed.emit()

    def archive(self, ids):
        for account_id, rows in self._group(ids).items():
            dest = store.folder_by_role(account_id, "archive") or store.folder_by_role(account_id, "all")
            if dest is None:
                self.error.emit("This account has no Archive folder. You can make one with New folder.")
                continue
            if dest["role"] == "all":  # Gmail: archiving means leaving the inbox
                store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])
                inbox_rows = [r for r in rows if store.folder(r["folder_id"]) and
                              store.folder(r["folder_id"])["role"] == "inbox"]
                self.submit(account_id, self.client(account_id).delete_forever, inbox_rows)
            else:
                store.run_many("DELETE FROM messages WHERE id=?", [(r["id"],) for r in rows])
                self.submit(account_id, self.client(account_id).move, rows, dest)
        self.messages_changed.emit()

    def mark_folder_read(self, folder_ids):
        ids = []
        for fid in folder_ids:
            ids += [r["id"] for r in store.q("SELECT id FROM messages WHERE folder_id=? AND seen=0", (fid,))]
        if ids:
            self.set_seen(ids, True)

    def empty_folder(self, folder_id):
        folder = store.folder(folder_id)
        if self._is_local(folder["account_id"]):
            store.run("DELETE FROM messages WHERE folder_id=?", (folder_id,))
            self.messages_changed.emit()
            return

        def job():
            self.client(folder["account_id"]).empty_folder(folder)
            self.messages_changed.emit()
        store.run("DELETE FROM messages WHERE folder_id=?", (folder_id,))
        self.messages_changed.emit()
        self.submit(folder["account_id"], job)

    def folder_op(self, account_id, op, *args):
        def job():
            getattr(self.client(account_id), op)(*args)
            self.folders_changed.emit(account_id)
            self.status.emit("Folders updated.")
        self.submit(account_id, job)

    def server_search(self, account_id, folder_id, text, done):
        def job():
            uids = self.client(account_id).server_search(store.folder(folder_id), text)
            self.messages_changed.emit()
            done(len(uids))
        self.submit(account_id, job)

    # -------------------------------------------------------------- sending

    def send(self, account_id, msg, recipients, draft_id=None):
        acct = store.account(account_id)

        def job():
            self.status.emit("Sending…")
            imapsync.send(acct, msg, recipients)
            if not acct["server_saves_sent"]:
                sent_folder = store.folder_by_role(account_id, "sent")
                if sent_folder:
                    try:
                        self.client(account_id).append(sent_folder, msg.as_bytes())
                    except MailError as exc:
                        log.warning("couldn't save to Sent: %s", exc)
            if draft_id:
                draft = store.message(draft_id)
                if draft:
                    self.client(account_id).delete_forever([draft])
            self.sent.emit(account_id)
            self.status.emit("Message sent.")
            self.sync_account(account_id, quiet=True)

        def guarded():
            try:
                job()
            except Exception:
                store.run("INSERT INTO outbox(account_id, raw, recipients, created, last_error) VALUES (?,?,?,?,?)",
                          (account_id, msg.as_bytes(), "\n".join(recipients), time.time(), "not sent"))
                raise
        self.submit(account_id, guarded)

    def retry_outbox(self):
        """Tries the Outbox again. A message whose account was removed goes from the account with the same
        address if there is one; a message that can't be sent is saved to Drafts and you're told why."""
        import email
        import email.policy
        from email.utils import parseaddr
        from . import mime
        for row in store.q("SELECT * FROM outbox"):
            try:
                msg = email.message_from_bytes(bytes(row["raw"]), policy=email.policy.default)
            except Exception:
                log.exception("unreadable Outbox message %s removed", row["id"])
                store.run("DELETE FROM outbox WHERE id=?", (row["id"],))
                continue
            recipients = [r for r in (row["recipients"] or "").split("\n") if r.strip()]
            store.run("DELETE FROM outbox WHERE id=?", (row["id"],))
            account_id = row["account_id"]
            acct = store.account(account_id)
            from_addr = parseaddr(str(msg.get("From", "")))[1].lower()
            if acct is None:
                match = [a for a in store.accounts() if a["email"].lower() == from_addr and a["provider"] != "local"]
                acct = match[0] if match else None
            subject = str(msg.get("Subject", "")) or "(no subject)"
            to_text = ", ".join(recipients) or "nobody"
            problem = None
            if acct is None:
                problem = f"the account it was sent from ({from_addr or 'unknown'}) has been removed"
            elif not recipients or any(not mime.valid_address(r) for r in recipients):
                problem = "an address doesn't look right: " + ", ".join(r for r in recipients if not mime.valid_address(r))
            if problem is None:
                self.send(acct["id"], msg, recipients)
                continue
            text = f'The message "{subject}" to {to_text} couldn\'t be sent because {problem}. ' \
                   "It's been saved in Drafts so you can fix it and send it again."
            log.warning("Outbox: %s", text)
            target = acct["id"] if acct else store.default_account_id()
            if target is not None and store.folder_by_role(target, "drafts") is not None:
                self.save_draft(target, msg)
                self.error.emit(text)
            else:
                self.error.emit(text.replace("It's been saved in Drafts so you can fix it and send it again.",
                                             "There was no Drafts folder to save it in."))

    def save_draft(self, account_id, msg, old_draft_id=None):
        drafts = store.folder_by_role(account_id, "drafts")
        if drafts is None:
            self.error.emit("This account has no Drafts folder.")
            return

        def job():
            client = self.client(account_id)
            client.append(drafts, msg.as_bytes(), "(\\Seen \\Draft)")
            if old_draft_id:
                old = store.message(old_draft_id)
                if old:
                    client.delete_forever([old])
            client.sync_folder(store.folder(drafts["id"]))
            self.messages_changed.emit()
            self.status.emit("Draft saved.")
        self.submit(account_id, job)

    # ------------------------------------------------- calendar and contacts

    def sync_extras(self, account_id, quiet=True):
        from . import calendars, contacts

        def job():
            acct = store.account(account_id)
            if acct is None or acct["provider"] == "local":
                return
            for name, module in (("calendar", calendars), ("contacts", contacts)):
                if self.closing:
                    return
                try:
                    module.sync(acct)
                    self.extra_synced.emit(name)
                except oauth.SignInNeeded:
                    raise
                except Exception as exc:
                    if self.closing:
                        return
                    log.warning("%s sync for %s: %s", name, acct["email"], traceback.format_exc())
                    if not quiet:
                        self.error.emit(f"{acct['name']}: couldn't sync {name}. {exc}")
        self.submit(account_id, job, quiet=quiet)

    def run_job(self, account_id, fn, on_done=None):
        """Runs any function on the account's queue and calls on_done(result) through a signal-safe path."""
        def job():
            result = fn()
            if on_done:
                on_done(result)
            return result
        return self.submit(account_id, job)
