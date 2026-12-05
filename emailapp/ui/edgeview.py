"""The message viewer: Microsoft Edge's built-in viewer (WebView2), placed inside EMail's window.

WebView2 is part of Windows 10 and 11. Screen readers read it exactly like a page in Edge, in
browse mode: arrows read line by line, links say "link", Enter opens them, H moves by heading,
and the elements list works. Like classic Outlook:
- pictures from the internet are stopped until you ask for them (or trust the sender);
- scripts in messages never run;
- links open in your normal web browser.
"""

import html as html_lib
import logging
import os
import sys
import tempfile
import time

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QWidget

from ..paths import data_dir
from .messagehtml import ACTION_SCHEME, CSS, links_in_html

log = logging.getLogger("EMail")
_render_dir = tempfile.mkdtemp(prefix="EMail-view-")
_clr_ready = None
_environment = None          # one shared Edge environment (browser process) for every viewer
_environment_task = None


def _webview_lib_dir():
    """Where the WebView2 .NET libraries are: next to the program when packaged, else in the
    pywebview package (which ships them)."""
    candidates = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidates.append(os.path.join(base, "webview", "lib"))
    try:
        import importlib.util
        spec = importlib.util.find_spec("webview")
        if spec and spec.submodule_search_locations:
            candidates.append(os.path.join(list(spec.submodule_search_locations)[0], "lib"))
    except Exception:
        pass
    for c in candidates:
        if os.path.exists(os.path.join(c, "Microsoft.Web.WebView2.Core.dll")):
            return c
    return None


def available():
    """True when Edge's viewer can be used on this PC."""
    global _clr_ready
    if _clr_ready is not None:
        return _clr_ready
    _clr_ready = False
    if sys.platform != "win32":
        return False
    lib = _webview_lib_dir()
    if not lib:
        log.warning("WebView2 libraries not found")
        return False
    try:
        import clr  # pythonnet
        native = os.path.join(lib, "runtimes", "win-x64", "native")
        os.environ["PATH"] = native + os.pathsep + lib + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            for d in (lib, native):
                if os.path.isdir(d):
                    os.add_dll_directory(d)
        clr.AddReference("System")
        clr.AddReference("System.Drawing")
        clr.AddReference(os.path.join(lib, "Microsoft.Web.WebView2.Core.dll"))
        from Microsoft.Web.WebView2.Core import CoreWebView2Environment
        version = CoreWebView2Environment.GetAvailableBrowserVersionString(None)
        log.info("Edge WebView2 runtime %s", version)
        _clr_ready = bool(version)
    except Exception:
        log.exception("Edge WebView2 is not available")
        _clr_ready = False
    return _clr_ready


def _start_environment():
    global _environment_task
    if _environment_task is None:
        from Microsoft.Web.WebView2.Core import CoreWebView2Environment, CoreWebView2EnvironmentOptions
        folder = os.path.join(data_dir(), "WebView2")
        os.makedirs(folder, exist_ok=True)
        options = CoreWebView2EnvironmentOptions()
        options.AdditionalBrowserArguments = "--disable-features=ElasticOverscroll"
        _environment_task = CoreWebView2Environment.CreateAsync(None, folder, options)
    return _environment_task


def _is_down(vk):
    import ctypes
    return bool(ctypes.windll.user32.GetKeyState(vk) & 0x8000)


class EdgeView(QWidget):
    """A native child window that hosts Edge's viewer. Same interface as the other viewers."""
    show_pictures_requested = pyqtSignal()
    trust_requested = pyqtSignal()
    load_finished = pyqtSignal(bool)
    key_command = pyqtSignal(str)     # "escape", "f6", "shift+f6", or a shortcut like "ctrl+r"
    leave_focus = pyqtSignal(bool)    # True: Tab past the end; False: Shift+Tab past the start

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Message")
        self.links = []
        self.allow_remote = False
        self.controller = None
        self.core = None
        self._pending = None
        self._want_focus = False
        self._file = os.path.join(_render_dir, f"view{id(self)}.html")
        self._task = None
        self._poll = QTimer(self)
        self._poll.setInterval(30)
        self._poll.timeout.connect(self._check_tasks)
        from PyQt6.QtWidgets import QApplication
        QApplication.instance().aboutToQuit.connect(self.close_viewer)
        QTimer.singleShot(0, self._begin)

    # --------------------------------------------------------------- setup

    def _begin(self):
        try:
            _start_environment()
            self._poll.start()
        except Exception:
            log.exception("couldn't start Edge's viewer")

    def _check_tasks(self):
        """WebView2 starts up in the background; this checks on it from the window's own thread."""
        global _environment
        try:
            if _environment is None:
                if not _environment_task.IsCompleted:
                    return
                if _environment_task.IsFaulted:
                    log.error("Edge environment failed: %s", _environment_task.Exception)
                    self._poll.stop()
                    return
                _environment = _environment_task.Result
            if self._task is None:
                from System import IntPtr
                self._task = _environment.CreateCoreWebView2ControllerAsync(IntPtr(int(self.winId())))
                return
            if not self._task.IsCompleted:
                return
            self._poll.stop()
            if self._task.IsFaulted:
                log.error("Edge viewer failed: %s", self._task.Exception)
                return
            self._ready(self._task.Result)
        except Exception:
            self._poll.stop()
            log.exception("Edge viewer start-up failed")

    def _ready(self, controller):
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
        self.controller = controller
        self.core = controller.CoreWebView2
        s = self.core.Settings
        s.IsScriptEnabled = False
        s.AreDefaultScriptDialogsEnabled = False
        s.AreDevToolsEnabled = False
        s.IsStatusBarEnabled = False
        s.AreBrowserAcceleratorKeysEnabled = False
        s.IsWebMessageEnabled = False
        s.IsZoomControlEnabled = True
        s.AreDefaultContextMenusEnabled = True
        try:
            s.IsGeneralAutofillEnabled = False
            s.IsPasswordAutosaveEnabled = False
        except Exception:
            pass
        self.core.NavigationStarting += self._navigation_starting
        self.core.NavigationCompleted += self._navigation_completed
        self.core.NewWindowRequested += self._new_window
        self.core.AddWebResourceRequestedFilter("http://*", CoreWebView2WebResourceContext.All)
        self.core.AddWebResourceRequestedFilter("https://*", CoreWebView2WebResourceContext.All)
        self.core.WebResourceRequested += self._resource_requested
        controller.AcceleratorKeyPressed += self._accelerator
        controller.MoveFocusRequested += self._move_focus_requested
        self._fit()
        controller.IsVisible = True
        log.info("Edge viewer ready")
        if self._pending:
            self.core.Navigate(self._pending)
            self._pending = None
        if self._want_focus:
            self.focus_document()

    # ------------------------------------------------------------- events

    def _navigation_starting(self, sender, args):
        uri = str(args.Uri)
        if uri.startswith("file:") or uri.startswith("about:") or uri.startswith("data:"):
            return
        args.Cancel = True
        if uri.startswith(ACTION_SCHEME + ":"):
            action = uri.split(":", 1)[1].strip("/")
            QTimer.singleShot(0, lambda: self._action(action))
        elif uri.lower().startswith(("http:", "https:", "mailto:", "ftp:")):
            QTimer.singleShot(0, lambda: QDesktopServices.openUrl(QUrl(uri)))

    def _new_window(self, sender, args):
        args.Handled = True
        uri = str(args.Uri)
        if uri.lower().startswith(("http:", "https:", "mailto:", "ftp:")):
            QTimer.singleShot(0, lambda: QDesktopServices.openUrl(QUrl(uri)))

    def _resource_requested(self, sender, args):
        if self.allow_remote:
            return
        try:
            args.Response = _environment.CreateWebResourceResponse(None, 403, "Blocked by EMail", "")
        except Exception:
            log.exception("couldn't block a picture")

    def _navigation_completed(self, sender, args):
        ok = bool(args.IsSuccess)
        QTimer.singleShot(0, lambda: self.load_finished.emit(ok))

    def _accelerator(self, sender, args):
        """Keys pressed while in the message: EMail's own shortcuts still work there."""
        from Microsoft.Web.WebView2.Core import CoreWebView2KeyEventKind
        if args.KeyEventKind not in (CoreWebView2KeyEventKind.KeyDown, CoreWebView2KeyEventKind.SystemKeyDown):
            return
        vk = int(args.VirtualKey)
        ctrl, shift, alt = _is_down(0x11), _is_down(0x10), _is_down(0x12)
        name = None
        if vk == 0x1B:
            name = "escape"
        elif vk == 0x75:
            name = "shift+f6" if shift else "f6"
        elif ctrl and 0x41 <= vk <= 0x5A:
            letter = chr(vk).lower()
            if letter in "rfnpqud" or (shift and letter in "rlpvic"):
                name = ("ctrl+shift+" if shift else "ctrl+") + letter
        elif vk in (0x74, 0x78):  # F5, F9
            name = "f5" if vk == 0x74 else "f9"
        elif vk == 0x2E and not (ctrl or alt):
            name = "delete"
        if name:
            args.Handled = True
            QTimer.singleShot(0, lambda: self.key_command.emit(name))

    def _move_focus_requested(self, sender, args):
        from Microsoft.Web.WebView2.Core import CoreWebView2MoveFocusReason
        forward = args.Reason == CoreWebView2MoveFocusReason.Next
        args.Handled = True
        QTimer.singleShot(0, lambda: self.leave_focus.emit(forward))

    def _action(self, name):
        if name == "show-pictures":
            self.show_pictures_requested.emit()
        elif name == "trust-sender":
            self.trust_requested.emit()

    # ------------------------------------------------------------- display

    def _fit(self):
        if self.controller is None:
            return
        from System.Drawing import Rectangle
        ratio = self.devicePixelRatioF()
        self.controller.Bounds = Rectangle(0, 0, max(1, int(self.width() * ratio)), max(1, int(self.height() * ratio)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def showEvent(self, event):
        super().showEvent(event)
        if self.controller is not None:
            self.controller.IsVisible = True
            self._fit()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.controller is not None:
            self.controller.IsVisible = False

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focus_document()

    def show_document(self, title, body_html, allow_remote=False):
        self.allow_remote = allow_remote
        self.links = links_in_html(body_html)
        doc = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{html_lib.escape(title)}</title>'
               f"<style>{CSS}</style>{body_html}")
        with open(self._file, "w", encoding="utf-8") as f:
            f.write(doc)
        uri = QUrl.fromLocalFile(self._file).toString() + f"?t={time.time()}"
        if self.core is None:
            self._pending = uri
        else:
            self.core.Navigate(uri)

    def show_text(self, text):
        self.show_document("EMail", "</head><body><p>" + html_lib.escape(text).replace("\n", "<br>") + "</p></body></html>")

    def focus_document(self):
        self._want_focus = True
        if self.controller is None:
            return
        try:
            import ctypes
            from Microsoft.Web.WebView2.Core import CoreWebView2MoveFocusReason
            ctypes.windll.user32.SetFocus(int(self.winId()))
            self.controller.MoveFocus(CoreWebView2MoveFocusReason.Programmatic)
            self._want_focus = False
        except Exception:
            log.exception("couldn't move focus into the message")

    def print(self, _printer=None):
        if self.core is not None:
            try:
                self.core.ShowPrintUI()
            except Exception:
                log.exception("printing failed")

    def close_viewer(self):
        if self.controller is not None:
            try:
                self.controller.Close()
            except Exception:
                pass
            self.controller = None
            self.core = None

    def closeEvent(self, event):
        self.close_viewer()
        super().closeEvent(event)
