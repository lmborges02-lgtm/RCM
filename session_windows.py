"""Notificações de janela do Windows, com consulta periódica de reserva."""
import ctypes as C
from ctypes import wintypes as W
import queue
import threading


class WindowEvents:
    def __init__(self):
        self.events = queue.Queue(maxsize=256)
        self.thread_id = 0
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        user = C.WinDLL('user32', use_last_error=True)
        kernel = C.WinDLL('kernel32')
        callback_type = C.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND,
                                      W.LONG, W.LONG, W.DWORD, W.DWORD)
        user.SetWinEventHook.argtypes = [W.DWORD, W.DWORD, W.HMODULE, callback_type,
                                         W.DWORD, W.DWORD, W.DWORD]
        user.SetWinEventHook.restype = W.HANDLE
        user.UnhookWinEvent.argtypes = [W.HANDLE]
        user.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        user.GetMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
        def notify(hook, event, hwnd, object_id, child_id, thread, stamp):
            if not hwnd or object_id != 0 or child_id != 0: return
            pid = W.DWORD()
            user.GetWindowThreadProcessId(hwnd, C.byref(pid))
            try: self.events.put_nowait((pid.value, hwnd, event))
            except queue.Full: pass
        callback = callback_type(notify)
        msg = W.MSG()
        user.PeekMessageW(C.byref(msg), None, 0, 0, 0)
        self.thread_id = kernel.GetCurrentThreadId()
        # OUTOFCONTEXT e SKIPOWNPROCESS não injetam código nos clients.
        hook = user.SetWinEventHook(0x8000, 0x8003, None, callback, 0, 0, 0x0002)
        if not hook: return
        try:
            while not self.stopping.is_set() and user.GetMessageW(C.byref(msg), None, 0, 0) > 0:
                user.TranslateMessage(C.byref(msg))
                user.DispatchMessageW(C.byref(msg))
        finally:
            user.UnhookWinEvent(hook)

    def close(self):
        self.stopping.set()
        if self.thread_id:
            user = C.WinDLL('user32')
            user.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
            user.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)
