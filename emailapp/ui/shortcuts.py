"""Keyboard shortcuts. Windows Mail's are the default; Outlook's can be chosen in Settings."""

COMMON = {
    "new_message": ["Ctrl+N"],
    "reply": ["Ctrl+R"],
    "reply_all": ["Ctrl+Shift+R"],
    "forward": ["Ctrl+F"],
    "mark_read": ["Ctrl+Q"],
    "mark_unread": ["Ctrl+U"],
    "flag": ["Insert"],
    "delete": ["Delete", "Ctrl+D"],
    "search": ["Ctrl+E"],
    "move": ["Ctrl+Shift+V"],
    "archive": ["Backspace"],
    "go_mail": ["Ctrl+1"],
    "go_calendar": ["Ctrl+2"],
    "go_people": ["Ctrl+3"],
    "next_pane": ["F6"],
    "prev_pane": ["Shift+F6"],
    "settings": ["Ctrl+,"],
    "print": ["Ctrl+P"],
    "open_message": ["Ctrl+O"],
    "categorize": ["Ctrl+Shift+C"],
    "focused_toggle": ["Ctrl+Shift+F"],
    "read_aloud_summary": ["Ctrl+Shift+S"],
    "send": ["Alt+S", "Ctrl+Return"],
    "save_draft": ["Ctrl+S"],
    "attach": ["Ctrl+Shift+A"],
}

SCHEMES = {
    "windows_mail": dict(COMMON, **{
        "sync": ["F5", "Ctrl+M"],
        "go_inbox": ["Ctrl+Shift+I"],
        "new_event": ["Ctrl+Shift+E"],
    }),
    "outlook": dict(COMMON, **{
        "sync": ["F9", "Ctrl+M"],
        "search": ["Ctrl+E", "F3"],
        "go_inbox": ["Ctrl+Shift+I"],
        "new_message": ["Ctrl+N", "Ctrl+Shift+M"],
        "new_event": ["Ctrl+Shift+Q"],
        "new_contact": ["Ctrl+Shift+C"],
        "categorize": ["Ctrl+Shift+G"],
    }),
}

NAMES = {"windows_mail": "Windows Mail (default)", "outlook": "Outlook"}


def keys(scheme, action):
    return SCHEMES.get(scheme, SCHEMES["windows_mail"]).get(action, [])
