"""Minimização única de janelas após a conexão da sessão."""


class StartupMinimizer:
    def __init__(self, enabled=True, delay=2.5, timeout=15):
        self.enabled = enabled
        self.delay = delay
        self.timeout = timeout
        self.ready_key = None
        self.ready_since = None
        self.finished = {}

    def update(self, now, ready, client_pid, client_hwnd, console_pid, console_hwnd, minimize):
        if not self.enabled: return []
        if not ready or not client_pid or not client_hwnd or not console_pid:
            self.ready_key = self.ready_since = None
            return []
        key = (client_pid, client_hwnd, console_pid)
        if key != self.ready_key:
            self.ready_key, self.ready_since = key, now
        elapsed = now - self.ready_since
        if elapsed < self.delay: return []
        events = []
        for role, pid, hwnd in [('client', client_pid, client_hwnd),
                                ('console', console_pid, console_hwnd)]:
            if self.finished.get(role) == pid: continue
            if hwnd and minimize(hwnd):
                self.finished[role] = pid
                events.append((role, 'minimized'))
            elif elapsed >= self.timeout:
                self.finished[role] = pid
                events.append((role, 'unavailable'))
        return events
