"""Adding an account: choose the service, then sign in. Known services need only the address."""

import webbrowser

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QLabel,
                             QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox,
                             QStackedWidget, QVBoxLayout, QWidget)

from .. import imapsync, oauth, providers, speech, store
from . import worker


class AddAccountDialog(QDialog):
    def __init__(self, parent=None, provider=None, reconnect_account=None):
        super().__init__(parent)
        self.setWindowTitle("Add an account")
        self.resize(560, 520)
        self.account_id = None
        self.reconnect = reconnect_account
        layout = QVBoxLayout(self)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages)

        # Page 1: choose a service
        page1 = QWidget()
        p1 = QVBoxLayout(page1)
        intro = QLabel("Choose an account. Press Enter to continue.")
        p1.addWidget(intro)
        self.choices = QListWidget()
        self.choices.setAccessibleName("Choose an account")
        for key in providers.ORDER:
            p = providers.PROVIDERS[key]
            item = QListWidgetItem(f"{p['label']}. {p['hint']}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.choices.addItem(item)
        self.choices.setCurrentRow(0)
        self.choices.itemActivated.connect(lambda _: self.go_details())
        intro.setBuddy(self.choices)
        p1.addWidget(self.choices)
        self.pages.addWidget(page1)

        # Page 2: details
        page2 = QWidget()
        p2 = QVBoxLayout(page2)
        self.heading = QLabel()
        self.heading.setWordWrap(True)
        self.heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByKeyboard |
                                             Qt.TextInteractionFlag.TextSelectableByMouse)
        p2.addWidget(self.heading)
        form = QFormLayout()
        self.email = QLineEdit()
        self.email.setAccessibleName("Email address")
        self.display_name = QLineEdit()
        self.display_name.setAccessibleName("Your name, as people will see it on your messages")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAccessibleName("Password")
        self.password_label = QLabel("&Password:")
        self.password_label.setBuddy(self.password)
        self.use_password = QCheckBox("Use an app password instead of signing in with Yahoo")
        self.use_password.toggled.connect(lambda _: self._show_auth())
        self.help_btn = QPushButton("Open the page to make an app password")
        self.help_btn.clicked.connect(self._open_help)
        form.addRow("&Email address:", self.email)
        form.addRow("Your &name:", self.display_name)
        form.addRow("", self.use_password)
        form.addRow(self.password_label, self.password)
        form.addRow("", self.help_btn)
        p2.addLayout(form)

        self.server_box = QGroupBox("Server settings")
        sf = QFormLayout(self.server_box)
        self.username = QLineEdit()
        self.username.setAccessibleName("User name, if it's not your email address")
        self.imap_host = QLineEdit()
        self.imap_host.setAccessibleName("Incoming (IMAP) server")
        self.imap_port = QSpinBox()
        self.imap_port.setRange(1, 65535)
        self.imap_port.setValue(993)
        self.imap_port.setAccessibleName("Incoming server port")
        self.smtp_host = QLineEdit()
        self.smtp_host.setAccessibleName("Outgoing (SMTP) server")
        self.smtp_port = QSpinBox()
        self.smtp_port.setRange(1, 65535)
        self.smtp_port.setValue(587)
        self.smtp_port.setAccessibleName("Outgoing server port")
        self.smtp_security = QComboBox()
        self.smtp_security.setAccessibleName("Outgoing server security")
        for label, value in (("STARTTLS (usually port 587)", "starttls"), ("SSL/TLS (usually port 465)", "ssl"),
                             ("None (not recommended)", "none")):
            self.smtp_security.addItem(label, value)
        self.saves_sent = QCheckBox("The server keeps a copy of sent mail by itself")
        self.caldav = QLineEdit()
        self.caldav.setAccessibleName("Calendar (CalDAV) address, optional")
        self.carddav = QLineEdit()
        self.carddav.setAccessibleName("Contacts (CardDAV) address, optional")
        sf.addRow("&User name:", self.username)
        sf.addRow("&Incoming server:", self.imap_host)
        sf.addRow("Incoming p&ort:", self.imap_port)
        sf.addRow("&Outgoing server:", self.smtp_host)
        sf.addRow("Outgoing po&rt:", self.smtp_port)
        sf.addRow("Outgoing &security:", self.smtp_security)
        sf.addRow("", self.saves_sent)
        sf.addRow("&Calendar address:", self.caldav)
        sf.addRow("Contacts a&ddress:", self.carddav)
        p2.addWidget(self.server_box)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        p2.addWidget(self.state)
        p2.addStretch(1)
        self.pages.addWidget(page2)

        self.buttons = QDialogButtonBox()
        self.back_btn = self.buttons.addButton("&Back", QDialogButtonBox.ButtonRole.ResetRole)
        self.next_btn = self.buttons.addButton("&Next", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.back_btn.clicked.connect(lambda: self._page(0))
        self.next_btn.clicked.connect(self._next)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.provider = None
        self._page(0)
        if reconnect_account is not None:
            self._start_reconnect()
        elif provider:
            for i in range(self.choices.count()):
                if self.choices.item(i).data(Qt.ItemDataRole.UserRole) == provider:
                    self.choices.setCurrentRow(i)
            self.go_details()

    def _page(self, n):
        self.pages.setCurrentIndex(n)
        self.back_btn.setVisible(n == 1 and self.reconnect is None)
        self.next_btn.setText("&Next" if n == 0 else "&Sign in")
        if n == 0:
            self.choices.setFocus()

    def _next(self):
        if self.pages.currentIndex() == 0:
            self.go_details()
        else:
            self.sign_in()

    def _auth(self):
        """How this account will sign in. Yahoo uses browser sign-in once EMail has Yahoo's approval."""
        p = providers.preset(self.provider)
        if self.provider == "yahoo" and oauth.yahoo_ready() and not self.use_password.isChecked():
            return "oauth_yahoo"
        return p["auth"]

    def _show_auth(self):
        p = providers.preset(self.provider)
        uses_password = self._auth() == "password"
        self.password.setVisible(uses_password)
        self.password_label.setVisible(uses_password)
        self.help_btn.setVisible(uses_password and bool(p.get("password_help_url")))
        self.use_password.setVisible(self.provider == "yahoo" and oauth.yahoo_ready())

    def go_details(self):
        self.provider = self.choices.currentItem().data(Qt.ItemDataRole.UserRole)
        p = providers.preset(self.provider)
        self.use_password.setChecked(False)
        text = f"{p['label']}. {p['hint']}"
        if self._auth() == "oauth_yahoo":
            text = f"{p['label']}. When you choose Sign in, Yahoo's sign-in page opens in your browser. Sign in " \
                   "with your normal Yahoo password and select Agree. No app password is needed."
        elif p["auth"] == "oauth_google":
            text += " When you choose Sign in, Google's sign-in page opens in your browser. If you're already " \
                    "signed in there, choose your account and select Allow. The first time, Google may say it " \
                    "hasn't verified EMail: choose Advanced, then "Go to EMail for Windows (unsafe)"."
        elif p["auth"] == "oauth_microsoft":
            text += " When you choose Sign in, Microsoft's sign-in page opens in your browser. Choose your " \
                    "account and select Accept."
        self.heading.setText(text)
        self.password_label.setText("&" + p.get("password_label", "Password") + ":")
        self.password.setAccessibleName(p.get("password_label", "Password"))
        self._show_auth()
        self.server_box.setVisible(self.provider == "imap")
        self.state.setText("")
        self._page(1)
        self.email.setFocus()
        speech.speak(text)

    def _open_help(self):
        url = providers.preset(self.provider).get("password_help_url")
        if url:
            webbrowser.open(url)

    def _start_reconnect(self):
        acct = self.reconnect
        self.setWindowTitle(f"Sign in again: {acct['email']}")
        for i in range(self.choices.count()):
            if self.choices.item(i).data(Qt.ItemDataRole.UserRole) == acct["provider"]:
                self.choices.setCurrentRow(i)
        self.go_details()
        self.email.setText(acct["email"])
        self.email.setReadOnly(True)
        self.display_name.setText(acct["display_name"])

    def _busy(self, busy, text=""):
        self.next_btn.setEnabled(not busy)
        self.back_btn.setEnabled(not busy)
        self.state.setText(text)
        if text:
            speech.speak(text)

    def sign_in(self):
        p = dict(providers.preset(self.provider), auth=self._auth())
        email_addr = self.email.text().strip()
        if p["auth"] == "password" and "@" not in email_addr:
            QMessageBox.warning(self, "EMail", "Type your full email address.")
            self.email.setFocus()
            return
        if p["auth"] == "password" and not self.password.text():
            QMessageBox.warning(self, "EMail", "Type the password.")
            self.password.setFocus()
            return
        if self.provider == "imap" and not (self.imap_host.text().strip() and self.smtp_host.text().strip()):
            QMessageBox.warning(self, "EMail", "Type the incoming and outgoing server names.")
            self.imap_host.setFocus()
            return
        if p["auth"] == "oauth_google" and not oauth.google_ready():
            QMessageBox.information(self, "EMail", "Google sign-in isn't set up in this copy of EMail yet. "
                                    "Its client ID can be entered in Settings, Advanced.")
            return
        if p["auth"] == "oauth_microsoft" and not oauth.microsoft_ready():
            QMessageBox.information(self, "EMail", "Microsoft sign-in isn't set up in this copy of EMail yet. "
                                    "Its client ID can be entered in Settings, Advanced.")
            return
        if p["auth"] == "password":
            self._busy(True, "Checking the account…")
            worker.run(self._check_password, self._finished, self._failed)
        else:
            self._busy(True, "Waiting for you to finish signing in in your browser…")
            fn = {"oauth_google": oauth.google_sign_in, "oauth_yahoo": oauth.yahoo_sign_in}.get(
                p["auth"], oauth.microsoft_sign_in)
            worker.run(lambda: fn(email_addr), self._oauth_finished, self._failed)

    def _fields(self, email_addr):
        p = providers.preset(self.provider)
        if self.provider == "imap":
            return dict(imap_host=self.imap_host.text().strip(), imap_port=self.imap_port.value(),
                        smtp_host=self.smtp_host.text().strip(), smtp_port=self.smtp_port.value(),
                        smtp_security=self.smtp_security.currentData(), server_saves_sent=int(self.saves_sent.isChecked()),
                        username=self.username.text().strip(), caldav_url=self.caldav.text().strip(),
                        carddav_url=self.carddav.text().strip())
        return dict(imap_host=p["imap_host"], imap_port=p["imap_port"], smtp_host=p["smtp_host"],
                    smtp_port=p["smtp_port"], smtp_security=p["smtp_security"],
                    server_saves_sent=p["server_saves_sent"], caldav_url=p.get("caldav_url", ""),
                    carddav_url=p.get("carddav_url", ""))

    def _check_password(self):
        """Tries the password against the server before saving the account."""
        email_addr = self.email.text().strip()
        if self.reconnect is not None:
            oauth.set_password(self.reconnect["id"], self.password.text())
            client = imapsync.AccountClient(self.reconnect["id"])
            try:
                client.connect()
            finally:
                client.close()
            return self.reconnect["id"]
        account_id = store.add_account(name=self._name_for(email_addr), email=email_addr,
                                       display_name=self.display_name.text().strip(), provider=self.provider,
                                       auth="password", **self._fields(email_addr))
        oauth.set_password(account_id, self.password.text())
        client = imapsync.AccountClient(account_id)
        try:
            client.connect()
        except Exception:
            store.remove_account(account_id)
            oauth.forget(account_id)
            raise
        finally:
            client.close()
        return account_id

    def _name_for(self, email_addr):
        label = providers.preset(self.provider)["label"].split(" (")[0]
        if self.provider in ("imap", "office365"):
            return email_addr
        same = [a for a in store.accounts() if a["provider"] == self.provider]
        return f"{label}" if not same else f"{label}: {email_addr}"

    def _oauth_finished(self, result):
        email_addr, name, token, first_token = result
        p = dict(providers.preset(self.provider), auth=self._auth())
        if self.reconnect is not None:
            account_id = self.reconnect["id"]
            store.update_account(account_id, auth=p["auth"])
        else:
            existing = store.q1("SELECT id FROM accounts WHERE lower(email)=?", (email_addr.lower(),))
            if existing:
                account_id = existing["id"]
            else:
                account_id = store.add_account(name=self._name_for(email_addr), email=email_addr,
                                               display_name=self.display_name.text().strip() or name,
                                               provider=self.provider, auth=p["auth"], **self._fields(email_addr))
        oauth.save_sign_in(account_id, p["auth"], token, first_token)
        self._finished(account_id)

    def _finished(self, account_id):
        self.account_id = account_id
        self._busy(False, "")
        acct = store.account(account_id)
        speech.speak(f"{acct['email']} is ready.")
        self.accept()

    def _failed(self, exc):
        self._busy(False, "")
        message = str(exc) or exc.__class__.__name__
        QMessageBox.warning(self, "EMail", f"The account couldn't be added.\n\n{message}")
        self.email.setFocus()
