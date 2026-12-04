"""Managing rules."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLineEdit,
                             QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

from .. import rules, store


class RuleEditor(QDialog):
    def __init__(self, parent, rule=None):
        super().__init__(parent)
        self.setWindowTitle("Edit rule" if rule else "New rule")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(rule["name"] if rule else "")
        self.name.setAccessibleName("Rule name")
        self.account = QComboBox()
        self.account.setAccessibleName("Use this rule for")
        self.account.addItem("All accounts", 0)
        for acct in store.accounts():
            self.account.addItem(acct["name"], acct["id"])
        self.field = QComboBox()
        self.field.setAccessibleName("If")
        for k, v in rules.FIELDS.items():
            self.field.addItem(v, k)
        self.op = QComboBox()
        self.op.setAccessibleName("Condition")
        for k, v in rules.OPS.items():
            self.op.addItem(v, k)
        self.value = QLineEdit(rule["value"] if rule else "")
        self.value.setAccessibleName("This text")
        self.action = QComboBox()
        self.action.setAccessibleName("Then")
        for k, v in rules.ACTIONS.items():
            self.action.addItem(v, k)
        self.target = QComboBox()
        self.target.setAccessibleName("Folder or category")
        self.stop = QCheckBox("Don't run any more rules on this message")
        self.enabled = QCheckBox("This rule is on")
        self.enabled.setChecked(True)
        form.addRow("&Name:", self.name)
        form.addRow("&Use for:", self.account)
        form.addRow("&If:", self.field)
        form.addRow("&Condition:", self.op)
        form.addRow("&Text:", self.value)
        form.addRow("&Then:", self.action)
        form.addRow("&Folder or category:", self.target)
        form.addRow(self.stop)
        form.addRow(self.enabled)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.action.currentIndexChanged.connect(self._fill_targets)
        self.account.currentIndexChanged.connect(self._fill_targets)
        if rule:
            for box, val in ((self.account, rule["account_id"]), (self.field, rule["field"]), (self.op, rule["op"]),
                             (self.action, rule["action"])):
                box.setCurrentIndex(max(0, box.findData(val)))
            self.stop.setChecked(bool(rule["stop"]))
            self.enabled.setChecked(bool(rule["enabled"]))
        self._fill_targets()
        if rule and rule["action_value"]:
            self.target.setCurrentIndex(max(0, self.target.findData(rule["action_value"])))
        self.result_values = None

    def _fill_targets(self):
        self.target.clear()
        action = self.action.currentData()
        if action == "move":
            account_ids = [self.account.currentData()] if self.account.currentData() else \
                [a["id"] for a in store.accounts()]
            names = {a["id"]: a["name"] for a in store.accounts()}
            for aid in account_ids:
                for f in store.folders(aid):
                    if f["selectable"]:
                        self.target.addItem(f"{names[aid]}: {f['name']}", f"{f['id']}|{names[aid]}: {f['name']}")
        elif action == "category":
            for c in store.categories():
                self.target.addItem(c["name"], c["name"])
        self.target.setEnabled(self.target.count() > 0)

    def _ok(self):
        if not self.value.text().strip():
            QMessageBox.warning(self, "EMail", "Type the text the rule looks for.")
            self.value.setFocus()
            return
        if self.action.currentData() in ("move", "category") and self.target.count() == 0:
            QMessageBox.warning(self, "EMail", "Choose a folder or category.")
            return
        name = self.name.text().strip() or f"{self.field.currentText()} {self.op.currentText()} {self.value.text().strip()}"
        self.result_values = dict(name=name, account_id=self.account.currentData(), field=self.field.currentData(),
                                  op=self.op.currentData(), value=self.value.text().strip(),
                                  action=self.action.currentData(), action_value=self.target.currentData() or "",
                                  stop=int(self.stop.isChecked()), enabled=int(self.enabled.isChecked()))
        self.accept()


class RulesDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Rules - EMail")
        self.resize(640, 420)
        layout = QHBoxLayout(self)
        self.list = QListWidget()
        self.list.setAccessibleName("Rules, in the order they run")
        self.list.itemActivated.connect(lambda _: self.edit())
        layout.addWidget(self.list, 1)
        col = QVBoxLayout()
        for label, fn in (("&New rule…", self.add), ("&Edit…", self.edit), ("Turn on or o&ff", self.toggle),
                          ("Move &up", lambda: self.move(-1)), ("Move &down", lambda: self.move(1)),
                          ("De&lete", self.delete), ("&Run rules on the current folder now", self.run_now),
                          ("&Close", self.accept)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            col.addWidget(b)
        col.addStretch(1)
        layout.addLayout(col)
        self.fill()

    def fill(self, select=None):
        self.list.clear()
        for r in rules.all_rules():
            item = QListWidgetItem(rules.describe(r))
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.list.addItem(item)
            if r["id"] == select:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)

    def _current(self):
        item = self.list.currentItem()
        return store.q1("SELECT * FROM rules WHERE id=?", (item.data(Qt.ItemDataRole.UserRole),)) if item else None

    def add(self):
        dlg = RuleEditor(self)
        if dlg.exec() and dlg.result_values:
            v = dlg.result_values
            sort = store.q1("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM rules")["s"]
            rid = store.run("INSERT INTO rules(name, account_id, field, op, value, action, action_value, stop, enabled, sort) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(v.values()) + (sort,))
            self.fill(rid)

    def edit(self):
        rule = self._current()
        if not rule:
            return
        dlg = RuleEditor(self, rule)
        if dlg.exec() and dlg.result_values:
            v = dlg.result_values
            sets = ", ".join(f"{k}=?" for k in v)
            store.run(f"UPDATE rules SET {sets} WHERE id=?", tuple(v.values()) + (rule["id"],))
            self.fill(rule["id"])

    def toggle(self):
        rule = self._current()
        if rule:
            store.run("UPDATE rules SET enabled=? WHERE id=?", (0 if rule["enabled"] else 1, rule["id"]))
            self.fill(rule["id"])

    def move(self, step):
        rows = list(rules.all_rules())
        rule = self._current()
        if not rule:
            return
        i = [r["id"] for r in rows].index(rule["id"])
        j = i + step
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
            store.run_many("UPDATE rules SET sort=? WHERE id=?", [(n, r["id"]) for n, r in enumerate(rows)])
            self.fill(rule["id"])

    def delete(self):
        rule = self._current()
        if rule and QMessageBox.question(self, "EMail", f"Delete the rule {rule['name']}?") == QMessageBox.StandardButton.Yes:
            store.run("DELETE FROM rules WHERE id=?", (rule["id"],))
            self.fill()

    def run_now(self):
        folder_id = self.main.current_folder_id()
        if not folder_id:
            QMessageBox.information(self, "EMail", "Choose a single folder first, then run the rules.")
            return
        self.main.engine.run_rules_on_folder(folder_id)
