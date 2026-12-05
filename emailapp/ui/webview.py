"""Messages shown as a web document, like the classic Outlook reading pane.

Screen readers read it in browse mode: arrows read line by line, links say "link", Enter opens
them, H moves by heading, and the elements list works. Like classic Outlook:
- pictures from the internet are not downloaded until you ask, or the sender is trusted;
- scripts in messages never run;
- links open in your normal web browser;
- attachments are never opened by themselves.
"""

import base64
import html as html_lib
import os
import re
import tempfile
import time
from html.parser import HTMLParser

from PyQt6.QtCore import QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineSettings,
                                   QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor)
from PyQt6.QtWebEngineWidgets import QWebEngineView

from .. import store

ACTION_SCHEME = "email-action"
_render_dir = tempfile.mkdtemp(prefix="EMail-view-")

CSS = """
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 11pt; margin: 12px; color: #1b1b1b; background: #fff; }
.header h1 { font-size: 15pt; font-weight: 600; margin: 0 0 6px 0; }
.header p { margin: 2px 0; }
.infobar { background: #fff4ce; border: 1px solid #e6d28a; padding: 6px 10px; margin: 10px 0; }
.infobar p { margin: 2px 0; }
hr.split { border: none; border-top: 1px solid #ccc; margin: 12px 0; }
.plain { white-space: pre-wrap; font-family: inherit; }
"""


def trusted(sender):
    row = store.q1("SELECT 1 FROM trusted_senders WHERE email=?", ((sender or "").lower(),))
    return row is not None


def trust(sender):
    store.run("INSERT OR IGNORE INTO trusted_senders(email) VALUES (?)", ((sender or "").lower(),))


def untrust(sender):
    store.run("DELETE FROM trusted_senders WHERE email=?", ((sender or "").lower(),))


def has_remote_content(markup):
    return bool(re.search(r"""(?is)(src|background|srcset)\s*=\s*["']?\s*https?:|url\(\s*["']?https?:""", markup or ""))


def sanitize(markup):
    """Takes out anything active: scripts, event handlers, frames, embedded objects, auto-refresh."""
    s = markup or ""
    s = re.sub(r"(?is)<(script|iframe|frame|frameset|object|embed|applet|noscript)\b.*?(</\1\s*>|$)", "", s)
    s = re.sub(r"(?is)<(script|iframe|frame|object|embed|applet|base|link)\b[^>]*>", "", s)
    s = re.sub(r"(?is)<meta\b[^>]*http-equiv[^>]*>", "", s)
    s = re.sub(r"""(?is)\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", s)
    s = re.sub(r"""(?is)(href|src)\s*=\s*(["']?)\s*javascript:[^"'>\s]*\2""", r'\1=""', s)
    return s


def split_document(markup):
    """(styles, body inner HTML) of a full HTML message."""
    styles = "".join(re.findall(r"(?is)<style\b[^>]*>.*?</style>", markup or ""))
    m = re.search(r"(?is)<body\b[^>]*>(.*)</body>", markup or "")
    body = m.group(1) if m else re.sub(r"(?is)</?(html|head|body)\b[^>]*>|<head\b.*?</head>|<title\b.*?</title>", "",
                                       markup or "")
    body = re.sub(r"(?is)<style\b[^>]*>.*?</style>", "", body)
    return styles, body


def inline_cid_images(markup, attachments):
    by_cid = {a["content_id"]: a for a in attachments if a.get("content_id")}

    def repl(m):
        att = by_cid.get(m.group(2).strip("<>"))
        if not att:
            return m.group(0)
        data = base64.b64encode(att["data"]).decode()
        return f'{m.group(1)}data:{att["content_type"]};base64,{data}'
    return re.sub(r"""(?i)(src\s*=\s*["']?)cid:([^"'\s>]+)""", repl, markup)


def text_to_html(text):
    escaped = html_lib.escape(text or "")
    escaped = re.sub(r"(https?://[^\s<>\"]+[^\s<>\".,;:!?)\]])", r'<a href="\1">\1</a>', escaped)
    return f'<div class="plain">{escaped}</div>'


class _LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []
        elif tag == "img" and self._href is not None:
            alt = dict(attrs).get("alt")
            if alt:
                self._text.append(alt)

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            href = self._href
            text = re.sub(r"\s+", " ", "".join(self._text)).strip()
            if href.lower().startswith(("http:", "https:", "mailto:", "ftp:")):
                self.links.append((text or href, href))
            self._href = None


def links_in_html(markup):
    parser = _LinkCollector()
    try:
        parser.feed(markup or "")
    except Exception:
        pass
    return parser.links


class _Interceptor(QWebEngineUrlRequestInterceptor):
    """Blocks everything from the internet unless pictures were allowed for the message showing."""

    def __init__(self):
        super().__init__()
        self.allow_remote = False
        self.blocked = []

    def interceptRequest(self, info):
        scheme = info.requestUrl().scheme()
        if scheme in ("file", "data", "about", "qrc", ACTION_SCHEME):
            return
        R = QWebEngineUrlRequestInfo.ResourceType
        if scheme in ("http", "https") and self.allow_remote and \
                info.resourceType() in (R.ResourceTypeImage, R.ResourceTypeStylesheet, R.ResourceTypeFontResource):
            return
        self.blocked.append(info.requestUrl().toString())
        info.block(True)


_profile = None
_interceptors = []


def _shared_profile():
    global _profile
    if _profile is None:
        from PyQt6.QtWidgets import QApplication
        # No name: nothing is kept on disk (no cookies, no cache). Owned by the application so it
        # outlives every message view.
        _profile = QWebEngineProfile(QApplication.instance())
        s = _profile.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.AutoLoadImages, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.SpatialNavigationEnabled, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.FocusOnNavigationEnabled, False)
    return _profile


class _Page(QWebEnginePage):
    action = pyqtSignal(str)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        scheme = url.scheme()
        if scheme == ACTION_SCHEME:
            self.action.emit(url.path() or url.host())
            return False
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            if scheme in ("http", "https", "mailto", "ftp"):
                QDesktopServices.openUrl(url)
            return False
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeFormSubmitted:
            return False
        return scheme in ("file", "data", "about")

    def createWindow(self, _type):
        return None


class MessageView(QWebEngineView):
    """The message as a document. show_pictures_requested / trust_requested come from the notice links."""
    show_pictures_requested = pyqtSignal()
    trust_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.interceptor = _Interceptor()
        _interceptors.append(self.interceptor)
        page = _Page(_shared_profile(), self)
        page.setUrlRequestInterceptor(self.interceptor)
        page.action.connect(self._action)
        self.setPage(page)
        from PyQt6.QtWidgets import QApplication
        QApplication.instance().aboutToQuit.connect(self._release)
        self.setAccessibleName("Message")
        self.links = []
        self._file = os.path.join(_render_dir, f"view{id(self)}.html")

    def _release(self):
        # Pages must go before the profile they belong to when EMail closes.
        try:
            page = self.page()
            self.setPage(QWebEnginePage(self))
            page.deleteLater()
            page.setParent(None)
            del page
        except RuntimeError:
            pass

    def _action(self, name):
        if name == "show-pictures":
            self.show_pictures_requested.emit()
        elif name == "trust-sender":
            self.trust_requested.emit()

    def show_document(self, title, body_html, allow_remote=False):
        self.interceptor.allow_remote = allow_remote
        self.links = links_in_html(body_html)
        doc = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{html_lib.escape(title)}</title>'
               f"<style>{CSS}</style>{body_html}")
        with open(self._file, "w", encoding="utf-8") as f:
            f.write(doc)
        self.load(QUrl.fromLocalFile(self._file))

    def show_text(self, text):
        self.show_document("EMail", "</head><body><p>" + html_lib.escape(text).replace("\n", "<br>") + "</p></body></html>")

    def focus_document(self):
        target = self.focusProxy() or self
        target.setFocus()


def build_message_html(row, parsed, attachments, plain, pictures_allowed):
    """The whole page: subject heading, sender details, the picture notice, then the message."""
    sender = row["sender_email"] or ""
    lines = []
    lines.append(f"<h1>{html_lib.escape(row['subject'] or '(no subject)')}</h1>")
    who = (f"{html_lib.escape(row['sender_name'])} &lt;{html_lib.escape(sender)}&gt;" if row["sender_name"]
           else html_lib.escape(sender))
    lines.append(f"<p>From: {who}</p>")
    lines.append("<p>Sent: " + html_lib.escape(time.strftime("%A, %B %d, %Y %I:%M %p", time.localtime(row["date"] or 0))) + "</p>")
    if row["to_addrs"]:
        lines.append(f"<p>To: {html_lib.escape(row['to_addrs'])}</p>")
    if row["cc_addrs"]:
        lines.append(f"<p>Cc: {html_lib.escape(row['cc_addrs'])}</p>")
    cats = store.message_categories(row)
    if cats:
        lines.append("<p>Categories: " + html_lib.escape(", ".join(cats)) + "</p>")
    if row["flagged"]:
        lines.append("<p>Flagged for follow up.</p>")
    if attachments:
        names = ", ".join(html_lib.escape(a["filename"]) for a in attachments)
        lines.append(f"<p>{len(attachments)} attachment{'s' if len(attachments) != 1 else ''}: {names}</p>")
    header = '<div class="header">' + "".join(lines) + "</div>"

    styles, notice = "", ""
    if parsed.get("body_html") and not plain:
        styles, body = split_document(sanitize(parsed["body_html"]))
        body = inline_cid_images(body, parsed.get("attachments", []))
        if has_remote_content(body + styles) and not pictures_allowed:
            notice = ('<div class="infobar"><p>To help protect your privacy, EMail stopped some pictures in this '
                      'message from downloading.</p>'
                      f'<p><a href="{ACTION_SCHEME}:show-pictures">Download pictures</a> (Ctrl+Shift+P). '
                      f'<a href="{ACTION_SCHEME}:trust-sender">Always download pictures from '
                      f'{html_lib.escape(sender)}</a>.</p></div>')
    else:
        body = text_to_html(parsed.get("body_text") or "")
    return (f"{styles}</head><body>{header}{notice}<hr class=\"split\">"
            f'<div class="message">{body}</div></body></html>')
