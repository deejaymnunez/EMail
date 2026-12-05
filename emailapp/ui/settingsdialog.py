"""Settings: general behaviour, accounts and signatures, categories, notifications, advanced."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                             QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                             QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .. import oauth, store
from . import shortcuts


def _check(label, key):
    box = QCheckBox(label)
    box.setChecked(store.setting_bool(key))
    box.setProperty("setting", key)
    return box


def _combo(name, options, key):
    box = QComboBox()
    box.setAccessibleName(name)
    for label, value in options:
        box.addItem(label, value)
    i = box.findData(store.setting(key))
    box.setCurrentIndex(max(0, i))
    box.setProperty("setting", key)
    return box


class SettingsDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Settings - EMail")
        self.resize(640, 560)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Settings pages")
        layout.addWidget(self.tabs)
        self.widgets = []

        # General
        general = QWidget()
        g = QFormLayout(general)
        self.scheme = _combo("Keyboard shortcuts", [(v, k) for k, v in shortcuts.NAMES.items()], "shortcut_scheme")
        g.addRow("&Keyboard shortcuts:", self.scheme)
        self.reading = _combo("Reading pane", [("On the right", "right"), ("Below the message list", "bottom"),
                                               ("Off (Enter opens messages in their own window)", "off")], "reading_pane")
        g.addRow("&Reading pane:", self.reading)
        self.mark = _combo("Mark messages as read", [("When I open them with Enter (default)", "on_open"),
                                                     ("When I select them (after 1 second)", "immediately"),
                                                     ("After I've been on them for 5 seconds", "after_5_seconds"),
                                                     ("Never; I'll mark them myself", "never")], "mark_read")
        g.addRow("&Mark as read:", self.mark)
        self.listfmt = _combo("Message list reads", [("Sender first, then subject", "sender_first"),
                                                      ("Subject first, then sender", "subject_first")], "list_format")
        g.addRow("Message &list reads:", self.listfmt)
        for label, key in (("Show a preview of each message in the list", "show_preview"),
                           ("Group messages by conversation", "conversation_view"),
                           ("Focused inbox (sort newsletters and automatic mail into Other)", "focused_inbox"),
                           ("Ask before deleting", "confirm_delete"),
                           ("Send messages with formatting (HTML) as well as plain text", "compose_html")):
            box = _check(label, key)
            g.addRow(box)
            self.widgets.append(box)
        self.sync_minutes = QSpinBox()
        self.sync_minutes.setRange(1, 120)
        self.sync_minutes.setValue(int(store.setting("sync_minutes") or 2))
        self.sync_minutes.setSuffix(" minutes")
        self.sync_minutes.setAccessibleName("Check for new mail every")
        g.addRow("Check for new mail &every:", self.sync_minutes)
        self.close_choice = _combo("When I close the window", [("Keep EMail running in the system tray", "1"),
                                                                ("Exit EMail", "0")], "close_to_tray")
        g.addRow("When I &close the window:", self.close_choice)
        self.start_box = _check("Start EMail in the system tray when I sign in to Windows", "start_with_windows")
        g.addRow(self.start_box)
        self.widgets += [self.scheme, self.reading, self.mark, self.listfmt, self.close_choice, self.start_box]
        self.tabs.addTab(general, "&General")

        # Notifications
        notes = QWidget()
        n = QVBoxLayout(notes)
        for label, key in (("Show a Windows notification for new mail", "notify_new_mail"),
                           ("Have my screen reader announce new mail", "announce_new_mail"),
                           ("Play a sound for new mail", "play_sound")):
            box = _check(label, key)
            n.addWidget(box)
            self.widgets.append(box)
        n.addStretch(1)
        self.tabs.addTab(notes, "&Notifications")

        # Accounts
        accounts = QWidget()
        outer = QVBoxLayout(accounts)
        top = QFormLayout()
        self.default_account = QComboBox()
        self.default_account.setAccessibleName("Default account, used for new messages. Replies come from the "
                                               "account the message was sent to.")
        top.addRow("&Default account:", self.default_account)
        outer.addLayout(top)
        a = QHBoxLayout()
        outer.addLayout(a)
        self.account_list = QListWidget()
        self.account_list.setAccessibleName("Accounts")
        self.account_list.currentRowChanged.connect(self._load_account)
        a.addWidget(self.account_list, 1)
        right = QFormLayout()
        self.acct_name = QLineEdit()
        self.acct_name.setAccessibleName("Account name, shown in the folder list")
        self.acct_display = QLineEdit()
        self.acct_display.setAccessibleName("Your name on messages you send")
        self.acct_signature = QPlainTextEdit()
        self.acct_signature.setAccessibleName("Signature")
        self.acct_signature.setTabChangesFocus(True)
        right.addRow("Account &name:", self.acct_name)
        right.addRow("Your &name:", self.acct_display)
        right.addRow("&Signature:", self.acct_signature)
        save_acct = QPushButton("Save account changes")
        save_acct.clicked.connect(self._save_account)
        relogin = QPushButton("Sign in again or change password")
        relogin.clicked.connect(self._relogin)
        remove = QPushButton("Remove this account")
        remove.clicked.connect(self._remove_account)
        add = QPushButton("Add an account…")
        add.clicked.connect(self._add_account)
        for b in (save_acct, relogin, remove, add):
            right.addRow(b)
        a.addLayout(right, 2)
        self.tabs.addTab(accounts, "&Accounts")

        # Categories
        cats = QWidget()
        c = QHBoxLayout(cats)
        self.cat_list = QListWidget()
        self.cat_list.setAccessibleName("Categories")
        c.addWidget(self.cat_list, 1)
        col = QVBoxLayout()
        for label, fn in (("Add category…", self._add_cat), ("Rename…", self._rename_cat),
                          ("Change colour…", self._color_cat), ("Delete", self._delete_cat)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            col.addWidget(b)
        col.addStretch(1)
        c.addLayout(col)
        self.tabs.addTab(cats, "&Categories")

        # Pictures: senders whose pictures always download, like Outlook's safe senders
        pics = QWidget()
        pl = QHBoxLayout(pics)
        self.trusted_list = QListWidget()
        self.trusted_list.setAccessibleName("Senders whose pictures are always downloaded")
        pl.addWidget(self.trusted_list, 1)
        pcol = QVBoxLayout()
        remove_trusted = QPushButton("&Remove sender")
        remove_trusted.clicked.connect(self._remove_trusted)
        pcol.addWidget(remove_trusted)
        pcol.addStretch(1)
        pl.addLayout(pcol)
        self.tabs.addTab(pics, "&Pictures")
        self._fill_trusted()

        # Advanced
        adv = QWidget()
        f = QFormLayout(adv)
        info = QLabel("Sign-in registrations. You only need these if you build EMail yourself or use your own "
                      "Google Cloud or Microsoft app registration. Leave them empty to use the ones built in.")
        info.setWordWrap(True)
        f.addRow(info)
        self.google_id = QLineEdit(store.setting("google_client_id"))
        self.google_id.setAccessibleName("Google client ID")
        self.google_secret = QLineEdit(store.setting("google_client_secret"))
        self.google_secret.setAccessibleName("Google client secret")
        self.ms_id = QLineEdit(store.setting("microsoft_client_id"))
        self.ms_id.setAccessibleName("Microsoft application (client) ID")
        f.addRow("&Google client ID:", self.google_id)
        f.addRow("Google client &secret:", self.google_secret)
        f.addRow("&Microsoft client ID:", self.ms_id)
        self.yahoo_id = QLineEdit(store.setting("yahoo_client_id"))
        self.yahoo_id.setAccessibleName("Yahoo client ID")
        self.yahoo_secret = QLineEdit(store.setting("yahoo_client_secret"))
        self.yahoo_secret.setAccessibleName("Yahoo client secret")
        self.yahoo_redirect = QLineEdit(store.setting("yahoo_redirect_uri"))
        self.yahoo_redirect.setAccessibleName("Yahoo redirect address, empty for the built-in one")
        f.addRow("&Yahoo client ID:", self.yahoo_id)
        f.addRow("Yahoo client s&ecret:", self.yahoo_secret)
        f.addRow("Yahoo &redirect address:", self.yahoo_redirect)
        state = QLabel(f"Google sign-in: {'ready' if oauth.google_ready() else 'not set up'}. "
                       f"Microsoft sign-in: {'ready' if oauth.microsoft_ready() else 'not set up'}. "
                       f"Yahoo sign-in: {'ready' if oauth.yahoo_ready() else 'not set up (Yahoo uses app passwords)'}.")
        state.setWordWrap(True)
        f.addRow(state)
        self.tabs.addTab(adv, "A&dvanced")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fill_accounts()
        self._fill_cats()

    # ------------------------------------------------------------ accounts

    def _fill_accounts(self, select_id=None):
        chosen = self.default_account.currentData() if self.default_account.count() else store.default_account_id()
        self.default_account.clear()
        for acct in store.accounts():
            if acct["provider"] != "local":
                self.default_account.addItem(f"{acct['name']}, {acct['email']}", acct["id"])
        i = self.default_account.findData(chosen)
        if i < 0:
            i = self.default_account.findData(store.default_account_id())
        self.default_account.setCurrentIndex(max(0, i))
        self.account_list.clear()
        for acct in store.accounts():
            item = QListWidgetItem(f"{acct['name']}, {acct['email']}")
            item.setData(Qt.ItemDataRole.UserRole, acct["id"])
            self.account_list.addItem(item)
            if acct["id"] == select_id:
                self.account_list.setCurrentItem(item)
        if self.account_list.currentRow() < 0 and self.account_list.count():
            self.account_list.setCurrentRow(0)

    def _current_account(self):
        item = self.account_list.currentItem()
        return store.account(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _load_account(self, _row):
        acct = self._current_account()
        self.acct_name.setText(acct["name"] if acct else "")
        self.acct_display.setText(acct["display_name"] if acct else "")
        self.acct_signature.setPlainText(acct["signature"] if acct else "")

    def _save_account(self):
        acct = self._current_account()
        if not acct:
            return
        store.update_account(acct["id"], name=self.acct_name.text().strip() or acct["email"],
                             display_name=self.acct_display.text().strip(),
                             signature=self.acct_signature.toPlainText().rstrip())
        self._fill_accounts(acct["id"])
        self.main.refresh_nav()

    def _relogin(self):
        acct = self._current_account()
        if acct and acct["provider"] != "local":
            self.main.sign_in_again(acct["id"])

    def _remove_account(self):
        acct = self._current_account()
        if not acct:
            return
        if QMessageBox.question(self, "EMail", f"Remove {acct['email']} from EMail? The mail stays on the server; "
                                "only this PC's copy is removed.") != QMessageBox.StandardButton.Yes:
            return
        self.main.remove_account(acct["id"])
        self._fill_accounts()

    def _add_account(self):
        self.main.add_account()
        self._fill_accounts()

    # ------------------------------------------------------------ pictures

    def _fill_trusted(self):
        self.trusted_list.clear()
        for r in store.q("SELECT email FROM trusted_senders ORDER BY email"):
            self.trusted_list.addItem(r["email"])
        if self.trusted_list.count() == 0:
            self.trusted_list.addItem("No senders yet. Use \"Always download pictures\" in a message to add one.")

    def _remove_trusted(self):
        item = self.trusted_list.currentItem()
        if item and "@" in item.text():
            store.run("DELETE FROM trusted_senders WHERE email=?", (item.text(),))
            self._fill_trusted()

    # ---------------------------------------------------------- categories

    def _fill_cats(self, select=None):
        self.cat_list.clear()
        for cat in store.categories():
            item = QListWidgetItem(cat["name"])
            item.setData(Qt.ItemDataRole.UserRole, cat["name"])
            self.cat_list.addItem(item)
            if cat["name"] == select:
                self.cat_list.setCurrentItem(item)

    def _add_cat(self):
        name, ok = QInputDialog.getText(self, "Add category", "Category name:")
        if ok and name.strip():
            store.run("INSERT OR IGNORE INTO categories(name, sort) VALUES (?, 99)", (name.strip(),))
            self._fill_cats(name.strip())

    def _rename_cat(self):
        item = self.cat_list.currentItem()
        if not item:
            return
        old = item.data(Qt.ItemDataRole.UserRole)
        name, ok = QInputDialog.getText(self, "Rename category", "New name:", text=old)
        if ok and name.strip() and name.strip() != old:
            new = name.strip()
            store.run("UPDATE categories SET name=? WHERE name=?", (new, old))
            for row in store.q("SELECT id, categories FROM messages WHERE categories LIKE ?", (f"%{old}%",)):
                cats = [new if c == old else c for c in store.message_categories(row)]
                store.set_message_categories(row["id"], cats)
            store.run("UPDATE rules SET action_value=? WHERE action='category' AND action_value=?", (new, old))
            self._fill_cats(new)

    def _color_cat(self):
        item = self.cat_list.currentItem()
        if not item:
            return
        color = QColorDialog.getColor(parent=self, title="Category colour")
        if color.isValid():
            store.run("UPDATE categories SET color=? WHERE name=?", (color.name(), item.data(Qt.ItemDataRole.UserRole)))

    def _delete_cat(self):
        item = self.cat_list.currentItem()
        if not item:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        store.run("DELETE FROM categories WHERE name=?", (name,))
        for row in store.q("SELECT id, categories FROM messages WHERE categories LIKE ?", (f"%{name}%",)):
            store.set_message_categories(row["id"], [c for c in store.message_categories(row) if c != name])
        self._fill_cats()

    # ------------------------------------------------------------------ save

    def save(self):
        for w in self.widgets:
            key = w.property("setting")
            if isinstance(w, QCheckBox):
                store.set_setting(key, w.isChecked())
            elif isinstance(w, QComboBox):
                store.set_setting(key, w.currentData())
        store.set_setting("sync_minutes", self.sync_minutes.value())
        if self.default_account.count():
            store.set_setting("default_account", self.default_account.currentData())
        store.set_setting("google_client_id", self.google_id.text().strip())
        store.set_setting("google_client_secret", self.google_secret.text().strip())
        store.set_setting("microsoft_client_id", self.ms_id.text().strip())
        store.set_setting("yahoo_client_id", self.yahoo_id.text().strip())
        store.set_setting("yahoo_client_secret", self.yahoo_secret.text().strip())
        store.set_setting("yahoo_redirect_uri", self.yahoo_redirect.text().strip())
        if self.account_list.currentItem():
            self._save_account()
        self.accept()
