"""Automatic replies (out of office)."""

from PyQt6.QtCore import QDateTime
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                             QLineEdit, QMessageBox, QPlainTextEdit, QVBoxLayout)

from .. import autoreply, speech, store
from . import worker


class AutoReplyDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.setWindowTitle("Automatic replies - EMail")
        self.resize(560, 480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.account = QComboBox()
        self.account.setAccessibleName("Account")
        for acct in store.accounts():
            if autoreply.supported(acct):
                self.account.addItem(f"{acct['name']} ({acct['email']})", acct["id"])
        self.enabled = QCheckBox("Send automatic replies")
        self.subject = QLineEdit()
        self.subject.setAccessibleName("Subject (Gmail only)")
        self.message = QPlainTextEdit()
        self.message.setAccessibleName("Reply message")
        self.message.setTabChangesFocus(True)
        self.scheduled = QCheckBox("Only send during this time")
        self.start = QDateTimeEdit(QDateTime.currentDateTime())
        self.start.setCalendarPopup(True)
        self.start.setAccessibleName("Start")
        self.end = QDateTimeEdit(QDateTime.currentDateTime().addDays(7))
        self.end.setCalendarPopup(True)
        self.end.setAccessibleName("End")
        self.contacts_only = QCheckBox("Only reply to people in my contacts")
        self.state = QLabel("")
        form.addRow("&Account:", self.account)
        form.addRow(self.enabled)
        form.addRow("&Subject:", self.subject)
        form.addRow("&Message:", self.message)
        form.addRow(self.scheduled)
        form.addRow("S&tart:", self.start)
        form.addRow("&End:", self.end)
        form.addRow(self.contacts_only)
        layout.addLayout(form)
        layout.addWidget(self.state)
        if self.account.count() == 0:
            self.state.setText("None of your accounts let other apps change automatic replies. Outlook, Microsoft 365 "
                               "and Gmail accounts do; for Yahoo, use Yahoo Mail's website.")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.account.currentIndexChanged.connect(self.load)
        self.load()

    def _acct(self):
        return store.account(self.account.currentData()) if self.account.count() else None

    def load(self):
        acct = self._acct()
        if not acct:
            return
        self.state.setText("Loading…")
        worker.run(lambda: autoreply.get(acct), self._loaded, self._failed)

    def _loaded(self, d):
        self.enabled.setChecked(d["enabled"])
        self.message.setPlainText(d["message"])
        self.subject.setText(d.get("subject", ""))
        self.contacts_only.setChecked(d["contacts_only"])
        self.scheduled.setChecked(bool(d["start"] and d["end"]))
        if d["start"]:
            self.start.setDateTime(QDateTime.fromSecsSinceEpoch(int(d["start"])))
        if d["end"]:
            self.end.setDateTime(QDateTime.fromSecsSinceEpoch(int(d["end"])))
        self.state.setText("Automatic replies are on." if d["enabled"] else "Automatic replies are off.")

    def _failed(self, exc):
        self.state.setText(f"Couldn't reach the account: {exc}")
        speech.speak(self.state.text())

    def save(self):
        acct = self._acct()
        if not acct:
            self.reject()
            return
        start = self.start.dateTime().toSecsSinceEpoch() if self.scheduled.isChecked() else 0
        end = self.end.dateTime().toSecsSinceEpoch() if self.scheduled.isChecked() else 0
        if start and end <= start:
            QMessageBox.warning(self, "EMail", "The end has to be after the start.")
            return
        args = (acct, self.enabled.isChecked(), self.message.toPlainText(), start, end,
                self.contacts_only.isChecked(), self.subject.text())

        def done(_):
            speech.speak("Automatic replies saved")
            self.accept()
        worker.run(lambda: autoreply.apply(*args), done, self._failed)
