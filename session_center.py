"""Central de perfis e sessões locais para Windows."""
import codecs
import base64
import shutil
import sys
import time
from functools import lru_cache
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from session_layout import SessionSelector, ClientViewport
from session_monitor import ConsoleStream, ConsoleWatch, profile_config
import uuid


def load_profiles(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, list) or any(not isinstance(p, dict) or
            not all(isinstance(p.get(k), str) for k in ('id', 'name', 'kind', 'exe', 'args', 'cwd'))
            or p['kind'] not in ('client', 'console') for p in data):
        raise ValueError('Arquivo de perfis inválido. Preserve o arquivo antes de corrigi-lo.')
    if len({p['id'] for p in data}) != len(data):
        raise ValueError('Há identificadores de perfil repetidos.')
    return data


def save_profiles(path, profiles):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def new_profile(kind='console'):
    return dict(id=str(uuid.uuid4()), name='Console CMD' if kind == 'console' else 'Novo client',
                kind=kind, minimize_background=True, window_fraction=1.0, exe=os.environ.get('COMSPEC', 'cmd.exe') if kind == 'console' else '',
                args='/D /Q /K' if kind == 'console' else '', cwd='')


def kore_root(shortcut):
    """Resolve o diretório do GordoKore pelo atalho local."""
    path = Path(shortcut)
    if path.suffix.lower() == '.lnk':
        quoted = str(path).replace("'", "''")
        script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
                  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('" + quoted + "'); "
                  "@{Target=$s.TargetPath; Cwd=$s.WorkingDirectory} | ConvertTo-Json -Compress")
        encoded = base64.b64encode(script.encode('utf-16le')).decode()
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode: raise ValueError('Não foi possível resolver o atalho do GordoKore.')
        data = json.loads(result.stdout.decode('utf-8-sig'))
        target = Path(data['Target'])
        candidates = [target.parent, Path(data['Cwd'])] if data.get('Cwd') else [target.parent]
    else:
        candidates = [path if path.is_dir() else path.parent]
    for folder in candidates:
        if (folder / 'openkore.pl').is_file() and (folder / 'profiles').is_dir():
            return folder.resolve()
    raise ValueError('O atalho precisa apontar para a pasta do GordoKore com openkore.pl e profiles.')


def kore_command(shortcut, profile):
    root = kore_root(shortcut)
    if not profile or profile in ('.', '..') or Path(profile).name != profile or not (root / 'profiles' / profile).is_dir():
        raise ValueError('Selecione um perfil existente do GordoKore.')
    perl = shutil.which('perl.exe') or shutil.which('perl')
    if not perl:
        raise ValueError('Perl não encontrado no PATH do Windows.')
    perl_dir = Path(perl).resolve().parent
    env = os.environ.copy()
    extras = [perl_dir, perl_dir.parent / 'site' / 'bin', perl_dir.parent.parent / 'c' / 'bin']
    env['PATH'] = os.pathsep.join([str(d) for d in extras if d.is_dir()] + [env.get('PATH', '')])
    return [perl, 'openkore.pl', '--profile=' + profile, '--interface=Console'], str(root), env


@lru_cache(maxsize=8)
def supports_pipe_console(perl):
    """O adaptador usa Win32::API e handles de 32 bits."""
    try:
        result = subprocess.run([perl, '-MWin32::API', '-MConfig', '-e',
                                 'exit($Config{ptrsize} == 4 ? 0 : 1)'],
                                capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def prepare_kore_command(command, base):
    argv, cwd, env = command
    library = Path(base) / 'perl-lib'
    module = library / 'Interface' / 'Console' / 'ROMonitor.pm'
    if not module.is_file() or not supports_pipe_console(argv[0]):
        return command
    argv = list(argv)
    argv[-1] = '--interface=Console::ROMonitor'
    env = env.copy()
    env['RO_MONITOR_STATUS'] = '1'
    env['PERL5LIB'] = os.pathsep.join(filter(None, [str(library), env.get('PERL5LIB', '')]))
    return argv, cwd, env


class WindowHost:
    """Hospeda apenas janelas pertencentes ao processo iniciado pela central."""
    def __init__(self):
        self.user = C.WinDLL('user32', use_last_error=True)
        u = self.user
        self.callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        u.EnumWindows.argtypes = [self.callback, W.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.IsWindow.argtypes = [W.HWND]
        u.GetWindow.argtypes = [W.HWND, W.UINT]; u.GetWindow.restype = W.HWND
        u.GetWindowRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
        u.GetParent.argtypes = [W.HWND]; u.GetParent.restype = W.HWND
        u.SetParent.argtypes = [W.HWND, W.HWND]; u.SetParent.restype = W.HWND
        self.get_style = getattr(u, 'GetWindowLongPtrW', u.GetWindowLongW)
        self.set_style = getattr(u, 'SetWindowLongPtrW', u.SetWindowLongW)
        self.get_style.argtypes = [W.HWND, C.c_int]; self.get_style.restype = C.c_ssize_t
        self.set_style.argtypes = [W.HWND, C.c_int, C.c_ssize_t]; self.set_style.restype = C.c_ssize_t
        u.GetForegroundWindow.restype = W.HWND
        u.GetAncestor.argtypes = [W.HWND, W.UINT]; u.GetAncestor.restype = W.HWND
        u.GetFocus.restype = W.HWND
        u.SetFocus.argtypes = [W.HWND]; u.SetFocus.restype = W.HWND
        u.IsChild.argtypes = [W.HWND, W.HWND]
        u.AttachThreadInput.argtypes = [W.DWORD, W.DWORD, W.BOOL]
        u.SetWindowPos.argtypes = [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT]

    def find(self, pid):
        found = []
        u = self.user
        def visit(hwnd, _):
            owner = W.DWORD()
            u.GetWindowThreadProcessId(hwnd, C.byref(owner))
            if owner.value == pid and u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4):
                rect = W.RECT()
                if u.GetWindowRect(hwnd, C.byref(rect)):
                    area = (rect.right - rect.left) * (rect.bottom - rect.top)
                    if area > 0: found.append((area, hwnd))
            return True
        u.EnumWindows(self.callback(visit), 0)
        return max(found)[1] if found else None

    def attach(self, hwnd, parent):
        u = self.user
        style = self.get_style(hwnd, -16)
        old_parent = u.GetParent(hwnd)
        rect = W.RECT()
        u.GetWindowRect(hwnd, C.byref(rect))
        new_style = (style & ~(0x80000000 | 0x00C00000 | 0x00040000)) | 0x40000000
        C.set_last_error(0)
        result = self.set_style(hwnd, -16, new_style)
        if result == 0 and C.get_last_error():
            raise OSError(C.get_last_error(), 'Não foi possível alterar a janela.')
        C.set_last_error(0)
        result = u.SetParent(hwnd, parent)
        if not result and C.get_last_error():
            err = C.get_last_error()
            self.set_style(hwnd, -16, style)
            raise OSError(err, 'O Windows recusou incorporar a janela.')
        u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
        return (hwnd, old_parent, style, rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top)

    def focus(self, hwnd, root):
        u = self.user
        if not u.IsWindow(hwnd): return False
        foreground = u.GetForegroundWindow()
        if not foreground or u.GetAncestor(foreground, 2) != u.GetAncestor(root, 2):
            return False
        target_thread = u.GetWindowThreadProcessId(hwnd, None)
        current_thread = C.WinDLL('kernel32').GetCurrentThreadId()
        if not target_thread: return False
        attached = False
        if target_thread != current_thread:
            attached = bool(u.AttachThreadInput(current_thread, target_thread, True))
            if not attached: return False
        try:
            focused = u.GetFocus()
            if focused == hwnd or (focused and u.IsChild(hwnd, focused)): return True
            C.set_last_error(0)
            previous = u.SetFocus(hwnd)
            return bool(previous or u.GetFocus() == hwnd)
        finally:
            if attached: u.AttachThreadInput(current_thread, target_thread, False)

    def visible(self, hwnd, show):
        # Alterar a visibilidade preserva o HWND, o pai e a geometria.
        flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x4000
        return bool(self.user.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                                           flags | (0x0040 if show else 0x0080)))

    def resize(self, hwnd, width, height, x=0, y=0):
        if self.user.IsWindow(hwnd):
            self.user.SetWindowPos(hwnd, None, x, y, max(1, width), max(1, height), 0x0014 | 0x4000)

    def detach(self, saved):
        hwnd, parent, style, x, y, width, height = saved
        if self.user.IsWindow(hwnd):
            self.user.SetParent(hwnd, parent)
            self.set_style(hwnd, -16, style)
            self.user.SetWindowPos(hwnd, None, x, y, width, height, 0x0014 | 0x0020)


class SessionCenter(ttk.Frame):
    def __init__(self, parent, base, resolve_shortcut, split_args, monitor_items, monitor_update=None):
        super().__init__(parent, padding=16)
        self.path = Path(base) / 'session-profiles.json'
        self.resolve_shortcut = resolve_shortcut
        self.split_args = split_args
        self.monitor_items = monitor_items
        self.sessions = {}
        self.events = queue.Queue()
        self.console_handles = queue.Queue()
        self.status_events = queue.Queue()
        self.monitor_update = monitor_update
        self.events_to_app = queue.Queue()
        self.recoveries = {}
        self.next_recovery_at = 0
        self.recovery_spacing = 15
        self.last_monitor_refresh = 0
        self.host = WindowHost()
        self.closed = False
        self.load_error = None
        try:
            self.profiles = load_profiles(self.path)
        except (ValueError, OSError) as exc:
            self.profiles = []
            self.load_error = str(exc)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        ttk.Label(self, text='Central de sessões', style='Section.TLabel').grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))
        sidebar = ttk.Frame(self, width=245)
        sidebar.grid(row=1, column=0, sticky='ns', padx=(0, 14))
        ttk.Label(sidebar, text='Perfis locais').pack(anchor='w', pady=(0, 6))
        list_area = ttk.Frame(sidebar); list_area.pack(fill='both', expand=True)
        self.listbox = tk.Listbox(list_area, width=32, height=10, exportselection=False,
                                  font=('Segoe UI', 10), activestyle='none')
        self.listbox.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(list_area, orient='vertical', command=self.listbox.yview)
        scroll.pack(side='right', fill='y'); self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.bind('<Double-1>', lambda _: self.launch())
        for label, action in [('Abrir sessão', self.launch), ('Novo perfil', self.edit),
                              ('Editar perfil', lambda: self.edit(True)), ('Excluir perfil', self.delete),
                              ('Importar clients monitorados', self.import_clients)]:
            ttk.Button(sidebar, text=label, command=action).pack(fill='x', pady=(5, 0))
        right = ttk.Frame(self)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1); right.rowconfigure(1, weight=1)
        bar = ttk.Frame(right); bar.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Button(bar, text='Focar client', command=self.focus_selected).pack(side='left')
        ttk.Button(bar, text='Economia', command=self.economy_selected).pack(side='left')
        ttk.Button(bar, text='Ajustar à área', command=self.fit_selected).pack(side='left', padx=6)
        ttk.Button(bar, text='Soltar janela', command=self.detach_selected).pack(side='left', padx=6)
        ttk.Button(bar, text='Encerrar sessão', command=self.stop_selected).pack(side='left', padx=6)
        self.tabs = SessionSelector(right)
        self.tabs.on_select = self.present_sessions
        self.tabs.on_user_select = lambda: self.after_idle(self.focus_selected)
        self.tabs.grid(row=1, column=0, sticky='nsew')
        self.hint = ttk.Label(right, text='Abra um perfil para iniciar uma sessão.', wraplength=550)
        self.hint.grid(row=2, column=0, sticky='w', pady=(8, 0))
        self.refresh()
        if self.load_error:
            self.after(300, lambda: messagebox.showerror('Perfis', self.load_error, parent=self))
        self.tick_after = self.after(150, self.tick)
        self.bind('<Destroy>', self.on_destroy, add='+')

    def on_destroy(self, event):
        if event.widget is self:
            self.closed = True
            if self.tick_after:
                self.after_cancel(self.tick_after)
                self.tick_after = None

    def refresh(self):
        self.listbox.delete(0, 'end')
        for p in self.profiles:
            session = self.sessions.get(p['id'])
            running = session and session['proc'].poll() is None
            mark = '●' if running else '○'
            self.listbox.insert('end', f"{mark} {p['name']} · {'Client' if p['kind'] == 'client' else 'Console'}")

    def selected(self):
        sel = self.listbox.curselection()
        return self.profiles[sel[0]] if sel else None

    def persist(self, profiles):
        if self.load_error:
            messagebox.showerror('Perfis', 'Corrija session-profiles.json antes de salvar.', parent=self)
            return False
        try: save_profiles(self.path, profiles)
        except OSError as exc:
            messagebox.showerror('Perfis', str(exc), parent=self); return False
        self.profiles = profiles
        self.refresh()
        return True

    def edit(self, existing=False):
        p = self.selected() if existing else new_profile()
        if p is None: return
        if existing and p['id'] in self.sessions:
            messagebox.showinfo('Perfil', 'Encerre a sessão antes de editar o perfil.', parent=self); return
        dialog = tk.Toplevel(self)
        dialog.title('Editar perfil' if existing else 'Novo perfil')
        dialog.transient(self.winfo_toplevel()); dialog.grab_set()
        panel = ttk.Frame(dialog, padding=18); panel.pack(fill='both', expand=True)
        panel.columnconfigure(1, weight=1)
        fields = {k: tk.StringVar(value=p[k]) for k in ('name', 'kind', 'exe', 'args', 'cwd')}
        fields['kind'].set('Client' if p['kind'] == 'client' else 'Console')
        for row, (key, label) in enumerate([('name', 'Nome'), ('kind', 'Tipo'), ('exe', 'Executável ou atalho'),
                                            ('args', 'Argumentos'), ('cwd', 'Pasta de trabalho')]):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 10), pady=6)
            if key == 'kind':
                ttk.Combobox(panel, textvariable=fields[key], values=('Client', 'Console'),
                             state='readonly', width=42).grid(row=row, column=1, sticky='ew')
            else:
                ttk.Entry(panel, textvariable=fields[key], width=45).grid(row=row, column=1, sticky='ew')
        def browse_exe():
            path = filedialog.askopenfilename(parent=dialog, filetypes=[('Executáveis e atalhos', '*.exe *.lnk'), ('Todos', '*.*')])
            if path: fields['exe'].set(path)
        def browse_cwd():
            path = filedialog.askdirectory(parent=dialog)
            if path: fields['cwd'].set(path)
        ttk.Button(panel, text='Procurar', command=browse_exe).grid(row=2, column=2, padx=(8, 0))
        ttk.Button(panel, text='Procurar', command=browse_cwd).grid(row=4, column=2, padx=(8, 0))
        ttk.Label(panel, text='Para OpenKore, informe o executável ou perl.exe e o script nos argumentos.\nArgumentos são salvos em texto simples.', wraplength=490).grid(row=5, column=0, columnspan=3, sticky='w', pady=10)
        ttk.Label(panel, text='Clients inativos permanecem incorporados e ficam ocultos.', wraplength=440).grid(row=6, column=0, columnspan=3, sticky='w', pady=6)
        ttk.Label(panel, text='O tamanho da janela é ajustado pelas alças na sessão.', wraplength=440).grid(row=7, column=0, columnspan=3, sticky='w', pady=5)
        kore_shortcut = tk.StringVar(value=p.get('kore_shortcut', ''))
        kore_profile = tk.StringVar(value=p.get('kore_profile', ''))
        ttk.Label(panel, text='Atalho GordoKore').grid(row=8, column=0, sticky='w', pady=5)
        ttk.Entry(panel, textvariable=kore_shortcut, width=45).grid(row=8, column=1, sticky='ew')
        ttk.Label(panel, text='Perfil GordoKore').grid(row=9, column=0, sticky='w', pady=5)
        kore_choices = ttk.Combobox(panel, textvariable=kore_profile, state='readonly', width=42)
        kore_choices.grid(row=9, column=1, sticky='ew')
        def read_kore_profiles():
            try:
                root = kore_root(kore_shortcut.get())
                names = sorted(d.name for d in (root / 'profiles').iterdir()
                               if d.is_dir() and not d.name.startswith(('.', '#')))
                kore_choices.configure(values=names)
                if kore_profile.get() not in names:
                    import re
                    match = re.match(r'^(\d+)[- _]', Path(fields['exe'].get()).stem)
                    matches = [n for n in names if match and n.startswith(match.group(1) + '-')]
                    kore_profile.set(matches[0] if len(matches) == 1 else '')
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                messagebox.showerror('GordoKore', str(exc), parent=dialog)
        def browse_kore():
            path = filedialog.askopenfilename(parent=dialog, title='Atalho do GordoKore',
                                               filetypes=[('Atalhos', '*.lnk'), ('Todos', '*.*')])
            if path:
                kore_shortcut.set(path)
                read_kore_profiles()
        ttk.Button(panel, text='Procurar', command=browse_kore).grid(row=8, column=2, padx=8)
        ttk.Button(panel, text='Carregar', command=read_kore_profiles).grid(row=9, column=2, padx=8)
        if kore_shortcut.get(): read_kore_profiles()
        def save():
            q = {k: v.get().strip() for k, v in fields.items()}
            q['kind'] = 'client' if q['kind'] == 'Client' else 'console'
            q['id'] = p['id']
            q['minimize_background'] = p.get('minimize_background', True)
            q['window_fraction'] = p.get('window_fraction', 1.0)
            try:
                off, inactive = int(offline.get()), int(idle.get())
                if not 15 <= off <= 600 or not 60 <= inactive <= 3600: raise ValueError()
            except ValueError:
                messagebox.showerror('Monitoramento', 'Offline: 15–600 s. Inatividade: 60–3600 s.', parent=dialog); return
            q['monitor_offline_seconds'], q['monitor_idle_seconds'] = off, inactive
            if q['kind'] == 'client' and kore_shortcut.get().strip():
                if not kore_profile.get():
                    messagebox.showerror('GordoKore', 'Selecione o perfil do GordoKore.', parent=dialog); return
                q['kore_shortcut'] = kore_shortcut.get().strip()
                q['kore_profile'] = kore_profile.get()
            if not q['name'] or not q['exe']:
                messagebox.showerror('Perfil', 'Informe nome e executável.', parent=dialog); return
            if q['cwd'] and not Path(q['cwd']).is_dir():
                messagebox.showerror('Perfil', 'Pasta de trabalho não encontrada.', parent=dialog); return
            updated = [q if item['id'] == q['id'] else item for item in self.profiles] if existing else self.profiles + [q]
            if self.persist(updated): dialog.destroy()
        offline = tk.StringVar(value=str(p.get('monitor_offline_seconds', 45)))
        idle = tk.StringVar(value=str(p.get('monitor_idle_seconds', 300)))
        ttk.Label(panel, text='Tolerância offline (s)').grid(row=10, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=15, to=600, textvariable=offline, width=10).grid(row=10, column=1, sticky='w')
        ttk.Label(panel, text='Inatividade no console (s)').grid(row=11, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=60, to=3600, textvariable=idle, width=10).grid(row=11, column=1, sticky='w')
        ttk.Button(panel, text='Salvar', command=save).grid(row=12, column=2, sticky='e')
        dialog.bind('<Escape>', lambda _: dialog.destroy())

    def delete(self):
        p = self.selected()
        if not p: return
        if p['id'] in self.sessions:
            messagebox.showinfo('Perfil', 'Encerre a sessão antes de excluir o perfil.', parent=self); return
        if messagebox.askyesno('Excluir perfil', f"Excluir {p['name']}?", parent=self):
            self.persist([q for q in self.profiles if q['id'] != p['id']])

    def import_clients(self):
        additions = []
        for item in self.monitor_items:
            if any(p['exe'] == item['path'] for p in self.profiles + additions): continue
            p = new_profile('client')
            p.update(name=item['name'], exe=item['path'])
            additions.append(p)
        if additions:
            if self.persist(self.profiles + additions):
                self.hint.configure(text=f'{len(additions)} perfil(is) importado(s).')
        else: self.hint.configure(text='Nenhum client novo para importar.')

    def launch(self):
        p = self.selected()
        if not p: return
        ident = p['id']
        if p['kind'] == 'client' and not p.get('kore_shortcut'):
            messagebox.showinfo('Monitoramento', 'Vincule um perfil do GordoKore em Editar perfil antes de iniciar o client.', parent=self)
            return
        if ident not in self.sessions and p['kind'] == 'client' and p.get('kore_shortcut'):
            try:
                command = prepare_kore_command(kore_command(p['kore_shortcut'], p.get('kore_profile', '')), self.path.parent)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                messagebox.showerror('GordoKore', str(exc), parent=self); return
            if command[0][-1] != '--interface=Console::ROMonitor':
                messagebox.showerror('Monitoramento',
                    'O monitoramento integrado exige Perl de 32 bits com Win32::API. '
                    'A sessão não foi iniciada para evitar funcionar sem monitoramento.', parent=self)
                return
            console_id = ident + ':kore'
            if console_id not in self.sessions:
                console = new_profile('console')
                console.update(id=console_id, name=p['name'] + ' · GordoKore')
                if not self.launch_profile(console, command): return
                self.sessions[console_id]['group'] = ident
            if self.launch_profile(p):
                self.sessions[ident]['group'] = ident
                self.sessions[ident]['console_id'] = console_id
                self.sessions[ident]['watch'] = ConsoleWatch(time.monotonic(), profile_config(p))
            else:
                self.finish(console_id)
            return
        self.launch_profile(p)

    def launch_profile(self, p, command=None):
        ident = p['id']
        if ident in self.sessions:
            self.tabs.select(self.sessions[ident]['page']); return
        native = bool(command and command[0][-1] == '--interface=Console')
        piped = bool(command and not native)
        try:
            exe = p['exe']
            args = p['args']
            shortcut_cwd = ''
            if Path(exe).suffix.lower() == '.lnk':
                target = self.resolve_shortcut(exe)
                exe = target['Target']
                shortcut_cwd = target.get('WorkingDirectory') or ''
                args = (target['Arguments'] + ' ' + args).strip()
            argv = [exe] + self.split_args('dummy.exe ' + args)[1:]
            cwd = p['cwd'] or shortcut_cwd or (str(Path(exe).resolve().parent) if Path(exe).is_file() else None)
            if p['kind'] == 'console':
                env = None
                if command:
                    argv, cwd, env = command
                if native:
                    proc = subprocess.Popen(argv, cwd=cwd, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
                else:
                    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW, bufsize=0)
            else:
                proc = subprocess.Popen(argv, cwd=cwd)
        except (OSError, ValueError) as exc:
            messagebox.showerror('Falha ao abrir', str(exc), parent=self); return
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text=p['name']); self.tabs.select(page)
        s = dict(proc=proc, page=page, kind=p['kind'], native=native, saved=None, detached=False, economy=False)
        s['name'] = p['name']
        s['launch_spec'] = dict(argv=list(argv), cwd=cwd, env=env if p['kind'] == 'console' else None,
                                piped=piped, native=native)
        self.sessions[ident] = s
        if native:
            container = tk.Frame(page, bg='#142E34', width=400, height=250)
            container.pack(fill='both', expand=True); container.pack_propagate(False)
            label = tk.Label(container, text='Aguardando console GordoKore…', bg='#142E34', fg='white')
            label.place(relx=.5, rely=.5, anchor='center')
            s.update(container=container, label=label, native_hwnd=None)
            threading.Thread(target=self.find_console, args=(ident, proc), daemon=True).start()
        elif p['kind'] == 'console':
            page.columnconfigure(0, weight=1); page.rowconfigure(0, weight=1)
            output = tk.Text(page, bg='#132329', fg='#E5F1F2', insertbackground='white',
                             font=('Consolas', 11), wrap='word', state='disabled')
            output.grid(row=0, column=0, sticky='nsew')
            scroll = ttk.Scrollbar(page, command=output.yview)
            scroll.grid(row=0, column=1, sticky='ns'); output.configure(yscrollcommand=scroll.set)
            entry = ttk.Entry(page, font=('Consolas', 11))
            entry.grid(row=1, column=0, sticky='ew', pady=(5, 0))
            s.update(output=output, entry=entry, history=[], cursor=0)
            def send(_=None):
                line = entry.get()
                current = s['proc']
                if current.poll() is not None: return
                try:
                    current.stdin.write((line + '\r\n').encode('utf-8' if piped else self.encoding(), errors='replace')); current.stdin.flush()
                except (OSError, ValueError): return
                entry.delete(0, 'end')
                if line: s['history'].append(line)
                s['cursor'] = len(s['history'])
            def history(direction):
                s['cursor'] = max(0, min(len(s['history']), s['cursor'] + direction))
                entry.delete(0, 'end')
                if s['cursor'] < len(s['history']): entry.insert(0, s['history'][s['cursor']])
                return 'break'
            entry.bind('<Return>', send)
            entry.bind('<Up>', lambda _: history(-1)); entry.bind('<Down>', lambda _: history(1))
            threading.Thread(target=self.read_console, args=(ident, proc, 'utf-8' if piped else None, bool(command and piped)), daemon=True).start()
            entry.focus_set()
        else:
            import re
            def dimension(flag):
                match = re.search(r'(?:^|\s)-' + flag + r'\s+(\d+)(?:\s|$)', args)
                return int(match.group(1)) if match else None
            w, h = dimension('w'), dimension('h')
            ratio = w / h if w and h else None
            def save_size(fraction):
                if self.load_error: return
                p['window_fraction'] = round(fraction, 4)
                try: save_profiles(self.path, self.profiles)
                except OSError as exc: messagebox.showerror('Tamanho da janela', str(exc), parent=self)
                self.hint.configure(text=f'Área da janela ajustada · {round(fraction * 100)}% do espaço disponível.')
            container = ClientViewport(page, fraction=p.get('window_fraction', 1.0),
                                       ratio=ratio or 16/9, on_change=save_size)
            container.pack(fill='both', expand=True)
            s['ratio_known'] = bool(ratio)
            label = tk.Label(container, text='Aguardando a janela do client…', bg='#142E34', fg='white')
            label.place(relx=.5, rely=.5, anchor='center')
            s.update(container=container, label=label)
        self.refresh()
        self.hint.configure(text=f"Sessão iniciada · PID {proc.pid}")
        return True

    def find_console(self, ident, proc):
        # Uma única consulta para instalações que usam o console nativo.
        code = ("import ctypes,sys,time\n"
                "k=ctypes.WinDLL('kernel32')\n"
                "k.GetConsoleWindow.restype=ctypes.c_void_p\n"
                "for _ in range(8):\n"
                " if k.AttachConsole(int(sys.argv[1])): break\n"
                " time.sleep(.25)\n"
                "print(k.GetConsoleWindow() or 0)\n")
        python = Path(sys.executable)
        if python.name.lower() == 'pythonw.exe': python = python.with_name('python.exe')
        hwnd = 0
        try:
            result = subprocess.run([str(python), '-c', code, str(proc.pid)], capture_output=True,
                                    timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
            candidate = int(result.stdout.strip() or b'0')
            if candidate and self.host.user.IsWindowVisible(candidate): hwnd = candidate
        except (OSError, ValueError, subprocess.SubprocessError): pass
        self.console_handles.put((ident, proc.pid, hwnd))

    @staticmethod
    def encoding():
        return 'cp' + str(C.WinDLL('kernel32').GetOEMCP())

    def read_console(self, ident, proc, encoding=None, monitored=False):
        decoder = codecs.getincrementaldecoder(encoding or self.encoding())(errors='replace')
        parser = ConsoleStream() if monitored else None
        try:
            while True:
                data = os.read(proc.stdout.fileno(), 4096)
                if not data: break
                text = decoder.decode(data)
                if parser:
                    text, reports = parser.feed(text)
                    for report in reports:
                        self.status_events.put((ident, proc.pid, report, time.monotonic()))
                if text: self.events.put((ident, proc.pid, text))
            tail = decoder.decode(b'', final=True)
            if parser:
                tail, reports = parser.feed(tail)
                for report in reports:
                    self.status_events.put((ident, proc.pid, report, time.monotonic()))
                tail += parser.finish()
            if tail: self.events.put((ident, proc.pid, tail))
        except (OSError, ValueError): pass
        finally:
            if monitored: self.status_events.put((ident, proc.pid, None, time.monotonic()))
            proc.stdout.close()

    def tick(self):
        if self.closed: return
        try:
            while True:
                ident, pid, data = self.events.get_nowait()
                s = self.sessions.get(ident)
                if not s or s['proc'].pid != pid: continue
                out = s['output']; out.configure(state='normal'); out.insert('end', data)
                s['output_chars'] = s.get('output_chars', 0) + len(data)
                if s['output_chars'] > 250000:
                    out.delete('1.0', 'end-200000c')
                    s['output_chars'] = 200000
                out.see('end'); out.configure(state='disabled')
        except queue.Empty: pass
        try:
            while True:
                ident, pid, hwnd = self.console_handles.get_nowait()
                session = self.sessions.get(ident)
                if session and session['proc'].pid == pid:
                    session['native_hwnd'] = hwnd
                    if not hwnd:
                        session['label'].configure(text='Console aberto em janela externa do Windows.')
        except queue.Empty: pass
        self.run_monitors()
        for s in self.sessions.values():
            if s.get('recovering'): continue
            proc = s['proc']
            if proc.poll() is not None:
                if not s.get('ended'):
                    s['ended'] = True
                    if s.get('native'):
                        s['saved'] = None
                        for child in s['page'].winfo_children(): child.destroy()
                        ttk.Label(s['page'], text='Console GordoKore encerrado.', padding=20).pack(anchor='nw')
                    elif s['kind'] == 'console':
                        out = s['output']; out.configure(state='normal')
                        out.insert('end', f'\n[Processo encerrado: {proc.returncode}]\n')
                        out.configure(state='disabled'); s['entry'].configure(state='disabled')
                        proc.stdin.close()
                    else:
                        s['saved'] = None
                        s['label'].configure(text='Client encerrado. Use Encerrar sessão para fechar a aba.')
                        s['label'].place(relx=.5, rely=.5, anchor='center')
                    self.refresh()
                continue
            if s.get('native'):
                hwnd = s.get('native_hwnd')
                container = s['container']
                if hwnd and container.winfo_ismapped():
                    if not s['saved']:
                        try:
                            s['saved'] = self.host.attach(hwnd, container.winfo_id())
                            s.pop('presented', None)
                            s['label'].place_forget()
                        except OSError:
                            s['native_hwnd'] = None
                            s['label'].configure(text='Console aberto em janela externa do Windows.')
                    if s['saved']:
                        size = (container.winfo_width(), container.winfo_height())
                        if size != s.get('size'):
                            self.host.resize(hwnd, *size); s['size'] = size
                continue
            if s['kind'] != 'client' or s['detached']: continue
            container = s['container']
            if s['saved'] is None:
                hwnd = self.host.find(proc.pid)
                if hwnd:
                    try:
                        s['saved'] = self.host.attach(hwnd, container.winfo_id())
                        s.pop('presented', None)
                        if not s.get('ratio_known'):
                            width, height = s['saved'][5:7]
                            if width > 0 and height > 0: container.ratio = width / height
                            s['ratio_known'] = True
                        container.set_host(self.host, hwnd)
                        s['label'].place_forget()
                        if str(s['page']) == self.tabs.select():
                            self.after_idle(self.focus_selected)
                    except OSError as exc:
                        s['detached'] = True
                        s['label'].configure(text=f'Janela externa mantida. {exc}')
            if s['saved']:
                hwnd = s['saved'][0]
                if self.host.user.IsWindow(hwnd):
                    container.set_host(self.host, hwnd)
                else:
                    container.clear_host()
                    s['saved'] = None; s.pop('size', None)
        self.present_sessions()
        self.tick_after = self.after(200, self.tick)


    def run_monitors(self):
        now = time.monotonic()
        while True:
            try: ident, pid, report, stamp = self.status_events.get_nowait()
            except queue.Empty: break
            console = self.sessions.get(ident)
            if not console or console['proc'].pid != pid: continue
            client = self.sessions.get(console.get('group'))
            watch = client.get('watch') if client else None
            if not watch: continue
            if report is None: watch.closed()
            else: watch.receive(report, stamp)

        # Apenas uma recuperação por vez reduz picos durante a inicialização.
        for ident, job in list(self.recoveries.items()):
            client = self.sessions.get(ident)
            console = self.sessions.get(job['console_id'])
            if not client or not console:
                self.recoveries.pop(ident, None); continue
            watch = client['watch']
            targets = [client, console] if job['action'] == 'pair' else [client]
            if any(s['proc'].poll() is None for s in targets):
                if now < job['deadline']: continue
                for target in targets: target.pop('recovering', None)
                watch.failed('Falha ao encerrar processo · intervenção necessária')
                self.recoveries.pop(ident, None)
                self.log_monitor(client, watch.detail)
                continue
            try:
                if job['action'] == 'pair':
                    old = console['proc']
                    if old.stdin: old.stdin.close()
                    spec = console['launch_spec']
                    proc = subprocess.Popen(spec['argv'], cwd=spec['cwd'], env=spec['env'],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW, bufsize=0)
                    console['proc'] = proc
                    console.pop('ended', None); console.pop('recovering', None)
                    console['entry'].configure(state='normal')
                    console['output'].configure(state='normal')
                    console['output'].insert('end', '\n[Console reiniciado]\n')
                    console['output'].configure(state='disabled')
                    watch.reset_console(now)
                    threading.Thread(target=self.read_console, args=(job['console_id'], proc, 'utf-8', True),
                                     daemon=True).start()
                spec = client['launch_spec']
                client['proc'] = subprocess.Popen(spec['argv'], cwd=spec['cwd'])
                client.pop('ended', None); client.pop('recovering', None)
                client['detached'] = False
                client['label'].configure(text='Aguardando a janela do client…')
                client['label'].place(relx=.5, rely=.5, anchor='center')
                if job['action'] == 'client': watch.client_started(now)
                self.log_monitor(client, 'Processos reabertos' if job['action'] == 'pair' else 'Client reaberto no mesmo contêiner')
            except (OSError, ValueError, RuntimeError) as exc:
                for target in targets: target.pop('recovering', None)
                watch.failed('Falha ao reiniciar · ' + str(exc))
                self.log_monitor(client, watch.detail)
            self.recoveries.pop(ident, None)

        for ident, client in list(self.sessions.items()):
            watch = client.get('watch')
            if not watch: continue
            action = watch.decide(now)
            if not action or self.recoveries or now < self.next_recovery_at: continue
            kind, reason = action
            console_id = client['console_id']
            console = self.sessions.get(console_id)
            if not console:
                watch.failed('Console vinculado indisponível'); continue
            watch.action_started(kind, reason, now)
            targets = [client, console] if kind == 'pair' else [client]
            try:
                if client.get('saved'):
                    self.host.visible(client['saved'][0], False)
                    client['container'].clear_host()
                    client['saved'] = None
                    client.pop('presented', None)
                for target in targets:
                    target['recovering'] = True
                    if target['proc'].poll() is None: target['proc'].terminate()
                self.recoveries[ident] = dict(action=kind, console_id=console_id, deadline=now + 10)
                self.next_recovery_at = now + self.recovery_spacing
                self.log_monitor(client, f'Reinício de {"console e client" if kind == "pair" else "client"} por {reason}')
            except OSError as exc:
                for target in targets: target.pop('recovering', None)
                watch.failed('Falha ao encerrar · ' + str(exc))
                self.log_monitor(client, watch.detail)

        while True:
            try: event = self.events_to_app.get_nowait()
            except queue.Empty: break
            if self.monitor_update: self.monitor_update(None, event)
        if self.monitor_update and now - self.last_monitor_refresh >= 1:
            rows = []
            for ident, s in self.sessions.items():
                watch = s.get('watch')
                if watch:
                    fresh = watch.last_report is not None and now - watch.last_report <= watch.config.stale
                    state = watch.report['state'] if fresh and watch.report['phase'] == 'ready' else 'unknown'
                    rows.append(dict(id=ident, name=s.get('name', ident), detail=watch.detail,
                                     paused=watch.paused, locked=watch.locked, attempts=len(watch.actions),
                                     state=state))
            self.monitor_update(rows)
            self.last_monitor_refresh = now

    def log_monitor(self, session, detail):
        self.events_to_app.put(('log', session.get('name', 'Sessão') + ': ' + detail))

    def toggle_watch(self, ident):
        session = self.sessions.get(ident)
        if not session or not session.get('watch'): return
        watch = session['watch']
        if watch.pending: return
        if watch.locked: watch.paused = True
        watch.pause(time.monotonic())
        self.last_monitor_refresh = 0

    def present_sessions(self):
        selected = self.tabs.select()
        for s in self.sessions.values():
            if not s.get('saved') or s.get('detached'): continue
            hwnd = s['saved'][0]
            if not self.host.user.IsWindow(hwnd): continue
            selected_page = str(s['page']) == selected
            show = selected_page and not s.get('economy', False)
            if s['kind'] == 'client':
                if selected_page and s.get('economy'):
                    s['label'].configure(text='Client oculto. Desative Economia para exibir.')
                    s['label'].place(relx=.5, rely=.5, anchor='center')
                elif not s.get('economy'):
                    s['label'].place_forget()
            if s.get('presented') != show:
                if self.host.visible(hwnd, show):
                    s['presented'] = show

    def current(self):
        tab = self.tabs.select()
        return next(((i, s) for i, s in self.sessions.items() if str(s['page']) == tab), (None, None))

    def focus_selected(self):
        _, session = self.current()
        if not session or session['kind'] != 'client' or not session.get('saved') or session.get('economy'):
            return
        if self.host.focus(session['saved'][0], self.winfo_toplevel().winfo_id()):
            self.hint.configure(text='Teclado direcionado ao client selecionado.')
        else:
            self.hint.configure(text='Clique no client para dar foco ao teclado.')

    def fit_selected(self):
        _, s = self.current()
        if s and s['kind'] == 'client' and not s['detached']:
            s['container'].fit()

    def economy_selected(self):
        _, s = self.current()
        if not s or s['kind'] != 'client' or s['proc'].poll() is not None: return
        if s['detached']:
            self.hint.configure(text='Incorpore a janela antes de ativar o modo econômico.')
            return
        s['economy'] = not s.get('economy', False)
        self.present_sessions()
        self.hint.configure(text='Modo econômico ativado para esta sessão.' if s['economy']
                            else 'Modo econômico desativado para esta sessão.')

    def detach_selected(self):
        _, s = self.current()
        if not s or s['kind'] != 'client': return
        if s['saved']:
            s['container'].clear_host()
            self.host.visible(s['saved'][0], True)
            self.host.detach(s['saved']); s['saved'] = None
            s['detached'] = True
            s['economy'] = False
            s['label'].configure(text='Janela solta na área de trabalho.')
            s['label'].place(relx=.5, rely=.5, anchor='center')
        elif s['detached'] and s['proc'].poll() is None:
            s['detached'] = False; s.pop('size', None)
            s['label'].configure(text='Tentando incorporar a janela…')
        else: self.hint.configure(text='Nenhuma janela incorporada nesta sessão.')

    def stop_selected(self):
        ident, s = self.current()
        if not s: return
        if s['proc'].poll() is None and not messagebox.askyesno('Encerrar sessão',
                'Encerrar esta sessão e seus processos vinculados? Dados não salvos podem ser perdidos.', parent=self): return
        group = s.get('group')
        if group: self.recoveries.pop(group, None)
        targets = [i for i, session in self.sessions.items() if session.get('group') == group] if group else [ident]
        for i in targets: self.finish(i)

    def finish(self, ident):
        s = self.sessions[ident]
        if s['saved']:
            self.host.detach(s['saved']); s['saved'] = None
        proc = s['proc']
        if proc.poll() is None:
            try: proc.terminate()
            except OSError as exc:
                messagebox.showerror('Encerrar sessão', str(exc), parent=self); return False
        if proc.stdin: proc.stdin.close()
        self.tabs.forget(s['page']); s['page'].destroy()
        del self.sessions[ident]; self.refresh()
        return True

    def shutdown(self):
        if any(s['proc'].poll() is None for s in self.sessions.values()):
            if not messagebox.askyesno('Fechar RO Monitor',
                    'Há sessões abertas. Encerrar os processos iniciados pela central e fechar? Dados não salvos podem ser perdidos.', parent=self):
                return False
        for ident in list(self.sessions):
            if not self.finish(ident): return False
        self.recoveries.clear()
        self.closed = True
        return True
