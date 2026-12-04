"""The reading pane, also used in a message's own window.

The message is one read-only document: who it's from, who it's to, when, the subject, how
many attachments, then the message itself. Arrow keys read it line by line, and Tab moves
through its links. Pictures from the internet are not loaded (they can tell senders you
opened the mail); pictures sent inside the message are shown.
"""

import os
import time

from PyQt6.QtCore import QUrl, Qt
from PyQt6.QtGui import QDesktopServices, QImage
from PyQt6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                             QTextBrowser, QVBoxLayout, QWidget)

from .. import mime, store
from .compose import temp_copy


class MessageBrowser(QTextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setAccessibleName("Message")
        self.inline = {}
        self.setTabChangesFocus(False)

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

    def keyPressEvent(self, event):
        # Tab leaves the message (to the attachments or the next pane), like Windows Mail.
        if event.key() == Qt.Key.Key_Tab and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.focusNextChild()
            return
        if event.key() == Qt.Key.Key_Backtab:
            self.focusPreviousChild()
            return
        super().keyPressEvent(event)


class Reader(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.browser = MessageBrowser(self)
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

    def clear(self, text=""):
        self.message_id = 0
        self.parsed = None
        self.browser.inline = {}
        self.browser.setPlainText(text)
        self.attachments.clear()
        self.att_row.hide()

    def show_loading(self, row):
        self.message_id = row["id"]
        self.browser.setPlainText(self._header_text(row, []) + "\n\nDownloading the message…")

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
        self.browser.inline = {a["content_id"]: a["data"] for a in self.parsed["attachments"] if a["content_id"]}
        header = self._header_text(row, visible)
        if self.parsed["body_html"] and not self.plain_only:
            import html as h
            head_html = "<p>" + "<br>".join(h.escape(line) for line in header.split("\n")) + "</p><hr>"
            self.browser.setHtml(head_html + self.parsed["body_html"])
        else:
            self.browser.setPlainText(header + "\n\n" + (self.parsed["body_text"] or ""))
        self.browser.moveCursor(self.browser.textCursor().MoveOperation.Start)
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
            self.browser.document().print(printer)
