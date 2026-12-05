"""EMail: a mail, calendar and people app for Windows, laid out like Windows Mail and built for
screen readers. Start it with:  python EMail.py"""

import logging
import logging.handlers
import sys

from emailapp.paths import log_path
from emailapp.version import APP_NAME, FULL_VERSION


def write_icon_file(path):
    """Draws EMail's icon (a white envelope on blue) and saves it as a Windows .ico file."""
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPolygonF

    app = QGuiApplication.instance() or QGuiApplication(["icon"])
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = QImage(size, size, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor("#0F6CBD"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.18, size * 0.18)
        m = size * 0.18
        env = QRectF(m, size * 0.28, size - 2 * m, size * 0.46)
        p.setBrush(QColor("white"))
        p.drawRect(env)
        pen = QPen(QColor("#0F6CBD"))
        pen.setWidthF(max(1.0, size / 20))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(env.left(), env.top()), QPointF(env.center().x(), env.center().y() + size * 0.04),
                                  QPointF(env.right(), env.top())]))
        p.end()
        images.append(img)
    # Write a multi-size .ico (PNG-compressed entries, supported since Windows Vista).
    import struct
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
    blobs = []
    for img in images:
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        blobs.append(bytes(data))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for img, blob in zip(images, blobs):
        w = img.width() if img.width() < 256 else 0
        entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    with open(path, "wb") as f:
        f.write(header + entries + b"".join(blobs))
    del app


def init_com():
    """Edge's viewer needs the window thread to be a single-threaded COM apartment."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0x2)
        except Exception:
            pass


def self_test():
    """Used by the build: loads every part of the program and opens the window off-screen, then
    exits with 0 if all went well. Catches pieces missing from the packaged .exe."""
    import os
    import tempfile
    os.environ["EMAIL_DATA_DIR"] = tempfile.mkdtemp(prefix="EMail-selftest-")
    if sys.platform != "win32":
        os.environ["QT_QPA_PLATFORM"] = "offscreen"   # Edge's viewer needs a real window on Windows
    import accessible_output2  # noqa: F401
    import google_auth_oauthlib.flow  # noqa: F401
    import icalendar  # noqa: F401
    import msal  # noqa: F401
    import recurring_ical_events  # noqa: F401
    import vobject  # noqa: F401
    from emailapp import pstimport, speech
    if sys.platform == "win32" and not pstimport.available():
        raise SystemExit(3)
    speech.speak("")
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication
    from emailapp.ui.mainwindow import MainWindow
    MainWindow._startup = lambda self: None
    app = QApplication(sys.argv)
    from emailapp import startup
    startup.send_to_running("show")   # loads the part that stops a second copy starting
    window = MainWindow()
    window.move(-3000, -3000)
    window.show()
    window.go(1)
    window.go(2)
    window.go(0)
    # On Windows, Edge's message viewer must start and show a page in the packaged program.
    rendered = {}
    view = window.reader.browser
    if sys.platform == "win32":
        from emailapp.ui import edgeview
        if not edgeview.available():
            raise SystemExit(5)
        view.load_finished.connect(lambda ok: rendered.setdefault("ok", ok))
        view.load_finished.connect(lambda ok: QTimer.singleShot(300, app.quit))
        view.show_document("Self test", "</head><body><h1>Self test</h1><p>EMail works.</p></body></html>")
        QTimer.singleShot(60000, app.quit)
    else:
        rendered["ok"] = True
        QTimer.singleShot(500, app.quit)
    app.exec()
    if not rendered.get("ok"):
        # Leave the program's log where the build can show it.
        try:
            import shutil
            from emailapp.paths import data_dir
            shutil.copy(os.path.join(data_dir(), "EMail.log"), "selftest.log")
        except Exception:
            pass
        raise SystemExit(4)
    window.engine.shutdown()
    with open(os.path.join(os.environ["EMAIL_DATA_DIR"], "selftest.ok"), "w") as f:
        f.write("ok")
    print("self-test passed")


def main():
    init_com()
    if "--self-test" in sys.argv:
        self_test()
        return
    if "--make-icon" in sys.argv:  # used by the build
        i = sys.argv.index("--make-icon")
        write_icon_file(sys.argv[i + 1] if len(sys.argv) > i + 1 else "EMail.ico")
        return
    handler = logging.handlers.RotatingFileHandler(log_path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    log = logging.getLogger("EMail")
    log.info("%s %s starting", APP_NAME, FULL_VERSION)

    def log_unhandled(exc_type, exc, tb):
        log.error("unhandled error", exc_info=(exc_type, exc, tb))
    sys.excepthook = log_unhandled
    import threading
    threading.excepthook = lambda args: log.error("unhandled error in %s", args.thread.name if args.thread else "?",
                                                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EMail.Mail")
        except Exception:
            pass
    from PyQt6.QtWidgets import QApplication
    from emailapp.ui.mainwindow import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)   # EMail can keep running in the system tray
    from emailapp import startup, store
    mailto = next((a for a in sys.argv[1:] if a.lower().startswith("mailto:")), None)
    in_tray = "--tray" in sys.argv
    # Already running? Hand over to that copy instead of starting a second one.
    if startup.send_to_running(mailto or ("tray" if in_tray else "show")):
        log.info("EMail is already running; handed over to it")
        return
    window = MainWindow()
    window.copy_server = startup.listen(window, window.handle_message_from_other_copy)
    # Windows signing out or an installer closing EMail: really quit, don't hide in the tray.
    app.commitDataRequest.connect(lambda *_: setattr(window, "_quitting", True))
    app.aboutToQuit.connect(window.save_window_state)
    window.restore_window_state()
    startup.apply()
    if in_tray and store.accounts() and window.tray.isVisible():
        log.info("started in the system tray")
    else:
        window.show_window()
    if mailto:  # opened from an email link
        window.show_window()
        window.open_mailto(mailto)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
