import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler, FileMovedEvent
from watchdog.observers import Observer

from . import library
from .hub import hub

log = logging.getLogger("djcrate.watcher")
SUPPORTED = library.SUPPORTED_EXTENSIONS


_RECENT_EVENTS: dict[str, float] = {}
_COOLDOWN_SECONDS = 15.0


def _should_skip_event(path_str: str) -> bool:
    import time
    now = time.monotonic()
    last = _RECENT_EVENTS.get(path_str, 0.0)
    if now - last < _COOLDOWN_SECONDS:
        return True
    _RECENT_EVENTS[path_str] = now
    # Limpa entradas antigas
    if len(_RECENT_EVENTS) > 500:
        cutoff = now - _COOLDOWN_SECONDS
        for k in [k for k, v in _RECENT_EVENTS.items() if v < cutoff]:
            _RECENT_EVENTS.pop(k, None)
    return False


class LibraryWatcher:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._observer: Observer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._scheduled: dict[str, object] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._tokens: dict[str, object] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="library-watch")

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            if self._observer and self._observer.is_alive():
                self._loop = loop
                self._running = True
                self.refresh_roots()
                return
            self._loop = loop
            self._running = True
            observer = Observer()
            self._observer = observer
            observer.start()
        self.refresh_roots()

    def stop(self) -> None:
        with self._lock:
            observer = self._observer
            self._observer = None
            self._running = False
            timers = list(self._timers.values())
            self._timers.clear()
            self._tokens.clear()
            self._scheduled.clear()
        for timer in timers:
            timer.cancel()
        if observer:
            observer.stop()
            observer.join(timeout=5)

    def refresh_roots(self) -> None:
        with self._lock:
            observer = self._observer
            if observer is None:
                return
            try:
                with library.closing(library.connect()) as conn:
                    roots = [str(Path(row["path"]).resolve()) for row in conn.execute("SELECT path FROM roots")]
            except Exception:
                log.exception("Não foi possível carregar as pastas da biblioteca para monitoramento.")
                return
            desired = {os.path.normcase(path): path for path in roots if os.path.isdir(path)}
            for key, watch in list(self._scheduled.items()):
                if key not in desired:
                    try:
                        observer.unschedule(watch)
                    except (KeyError, RuntimeError):
                        log.debug("Pasta monitorada já removida: %s", key)
                    self._scheduled.pop(key, None)
            for key, path in desired.items():
                if key in self._scheduled:
                    continue
                try:
                    self._scheduled[key] = observer.schedule(_Handler(self), path, recursive=True)
                except OSError:
                    log.exception("Não foi possível monitorar %s.", path)

    def _queue(self, raw_path: str) -> None:
        path = Path(raw_path)
        if path.suffix.lower() not in SUPPORTED:
            return
        key = os.path.normcase(os.path.abspath(raw_path))
        with self._lock:
            if not self._running:
                return
            old = self._timers.pop(key, None)
            if old:
                old.cancel()
            token = object()
            self._tokens[key] = token
            timer = threading.Timer(1.5, self._process_when_stable, args=(key, path, token))
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _process_when_stable(self, key: str, path: Path, token: object) -> None:
        submitted = False
        try:
            previous = None
            stable_count = 0
            for _ in range(60):
                with self._lock:
                    if not self._running or self._tokens.get(key) is not token:
                        return
                try:
                    stat = path.stat()
                    current = (stat.st_size, stat.st_mtime_ns)
                except OSError:
                    return
                stable_count = stable_count + 1 if current == previous else 0
                if stable_count >= 2 and current[0] > 0:
                    with self._lock:
                        if self._running and self._tokens.get(key) is token:
                            self._timers.pop(key, None)
                            self._executor.submit(self._index_and_publish, key, path, token)
                            submitted = True
                    return
                previous = current
                time.sleep(0.5)
            log.warning("Ignorando arquivo que não estabilizou após 30 s: %s", path)
        finally:
            if not submitted:
                with self._lock:
                    if self._tokens.get(key) is token:
                        self._tokens.pop(key, None)
                        self._timers.pop(key, None)

    def _index_and_publish(self, key: str, path: Path, token: object) -> None:
        try:
            unchanged = False
            try:
                stat = path.stat()
                with library.closing(library.connect()) as conn:
                    existing = conn.execute(
                        "SELECT file_size,file_mtime FROM tracks WHERE path=?",
                        (str(path),),
                    ).fetchone()
                unchanged = bool(
                    existing
                    and existing["file_size"] == stat.st_size
                    and existing["file_mtime"] == stat.st_mtime
                )
            except OSError:
                return
            if library.index_files([str(path)]) != 1:
                return
            track_id = library.track_id_for(str(path))
            if not unchanged:
                from .analyzer import analyze_track
                analyze_track(track_id)
            with library.closing(library.connect()) as conn:
                row = conn.execute(
                    "SELECT title,artist,genre_normalized,bpm FROM tracks WHERE id=?", (track_id,)
                ).fetchone()
            if row:
                self._publish({
                    "type": "track_indexed", "job_id": None, "track_id": track_id,
                    "title": row["title"] or path.stem, "artist": row["artist"] or "",
                    "genre": row["genre_normalized"] or "Outros", "bpm": row["bpm"],
                })
        except Exception:
            log.exception("Falha ao indexar automaticamente %s.", path)
        finally:
            with self._lock:
                if self._tokens.get(key) is token:
                    self._tokens.pop(key, None)
                    self._timers.pop(key, None)

    def _publish(self, payload: dict) -> None:
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(hub.broadcast_json(payload), loop)


class _Handler(FileSystemEventHandler):
    def __init__(self, owner: LibraryWatcher) -> None:
        self.owner = owner

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.owner._queue(event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self.owner._queue(event.src_path)

    def on_moved(self, event: FileMovedEvent) -> None:
        if not event.is_directory:
            self.owner._queue(event.dest_path)


watcher = LibraryWatcher()
