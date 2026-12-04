"""Rules: things EMail does by itself when new mail arrives, like Outlook's rules."""

from . import store

FIELDS = {
    "from": "From (name or address)",
    "to": "To or Cc",
    "subject": "Subject",
    "body": "Message text",
    "any": "Anywhere in the message",
}
OPS = {
    "contains": "contains",
    "not_contains": "doesn't contain",
    "is": "is exactly",
    "starts": "starts with",
    "ends": "ends with",
}
ACTIONS = {
    "move": "Move it to a folder",
    "read": "Mark it as read",
    "flag": "Flag it",
    "category": "Give it a category",
    "delete": "Delete it",
    "focused": "Put it in Focused",
    "other": "Put it in Other",
}


def all_rules():
    return store.q("SELECT * FROM rules ORDER BY sort, id")


def _field_text(row, field):
    if field == "from":
        return f"{row['sender_name']} {row['sender_email']}"
    if field == "to":
        return f"{row['to_addrs']} {row['cc_addrs']}"
    if field == "subject":
        return row["subject"] or ""
    if field == "body":
        return row["body_text"] or row["snippet"] or ""
    return " ".join(str(row[k] or "") for k in ("sender_name", "sender_email", "to_addrs", "cc_addrs",
                                                 "subject", "body_text", "snippet"))


def matches(rule, row):
    text = _field_text(row, rule["field"]).lower()
    value = (rule["value"] or "").lower().strip()
    op = rule["op"]
    if op == "contains":
        return value in text
    if op == "not_contains":
        return value not in text
    if op == "is":
        if rule["field"] == "from":
            return value in (row["sender_email"].lower(), (row["sender_name"] or "").lower())
        return text.strip() == value
    if op == "starts":
        return text.strip().startswith(value)
    if op == "ends":
        return text.strip().endswith(value)
    return False


def plan(rows):
    """For each message, the list of (action, value) the rules ask for."""
    rules = [r for r in all_rules() if r["enabled"]]
    result = {}
    for row in rows:
        actions = []
        for rule in rules:
            if rule["account_id"] and rule["account_id"] != row["account_id"]:
                continue
            if matches(rule, row):
                actions.append((rule["action"], rule["action_value"]))
                if rule["stop"]:
                    break
        if actions:
            result[row["id"]] = actions
    return result


def describe(rule):
    action = ACTIONS.get(rule["action"], rule["action"])
    if rule["action"] in ("move", "category") and rule["action_value"]:
        target = rule["action_value"]
        if rule["action"] == "move" and "|" in target:
            target = target.split("|", 1)[1]
        action += f": {target}"
    state = "" if rule["enabled"] else " (off)"
    return f"{rule['name']}{state}. If {FIELDS[rule['field']].lower()} {OPS[rule['op']]} \"{rule['value']}\", {action.lower()}."
