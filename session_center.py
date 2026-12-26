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
from session_layout import SessionSelector, ClientViewport
from session_monitor import ConsoleStream, ConsoleWatch, profile_config
from session_io import ConsoleOutputBuffer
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
    env['RO_MONITOR_DIAGNOSTICS'] = '1'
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
    def __init__(self, parent, base, resolve_shortcut, split_args, monitor_items, monitor_update=None,
                 focus_mode_update=None):
        super().__init__(parent, padding=16)
        self.path = Path(base) / 'session-profiles.json'
        self.resolve_shortcut = resolve_shortcut
        self.split_args = split_args
        self.monitor_items = monitor_items
        self.sessions = {}
        self.events = ConsoleOutputBuffer()
        self.console_handles = queue.Queue()
        self.status_events = queue.Queue()
        self.monitor_update = monitor_update
        self.focus_mode_update = focus_mode_update
        self.events_to_app = queue.Queue()
        self.recoveries = {}
        self.next_recovery_at = 0
        self.recovery_spacing = 15
        self.last_monitor_refresh = 0
        self.metrics_events = queue.Queue()
        self.metrics_next = 0
        self.metrics_busy = False
        self.metrics_previous = {}
        self.metrics = {}
        self.metrics_history = deque(maxlen=3840)
        self.gpu_metrics = False
        self.dock_frames = {}
        self.dock_open = True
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
        self.listbox.bind('<Double-1>', lambda _: self.launch())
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
        ttk.Button(bar, text='Focar client', style='Primary.TButton', command=self.focus_selected).pack(side='left')
        ttk.Button(bar, text='Economia', command=self.economy_selected).pack(side='left')
        ttk.Button(bar, text='Ajustar à área', command=self.fit_selected).pack(side='left', padx=6)
        ttk.Button(bar, text='Soltar janela', command=self.detach_selected).pack(side='left', padx=6)
        options = ttk.Menubutton(bar, text='Mais ▾')
        options_menu = tk.Menu(options, tearoff=False)
        options_menu.add_command(label='Tela cheia (F11)', command=self.toggle_focus_mode)
        options_menu.add_command(label='Diagnóstico da sessão', command=self.show_diagnostics)
        options_menu.add_command(label='Pausar / retomar recuperação', command=self.toggle_current_watch)
        options_menu.add_command(label='Encerrar sessão', command=self.stop_selected)
        options.configure(menu=options_menu); options.pack(side='left', padx=6)
        self.resource_label = ttk.Label(bar, text='CPU —  ·  RAM —', style='Muted.TLabel')
        self.resource_label.pack(side='right', padx=4)
        self.state_label = ttk.Label(bar, text='', style='Muted.TLabel')
        self.state_label.pack(side='right', padx=8)
        self.fullscreen_button = ttk.Button(bar, text='Tela cheia', command=self.toggle_focus_mode)
        self.fullscreen_button.pack(side='left', padx=4)
        self.tabs = SessionSelector(right)
        self.tabs.on_select = self.on_session_selected
        self.tabs.on_user_select = lambda: self.after_idle(self.focus_selected)
        self.tabs.grid(row=1, column=0, sticky='nsew')
        self.dock = ttk.Frame(right, padding=(8, 5))
        self.dock.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        self.dock.columnconfigure(0, weight=1)
        dock_header = ttk.Frame(self.dock); dock_header.grid(row=0, column=0, sticky='ew')
        self.dock_title = ttk.Label(dock_header, text='Console GordoKore')
        self.dock_title.pack(side='left')
        self.dock_button = ttk.Button(dock_header, text='Recolher ▾', command=self.toggle_dock)
        self.dock_button.pack(side='right')
        self.dock_body = ttk.Frame(self.dock, height=185)
        self.dock_body.grid(row=1, column=0, sticky='ew')
        self.dock_body.grid_propagate(False)
        self.dock_body.columnconfigure(0, weight=1); self.dock_body.rowconfigure(0, weight=1)
        self.dock.grid_remove()
        self.hint = ttk.Label(right, text='Abra um perfil para iniciar uma sessão.', wraplength=550)
        self.hint.grid(row=3, column=0, sticky='w', pady=(8, 0))
        self.refresh()
        top = self.winfo_toplevel()
        self.shortcut_bindings = []
        for sequence, callback in [('<Control-f>', self.focus_search), ('<Control-grave>', self.toggle_dock),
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
        self.listbox.delete(0, 'end')
        for index, p in enumerate(self.visible_profiles):
            session = self.sessions.get(p['id'])
            running = session and session['proc'].poll() is None
            mark = '●' if running else '○'
            self.listbox.insert('end', f"{mark} {p['name']}")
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
            self.after_idle(self.focus_selected)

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

    def toggle_dock(self):
        self.dock_open = not self.dock_open
        self.dock_button.configure(text='Recolher ▾' if self.dock_open else 'Expandir ▴')
        self.dock_body.grid() if self.dock_open else self.dock_body.grid_remove()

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
            q['monitor_recover_idle'] = recover_idle.get()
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
        offline = tk.StringVar(value=str(p.get('monitor_offline_seconds', 45)))
        idle = tk.StringVar(value=str(p.get('monitor_idle_seconds', 300)))
        ttk.Label(panel, text='Tolerância offline (s)').grid(row=10, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=15, to=600, textvariable=offline, width=10).grid(row=10, column=1, sticky='w')
        ttk.Label(panel, text='Inatividade no console (s)').grid(row=11, column=0, sticky='w', pady=5)
        ttk.Spinbox(panel, from_=60, to=3600, textvariable=idle, width=10).grid(row=11, column=1, sticky='w')
        recover_idle = tk.BooleanVar(value=p.get('monitor_recover_idle', True))
        profile_plugins = tk.BooleanVar(value=p.get('monitor_profile_plugins', False))
        ttk.Checkbutton(panel, text='Recuperar por inatividade do console', variable=recover_idle).grid(
            row=12, column=0, columnspan=3, sticky='w', pady=4)
        ttk.Checkbutton(panel, text='Medir memória ao carregar plugins na próxima abertura',
                        variable=profile_plugins).grid(row=13, column=0, columnspan=3, sticky='w', pady=4)
        ttk.Button(panel, text='Salvar', command=save).grid(row=14, column=2, sticky='e')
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
                self.sessions[ident]['watch'] = ConsoleWatch(
                    time.monotonic(), profile_config(p), recover_idle=p.get('monitor_recover_idle', True))
                self.present_sessions()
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
                    env = env.copy()
                    # O diagnóstico de plugins é optativo e passa a valer na próxima abertura.
                    parent_profile = next((q for q in self.profiles if ident == q['id'] + ':kore'), {})
                    if parent_profile.get('monitor_profile_plugins', False):
                        env['RO_MONITOR_PROFILE_PLUGINS'] = '1'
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
            output_parent = page
            if piped:
                output_parent = ttk.Frame(self.dock_body)
                output_parent.grid(row=0, column=0, sticky='nsew')
                self.dock_frames[ident] = output_parent
                s['dock_frame'] = output_parent
                ttk.Label(page, text='Console disponível no painel inferior.', padding=20).pack(anchor='nw')
            output_parent.columnconfigure(0, weight=1); output_parent.rowconfigure(0, weight=1)
            output = tk.Text(output_parent, bg='#132329', fg='#E5F1F2', insertbackground='white',
                             font=('Consolas', 11), wrap='word', state='disabled')
            output.grid(row=0, column=0, sticky='nsew')
            scroll = ttk.Scrollbar(output_parent, command=output.yview)
            scroll.grid(row=0, column=1, sticky='ns'); output.configure(yscrollcommand=scroll.set)
            entry = ttk.Entry(output_parent, font=('Consolas', 11))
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
                if line:
                    s['history'].append(line)
                    del s['history'][:-100]
                s['cursor'] = len(s['history'])
            def history(direction):
                s['cursor'] = max(0, min(len(s['history']), s['cursor'] + direction))
                entry.delete(0, 'end')
                if s['cursor'] < len(s['history']): entry.insert(0, s['history'][s['cursor']])
                return 'break'
            entry.bind('<Return>', send)
            entry.bind('<Up>', lambda _: history(-1)); entry.bind('<Down>', lambda _: history(1))
            threading.Thread(target=self.read_console, args=(ident, proc, 'utf-8' if piped else None, bool(command and piped)), daemon=True).start()
            if not piped: entry.focus_set()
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
        self.present_sessions()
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
            self.update_sessions()
        except Exception:
            # Pythonw não mostra exceções de callbacks. Preserve o diagnóstico e mantenha o timer.
            now = time.monotonic()
            if now >= getattr(self, 'next_tick_error', 0):
                self.next_tick_error = now + 30
                detail = 'Falha interna na central de sessões:\n' + traceback.format_exc()
                if self.monitor_update:
                    self.monitor_update(None, ('log', detail))
                else:
                    try:
                        with (self.path.parent / 'session-errors.log').open('a', encoding='utf-8') as f:
                            f.write(detail + '\n')
                    except OSError: pass
        finally:
            if not self.closed: self.tick_after = self.after(200, self.tick)

    def update_sessions(self):
        presentation_changed = False
        for ident, pid, data, dropped in self.events.drain():
            s = self.sessions.get(ident)
            if not s or s['proc'].pid != pid: continue
            out = s['output']; out.configure(state='normal')
            if dropped: out.insert('end', f'\n[Saída limitada · {dropped} caracteres descartados]\n')
            out.insert('end', data)
            s['output_chars'] = s.get('output_chars', 0) + len(data) + (80 if dropped else 0)
            if s['output_chars'] > 100000:
                out.delete('1.0', 'end-80000c')
                s['output_chars'] = 80000
            out.see('end'); out.configure(state='disabled')
        self.consume_metrics()
        self.schedule_metrics()
        try:
            while True:
                pid, hwnd, event = self.window_events.events.get_nowait()
                for s in self.sessions.values():
                    if s['kind'] == 'client' and (s['proc'].pid == pid or
                            (s.get('saved') and s['saved'][0] == hwnd)):
                        s['next_find'] = 0
        except queue.Empty: pass
        for s in self.sessions.values():
            watch = s.get('watch')
            if watch:
                watch.client_exited = s['proc'].poll() is not None and not s.get('recovering')
                watch.window_ready = bool(not watch.client_exited and (s.get('user_detached') or s.get('saved')))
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
                            presentation_changed = True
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
                hwnd = None
                if time.monotonic() >= s.get('next_find', 0):
                    hwnd = self.host.find(proc.pid)
                    s['next_find'] = time.monotonic() + 1
                if hwnd:
                    try:
                        s['saved'] = self.host.attach(hwnd, container.winfo_id())
                        presentation_changed = True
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
                        s['next_find'] = time.monotonic() + 5
                        s['label'].configure(text=f'Incorporação pendente. Nova tentativa em 5 s. {exc}')
            if s['saved']:
                hwnd = s['saved'][0]
                if not self.host.user.IsWindow(hwnd):
                    container.clear_host()
                    s['saved'] = None; s.pop('size', None)
                    presentation_changed = True
        if presentation_changed: self.present_sessions()


    def schedule_metrics(self):
        now = time.monotonic()
        if self.metrics_busy or now < self.metrics_next: return
        targets = [(ident, s['proc'].pid) for ident, s in self.sessions.items()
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
                    if not session or session['proc'].pid != pid: continue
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
                live = {(ident, s['proc'].pid) for ident, s in self.sessions.items()}
                self.metrics_previous = {k: v for k, v in self.metrics_previous.items() if k in live}
                self.metrics = {k: v for k, v in self.metrics.items() if k in self.sessions
                                and self.sessions[k]['proc'].pid == v['pid']}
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
                client['user_detached'] = False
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
        if watch.locked: watch.paused = True
        watch.pause(time.monotonic())
        self.last_monitor_refresh = 0

    def toggle_current_watch(self):
        ident, session = self.current()
        if session and session.get('group'): ident = session['group']
        self.toggle_watch(ident)

    def present_sessions(self):
        selected = self.tabs.select()
        current_id, current = self.current()
        dock_id = (current_id if current and current.get('dock_frame') else
                   current.get('console_id') if current else None)
        if dock_id in self.dock_frames and not self.focus_mode:
            self.dock.grid()
            self.dock_frames[dock_id].tkraise()
            self.dock_title.configure(text='Console GordoKore · ' + self.sessions[dock_id]['name'])
        else:
            self.dock.grid_remove()
        for s in self.sessions.values():
            if not s.get('saved') or s.get('detached'): continue
            hwnd = s['saved'][0]
            selected_page = str(s['page']) == selected
            show = selected_page and not s.get('economy', False)
            if s['kind'] == 'client':
                if selected_page and s.get('economy'):
                    s['label'].configure(text='Client oculto. Desative Economia para exibir.')
                    s['label'].place(relx=.5, rely=.5, anchor='center')
                elif not s.get('economy'):
                    s['label'].place_forget()
            if s.get('presented') != show and self.host.user.IsWindow(hwnd):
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
        self.gpu_next = 0; self.metrics_next = 0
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
            s['user_detached'] = True
            s['economy'] = False
            s['label'].configure(text='Janela solta na área de trabalho.')
            s['label'].place(relx=.5, rely=.5, anchor='center')
        elif s['detached'] and s['proc'].poll() is None:
            s['detached'] = False; s['user_detached'] = False; s.pop('size', None)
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
        frame = self.dock_frames.pop(ident, None)
        if frame: frame.destroy()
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
