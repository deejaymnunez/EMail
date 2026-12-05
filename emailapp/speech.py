"""Speaking short messages through the running screen reader (NVDA or JAWS).

Used for things that happen without the focus moving, like "3 new messages" or "Message
sent". If no screen reader is running, nothing is spoken (the status bar still shows it).
"""

import logging
import sys
import threading

log = logging.getLogger("EMail")
_outputs = None
_lock = threading.Lock()


def _load():
    global _outputs
    with _lock:
        if _outputs is None:
            _outputs = _connect()
    return _outputs


def _connect():
    _outputs = []
    if sys.platform != "win32":
        return _outputs
    try:
        from accessible_output2.outputs import nvda
        _outputs.append(nvda.NVDA())
    except Exception as exc:
        log.info("NVDA speech not available: %s", exc)
    # JAWS is reached through a COM object that can take a long time to load, so it is only
    # loaded when JAWS is actually running.
    if _jaws_running():
        try:
            from accessible_output2.outputs import jaws
            _outputs.append(jaws.Jaws())
        except Exception as exc:
            log.info("JAWS speech not available: %s", exc)
    return _outputs


def _jaws_running():
    try:
        import ctypes
        return bool(ctypes.windll.user32.FindWindowW("JFWUI2", None))
    except Exception:
        return False


def warm_up():
    """Connects to the screen reader once the window is up, rather than at the first announcement.
    Runs on the window's thread, because the JAWS connection (COM) belongs to the thread that made it."""
    _load()


def speak(text, interrupt=False):
    if not text:
        return
    for output in _load():
        try:
            if output.is_active():
                output.speak(text, interrupt=interrupt)
                return
        except Exception:
            continue
