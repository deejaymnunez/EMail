"""Starting EMail with Windows (in the system tray), and making sure only one copy runs."""

import logging
import os
import sys

from . import store

log = logging.getLogger("EMail")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "EMail"


def wanted():
    """EMail starts with Windows once an account has been added, unless it's turned off in Settings."""
    return store.setting_bool("start_with_windows") and any(a["provider"] != "local" for a in store.accounts())


def apply():
    """Adds or removes EMail from the programs Windows starts when you sign in."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return  # only the installed program, never a copy run from source
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if wanted():
                winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, f'"{os.path.abspath(sys.executable)}" --tray')
            else:
                try:
                    winreg.DeleteValue(key, VALUE)
                except FileNotFoundError:
                    pass
    except Exception:
        log.exception("couldn't update starting with Windows")


def _server_name():
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return f"EMail-{user}"


def send_to_running(message):
    """If EMail is already running, hands it the message ("show" or a mailto: link) and returns True."""
    from PyQt6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
    if not sock.waitForConnected(500):
        return False
    sock.write(message.encode("utf-8"))
    sock.flush()
    sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    return True


def listen(parent, on_message):
    """Lets a second copy of EMail hand over to this one."""
    from PyQt6.QtNetwork import QLocalServer
    QLocalServer.removeServer(_server_name())
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(_server_name()):
        log.warning("couldn't listen for other copies: %s", server.errorString())

    def incoming():
        conn = server.nextPendingConnection()
        if conn is None:
            return

        def read():
            if conn.bytesAvailable() or conn.waitForReadyRead(1000):
                text = bytes(conn.readAll()).decode("utf-8", "replace").strip()
                conn.disconnectFromServer()
                on_message(text or "show")
        conn.readyRead.connect(read)
        if conn.bytesAvailable():
            read()
    server.newConnection.connect(incoming)
    return server
