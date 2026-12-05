"""Responsive local media grid with background thumbnail decoding."""
from datetime import datetime
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, simpledialog
from PIL import Image, ImageTk, ImageOps
from . import media_library, screenshot_ocr, store


class MediaGallery(ttk.Frame):
    """Show screenshots and recordings in a space filling thumbnail grid."""

    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.items, self.visible, self.photos = [], {}, {}
        self.thumb_labels = {}
        self._preview_source = None
        self._preview_resize = None
        self._preview_size = None
        self._layout_after = None
        self._columns = 0
        self._selected_key = None
        self.page = 0
        self.busy = False
        self.ocr_busy = False
        self.ocr_summary = 'OCR index ready'
        self.events = queue.Queue()
        self.query = tk.StringVar()
        self.order = tk.StringVar(value='Newest first')
        self.kind = tk.StringVar(value='All media')
        self.status = tk.StringVar(value='Discovering local captures')
        self.path = tk.StringVar()
        data_dir = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'PCOptimizer'
        self.index_path = data_dir / 'media-index.json'
        self.ocr = screenshot_ocr.ScreenshotIndex(data_dir / 'screenshot-ocr-index.sqlite3')

        controls = ttk.Frame(self)
        controls.pack(fill='x')
        ttk.Label(controls, text='Search game, file, or screenshot text').pack(side='left')
        ttk.Entry(controls, textvariable=self.query, width=20).pack(side='left', padx=5)
        self.query.trace_add('write', lambda *_: self.render(reset=True))
        for variable, values, width in [
            (self.order, ['Newest first', 'Oldest first', 'Game name'], 14),
            (self.kind, ['All media', 'Screenshots', 'Recordings'], 13),
        ]:
            combo = ttk.Combobox(controls, textvariable=variable, values=values, width=width, state='readonly')
            combo.pack(side='left', padx=3)
            combo.bind('<<ComboboxSelected>>', lambda event: self.render(reset=True))
        ttk.Button(controls, text='Refresh', command=self.refresh).pack(side='left', padx=3)
        ttk.Button(controls, text='Add folder', command=self.add_folder).pack(side='left', padx=3)
        ttk.Label(self, text='Local captures remain in their original folders. Double click a card to open it.',
                  foreground='#8b949e').pack(anchor='w', pady=5)

        body = ttk.Panedwindow(self, orient='horizontal')
        grid_host = ttk.Frame(body)
        body.add(grid_host, weight=5)
        self.canvas = tk.Canvas(grid_host, background='#0d1117', highlightthickness=0)
        scrollbar = ttk.Scrollbar(grid_host, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.grid_content = ttk.Frame(self.canvas)
        self.grid_window = self.canvas.create_window((0, 0), window=self.grid_content, anchor='nw')
        self.grid_content.bind('<Configure>', lambda event: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', self.resize_grid)
        self.canvas.bind('<MouseWheel>', lambda event: self.canvas.yview_scroll(int(-event.delta / 120), 'units'))

        preview = ttk.Frame(body, width=260)
        body.add(preview, weight=2)
        self.preview = ttk.Label(preview, text='Select a screenshot or recording', anchor='center')
        self.preview.pack(fill='both', expand=True)
        self.preview.bind('<Configure>', self.schedule_preview_fit)
        ttk.Entry(preview, textvariable=self.path, state='readonly').pack(fill='x', pady=5)
        self.detail = ttk.Label(preview, wraplength=300, justify='left')
        self.detail.pack(fill='x')

        actions = ttk.Frame(self)
        for text, action in [('Open or play', 'open'), ('Show in folder', 'reveal'), ('Copy file', 'copy'), ('Copy path', 'path')]:
            ttk.Button(actions, text=text, command=lambda value=action: self.act(value)).pack(side='left', padx=3)
        ttk.Button(actions, text='Previous', command=lambda: self.turn_page(-1)).pack(side='right')
        ttk.Button(actions, text='Next', command=lambda: self.turn_page(1)).pack(side='right')
        ttk.Label(self, textvariable=self.status, wraplength=1000).pack(side='bottom', anchor='w')
        actions.pack(side='bottom', fill='x', pady=6)
        body.pack(fill='both', expand=True)
        self.after(100, self.refresh)
        self.after(150, self.drain)
        self.after(30000, self.periodic)
        self.bind('<Map>', self.on_show)

    def refresh(self):
        if self.busy or self.ocr_busy:
            return
        self.busy = True
        self.status.set('Scanning capture folders')
        extra = store.load_settings().get('media_folders', [])

        def worker():
            try:
                items = media_library.discover_media(extra_roots=extra)
                media_library.save_index(items, self.index_path)
                self.events.put(('items', items))
                self.ocr_busy = True
                report = self.ocr.index_items(items)
                self.events.put(('ocr', report))
            except Exception as exc:
                self.events.put(('error', str(exc)))

        threading.Thread(target=worker, daemon=True, name='MediaIndexer').start()

    def drain(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'items':
                    self.busy = False
                    self.items = value
                    self.render()
                elif kind == 'ocr':
                    self.ocr_busy = False
                    stats = value.get('stats', {})
                    engines = ', '.join(value.get('engines', [])) or 'local Windows OCR / cached'
                    self.ocr_summary = (f"OCR: {stats.get('screenshots', 0)} screenshots, "
                                        f"{stats.get('failed', 0)} failed | {engines}")
                    self.render()
                elif kind == 'thumbnail':
                    path, image = value
                    label = self.thumb_labels.get(path)
                    if label is not None and label.winfo_exists():
                        photo = ImageTk.PhotoImage(image)
                        self.photos[path] = photo
                        label.config(image=photo, text='')
                elif kind == 'preview':
                    path, image = value
                    if self.path.get() == path:
                        self._preview_source = image
                        self._preview_size = None
                        self.fit_preview()
                else:
                    self.busy = False
                    self.ocr_busy = False
                    self.status.set(value)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self.drain)

    def periodic(self):
        if self.winfo_viewable():
            self.refresh()
        self.after(30000, self.periodic)

    def on_show(self, event):
        if event.widget is self:
            self.after_idle(self.render)
            self.refresh()

    def resize_grid(self, event):
        self.canvas.itemconfigure(self.grid_window, width=event.width)
        columns = max(1, event.width // 215)
        if columns != self._columns:
            self._columns = columns
            if self._layout_after is not None:
                self.after_cancel(self._layout_after)
            self._layout_after = self.after(120, self.render)

    def schedule_preview_fit(self, event=None):
        if self._preview_resize is not None:
            self.after_cancel(self._preview_resize)
        self._preview_resize = self.after(100, self.fit_preview)

    def fit_preview(self):
        self._preview_resize = None
        if self._preview_source is None or not self.preview.winfo_viewable():
            return
        bounds = (max(1, self.preview.winfo_width() - 8), max(1, self.preview.winfo_height() - 8))
        image = self._preview_source.copy()
        image.thumbnail(bounds)
        if image.size == self._preview_size:
            return
        self._preview_size = image.size
        self.preview_photo = ImageTk.PhotoImage(image)
        self.preview.config(image=self.preview_photo, text='')

    def load_thumbnails(self, items):
        def worker():
            for item in items:
                if item.kind != 'Screenshot':
                    continue
                try:
                    with Image.open(item.path) as opened:
                        opened.draft('RGB', (200, 112))
                        image = ImageOps.fit(opened.convert('RGB'), (200, 112), method=Image.Resampling.LANCZOS)
                        self.events.put(('thumbnail', (item.path, image)))
                except (OSError, ValueError):
                    continue

        threading.Thread(target=worker, daemon=True, name='MediaThumbnails').start()

    def render(self, reset=False):
        self._layout_after = None
        if reset:
            self.page = 0
        if not self.winfo_viewable():
            return
        query = self.query.get().casefold()
        try:
            ocr_paths = set(self.ocr.search(query)) if query.strip() else set()
        except (OSError, ValueError):
            ocr_paths = set()
        rows = [item for item in self.items
                if query in (item.game + ' ' + Path(item.path).name).casefold()
                or str(Path(item.path).resolve()) in ocr_paths]
        if self.kind.get() == 'Screenshots':
            rows = [item for item in rows if item.kind == 'Screenshot']
        elif self.kind.get() == 'Recordings':
            rows = [item for item in rows if item.kind != 'Screenshot']
        if self.order.get() == 'Game name':
            rows.sort(key=lambda item: (item.game.casefold(), -item.captured_at))
        else:
            rows.sort(key=lambda item: item.captured_at, reverse=self.order.get() == 'Newest first')
        page_size = 36
        self.page = max(0, min(self.page, (len(rows) - 1) // page_size))
        page_items = rows[self.page * page_size:(self.page + 1) * page_size]
        selected_path = self.visible[self._selected_key].path if self._selected_key in self.visible else None
        for child in self.grid_content.winfo_children():
            child.destroy()
        self.visible.clear()
        self.thumb_labels.clear()
        self.photos.clear()
        self._selected_key = None
        for column in range(self.grid_content.grid_size()[0]):
            self.grid_content.columnconfigure(column, weight=0, minsize=0, uniform='')
        columns = self._columns or max(1, self.canvas.winfo_width() // 215) or 1
        self._columns = columns
        for column in range(columns):
            self.grid_content.columnconfigure(column, weight=1, uniform='media')
        for index, item in enumerate(page_items):
            key = str(index)
            self.visible[key] = item
            if item.path == selected_path:
                self._selected_key = key
            card = ttk.Frame(self.grid_content, style='Card.TFrame', padding=5)
            card.grid(row=index // columns, column=index % columns, sticky='nsew', padx=4, pady=4)
            thumbnail = ttk.Label(card, text='Screenshot loading' if item.kind == 'Screenshot' else '🎬 ' + item.kind,
                                  anchor='center', width=26)
            thumbnail.pack(fill='x', expand=True)
            if item.kind == 'Screenshot':
                self.thumb_labels[item.path] = thumbnail
            name = Path(item.path).name
            title = ttk.Label(card, text=name, wraplength=185, justify='left', style='Card.TLabel')
            title.pack(fill='x')
            metadata = ttk.Label(card, text=f"{item.game}\n{datetime.fromtimestamp(item.captured_at).strftime('%Y-%m-%d %H:%M')}",
                                 wraplength=185, justify='left', style='CardSub.TLabel')
            metadata.pack(fill='x')
            for widget in (card, thumbnail, title, metadata):
                widget.bind('<Button-1>', lambda event, value=key: self.select_key(value))
                widget.bind('<Double-1>', lambda event, value=key: (self.select_key(value), self.act('open')))
        self.load_thumbnails(page_items)
        self.status.set(f'{len(rows)} captures | Page {self.page + 1} of {max(1, (len(rows) + page_size - 1) // page_size)} | {columns} columns | {self.ocr_summary}')

    def selected(self):
        return [self.visible[self._selected_key]] if self._selected_key in self.visible else []

    def select_key(self, key):
        self._selected_key = key
        self.select()

    def select(self, event=None):
        selected = self.selected()
        if not selected:
            return
        item = selected[0]
        self.path.set(item.path)
        self._preview_source = None
        self._preview_size = None
        self.preview.config(image='', text='Loading preview' if item.kind == 'Screenshot' else 'Recording\nUse Open or play to view')
        ocr_text = self.ocr.text_for(item.path, max_chars=700) if item.kind == 'Screenshot' else ''
        detail = f'{item.game}\n{item.source}\n{item.size / 1048576:.1f} MB\n{item.kind}'
        if ocr_text:
            detail += '\n\nOCR text:\n' + ocr_text
        self.detail.config(text=detail)
        if item.kind == 'Screenshot':
            def worker():
                try:
                    with Image.open(item.path) as opened:
                        image = ImageOps.exif_transpose(opened)
                        image.thumbnail((1000, 700))
                        self.events.put(('preview', (item.path, image.copy())))
                except (OSError, ValueError) as exc:
                    self.events.put(('error', str(exc)))

            threading.Thread(target=worker, daemon=True, name='MediaPreview').start()

    def act(self, action):
        selected = self.selected()
        if not selected:
            self.status.set('Select a capture first.')
            return
        try:
            if action == 'path':
                self.clipboard_clear()
                self.clipboard_append('\n'.join(item.path for item in selected))
                self.status.set('Path copied.')
            elif action == 'copy':
                media_library.copy_files([item.path for item in selected])
                self.status.set('File copied. Paste into Explorer or an app that accepts files.')
            else:
                media_library.open_path(selected[0].path, reveal=action == 'reveal')
        except OSError as exc:
            self.status.set(str(exc))

    def turn_page(self, delta):
        self.page += delta
        self.render()

    def add_folder(self):
        path = filedialog.askdirectory(parent=self, title='Add screenshot or recording folder')
        if path:
            game = simpledialog.askstring('Game name', 'Label this capture folder:', parent=self) or Path(path).name
            settings = store.load_settings()
            settings.setdefault('media_folders', []).append({'path': path, 'game': game})
            store.save_settings(settings)
            self.refresh()
