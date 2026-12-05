# EMail

What Was Win Mail: a mail, calendar and people app for Windows 10 and 11, laid out like the
classic Windows Mail app and built to work well with NVDA, JAWS and other screen readers.

**Version 26.0, build 10.**

Website and privacy policy: https://deejaymnunez.github.io/EMail/

## Download

Go to the [Releases page](https://github.com/deejaymnunez/EMail/releases), download
**EMailSetup.exe** from the newest release, and run it. Updating works the same way; your mail,
accounts and settings are kept (they live in `%APPDATA%\EMail`).

## What it does

- **Three panes like Windows Mail:** folders on the left, messages in the middle, the reading
  pane on the right. F6 and Shift+F6 move between them.
- **All inboxes:** as soon as you add a second account, every inbox is shown together at the top
  of the folder list. Each message says which account it came from, and replies go out from it.
- **Accounts:** Outlook.com, Microsoft 365 (work or school), Gmail, Yahoo, iCloud and any other
  IMAP account. Gmail and Outlook sign in through your browser (no app password). Yahoo and
  iCloud need an app password, entered once.
- **Mail:** reply, reply all, forward, attachments, drafts, folders (new, rename, delete),
  move, archive, flags, read and unread, search across every account (and the server), and
  conversation view (off by default).
- **From Outlook:** rules, categories, Focused and Other, signatures for each account, automatic
  replies (Outlook and Gmail), Outlook keyboard shortcuts as an option, and importing an
  Outlook data file (.pst).
- **Calendar and People:** synced with Google, Outlook and CalDAV/CardDAV (Yahoo, iCloud),
  with reminders that your screen reader announces.
- **Screen readers:** every control has a name, the message list reads like
  "Unread, Flagged, sender, subject, time, preview", and new mail, sending and reminders are
  announced through NVDA or JAWS.

## Keyboard shortcuts (Windows Mail, the default)

| Action | Keys |
|---|---|
| New message | Ctrl+N |
| Reply / Reply all / Forward | Ctrl+R / Ctrl+Shift+R / Ctrl+F |
| Send (while writing) | Alt+S or Ctrl+Enter |
| Mark read / unread | Ctrl+Q / Ctrl+U |
| Flag | Insert |
| Delete / Archive | Delete / Backspace |
| Move to a folder | Ctrl+Shift+V |
| Search | Ctrl+E |
| Sync | F5 or Ctrl+M |
| Mail / Calendar / People | Ctrl+1 / Ctrl+2 / Ctrl+3 |
| All inboxes | Ctrl+Shift+I |
| Open a message in its own window | Enter (Escape closes it) |
| In a message: open the link on this line | Enter |
| In a message: list of all links | Ctrl+Shift+L |
| Next / previous pane | F6 / Shift+F6 |
| Settings | Ctrl+comma |

Help > Keyboard shortcuts lists them all, including the Outlook set (Settings > General).

## Sign-in registrations (for whoever builds EMail)

Gmail and Outlook sign-in need the program to be registered with Google and Microsoft. The
GitHub build reads these repository secrets (Settings > Secrets and variables > Actions):

- `EMAIL_GOOGLE_CLIENT_ID` and `EMAIL_GOOGLE_CLIENT_SECRET`: a Google Cloud "Desktop app" OAuth
  client, with the Gmail API, Google Calendar API and People API turned on, and the app's
  publishing status set to **In production** (so sign-ins don't expire after 7 days).
- `EMAIL_MICROSOFT_CLIENT_ID`: a Microsoft Entra app registration for "Accounts in any
  organizational directory and personal Microsoft accounts", with a "Mobile and desktop
  applications" redirect URI of `http://localhost` and public client flows allowed.

- `EMAIL_YAHOO_CLIENT_ID` and `EMAIL_YAHOO_CLIENT_SECRET`: only after Yahoo approves EMail for mail access.
  Register the redirect URI `http://localhost:8642/yahoo` in Yahoo's developer console. Until then Yahoo
  accounts use app passwords.

Without them the program still builds; Gmail and Outlook sign-in then say they aren't set up, and
Yahoo uses app passwords.

## Building it yourself

```
pip install -r requirements.txt
python EMail.py
```

## Version numbers

Like Vision Studio: the version (26.0) changes only when a new one is named; the build number
goes up by one with every update. Both live in `emailapp/version.py`.

## License

GNU General Public License, version 3. See [LICENSE](LICENSE).
