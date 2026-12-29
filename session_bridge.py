"""Canal local autenticado para o status de consoles externos."""
import ctypes as C
from ctypes import wintypes as W
import json
import secrets
import socket
import socketserver
import threading
import time


class StatusBridge:
    def __init__(self, events):
        self.events = events
        self.tokens = {}
        self.lock = threading.Lock()
        bridge = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(8)
                try:
                    line = self.rfile.readline(4097)
                    if len(line) > 4096: return
                    hello = json.loads(line)
                    token, pid = hello.get('token'), hello.get('pid')
                    with bridge.lock: entry = bridge.tokens.get(token)
                    if not entry or not entry['ready'].wait(6): return
                    if pid != entry['pid']: return
                    self.wfile.write(b'OK\n'); self.wfile.flush()
                    self.request.settimeout(None)
                    while True:
                        line = self.rfile.readline(32769)
                        if not line or len(line) > 32768: break
                        report = json.loads(line)
                        bridge.events.put((entry['ident'], pid, report, time.monotonic()))
                except (OSError, ValueError, TypeError, AttributeError): pass
                finally:
                    if 'entry' in locals() and entry and entry.get('pid') == locals().get('pid'):
                        bridge.events.put((entry['ident'], pid, None, time.monotonic()))

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

        self.server = Server(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reserve(self, ident):
        token = secrets.token_hex(32)
        with self.lock: self.tokens[token] = dict(ident=ident, pid=None, ready=threading.Event())
        return token

    def authorize(self, token, pid):
        with self.lock:
            entry = self.tokens[token]
            entry['pid'] = pid
            entry['ready'].set()

    def revoke(self, token):
        with self.lock:
            entry = self.tokens.pop(token, None)
            if entry: entry['ready'].set()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class WindowsJob:
    """Encerra o relay e seus descendentes ao fechar o handle do job."""
    def __init__(self, proc):
        self.kernel = k = C.WinDLL('kernel32', use_last_error=True)
        class Basic(C.Structure):
            _fields_ = [('process_time', C.c_longlong), ('job_time', C.c_longlong),
                        ('flags', W.DWORD), ('min_working', C.c_size_t), ('max_working', C.c_size_t),
                        ('active_limit', W.DWORD), ('affinity', C.c_size_t),
                        ('priority', W.DWORD), ('scheduling', W.DWORD)]
        class IO(C.Structure):
            _fields_ = [(x, C.c_ulonglong) for x in ('read_ops', 'write_ops', 'other_ops',
                                                     'read_bytes', 'write_bytes', 'other_bytes')]
        class Extended(C.Structure):
            _fields_ = [('basic', Basic), ('io', IO), ('process_memory', C.c_size_t),
                        ('job_memory', C.c_size_t), ('peak_process', C.c_size_t), ('peak_job', C.c_size_t)]
        k.CreateJobObjectW.argtypes = [C.c_void_p, W.LPCWSTR]; k.CreateJobObjectW.restype = W.HANDLE
        k.SetInformationJobObject.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD]
        k.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
        k.CloseHandle.argtypes = [W.HANDLE]
        self.info_type = Extended
        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle: raise OSError(C.get_last_error(), 'Não foi possível criar o grupo do console.')
        info = Extended(); info.basic.flags = 0x2000
        if (not k.SetInformationJobObject(self.handle, 9, C.byref(info), C.sizeof(info))
                or not k.AssignProcessToJobObject(self.handle, W.HANDLE(int(proc._handle)))):
            error = C.get_last_error()
            self.close()
            raise OSError(error, 'Não foi possível vincular os processos do console.')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def set_kill_on_close(self, enabled):
        if not self.handle: return
        info = self.info_type()
        info.basic.flags = 0x2000 if enabled else 0
        if not self.kernel.SetInformationJobObject(self.handle, 9, C.byref(info), C.sizeof(info)):
            raise OSError(C.get_last_error(), 'Não foi possível preservar o console externo.')
