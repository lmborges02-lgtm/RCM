"""Relay executado em uma janela de console própria pelo RO Monitor."""
import codecs
import ctypes
import json
import os
import socket
import subprocess
import sys
import threading

from session_monitor import ConsoleStream


def main():
    port = int(os.environ.pop('RCM_BRIDGE_PORT'))
    token = os.environ.pop('RCM_BRIDGE_TOKEN')
    argv = json.loads(os.environ.pop('RCM_CONSOLE_ARGV'))
    title = os.environ.pop('RCM_CONSOLE_TITLE', 'GordoKore')
    if os.name == 'nt':
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    with socket.create_connection(('127.0.0.1', port), timeout=8) as connection:
        stream = connection.makefile('rwb', buffering=0)
        connected = True
        def send(value):
            nonlocal connected
            if not connected: return
            try: stream.write(json.dumps(value, ensure_ascii=True).encode('ascii') + b'\n')
            except OSError: connected = False
        send(dict(token=token, pid=os.getpid()))
        if stream.readline(32) != b'OK\n': return 1
        connection.settimeout(None)
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, bufsize=0,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        hwnd = 0
        if os.name == 'nt':
            ctypes.windll.kernel32.GetConsoleWindow.restype = ctypes.c_void_p
            hwnd = ctypes.windll.kernel32.GetConsoleWindow() or 0
        send(dict(_child_pid=proc.pid, _console_hwnd=hwnd))
        def input_loop():
            try:
                for line in sys.stdin:
                    proc.stdin.write(line.rstrip('\r\n').encode('utf-8') + b'\r\n')
                    proc.stdin.flush()
            except (OSError, ValueError): pass
        threading.Thread(target=input_loop, daemon=True).start()
        parser = ConsoleStream()
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        try:
            while True:
                raw = os.read(proc.stdout.fileno(), 4096)
                if not raw: break
                visible, reports = parser.feed(decoder.decode(raw))
                if visible:
                    sys.stdout.write(visible); sys.stdout.flush()
                for report in reports: send(report)
            visible, reports = parser.feed(decoder.decode(b'', final=True))
            sys.stdout.write(visible + parser.finish()); sys.stdout.flush()
            for report in reports: send(report)
        finally:
            proc.stdout.close()
        return proc.wait()


if __name__ == '__main__':
    try: sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print('Falha no console GordoKore:', exc, flush=True)
        sys.exit(1)
