"""People: your contacts from every account, plus ones kept on this PC."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
                             QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from .. import contacts, speech, store
from . import worker

LABELS = {"name": "Name", "email": "Email", "email2": "Other email", "phone": "Phone", "mobile": "Mobile",
          "company": "Company", "address": "Address", "birthday": "Birthday", "notes": "Notes"}


class ContactDialog(QDialog):
    def __init__(self, parent, contact=None):
        super().__init__(parent)
        self.setWindowTitle("Edit contact" if contact else "New contact")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.account = QComboBox()
        self.account.setAccessibleName("Save to")
        self.account.addItem("This PC only", 0)
        for acct in store.accounts():
            if contacts.kind(acct):
                self.account.addItem(acct["name"], acct["id"])
        if contact:
            self.account.setCurrentIndex(max(0, self.account.findData(contact["account_id"])))
            self.account.setEnabled(False)
        form.addRow("&Save to:", self.account)
        self.edits = {}
        for key, label in LABELS.items():
            if key == "notes":
                w = QPlainTextEdit(contact[key] if contact else "")
                w.setTabChangesFocus(True)
            else:
                w = QLineEdit(contact[key] if contact else "")
            w.setAccessibleName(label)
            self.edits[key] = w
            form.addRow(f"{label}:", w)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.contact = contact
        self.values = None

    def _ok(self):
        values = {k: (w.toPlainText() if isinstance(w, QPlainTextEdit) else w.text()).strip()
                  for k, w in self.edits.items()}
        if not values["name"] and not values["email"]:
            QMessageBox.warning(self, "EMail", "Type at least a name or an email address.")
            return
        values["account_id"] = self.account.currentData()
        if self.contact:
            values.update(id=self.contact["id"], remote_id=self.contact["remote_id"], etag=self.contact["etag"])
        self.values = values
        self.accept()


class PeopleView(QWidget):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search people")
        self.search.setAccessibleName("Search people")
        self.search.textChanged.connect(self.refresh)
        left.addWidget(self.search)
        self.list = QListWidget()
        self.list.setAccessibleName("People")
        self.list.currentItemChanged.connect(self._show)
        self.list.itemActivated.connect(lambda _: self.email_person())
        left.addWidget(self.list, 1)
        layout.addLayout(left, 1)
        right = QVBoxLayout()
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Contact details")
        right.addWidget(self.details, 1)
        row = QHBoxLayout()
        for label, fn in (("&New contact", self.new_contact), ("&Edit", self.edit), ("&Delete", self.delete),
                          ("Email this &person", self.email_person), ("S&ync people", self.sync)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        right.addLayout(row)
        layout.addLayout(right, 2)
        self.refresh()

    def refresh(self):
        current = self.list.currentItem().data(Qt.ItemDataRole.UserRole) if self.list.currentItem() else None
        self.list.clear()
        names = {a["id"]: a["name"] for a in store.accounts()}
        for c in contacts.all_contacts(self.search.text()):
            text = c["name"] or c["email"]
            if c["name"] and c["email"]:
                text += f", {c['email']}"
            text += f", {names.get(c['account_id'], 'This PC')}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, c["id"])
            self.list.addItem(item)
            if c["id"] == current:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)
        self.list.setAccessibleName(f"People, {self.list.count()}")

    def _contact(self):
        item = self.list.currentItem()
        return store.q1("SELECT * FROM contacts WHERE id=?", (item.data(Qt.ItemDataRole.UserRole),)) if item else None

    def _show(self, *_):
        c = self._contact()
        if not c:
            self.details.setPlainText("")
            return
        self.details.setPlainText("\n".join(f"{label}: {c[key]}" for key, label in LABELS.items() if c[key]))

    def sync(self):
        for acct in store.accounts():
            self.main.engine.sync_extras(acct["id"], quiet=False)
        self.main.show_status("Syncing people…")

    def _save(self, values):
        worker.run(lambda: contacts.save(values), lambda _: (self.refresh(), speech.speak("Contact saved")),
                   lambda exc: QMessageBox.warning(self, "EMail", f"The contact couldn't be saved: {exc}"))

    def new_contact(self, name="", email_addr=""):
        dlg = ContactDialog(self)
        dlg.edits["name"].setText(name or "")
        dlg.edits["email"].setText(email_addr or "")
        if dlg.exec() and dlg.values:
            self._save(dlg.values)

    def edit(self):
        c = self._contact()
        if c:
            dlg = ContactDialog(self, c)
            if dlg.exec() and dlg.values:
                self._save(dlg.values)

    def delete(self):
        c = self._contact()
        if c and QMessageBox.question(self, "EMail", f"Delete {c['name'] or c['email']}?") == QMessageBox.StandardButton.Yes:
            worker.run(lambda: contacts.delete(c), lambda _: (self.refresh(), speech.speak("Contact deleted")),
                       lambda exc: QMessageBox.warning(self, "EMail", f"The contact couldn't be deleted: {exc}"))

    def email_person(self):
        c = self._contact()
        if c and c["email"]:
            self.main.compose(to=f"{c['name']} <{c['email']}>" if c["name"] else c["email"])
