"""Speaking short messages through the running screen reader (NVDA or JAWS).

Used for things that happen without the focus moving, like "3 new messages" or "Message
sent". If no screen reader is running, nothing is spoken (the status bar still shows it).
"""

import logging
import sys

log = logging.getLogger("EMail")
_outputs = None


def _load():
    global _outputs
    if _outputs is not None:
        return _outputs
    _outputs = []
    if sys.platform != "win32":
        return _outputs
    try:
        from accessible_output2.outputs import jaws, nvda
        for cls in (nvda.NVDA, jaws.Jaws):
            try:
                _outputs.append(cls())
            except Exception:
                pass
    except Exception as exc:
        log.info("screen reader speech not available: %s", exc)
    return _outputs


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
