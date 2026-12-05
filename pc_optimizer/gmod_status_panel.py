"""Small GUI view of the independent GMod observer, with no file scans."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tkinter import ttk

from . import media_library, store


def status_text(report, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    try:
        age = (now - datetime.fromisoformat(report['time_utc'])).total_seconds()
        if not 0 <= age <= 90:
            return 'Content observer is stale. Open its report for the last recorded evidence.'
        content = report.get('content', {})
        automatic = report.get('automatic_repair', {})
        return (content.get('summary', 'Waiting for current content evidence.') + '\n'
                + 'Automatic repair: ' + automatic.get('detail', 'Waiting for the observer.')
                + '\nDetection uses engine messages. The screen itself is not inspected.')
    except (KeyError, TypeError, ValueError):
        return 'Content observer status is unavailable. No repair success is assumed.'


class ContentStatus(ttk.LabelFrame):
    def __init__(self, parent):
        super().__init__(parent, text='Live GMod content and error checks', padding=6)
        self.label = ttk.Label(self, text='Reading current diagnostics...', wraplength=900, justify='left')
        self.label.pack(anchor='w', fill='x')
        ttk.Button(self, text='Open missing content and repair report', command=self.open_report).pack(anchor='w', pady=3)
        ttk.Button(self, text='Open loading and hang evidence', command=self.open_loading_report).pack(anchor='w', pady=3)
        self.timer = None
        self.bind('<Destroy>', self.destroyed, add='+')
        self.refresh()

    def refresh(self):
        try:
            path = store.DATA_DIR/'gmod-watch/latest.json'
            if path.stat().st_size > 128 * 1024:
                raise ValueError('Report exceeds limit')
            message = status_text(json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            message = 'Content observer has not supplied a readable report yet.'
        self.label.configure(text=message)
        self.timer = self.after(5000, self.refresh)

    def open_report(self):
        path = store.DATA_DIR/'gmod-watch/latest.html'
        if path.is_file():
            media_library.open_path(path)
        else:
            self.label.configure(text='The observer has not produced a report yet.')

    def destroyed(self, event):
        if event.widget is self and self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def open_loading_report(self):
        path = store.DATA_DIR/'game-health/latest.html'
        if path.is_file():
            media_library.open_path(path)
        else:
            self.label.configure(text='No loading report has been recorded yet. The observer saves one after a sustained hang or recovery.')


def add_content_status(parent):
    panel = ContentStatus(parent)
    panel.pack(fill='x', pady=5)
    return panel
