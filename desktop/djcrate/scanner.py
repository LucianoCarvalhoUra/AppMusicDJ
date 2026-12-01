import asyncio
import logging
import os
import re
import threading
import time
import unicodedata
from pathlib import Path

from mutagen import File as MutagenFile

from . import config, library
from .hub import hub

log = logging.getLogger("djcrate.scanner")

SUPPORTED_EXTENSIONS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg"}
SCAN_LOCK = threading.Lock()

GENRE_MAP = {
    "Samba": ["samba", "samba raiz", "samba enredo", "samba-enredo", "samba rock", "samba-rock", "partido alto", "samba de roda", "pagode samba"],
    "Axé": ["axe", "axe music", "bahia", "carnaval", "micareta", "trio eletrico", "banda eva", "chiclete"],
    "Pagode": ["pagode", "pagode 90", "pagode anos 90", "pagode romantico", "pagode de mesa", "pagode baiano", "swingueira"],
    "MPB": ["mpb", "musica popular brasileira", "bossa", "bossa nova", "tropicalia", "nova mpb"],
    "Sertanejo": ["sertanejo", "sertanejo universitario", "modao", "arrocha", "feminejo"],
    "Forró": ["forro", "piseiro", "pisadinha", "xote", "baiao", "forro pe de serra", "forro eletronico"],
    "Funk": ["funk", "funk carioca", "funk melody", "mandelao", "funk 150", "funk ostentacao"],
    "Pop/Rock": ["pop", "pop rock", "rock", "rock nacional", "indie"],
    "Eletrônica": ["house", "deep house", "tech house", "eletronica", "electronic", "edm", "dance", "disco"],
}


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch)).lower()
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    return re.sub(r"\s+", " ", value)


def normalize_genre(raw: str) -> str:
    raw_norm = normalize_text(raw)
    if not raw_norm:
        return "Outros"
    tokens = re.split(r"[/;,]", raw_norm)
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        for genre, aliases in GENRE_MAP.items():
            for alias in aliases:
                if normalize_text(alias) == token or normalize_text(alias) in token:
                    return genre
    return "Outros"


def infer_genre_from_folders(path: Path, root: Path, artist: str = "", album: str = "") -> str:
    artist_hints = {
        "metallica": "Heavy Metal",
        "iron maiden": "Heavy Metal",
        "black sabbath": "Heavy Metal",
        "ac/dc": "Pop/Rock",
        "guns n roses": "Pop/Rock",
        "queen": "Pop/Rock",
        "pink floyd": "Pop/Rock",
        "nirvana": "Pop/Rock",
        "linkin park": "Pop/Rock",
    }
    haystack = normalize_text(f"{artist} {album} {path}")
    for artist_name, genre in artist_hints.items():
        if normalize_text(artist_name) in haystack:
            return genre
    current = path.parent
    while True:
        result = normalize_genre(current.name)
        if result != "Outros":
            return result
        if current == root or root not in current.parents:
            break
        current = current.parent
    return "Outros"


def read_metadata(path: Path) -> dict:
    title = path.stem
    artist = "Desconhecido"
    album = ""
    genre_raw = ""
    duration = 0.0
    bpm = None
    try:
        audio = MutagenFile(path, easy=True)
        if audio:
            def first(key):
                values = audio.get(key) if hasattr(audio, "get") else None
                if not values:
                    return ""
                value = values[0] if isinstance(values, (list, tuple)) else values
                return str(value).strip()
            title = first("title") or title
            artist = first("artist") or artist
            album = first("album") or ""
            genre_raw = first("genre")
            raw_bpm = first("bpm")
            if raw_bpm:
                try:
                    candidate = float(str(raw_bpm).replace(",", "."))
                    if 60 <= candidate <= 200:
                        bpm = candidate
                except ValueError:
                    pass
            duration = float(getattr(getattr(audio, "info", None), "length", 0) or 0)
    except Exception as exc:
        log.debug("Falha lendo metadados de %s: %s", path, exc)
    return {"title": title, "artist": artist, "album": album, "genre_raw": genre_raw,
            "duration_sec": duration, "bpm": bpm}


def broadcast(payload: dict) -> None:
    try:
        asyncio.run(hub.broadcast_json(payload))
    except Exception:
        pass


def scan_all(root_ids=None) -> dict:
    if not SCAN_LOCK.acquire(blocking=False):
        return {"already_running": True}
    try:
        broadcast({"type": "scan_progress", "status": "scanning", "processed": 0, "total": 0,
                   "current_file": "", "message": "Iniciando varredura..."})
        with library.closing(library.connect()) as conn:
            roots = conn.execute("SELECT * FROM roots").fetchall()
            if root_ids:
                marks = ",".join("?" for _ in root_ids)
                roots = conn.execute(f"SELECT * FROM roots WHERE id IN ({marks})", root_ids).fetchall()

            pending = []
            seen = {}
            for root in roots:
                root_path = Path(root["path"])
                if not root_path.is_dir():
                    continue
                seen[root["id"]] = set()
                for dirpath, dirnames, filenames in os.walk(root_path):
                    dirnames[:] = [d for d in dirnames if d not in {"$RECYCLE.BIN", "System Volume Information"}
                                   and not d.startswith(".")]
                    for filename in filenames:
                        path = Path(dirpath) / filename
                        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                            continue
                        try:
                            stat = path.stat()
                        except OSError:
                            continue
                        path_text = str(path)
                        seen[root["id"]].add(library.norm_key(path_text))
                        existing = conn.execute(
                            "SELECT file_size, file_mtime, manual_override, genre_normalized "
                            "FROM tracks WHERE file_path=? OR path=?",
                            (path_text, path_text),
                        ).fetchone()
                        if existing and existing["file_size"] == stat.st_size and existing["file_mtime"] == stat.st_mtime:
                            continue
                        pending.append((root, path, stat))

            total = len(pending)
            processed = 0
            last_broadcast = 0.0
            for root, path, stat in pending:
                processed += 1
                if processed % 5 == 0 or time.monotonic() - last_broadcast >= 0.3:
                    broadcast({"type": "scan_progress", "status": "scanning", "processed": processed,
                               "total": total, "current_file": path.name, "message": "Lendo metadados..."})
                    last_broadcast = time.monotonic()

                meta = read_metadata(path)
                manual = conn.execute(
                    "SELECT manual_override, genre_normalized FROM tracks WHERE file_path=? OR path=?",
                    (str(path), str(path)),
                ).fetchone()
                if manual and manual["manual_override"] == 1:
                    normalized = manual["genre_normalized"]
                else:
                    normalized = normalize_genre(meta["genre_raw"])
                    if normalized == "Outros":
                        normalized = infer_genre_from_folders(
                            path,
                            Path(root["path"]),
                            meta["artist"],
                            meta["album"],
                        )

                track_id = library.track_id_for(str(path))
                existing = conn.execute(
                    "SELECT file_size,file_mtime FROM tracks WHERE path=?",
                    (str(path),),
                ).fetchone()
                unchanged = bool(
                    existing
                    and existing["file_size"] == stat.st_size
                    and existing["file_mtime"] == stat.st_mtime
                )
                conn.execute(
                    """
                    INSERT INTO tracks (id,path,root_id,storage_type,title,artist,album,genre,year,bpm,duration,
                        bitrate,size,mtime,indexed_at,search,downloaded,file_path,file_size,file_mtime,
                        genre_raw,genre_normalized,duration_sec,analyzed_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)
                    ON CONFLICT(path) DO UPDATE SET title=excluded.title,artist=excluded.artist,
                        album=excluded.album,genre=excluded.genre,
                        bpm=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                 THEN tracks.bpm ELSE excluded.bpm END,
                        duration=excluded.duration,size=excluded.size,mtime=excluded.mtime,
                        indexed_at=excluded.indexed_at,file_path=excluded.file_path,file_size=excluded.file_size,
                        file_mtime=excluded.file_mtime,genre_raw=excluded.genre_raw,
                        genre_normalized=CASE WHEN tracks.manual_override=1 THEN tracks.genre_normalized ELSE excluded.genre_normalized END,
                        duration_sec=excluded.duration_sec,
                        analyzed_at=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                         THEN tracks.analyzed_at ELSE NULL END,
                        camelot_key=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                         THEN tracks.camelot_key ELSE NULL END,
                        musical_key=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                         THEN tracks.musical_key ELSE NULL END,
                        waveform_json=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                           THEN tracks.waveform_json ELSE NULL END,
                        lufs_true_peak=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                            THEN tracks.lufs_true_peak ELSE NULL END,
                        replaygain_track_gain=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                                   THEN tracks.replaygain_track_gain ELSE NULL END,
                        replaygain_track_peak=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                                   THEN tracks.replaygain_track_peak ELSE NULL END,
                        lufs_integrated=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                             THEN tracks.lufs_integrated ELSE NULL END,
                        dynamic_range=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                           THEN tracks.dynamic_range ELSE NULL END,
                        rms_db=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                    THEN tracks.rms_db ELSE NULL END,
                        energy_score=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                          THEN tracks.energy_score ELSE NULL END,
                        cutoff_khz=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                        THEN tracks.cutoff_khz ELSE NULL END,
                        is_transcoded=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                                           THEN tracks.is_transcoded ELSE 0 END
                    """,
                    (track_id, str(path), root["id"], "local", meta["title"], meta["artist"], meta["album"],
                     meta["genre_raw"], "", meta["bpm"], meta["duration_sec"], 0, stat.st_size,
                     stat.st_mtime, time.time(),
                     library.normalize_text(f"{meta['title']} {meta['artist']} {meta['album']} {normalized}"),
                     0, str(path), stat.st_size, stat.st_mtime, meta["genre_raw"], normalized,
                     meta["duration_sec"]),
                )
                if not unchanged:
                    conn.execute("DELETE FROM track_cues WHERE track_id=?", (track_id,))

            # Remove orphans for each scanned root
            removed = 0
            for root in roots:
                seen_paths = seen.get(root["id"], set())
                rows = conn.execute("SELECT path FROM tracks WHERE root_id=?", (root["id"],)).fetchall()
                stale = [row["path"] for row in rows if library.norm_key(row["path"]) not in seen_paths]
                if stale:
                    marks = ",".join("?" for _ in stale)
                    conn.execute(f"DELETE FROM tracks WHERE path IN ({marks})", stale)
                    removed += len(stale)
                conn.execute("UPDATE library_folders SET track_count=?, last_scanned_at=datetime('now') "
                             "WHERE path=?", (len(seen_paths), root["path"]))
                conn.execute("UPDATE roots SET last_scan=?, last_scan_complete=1 WHERE id=?",
                             (time.time(), root["id"]))
            conn.commit()
        broadcast({"type": "scan_progress", "status": "done", "processed": total, "total": total,
                   "current_file": "", "message": f"Varredura concluída. {removed} órfãos removidos."})
        return {"processed": len(pending), "removed": removed}
    except Exception as exc:
        log.exception("Falha na varredura")
        broadcast({"type": "scan_progress", "status": "error", "processed": 0, "total": 0,
                   "current_file": "", "message": str(exc)})
        return {"error": str(exc)}
    finally:
        SCAN_LOCK.release()
