"""Built-in settings for the mail services EMail knows about.

Adding a known account only needs an email address: the servers, ports and sign-in method
come from here. "Other account" lets people type their own IMAP and SMTP details.
"""

GOOGLE_SCOPES = [
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]

MICROSOFT_MAIL_SCOPES = [
    "https://outlook.office.com/IMAP.AccessAsUser.All",
    "https://outlook.office.com/SMTP.Send",
]
MICROSOFT_GRAPH_SCOPES = [
    "https://graph.microsoft.com/User.Read",
    "https://graph.microsoft.com/Calendars.ReadWrite",
    "https://graph.microsoft.com/Contacts.ReadWrite",
    "https://graph.microsoft.com/MailboxSettings.ReadWrite",
]

PROVIDERS = {
    "outlook": {
        "label": "Outlook.com",
        "hint": "Outlook.com, Hotmail, Live and MSN addresses.",
        "auth": "oauth_microsoft",
        "imap_host": "outlook.office365.com", "imap_port": 993,
        "smtp_host": "smtp-mail.outlook.com", "smtp_port": 587, "smtp_security": "starttls",
        "server_saves_sent": 1,
        "calendar": "graph", "contacts": "graph", "autoreply": "graph",
    },
    "office365": {
        "label": "Microsoft 365 (work or school)",
        "hint": "Work or school accounts. Some organizations block outside mail apps.",
        "auth": "oauth_microsoft",
        "imap_host": "outlook.office365.com", "imap_port": 993,
        "smtp_host": "smtp.office365.com", "smtp_port": 587, "smtp_security": "starttls",
        "server_saves_sent": 1,
        "calendar": "graph", "contacts": "graph", "autoreply": "graph",
    },
    "gmail": {
        "label": "Google (Gmail)",
        "hint": "Gmail and Google Workspace addresses. You sign in with Google in your browser.",
        "auth": "oauth_google",
        "imap_host": "imap.gmail.com", "imap_port": 993,
        "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "ssl",
        "server_saves_sent": 1,
        "calendar": "google", "contacts": "google", "autoreply": "google",
    },
    "yahoo": {
        "label": "Yahoo",
        "hint": "Yahoo Mail needs an app password, made once in your Yahoo account's security settings.",
        "auth": "password",
        "imap_host": "imap.mail.yahoo.com", "imap_port": 993,
        "smtp_host": "smtp.mail.yahoo.com", "smtp_port": 465, "smtp_security": "ssl",
        "server_saves_sent": 1,
        "caldav_url": "https://caldav.calendar.yahoo.com",
        "carddav_url": "https://carddav.address.yahoo.com",
        "calendar": "caldav", "contacts": "carddav", "autoreply": None,
        "password_help_url": "https://login.yahoo.com/myaccount/security/app-password",
        "password_label": "Yahoo app password",
    },
    "icloud": {
        "label": "iCloud",
        "hint": "iCloud Mail needs an app-specific password from your Apple account.",
        "auth": "password",
        "imap_host": "imap.mail.me.com", "imap_port": 993,
        "smtp_host": "smtp.mail.me.com", "smtp_port": 587, "smtp_security": "starttls",
        "server_saves_sent": 0,
        "caldav_url": "https://caldav.icloud.com",
        "carddav_url": "https://contacts.icloud.com",
        "calendar": "caldav", "contacts": "carddav", "autoreply": None,
        "password_help_url": "https://account.apple.com/account/manage",
        "password_label": "iCloud app-specific password",
    },
    "imap": {
        "label": "Other account (IMAP)",
        "hint": "Any other mail service. You type in the server details yourself.",
        "auth": "password",
        "imap_host": "", "imap_port": 993,
        "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",
        "server_saves_sent": 0,
        "calendar": "caldav", "contacts": "carddav", "autoreply": None,
        "password_label": "Password",
    },
    "local": {
        "label": "On this PC",
        "hint": "Mail kept only on this computer, such as an imported Outlook data file.",
        "auth": "none",
        "imap_host": "", "imap_port": 0, "smtp_host": "", "smtp_port": 0, "smtp_security": "none",
        "server_saves_sent": 0, "calendar": None, "contacts": None, "autoreply": None,
    },
}

ORDER = ["outlook", "office365", "gmail", "yahoo", "icloud", "imap"]


def guess_provider(email_addr):
    domain = email_addr.rsplit("@", 1)[-1].lower().strip()
    if domain in ("gmail.com", "googlemail.com"):
        return "gmail"
    if domain in ("outlook.com", "hotmail.com", "live.com", "msn.com", "passport.com") or \
            domain.startswith(("outlook.", "hotmail.", "live.")):
        return "outlook"
    if domain.startswith(("yahoo.", "ymail.", "rocketmail.")):
        return "yahoo"
    if domain in ("icloud.com", "me.com", "mac.com"):
        return "icloud"
    return None


def preset(provider):
    return PROVIDERS.get(provider, PROVIDERS["imap"])
