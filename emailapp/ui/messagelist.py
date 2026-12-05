"""The message list: one line per message, written the way a screen reader should say it.

Each line reads like "Unread, Flagged, John Smith, Lunch tomorrow, 2:15 PM, Hi, are we still on…".
With conversation view on, replies are grouped under the newest message and the group can
be expanded with the Right arrow, like a tree.
"""

import time

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QKeySequence, QShortcut, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QAbstractItemView, QTreeView

from .. import store

ID_ROLE = Qt.ItemDataRole.UserRole + 1
THREAD_ROLE = Qt.ItemDataRole.UserRole + 2


def when_text(ts):
    if not ts:
        return ""
    now = time.localtime()
    t = time.localtime(ts)
    clock = time.strftime("%I:%M %p", t).lstrip("0")
    if t.tm_year == now.tm_year and t.tm_yday == now.tm_yday:
        return clock
    if t.tm_year == now.tm_year and now.tm_yday - t.tm_yday == 1:
        return f"Yesterday {clock}"
    if 0 < time.time() - ts < 6 * 86400:
        return time.strftime("%A", t) + f" {clock}"
    if t.tm_year == now.tm_year:
        return time.strftime("%B %d", t).replace(" 0", " ")
    return time.strftime("%B %d, %Y", t).replace(" 0", " ")


def line_for(row, account_names, show_account, count=1, unread_in_thread=0, roles=None):
    parts = []
    unread = row["seen"] == 0 or unread_in_thread
    if unread:
        parts.append("Unread")
    if row["flagged"]:
        parts.append("Flagged")
    if row["answered"]:
        parts.append("Replied")
    if row["has_attachments"]:
        parts.append("Attachment")
    sender = row["sender_name"] or row["sender_email"] or "(no sender)"
    role = (roles or {}).get(row["folder_id"])
    if role in ("sent", "drafts"):
        sender = "To " + (row["to_addrs"].split("<")[0].strip().strip('"') or row["to_addrs"] or "(no one)")
    subject = row["subject"] or "(no subject)"
    if store.setting("list_format") == "subject_first":
        parts += [subject, sender]
    else:
        parts += [sender, subject]
    if count > 1:
        parts.append(f"{count} messages")
    parts.append(when_text(row["date"]))
    cats = store.message_categories(row)
    if cats:
        parts.append("Category " + " and ".join(cats))
    if show_account:
        parts.append(account_names.get(row["account_id"], ""))
    if store.setting_bool("show_preview") and row["snippet"]:
        parts.append(row["snippet"][:120])
    return ", ".join(p for p in parts if p)


class MessageList(QTreeView):
    current_message_changed = pyqtSignal(int)   # 0 when nothing is selected
    activated_message = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model_ = QStandardItemModel(self)
        self.setModel(self.model_)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAccessibleName("Messages")
        self.setAccessibleDescription("Use the arrow keys to move through messages. Press Enter to read one.")
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.selectionModel().currentChanged.connect(self._current_changed)
        self.doubleClicked.connect(lambda idx: self.activated_message.emit(idx.data(ID_ROLE) or 0))
        self._signature = None
        self._account_names = {}
        self._deferred = {}
        self.empty_text = "There's nothing here."
        # Enter and the keypad Enter open the message, whatever else is listening for the key.
        for key in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._enter)

    def _enter(self):
        mid = self.current_id()
        if mid:
            self.activated_message.emit(mid)

    # ------------------------------------------------------------- data

    def _current_changed(self, current, previous):
        # A row whose wording changed while it had the focus (for example "Unread" dropped) is
        # updated now that the focus has left it, so the screen reader doesn't re-read it mid-way.
        if previous.isValid():
            pending = self._deferred.pop(previous.data(ID_ROLE), None)
            item = self.model_.itemFromIndex(previous)
            if pending and item is not None:
                self._apply_text(item, *pending)
        self.current_message_changed.emit((current.data(ID_ROLE) or 0) if current.isValid() else 0)

    def current_id(self):
        idx = self.currentIndex()
        return idx.data(ID_ROLE) if idx.isValid() else 0

    def selected_ids(self):
        ids = []
        for idx in self.selectionModel().selectedRows():
            mid = idx.data(ID_ROLE)
            if mid and mid not in ids:
                ids.append(mid)
            item = self.model_.itemFromIndex(idx)
            # A collapsed conversation acts on every message in it.
            if item is not None and item.hasChildren() and not self.isExpanded(idx):
                for r in range(item.rowCount()):
                    cid = item.child(r).data(ID_ROLE)
                    if cid and cid not in ids:
                        ids.append(cid)
        if not ids and self.current_id():
            ids = [self.current_id()]
        return ids

    def show_rows(self, rows, conversations, show_account):
        """Fills the list. Keeps the current message (or its neighbour) so the screen reader doesn't jump."""
        self._account_names = {a["id"]: a["name"] for a in store.accounts()}
        roles = {f["id"]: f["role"] for f in store.q("SELECT id, role FROM folders")}
        rows = list(rows)
        groups = []
        if conversations:
            by_thread = {}
            for r in rows:
                key = r["thread_key"] or f"id{r['id']}"
                if key not in by_thread:
                    by_thread[key] = []
                    groups.append(by_thread[key])
                by_thread[key].append(r)
        else:
            groups = [[r] for r in rows]
        texts = []
        for g in groups:
            unread = sum(1 for r in g if not r["seen"])
            head = line_for(g[0], self._account_names, show_account, len(g), unread, roles)
            children = [line_for(r, self._account_names, show_account, roles=roles) for r in g[1:]] if len(g) > 1 else []
            texts.append((g, head, children))
        signature = [tuple(r["id"] for r in g) for g, _, _ in texts]
        if signature == self._signature:
            self._update_texts(texts)
            return
        current = self.current_id()
        current_row = self.currentIndex().row() if self.currentIndex().isValid() else 0
        expanded = {self.model_.item(i).data(THREAD_ROLE) for i in range(self.model_.rowCount())
                    if self.isExpanded(self.model_.index(i, 0))}
        had_focus = self.hasFocus()
        self._deferred.clear()
        self.model_.clear()
        bold = QFont()
        bold.setBold(True)
        target = None
        for g, head, children in texts:
            item = self._make_item(g[0], head, bold, any(not r["seen"] for r in g))
            item.setData(g[0]["thread_key"], THREAD_ROLE)
            if g[0]["id"] == current:
                target = item
            for r, text in zip(g[1:], children):
                child = self._make_item(r, text, bold, not r["seen"])
                item.appendRow(child)
                if r["id"] == current:
                    target = child
            self.model_.appendRow(item)
        self.setRootIsDecorated(conversations)
        for i in range(self.model_.rowCount()):
            if self.model_.item(i).data(THREAD_ROLE) in expanded and self.model_.item(i).hasChildren():
                self.expand(self.model_.index(i, 0))
        self._signature = signature
        if self.model_.rowCount() == 0:
            self.setAccessibleName(f"Messages. {self.empty_text}")
            self.current_message_changed.emit(0)
            return
        self.setAccessibleName("Messages")
        if target is None:
            target = self.model_.item(min(current_row, self.model_.rowCount() - 1))
        index = target.index()
        self.selectionModel().setCurrentIndex(index, self.selectionModel().SelectionFlag.ClearAndSelect |
                                              self.selectionModel().SelectionFlag.Rows)
        self.scrollTo(index)
        if had_focus:
            self.setFocus()

    def _make_item(self, row, text, bold, unread):
        item = QStandardItem(text)
        item.setData(row["id"], ID_ROLE)
        item.setData(text, Qt.ItemDataRole.AccessibleTextRole)
        item.setToolTip(text)
        if unread:
            item.setFont(bold)
        item.setEditable(False)
        return item

    def _update_texts(self, texts):
        bold, normal = QFont(), QFont()
        bold.setBold(True)
        for i, (g, head, children) in enumerate(texts):
            item = self.model_.item(i)
            if item is None:
                continue
            self._set_text(item, head, bold if any(not r["seen"] for r in g) else normal)
            for j, (r, text) in enumerate(zip(g[1:], children)):
                child = item.child(j)
                if child is not None:
                    self._set_text(child, text, bold if not r["seen"] else normal)

    def _set_text(self, item, text, font):
        if item.index() == self.currentIndex() and self.hasFocus():
            if item.text() != text or item.font().bold() != font.bold():
                self._deferred[item.data(ID_ROLE)] = (text, font)
            return
        self._apply_text(item, text, font)

    def _apply_text(self, item, text, font):
        if item.text() != text:
            item.setText(text)
            item.setData(text, Qt.ItemDataRole.AccessibleTextRole)
            item.setToolTip(text)
        if item.font().bold() != font.bold():
            item.setFont(font)

    def select_next_after_removal(self):
        idx = self.currentIndex()
        if not idx.isValid():
            return
        below = self.indexBelow(idx)
        target = below if below.isValid() else self.indexAbove(idx)
        if target.isValid():
            self.setCurrentIndex(target)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._enter()
            return
        super().keyPressEvent(event)
