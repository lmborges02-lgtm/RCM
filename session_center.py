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
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from session_layout import SessionSelector
from session_monitor import ConsoleStream, ConsoleWatch, profile_config
from session_minimize import StartupMinimizer
from session_bridge import StatusBridge, WindowsJob
from session_metrics import process_sample, gpu_3d_samples
from session_windows import WindowEvents
from collections import deque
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
                kind=kind, minimize_background=True, minimize_after_load=True, window_fraction=1.0, exe=os.environ.get('COMSPEC', 'cmd.exe') if kind == 'console' else '',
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
    env['RO_MONITOR_DIAGNOSTICS'] = '1'
    env['PERL5LIB'] = os.pathsep.join(filter(None, [str(library), env.get('PERL5LIB', '')]))
    return argv, cwd, env


class WindowHost:
    """Localiza e traz à frente janelas independentes, sem alterar seus pais."""
    def __init__(self):
        self.user = u = C.WinDLL('user32', use_last_error=True)
        self.callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        u.EnumWindows.argtypes = [self.callback, W.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        u.IsWindow.argtypes = [W.HWND]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.IsIconic.argtypes = [W.HWND]
        u.GetWindow.argtypes = [W.HWND, W.UINT]; u.GetWindow.restype = W.HWND
        u.GetWindowRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
        u.ShowWindowAsync.argtypes = [W.HWND, C.c_int]
        u.SetForegroundWindow.argtypes = [W.HWND]

    def find(self, pid):
        found = []
        u = self.user
        def visit(hwnd, _):
            owner = W.DWORD()
            u.GetWindowThreadProcessId(hwnd, C.byref(owner))
            if owner.value == pid and u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4):
                rect = W.RECT()
                if u.GetWindowRect(hwnd, C.byref(rect)):
                    found.append((max(0, rect.right-rect.left) * max(0, rect.bottom-rect.top), hwnd))
            return True
        u.EnumWindows(self.callback(visit), 0)
        return max(found)[1] if found else None

    def focus(self, hwnd):
        if not hwnd or not self.user.IsWindow(hwnd): return False
        if self.user.IsIconic(hwnd): self.user.ShowWindowAsync(hwnd, 9)
        return bool(self.user.SetForegroundWindow(hwnd))

    def minimize(self, hwnd):
        if not hwnd or not self.user.IsWindow(hwnd): return False
        return bool(self.user.ShowWindowAsync(hwnd, 9 if self.user.IsIconic(hwnd) else 6))

    def minimize_only(self, hwnd):
        if not hwnd or not self.user.IsWindow(hwnd) or not self.user.IsWindowVisible(hwnd): return False
        if self.user.IsIconic(hwnd): return True
        return bool(self.user.ShowWindowAsync(hwnd, 7))


class SessionCenter(ttk.Frame):
    def __init__(self, parent, base, resolve_shortcut, split_args, monitor_items, monitor_update=None,
                 focus_mode_update=None):
        super().__init__(parent, padding=16)
        self.path = Path(base) / 'session-profiles.json'
        self.resolve_shortcut = resolve_shortcut
        self.split_args = split_args
        self.monitor_items = monitor_items
        self.sessions = {}
        self.marked = set()
        self.batch = []
        self.batch_timer = None
        self.bridge = None
        self.console_handles = queue.Queue()
        self.status_events = queue.Queue()
        self.monitor_update = monitor_update
        self.focus_mode_update = focus_mode_update
        self.events_to_app = queue.Queue()
        self.recoveries = {}
        self.next_recovery_at = 0
        self.recovery_spacing = 30
        self.last_monitor_refresh = 0
        self.metrics_events = queue.Queue()
        self.metrics_next = 0
        self.metrics_busy = False
        self.metrics_previous = {}
        self.metrics = {}
        self.metrics_history = deque(maxlen=3840)
        self.gpu_metrics = False
        self.focus_mode = False
        self.window_events = WindowEvents()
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
        self.title_label = ttk.Label(self, text='Central de sessões', style='Section.TLabel')
        self.title_label.grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))
        self.sidebar = sidebar = ttk.Frame(self, width=270)
        sidebar.grid(row=1, column=0, sticky='nsew', padx=(0, 14))
        ttk.Label(sidebar, text='Sessões e perfis', style='Section.TLabel').pack(anchor='w', pady=(0, 8))
        ttk.Label(sidebar, text='Buscar perfil', style='Muted.TLabel').pack(anchor='w')
        self.search = tk.StringVar()
        self.search_entry = ttk.Entry(sidebar, textvariable=self.search)
        self.search_entry.pack(fill='x', pady=(0, 8))
        self.search_entry.insert(0, '')
        self.search.trace_add('write', lambda *_: self.refresh())
        ttk.Label(sidebar, text='PERFIS LOCAIS', style='Muted.TLabel').pack(anchor='w', pady=(0, 5))
        list_area = ttk.Frame(sidebar); list_area.pack(fill='both', expand=True)
        self.listbox = tk.Listbox(list_area, width=34, height=10, exportselection=False,
                                  bg='#192D32', fg='#E3EEF0', selectbackground='#176A61',
                                  selectforeground='white', highlightthickness=1,
                                  highlightbackground='#345158', relief='flat',
                                  font=('Segoe UI', 10), activestyle='none')
        list_area.columnconfigure(0, weight=1); list_area.rowconfigure(0, weight=1)
        self.listbox.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(list_area, orient='vertical', command=self.listbox.yview)
        scroll.grid(row=0, column=1, sticky='ns'); self.listbox.configure(yscrollcommand=scroll.set)
        horizontal = ttk.Scrollbar(list_area, orient='horizontal', command=self.listbox.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        self.listbox.configure(xscrollcommand=horizontal.set)
        self.listbox.bind('<Button-1>', self.click_profile)
        self.listbox.bind('<Double-1>', lambda e: self.click_profile(e, double=True))
        self.listbox.bind('<space>', self.toggle_selected_mark)
        self.mark_all = tk.BooleanVar(self)
        ttk.Checkbutton(sidebar, text='Marcar todos os visíveis', variable=self.mark_all,
                        command=self.toggle_visible).pack(anchor='w', pady=(4, 0))
        batch_bar = ttk.Frame(sidebar)
        batch_bar.pack(fill='x', pady=(4, 0))
        self.all_button = ttk.Button(batch_bar, text='Iniciar todos', command=self.start_batch)
        self.all_button.pack(side='left', expand=True, fill='x')
        self.marked_button = ttk.Button(batch_bar, command=lambda: self.start_batch(True))
        self.marked_button.pack(side='left', expand=True, fill='x', padx=(4, 0))
        self.listbox.bind('<<ListboxSelect>>', self.select_profile_session)
        ttk.Button(sidebar, text='Abrir sessão', style='Primary.TButton', command=self.launch).pack(fill='x', pady=(8, 4))
        actions = ttk.Frame(sidebar); actions.pack(fill='x')
        ttk.Button(actions, text='+ Perfil', command=self.edit).pack(side='left', fill='x', expand=True)
        ttk.Button(actions, text='Editar', command=lambda: self.edit(True)).pack(side='left', fill='x', expand=True, padx=4)
        more = ttk.Menubutton(actions, text='⋯', width=3)
        menu = tk.Menu(more, tearoff=False)
        menu.add_command(label='Excluir perfil', command=self.delete)
        menu.add_command(label='Importar clients monitorados', command=self.import_clients)
        more.configure(menu=menu); more.pack(side='left')
        right = ttk.Frame(self)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1); right.rowconfigure(1, weight=1)
        bar = ttk.Frame(right); bar.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Button(bar, text='Trazer client', style='Primary.TButton', command=self.focus_selected).pack(side='left')
        ttk.Button(bar, text='Trazer console', command=self.focus_console).pack(side='left', padx=6)
        ttk.Button(bar, text='Minimizar / restaurar', command=self.economy_selected).pack(side='left')
        options = ttk.Menubutton(bar, text='Mais ▾')
        options_menu = tk.Menu(options, tearoff=False)
        options_menu.add_command(label='Tela cheia (F11)', command=self.toggle_focus_mode)
        options_menu.add_command(label='Diagnóstico da sessão', command=self.show_diagnostics)
        options_menu.add_command(label='Pausar / retomar recuperação', command=self.toggle_current_watch)
        options_menu.add_command(label='Encerrar sessão', command=self.stop_selected)
        options_menu.add_separator()
        options_menu.add_command(label='Encerrar todos os processos', command=self.stop_all)
        options.configure(menu=options_menu); options.pack(side='left', padx=6)
        self.resource_label = ttk.Label(bar, text='CPU —  ·  RAM —', style='Muted.TLabel')
        self.resource_label.pack(side='right', padx=4)
        self.state_label = ttk.Label(bar, text='', style='Muted.TLabel')
        self.state_label.pack(side='right', padx=8)
        self.fullscreen_button = ttk.Button(bar, text='Tela cheia', command=self.toggle_focus_mode)
        self.fullscreen_button.pack(side='left', padx=4)
        self.tabs = SessionSelector(right)
        self.tabs.on_select = self.on_session_selected
        self.tabs.on_user_select = None
        self.tabs.grid(row=1, column=0, sticky='nsew')
        self.hint = ttk.Label(right, text='Client e console são abertos em janelas independentes.', wraplength=550)
        self.hint.grid(row=3, column=0, sticky='w', pady=(8, 0))
        self.refresh()
        top = self.winfo_toplevel()
        self.shortcut_bindings = []
        for sequence, callback in [('<Control-f>', self.focus_search), ('<Control-grave>', self.focus_console),
                                   ('<F11>', self.toggle_focus_mode), ('<Escape>', self.exit_focus_mode)]:
            binding = top.bind(sequence, lambda e, cb=callback: self.shortcut(cb), add='+')
            self.shortcut_bindings.append((sequence, binding))
        if self.load_error:
            self.after(300, lambda: messagebox.showerror('Perfis', self.load_error, parent=self))
        self.tick_after = self.after(150, self.tick)
        self.bind('<Destroy>', self.on_destroy, add='+')

    def on_destroy(self, event):
        if event.widget is self:
            self.closed = True
            self.window_events.close()
            if self.bridge: self.bridge.close()
            for sequence, binding in self.shortcut_bindings:
                self.winfo_toplevel().unbind(sequence, binding)
            if self.tick_after:
                self.after_cancel(self.tick_after)
                self.tick_after = None

    def refresh(self):
        selected = self.selected()
        selected_id = selected['id'] if selected else None
        query = self.search.get().strip().casefold()
        self.visible_profiles = [p for p in self.profiles if query in p['name'].casefold()]
        self.marked.intersection_update(p['id'] for p in self.profiles)
        self.update_batch_buttons()
        self.listbox.delete(0, 'end')
        for index, p in enumerate(self.visible_profiles):
            session = self.sessions.get(p['id'])
            running = session and session['proc'].poll() is None
            mark = '●' if running else '○'
            check = '☑' if p['id'] in self.marked else '☐'
            self.listbox.insert('end', f"{check}  {mark} {p['name']}")
            if running: self.listbox.itemconfigure(index, foreground='#70D5B9')
            if p['id'] == selected_id: self.listbox.selection_set(index)

    def selected(self):
        sel = self.listbox.curselection()
        profiles = getattr(self, 'visible_profiles', self.profiles)
        return profiles[sel[0]] if sel and sel[0] < len(profiles) else None

    def select_profile_session(self, _=None):
        profile = self.selected()
        session = self.sessions.get(profile['id']) if profile else None
        if session:
            self.tabs.select(session['page'])

    def on_session_selected(self):
        self.present_sessions()
        ident, session = self.current()
        if session and session.get('group'): ident = session['group']
        index = next((i for i, p in enumerate(self.visible_profiles) if p['id'] == ident), None)
        if index is not None:
            self.listbox.selection_clear(0, 'end')
            self.listbox.selection_set(index); self.listbox.see(index)

    def shortcut(self, callback):
        if self.winfo_viewable():
            callback()
            return 'break'

    def focus_search(self):
        if not self.focus_mode: self.search_entry.focus_set()

    def toggle_focus_mode(self):
        self.focus_mode = not self.focus_mode
        top = self.winfo_toplevel()
        top.attributes('-fullscreen', self.focus_mode)
        if self.focus_mode:
            self.sidebar.grid_remove(); self.title_label.grid_remove()
            self.configure(padding=4)
        else:
            self.sidebar.grid(); self.title_label.grid()
            self.configure(padding=16)
        self.fullscreen_button.configure(text='Sair da tela cheia' if self.focus_mode else 'Tela cheia')
        if self.focus_mode_update: self.focus_mode_update(self.focus_mode)
        self.present_sessions()
        self.hint.configure(text='F11 ou Esc para sair da tela cheia.' if self.focus_mode else 'Tela cheia desativada.')

    def exit_focus_mode(self):
        if self.focus_mode: self.toggle_focus_mode()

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
        ttk.Label(panel, text='Client e console são abertos em janelas independentes.', wraplength=440).grid(row=6, column=0, columnspan=3, sticky='w', pady=6)
        ttk.Label(panel, text='Use os controles do Windows para ajustar o tamanho das janelas.', wraplength=440).grid(row=7, column=0, columnspan=3, sticky='w', pady=5)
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
                if not 120 <= off <= 600 or not 60 <= inactive <= 3600: raise ValueError()
            except ValueError:
                messagebox.showerror('Monitoramento', 'Offline: 120–600 s. Silêncio: 60–3600 s.', parent=dialog); return
            q['monitor_offline_seconds'], q['monitor_idle_seconds'] = off, inactive
            if auto_recover.get() and not p.get('monitor_auto_recover', False):
                if not messagebox.askyesno('Recuperação automática',
                        'Após uma desconexão confirmada por pelo menos 120 s, o client poderá ser encerrado '
                        'e reaberto uma vez. Habilitar?', parent=dialog, default='no'): return
            q['monitor_auto_recover'] = auto_recover.get()
            q['minimize_after_load'] = minimize_after_load.get()
            q['monitor_profile_plugins'] = profile_plugins.get()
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
        offline = tk.StringVar(value=str(int(profile_config(p).offline)))
        idle = tk.StringVar(value=str(p.get('monitor_idle_seconds', 300)))
        ttk.Label(panel, text='Tolerância offline (s)').grid(row=10, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=120, to=600, textvariable=offline, width=10).grid(row=10, column=1, sticky='w')
        ttk.Label(panel, text='Aviso de silêncio no console (s)').grid(row=11, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=60, to=3600, textvariable=idle, width=10).grid(row=11, column=1, sticky='w')
        auto_recover = tk.BooleanVar(value=p.get('monitor_auto_recover', False))
        profile_plugins = tk.BooleanVar(value=p.get('monitor_profile_plugins', False))
        minimize_after_load = tk.BooleanVar(value=p.get('minimize_after_load', True))
        ttk.Checkbutton(panel, text='Recuperar client após desconexão confirmada (pode encerrá-lo)', variable=auto_recover).grid(
            row=12, column=0, columnspan=3, sticky='w', pady=4)
        ttk.Checkbutton(panel, text='Medir memória ao carregar plugins na próxima abertura',
                        variable=profile_plugins).grid(row=13, column=0, columnspan=3, sticky='w', pady=4)
        minimize_option = ttk.Checkbutton(panel, text='Minimizar client e console após conectar',
                                          variable=minimize_after_load)
        minimize_option.grid(row=14, column=0, columnspan=3, sticky='w', pady=4)
        def update_minimize_option(*_):
            minimize_option.state(['!disabled'] if fields['kind'].get() == 'Client' else ['disabled'])
        fields['kind'].trace_add('write', update_minimize_option)
        update_minimize_option()
        ttk.Button(panel, text='Salvar', command=save).grid(row=15, column=2, sticky='e')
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

    def update_batch_buttons(self):
        visible = {p['id'] for p in self.visible_profiles}
        self.mark_all.set(bool(visible) and visible <= self.marked)
        busy = self.batch_timer is not None
        self.all_button.configure(text='Cancelar fila' if busy else 'Iniciar todos',
                                  state='normal' if busy or self.profiles else 'disabled')
        self.marked_button.configure(text=f'Iniciar marcados ({len(self.marked)})',
                                     state='normal' if self.marked and not busy else 'disabled')

    def toggle_visible(self):
        ids = {p['id'] for p in self.visible_profiles}
        if self.mark_all.get(): self.marked.update(ids)
        else: self.marked.difference_update(ids)
        self.refresh_marks()

    def refresh_marks(self):
        top = self.listbox.yview()[0]
        self.refresh()
        self.listbox.yview_moveto(top)

    def toggle_selected_mark(self, event=None):
        profile = self.selected()
        if profile:
            self.marked.symmetric_difference_update({profile['id']})
            self.refresh_marks()
        return 'break'

    def click_profile(self, event, double=False):
        index = self.listbox.nearest(event.y)
        box = self.listbox.bbox(index) if index >= 0 else None
        if not box or not box[1] <= event.y < box[1] + box[3]: return 'break'
        if event.x < box[0] + box[3]:
            if not double:
                self.marked.symmetric_difference_update({self.visible_profiles[index]['id']})
                self.refresh_marks()
            return 'break'
        if double:
            self.launch()
            return 'break'

    def start_batch(self, marked_only=False):
        if self.batch_timer is not None:
            self.cancel_batch()
            return
        self.batch = [p['id'] for p in self.profiles
                      if not marked_only or p['id'] in self.marked]
        self.batch_timer = self.after_idle(self.launch_next)
        self.update_batch_buttons()

    def cancel_batch(self):
        if self.batch_timer is not None:
            self.after_cancel(self.batch_timer)
        self.batch_timer = None
        self.batch.clear()
        self.update_batch_buttons()

    def client_delay_ms(self):
        if self.recoveries:
            return 500
        remaining = self.next_recovery_at - time.monotonic()
        return max(0, int(remaining * 1000) + 1)

    def client_started_at(self):
        self.next_recovery_at = time.monotonic() + self.recovery_spacing

    def launch_next(self):
        if self.closed: return
        delay = self.client_delay_ms()
        if delay:
            self.batch_timer = self.after(delay, self.launch_next)
            return
        try:
            while self.batch:
                ident = self.batch.pop(0)
                if ident in self.sessions or ident + ':kore' in self.sessions: continue
                profile = next((p for p in self.profiles if p['id'] == ident), None)
                if profile:
                    self.launch(profile)
                    break
        finally:
            self.batch_timer = self.after(self.recovery_spacing * 1000, self.launch_next) if self.batch and not self.closed else None
            if not self.closed: self.update_batch_buttons()

    def launch(self, p=None):
        if p is None: p = self.selected()
        if not p: return
        ident = p['id']
        if p['kind'] == 'client' and not p.get('kore_shortcut'):
            messagebox.showinfo('Monitoramento', 'Vincule um perfil do GordoKore em Editar perfil antes de iniciar o client.', parent=self)
            return
        if ident not in self.sessions and p['kind'] == 'client' and p.get('kore_shortcut'):
            delay = self.client_delay_ms()
            if delay:
                if ident not in self.batch:
                    self.batch.append(ident)
                if self.batch_timer is None:
                    self.batch_timer = self.after(delay, self.launch_next)
                self.update_batch_buttons()
                return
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
                self.sessions[ident]['watch'] = ConsoleWatch(
                    time.monotonic(), profile_config(p), auto_recover=p.get('monitor_auto_recover', False) is True)
                self.sessions[ident]['startup_minimizer'] = StartupMinimizer(p.get('minimize_after_load', True))
                self.present_sessions()
            else:
                self.finish(console_id)
            return
        self.launch_profile(p)

    def spawn_console(self, ident, argv, cwd, env, title, _hidden=False):
        if self.bridge is None: self.bridge = StatusBridge(self.status_events)
        token = self.bridge.reserve(ident)
        child_env = (env or os.environ).copy()
        child_env.update(RCM_BRIDGE_PORT=str(self.bridge.port), RCM_BRIDGE_TOKEN=token,
                         RCM_CONSOLE_ARGV=json.dumps(argv), RCM_CONSOLE_TITLE=title, PYTHONUTF8='1')
        python = Path(sys.executable)
        if python.name.lower() == 'pythonw.exe': python = python.with_name('python.exe')
        relay = Path(__file__).with_name('external_console.py')
        proc = job = None
        try:
            options = dict(creationflags=subprocess.CREATE_NEW_CONSOLE)
            if _hidden:
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = 0
                options['startupinfo'] = startup
            proc = subprocess.Popen([str(python), '-u', str(relay)], cwd=cwd, env=child_env, **options)
            job = WindowsJob(proc)
            self.bridge.authorize(token, proc.pid)
            return proc, job, token
        except (OSError, ValueError):
            self.bridge.revoke(token)
            if job: job.close()
            elif proc and proc.poll() is None: proc.terminate()
            raise

    def close_console_job(self, session):
        job = session.pop('job', None)
        if job: job.close()
        token = session.pop('bridge_token', None)
        if token and self.bridge: self.bridge.revoke(token)
        session.pop('child_pid', None)
        session.pop('hwnd', None)

    def launch_profile(self, p, command=None):
        ident = p['id']
        if ident in self.sessions:
            self.tabs.select(self.sessions[ident]['page']); return True
        proc = job = token = None
        try:
            exe, args = p['exe'], p['args']
            shortcut_cwd = ''
            if Path(exe).suffix.lower() == '.lnk':
                target = self.resolve_shortcut(exe)
                exe, shortcut_cwd = target['Target'], target.get('WorkingDirectory') or ''
                args = (target['Arguments'] + ' ' + args).strip()
            argv = [exe] + self.split_args('dummy.exe ' + args)[1:]
            cwd = p['cwd'] or shortcut_cwd or (str(Path(exe).resolve().parent) if Path(exe).is_file() else None)
            env = None
            if command:
                argv, cwd, env = command
                env = (env or os.environ).copy()
                parent_profile = next((q for q in self.profiles if ident == q['id'] + ':kore'), {})
                if parent_profile.get('monitor_profile_plugins', False):
                    env['RO_MONITOR_PROFILE_PLUGINS'] = '1'
            if p['kind'] == 'console' and command:
                proc, job, token = self.spawn_console(ident, argv, cwd, env, p['name'])
            elif p['kind'] == 'console':
                proc = subprocess.Popen(argv, cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE)
            else:
                proc = subprocess.Popen(argv, cwd=cwd)
                self.client_started_at()
        except (OSError, ValueError) as exc:
            messagebox.showerror('Falha ao abrir', str(exc), parent=self); return False
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text=p['name']); self.tabs.select(page)
        session = dict(proc=proc, page=page, kind=p['kind'], name=p['name'], hwnd=None,
                       job=job, bridge_token=token,
                       launch_spec=dict(argv=list(argv), cwd=cwd, env=env))
        self.sessions[ident] = session
        card = ttk.Frame(page, padding=24); card.pack(fill='both', expand=True)
        ttk.Label(card, text=p['name'], style='Section.TLabel').pack(anchor='w', pady=(0, 10))
        status = ttk.Label(card, text='Janela independente', style='Muted.TLabel')
        status.pack(anchor='w', pady=(0, 12)); session['card_status'] = status
        ttk.Label(card, text='Esta sessão é executada em uma janela separada do RO Monitor.',
                  style='Muted.TLabel', wraplength=520).pack(anchor='w')
        actions = ttk.Frame(card); actions.pack(anchor='w', pady=16)
        ttk.Button(actions, text='Trazer janela', style='Primary.TButton',
                   command=self.focus_selected).pack(side='left')
        if p['kind'] == 'client':
            ttk.Button(actions, text='Trazer console', command=self.focus_console).pack(side='left', padx=6)
        self.refresh(); self.present_sessions()
        self.hint.configure(text=f'Sessão iniciada · PID {proc.pid}')
        return True

    def tick(self):
        if self.closed: return
        try:
            self.update_sessions()
        except Exception:
            now = time.monotonic()
            if now >= getattr(self, 'next_tick_error', 0):
                self.next_tick_error = now + 30
                detail = 'Falha interna na central de sessões:\n' + traceback.format_exc()
                if self.monitor_update: self.monitor_update(None, ('log', detail))
        finally:
            if not self.closed: self.tick_after = self.after(200, self.tick)

    def update_sessions(self):
        self.consume_metrics()
        self.schedule_metrics()
        try:
            while True:
                ident, pid, hwnd = self.console_handles.get_nowait()
                session = self.sessions.get(ident)
                if not session or session['proc'].pid != pid: continue
                if hwnd and self.host.user.IsWindow(hwnd) and self.host.user.IsWindowVisible(hwnd):
                    session['hwnd'] = hwnd
                    self.host.focus(hwnd)
                else:
                    self.hint.configure(text='Console externo aberto. Use Alt+Tab para selecioná-lo.')
        except queue.Empty: pass
        try:
            while True:
                pid, hwnd, event = self.window_events.events.get_nowait()
                for session in self.sessions.values():
                    if session['proc'].pid == pid: session['next_find'] = 0
        except queue.Empty: pass
        for session in self.sessions.values():
            proc = session['proc']
            if session['kind'] == 'client':
                hwnd = session.get('hwnd')
                if hwnd and not self.host.user.IsWindow(hwnd): session['hwnd'] = hwnd = None
                if not hwnd and proc.poll() is None and time.monotonic() >= session.get('next_find', 0):
                    session['hwnd'] = self.host.find(proc.pid)
                    session['next_find'] = time.monotonic() + 1
                hwnd = session.get('hwnd')
                iconic = bool(hwnd and self.host.user.IsWindow(hwnd) and self.host.user.IsIconic(hwnd))
                if iconic != bool(session.get('economy')):
                    session['economy'] = iconic
                    self.metrics_next = self.gpu_next = 0
            watch = session.get('watch')
            if watch:
                watch.client_exited = proc.poll() is not None and not session.get('recovering')
                watch.window_ready = bool(session.get('hwnd')) if not watch.client_exited else False
        self.run_monitors()
        self.minimize_loaded_sessions()
        for session in self.sessions.values():
            proc = session['proc']
            watch = session.get('watch')
            state = watch.detail if watch else ('Processo encerrado' if proc.poll() is not None else 'Janela independente')
            if session['kind'] == 'client' and not session.get('hwnd') and proc.poll() is None:
                state += ' · aguardando janela'
            text = f'{state} · PID {proc.pid}'
            if session['card_status'].cget('text') != text: session['card_status'].configure(text=text)

    def minimize_loaded_sessions(self):
        now = time.monotonic()
        for client in self.sessions.values():
            minimizer = client.get('startup_minimizer')
            watch = client.get('watch')
            if not minimizer or not watch: continue
            console = self.sessions.get(client.get('console_id'))
            if not console: continue
            client_proc, console_proc = client['proc'], console['proc']
            ready = (client_proc.poll() is None and console_proc.poll() is None
                     and not client.get('recovering') and not watch.incident
                     and watch.report is not None and watch.report['phase'] == 'ready'
                     and watch.report['state'] == 'online' and watch.last_report is not None
                     and now - watch.last_report <= watch.config.stale)
            events = minimizer.update(now, ready, client_proc.pid, client.get('hwnd'),
                                      console_proc.pid, console.get('hwnd'), self.host.minimize_only)
            for role, outcome in events:
                if outcome == 'minimized':
                    if role == 'client':
                        client['economy'] = True
                        self.metrics_next = self.gpu_next = 0
                    self.log_monitor(client, f'{"Client" if role == "client" else "Console"} minimizado após conectar')
                else:
                    self.log_monitor(client, f'Não foi possível minimizar a janela de {role}. Use os controles do Windows.')

    @staticmethod
    def metric_pid(session):
        return session.get('child_pid') or session['proc'].pid

    def schedule_metrics(self):
        now = time.monotonic()
        if self.metrics_busy or now < self.metrics_next: return
        targets = [(ident, self.metric_pid(s)) for ident, s in self.sessions.items()
                   if s['proc'].poll() is None]
        if not targets: return
        self.metrics_busy = True
        self.metrics_next = now + 5
        gpu = self.gpu_metrics and now >= getattr(self, 'gpu_next', 0)
        if gpu: self.gpu_next = now + 30
        def collect():
            try:
                samples = {(ident, pid): process_sample(pid) for ident, pid in targets}
                engines = gpu_3d_samples() if gpu else None
                self.metrics_events.put((time.monotonic(), samples, engines, gpu))
            except Exception:
                self.metrics_events.put((time.monotonic(), {}, None, gpu))
        threading.Thread(target=collect, daemon=True).start()

    def consume_metrics(self):
        try:
            while True:
                stamp, samples, engines, gpu = self.metrics_events.get_nowait()
                self.metrics_busy = False
                for (ident, pid), sample in samples.items():
                    session = self.sessions.get(ident)
                    if not session or self.metric_pid(session) != pid: continue
                    key = (ident, pid)
                    previous = self.metrics_previous.get(key)
                    cpu = None
                    if sample and previous and previous[1]['created'] == sample['created']:
                        elapsed = stamp - previous[0]
                        if elapsed > 0:
                            cpu = max(0, 100 * (sample['cpu_seconds'] - previous[1]['cpu_seconds'])
                                      / elapsed / (os.cpu_count() or 1))
                    if sample: self.metrics_previous[key] = (stamp, sample)
                    old = self.metrics.get(ident, {})
                    gpu_value = (engines.get(pid, 0) if engines is not None else None) if gpu else (
                        old.get('gpu_3d') if old.get('pid') == pid and self.gpu_metrics
                        and old.get('economy') == bool(session.get('economy')) else None)
                    value = dict(pid=pid, cpu_percent=cpu,
                                 private_bytes=sample['private_bytes'] if sample else None,
                                 working_bytes=sample['working_bytes'] if sample else None,
                                 gpu_3d=gpu_value, economy=bool(session.get('economy')))
                    self.metrics[ident] = value
                    self.metrics_history.append((stamp, ident, value.copy()))
                while self.metrics_history and stamp - self.metrics_history[0][0] > 600:
                    self.metrics_history.popleft()
                live = {(ident, self.metric_pid(s)) for ident, s in self.sessions.items()}
                self.metrics_previous = {k: v for k, v in self.metrics_previous.items() if k in live}
                self.metrics = {k: v for k, v in self.metrics.items() if k in self.sessions
                                and self.metric_pid(self.sessions[k]) == v['pid']}
        except queue.Empty: pass
        ident, session = self.current()
        ids = [ident] if session else []
        if session and session.get('console_id'): ids.append(session['console_id'])
        values = [self.metrics[i] for i in ids if i in self.metrics]
        cpu = sum(v['cpu_percent'] for v in values if v['cpu_percent'] is not None)
        ram = sum(v['private_bytes'] for v in values if v['private_bytes'] is not None)
        has_cpu = bool(values) and len(values) == len(ids) and all(v['cpu_percent'] is not None for v in values)
        has_ram = bool(values) and len(values) == len(ids) and all(v['private_bytes'] is not None for v in values)
        label = (f'CPU {cpu:.1f}%' if has_cpu else 'CPU —') + (
            f'  ·  RAM {ram / 1048576:.0f} MiB' if has_ram else '  ·  RAM —')
        if self.resource_label.cget('text') != label: self.resource_label.configure(text=label)

    def diagnostic_data(self, ident=None):
        if ident is None: ident, session = self.current()
        else: session = self.sessions.get(ident)
        if not session: return None
        if session.get('group') and session['kind'] == 'console':
            ident = session['group']; session = self.sessions.get(ident, session)
        console_id = session.get('console_id')
        watch = session.get('watch')
        report = watch.report if watch and watch.report else {}
        return dict(name=session.get('name'), client=self.metrics.get(ident),
                    console=self.metrics.get(console_id), state=report.get('state', 'unknown'),
                    phase=report.get('phase'), detail=watch.detail if watch else None,
                    plugins=report.get('plugins', []), plugin_load_bytes=report.get('plugin_memory'),
                    task_timeouts={k: report.get(k, 0) for k in ('teleport_timeouts', 'move_timeouts')},
                    error_sources=report.get('error_sources', ''),
                    plugin_profile_unavailable=bool(report.get('plugin_profile_unavailable')),
                    timeline=list(session.get('timeline', [])),
                    history=[dict(time=time.time() - (time.monotonic() - t), component=i, **v)
                             for t, i, v in self.metrics_history
                             if i in (ident, console_id)])

    def show_diagnostics(self):
        ident, session = self.current()
        if session and session['kind'] == 'console' and session.get('group'): ident = session['group']
        data = self.diagnostic_data(ident)
        if not data:
            self.hint.configure(text='Selecione uma sessão para abrir o diagnóstico.'); return
        dialog = tk.Toplevel(self); dialog.title('Diagnóstico da sessão')
        dialog.geometry('680x560'); dialog.transient(self.winfo_toplevel())
        panel = ttk.Frame(dialog, padding=16); panel.pack(fill='both', expand=True)
        ttk.Label(panel, text=data['name'], style='Section.TLabel').pack(anchor='w')
        ttk.Label(panel, text='CPU relativa ao computador · RAM privada · amostra a cada 5 s',
                  style='Muted.TLabel').pack(anchor='w', pady=5)
        graph = tk.Canvas(panel, height=85, bg='#142E34', highlightthickness=0)
        graph.pack(fill='x', pady=6)
        series = [(component, color, [v['cpu_percent'] for _, i, v in self.metrics_history
                   if i == component and v['cpu_percent'] is not None][-60:])
                  for component, color in [(ident, '#70D5B9'), (session.get('console_id'), '#CDA86B')]
                  if component]
        peak = max([1] + [v for _, _, points in series for v in points])
        if any(len(points) > 1 for _, _, points in series):
            def draw(event):
                graph.delete('all')
                for _, color, points in series:
                    if len(points) < 2: continue
                    coords = []
                    for j, value in enumerate(points):
                        coords.extend((8 + j * (event.width - 16) / (len(points) - 1),
                                       76 - value / peak * 60))
                    graph.create_line(*coords, fill=color, width=2)
                graph.create_text(8, 8, anchor='nw', fill='white',
                                  text=f'CPU · escala {peak:.1f}% · client verde / console dourado')
            graph.bind('<Configure>', draw)
        else: graph.create_text(12, 40, text='Aguardando amostras de CPU', anchor='w', fill='white')
        body = tk.Text(panel, bg='#132329', fg='#E5F1F2', font=('Consolas', 10),
                       wrap='word', height=12, relief='flat', padx=10, pady=10)
        body.pack(fill='both', expand=True)
        lines = [f"Estado: {data['state']} · {data['detail']}"]
        for label, key in [('Client', 'client'), ('GordoKore', 'console')]:
            v = data[key] or {}
            ram = v.get('private_bytes'); cpu = v.get('cpu_percent'); gpu = v.get('gpu_3d')
            lines.append(f"{label}: CPU {cpu:.1f}%" if cpu is not None else f"{label}: CPU —")
            lines.append(f"  RAM privada {ram / 1048576:.1f} MiB" if ram is not None else '  RAM indisponível')
            if gpu is not None: lines.append(f'  GPU 3D {gpu:.0f}%')
        lines.append('\nPlugins carregados: ' + (', '.join(data['plugins']) or 'indisponível'))
        if data['plugin_load_bytes'] is not None:
            lines.append('\nVariação de RAM privada durante a carga dos plugins (estimativa):')
            lines.extend(f'  {name}: {value / 1048576:+.2f} MiB'
                         for name, value in sorted(data['plugin_load_bytes'].items(), key=lambda x: -x[1]))
        elif data['plugin_profile_unavailable']:
            lines.append('Medição de plugins indisponível neste Perl.')
        else:
            lines.append('Para medir a carga dos plugins, habilite a opção no perfil e reabra a sessão.')
        tasks = data['task_timeouts']
        lines.append(f"\nTempos excedidos · teleporte: {tasks['teleport_timeouts']} · movimento: {tasks['move_timeouts']}")
        if data['error_sources']:
            lines.append('Origens recentes de erros: ' + str(data['error_sources'])[:400])
        lines.append('\nLinha do tempo:')
        lines.extend(data['timeline'] or ['Sem eventos registrados nesta sessão.'])
        body.insert('end', '\n'.join(lines)); body.configure(state='disabled')
        controls = ttk.Frame(panel); controls.pack(fill='x', pady=(10, 0))
        gpu = tk.BooleanVar(value=self.gpu_metrics)
        def toggle_gpu():
            self.gpu_metrics = gpu.get(); self.metrics_next = 0; self.gpu_next = 0
        ttk.Checkbutton(controls, text='Medir GPU 3D a cada 30 s', variable=gpu,
                        command=toggle_gpu).pack(side='left')
        def export():
            current = self.diagnostic_data(ident)
            if not current: return
            path = filedialog.asksaveasfilename(parent=dialog, defaultextension='.json',
                                               filetypes=[('JSON', '*.json')])
            if path:
                try: Path(path).write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding='utf-8')
                except OSError as exc: messagebox.showerror('Exportar diagnóstico', str(exc), parent=dialog)
        ttk.Button(controls, text='Exportar JSON', command=export).pack(side='right')

    def run_monitors(self):
        now = time.monotonic()
        while True:
            try: ident, pid, report, stamp = self.status_events.get_nowait()
            except queue.Empty: break
            console = self.sessions.get(ident)
            if not console or console['proc'].pid != pid: continue
            if isinstance(report, dict) and '_child_pid' in report:
                console['child_pid'] = report['_child_pid']
                console['hwnd'] = report.get('_console_hwnd') or None
                continue
            client = self.sessions.get(console.get('group'))
            watch = client.get('watch') if client else None
            if not watch: continue
            if report is None: watch.closed()
            else:
                previous = watch.report or {}
                watch.receive(report, stamp)
                if watch.report is report:
                    for key, label in (('teleport_timeouts', 'teleporte'), ('move_timeouts', 'movimento')):
                        total, old = report.get(key, 0), previous.get(key, 0)
                        if type(total) is int and type(old) is int and total > old:
                            counters = client.setdefault('task_alerts', {})
                            last, count = counters.get(key, (float('-inf'), 0))
                            count += total - old
                            if stamp - last >= 60:
                                self.log_monitor(client, f'Tempo limite de {label}: +{count} (total do console: {total})')
                                last, count = stamp, 0
                            counters[key] = (last, count)

        # Recuperações automáticas nunca encerram o console.
        for ident, job in list(self.recoveries.items()):
            client = self.sessions.get(ident)
            if not client:
                self.recoveries.pop(ident, None); continue
            watch = client['watch']
            if client['proc'].poll() is None:
                if now < job['deadline']: continue
                client.pop('recovering', None)
                watch.failed('Processo ainda ativo · intervenção manual necessária')
                self.recoveries.pop(ident, None)
                self.log_monitor(client, watch.detail)
                continue
            try:
                spec = client['launch_spec']
                client['proc'] = subprocess.Popen(spec['argv'], cwd=spec['cwd'])
                client.pop('recovering', None)
                client['hwnd'] = None
                client['next_find'] = 0
                watch.client_started(now)
                self.client_started_at()
                self.log_monitor(client, 'Client reaberto após desconexão confirmada')
            except (OSError, ValueError, RuntimeError) as exc:
                client.pop('recovering', None)
                watch.failed('Falha ao reiniciar · ' + str(exc))
                self.log_monitor(client, watch.detail)
            self.recoveries.pop(ident, None)


        for ident, client in list(self.sessions.items()):
            watch = client.get('watch')
            if not watch: continue
            action = watch.decide(now)
            if not action or self.recoveries or now < self.next_recovery_at: continue
            kind, reason = action
            if kind != 'client' or not watch.can_restart_client(now): continue
            console_id = client['console_id']
            console = self.sessions.get(console_id)
            if not console:
                watch.failed('Console vinculado indisponível'); continue
            if console['proc'].poll() is not None: continue
            watch.action_started(kind, reason, now)
            targets = [client]
            try:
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
                    signature = (state, watch.paused, watch.locked, bool(watch.incident), watch.window_ready)
                    if s.get('last_signature') != signature:
                        s['last_signature'] = signature
                        label = {'online': 'Online', 'offline': 'Offline', 'unknown': 'Desconhecido'}[state]
                        if watch.paused: label += ' · pausado'
                        if watch.locked: label += ' · bloqueado'
                        if watch.incident: label += ' · em recuperação'
                        if watch.window_ready is False: label += ' · janela pendente'
                        self.log_monitor(s, label)
                    rows.append(dict(id=ident, name=s.get('name', ident), detail=watch.detail,
                                     paused=watch.paused, locked=watch.locked, attempts=len(watch.actions),
                                     state=state))
            self.monitor_update(rows)
            self.last_monitor_refresh = now
        if now >= getattr(self, 'sidebar_next', 0):
            self.sidebar_next = now + 1
            for index, profile in enumerate(self.visible_profiles):
                session = self.sessions.get(profile['id'])
                watch = session.get('watch') if session else None
                state = watch.report['state'] if watch and watch.report else 'unknown'
                color = ('#E58C86' if watch and watch.locked or state == 'offline' else
                         '#70D5B9' if state == 'online' else '#D7B778' if session else '#E3EEF0')
                self.listbox.itemconfigure(index, foreground=color)
            _, current = self.current()
            if current and current['kind'] == 'console' and current.get('group'):
                current = self.sessions.get(current['group'], current)
            watch = current.get('watch') if current else None
            state = watch.report['state'] if watch and watch.report else None
            label = ('Pausado' if watch and watch.paused else 'Bloqueado' if watch and watch.locked else
                     'Recuperando' if watch and watch.incident else
                     {'online': '● Online', 'offline': '● Offline', 'unknown': '◐ Aguardando'}.get(state, ''))
            if self.state_label.cget('text') != label: self.state_label.configure(text=label)

    def log_monitor(self, session, detail):
        timeline = session.setdefault('timeline', deque(maxlen=100))
        timeline.append(time.strftime('%Y-%m-%d %H:%M:%S') + '  ' + detail)
        self.events_to_app.put(('log', session.get('name', 'Sessão') + ': ' + detail))

    def toggle_watch(self, ident):
        session = self.sessions.get(ident)
        if not session or not session.get('watch'): return
        watch = session['watch']
        if watch.pending: return
        if watch.locked:
            if watch.console_closed:
                messagebox.showinfo('Monitoramento', 'O console encerrou. Abra uma nova sessão manualmente.', parent=self)
                return
            if not messagebox.askyesno('Rearmar recuperação',
                    'Rearmar permite mais uma tentativa automática se a opção estiver habilitada. Continuar?',
                    parent=self, default='no'): return
            watch.rearm(time.monotonic())
        else:
            watch.pause(time.monotonic())
        self.last_monitor_refresh = 0

    def toggle_current_watch(self):
        ident, session = self.current()
        if session and session.get('group'): ident = session['group']
        self.toggle_watch(ident)

    def present_sessions(self):
        # A seleção no gerenciador nunca altera as janelas externas.
        pass

    def current(self):
        tab = self.tabs.select()
        return next(((i, s) for i, s in self.sessions.items() if str(s['page']) == tab), (None, None))

    def focus_selected(self):
        _, session = self.current()
        if not session: return
        if session['kind'] == 'console':
            self.focus_console(); return
        if not self.host.focus(session.get('hwnd')):
            self.hint.configure(text='Não foi possível trazer o client. Use Alt+Tab.')
        else: self.hint.configure(text='Client trazido à frente.')

    def focus_console(self):
        ident, session = self.current()
        if not session: return
        if session['kind'] == 'client':
            ident = session.get('console_id')
            session = self.sessions.get(ident)
        if not session:
            self.hint.configure(text='Nenhum console vinculado.'); return
        hwnd = session.get('hwnd')
        if not hwnd or not self.host.user.IsWindow(hwnd) or not self.host.user.IsWindowVisible(hwnd):
            proc = session['proc']
            if proc.poll() is None:
                threading.Thread(target=self.find_console, args=(ident, proc.pid), daemon=True).start()
                self.hint.configure(text='Localizando a janela do console…')
            else: self.hint.configure(text='Console encerrado.')
            return
        if not self.host.focus(hwnd):
            self.hint.configure(text='O Windows recusou o foco. Use Alt+Tab.')
        else: self.hint.configure(text='Console trazido à frente.')

    def find_console(self, ident, pid):
        python = Path(sys.executable)
        if python.name.lower() == 'pythonw.exe': python = python.with_name('python.exe')
        code = ("import ctypes,sys\n"
                "k=ctypes.WinDLL('kernel32')\n"
                "k.GetConsoleWindow.restype=ctypes.c_void_p\n"
                "print((k.GetConsoleWindow() or 0) if k.AttachConsole(int(sys.argv[1])) else 0)\n")
        hwnd = 0
        try:
            result = subprocess.run([str(python), '-c', code, str(pid)], capture_output=True,
                                    timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
            hwnd = int(result.stdout.strip() or b'0')
        except (OSError, ValueError, subprocess.SubprocessError): pass
        self.console_handles.put((ident, pid, hwnd))

    def economy_selected(self):
        _, session = self.current()
        if not session or session['kind'] != 'client': return
        if self.host.minimize(session.get('hwnd')):
            session['economy'] = bool(self.host.user.IsIconic(session['hwnd']))
            self.metrics_next = 0; self.gpu_next = 0
        else: self.hint.configure(text='Janela do client ainda indisponível.')

    def fit_selected(self):
        self.focus_selected()

    def detach_selected(self):
        self.focus_selected()

    def stop_all(self):
        title = 'Encerrar todos os processos'
        if not self.sessions and not self.batch:
            messagebox.showinfo(title, 'Nenhuma sessão aberta nesta central.', parent=self)
            return
        if not messagebox.askyesno(title,
                'Encerrar todos os consoles e clientes desta central e cancelar a fila de abertura e as recuperações pendentes?\n\n'
                'O RCM continuará aberto. Dados não salvos podem ser perdidos.',
                parent=self, default='no', icon='warning'):
            return
        self.cancel_batch()
        self.recoveries.clear()
        for ident in list(self.sessions):
            self.finish(ident)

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
        session = self.sessions[ident]
        proc = session['proc']
        try:
            if session.get('job'): self.close_console_job(session)
            elif proc.poll() is None: proc.terminate()
        except OSError as exc:
            messagebox.showerror('Encerrar sessão', str(exc), parent=self); return False
        self.tabs.forget(session['page']); session['page'].destroy()
        del self.sessions[ident]; self.refresh()
        return True

    def shutdown(self):
        self.cancel_batch()
        if self.recoveries:
            messagebox.showinfo('Fechar RO Monitor', 'Aguarde a recuperação em andamento terminar.', parent=self)
            return False
        if any(s['proc'].poll() is None for s in self.sessions.values()):
            choice = messagebox.askyesnocancel('Fechar RO Monitor',
                'Deseja manter as janelas externas abertas?\n\n'
                'Sim mantém os processos abertos e desativa o monitoramento.\n'
                'Não encerra as sessões. Dados não salvos podem ser perdidos.\n'
                'Cancelar volta à central.', parent=self)
            if choice is None: return False
            if choice:
                if any(s.get('job') and s['proc'].poll() is None and not s.get('child_pid')
                       for s in self.sessions.values()):
                    messagebox.showinfo('Fechar RO Monitor',
                        'Aguarde a inicialização dos consoles antes de manter as janelas abertas.', parent=self)
                    return False
                changed = []
                try:
                    for session in self.sessions.values():
                        job = session.get('job')
                        if job:
                            job.set_kill_on_close(False)
                            changed.append(job)
                except OSError as exc:
                    for job in changed:
                        try: job.set_kill_on_close(True)
                        except OSError: pass
                    messagebox.showerror('Fechar RO Monitor', str(exc), parent=self)
                    return False
                for session in self.sessions.values():
                    if session.get('job'): self.close_console_job(session)
                self.sessions.clear()
                self.closed = True
                return True
        for ident in list(self.sessions):
            if not self.finish(ident): return False
        self.recoveries.clear()
        self.closed = True
        return True
