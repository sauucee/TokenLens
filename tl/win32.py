"""Win32 notification icon and cache-scoped desktop activation. Windows only."""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
import hashlib
import os

from .cli import cache_path

# Two small integers identify the selected view. No file names, command lines
# or pointers are accepted from another process.
OPEN, REFRESH, NOTIFY, DONE = range(0x8001, 0x8005)  # WM_APP + 1 … 4
AGENTS = (None, 'codex', 'hermes', 'opencode', 'zcode', 'claude', 'deepseek',
          'gemini', 'qwen', 'pi', 'goose', 'continue', 'cline', 'roo', 'sdk')
WM_CLOSE, WM_ENDSESSION, WM_TIMER = 0x10, 0x16, 0x113
HWND, UINT, WPARAM, LPARAM = W.HWND, W.UINT, W.WPARAM, W.LPARAM
WNDPROC = C.WINFUNCTYPE(LPARAM, HWND, UINT, WPARAM, LPARAM)


class WindowClass(C.Structure):
    _fields_ = [('style', UINT), ('procedure', WNDPROC), ('class_extra', W.INT),
                ('window_extra', W.INT), ('module', W.HINSTANCE), ('icon', W.HICON),
                ('cursor', W.HANDLE), ('background', W.HBRUSH), ('menu', W.LPCWSTR),
                ('name', W.LPCWSTR)]


class NotifyIconData(C.Structure):
    _fields_ = [('size', W.DWORD), ('hwnd', HWND), ('id', UINT), ('flags', UINT),
                ('callback', UINT), ('icon', W.HICON), ('tip', W.WCHAR * 128),
                ('state', W.DWORD), ('mask', W.DWORD), ('info', W.WCHAR * 256),
                ('version', UINT), ('title', W.WCHAR * 64), ('info_flags', W.DWORD),
                ('guid', W.BYTE * 16), ('balloon_icon', W.HICON)]


def _bind(dll, name, result, *params):
    # ctypes defaults to int, which truncates handles and callback results on x64.
    function = getattr(dll, name)
    function.restype, function.argtypes = result, params
    return function


kernel = C.WinDLL('kernel32', use_last_error=True)
user = C.WinDLL('user32', use_last_error=True)
_bind(kernel, 'GetModuleHandleW', W.HMODULE, W.LPCWSTR)
_bind(kernel, 'CreateMutexW', W.HANDLE, W.LPVOID, W.BOOL, W.LPCWSTR)
_bind(kernel, 'WaitForSingleObject', W.DWORD, W.HANDLE, W.DWORD)
_bind(kernel, 'ReleaseMutex', W.BOOL, W.HANDLE)
_bind(kernel, 'CloseHandle', W.BOOL, W.HANDLE)
_bind(user, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass))
_bind(user, 'UnregisterClassW', W.BOOL, W.LPCWSTR, W.HINSTANCE)
_bind(user, 'CreateWindowExW', HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
      W.INT, W.INT, W.INT, W.INT, HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
_bind(user, 'DestroyWindow', W.BOOL, HWND)
_bind(user, 'DefWindowProcW', LPARAM, HWND, UINT, WPARAM, LPARAM)
_bind(user, 'FindWindowW', HWND, W.LPCWSTR, W.LPCWSTR)
_bind(user, 'GetWindowThreadProcessId', W.DWORD, HWND, W.LPDWORD)
_bind(user, 'AllowSetForegroundWindow', W.BOOL, W.DWORD)
_bind(user, 'PostMessageW', W.BOOL, HWND, UINT, WPARAM, LPARAM)
_bind(user, 'PostQuitMessage', None, W.INT)
_bind(user, 'GetMessageW', W.BOOL, W.LPMSG, HWND, UINT, UINT)
_bind(user, 'TranslateMessage', W.BOOL, W.LPMSG)
_bind(user, 'DispatchMessageW', LPARAM, W.LPMSG)
_bind(user, 'SetTimer', WPARAM, HWND, WPARAM, UINT, W.LPVOID)
_bind(user, 'KillTimer', W.BOOL, HWND, WPARAM)
_bind(user, 'RegisterWindowMessageW', UINT, W.LPCWSTR)
_bind(user, 'LoadImageW', W.HANDLE, W.HINSTANCE, W.LPCWSTR, UINT, W.INT, W.INT, UINT)
_bind(user, 'LoadIconW', W.HICON, W.HINSTANCE, W.LPVOID)
_bind(user, 'DestroyIcon', W.BOOL, W.HICON)
_bind(user, 'GetSystemMetrics', W.INT, W.INT)
_bind(user, 'CreatePopupMenu', W.HMENU)
_bind(user, 'AppendMenuW', W.BOOL, W.HMENU, UINT, WPARAM, W.LPCWSTR)
_bind(user, 'DestroyMenu', W.BOOL, W.HMENU)
_bind(user, 'SetForegroundWindow', W.BOOL, HWND)
_bind(user, 'GetCursorPos', W.BOOL, W.LPPOINT)
_bind(user, 'TrackPopupMenuEx', W.BOOL, W.HMENU, UINT, W.INT, W.INT, HWND, W.LPVOID)


def _name(role, db_path):
    path = os.path.normcase(os.path.abspath(db_path or cache_path()))
    key = hashlib.blake2b(os.fsencode(path), digest_size=12).hexdigest()
    return f'TokenLens.{role}.{key}'


def find_window(role, db_path=None):
    return user.FindWindowW(_name(role, db_path), None)


def tray_running(db_path=None):
    return bool(find_window('tray', db_path))


def _refresh(role, db_path):
    hwnd = find_window(role, db_path)
    return bool(hwnd and user.PostMessageW(hwnd, REFRESH, 0, 0))


def refresh_tray(db_path=None):
    return _refresh('tray', db_path)


def refresh_dashboard(db_path=None):
    return _refresh('dashboard', db_path)


def activate_dashboard(days=None, agent=None, db_path=None):
    hwnd = find_window('dashboard', db_path)
    if not hwnd:
        return False
    pid = W.DWORD()
    if user.GetWindowThreadProcessId(hwnd, C.byref(pid)):
        user.AllowSetForegroundWindow(pid.value)
    return bool(user.PostMessageW(hwnd, OPEN, days or 0, AGENTS.index(agent)))


@contextmanager
def _starting(name):
    # Serialize only the find/create pair. A second launch can immediately
    # forward its request, even while GTK is starting in the first process.
    mutex = kernel.CreateMutexW(None, False, 'Local\\' + name)
    if not mutex:
        raise C.WinError(C.get_last_error())
    try:
        if kernel.WaitForSingleObject(mutex, 5000) not in (0, 0x80):  # owner or abandoned
            raise RuntimeError('Timed out waiting for TokenLens to start')
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


@contextmanager
def instance(role, callback, db_path=None):
    """Keep the window class and its Python callback alive for the whole loop."""
    @WNDPROC
    def procedure(hwnd, message, wp, lp):
        result = callback(message, wp, lp)
        return user.DefWindowProcW(hwnd, message, wp, lp) if result is None else result

    name = _name(role, db_path)
    cls = WindowClass(procedure=procedure, module=kernel.GetModuleHandleW(None), name=name)
    hwnd = None
    with _starting(name):
        if not user.FindWindowW(name, None):
            if not user.RegisterClassW(C.byref(cls)):
                raise C.WinError(C.get_last_error())
            # An invisible top-level window also receives TaskbarCreated after
            # Explorer restarts. HWND_MESSAGE windows miss that broadcast.
            hwnd = user.CreateWindowExW(0, name, None, 0, 0, 0, 0, 0,
                                        None, None, cls.module, None)
            if not hwnd:
                error = C.WinError(C.get_last_error())
                user.UnregisterClassW(name, cls.module)
                raise error
    try:
        yield hwnd
    finally:
        if hwnd:
            user.DestroyWindow(hwnd)
            user.UnregisterClassW(name, cls.module)


@contextmanager
def dashboard_instance(on_open, on_refresh, *, db_path=None, days=None, agent=None):
    """GTK's main loop dispatches these Win32 messages on the UI thread."""
    def handle(message, wp, lp):
        if message == OPEN:
            if wp in (0, 1, 7, 30) and 0 <= lp < len(AGENTS):
                on_open(wp or None, AGENTS[lp])
            return 0
        if message == REFRESH:
            on_refresh()
            return 0
        if message == WM_CLOSE:
            return 0  # The visible GTK window owns the app lifetime.

    with instance('dashboard', handle, db_path) as hwnd:
        if not hwnd:
            activate_dashboard(days, agent, db_path)
        yield bool(hwnd)


def message_loop():
    msg = W.MSG()
    while True:
        result = user.GetMessageW(C.byref(msg), None, 0, 0)
        if result == -1:
            raise C.WinError(C.get_last_error())
        if result == 0:
            return msg.wParam
        user.TranslateMessage(C.byref(msg))
        user.DispatchMessageW(C.byref(msg))


class Icon:
    """Own the shell icon, popup menu and the Win32 resources they use."""
    def __init__(self, hwnd, path):
        shell = C.WinDLL('shell32', use_last_error=True)
        self.notify = _bind(shell, 'Shell_NotifyIconW', W.BOOL, W.DWORD, C.POINTER(NotifyIconData))
        self.taskbar_created = user.RegisterWindowMessageW('TaskbarCreated')
        size = user.GetSystemMetrics(49)  # SM_CXSMICON
        self.owned = user.LoadImageW(None, str(path), 1, size, size, 0x10)  # LR_LOADFROMFILE
        icon = self.owned or user.LoadIconW(None, 32512)  # shared IDI_APPLICATION for source installs
        self.data = NotifyIconData(size=C.sizeof(NotifyIconData), hwnd=hwnd, id=1, icon=icon,
                                   flags=1 | 2 | 4 | 0x80, callback=NOTIFY, version=4)
        self.added = self.version4 = False

    def update(self, tip, *, restart=False):
        self.data.tip = tip[:127]
        ref = C.byref(self.data)
        if self.added and not restart and self.notify(1, ref):  # NIM_MODIFY
            return
        # Explorer can be unavailable during sign-in. Retry on the next update.
        self.added = bool(self.notify(0, ref))  # NIM_ADD
        if not self.added and restart:
            self.added = bool(self.notify(1, ref))  # an existing icon can survive a DPI change
        self.version4 = self.added and bool(self.notify(4, ref))  # NIM_SETVERSION

    def close(self):
        if self.added:
            self.notify(2, C.byref(self.data))  # NIM_DELETE
        if self.owned:
            user.DestroyIcon(self.owned)

    def popup(self, items, position):
        point = W.POINT(C.c_short(position).value, C.c_short(position >> 16).value)
        if not self.version4 or (point.x == -1 and point.y == -1):
            user.GetCursorPos(C.byref(point))
        menu = user.CreatePopupMenu()
        if not menu:
            return None
        try:
            for index, (label, action) in enumerate(items, 1):
                flags = 0x800 if label is None else (1 if action is None else 0)
                if not user.AppendMenuW(menu, flags, index, label):
                    return None
            user.SetForegroundWindow(self.data.hwnd)
            # TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON
            selected = user.TrackPopupMenuEx(menu, 0x182, point.x, point.y, self.data.hwnd, None)
            user.PostMessageW(self.data.hwnd, 0, 0, 0)  # let the next menu dismiss on outside clicks
            if 1 <= selected <= len(items):
                return items[selected - 1][1]
            self.notify(3, C.byref(self.data))  # NIM_SETFOCUS after Escape
        finally:
            user.DestroyMenu(menu)
