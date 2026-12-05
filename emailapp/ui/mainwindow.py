"""EMail's main window, laid out like Windows Mail: folders on the left, the message list in
the middle, and the reading pane on the right. F6 moves between them. Calendar and People
are one keystroke away (Ctrl+2 and Ctrl+3)."""

import logging
import os
import time

from PyQt6.QtCore import QByteArray, QEvent, QSize, Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QIcon, QKeySequence
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit,
                             QMainWindow, QMenu, QMessageBox, QProgressDialog, QPushButton, QSplitter,
                             QStackedWidget, QSystemTrayIcon, QTabBar, QToolBar, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

from .. import mime, pstimport, speech, startup, store
from ..engine import Engine
from ..paths import resource_path
from ..version import APP_NAME, FULL_VERSION
from . import shortcuts, worker
from .accountdialog import AddAccountDialog
from .autoreplydialog import AutoReplyDialog
from .calendarview import CalendarView
from .compose import ComposeWindow
from .messagelist import MessageList
from .peopleview import PeopleView
from .reader import Reader
from .rulesdialog import RulesDialog
from .settingsdialog import SettingsDialog

log = logging.getLogger("EMail")
NAV_ROLE = Qt.ItemDataRole.UserRole
ROLE_ORDER = {"inbox": 0, "drafts": 1, "sent": 2, "archive": 3, "junk": 4, "trash": 5, "all": 6, "other": 7}
ROLE_LABEL = {"inbox": "Inbox", "drafts": "Drafts", "sent": "Sent items", "archive": "Archive", "junk": "Junk email",
              "trash": "Deleted items"}


class MessageWindow(QMainWindow):
    """A message opened in its own window (Enter with the reading pane off, or Ctrl+O)."""

    def __init__(self, main, message_id):
        super().__init__(main)
        self.main = main
        self.message_id = message_id
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        row = store.message(message_id)
        self.setWindowTitle(f"{row['subject'] or '(no subject)'} - {APP_NAME}")
        central = QWidget(self)
        layout = QVBoxLayout(central)
        self.reader = Reader(central)
        self.reader.plain_only = main.reader.plain_only
        layout.addWidget(self.reader, 1)
        # Buttons Tab reaches after the message and its attachments.
        buttons = QHBoxLayout()
        scheme = store.setting("shortcut_scheme")
        for label, name, fn in (("&Reply", "reply", lambda: main.reply(message_id)),
                                ("Reply &all", "reply_all", lambda: main.reply(message_id, everyone=True)),
                                ("&Forward", "forward", lambda: main.forward(message_id)),
                                ("&Delete", None, self._delete),
                                ("&Links in this message", None, self.reader.show_links),
                                ("&Print", "print", self.reader.print_message),
                                ("&Close", None, self.close)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            buttons.addWidget(button)
            if name:
                act = QAction(self)
                act.setShortcuts([QKeySequence(k) for k in shortcuts.keys(scheme, name)])
                act.triggered.connect(fn)
                self.addAction(act)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.setCentralWidget(central)
        esc = QAction(self)
        esc.setShortcut(QKeySequence("Escape"))
        esc.triggered.connect(self.close)
        self.addAction(esc)
        # The same keys while the focus is inside the message (Edge's viewer).
        self.reader.on_key = {
            "escape": self.close, "ctrl+r": lambda: main.reply(message_id),
            "ctrl+shift+r": lambda: main.reply(message_id, everyone=True),
            "ctrl+f": lambda: main.forward(message_id), "delete": self._delete, "ctrl+d": self._delete,
            "ctrl+p": self.reader.print_message,
        }
        self.resize(820, 700)
        sender = row["sender_name"] or row["sender_email"] or "unknown sender"
        self.reader.browser.setAccessibleName(f"Message from {sender}")
        if row["body_loaded"] or store.account(row["account_id"])["provider"] == "local":
            self.reader.show_message(row)
        else:
            self.reader.show_loading(row)
            main.engine.body_ready.connect(self._ready)
            main.engine.load_body(message_id)
        self.reader.focus_message()

    def _ready(self, mid):
        if mid == self.message_id and store.message(mid):
            self.reader.show_message(store.message(mid))
            self.reader.focus_message()

    def closeEvent(self, event):
        try:
            self.main.engine.body_ready.disconnect(self._ready)
        except (TypeError, RuntimeError):
            pass
        super().closeEvent(event)
        # Back to the same message in the list.
        self.main.activateWindow()
        self.main.list.setFocus()

    def _delete(self):
        self.main.engine.delete([self.message_id])
        self.close()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        icon_path = resource_path("EMail.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        self.resize(1200, 760)
        self.engine = Engine()
        self._quitting = False
        self._maximized = True
        self.view = ("all_inboxes", 0)
        self.search_text = ""
        self._mark_timer = QTimer(self)
        self._mark_timer.setSingleShot(True)
        self._mark_timer.timeout.connect(self._mark_current_read)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(250)
        self._reload_timer.timeout.connect(self.reload_list)
        self._windows = []
        self._pending_pane = 0
        self._pane_timer = QTimer(self)
        self._pane_timer.setSingleShot(True)
        self._pane_timer.setInterval(400)
        self._pane_timer.timeout.connect(self._show_in_pane)

        self._build_panes()
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_tray()
        self.statusBar().showMessage("Ready")

        e = self.engine
        e.folders_changed.connect(lambda _: self.refresh_nav())
        e.messages_changed.connect(self._reload_timer.start)
        e.new_mail.connect(self._new_mail)
        e.body_ready.connect(self._body_ready)
        e.status.connect(self.show_status)
        e.error.connect(self._error)
        e.sign_in_needed.connect(self._sign_in_needed)
        e.sent.connect(lambda _: speech.speak("Message sent"))
        e.extra_synced.connect(self._extras_synced)

        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self.sync_all_quiet)
        self._apply_settings()
        self.reminder_timer = QTimer(self)
        self.reminder_timer.timeout.connect(self._check_reminders)
        self.reminder_timer.start(30_000)
        self._last_reminder_check = time.time()

        self.refresh_nav()
        self.reload_list()
        QTimer.singleShot(300, self._startup)
        QTimer.singleShot(1500, speech.warm_up)

    # ---------------------------------------------------------------- layout

    def _build_panes(self):
        self.stack = QStackedWidget()
        self.nav = QTreeWidget()
        self.nav.setHeaderHidden(True)
        self.nav.setAccessibleName("Folders")
        self.nav.currentItemChanged.connect(self._nav_changed)
        self.nav.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.nav.customContextMenuRequested.connect(self._nav_menu)
        self.nav.setMinimumWidth(220)

        mail = QWidget()
        mail_layout = QVBoxLayout(mail)
        mail_layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setAccessibleName("Search mail. Type and press Enter. Escape clears.")
        self.search.returnPressed.connect(self.run_search)
        self.search.installEventFilter(self)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Search in")
        self.scope.addItem("All accounts", "all")
        self.scope.addItem("Current folder", "folder")
        self.filter = QComboBox()
        self.filter.setAccessibleName("Show")
        for label, value in (("All", "all"), ("Unread", "unread"), ("Flagged", "flagged"),
                             ("Has attachments", "attachments"), ("Categorized", "categorized")):
            self.filter.addItem(label, value)
        self.filter.currentIndexChanged.connect(self.reload_list)
        top.addWidget(self.search, 2)
        top.addWidget(self.scope)
        top.addWidget(self.filter)
        mail_layout.addLayout(top)
        self.focus_tabs = QTabBar()
        self.focus_tabs.addTab("Focused")
        self.focus_tabs.addTab("Other")
        self.focus_tabs.setAccessibleName("Focused or Other")
        self.focus_tabs.currentChanged.connect(lambda _: self.reload_list())
        mail_layout.addWidget(self.focus_tabs)
        self.list = MessageList()
        self.list.current_message_changed.connect(self._message_selected)
        self.list.activated_message.connect(self._message_activated)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(lambda pos: self.message_menu.exec(self.list.viewport().mapToGlobal(pos)))
        self.reader = Reader()
        self.reader.plain_only = store.setting_bool("plain_text")
        self.reader.on_key = {
            "escape": lambda: self.list.setFocus(), "f6": lambda: self.cycle_pane(1),
            "shift+f6": lambda: self.cycle_pane(-1),
            "ctrl+r": lambda: self.reply(self.list.current_id()),
            "ctrl+shift+r": lambda: self.reply(self.list.current_id(), everyone=True),
            "ctrl+f": lambda: self.forward(self.list.current_id()),
            "ctrl+n": lambda: self.compose(), "f5": self.sync_all_loud, "f9": self.sync_all_loud,
        }
        self.mail_split = QSplitter(Qt.Orientation.Horizontal)
        self.mail_split.addWidget(self.list)
        self.mail_split.addWidget(self.reader)
        self.mail_split.setStretchFactor(0, 2)
        self.mail_split.setStretchFactor(1, 3)
        mail_layout.addWidget(self.mail_split, 1)

        self.calendar = CalendarView(self)
        self.people = PeopleView(self)
        self.stack.addWidget(mail)
        self.stack.addWidget(self.calendar)
        self.stack.addWidget(self.people)

        outer = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.new_btn = QPushButton("New mail")
        self.new_btn.clicked.connect(lambda: self.compose())
        left_layout.addWidget(self.new_btn)
        left_layout.addWidget(self.nav, 1)
        switch = QHBoxLayout()
        for label, idx in (("Mail", 0), ("Calendar", 1), ("People", 2)):
            b = QPushButton(label)
            b.setAccessibleName(f"Switch to {label}")
            b.clicked.connect(lambda _, i=idx: self.go(i))
            switch.addWidget(b)
        left_layout.addLayout(switch)
        outer.addWidget(left)
        outer.addWidget(self.stack)
        outer.setStretchFactor(1, 1)
        outer.setSizes([260, 940])
        self.setCentralWidget(outer)

    def _act(self, text, fn, name=None, checkable=False):
        act = QAction(text, self)
        if name:
            act.setProperty("shortcut_name", name)
        act.setCheckable(checkable)
        act.triggered.connect(fn)
        self.addAction(act)
        return act

    def _build_actions(self):
        A = self._act
        self.a_new = A("&New mail", lambda: self.compose(), "new_message")
        self.a_reply = A("&Reply", lambda: self.reply(self.list.current_id()), "reply")
        self.a_reply_all = A("Reply &all", lambda: self.reply(self.list.current_id(), everyone=True), "reply_all")
        self.a_forward = A("&Forward", lambda: self.forward(self.list.current_id()), "forward")
        self.a_read = A("Mark as &read", lambda: self._set_seen(True), "mark_read")
        self.a_unread = A("Mark as &unread", lambda: self._set_seen(False), "mark_unread")
        self.a_flag = A("&Flag or unflag", self.toggle_flag, "flag")
        self.a_delete = A("&Delete", self.delete_selected, "delete")
        self.a_archive = A("Arc&hive", self.archive_selected, "archive")
        self.a_move = A("&Move to…", self.move_selected, "move")
        self.a_categorize = A("Ca&tegorize…", self.categorize_selected, "categorize")
        self.a_focused = A("Move to Foc&used (always for this sender)", lambda: self.set_focus_for_sender(True))
        self.a_other = A("Move to &Other (always for this sender)", lambda: self.set_focus_for_sender(False))
        self.a_focus_toggle = A("Switch between Focused and Other", self.toggle_focus_tab, "focused_toggle")
        self.a_open = A("&Open in a new window", lambda: self.open_window(self.list.current_id()), "open_message")
        self.a_print = A("&Print…", self.reader.print_message, "print")
        self.a_sync = A("&Sync", self.sync_all_loud, "sync")
        self.a_search = A("&Search", self.focus_search, "search")
        self.a_go_mail = A("&Mail", lambda: self.go(0), "go_mail")
        self.a_go_cal = A("&Calendar", lambda: self.go(1), "go_calendar")
        self.a_go_people = A("&People", lambda: self.go(2), "go_people")
        self.a_go_inbox = A("Go to &Inbox", self.go_inbox, "go_inbox")
        self.a_next_pane = A("Next pane", lambda: self.cycle_pane(1), "next_pane")
        self.a_prev_pane = A("Previous pane", lambda: self.cycle_pane(-1), "prev_pane")
        self.a_settings = A("&Settings", self.open_settings, "settings")
        self.a_new_event = A("New &event", lambda: (self.go(1), self.calendar.new_event()), "new_event")
        self.a_new_contact = A("New &contact", lambda: (self.go(2), self.people.new_contact()), "new_contact")
        self.a_conversations = A("Group by &conversation", self._toggle_conversations, checkable=True)
        self.a_focused_inbox = A("&Focused inbox", self._toggle_focused, checkable=True)
        self.a_plain = A("Show messages as &plain text", self._toggle_plain, checkable=True)
        self.a_plain.setChecked(store.setting_bool("plain_text"))
        self.a_simple = A("Use the simple message &view (no browse mode; takes effect after restarting EMail)",
                          self._toggle_simple, checkable=True)
        self.a_simple.setChecked(store.setting_bool("simple_view"))
        self.list_only = [self.a_delete, self.a_archive, self.a_flag]
        self.apply_shortcuts()

    def apply_shortcuts(self):
        scheme = store.setting("shortcut_scheme")
        for act in self.actions():
            name = act.property("shortcut_name")
            if name:
                act.setShortcuts([QKeySequence(k) for k in shortcuts.keys(scheme, name)])
        # Delete, Backspace and Insert act on messages only while the message list has the focus,
        # so they still edit text in the search box.
        for act in self.list_only:
            act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.removeAction(act)
            self.list.addAction(act)

    def _build_menus(self):
        mb = self.menuBar()
        f = mb.addMenu("&File")
        f.addAction(self.a_new)
        f.addAction(self.a_new_event)
        f.addAction(self.a_new_contact)
        f.addSeparator()
        f.addAction(self._act("New &folder…", self.new_folder))
        f.addAction(self._act("&Add an account…", lambda: self.add_account()))
        f.addAction(self._act("&Import an Outlook data file (.pst)…", self.import_pst))
        f.addSeparator()
        f.addAction(self.a_print)
        f.addAction(self._act("E&xit", self.quit_app))

        m = mb.addMenu("&Message")
        self.message_menu = m
        for a in (self.a_reply, self.a_reply_all, self.a_forward, None, self.a_read, self.a_unread, self.a_flag,
                  self.a_categorize, None, self.a_move, self.a_archive, self.a_delete, None, self.a_focused,
                  self.a_other, None, self.a_open):
            m.addSeparator() if a is None else m.addAction(a)
        m.addAction(self._act("Add the sender to &People", self.add_sender_to_people))
        m.addAction(self._act("Make a rule from this &message…", self.rule_from_message))

        v = mb.addMenu("&View")
        for a in (self.a_go_mail, self.a_go_cal, self.a_go_people, self.a_go_inbox, None, self.a_conversations,
                  self.a_focused_inbox, self.a_focus_toggle, self.a_plain, self.a_simple):
            v.addSeparator() if a is None else v.addAction(a)
        pane = v.addMenu("&Reading pane")
        group = QActionGroup(self)
        for label, value in (("On the &right", "right"), ("&Below the list", "bottom"), ("&Off", "off")):
            act = QAction(label, self, checkable=True)
            act.setChecked(store.setting("reading_pane") == value)
            act.triggered.connect(lambda _, v=value: (store.set_setting("reading_pane", v), self._apply_settings()))
            group.addAction(act)
            pane.addAction(act)

        t = mb.addMenu("&Tools")
        t.addAction(self.a_sync)
        t.addAction(self.a_search)
        t.addAction(self._act("&Rules…", lambda: RulesDialog(self).exec()))
        t.addAction(self._act("&Automatic replies…", lambda: AutoReplyDialog(self).exec()))
        t.addAction(self._act("Mark the whole folder as &read", self.mark_folder_read))
        t.addAction(self._act("Search the &server for older mail in this folder", self.server_search))
        t.addAction(self._act("Send messages waiting in the &Outbox", self.engine.retry_outbox))
        t.addSeparator()
        t.addAction(self.a_settings)

        h = mb.addMenu("&Help")
        h.addAction(self._act("&Keyboard shortcuts", self.show_shortcuts))
        h.addAction(self._act("&About EMail", self.about))

    def _build_toolbar(self):
        bar = QToolBar("Commands")
        bar.setAccessibleName("Commands")
        bar.setObjectName("commands")
        bar.setIconSize(QSize(16, 16))
        for a in (self.a_new, self.a_reply, self.a_reply_all, self.a_forward, self.a_delete, self.a_archive,
                  self.a_flag, self.a_move, self.a_sync, self.a_settings):
            bar.addAction(a)
        bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.addToolBar(bar)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self.windowIcon() if not self.windowIcon().isNull() else
                                    QApplication.style().standardIcon(QApplication.style().StandardPixmap.SP_DialogOkButton), self)
        self.tray.setToolTip(APP_NAME)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(lambda: (self.show_window(), self.go_inbox()))
        menu = QMenu(self)
        menu.addAction("&Open EMail", self.show_window)
        menu.addAction("&New message", lambda: self.compose())
        menu.addAction("&Check for new mail", self.sync_all_loud)
        menu.addSeparator()
        menu.addAction("E&xit", self.quit_app)
        self.tray_menu = menu
        self.tray.setContextMenu(menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    # --------------------------------------------------- window and tray

    def restore_window_state(self):
        """Opens the window the way it was left: maximized stays maximized. The first time, maximized."""
        geometry = store.setting("window_geometry")
        if geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode()))
            except Exception:
                pass
        self._maximized = store.setting("window_maximized", "1") != "0"

    def save_window_state(self):
        if self.isVisible() and not self.isMinimized():
            self._maximized = self.isMaximized()
        store.set_setting("window_maximized", self._maximized)
        try:
            store.set_setting("window_geometry", bytes(self.saveGeometry().toBase64()).decode())
        except Exception:
            pass

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized() and self.isVisible():
            self._maximized = self.isMaximized()
            store.set_setting("window_maximized", self._maximized)

    def show_window(self):
        """Brings EMail back (from the tray, or another copy being opened), keeping it maximized if it was."""
        if self._maximized:
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(100, self.list.setFocus)

    def handle_message_from_other_copy(self, text):
        if text.lower().startswith("mailto:"):
            self.show_window()
            self.open_mailto(text)
        elif text != "tray":
            self.show_window()

    def open_mailto(self, mailto):
        from urllib.parse import parse_qs, unquote, urlparse
        parts = urlparse(mailto)
        query = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
        self.compose(to=unquote(parts.path), cc=query.get("cc", ""), subject=query.get("subject", ""),
                     body=query.get("body", ""))

    def quit_app(self):
        self._quitting = True
        self.close()

    def _apply_settings(self):
        minutes = max(1, int(store.setting("sync_minutes") or 2))
        self.sync_timer.start(minutes * 60_000)
        pane = store.setting("reading_pane")
        self.reader.setVisible(pane != "off")
        self.mail_split.setOrientation(Qt.Orientation.Vertical if pane == "bottom" else Qt.Orientation.Horizontal)
        self.a_conversations.setChecked(store.setting_bool("conversation_view"))
        self.a_focused_inbox.setChecked(store.setting_bool("focused_inbox"))
        self.apply_shortcuts()
        self._update_focus_tabs()
        self.list._signature = None
        self.reload_list()

    # ---------------------------------------------------------------- startup

    def _startup(self):
        if not store.accounts():
            speech.speak("Welcome to EMail. Let's add your first account.")
            self.add_account()
        else:
            self.sync_all_quiet()
            for acct in store.accounts():
                self.engine.sync_extras(acct["id"])
            self.engine.retry_outbox()
        self.list.setFocus()

    def closeEvent(self, event):
        keep = (store.setting_bool("close_to_tray") and not self._quitting
                and QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible())
        self.save_window_state()
        if keep:
            # Keep running in the system tray: mail keeps syncing and new mail is still announced.
            event.ignore()
            self.hide()
            if not store.setting_bool("tray_hint_given"):
                store.set_setting("tray_hint_given", True)
                speech.speak("EMail is still running in the system tray. To quit, use Exit on the File menu.")
            return
        self.engine.shutdown()
        self.tray.hide()
        super().closeEvent(event)
        QApplication.quit()

    def show_status(self, text):
        self.statusBar().showMessage(text, 15000)

    def _error(self, text):
        self.show_status(text)
        speech.speak(text)
        QMessageBox.warning(self, APP_NAME, text)

    # ------------------------------------------------------------------ nav

    def _nav_spec(self):
        """The folder list as data: [(key, parent key, label, action)]. key is unique per row."""
        unread = {r["folder_id"]: r["n"] for r in store.q(
            "SELECT folder_id, COUNT(*) AS n FROM messages WHERE seen=0 GROUP BY folder_id")}
        totals = {r["folder_id"]: r["n"] for r in store.q(
            "SELECT folder_id, COUNT(*) AS n FROM messages GROUP BY folder_id")}
        inbox_unread = sum(unread.get(i, 0) for i in store.inbox_ids())
        flagged_n = store.q1("SELECT COUNT(*) AS n FROM messages WHERE flagged=1")["n"]
        spec = [(("all_inboxes", 0), None, f"All inboxes{f', {inbox_unread} unread' if inbox_unread else ''}",
                 ("all_inboxes", 0)),
                (("flagged", 0), None, f"Flagged{f', {flagged_n}' if flagged_n else ''}", ("flagged", 0))]
        for acct in store.accounts():
            folders = store.folders(acct["id"])
            inbox = next((f for f in folders if f["role"] == "inbox"), None)
            n = unread.get(inbox["id"], 0) if inbox else 0
            label = acct["name"] + (f", {n} unread" if n else "")
            if acct["status"]:
                label += f", {acct['status']}"
            akey = ("account", acct["id"])
            spec.append((akey, None, label, akey))
            path_keys = {}
            for f in sorted(folders, key=lambda f: (ROLE_ORDER.get(f["role"], 7), f["path"].lower())):
                count = unread.get(f["id"], 0) if f["role"] not in ("sent", "trash", "junk", "all") else 0
                name = ROLE_LABEL.get(f["role"], f["name"]) if f["role"] != "other" else f["name"]
                if count:
                    name += f", {count} unread"
                elif f["role"] == "drafts" and totals.get(f["id"]):
                    name += f", {totals[f['id']]}"
                fkey = ("folder", f["id"])
                parent = path_keys.get(f["parent_path"]) if f["role"] == "other" else None
                action = fkey if f["selectable"] else akey
                spec.append((fkey, parent or akey, name, action))
                path_keys[f["path"]] = fkey
        return spec

    def refresh_nav(self):
        """Updates the folder list. Only the wording of rows whose counts changed is touched, so the
        screen reader isn't flooded with changes; the tree is rebuilt only when folders come or go."""
        spec = self._nav_spec()
        structure = [(k, p) for k, p, _, _ in spec]
        items = getattr(self, "_nav_items", {})
        if structure == getattr(self, "_nav_structure", None) and items:
            for key, _, label, _ in spec:
                item = items.get(key)
                if item is not None and item.text(0) != label:
                    item.setText(0, label)
            return
        current = tuple(self.view)
        self.nav.blockSignals(True)
        expanded = {k for k, it in items.items() if it.isExpanded()}
        first_build = not items
        self.nav.clear()
        items = {}
        target = None
        for key, parent, label, action in spec:
            item = QTreeWidgetItem([label])
            item.setData(0, NAV_ROLE, action)
            if parent is None:
                self.nav.addTopLevelItem(item)
            else:
                items[parent].addChild(item)
            items[key] = item
            if key == current:
                target = item
        n_accounts = sum(1 for k in items if k[0] == "account")
        for key, item in items.items():
            if key[0] == "account":
                item.setExpanded(key in expanded or (first_build and n_accounts <= 3))
            elif key in expanded:
                item.setExpanded(True)
        self._nav_items = items
        self._nav_structure = structure
        self.nav.setCurrentItem(target or items[("all_inboxes", 0)])
        self.nav.blockSignals(False)

    def _nav_changed(self, item, _previous):
        if item is None:
            return
        kind, ident = item.data(0, NAV_ROLE)
        if kind == "account":
            inbox = store.folder_by_role(ident, "inbox")
            self.view = ("folder", inbox["id"]) if inbox else ("account", ident)
            if inbox is None:
                self.view = ("account", ident)
        else:
            self.view = (kind, ident)
        self.search_text = ""
        self.search.clear()
        self._update_focus_tabs()
        self.list._signature = None
        self.reload_list()

    def current_folder_id(self):
        return self.view[1] if self.view[0] == "folder" else 0

    def _is_inbox_view(self):
        if self.view[0] == "all_inboxes":
            return True
        if self.view[0] == "folder":
            f = store.folder(self.view[1])
            return bool(f and f["role"] == "inbox")
        return False

    def _update_focus_tabs(self):
        self.focus_tabs.setVisible(store.setting_bool("focused_inbox") and self._is_inbox_view() and not self.search_text)

    def go_inbox(self):
        self.go(0)
        self.view = ("all_inboxes", 0)
        self.refresh_nav()
        self.reload_list()
        self.list.setFocus()

    def go(self, index):
        self.stack.setCurrentIndex(index)
        if index == 0:
            self.list.setFocus()
            speech.speak("Mail")
        elif index == 1:
            self.calendar.refresh()
            self.calendar.month.setFocus()
            speech.speak("Calendar")
        else:
            self.people.refresh()
            self.people.list.setFocus()
            speech.speak("People")

    def cycle_pane(self, step):
        if self.stack.currentIndex() != 0:
            order = [self.nav, self.stack.currentWidget()]
        else:
            order = [self.nav, self.list]
            if self.reader.isVisible():
                order.append(self.reader.browser)
                if self.reader.att_row.isVisible():
                    order.append(self.reader.attachments)
            order.append(self.search)
        focus = QApplication.focusWidget()
        i = next((n for n, w in enumerate(order) if w is focus or (w and w.isAncestorOf(focus))), -1)
        target = order[(i + step) % len(order)]
        if target is self.stack.currentWidget():
            target.focusNextChild()
        elif target is self.reader.browser:
            self.reader.focus_message()
        else:
            target.setFocus()

    def focus_search(self):
        if self.stack.currentIndex() != 0:
            self.go(0)
        self.search.setFocus()
        self.search.selectAll()

    def eventFilter(self, obj, event):
        if obj is self.search and event.type() == event.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if self.search.text():
                self.search.clear()
                self.run_search()
            else:
                self.list.setFocus()
            return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------- the list

    def _query(self):
        where, params = [], []
        if self.search_text:
            like = f"%{self.search_text.lower()}%"
            where.append("(lower(subject) LIKE ? OR lower(sender_name) LIKE ? OR lower(sender_email) LIKE ? OR "
                         "lower(to_addrs) LIKE ? OR lower(body_text) LIKE ? OR lower(snippet) LIKE ?)")
            params += [like] * 6
            if self.scope.currentData() == "folder" and self.view[0] == "folder":
                where.append("folder_id=?")
                params.append(self.view[1])
            else:
                where.append("folder_id NOT IN (SELECT id FROM folders WHERE role IN ('trash', 'junk'))")
        elif self.view[0] == "all_inboxes":
            where.append("folder_id IN (SELECT id FROM folders WHERE role='inbox')")
        elif self.view[0] == "flagged":
            where.append("flagged=1")
        elif self.view[0] == "folder":
            where.append("folder_id=?")
            params.append(self.view[1])
        else:
            where.append("0")
        if not self.search_text and self.focus_tabs.isVisible():
            where.append("focused=?")
            params.append(1 if self.focus_tabs.currentIndex() == 0 else 0)
        flt = self.filter.currentData()
        if flt == "unread":
            where.append("seen=0")
        elif flt == "flagged":
            where.append("flagged=1")
        elif flt == "attachments":
            where.append("has_attachments=1")
        elif flt == "categorized":
            where.append("categories<>''")
        sql = ("SELECT id, account_id, folder_id, thread_key, subject, sender_name, sender_email, to_addrs, date, "
               "seen, flagged, answered, has_attachments, categories, snippet FROM messages WHERE "
               + " AND ".join(where) + " ORDER BY date DESC LIMIT 5000")
        return store.q(sql, tuple(params))

    def reload_list(self):
        rows = self._query()
        show_account = self.view[0] in ("all_inboxes", "flagged") or bool(self.search_text)
        if self.search_text:
            self.list.empty_text = f"Nothing found for {self.search_text}."
        elif self.view[0] == "flagged":
            self.list.empty_text = "No flagged messages."
        else:
            self.list.empty_text = "There's nothing here."
        self.list.show_rows(rows, store.setting_bool("conversation_view"), show_account)
        self._update_title()
        if self.list.model_.rowCount() == 0:
            self.reader.clear(self.list.empty_text)
        nav_needs = time.time() - getattr(self, "_nav_refreshed", 0) > 2
        if nav_needs:
            self._nav_refreshed = time.time()
            QTimer.singleShot(0, self._refresh_nav_counts)

    def _refresh_nav_counts(self):
        had_focus = self.nav.hasFocus()
        self.refresh_nav()
        if had_focus:
            self.nav.setFocus()

    def _update_title(self):
        item = self.nav.currentItem()
        place = item.text(0).split(",")[0] if item else ""
        if self.search_text:
            place = f"Search results for {self.search_text}"
        self.setWindowTitle(f"{place} - {APP_NAME}" if place else APP_NAME)

    def run_search(self):
        self.search_text = self.search.text().strip()
        self._update_focus_tabs()
        self.list._signature = None
        self.reload_list()
        n = self.list.model_.rowCount()
        if self.search_text:
            speech.speak(f"{n} result{'s' if n != 1 else ''}")
            if n:
                self.list.setFocus()

    def server_search(self):
        text = self.search.text().strip()
        folder_id = self.current_folder_id()
        if not text or not folder_id:
            QMessageBox.information(self, APP_NAME, "Choose a folder, type what to look for in the search box, then "
                                    "choose this command.")
            return
        folder = store.folder(folder_id)
        self.show_status("Searching the server…")
        self.engine.server_search(folder["account_id"], folder_id, text,
                                  lambda n: self.engine.status.emit(f"The server found {n} messages."))

    def _message_selected(self, message_id):
        """Arrowing through the list: the reading pane follows only once you stop on a message, so
        moving quickly doesn't make EMail (and the screen reader) redo work for every message passed."""
        self._mark_timer.stop()
        self._pane_timer.stop()
        if not message_id:
            return
        self._pending_pane = message_id
        self._pane_timer.start()

    def _show_in_pane(self):
        message_id = self._pending_pane
        if not message_id or message_id != self.list.current_id():
            return
        row = store.message(message_id)
        if row is None:
            return
        if self.reader.isVisible():
            if row["body_loaded"] or store.account(row["account_id"])["provider"] == "local":
                self.reader.show_message(row)
            else:
                self.reader.show_loading(row)
                self.engine.load_body(message_id)
        mode = store.setting("mark_read")
        if not row["seen"] and mode in ("immediately", "after_5_seconds") and self.reader.isVisible():
            self._mark_timer.start(1000 if mode == "immediately" else 5000)

    def _mark_current_read(self):
        mid = self.list.current_id()
        row = store.message(mid) if mid else None
        if row and not row["seen"]:
            self.engine.set_seen([mid], True)

    def _body_ready(self, message_id):
        if message_id == self.list.current_id() and self.reader.isVisible():
            row = store.message(message_id)
            if row:
                self.reader.show_message(row)

    def _message_activated(self, message_id):
        log.info("Enter on message %s", message_id)
        row = store.message(message_id)
        if row is None:
            return
        folder = store.folder(row["folder_id"])
        if folder and folder["role"] == "drafts":
            self.edit_draft(message_id)
            return
        # Enter opens the message in its own window, like Outlook and the classic Windows Mail.
        self.open_window(message_id)
        if not row["seen"] and store.setting("mark_read") != "never":
            self.engine.set_seen([message_id], True)

    def open_window(self, message_id):
        if not message_id:
            return
        log.info("opening message %s in its own window", message_id)
        try:
            win = MessageWindow(self, message_id)
        except Exception:
            log.exception("couldn't open message %s", message_id)
            self._error("That message couldn't be opened. The details were saved in EMail's log.")
            return
        win.show()
        win.raise_()
        win.activateWindow()
        win.reader.focus_message()

    # ------------------------------------------------------------- actions

    def _selected(self):
        return self.list.selected_ids()

    def _set_seen(self, seen):
        ids = self._selected()
        if ids:
            self.engine.set_seen(ids, seen)
            speech.speak(f"Marked as {'read' if seen else 'unread'}")

    def toggle_flag(self):
        ids = self._selected()
        if not ids:
            return
        on = not all(store.message(i)["flagged"] for i in ids if store.message(i))
        self.engine.set_flagged(ids, on)
        speech.speak("Flagged" if on else "Flag cleared")

    def delete_selected(self):
        ids = self._selected()
        if not ids:
            return
        if store.setting_bool("confirm_delete") and QMessageBox.question(
                self, APP_NAME, f"Delete {len(ids)} message{'s' if len(ids) != 1 else ''}?") != QMessageBox.StandardButton.Yes:
            return
        self.list.select_next_after_removal()
        self.engine.delete(ids)
        speech.speak("Deleted" if len(ids) == 1 else f"{len(ids)} deleted")

    def archive_selected(self):
        ids = self._selected()
        if ids:
            self.list.select_next_after_removal()
            self.engine.archive(ids)
            speech.speak("Archived")

    def _choose_folder(self, account_id, title):
        folders = [f for f in store.folders(account_id) if f["selectable"]]
        labels = [ROLE_LABEL.get(f["role"], f["name"]) if f["role"] != "other" else
                  imap_path_label(f) for f in folders]
        if not labels:
            return None
        label, ok = QInputDialog.getItem(self, title, "Folder:", labels, 0, False)
        if not ok:
            return None
        return folders[labels.index(label)]

    def move_selected(self):
        ids = self._selected()
        if not ids:
            return
        accounts = {store.message(i)["account_id"] for i in ids if store.message(i)}
        if len(accounts) != 1:
            QMessageBox.information(self, APP_NAME, "Choose messages from one account at a time to move them.")
            return
        dest = self._choose_folder(accounts.pop(), "Move to")
        if dest:
            self.list.select_next_after_removal()
            self.engine.move(ids, dest["id"])
            speech.speak(f"Moved to {dest['name']}")

    def categorize_selected(self):
        ids = self._selected()
        if not ids:
            return
        names = [c["name"] for c in store.categories()]
        menu = QMenu(self)
        menu.setTitle("Categorize")
        current = store.message_categories(store.message(ids[0]))
        for name in names:
            act = menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(name in current)
        menu.addSeparator()
        clear = menu.addAction("Clear all categories")
        new = menu.addAction("New category…")
        chosen = menu.exec(self.list.viewport().mapToGlobal(self.list.visualRect(self.list.currentIndex()).center()))
        if chosen is None:
            return
        if chosen is new:
            name, ok = QInputDialog.getText(self, "New category", "Category name:")
            if not (ok and name.strip()):
                return
            store.run("INSERT OR IGNORE INTO categories(name, sort) VALUES (?, 99)", (name.strip(),))
            chosen_name, add = name.strip(), True
        elif chosen is clear:
            for i in ids:
                store.set_message_categories(i, [])
            speech.speak("Categories cleared")
            self.reload_list()
            return
        else:
            chosen_name, add = chosen.text(), chosen.isChecked()
        for i in ids:
            row = store.message(i)
            cats = [c for c in store.message_categories(row) if c != chosen_name]
            if add:
                cats.append(chosen_name)
            store.set_message_categories(i, cats)
        speech.speak(f"{chosen_name} {'added' if add else 'removed'}")
        self.reload_list()

    def set_focus_for_sender(self, focused):
        mid = self.list.current_id()
        row = store.message(mid) if mid else None
        if not row:
            return
        store.set_sender_focus(row["sender_email"], focused)
        speech.speak(f"Mail from {row['sender_name'] or row['sender_email']} will go to {'Focused' if focused else 'Other'}")
        self.reload_list()

    def toggle_focus_tab(self):
        if not store.setting_bool("focused_inbox"):
            speech.speak("Focused inbox is off. Turn it on in the View menu.")
            return
        self.focus_tabs.setCurrentIndex(1 - self.focus_tabs.currentIndex())
        speech.speak(self.focus_tabs.tabText(self.focus_tabs.currentIndex()))

    def _toggle_conversations(self):
        store.set_setting("conversation_view", self.a_conversations.isChecked())
        self.list._signature = None
        self.reload_list()
        speech.speak("Conversations on" if self.a_conversations.isChecked() else "Conversations off")

    def _toggle_focused(self):
        store.set_setting("focused_inbox", self.a_focused_inbox.isChecked())
        self._update_focus_tabs()
        self.list._signature = None
        self.reload_list()

    def _toggle_simple(self):
        store.set_setting("simple_view", self.a_simple.isChecked())
        QMessageBox.information(self, APP_NAME, "Restart EMail for the message view to change.")

    def _toggle_plain(self):
        store.set_setting("plain_text", self.a_plain.isChecked())
        self.reader.plain_only = self.a_plain.isChecked()
        self._pending_pane = self.list.current_id()
        self._show_in_pane()

    def mark_folder_read(self):
        if self.view[0] == "all_inboxes":
            ids = store.inbox_ids()
        elif self.view[0] == "folder":
            ids = [self.view[1]]
        else:
            return
        self.engine.mark_folder_read(ids)
        speech.speak("All marked as read")

    def add_sender_to_people(self):
        row = store.message(self.list.current_id()) if self.list.current_id() else None
        if row:
            self.go(2)
            self.people.new_contact(row["sender_name"], row["sender_email"])

    def rule_from_message(self):
        row = store.message(self.list.current_id()) if self.list.current_id() else None
        if not row:
            return
        from .rulesdialog import RuleEditor
        dlg = RuleEditor(self)
        dlg.field.setCurrentIndex(dlg.field.findData("from"))
        dlg.op.setCurrentIndex(dlg.op.findData("contains"))
        dlg.value.setText(row["sender_email"])
        dlg.account.setCurrentIndex(max(0, dlg.account.findData(row["account_id"])))
        dlg.action.setCurrentIndex(dlg.action.findData("move"))
        if dlg.exec() and dlg.result_values:
            v = dlg.result_values
            sort = store.q1("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM rules")["s"]
            store.run("INSERT INTO rules(name, account_id, field, op, value, action, action_value, stop, enabled, sort) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(v.values()) + (sort,))
            speech.speak("Rule saved")

    # --------------------------------------------------------------- folders

    def _nav_menu(self, pos):
        item = self.nav.itemAt(pos) or self.nav.currentItem()
        if not item:
            return
        kind, ident = item.data(0, NAV_ROLE)
        menu = QMenu(self)
        if kind in ("folder", "account"):
            menu.addAction("New folder…", self.new_folder)
        if kind == "folder":
            folder = store.folder(ident)
            if folder["role"] == "other":
                menu.addAction("Rename folder…", self.rename_folder)
                menu.addAction("Delete folder…", self.delete_folder)
            if folder["role"] in ("trash", "junk"):
                menu.addAction("Empty this folder…", self.empty_folder)
        menu.addAction("Mark all as read", self.mark_folder_read)
        menu.exec(self.nav.viewport().mapToGlobal(pos))

    def _current_account_id(self):
        if self.view[0] == "folder":
            f = store.folder(self.view[1])
            return f["account_id"] if f else None
        if self.view[0] == "account":
            return self.view[1]
        accts = [a for a in store.accounts() if a["provider"] != "local"]
        if len(accts) == 1:
            return accts[0]["id"]
        if not accts:
            return None
        names = [a["name"] for a in accts]
        name, ok = QInputDialog.getItem(self, "Which account?", "Account:", names, 0, False)
        return accts[names.index(name)]["id"] if ok else None

    def new_folder(self):
        account_id = self._current_account_id()
        if not account_id:
            return
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if ok and name.strip():
            parent = ""
            if self.view[0] == "folder":
                f = store.folder(self.view[1])
                if f and f["role"] == "other" and QMessageBox.question(
                        self, APP_NAME, f"Put the new folder inside {f['name']}?") == QMessageBox.StandardButton.Yes:
                    parent = f["path"]
            if store.account(account_id)["provider"] == "local":
                store.run("INSERT INTO folders(account_id, path, name, parent_path) VALUES (?,?,?,?)",
                          (account_id, f"{parent}/{name.strip()}" if parent else name.strip(), name.strip(), parent))
                self.refresh_nav()
            else:
                self.engine.folder_op(account_id, "create_folder", name.strip(), parent)

    def rename_folder(self):
        f = store.folder(self.current_folder_id()) if self.current_folder_id() else None
        if not f:
            return
        name, ok = QInputDialog.getText(self, "Rename folder", "New name:", text=f["name"])
        if ok and name.strip() and name.strip() != f["name"]:
            self.engine.folder_op(f["account_id"], "rename_folder", f, name.strip())

    def delete_folder(self):
        f = store.folder(self.current_folder_id()) if self.current_folder_id() else None
        if f and QMessageBox.question(self, APP_NAME, f"Delete the folder {f['name']} and everything in it?") == \
                QMessageBox.StandardButton.Yes:
            self.view = ("all_inboxes", 0)
            self.engine.folder_op(f["account_id"], "delete_folder", f)

    def empty_folder(self):
        f = store.folder(self.current_folder_id()) if self.current_folder_id() else None
        if f and QMessageBox.question(self, APP_NAME, f"Permanently delete everything in {ROLE_LABEL.get(f['role'], f['name'])}? "
                                      "This can't be undone.") == QMessageBox.StandardButton.Yes:
            self.engine.empty_folder(f["id"])
            speech.speak("Folder emptied")

    # --------------------------------------------------------------- writing

    def compose(self, **kwargs):
        if "account_id" not in kwargs:
            kwargs["account_id"] = self._default_send_account()
        win = ComposeWindow(self, **kwargs)
        win.show()
        win.activateWindow()

    def _default_send_account(self):
        """Inside one account's folder, that account (like Windows Mail); everywhere else, the default account."""
        if self.view[0] == "folder" and self.isVisible():
            f = store.folder(self.view[1])
            if f:
                acct = store.account(f["account_id"])
                if acct and acct["provider"] != "local":
                    return f["account_id"]
        return store.default_account_id()

    def _with_body(self, message_id, then):
        row = store.message(message_id)
        if row is None:
            return
        if row["body_loaded"] or store.account(row["account_id"])["provider"] == "local":
            then(row)
            return
        self.show_status("Downloading the message…")
        worker.run(lambda: self.engine.ensure_raw(message_id), lambda _: then(store.message(message_id)),
                   lambda exc: self._error(f"The message couldn't be downloaded: {exc}"))

    def reply(self, message_id, everyone=False):
        if not message_id:
            return

        def go(row):
            acct = store.account(row["account_id"])
            mine = {a["email"].lower() for a in store.accounts()}
            reply_to = row["reply_to"] or (f"{row['sender_name']} <{row['sender_email']}>" if row["sender_name"]
                                           else row["sender_email"])
            folder = store.folder(row["folder_id"])
            if folder and folder["role"] == "sent":
                reply_to = row["to_addrs"]
            to, cc = reply_to, ""
            if everyone:
                others = [p for p in mime.addresses(row["to_addrs"]) + mime.addresses(row["cc_addrs"])
                          if p[1].lower() not in mine and p[1].lower() not in reply_to.lower()]
                cc = mime.format_addresses(others)
            subject = row["subject"] or ""
            if not subject.lower().startswith("re:"):
                subject = "RE: " + subject
            account_id = acct["id"] if acct["provider"] != "local" else None
            self.compose(account_id=account_id, to=to, cc=cc, subject=subject,
                         body=mime.quote_for_reply(row, row["body_text"]), in_reply_to=row["message_id"],
                         references=row["refs"], title="Reply all" if everyone else "Reply")
        self._with_body(message_id, go)

    def forward(self, message_id):
        if not message_id:
            return

        def go(row):
            raw = store.raw_message(message_id)
            paths = []
            temp = []
            if raw:
                from .compose import temp_copy
                for a in mime.parse(raw)["attachments"]:
                    if not a["inline"]:
                        p = temp_copy(a["filename"], a["data"])
                        paths.append(p)
                        temp.append(p)
            subject = row["subject"] or ""
            if not subject.lower().startswith(("fw:", "fwd:")):
                subject = "FW: " + subject
            acct = store.account(row["account_id"])
            self.compose(account_id=acct["id"] if acct["provider"] != "local" else None, subject=subject,
                         body=mime.quote_for_reply(row, row["body_text"], forward=True), attachments=paths,
                         title="Forward")
        self._with_body(message_id, go)

    def edit_draft(self, message_id):
        def go(row):
            raw = store.raw_message(message_id)
            parsed = mime.parse(raw) if raw else None
            from .compose import temp_copy
            paths = [temp_copy(a["filename"], a["data"]) for a in (parsed["attachments"] if parsed else [])
                     if not a["inline"]]
            self.compose(account_id=row["account_id"], to=row["to_addrs"], cc=row["cc_addrs"],
                         subject=row["subject"], body=row["body_text"], in_reply_to=row["in_reply_to"],
                         references=row["refs"], attachments=paths, draft_id=message_id, title="Draft")
        self._with_body(message_id, go)

    # -------------------------------------------------------------- accounts

    def add_account(self, provider=None):
        dlg = AddAccountDialog(self, provider)
        if dlg.exec() and dlg.account_id:
            if not store.setting("default_account"):
                store.set_setting("default_account", store.default_account_id())
            startup.apply()
            self.engine.sync_account(dlg.account_id)
            self.engine.sync_extras(dlg.account_id)
            self.refresh_nav()
            self.show_status("Account added. Getting your mail…")

    def sign_in_again(self, account_id):
        acct = store.account(account_id)
        if not acct:
            return
        dlg = AddAccountDialog(self, reconnect_account=acct)
        if dlg.exec():
            self.engine.forget_account(account_id)
            store.update_account(account_id, status="")
            self.engine.sync_account(account_id)
            self.refresh_nav()

    def _sign_in_needed(self, account_id):
        acct = store.account(account_id)
        if not acct or acct["status"] == "needs sign-in":
            return
        store.update_account(account_id, status="needs sign-in")
        self.refresh_nav()
        text = f"{acct['name']} needs you to sign in again. Sign in now?"
        speech.speak(text)
        if QMessageBox.question(self, APP_NAME, text) == QMessageBox.StandardButton.Yes:
            self.sign_in_again(account_id)

    def remove_account(self, account_id):
        from .. import oauth
        self.engine.forget_account(account_id)
        store.remove_account(account_id)
        oauth.forget(account_id)
        if str(store.setting("default_account")) == str(account_id):
            store.set_setting("default_account", store.default_account_id() or "")
        startup.apply()
        self.view = ("all_inboxes", 0)
        self.refresh_nav()
        self.reload_list()

    def import_pst(self):
        if not pstimport.available():
            QMessageBox.warning(self, APP_NAME, "The part of EMail that reads Outlook data files is missing from "
                                "this copy.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import an Outlook data file", os.path.expanduser("~\\Documents"),
                                              "Outlook data files (*.pst *.ost)")
        if not path:
            return
        progress = QProgressDialog("Importing…", "Stop", 0, 0, self)
        progress.setWindowTitle("Importing an Outlook data file")
        progress.setMinimumDuration(0)
        progress.show()
        state = {"cancel": False}
        progress.canceled.connect(lambda: state.update(cancel=True))

        def done(result):
            progress.close()
            account_id, count = result
            self.refresh_nav()
            text = f"Imported {count} messages. They're under {store.account(account_id)['name']} in the folder list."
            speech.speak(text)
            QMessageBox.information(self, APP_NAME, text)

        def failed(exc):
            progress.close()
            self._error(f"The file couldn't be imported: {exc}")
        worker.run(lambda: pstimport.import_file(path, cancelled=lambda: state["cancel"]), done, failed)

    # ------------------------------------------------------------ syncing

    def sync_all_quiet(self):
        self.engine.sync_all(quiet=True)

    def sync_all_loud(self):
        speech.speak("Syncing")
        for acct in store.accounts():
            if acct["provider"] != "local":
                self.engine.sync_account(acct["id"], quiet=False)
                self.engine.sync_extras(acct["id"])

    def _new_mail(self, ids):
        rows = [store.message(i) for i in ids]
        rows = [r for r in rows if r and r["focused"]] or [r for r in rows if r]
        if not rows:
            return
        if len(rows) == 1:
            text = f"New mail from {rows[0]['sender_name'] or rows[0]['sender_email']}: {rows[0]['subject']}"
        else:
            text = f"{len(rows)} new messages"
        if store.setting_bool("announce_new_mail"):
            speech.speak(text)
        if store.setting_bool("notify_new_mail") and self.tray.isVisible():
            self.tray.showMessage(APP_NAME, text, QSystemTrayIcon.MessageIcon.Information, 8000)
        if store.setting_bool("play_sound"):
            if not _play_mail_sound():
                QApplication.beep()
        self.refresh_nav()

    def _extras_synced(self, what):
        if what == "calendar":
            self.calendar.refresh()
        else:
            self.people.refresh()

    def _check_reminders(self):
        now = time.time()
        rows = store.q("SELECT * FROM events WHERE reminder_minutes>=0 AND deleted=0 AND "
                       "start - reminder_minutes*60 > ? AND start - reminder_minutes*60 <= ?",
                       (self._last_reminder_check, now))
        self._last_reminder_check = now
        for e in rows:
            when = "now" if e["start"] <= now + 60 else "in " + _minutes_text(int((e["start"] - now) / 60 + 0.5))
            text = f"Reminder: {e['title']}, {when}" + (f", at {e['location']}" if e["location"] else "")
            speech.speak(text)
            if self.tray.isVisible():
                self.tray.showMessage(APP_NAME, text, QSystemTrayIcon.MessageIcon.Information, 15000)

    # --------------------------------------------------------------- dialogs

    def open_settings(self):
        if SettingsDialog(self).exec():
            self._apply_settings()
            startup.apply()
            self.refresh_nav()

    def show_shortcuts(self):
        scheme = store.setting("shortcut_scheme")
        names = {
            "new_message": "New message", "reply": "Reply", "reply_all": "Reply all", "forward": "Forward",
            "mark_read": "Mark as read", "mark_unread": "Mark as unread", "flag": "Flag or unflag",
            "delete": "Delete", "archive": "Archive", "move": "Move to a folder", "search": "Search",
            "sync": "Sync", "go_mail": "Mail", "go_calendar": "Calendar", "go_people": "People",
            "go_inbox": "All inboxes", "next_pane": "Next pane", "prev_pane": "Previous pane",
            "settings": "Settings", "print": "Print", "open_message": "Open in a new window",
            "categorize": "Categorize", "focused_toggle": "Switch Focused and Other", "send": "Send (while writing)",
            "save_draft": "Save draft (while writing)", "attach": "Attach files (while writing)",
            "new_event": "New event", "new_contact": "New contact"}
        lines = [f"{label}: {' or '.join(shortcuts.keys(scheme, key))}" for key, label in names.items()
                 if shortcuts.keys(scheme, key)]
        lines.append("Enter on a message: read it in the reading pane (or open it when the pane is off)")
        lines.append("Escape in a message window: close it")
        box = QMessageBox(self)
        box.setWindowTitle(f"Keyboard shortcuts ({shortcuts.NAMES.get(scheme, scheme)})")
        box.setText("\n".join(lines))
        box.exec()

    def about(self):
        QMessageBox.about(self, f"About {APP_NAME}",
                          f"{APP_NAME}\nVersion {FULL_VERSION}\n\nA mail, calendar and people app for Windows, "
                          "laid out like Windows Mail and built for screen readers.\n\n"
                          "Free software under the GNU General Public License, version 3.")


def imap_path_label(f):
    from ..imapsync import imap_utf7_decode
    return imap_utf7_decode(f["path"]).replace(f["delimiter"] or "/", " / ") if f["path"] else f["name"]


def _minutes_text(n):
    if n >= 60 and n % 60 == 0:
        h = n // 60
        return f"{h} hour{'s' if h != 1 else ''}"
    return f"{n} minute{'s' if n != 1 else ''}"


def _play_mail_sound():
    try:
        import winsound
        winsound.PlaySound("MailBeep", winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return True
    except Exception:
        return False
