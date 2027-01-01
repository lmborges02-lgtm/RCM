"""Monitoramento baseado exclusivamente nos sinais do console do GordoKore."""
from __future__ import annotations
from dataclasses import dataclass, field
import json
from collections import deque

PREFIX = '\x1eRCM_STATUS '
END = '\x1f'


class ConsoleStream:
    """Separa mensagens de status do texto, inclusive entre leituras parciais."""
    def __init__(self):
        self.pending = ''

    def feed(self, text):
        self.pending += text
        visible, reports = [], []
        while self.pending:
            start = self.pending.find(PREFIX)
            if start < 0:
                keep = next((n for n in range(min(len(PREFIX) - 1, len(self.pending)), 0, -1)
                             if self.pending.endswith(PREFIX[:n])), 0)
                if keep:
                    visible.append(self.pending[:-keep]); self.pending = self.pending[-keep:]
                else:
                    visible.append(self.pending); self.pending = ''
                break
            visible.append(self.pending[:start])
            end = self.pending.find(END, start + len(PREFIX))
            if end < 0:
                self.pending = self.pending[start:]
                if len(self.pending) > 32768:
                    visible.append(self.pending); self.pending = ''
                break
            raw = self.pending[start + len(PREFIX):end]
            self.pending = self.pending[end + 1:]
            if len(raw) > 32768: continue
            try:
                data = json.loads(raw)
                if (data.get('version') == 1 and data.get('state') in ('online', 'offline', 'unknown')
                    and data.get('phase') in ('starting', 'ready')
                    and type(data.get('sequence')) is int and data['sequence'] >= 0
                    and type(data.get('activity')) is int and data['activity'] >= 0):
                    if 'plugins' in data:
                        plugins = data['plugins']
                        data['plugins'] = [p[:80] for p in plugins[:64] if isinstance(p, str)] if isinstance(plugins, list) else []
                    memory = data.get('plugin_memory')
                    if memory is not None:
                        data['plugin_memory'] = ({str(k)[:80]: v for k, v in list(memory.items())[:30]
                                                  if type(v) is int} if isinstance(memory, dict) else None)
                    reports.append(data)
            except (ValueError, TypeError, AttributeError): pass
        return ''.join(visible), reports

    def finish(self):
        rest, self.pending = self.pending, ''
        return rest


@dataclass
class WatchConfig:
    startup: float = 180
    offline: float = 120
    stale: float = 20
    idle: float = 300
    after_client: float = 90
    cooldown: float = 60
    max_actions: int = 1
    action_window: float = 900


@dataclass
class ConsoleWatch:
    started: float
    config: WatchConfig = field(default_factory=WatchConfig)
    last_report: float | None = None
    report: dict | None = None
    activity_at: float | None = None
    offline_at: float | None = None
    incident: str | None = None
    client_action_at: float | None = None
    baseline_activity: int = 0
    actions: deque = field(default_factory=deque)
    paused: bool = False
    locked: bool = False
    console_closed: bool = False
    error_events: deque = field(default_factory=deque)
    last_error_at: float | None = None
    detail: str = 'Aguardando status do console'
    pending: bool = False
    window_ready: bool | None = None
    client_exited: bool = False
    next_attempt_at: float = 0
    recover_idle: bool = False
    auto_recover: bool = False
    ever_online: bool = False

    def receive(self, report, now):
        if self.report and report['sequence'] <= self.report['sequence']:
            return
        if self.last_report is not None and now - self.last_report > self.config.stale:
            self.offline_at = None
        if (not self.report or report['activity'] != self.report['activity']
                or (report['state'] == 'online' and self.report['state'] != 'online')):
            self.activity_at = now
        previous_errors = self.report.get('errors', 0) if self.report else 0
        errors = report.get('errors', 0)
        if type(errors) is int and errors > previous_errors:
            self.error_events.extend([now] * min(5, errors - previous_errors))
            self.last_error_at = now
        while self.error_events and now - self.error_events[0] > 60:
            self.error_events.popleft()
        self.report, self.last_report = report, now
        if report['phase'] == 'ready' and report['state'] == 'online':
            self.ever_online = True
        if report['phase'] == 'ready' and report['state'] == 'offline':
            if self.offline_at is None: self.offline_at = now
        else:
            self.offline_at = None

    def closed(self):
        self.console_closed = True
        self.offline_at = None

    def pause(self, now):
        self.paused = not self.paused
        self.offline_at = None
        self.ever_online = False
        self.started = now
        self.detail = 'Pausado' if self.paused else 'Aguardando novo status online'
        return self.paused

    def rearm(self, now):
        self.started = now
        self.offline_at = self.incident = self.client_action_at = None
        self.ever_online = self.locked = self.pending = self.paused = False
        self.actions.clear()
        self.error_events.clear()
        self.detail = 'Rearmado manualmente · aguardando conexão'
        # Um canal encerrado precisa de uma nova sessão.
        return not self.console_closed

    def reset_console(self, now):
        self.started = now
        self.last_report = self.report = self.activity_at = self.offline_at = None
        self.incident = self.client_action_at = None
        self.console_closed = self.pending = self.ever_online = False
        self.error_events.clear(); self.last_error_at = None
        self.detail = 'Aguardando status após reinício'

    def can_restart_client(self, now):
        return bool(self.auto_recover and not self.paused and not self.locked
                    and not self.pending and not self.actions and not self.console_closed
                    and self.ever_online and self.report and self.report['phase'] == 'ready'
                    and self.report['state'] == 'offline' and self.last_report is not None
                    and now - self.last_report <= self.config.stale
                    and self.offline_at is not None
                    and now - self.offline_at >= max(120, self.config.offline)
                    and now - self.started >= self.config.startup)

    def action_started(self, action, reason, now):
        if action != 'client' or not self.can_restart_client(now):
            raise ValueError('Recuperação automática não autorizada ou sem confirmação.')
        self.actions.append(now)
        self.pending = True
        self.incident = reason
        self.client_action_at = now
        self.baseline_activity = self.report['activity'] if self.report else 0
        self.detail = 'Reiniciando client uma vez após desconexão confirmada'

    def client_started(self, now):
        self.pending = False
        self.client_action_at = now
        self.detail = 'Aguardando conexão após reinício do client'

    def failed(self, detail):
        self.pending = False
        self.locked = True
        self.detail = detail

    def decide(self, now):
        if self.paused:
            self.detail = 'Pausado'; return None
        if self.locked: return None
        if self.pending: return None
        if self.console_closed:
            self.failed('Console encerrado · client preservado; abra o console manualmente')
            return None
        fresh = (self.report is not None and self.last_report is not None
                 and now - self.last_report <= self.config.stale)
        if self.incident and self.client_action_at is not None:
            if fresh and self.report['phase'] == 'ready' and self.report['state'] == 'online':
                self.incident = self.client_action_at = None
                self.detail = 'Recuperado · online'
                return None
            if now - self.client_action_at >= self.config.after_client:
                self.failed('Recuperação não confirmada · intervenção manual necessária')
            else:
                self.detail = 'Aguardando conexão após reinício do client'
            return None
        if self.client_exited:
            self.detail = 'Client encerrado · verifique a sessão'
        elif not fresh:
            self.detail = 'Status do console indisponível · processos preservados'
        elif self.report['phase'] != 'ready':
            self.detail = 'Console iniciando'
        elif self.report['state'] == 'online':
            idle = now - (self.activity_at if self.activity_at is not None else now)
            if self.window_ready is False:
                self.detail = 'Online · aguardando janela do client'
            elif len(self.error_events) >= 5 and now - self.error_events[-1] <= 60:
                self.detail = 'Online · erros no console; processos preservados'
            else:
                self.detail = f'Online · console silencioso há {int(idle)} s' if idle >= self.config.idle else 'Online · conectado'
        elif self.report['state'] == 'offline':
            elapsed = now - (self.offline_at if self.offline_at is not None else now)
            self.detail = f'Offline há {int(elapsed)} s'
            if self.can_restart_client(now):
                return 'client', 'desconexão confirmada'
            if self.auto_recover and self.actions and elapsed >= max(120, self.config.offline):
                self.failed('Limite de recuperação atingido · rearmar manualmente')
        else:
            self.detail = 'Estado desconhecido no console · processos preservados'
        return None

def profile_config(profile):
    def seconds(key, default, minimum, maximum):
        try: return max(minimum, min(maximum, int(profile.get(key, default))))
        except (TypeError, ValueError, OverflowError): return default
    return WatchConfig(offline=seconds('monitor_offline_seconds', 120, 120, 600),
                       idle=seconds('monitor_idle_seconds', 300, 60, 3600))
