"""Calendar: a month to move around in and an agenda list of the events, a day at a time
or the coming week. Everything can be done with the keyboard."""

import time

from PyQt6.QtCore import QDate, QDateTime, Qt, QTime
from PyQt6.QtWidgets import (QCalendarWidget, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox,
                             QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import calendars, speech, store
from . import worker

REMINDERS = [("None", -1), ("At the start", 0), ("5 minutes before", 5), ("15 minutes before", 15),
             ("30 minutes before", 30), ("1 hour before", 60), ("1 day before", 1440)]


def describe(e):
    if e["all_day"]:
        when = "All day"
    else:
        s = time.strftime("%I:%M %p", time.localtime(e["start"])).lstrip("0")
        en = time.strftime("%I:%M %p", time.localtime(e["end"])).lstrip("0")
        when = f"{s} to {en}"
    parts = [e["title"] or "(No title)", when]
    if e["location"]:
        parts.append(f"at {e['location']}")
    parts.append(e["calendar_name"])
    return ", ".join(parts)


class EventDialog(QDialog):
    def __init__(self, parent, event=None, day=None):
        super().__init__(parent)
        self.setWindowTitle("Edit event" if event else "New event")
        self.resize(520, 480)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title = QLineEdit(event["title"] if event else "")
        self.title.setAccessibleName("Event name")
        self.calendar = QComboBox()
        self.calendar.setAccessibleName("Calendar")
        names = {a["id"]: a["name"] for a in store.accounts()}
        for c in store.q("SELECT * FROM calendars WHERE can_write=1 ORDER BY account_id, is_default DESC, name"):
            self.calendar.addItem(f"{c['name']} ({names.get(c['account_id'], '')})", c["id"])
        if event:
            self.calendar.setCurrentIndex(max(0, self.calendar.findData(event["calendar_id"])))
        self.all_day = QCheckBox("All day")
        start_dt = QDateTime.fromSecsSinceEpoch(int(event["start"])) if event else \
            QDateTime((day or QDate.currentDate()), QTime(QTime.currentTime().hour() + 1 if QTime.currentTime().hour() < 23 else 9, 0))
        end_dt = QDateTime.fromSecsSinceEpoch(int(event["end"])) if event else start_dt.addSecs(3600)
        self.start = QDateTimeEdit(start_dt)
        self.start.setCalendarPopup(True)
        self.start.setAccessibleName("Starts")
        self.end = QDateTimeEdit(end_dt)
        self.end.setCalendarPopup(True)
        self.end.setAccessibleName("Ends")
        self.location = QLineEdit(event["location"] if event else "")
        self.location.setAccessibleName("Location")
        self.reminder = QComboBox()
        self.reminder.setAccessibleName("Reminder")
        for label, minutes in REMINDERS:
            self.reminder.addItem(label, minutes)
        self.reminder.setCurrentIndex(max(0, self.reminder.findData(event["reminder_minutes"] if event else 15)))
        self.notes = QPlainTextEdit(event["notes"] if event else "")
        self.notes.setAccessibleName("Notes")
        self.notes.setTabChangesFocus(True)
        self.all_day.toggled.connect(self._all_day)
        self.all_day.setChecked(bool(event["all_day"]) if event else False)
        self.start.dateTimeChanged.connect(self._start_moved)
        self._last_start = self.start.dateTime()
        form.addRow("&Name:", self.title)
        form.addRow("&Calendar:", self.calendar)
        form.addRow(self.all_day)
        form.addRow("&Starts:", self.start)
        form.addRow("&Ends:", self.end)
        form.addRow("&Location:", self.location)
        form.addRow("&Reminder:", self.reminder)
        form.addRow("N&otes:", self.notes)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.event = event
        self.values = None

    def _all_day(self, on):
        fmt = "dddd, MMMM d, yyyy" if on else "dddd, MMMM d, yyyy h:mm AP"
        self.start.setDisplayFormat(fmt)
        self.end.setDisplayFormat(fmt)

    def _start_moved(self, new):
        # Keep the event's length when the start moves, like Outlook.
        length = self._last_start.secsTo(self.end.dateTime())
        self.end.setDateTime(new.addSecs(max(0, length)))
        self._last_start = new

    def _ok(self):
        if self.calendar.count() == 0:
            QMessageBox.warning(self, "EMail", "None of your accounts has a calendar EMail can add events to.")
            return
        start = self.start.dateTime()
        end = self.end.dateTime()
        if self.all_day.isChecked():
            start = QDateTime(start.date(), QTime(0, 0))
            end = QDateTime(end.date().addDays(1), QTime(0, 0))
        if end < start:
            QMessageBox.warning(self, "EMail", "The event has to end after it starts.")
            return
        self.values = {"calendar_id": self.calendar.currentData(), "title": self.title.text().strip() or "(No title)",
                       "start": start.toSecsSinceEpoch(), "end": end.toSecsSinceEpoch(),
                       "all_day": self.all_day.isChecked(), "location": self.location.text().strip(),
                       "notes": self.notes.toPlainText(), "reminder": self.reminder.currentData()}
        if self.event and self.event["calendar_id"] == self.values["calendar_id"]:
            self.values["remote_id"] = self.event["remote_id"]
            self.values["etag"] = self.event["etag"]
        self.accept()


class CalendarView(QWidget):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        self.month = QCalendarWidget()
        self.month.setAccessibleName("Month. Use the arrow keys to choose a day.")
        self.month.setGridVisible(True)
        self.month.selectionChanged.connect(self.refresh)
        self.month.activated.connect(lambda _: self.agenda.setFocus())
        left.addWidget(self.month)
        self.range = QComboBox()
        self.range.setAccessibleName("Show")
        self.range.addItem("The chosen day", 1)
        self.range.addItem("The chosen day and the 6 after it", 7)
        self.range.addItem("The chosen month", 31)
        self.range.currentIndexChanged.connect(self.refresh)
        left.addWidget(self.range)
        for label, fn in (("&New event", self.new_event), ("&Edit event", self.edit_event),
                          ("&Delete event", self.delete_event), ("&Today", self.today), ("S&ync calendars", self.sync)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            left.addWidget(b)
        left.addStretch(1)
        layout.addLayout(left)
        right = QVBoxLayout()
        self.heading = QLabel()
        right.addWidget(self.heading)
        self.agenda = QTreeWidget()
        self.agenda.setHeaderHidden(True)
        self.agenda.setAccessibleName("Events")
        self.agenda.itemActivated.connect(lambda *_: self.edit_event())
        self.agenda.currentItemChanged.connect(self._show_details)
        right.addWidget(self.agenda, 2)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Event details")
        right.addWidget(self.details, 1)
        layout.addLayout(right, 1)
        self.refresh()

    def today(self):
        self.month.setSelectedDate(QDate.currentDate())
        self.agenda.setFocus()

    def sync(self):
        for acct in store.accounts():
            self.main.engine.sync_extras(acct["id"], quiet=False)
        self.main.show_status("Syncing calendars…")

    def refresh(self):
        day = self.month.selectedDate()
        days = self.range.currentData()
        if days == 31:
            first = QDate(day.year(), day.month(), 1)
            start = QDateTime(first, QTime(0, 0)).toSecsSinceEpoch()
            end = QDateTime(first.addMonths(1), QTime(0, 0)).toSecsSinceEpoch()
        else:
            start = QDateTime(day, QTime(0, 0)).toSecsSinceEpoch()
            end = QDateTime(day.addDays(days), QTime(0, 0)).toSecsSinceEpoch()
        current = self.agenda.currentItem().data(0, Qt.ItemDataRole.UserRole) if self.agenda.currentItem() else None
        self.agenda.clear()
        events = calendars.events_between(start, end)
        by_day = {}
        for e in events:
            d = max(e["start"], start)
            label = time.strftime("%A, %B %d", time.localtime(d)).replace(" 0", " ")
            by_day.setdefault(label, []).append(e)
        target = None
        for label, items in by_day.items():
            parent = QTreeWidgetItem([f"{label}, {len(items)} event{'s' if len(items) != 1 else ''}"])
            self.agenda.addTopLevelItem(parent)
            for e in items:
                child = QTreeWidgetItem([describe(e)])
                child.setData(0, Qt.ItemDataRole.UserRole, e["id"])
                parent.addChild(child)
                if e["id"] == current:
                    target = child
            parent.setExpanded(True)
        count = len(events)
        span = day.toString("dddd, MMMM d") if days == 1 else ("this month" if days == 31 else "this week")
        self.heading.setText(f"{count} event{'s' if count != 1 else ''}, {span}")
        self.agenda.setAccessibleName(f"Events. {self.heading.text()}" if count else f"Events. Nothing on {span}.")
        if target is not None:
            self.agenda.setCurrentItem(target)
        elif self.agenda.topLevelItemCount():
            first = self.agenda.topLevelItem(0)
            self.agenda.setCurrentItem(first.child(0) if first.childCount() else first)

    def _event(self):
        item = self.agenda.currentItem()
        eid = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return store.q1("SELECT * FROM events WHERE id=?", (eid,)) if eid else None

    def _show_details(self, *_):
        e = self._event()
        if not e:
            self.details.setPlainText("")
            return
        cal = store.q1("SELECT name FROM calendars WHERE id=?", (e["calendar_id"],))
        lines = [e["title"],
                 "All day, " + time.strftime("%A, %B %d, %Y", time.localtime(e["start"])) if e["all_day"] else
                 time.strftime("%A, %B %d, %Y, %I:%M %p", time.localtime(e["start"])) + " to " +
                 time.strftime("%I:%M %p", time.localtime(e["end"])),
                 f"Calendar: {cal['name'] if cal else ''}"]
        if e["location"]:
            lines.append(f"Location: {e['location']}")
        if e["organizer"]:
            lines.append(f"Organizer: {e['organizer']}")
        if e["attendees"]:
            lines.append(f"People: {e['attendees']}")
        if e["notes"]:
            lines += ["", e["notes"]]
        self.details.setPlainText("\n".join(lines))

    def _save(self, values):
        self.main.show_status("Saving the event…")

        def done(_):
            self.refresh()
            speech.speak("Event saved")
            self.main.show_status("Event saved.")
        worker.run(lambda: calendars.save_event(values), done,
                   lambda exc: QMessageBox.warning(self, "EMail", f"The event couldn't be saved: {exc}"))

    def new_event(self):
        dlg = EventDialog(self, day=self.month.selectedDate())
        if dlg.exec() and dlg.values:
            self._save(dlg.values)

    def edit_event(self):
        e = self._event()
        if not e:
            return
        dlg = EventDialog(self, e)
        if dlg.exec() and dlg.values:
            if dlg.values.get("remote_id") is None and e["remote_id"]:
                # Moved to another calendar: make it there, then remove the old one.
                worker.run(lambda: (calendars.save_event(dlg.values), calendars.delete_event(e)),
                           lambda _: self.refresh(),
                           lambda exc: QMessageBox.warning(self, "EMail", f"The event couldn't be moved: {exc}"))
            else:
                self._save(dlg.values)

    def delete_event(self):
        e = self._event()
        if not e:
            return
        if QMessageBox.question(self, "EMail", f"Delete {e['title']}?") != QMessageBox.StandardButton.Yes:
            return
        worker.run(lambda: calendars.delete_event(e), lambda _: (self.refresh(), speech.speak("Event deleted")),
                   lambda exc: QMessageBox.warning(self, "EMail", f"The event couldn't be deleted: {exc}"))
