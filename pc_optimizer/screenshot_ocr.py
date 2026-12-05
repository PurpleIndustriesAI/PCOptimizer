"""Private, incremental screenshot OCR and SQLite full-text search.

Windows.Media.Ocr is the default local engine. Existing EasyOCR models can use a
CUDA GPU, but models are never downloaded silently and images never leave the PC.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple


_WINDOWS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] > $null
[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime] > $null
function Await($Async, $Type) {
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() |
        Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } |
        Select-Object -First 1
    $task = $method.MakeGenericMethod($Type).Invoke($null, @($Async))
    $task.Wait()
    return $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:PCOPT_OCR_PATH)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'No Windows OCR language is installed.' }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::Out.Write($result.Text)
$stream.Dispose()
"""


class LocalOCREngine:
    """Select an installed local engine without network access or model downloads."""

    def __init__(self, prefer_gpu: bool = True):
        self.prefer_gpu = prefer_gpu
        self._reader = None
        self._reader_attempted = False

    def _easyocr_models_ready(self) -> bool:
        model_dir = Path.home() / ".EasyOCR" / "model"
        return (model_dir / "craft_mlt_25k.pth").is_file() and (model_dir / "english_g2.pth").is_file()

    def _easyocr(self):
        if self._reader_attempted:
            return self._reader
        self._reader_attempted = True
        if not self._easyocr_models_ready():
            return None
        try:
            import easyocr
            import torch
            gpu = self.prefer_gpu and torch.cuda.is_available()
            self._reader = easyocr.Reader(["en"], gpu=gpu, verbose=False, download_enabled=False)
        except Exception:
            self._reader = None
        return self._reader

    def recognize(self, path: Path) -> Tuple[str, str]:
        path = Path(path).resolve()
        reader = self._easyocr()
        if reader is not None:
            result = reader.readtext(str(path), detail=0, paragraph=True)
            import torch
            device = "GPU" if self.prefer_gpu and torch.cuda.is_available() else "CPU"
            return "\n".join(str(row) for row in result).strip(), f"EasyOCR {device} (local)"
        if sys.platform != "win32":
            raise RuntimeError("No local OCR engine is available.")
        prepared = self._prepare(path)
        try:
            env = os.environ.copy()
            env["PCOPT_OCR_PATH"] = str(prepared)
            result = subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_OCR_SCRIPT],
                capture_output=True, timeout=60, check=False, env=env,
                creationflags=0x08000000,
            )
            if result.returncode:
                error = result.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(error[-1200:] or "Windows OCR failed")
            return result.stdout.decode("utf-8-sig", errors="replace").strip(), "Windows.Media.Ocr (local)"
        finally:
            try:
                prepared.unlink()
            except OSError:
                pass

    @staticmethod
    def _prepare(path: Path) -> Path:
        from PIL import Image, ImageOps
        with Image.open(path) as source:
            if source.width * source.height > 80_000_000:
                raise ValueError("Screenshot exceeds the 80-megapixel OCR safety limit")
            image = ImageOps.exif_transpose(source).convert("RGB")
            if image.width < 1200:
                scale = min(2.0, 1200 / max(1, image.width))
                image = image.resize((int(image.width * scale), int(image.height * scale)))
            image.thumbnail((2500, 2500))
            handle = tempfile.NamedTemporaryFile(prefix="pcopt-ocr-", suffix=".png", delete=False)
            try:
                image.save(handle, format="PNG", optimize=False)
            finally:
                handle.close()
            return Path(handle.name)


class ScreenshotIndex:
    """Incremental FTS5 index; changed files are reprocessed, unchanged files skipped."""

    def __init__(self, database: Path, engine: Optional[LocalOCREngine] = None):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.engine = engine or LocalOCREngine()
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(str(self.database), timeout=15)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def _initialize(self):
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS screenshot_meta ("
                       "path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,"
                       "engine TEXT NOT NULL, updated_at REAL NOT NULL, error TEXT)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS screenshot_text USING fts5("
                       "path UNINDEXED, text, tokenize='unicode61')")

    @staticmethod
    def _signature(path: Path) -> Tuple[int, int]:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns

    def index_items(self, items: Iterable[Any], max_new: int = 20) -> Dict[str, Any]:
        indexed = skipped = failed = 0
        engines = set()
        for item in items:
            if indexed >= max_new:
                break
            if getattr(item, "kind", "") != "Screenshot":
                continue
            path = Path(item.path)
            try:
                if path.stat().st_size > 40 * 1024 * 1024:
                    raise ValueError("Screenshot exceeds the 40 MiB OCR safety limit")
                size, mtime_ns = self._signature(path)
                key = str(path.resolve())
                with self._connect() as db:
                    row = db.execute("SELECT size,mtime_ns FROM screenshot_meta WHERE path=?", (key,)).fetchone()
                if row == (size, mtime_ns):
                    skipped += 1
                    continue
                text, engine = self.engine.recognize(path)
                error = None
                indexed += 1
                engines.add(engine)
            except Exception as exc:
                text, engine, error = "", "unavailable", str(exc)[:500]
                key = str(path.resolve())
                size, mtime_ns = self._signature(path)
                failed += 1
                indexed += 1
            with self._connect() as db:
                db.execute("INSERT OR REPLACE INTO screenshot_meta VALUES (?,?,?,?,?,?)",
                           (key, size, mtime_ns, engine, time.time(), error))
                db.execute("DELETE FROM screenshot_text WHERE path=?", (key,))
                db.execute("INSERT INTO screenshot_text(path,text) VALUES (?,?)", (key, text))
        return {"indexed": indexed, "unchanged": skipped, "failed": failed,
                "engines": sorted(engines), "stats": self.stats()}

    def search(self, query: str, limit: int = 500) -> List[str]:
        tokens = re.findall(r"[^\W_]+", query.casefold(), flags=re.UNICODE)[:12]
        if not tokens:
            return []
        expression = " AND ".join('"' + token.replace('"', '""') + '"*' for token in tokens)
        with self._connect() as db:
            rows = db.execute("SELECT path FROM screenshot_text WHERE screenshot_text MATCH ? LIMIT ?",
                              (expression, max(1, min(limit, 5000)))).fetchall()
        return [row[0] for row in rows]

    def text_for(self, path: Path, max_chars: int = 5000) -> str:
        with self._connect() as db:
            row = db.execute("SELECT text FROM screenshot_text WHERE path=?", (str(Path(path).resolve()),)).fetchone()
        return (row[0] if row else "")[:max_chars]

    def stats(self) -> Dict[str, int]:
        with self._connect() as db:
            total = db.execute("SELECT COUNT(*) FROM screenshot_meta").fetchone()[0]
            failed = db.execute("SELECT COUNT(*) FROM screenshot_meta WHERE error IS NOT NULL").fetchone()[0]
        return {"screenshots": total, "failed": failed}
