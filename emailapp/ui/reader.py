"""The reading pane, also used in a message's own window.

The message is one read-only document: who it's from, who it's to, when, the subject, how
many attachments, then the message itself. Arrow keys read it line by line, and Tab moves
through its links. Pictures from the internet are not loaded (they can tell senders you
opened the mail); pictures sent inside the message are shown.
"""

import html as html_lib
import os
import re
import time

from PyQt6.QtCore import QUrl, Qt
from PyQt6.QtGui import QDesktopServices, QImage, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                             QPushButton, QTextBrowser, QVBoxLayout, QWidget)

from .. import mime, speech, store
from .compose import temp_copy


class MessageBrowser(QTextBrowser):
    """Read-only message text with a keyboard cursor, so the arrow keys move line by line, word
    by word and character by character, and the screen reader reads as it goes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open_url)
        self.setAccessibleName("Message")
        self.inline = {}
        self.setTabChangesFocus(False)
        F = Qt.TextInteractionFlag
        self.setTextInteractionFlags(F.TextSelectableByKeyboard | F.TextSelectableByMouse |
                                     F.LinksAccessibleByKeyboard | F.LinksAccessibleByMouse)
        self.setUndoRedoEnabled(False)

    def loadResource(self, kind, url):
        if url.scheme() == "cid":
            data = self.inline.get(url.path().strip("<>"))
            if data:
                img = QImage()
                img.loadFromData(data)
                return img
        if url.scheme() in ("http", "https"):
            return None
        return super().loadResource(kind, url)

    @staticmethod
    def _open_url(url):
        if url.scheme() in ("http", "https", "mailto", "ftp"):
            QDesktopServices.openUrl(url)

    def setHtml(self, markup):
        super().setHtml(markup)
        mark_links(self.document())
        self.moveCursor(QTextCursor.MoveOperation.Start)

    def link_at_cursor(self):
        """The link under the cursor, or else the next link on the same line."""
        cursor = self.textCursor()
        block = cursor.block()
        pos = cursor.position()
        found = None
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            href = frag.charFormat().anchorHref() if frag.isValid() else ""
            if href:
                start, end = frag.position(), frag.position() + frag.length()
                if start <= pos <= end:
                    return href
                if start > pos and found is None:
                    found = href
            it += 1
        return found

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            href = self.link_at_cursor()
            if href:
                self._open_url(QUrl(href))
                return
        super().keyPressEvent(event)


def mark_links(document):
    """Adds the word "link" after every link, so the screen reader says where links are while
    you read line by line."""
    spans = []
    block = document.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.charFormat().isAnchor() and frag.charFormat().anchorHref():
                if spans and spans[-1][1] == frag.position() and spans[-1][2] == frag.charFormat().anchorHref():
                    spans[-1] = (spans[-1][0], frag.position() + frag.length(), spans[-1][2])
                else:
                    spans.append((frag.position(), frag.position() + frag.length(), frag.charFormat().anchorHref()))
            it += 1
        block = block.next()
    plain = QTextCharFormat()
    for _start, end, _href in reversed(spans):
        cursor = QTextCursor(document)
        cursor.setPosition(end)
        cursor.insertText(" link", plain)


def links_in(document):
    """[(text, address)] for every link in the message, in order."""
    out = []
    block = document.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            href = frag.charFormat().anchorHref() if frag.isValid() else ""
            if href:
                text = frag.text().strip()
                if out and out[-1][1] == href and out[-1][2] == frag.position():
                    out[-1] = (out[-1][0] + " " + text, href, frag.position() + frag.length())
                else:
                    out.append((text, href, frag.position() + frag.length()))
            it += 1
        block = block.next()
    return [(t or h, h) for t, h, _ in out]


class LinksDialog(QDialog):
    """Ctrl+Shift+L: every link in the message as a list. Enter opens the chosen one."""

    def __init__(self, parent, links):
        super().__init__(parent)
        self.setWindowTitle(f"Links in this message, {len(links)}")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.setAccessibleName("Links. Press Enter to open one.")
        for text, href in links:
            item = QListWidgetItem(text if text != href else href)
            item.setToolTip(href)
            item.setData(Qt.ItemDataRole.UserRole, href)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.list.itemActivated.connect(self._open)
        layout.addWidget(self.list)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close)

    def _open(self, item):
        MessageBrowser._open_url(QUrl(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()


def _text_to_linked_html(text):
    """Plain text as HTML with web addresses made into links."""
    escaped = html_lib.escape(text or "")
    escaped = re.sub(r"(https?://[^\s<>\"]+[^\s<>\".,;:!?)\]])", r'<a href="\1">\1</a>', escaped)
    return escaped.replace("\n", "<br>")


def _html_to_plain_linked(markup):
    """A formatted message turned into plain text, keeping its links working."""
    text = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", markup or "")
    links = []

    def keep(m):
        href = html_lib.unescape(m.group(1))
        inner = re.sub(r"<[^>]+>", "", m.group(2))
        inner = re.sub(r"\s+", " ", html_lib.unescape(inner)).strip()
        if not inner:
            alt = re.search(r'alt\s*=\s*["\']([^"\']+)', m.group(2), re.I)
            inner = alt.group(1) if alt else ""
        if not href.lower().startswith(("http", "mailto", "ftp")) or not inner:
            return inner
        links.append((href, inner))
        return f"\x00LINK{len(links) - 1}\x00"
    text = re.sub(r'(?is)<a\b[^>]*?href\s*=\s*["\']([^"\']*)["\'][^>]*>(.*?)</a>', keep, text)
    plain = mime.html_to_text(text)
    out = html_lib.escape(plain).replace("\n", "<br>")

    def put(m):
        href, inner = links[int(m.group(1))]
        return f'<a href="{html_lib.escape(href, quote=True)}">{html_lib.escape(inner)}</a>'
    return re.sub(r"\x00LINK(\d+)\x00", put, out)


class Reader(QWidget):
    """The message, as a web document (default, like classic Outlook) or as a simple text view."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from . import edgeview
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.on_key = {}   # key name -> function, for keys pressed inside Edge's viewer
        self.simple = store.setting_bool("simple_view") or not edgeview.available()
        if self.simple:
            self.browser = MessageBrowser(self)
        else:
            self.browser = edgeview.EdgeView(self)
            self.browser.show_pictures_requested.connect(self.show_pictures)
            self.browser.trust_requested.connect(self.trust_sender)
            self.browser.key_command.connect(self._key)
            self.browser.leave_focus.connect(self._leave)
        layout.addWidget(self.browser, 1)
        self.att_row = QWidget()
        row = QHBoxLayout(self.att_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.att_label = QLabel("&Attachments:")
        self.attachments = QListWidget()
        self.attachments.setAccessibleName("Attachments. Press Enter to open one.")
        self.attachments.setMaximumHeight(90)
        self.attachments.itemActivated.connect(lambda _: self.open_attachment())
        self.att_label.setBuddy(self.attachments)
        save = QPushButton("Sa&ve attachment…")
        save.clicked.connect(self.save_attachment)
        save_all = QPushButton("Save a&ll…")
        save_all.clicked.connect(self.save_all)
        row.addWidget(self.att_label)
        row.addWidget(self.attachments, 1)
        row.addWidget(save)
        row.addWidget(save_all)
        layout.addWidget(self.att_row)
        self.att_row.hide()
        self.message_id = 0
        self.parsed = None
        self.plain_only = False
        self.pictures_for = set()     # messages whose pictures were downloaded on request
        for keys, fn in (("Ctrl+Shift+L", self.show_links), ("Ctrl+Shift+P", self.show_pictures)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    def _key(self, name):
        handlers = dict(self.on_key)
        handlers.setdefault("ctrl+shift+l", self.show_links)
        handlers.setdefault("ctrl+shift+p", self.show_pictures)
        fn = handlers.get(name)
        if fn:
            fn()

    def _leave(self, forward):
        """Tab past the end of the message (or Shift+Tab past the start) moves on, like any other control."""
        w = self.browser
        for _ in range(200):
            w = w.nextInFocusChain() if forward else w.previousInFocusChain()
            if w is self.browser:
                return
            if w.isVisible() and w.isEnabled() and w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.window() is self.window():
                w.setFocus(Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason)
                return

    def focus_message(self):
        if self.simple:
            self.browser.setFocus()
        else:
            self.browser.focus_document()

    def show_links(self):
        found = links_in(self.browser.document()) if self.simple else list(self.browser.links)
        if not found:
            QMessageBox.information(self, "Links", "This message has no links.")
            return
        LinksDialog(self, found).exec()

    def show_pictures(self):
        if not self.message_id or self.simple:
            return
        self.pictures_for.add(self.message_id)
        row = store.message(self.message_id)
        if row:
            self.show_message(row)
            speech.speak("Pictures downloaded")

    def trust_sender(self):
        row = store.message(self.message_id) if self.message_id else None
        if not row:
            return
        from .messagehtml import trust
        trust(row["sender_email"])
        self.show_message(row)
        speech.speak(f"Pictures from {row['sender_name'] or row['sender_email']} will always be downloaded")

    def clear(self, text=""):
        self.message_id = 0
        self.parsed = None
        if self.simple:
            self.browser.inline = {}
            self.browser.setPlainText(text)
        else:
            self.browser.show_text(text)
        self.attachments.clear()
        self.att_row.hide()

    def show_loading(self, row):
        self.message_id = row["id"]
        text = self._header_text(row, []) + "\n\nDownloading the message…"
        if self.simple:
            self.browser.setPlainText(text)
        else:
            self.browser.show_text(text)

    def _header_text(self, row, attachments):
        lines = [f"From: {row['sender_name']} <{row['sender_email']}>" if row["sender_name"] else f"From: {row['sender_email']}"]
        if row["to_addrs"]:
            lines.append(f"To: {row['to_addrs']}")
        if row["cc_addrs"]:
            lines.append(f"Cc: {row['cc_addrs']}")
        lines.append("Sent: " + time.strftime("%A, %B %d, %Y %I:%M %p", time.localtime(row["date"] or 0)))
        lines.append(f"Subject: {row['subject'] or '(no subject)'}")
        cats = store.message_categories(row)
        if cats:
            lines.append("Category: " + ", ".join(cats))
        if row["flagged"]:
            lines.append("Flagged for follow up")
        if attachments:
            lines.append(f"{len(attachments)} attachment{'s' if len(attachments) != 1 else ''}: " +
                         ", ".join(a["filename"] for a in attachments))
        return "\n".join(lines)

    def show_message(self, row):
        """row must have its body downloaded (body_loaded=1)."""
        self.message_id = row["id"]
        raw = store.raw_message(row["id"])
        self.parsed = mime.parse(raw) if raw else {"attachments": [], "body_html": row["body_html"],
                                                   "body_text": row["body_text"]}
        visible = [a for a in self.parsed["attachments"] if not a["inline"]]
        if self.simple:
            self.browser.inline = {a["content_id"]: a["data"] for a in self.parsed["attachments"] if a["content_id"]}
            header = self._header_text(row, visible)
            head_html = "<p>" + "<br>".join(html_lib.escape(line) for line in header.split("\n")) + "</p>"
            if self.parsed["body_html"] and not self.plain_only:
                body = "<hr>" + self.parsed["body_html"]
            elif self.parsed["body_html"]:
                body = "<p>" + _html_to_plain_linked(self.parsed["body_html"]) + "</p>"
            else:
                body = "<p>" + _text_to_linked_html(self.parsed["body_text"]) + "</p>"
            self.browser.setHtml(head_html + body)
        else:
            from .messagehtml import build_message_html, trusted
            allowed = row["id"] in self.pictures_for or trusted(row["sender_email"])
            page = build_message_html(row, self.parsed, visible, self.plain_only, allowed)
            self.browser.show_document(row["subject"] or "(no subject)", page, allow_remote=allowed)
        self.attachments.clear()
        for i, a in enumerate(self.parsed["attachments"]):
            if a["inline"]:
                continue
            size = a["size"]
            size_text = f"{size / 1048576:.1f} MB" if size > 1048576 else f"{size // 1024 + 1} KB"
            item = QListWidgetItem(f"{a['filename']}, {size_text}")
            item.setData(Qt.ItemDataRole.UserRole, i)
            self.attachments.addItem(item)
        self.att_row.setVisible(self.attachments.count() > 0)
        if self.attachments.count():
            self.attachments.setCurrentRow(0)

    def _current_attachment(self):
        item = self.attachments.currentItem()
        if not item or not self.parsed:
            return None
        return self.parsed["attachments"][item.data(Qt.ItemDataRole.UserRole)]

    def open_attachment(self):
        a = self._current_attachment()
        if not a:
            return
        ext = os.path.splitext(a["filename"])[1].lower()
        if ext in (".exe", ".bat", ".cmd", ".com", ".scr", ".js", ".vbs", ".msi", ".ps1", ".lnk", ".hta"):
            if QMessageBox.warning(self, "EMail", f"{a['filename']} is a program. Programs from email can harm your "
                                   "PC. Open it anyway?", QMessageBox.StandardButton.Yes |
                                   QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        path = temp_copy(a["filename"], a["data"])
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def save_attachment(self):
        a = self._current_attachment()
        if not a:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save attachment",
                                              os.path.join(os.path.expanduser("~"), "Downloads", a["filename"]))
        if path:
            with open(path, "wb") as f:
                f.write(a["data"])

    def save_all(self):
        if not self.parsed:
            return
        folder = QFileDialog.getExistingDirectory(self, "Save all attachments to",
                                                  os.path.join(os.path.expanduser("~"), "Downloads"))
        if not folder:
            return
        for a in self.parsed["attachments"]:
            if a["inline"]:
                continue
            target = os.path.join(folder, a["filename"])
            base, ext = os.path.splitext(target)
            n = 2
            while os.path.exists(target):
                target = f"{base} ({n}){ext}"
                n += 1
            with open(target, "wb") as f:
                f.write(a["data"])

    def print_message(self):
        from PyQt6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter()
        if QPrintDialog(printer, self).exec():
            if self.simple:
                self.browser.document().print(printer)
            else:
                self.browser.print(printer)
