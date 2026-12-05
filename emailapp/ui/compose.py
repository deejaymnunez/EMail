"""The window for writing a new message, a reply or a forward."""

import os
import tempfile

from PyQt6.QtCore import QStringListModel, Qt
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (QComboBox, QCompleter, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit,
                             QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
                             QVBoxLayout, QWidget)

from .. import contacts, mime, speech, store
from . import shortcuts


class AddressEdit(QLineEdit):
    """A To/Cc/Bcc box that suggests names and addresses for the part you're typing."""

    def __init__(self, suggestions, parent=None):
        super().__init__(parent)
        self._model = QStringListModel(suggestions, self)
        self._completer = QCompleter(self._model, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.setWidget(self)
        self._completer.activated.connect(self._insert)
        self.textEdited.connect(self._typed)

    def _current_token(self):
        text = self.text()[:self.cursorPosition()]
        return text.split(",")[-1].split(";")[-1].strip()

    def _typed(self, _):
        token = self._current_token()
        if len(token) < 2:
            self._completer.popup().hide()
            return
        self._completer.setCompletionPrefix(token)
        if self._completer.completionCount():
            self._completer.complete()
        else:
            self._completer.popup().hide()

    def _insert(self, value):
        before = self.text()[:self.cursorPosition()]
        after = self.text()[self.cursorPosition():]
        cut = max(before.rfind(","), before.rfind(";"))
        head = before[:cut + 1] + (" " if cut >= 0 else "")
        self.setText(head + value + ", " + after.lstrip(", "))
        self.setCursorPosition(len(head + value) + 2)

    def addresses(self):
        return mime.addresses(self.text().replace(";", ","))


class ComposeWindow(QMainWindow):
    def __init__(self, main, account_id=None, to="", cc="", subject="", body="", in_reply_to="", references="",
                 attachments=(), draft_id=None, title="New message"):
        super().__init__(main)
        self.main = main
        self.engine = main.engine
        self.draft_id = draft_id
        self.in_reply_to = in_reply_to
        self.references = references
        self.temp_files = []
        self.setWindowTitle(f"{title} - EMail")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(820, 640)

        central = QWidget(self)
        layout = QVBoxLayout(central)
        form = QFormLayout()
        self.from_box = QComboBox()
        self.from_box.setAccessibleName("From")
        for acct in store.accounts():
            if acct["provider"] != "local":
                self.from_box.addItem(f"{acct['name']} ({acct['email']})", acct["id"])
        if account_id is not None:
            i = self.from_box.findData(account_id)
            if i >= 0:
                self.from_box.setCurrentIndex(i)
        suggestions = contacts.suggestions()
        self.to_edit = AddressEdit(suggestions)
        self.to_edit.setAccessibleName("To")
        self.cc_edit = AddressEdit(suggestions)
        self.cc_edit.setAccessibleName("Cc")
        self.bcc_edit = AddressEdit(suggestions)
        self.bcc_edit.setAccessibleName("Bcc")
        self.subject_edit = QLineEdit(subject)
        self.subject_edit.setAccessibleName("Subject")
        self.subject_edit.textChanged.connect(lambda t: self.setWindowTitle(f"{t or title} - EMail"))
        self.importance = QComboBox()
        self.importance.setAccessibleName("Importance")
        for label, value in (("Normal importance", "normal"), ("High importance", "high"), ("Low importance", "low")):
            self.importance.addItem(label, value)
        self.to_edit.setText(to)
        self.cc_edit.setText(cc)
        form.addRow("&From:", self.from_box)
        form.addRow("&To:", self.to_edit)
        form.addRow("&Cc:", self.cc_edit)
        form.addRow("&Bcc:", self.bcc_edit)
        form.addRow("&Subject:", self.subject_edit)
        form.addRow("&Importance:", self.importance)
        layout.addLayout(form)

        att_row = QHBoxLayout()
        self.attachments = QListWidget()
        self.attachments.setAccessibleName("Attachments")
        self.attachments.setMaximumHeight(80)
        add_btn = QPushButton("&Attach files…")
        add_btn.clicked.connect(self.attach)
        remove_btn = QPushButton("&Remove attachment")
        remove_btn.clicked.connect(self.remove_attachment)
        att_row.addWidget(self.attachments, 1)
        col = QVBoxLayout()
        col.addWidget(add_btn)
        col.addWidget(remove_btn)
        att_row.addLayout(col)
        layout.addLayout(att_row)
        for path in attachments:
            self._add_attachment(path)

        self.body = QPlainTextEdit()
        self.body.setAccessibleName("Message")
        self.body.setTabChangesFocus(True)
        layout.addWidget(self.body, 1)

        buttons = QHBoxLayout()
        self.send_btn = QPushButton("Send")
        self.send_btn.setAccessibleName("Send")
        self.send_btn.clicked.connect(self.send)
        draft_btn = QPushButton("Save draft")
        draft_btn.clicked.connect(self.save_draft)
        discard_btn = QPushButton("Discard")
        discard_btn.clicked.connect(self.discard)
        for b in (self.send_btn, draft_btn, discard_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.setCentralWidget(central)

        scheme = store.setting("shortcut_scheme")
        for action_name, handler in (("send", self.send), ("save_draft", self.save_draft), ("attach", self.attach)):
            act = QAction(self)
            act.setShortcuts([QKeySequence(k) for k in shortcuts.keys(scheme, action_name)])
            act.triggered.connect(handler)
            self.addAction(act)
        esc = QAction(self)
        esc.setShortcut(QKeySequence("Escape"))
        esc.triggered.connect(self.close)
        self.addAction(esc)

        self.from_box.currentIndexChanged.connect(self._signature_changed)
        self._signature = ""
        self.body.setPlainText(body)
        self._signature_changed()
        self.body.moveCursor(self.body.textCursor().MoveOperation.Start)
        self._original = self._state()
        (self.body if to else self.to_edit).setFocus()

    # ------------------------------------------------------------ helpers

    def _signature_changed(self):
        acct = store.account(self.from_box.currentData()) if self.from_box.count() else None
        new_sig = (acct["signature"] if acct else "") or ""
        text = self.body.toPlainText()
        old_block = f"\n\n{self._signature}" if self._signature else ""
        if old_block and old_block in text:
            text = text.replace(old_block, "", 1)
        if new_sig:
            text = "\n\n" + new_sig + text  # above any quoted message, like Windows Mail
        self._signature = new_sig
        self.body.setPlainText(text)

    def _state(self):
        return (self.to_edit.text(), self.cc_edit.text(), self.bcc_edit.text(), self.subject_edit.text(),
                self.body.toPlainText(), self.attachments.count())

    def _add_attachment(self, path):
        size = os.path.getsize(path) if os.path.exists(path) else 0
        item = QListWidgetItem(f"{os.path.basename(path)}, {size // 1024 + 1} KB")
        item.setData(Qt.ItemDataRole.UserRole, path)
        self.attachments.addItem(item)

    def attach(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Attach files")
        for p in paths:
            self._add_attachment(p)
        if paths:
            speech.speak(f"{len(paths)} attached")

    def remove_attachment(self):
        row = self.attachments.currentRow()
        if row >= 0:
            self.attachments.takeItem(row)

    def _build(self):
        account_id = self.from_box.currentData()
        acct = store.account(account_id)
        from_pair = (acct["display_name"] or "", acct["email"])
        paths = [self.attachments.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.attachments.count())]
        msg, recipients = mime.build(from_pair, self.to_edit.addresses(), self.cc_edit.addresses(),
                                     self.bcc_edit.addresses(), self.subject_edit.text(), self.body.toPlainText(),
                                     paths, self.in_reply_to, self.references, store.setting_bool("compose_html"),
                                     self.importance.currentData())
        return account_id, msg, recipients

    # ------------------------------------------------------------ actions

    def send(self):
        if self.from_box.count() == 0:
            QMessageBox.warning(self, "EMail", "Add an email account before sending mail.")
            return
        if not (self.to_edit.addresses() or self.cc_edit.addresses() or self.bcc_edit.addresses()):
            QMessageBox.warning(self, "EMail", "Type at least one address in To, Cc or Bcc.")
            self.to_edit.setFocus()
            return
        bad = [a for _, a in self.to_edit.addresses() + self.cc_edit.addresses() + self.bcc_edit.addresses()
               if not mime.valid_address(a)]
        if bad:
            text = ("This doesn't look like an email address, so the message wasn't sent: " if len(bad) == 1 else
                    "These don't look like email addresses, so the message wasn't sent: ") + ", ".join(bad)
            speech.speak(text)
            QMessageBox.warning(self, "EMail", text)
            self.to_edit.setFocus()
            return
        if not self.subject_edit.text().strip():
            if QMessageBox.question(self, "EMail", "This message has no subject. Send it anyway?") != \
                    QMessageBox.StandardButton.Yes:
                self.subject_edit.setFocus()
                return
        account_id, msg, recipients = self._build()
        self.engine.send(account_id, msg, recipients, self.draft_id)
        if self.in_reply_to:
            original = store.q1("SELECT id FROM messages WHERE message_id=?", (self.in_reply_to,))
            if original:
                row = store.message(original["id"])
                store.run("UPDATE messages SET answered=1 WHERE id=?", (row["id"],))
                acct = store.account(row["account_id"])
                if acct and acct["provider"] != "local":
                    client = self.engine.client(row["account_id"])
                    self.engine.submit(row["account_id"], client.set_flag, [row], "\\Answered", True)
        self._original = self._state()
        self.close()

    def save_draft(self):
        if self.from_box.count() == 0:
            return
        account_id, msg, _ = self._build()
        self.engine.save_draft(account_id, msg, self.draft_id)
        self._original = self._state()
        speech.speak("Draft saved")

    def discard(self):
        self._original = self._state()
        self.close()

    def closeEvent(self, event):
        if self._state() != self._original and (self.body.toPlainText().strip() or self.subject_edit.text().strip()):
            answer = QMessageBox.question(
                self, "EMail", "Save this message as a draft?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Save:
                self.save_draft()
        for path in self.temp_files:
            try:
                os.remove(path)
            except OSError:
                pass
        super().closeEvent(event)


def temp_copy(filename, data):
    folder = tempfile.mkdtemp(prefix="EMail-")
    path = os.path.join(folder, filename)
    with open(path, "wb") as f:
        f.write(data)
    return path
