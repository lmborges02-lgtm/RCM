"""Seleção de sessões e dimensionamento de janelas incorporadas."""
import tkinter as tk
from tkinter import ttk


def fitted_size(width, height, ratio, fraction=1.0, margin=22):
    """Maior retângulo proporcional disponível dentro da área."""
    available_w = max(1, width - 2 * margin)
    available_h = max(1, height - 2 * margin)
    max_w = min(available_w, available_h * max(.1, ratio))
    w = max(1, int(max_w * max(.2, min(1.0, fraction))))
    h = max(1, int(w / max(.1, ratio)))
    return w, h, (width - w) // 2, (height - h) // 2, max_w


class SessionSelector(ttk.Frame):
    """Seletor compacto que mantém os nomes disponíveis com muitas sessões."""
    def __init__(self, parent):
        super().__init__(parent)
        self.pages = []
        self.names = []
        self.current_page = None
        self.on_select = None
        self.on_user_select = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        header.columnconfigure(1, weight=1)
        ttk.Label(header, text='Sessão ativa').grid(row=0, column=0, padx=(0, 8))
        self.combo = ttk.Combobox(header, state='readonly')
        self.combo.grid(row=0, column=1, sticky='ew')
        self.combo.bind('<<ComboboxSelected>>', self.choose)
        ttk.Button(header, text='←', width=3, command=lambda: self.step(-1)).grid(row=0, column=2, padx=(6, 0))
        ttk.Button(header, text='→', width=3, command=lambda: self.step(1)).grid(row=0, column=3)

    def add(self, page, text):
        self.pages.append(page); self.names.append(text)
        self.combo.configure(values=self.names)
        self.select(page)

    def select(self, page=None):
        if page is None:
            return str(self.current_page) if self.current_page is not None else ''
        page = next((p for p in self.pages if str(p) == str(page)), None)
        if page is None: return ''
        if self.current_page == page: return str(page)
        self.current_page = page
        # As páginas permanecem montadas com a mesma geometria.
        page.grid(row=1, column=0, sticky='nsew')
        page.tkraise()
        self.combo.current(self.pages.index(page))
        if self.on_select: self.on_select()
        return str(page)

    def choose(self, _=None):
        i = self.combo.current()
        if 0 <= i < len(self.pages):
            self.select(self.pages[i])
            if self.on_user_select: self.on_user_select()

    def step(self, direction):
        if self.pages:
            i = self.pages.index(self.current_page) if self.current_page in self.pages else 0
            self.select(self.pages[(i + direction) % len(self.pages)])
            if self.on_user_select: self.on_user_select()

    def forget(self, page):
        i = self.pages.index(page)
        page.grid_remove()
        self.pages.pop(i); self.names.pop(i)
        self.combo.configure(values=self.names)
        if self.current_page == page:
            self.current_page = None
            if self.pages: self.select(self.pages[min(i, len(self.pages) - 1)])
            else: self.combo.set('')


class ClientViewport(tk.Frame):
    """Redimensiona a janela real, reservando espaço para as alças."""
    def __init__(self, parent, fraction=1.0, ratio=16/9, on_change=None):
        super().__init__(parent, bg='#142E34', width=400, height=250)
        self.fraction = max(.2, min(1.0, float(fraction)))
        self.ratio = ratio
        self.on_change = on_change
        self.host = self.hwnd = None
        self.last = self.drag = None
        self.grips = []
        for direction, symbol, cursor in [(-1, '↖', 'size_nw_se'), (1, '↘', 'size_nw_se')]:
            grip = tk.Label(self, text=symbol, bg='#11675F', fg='white',
                            font=('Segoe UI', 10, 'bold'), cursor=cursor, bd=0)
            grip.bind('<ButtonPress-1>', lambda e, d=direction: self.begin(e, d))
            grip.bind('<B1-Motion>', self.move)
            grip.bind('<ButtonRelease-1>', self.end)
            self.grips.append(grip)
        self.bind('<Configure>', lambda _: self.layout())

    def set_host(self, host, hwnd, ratio=None):
        if ratio and ratio > 0: self.ratio = ratio
        if self.hwnd != hwnd: self.last = None
        self.host, self.hwnd = host, hwnd
        self.layout()

    def clear_host(self):
        self.host = self.hwnd = self.last = None
        for grip in self.grips: grip.place_forget()

    def layout(self):
        if not self.hwnd or not self.host or not self.host.user.IsWindow(self.hwnd): return
        w, h, x, y, _ = fitted_size(self.winfo_width(), self.winfo_height(), self.ratio, self.fraction)
        geometry = (w, h, x, y)
        if geometry == self.last: return
        self.host.resize(self.hwnd, w, h, x, y)
        self.last = geometry
        for grip, gx, gy in [(self.grips[0], x - 19, y - 19),
                             (self.grips[1], x + w + 1, y + h + 1)]:
            grip.place(x=max(0, gx), y=max(0, gy), width=18, height=18)
            grip.lift()

    def begin(self, event, direction):
        w, _, _, _, max_w = fitted_size(self.winfo_width(), self.winfo_height(), self.ratio, self.fraction)
        self.drag = (event.x_root, event.y_root, direction, w, max_w)

    def move(self, event):
        if not self.drag: return
        x, y, direction, width, max_w = self.drag
        dx = 2 * direction * (event.x_root - x)
        dy = 2 * direction * (event.y_root - y) * self.ratio
        delta = dx if abs(dx) >= abs(dy) else dy
        self.fraction = max(.2, min(1.0, (width + delta) / max(1, max_w)))
        self.layout()

    def end(self, _=None):
        if self.drag:
            self.drag = None
            if self.on_change: self.on_change(self.fraction)

    def fit(self):
        self.fraction = 1.0
        self.layout()
        if self.on_change: self.on_change(self.fraction)
