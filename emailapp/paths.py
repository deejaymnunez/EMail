"""Where EMail keeps its files: %APPDATA%\\EMail on Windows."""

import os
import sys

from .version import APP_NAME


def data_dir():
    override = os.environ.get("EMAIL_DATA_DIR")
    if override:
        base = override
    elif sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
    else:
        base = os.path.join(os.path.expanduser("~"), ".local", "share", APP_NAME)
    os.makedirs(base, exist_ok=True)
    return base


def db_path():
    return os.path.join(data_dir(), "mail.db")


def secrets_path():
    return os.path.join(data_dir(), "secrets.bin")


def attachments_dir():
    path = os.path.join(data_dir(), "Attachments")
    os.makedirs(path, exist_ok=True)
    return path


def log_path():
    return os.path.join(data_dir(), "EMail.log")


def resource_path(*parts):
    """A file shipped with the program (works inside the PyInstaller .exe too)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, *parts)
