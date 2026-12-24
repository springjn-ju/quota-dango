"""Windows notification-area icon for the Tk desktop window."""
import ctypes as c
from ctypes import wintypes as w
import logging
import threading

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_TRAY = 0x8001
WM_SHOW_DESKTOP = 0x8002
CLASS_NAME = "CodexQuotaMonitorDesktopTray"
RESULT = c.c_ssize_t
WindowProc = c.WINFUNCTYPE(RESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WindowClass(c.Structure):
    _fields_ = [
        ("style", w.UINT), ("callback", WindowProc), ("class_extra", c.c_int),
        ("window_extra", c.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON),
        ("cursor", w.HANDLE), ("background", w.HBRUSH), ("menu_name", w.LPCWSTR),
        ("class_name", w.LPCWSTR),
    ]


class NotificationIcon(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("window", w.HWND), ("identifier", w.UINT), ("flags", w.UINT),
        ("callback_message", w.UINT), ("icon", w.HICON), ("tooltip", w.WCHAR * 128),
        ("state", w.DWORD), ("state_mask", w.DWORD), ("info", w.WCHAR * 256),
        ("timeout_or_version", w.UINT), ("info_title", w.WCHAR * 64), ("info_flags", w.DWORD),
        ("guid", c.c_byte * 16), ("balloon_icon", w.HICON),
    ]


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


user = c.WinDLL("user32", use_last_error=True)
shell = c.WinDLL("shell32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
post = bind(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
find = bind(user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
notify = bind(shell, "Shell_NotifyIconW", w.BOOL, w.DWORD, c.POINTER(NotificationIcon))


def window_title(directory):
    return f"CodexQuotaMonitor:{directory.resolve()}"


def activate_existing(directory):
    window = find(CLASS_NAME, window_title(directory))
    return bool(window and post(window, WM_SHOW_DESKTOP, 0, 0))


class Tray:
    def __init__(self, directory, events):
        self.directory = directory
        self.events = events
        self.window = None
        self.icon_added = False
        self.closing = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def close(self):
        self.closing = True
        if self.window:
            post(self.window, WM_CLOSE, 0, 0)

    def menu(self, window):
        create = bind(user, "CreatePopupMenu", w.HMENU)
        append = bind(user, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
        cursor = bind(user, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))
        foreground = bind(user, "SetForegroundWindow", w.BOOL, w.HWND)
        track = bind(user, "TrackPopupMenu", w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int,
                     c.c_int, w.HWND, c.c_void_p)
        destroy = bind(user, "DestroyMenu", w.BOOL, w.HMENU)
        menu = create()
        if not menu:
            return
        try:
            append(menu, 0, 1, "打开额度团子")
            append(menu, 0, 2, "退出桌面端")
            point = w.POINT()
            if not cursor(c.byref(point)):
                return
            foreground(window)
            choice = track(menu, 0x0100 | 0x0080 | 0x0002, point.x, point.y, 0, window, None)
            post(window, 0, 0, 0)
            if choice in (1, 2):
                self.events.put("show" if choice == 1 else "exit")
        finally:
            destroy(menu)

    def run(self):
        try:
            self.message_loop()
        except Exception as exc:
            logging.warning("系统托盘不可用（%s）", type(exc).__name__)
            self.events.put("unavailable")

    def message_loop(self):
        instance = bind(kernel, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)(None)
        default = bind(user, "DefWindowProcW", RESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        quit_message = bind(user, "PostQuitMessage", None, c.c_int)
        taskbar_created = bind(user, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)("TaskbarCreated")
        icon = bind(user, "LoadIconW", w.HICON, w.HINSTANCE, c.c_void_p)(None, 32512)
        data = NotificationIcon(size=c.sizeof(NotificationIcon), identifier=1, flags=7,
                                callback_message=WM_TRAY, icon=icon, tooltip="额度团子")

        def add_icon():
            self.icon_added = bool(notify(0, c.byref(data)))
            self.events.put("ready" if self.icon_added else "unavailable")

        @WindowProc
        def dispatch(window, message, first, second):
            if message == WM_DESTROY:
                notify(2, c.byref(data))
                self.icon_added = False
                quit_message(0)
                return 0
            if message == WM_SHOW_DESKTOP:
                self.events.put("show")
                return 0
            if message == WM_TRAY:
                if second == 0x0202:
                    self.events.put("show")
                elif second == 0x0205:
                    self.menu(window)
                return 0
            if taskbar_created and message == taskbar_created:
                add_icon()
                return 0
            return default(window, message, first, second)

        register = bind(user, "RegisterClassW", w.ATOM, c.POINTER(WindowClass))
        unregister = bind(user, "UnregisterClassW", w.BOOL, w.LPCWSTR, w.HINSTANCE)
        shell_window = WindowClass(callback=dispatch, instance=instance, class_name=CLASS_NAME)
        if not register(c.byref(shell_window)):
            raise c.WinError(c.get_last_error())
        try:
            create = bind(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR,
                          w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
                          w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
            self.window = create(0, CLASS_NAME, window_title(self.directory), 0,
                                 0, 0, 0, 0, None, None, instance, None)
            if not self.window:
                raise c.WinError(c.get_last_error())
            data.window = self.window
            if self.closing:
                post(self.window, WM_CLOSE, 0, 0)
            else:
                add_icon()
            message = w.MSG()
            get_message = bind(user, "GetMessageW", c.c_int, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
            translate = bind(user, "TranslateMessage", w.BOOL, c.POINTER(w.MSG))
            dispatch_message = bind(user, "DispatchMessageW", RESULT, c.POINTER(w.MSG))
            while get_message(c.byref(message), None, 0, 0) > 0:
                translate(c.byref(message))
                dispatch_message(c.byref(message))
        finally:
            self.window = None
            unregister(CLASS_NAME, instance)
