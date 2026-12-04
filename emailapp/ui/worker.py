"""Running slow work (sign-in, calendar changes, imports) off the window's thread."""

import threading
import traceback

from PyQt6.QtCore import QObject, pyqtSignal


class _Relay(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(object)


_live = set()


def run(fn, on_done=None, on_error=None):
    """Calls fn() in a background thread; on_done(result) or on_error(exception) run on the window's thread."""
    relay = _Relay()
    _live.add(relay)

    def finish(callback, value):
        _live.discard(relay)
        if callback:
            callback(value)
    relay.done.connect(lambda value: finish(on_done, value))
    relay.failed.connect(lambda exc: finish(on_error, exc))

    def target():
        try:
            result = fn()
        except Exception as exc:
            exc.trace = traceback.format_exc()
            relay.failed.emit(exc)
            return
        relay.done.emit(result)
    threading.Thread(target=target, daemon=True).start()
