"""Reading and writing the insides of email messages."""

import email
import email.policy
import html
import mimetypes
import os
import re
import time
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, parseaddr, parsedate_to_datetime, formatdate


def decode(value):
    if not value:
        return ""
    try:
        return str(make_header(decode_header(str(value)))).strip()
    except Exception:
        return str(value).strip()


def addresses(value):
    """'A <a@x>, b@y' -> [(name, email), ...] with names decoded."""
    out = []
    for name, addr in getaddresses([decode(value)] if value else []):
        if addr:
            out.append((name.strip().strip('"'), addr.strip()))
    return out


_ADDRESS = re.compile(r"^[^@\s/\\<>(),;:\"\[\]]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}$")


def valid_address(addr):
    """True for a normal email address (name@example.com). Catches typos like name@example/com."""
    return bool(_ADDRESS.match((addr or "").strip()))


def format_addresses(pairs):
    return ", ".join(formataddr((n, a)) if n else a for n, a in pairs)


def spoken_addresses(pairs):
    return ", ".join(n or a for n, a in pairs)


def parse_date(value):
    try:
        return parsedate_to_datetime(value).timestamp()
    except Exception:
        return 0.0


def normalize_subject(subject):
    s = (subject or "").strip()
    while True:
        new = re.sub(r"^\s*(re|fw|fwd|aw|wg|sv|vs|rv)\s*(\[\d+\])?\s*:\s*", "", s, flags=re.I)
        if new == s:
            return s.lower()
        s = new


def thread_key(message_id, in_reply_to, refs, subject):
    refs_list = (refs or "").split()
    if refs_list:
        return refs_list[0].strip("<>").lower()
    if in_reply_to:
        return in_reply_to.strip().strip("<>").lower()
    if normalize_subject(subject) and re.match(r"^\s*(re|fw|fwd)\s*:", subject or "", re.I):
        return "subject:" + normalize_subject(subject)
    return (message_id or "").strip("<>").lower() or "subject:" + normalize_subject(subject)


def html_to_text(markup):
    text = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", markup or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|table|blockquote)>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n• ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def snippet_of(text, length=160):
    flat = re.sub(r"\s+", " ", text or "").strip()
    return flat[:length]


def parse(raw: bytes):
    """Everything EMail needs from a full message."""
    msg = email.message_from_bytes(raw, policy=email.policy.compat32)
    text_parts, html_parts, attachments = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disposition = (part.get("Content-Disposition") or "").lower()
        filename = decode(part.get_filename() or "")
        payload = part.get_payload(decode=True) or b""
        if filename or "attachment" in disposition or not ctype.startswith("text/"):
            if ctype.startswith("multipart/"):
                continue
            if not filename:
                ext = mimetypes.guess_extension(ctype) or ".bin"
                filename = f"attachment{len(attachments) + 1}{ext}"
            content_id = (part.get("Content-ID") or "").strip("<> ")
            attachments.append({"filename": filename, "content_type": ctype, "size": len(payload),
                                "data": payload, "content_id": content_id,
                                "inline": "inline" in disposition and bool(content_id)})
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        (html_parts if ctype == "text/html" else text_parts).append(text)
    body_html = "\n".join(html_parts)
    body_text = "\n\n".join(text_parts) if text_parts else html_to_text(body_html)
    return {
        "subject": decode(msg.get("Subject")),
        "from": addresses(msg.get("From")),
        "to": addresses(msg.get("To")),
        "cc": addresses(msg.get("Cc")),
        "reply_to": addresses(msg.get("Reply-To")),
        "date": parse_date(msg.get("Date")),
        "message_id": (msg.get("Message-ID") or "").strip(),
        "in_reply_to": (msg.get("In-Reply-To") or "").strip(),
        "references": " ".join((msg.get("References") or "").split()),
        "list_unsubscribe": msg.get("List-Unsubscribe") or "",
        "body_text": body_text,
        "body_html": body_html,
        "attachments": attachments,
    }


def is_bulk(headers):
    """Newsletters and automatic mail: used to sort Focused and Other."""
    get = headers.get
    if get("List-Unsubscribe") or get("List-Id"):
        return True
    if (get("Precedence") or "").lower() in ("bulk", "list", "junk"):
        return True
    if (get("Auto-Submitted") or "no").lower() != "no":
        return True
    sender = parseaddr(get("From") or "")[1].lower()
    return bool(re.match(r"^(no-?reply|donotreply|do-not-reply|newsletter|news|marketing|notifications?)@", sender))


def text_to_html(text):
    escaped = html.escape(text or "")
    escaped = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', escaped)
    return ("<html><body><div style=\"font-family: Segoe UI, Arial, sans-serif; font-size: 11pt\">"
            + escaped.replace("\n", "<br>\n") + "</div></body></html>")


def build(from_pair, to, cc, bcc, subject, body_text, attachments=(), in_reply_to="", references="",
          as_html=True, importance="normal"):
    """Makes a ready-to-send message. attachments is a list of file paths."""
    msg = EmailMessage()
    msg["From"] = formataddr(from_pair)
    if to:
        msg["To"] = format_addresses(to)
    if cc:
        msg["Cc"] = format_addresses(cc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(time.time(), localtime=True)
    domain = from_pair[1].rsplit("@", 1)[-1] if "@" in from_pair[1] else None
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["X-Mailer"] = "EMail for Windows"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = (references + " " + in_reply_to).strip() if references else in_reply_to
    if importance == "high":
        msg["Importance"] = "High"
        msg["X-Priority"] = "1"
    elif importance == "low":
        msg["Importance"] = "Low"
        msg["X-Priority"] = "5"
    msg.set_content(body_text or "")
    if as_html:
        msg.add_alternative(text_to_html(body_text), subtype="html")
    for path in attachments:
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        with open(path, "rb") as f:
            msg.add_attachment(f.read(), maintype=maintype, subtype=subtype, filename=os.path.basename(path))
    recipients = [a for _, a in list(to) + list(cc) + list(bcc)]
    return msg, recipients


def quote_for_reply(row, body_text, forward=False):
    when = time.strftime("%A, %B %d, %Y %I:%M %p", time.localtime(row["date"] or time.time()))
    sender = formataddr((row["sender_name"], row["sender_email"])) if row["sender_name"] else row["sender_email"]
    if forward:
        head = ["", "", "-------- Forwarded message --------", f"From: {sender}", f"Sent: {when}",
                f"To: {row['to_addrs']}"]
        if row["cc_addrs"]:
            head.append(f"Cc: {row['cc_addrs']}")
        head += [f"Subject: {row['subject']}", ""]
        return "\n".join(head) + "\n" + (body_text or "")
    quoted = "\n".join("> " + line for line in (body_text or "").splitlines())
    return f"\n\nOn {when}, {sender} wrote:\n{quoted}"
