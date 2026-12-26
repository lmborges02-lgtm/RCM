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
    offline: float = 45
    stale: float = 20
    idle: float = 300
    after_client: float = 90
    cooldown: float = 60
    max_actions: int = 3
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
    recover_idle: bool = True

    def receive(self, report, now):
        if self.report and report['sequence'] <= self.report['sequence']:
            return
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
        if report['state'] == 'offline' and report['phase'] == 'ready':
            if self.offline_at is None: self.offline_at = now
        else:
            self.offline_at = None

    def closed(self):
        self.console_closed = True

    def pause(self, now):
        self.paused = not self.paused
        if not self.paused:
            self.started = now
            self.activity_at = now if self.report else None
            self.offline_at = self.incident = self.client_action_at = None
            self.locked = self.pending = False
            self.actions.clear()
            self.next_attempt_at = 0
            self.error_events.clear(); self.last_error_at = None
        self.detail = 'Pausado' if self.paused else 'Aguardando status'
        return self.paused

    def reset_console(self, now):
        self.started = now
        self.last_report = self.report = self.activity_at = self.offline_at = None
        self.incident = self.client_action_at = None
        self.console_closed = self.pending = False
        self.error_events.clear(); self.last_error_at = None
        self.detail = 'Aguardando status após reinício'

    def action_started(self, action, reason, now):
        self.actions.append(now)
        self.next_attempt_at = now + min(600, self.config.cooldown * 2 ** (len(self.actions) - 1))
        self.pending = True
        self.detail = 'Reiniciando client' if action == 'client' else 'Reiniciando console e client'
        if action == 'client':
            self.incident = reason
            self.client_action_at = now
            self.baseline_activity = self.report['activity'] if self.report else 0

    def client_started(self, now):
        self.pending = False
        self.client_action_at = now
        self.detail = 'Aguardando recuperação após reinício do client'

    def failed(self, detail):
        self.pending = False
        self.locked = True
        self.detail = detail

    def decide(self, now):
        if self.paused:
            self.detail = 'Pausado'; return None
        if self.locked or self.pending: return None
        while self.actions and now - self.actions[0] >= self.config.action_window:
            self.actions.popleft()
        if self.console_closed:
            self.detail = 'Console encerrado'
            return self._action('pair', 'console encerrado', now)
        if self.incident and self.client_action_at is not None:
            fresh_online = (self.report and self.report['state'] == 'online'
                            and self.last_report is not None
                            and self.last_report > self.client_action_at
                            and now - self.last_report <= self.config.stale)
            active = self.incident != 'inatividade' or (
                self.report and self.report['activity'] > self.baseline_activity)
            if self.incident == 'erros repetidos no console':
                active = self.last_error_at is not None and now - self.last_error_at >= 30
            if fresh_online and active and self.window_ready is not False:
                self.incident = self.client_action_at = None
                self.started = now
                self.offline_at = None
                self.detail = 'Recuperado · online'
                return None
            if now - self.client_action_at < self.config.after_client:
                self.detail = 'Aguardando recuperação após reinício do client'
                return None
            return self._action('pair', self.incident, now)

        reason = None
        if self.client_exited:
            self.detail = 'Client encerrado'
            reason = 'client encerrado'
        elif self.last_report is None:
            self.detail = 'Aguardando status do console'
            if now - self.started >= self.config.startup: reason = 'console sem status'
        elif now - self.last_report > self.config.stale:
            self.detail = 'Status do console desatualizado'
            if self.report['phase'] == 'ready' or now - self.started >= self.config.startup:
                reason = 'console sem resposta'
        elif self.report['phase'] != 'ready':
            self.detail = 'Console iniciando'
            if now - self.started >= self.config.startup: reason = 'inicialização travada'
        elif len(self.error_events) >= 5 and now - self.error_events[-1] <= 60:
            self.detail = 'Erros repetidos no console'
            reason = 'erros repetidos no console'
        elif self.report['state'] == 'online':
            idle = now - (self.activity_at if self.activity_at is not None else now)
            if self.window_ready is False:
                self.detail = 'Online · aguardando janela do client'
                if now - self.started >= max(30, self.config.startup): reason = 'janela indisponível'
            else:
                self.detail = f'Online · console silencioso há {int(idle)} s' if idle >= 30 else 'Online · conectado'
                if self.recover_idle and idle >= self.config.idle: reason = 'inatividade'
        elif self.report['state'] == 'offline':
            elapsed = now - (self.offline_at if self.offline_at is not None else now)
            self.detail = f'Offline há {int(elapsed)} s'
            if elapsed >= self.config.offline and now - self.started >= self.config.startup:
                reason = 'desconexão'
        else:
            self.detail = 'Estado desconhecido no console'
            if now - self.started >= self.config.startup: reason = 'estado desconhecido persistente'
        if not reason: return None
        if now < self.next_attempt_at or (self.actions and now - self.actions[-1] < self.config.cooldown):
            self.detail = 'Aguardando intervalo entre tentativas'; return None
        return self._action('client', reason, now)

    def _action(self, action, reason, now):
        if len(self.actions) >= self.config.max_actions:
            self.locked = True
            self.detail = 'Limite de reinícios atingido · rearmar monitoramento'
            return None
        return action, reason



def profile_config(profile):
    def seconds(key, default, minimum, maximum):
        try: return max(minimum, min(maximum, int(profile.get(key, default))))
        except (TypeError, ValueError, OverflowError): return default
    return WatchConfig(offline=seconds('monitor_offline_seconds', 45, 15, 600),
                       idle=seconds('monitor_idle_seconds', 300, 60, 3600))
