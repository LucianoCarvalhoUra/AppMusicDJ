"""Biblioteca: Ã­ndice SQLite das mÃºsicas, varredura, busca e aÃ§Ãµes (antigo ms-storage)."""
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Callable, Iterator, Optional

from fastapi import APIRouter, HTTPException, Query
from mutagen import File as MutagenFile
from pydantic import BaseModel

from . import config, dialogs

log = logging.getLogger("djcrate.library")
router = APIRouter(prefix="/api/library", tags=["library"])

SUPPORTED_EXTENSIONS = {".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".aiff"}
STORAGE_TYPES = ("local", "gdrive", "dropbox", "icloud")
SKIP_DIR_PREFIXES = (".", "_work_", "$")
SKIP_DIR_NAMES = {"system volume information", "node_modules"}

SLOW_THRESHOLD_SECONDS = 60       # acima disso (estimado), a tela pede a escolha completa/parcial
ESTIMATE_TIME_BUDGET = 8.0        # tempo mÃ¡ximo gasto sÃ³ contando arquivos
ESTIMATE_MAX_FILES = 250_000      # limite da contagem (acima disso a estimativa Ã© "mais de N")
READ_WORKERS = 4                  # threads lendo tags em paralelo
READ_CHUNK = 64
RATE_LOCAL = 80.0                 # arquivos/segundo (estimativa) em disco local
RATE_CLOUD = 15.0                 # arquivos/segundo (estimativa) em pastas de nuvem
INDEX_PATH_MAX_FILES = 2000


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def norm_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def normalize_text(text: str) -> str:
    """MinÃºsculas e sem acentos: 'AxÃ©' casa com 'axe'."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


GENERIC_GENRE_TAGS = {"music", "musica", "m?sica", "audio", "video"}
GENRE_ALIASES = (
    ("Heavy Metal", ("heavy metal", "metal")),
    ("Samba", ("samba",)),
    ("Axé", ("axe",)),
    ("Pagode", ("pagode",)),
    ("MPB", ("mpb", "musica popular brasileira", "brazilian popular music", "bossa nova", "bossa")),
    ("Sertanejo", ("sertanejo", "arrocha", "modao")),
    ("Forró", ("forro", "piseiro", "xote", "baiao")),
    ("Funk", ("funk",)),
    ("Pop/Rock", ("pop rock", "pop", "rock")),
    ("Eletrônica", ("eletronica", "electronic", "edm", "house", "techno", "trance", "dance", "disco")),
)


def normalize_genre(raw_genre: str) -> str:
    raw = (raw_genre or "").strip()
    normalized = re.sub(r"[^a-z0-9]+", " ", normalize_text(raw)).strip()
    if not normalized or normalized in GENERIC_GENRE_TAGS or normalized == "sem genero":
        return "Outros"
    for genre, aliases in GENRE_ALIASES:
        for alias in aliases:
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", normalized):
                return genre
    return raw


def resolved_track_genre(raw_genre: str, current_genre: str, artist: str, album: str, path: str) -> str:
    raw = (raw_genre or "").strip()
    if raw and normalize_text(raw) not in GENERIC_GENRE_TAGS:
        return normalize_genre(raw)
    current = (current_genre or "").strip()
    if current and normalize_text(current) != "outros":
        return normalize_genre(current)
    inferred = infer_genre(Path(path), artist, album)
    return normalize_genre(inferred) if inferred else "Outros"


def like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def guess_storage_type(path: str) -> str:
    lowered = path.lower()
    if "dropbox" in lowered:
        return "dropbox"
    if "icloud" in lowered:
        return "icloud"
    if "google drive" in lowered or "googledrive" in lowered or "gdrive" in lowered or "meu drive" in lowered:
        return "gdrive"
    return "local"


def track_id_for(path: str) -> str:
    return hashlib.md5(norm_key(path).encode("utf-8", "ignore")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Banco de dados
# ---------------------------------------------------------------------------
def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS roots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE NOT NULL,
                storage_type TEXT NOT NULL,
                label TEXT,
                last_scan REAL,
                last_scan_complete INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS tracks (
                id TEXT PRIMARY KEY,
                path TEXT UNIQUE NOT NULL,
                root_id INTEGER,
                storage_type TEXT NOT NULL,
                title TEXT,
                artist TEXT,
                album TEXT,
                genre TEXT,
                year TEXT,
                bpm REAL,
                duration REAL,
                bitrate INTEGER,
                size INTEGER,
                mtime REAL,
                indexed_at REAL,
                search TEXT,
                downloaded INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_tracks_source ON tracks(storage_type);
            CREATE INDEX IF NOT EXISTS idx_tracks_genre ON tracks(genre);
            CREATE INDEX IF NOT EXISTS idx_tracks_root ON tracks(root_id);

            CREATE TABLE IF NOT EXISTS library_folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_scanned_at TEXT,
                track_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                profile TEXT NOT NULL,
                genres_json TEXT NOT NULL,
                target_minutes INTEGER NOT NULL,
                total_duration_sec REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS playlist_tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                track_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                phase TEXT NOT NULL,
                locked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS track_cues (
                track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
                slot INTEGER NOT NULL,
                label TEXT NOT NULL,
                position_ms INTEGER NOT NULL,
                color TEXT NOT NULL,
                PRIMARY KEY (track_id, slot)
            );
            CREATE TABLE IF NOT EXISTS smart_crates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                color TEXT NOT NULL DEFAULT '#10B981',
                rules_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Bancos criados pela versÃ£o anterior (ms-storage) nÃ£o tinham a coluna "downloaded"
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tracks)")}
        if "downloaded" not in columns:
            conn.execute("ALTER TABLE tracks ADD COLUMN downloaded INTEGER DEFAULT 0")
        compatibility_columns = {
            "file_path": "TEXT",
            "file_size": "INTEGER",
            "file_mtime": "REAL",
            "genre_raw": "TEXT DEFAULT ''",
            "genre_normalized": "TEXT NOT NULL DEFAULT 'Outros'",
            "duration_sec": "REAL NOT NULL DEFAULT 0",
            "lufs_integrated": "REAL",
            "dynamic_range": "REAL",
            "rms_db": "REAL",
            "energy_score": "INTEGER",
            "manual_override": "INTEGER NOT NULL DEFAULT 0",
            "analyzed_at": "TEXT",
            "camelot_key": "TEXT",
            "musical_key": "TEXT",
            "waveform_json": ("TEXT" or _generate_waveform_ffmpeg(p)),
            "lufs_true_peak": "REAL",
            "replaygain_track_gain": "REAL",
            "replaygain_track_peak": "REAL",
            "cutoff_khz": "REAL",
            "is_transcoded": "INTEGER NOT NULL DEFAULT 0",
            "cover_art_path": "TEXT",
        }
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tracks)")}
        for name, declaration in compatibility_columns.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE tracks ADD COLUMN {name} {declaration}")
        conn.execute(
            "UPDATE tracks SET file_path=COALESCE(file_path, path), "
            "file_size=COALESCE(file_size, size, 0), "
            "file_mtime=COALESCE(file_mtime, mtime, 0), "
            "genre_raw=COALESCE(genre_raw, genre, '') "
            "WHERE file_path IS NULL OR file_path=''"
        )
        conn.execute(
            "UPDATE tracks SET genre_normalized='Outros' "
            "WHERE genre_normalized IS NULL OR genre_normalized=''"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tracks_energy ON tracks(energy_score)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tracks_normalized_genre ON tracks(genre_normalized)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tracks_bpm ON tracks(bpm)")

        has_roots = conn.execute("SELECT COUNT(*) FROM roots").fetchone()[0]
        if not has_roots:
            config.DEFAULT_MUSIC_DIR.mkdir(parents=True, exist_ok=True)
            conn.execute(
                "INSERT INTO roots (path, storage_type, label) VALUES (?, 'local', ?)",
                (str(config.DEFAULT_MUSIC_DIR), "MÃºsicas baixadas"),
            )
        conn.commit()


def select_roots(conn: sqlite3.Connection, root_ids: Optional[list[int]]) -> list[sqlite3.Row]:
    if root_ids:
        marks = ",".join("?" for _ in root_ids)
        return conn.execute(f"SELECT * FROM roots WHERE id IN ({marks}) ORDER BY id", root_ids).fetchall()
    return conn.execute("SELECT * FROM roots ORDER BY id").fetchall()


def load_known(conn: sqlite3.Connection) -> dict[str, tuple[float, int]]:
    return {
        norm_key(row["path"]): (row["mtime"] or 0.0, row["size"] or 0)
        for row in conn.execute("SELECT path, mtime, size FROM tracks")
    }


def root_for_path(conn: sqlite3.Connection, path: str) -> Optional[sqlite3.Row]:
    key = norm_key(path)
    best: Optional[sqlite3.Row] = None
    for root in conn.execute("SELECT * FROM roots"):
        root_key = norm_key(root["path"])
        if key == root_key or key.startswith(root_key.rstrip("\\/") + os.sep):
            if best is None or len(root_key) > len(norm_key(best["path"])):
                best = root
    return best


UPSERT_SQL = """
INSERT INTO tracks (id, path, root_id, storage_type, title, artist, album, genre, year, bpm,
                    duration, bitrate, size, mtime, indexed_at, search, downloaded,
                    file_path, file_size, file_mtime, genre_raw, genre_normalized, duration_sec, analyzed_at)
VALUES (:id, :path, :root_id, :storage_type, :title, :artist, :album, :genre, :year, :bpm,
        :duration, :bitrate, :size, :mtime, :indexed_at, :search, :downloaded,
        :file_path, :file_size, :file_mtime, :genre_raw, :genre_normalized, :duration_sec, NULL)
ON CONFLICT(path) DO UPDATE SET
    root_id=excluded.root_id, storage_type=excluded.storage_type, title=excluded.title,
    artist=excluded.artist, album=excluded.album, genre=excluded.genre, year=excluded.year,
    bpm=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
             THEN tracks.bpm ELSE excluded.bpm END,
    duration=excluded.duration, bitrate=excluded.bitrate, size=excluded.size,
    mtime=excluded.mtime, indexed_at=excluded.indexed_at, search=excluded.search,
    downloaded=MAX(COALESCE(tracks.downloaded, 0), excluded.downloaded),
    file_path=excluded.file_path, file_size=excluded.file_size, file_mtime=excluded.file_mtime,
    genre_raw=excluded.genre_raw,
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
    lufs_integrated=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                         THEN tracks.lufs_integrated ELSE NULL END,
    dynamic_range=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                       THEN tracks.dynamic_range ELSE NULL END,
    rms_db=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                THEN tracks.rms_db ELSE NULL END,
    energy_score=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                      THEN tracks.energy_score ELSE NULL END,
    replaygain_track_gain=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                               THEN tracks.replaygain_track_gain ELSE NULL END,
    replaygain_track_peak=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                               THEN tracks.replaygain_track_peak ELSE NULL END,
    cutoff_khz=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                    THEN tracks.cutoff_khz ELSE NULL END,
    is_transcoded=CASE WHEN tracks.file_size=excluded.file_size AND tracks.file_mtime=excluded.file_mtime
                       THEN tracks.is_transcoded ELSE 0 END
"""


# ---------------------------------------------------------------------------
# Leitura de tags
# ---------------------------------------------------------------------------
def filename_fallback(path: Path) -> tuple[str, str]:
    """Deduz (artista, tÃ­tulo) do nome do arquivo ('01 - Artista - TÃ­tulo' ou 'TÃ­tulo')."""
    stem = re.sub(r"^\d{1,3}\s*[-._)]\s*", "", path.stem)
    parts = stem.split(" - ", 1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return "", stem.strip()


def read_tags(path: Path) -> dict:
    data = {
        "title": "", "artist": "", "album": "", "genre": "", "year": "",
        "bpm": None, "duration": 0.0, "bitrate": 0, "tag_error": False,
    }
    try:
        audio = MutagenFile(path, easy=True)
    except Exception:
        data["tag_error"] = True
        return data
    if audio is None:
        return data

    def first(key: str) -> str:
        try:
            values = audio.get(key)
        except Exception:
            return ""
        if not values:
            return ""
        value = values[0] if isinstance(values, (list, tuple)) else values
        return str(value).strip()

    data["title"] = first("title")
    data["artist"] = first("artist")
    data["album"] = first("album")
    raw_genre = first("genre")
    data["genre"] = "" if raw_genre.lower() in {"music", "m?sica", "musica", "audio", "video"} else raw_genre
    data["year"] = first("date")[:4]

    raw_bpm = first("bpm")
    if raw_bpm:
        try:
            bpm = float(raw_bpm.replace(",", "."))
            if bpm > 0:
                data["bpm"] = round(bpm, 1)
        except ValueError:
            pass

    info = getattr(audio, "info", None)
    if info is not None:
        data["duration"] = float(getattr(info, "length", 0) or 0)
        data["bitrate"] = int((getattr(info, "bitrate", 0) or 0) / 1000)
    return data

GENRE_KEYWORD_HINTS = [
    ("heavy metal", "Heavy Metal"),
    ("metal", "Heavy Metal"),
    ("hard rock", "Hard Rock"),
    ("rock", "Rock"),
    ("mpb", "MPB"),
    ("bossa nova", "MPB"),
    ("samba", "Samba"),
    ("pagode", "Pagode"),
    ("sertanejo", "Sertanejo"),
    ("forró", "Forró"),
    ("forro", "Forró"),
    ("axé", "Axé"),
    ("axe", "Axé"),
    ("funk", "Funk"),
    ("tech house", "Tech House"),
    ("deep house", "Deep House"),
    ("house", "House"),
    ("techno", "Techno"),
    ("eletrônica", "Eletrônica"),
    ("eletronica", "Eletrônica"),
    ("electronic", "Eletrônica"),
    ("edm", "Eletrônica"),
    ("trance", "Trance"),
    ("hip hop", "Hip Hop"),
    ("rap", "Rap"),
    ("trap", "Trap"),
    ("reggae", "Reggae"),
    ("pop", "Pop"),
    ("jazz", "Jazz"),
    ("blues", "Blues"),
]

ARTIST_GENRE_HINTS = {
    "metallica": "Heavy Metal",
    "iron maiden": "Heavy Metal",
    "black sabbath": "Heavy Metal",
    "ac/dc": "Hard Rock",
    "guns n' roses": "Hard Rock",
    "queen": "Rock",
    "pink floyd": "Progressive Rock",
    "nirvana": "Grunge",
    "linkin park": "Rock",
    "red hot chili peppers": "Rock",
    "coldplay": "Pop Rock",
    "u2": "Rock",
    "bon jovi": "Rock",
    "gal costa": "MPB",
    "caetano veloso": "MPB",
    "gilberto gil": "MPB",
    "chico buarque": "MPB",
    "djavan": "MPB",
    "marisa monte": "MPB",
    "seu jorge": "MPB",
    "mart'nália": "Samba",
    "zeca pagodinho": "Samba",
    "jorge aragão": "Samba",
    "fundo de quintal": "Samba",
    "exaltasamba": "Pagode",
    "sorriso maroto": "Pagode",
    "meninos de menos": "Pagode",
    "menos é mais": "Pagode",
    "baco exu do blues": "Rap",
    "emicida": "Rap",
    "racionais": "Rap",
    "criolo": "MPB",
    "alok": "Brazilian Bass",
    "vintage culture": "Tech House",
    "kvsh": "House",
    "daft punk": "Eletrônica",
    "david guetta": "Eletrônica",
    "calvin harris": "Eletrônica",
}


def infer_genre(p: Path, artist: str, album: str) -> str:
    """Infere o gênero pelo álbum/pasta ou por um artista conhecido."""
    folder_name = p.parent.name if p.parent else ""
    haystack = normalize_text(f"{album} {folder_name} {artist}")

    # Prioriza palavras-chave explícitas no nome do álbum ou pasta.
    for kw, genre in GENRE_KEYWORD_HINTS:
        keyword = normalize_text(kw)
        if re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", haystack):
            return genre

    for key, genre in ARTIST_GENRE_HINTS.items():
        if normalize_text(key) in haystack:
            return genre

    return ""

def sync_renamed_tag(p: Path, tags: dict, fb_artist: str, fb_title: str) -> tuple[str, str, str, str]:
    """Sincroniza nome do arquivo, album (pasta pai) e genero com a tag interna."""
    title = fb_title or tags["title"]
    artist = fb_artist or tags["artist"]
    folder_album = p.parent.name.strip() if p.parent and p.parent.name else ""
    album = tags["album"] or folder_album
    genre = tags["genre"] or infer_genre(p, artist, album)

    needs_title = bool(fb_title and fb_title != tags["title"])
    needs_album = bool(not tags["album"] and folder_album)
    needs_genre = bool(genre and genre != tags["genre"])

    if needs_title or needs_album or needs_genre:
        try:
            audio = MutagenFile(p, easy=True)
            if audio is not None:
                if audio.tags is None:
                    audio.add_tags()
                if needs_title:
                    audio.tags["title"] = [fb_title]
                if fb_artist:
                    audio.tags["artist"] = [fb_artist]
                if needs_album:
                    audio.tags["album"] = [folder_album]
                if needs_genre:
                    audio.tags["genre"] = [genre]
                audio.save()
        except Exception as exc:
            log.warning("Falha ao gravar tag em %s: %s", p, exc)

    return artist, title, album, genre


def _generate_waveform_ffmpeg(p: Path, bins: int = 120) -> str:
    """Gera waveform RGB [low, mid, high] rapido via ffmpeg PCM caso analyzer nao retorne dados."""
    import json, shutil, subprocess
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        try:
            from . import tools
            ffmpeg = tools.ffmpeg_exe()
        except Exception:
            ffmpeg = None
    if not ffmpeg:
        return ""
    try:
        cmd = [
            ffmpeg, "-v", "error", "-i", str(p),
            "-ac", "1", "-ar", "8000", "-f", "s16le", "-"
        ]
        raw = subprocess.check_output(cmd, timeout=15)
        if not raw or len(raw) < bins * 2:
            return ""
        import array
        samples = array.array("h")
        samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
        total = len(samples)
        step = max(1, total // bins)
        result = []
        peak_all = 1.0
        raw_bins = []
        for i in range(bins):
            chunk = samples[i * step : (i + 1) * step]
            if not chunk:
                raw_bins.append((0.1, 0.1, 0.1))
                continue
            # Energia geral (low), variacao de primeira diferenca (mid) e segunda diferenca (high)
            rms = (sum(x * x for x in chunk) / len(chunk)) ** 0.5
            d1 = sum(abs(chunk[j] - chunk[j - 1]) for j in range(1, len(chunk))) / max(1, len(chunk) - 1)
            d2 = sum(abs(chunk[j] - 2 * chunk[j - 1] + chunk[j - 2]) for j in range(2, len(chunk))) / max(1, len(chunk) - 2)
            peak_all = max(peak_all, rms, d1 * 0.8, d2 * 0.6)
            raw_bins.append((rms, d1 * 0.8, d2 * 0.6))
        for lo, mi, hi in raw_bins:
            result.append([
                round(min(1.0, max(0.08, lo / peak_all)), 3),
                round(min(1.0, max(0.05, mi / peak_all)), 3),
                round(min(1.0, max(0.04, hi / peak_all)), 3),
            ])
        return json.dumps(result, separators=(",", ":"))
    except Exception:
        return ""


def build_row(path: str, size: int, mtime: float, root_id: Optional[int], storage_type: str) -> dict:
    p = Path(path)
    tags = read_tags(p)
    fb_artist, fb_title = filename_fallback(p)
    artist, title, album, genre = sync_renamed_tag(p, tags, fb_artist, fb_title)
    artist = artist or "Desconhecido"
    return {
        "id": track_id_for(path),
        "path": path,
        "root_id": root_id,
        "storage_type": storage_type,
        "title": title,
        "artist": artist,
        "album": album,
        "genre": genre,
        "year": tags["year"],
        "bpm": tags["bpm"],
        "duration": tags["duration"],
        "bitrate": tags["bitrate"],
        "size": size,
        "mtime": mtime,
        "indexed_at": time.time(),
        "search": normalize_text(f"{title} {artist} {album} {genre} {p.stem}"),
        "downloaded": 0,
        "file_path": path,
        "file_size": size,
        "file_mtime": mtime,
        "genre_raw": genre,
        "genre_normalized": normalize_genre(genre),
        "duration_sec": tags["duration"],
        "_tag_error": tags["tag_error"],
    }


def read_item(item: tuple) -> dict:
    path, size, mtime, root_id, storage_type = item
    try:
        return build_row(path, size, mtime, root_id, storage_type)
    except Exception:
        fb_artist, fb_title = filename_fallback(Path(path))
        return {
            "id": track_id_for(path), "path": path, "root_id": root_id, "storage_type": storage_type,
            "title": fb_title, "artist": fb_artist, "album": "", "genre": "", "year": "", "bpm": None,
            "duration": 0.0, "bitrate": 0, "size": size, "mtime": mtime, "indexed_at": time.time(),
            "search": normalize_text(f"{fb_title} {fb_artist}"), "downloaded": 0,
            "file_path": path, "file_size": size, "file_mtime": mtime,
            "genre_raw": "", "genre_normalized": "Outros", "duration_sec": 0.0,
            "_tag_error": True,
        }


def upsert_rows(conn: sqlite3.Connection, rows: list[dict]) -> None:
    if rows:
        changed_ids = set()
        for row in rows:
            existing = conn.execute(
                "SELECT file_size,file_mtime FROM tracks WHERE path=?",
                (row["path"],),
            ).fetchone()
            if existing is None or existing["file_size"] != row["file_size"] or existing["file_mtime"] != row["file_mtime"]:
                changed_ids.add(row["id"])
        conn.executemany(UPSERT_SQL, rows)
        conn.executemany(
            "DELETE FROM track_cues WHERE track_id=?",
            [(track_id,) for track_id in changed_ids],
        )


def index_files(paths: list[str], downloaded: bool = False) -> int:
    """Indexa arquivos especÃ­ficos (usado logo apÃ³s cada download). Devolve quantos foram gravados."""
    rows: list[dict] = []
    with closing(connect()) as conn:
        for raw in paths:
            p = Path(raw)
            try:
                if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                stat = p.stat()
            except OSError:
                continue
            root = root_for_path(conn, str(p))
            root_id = root["id"] if root else None
            storage_type = root["storage_type"] if root else guess_storage_type(str(p))
            row = read_item((str(p), stat.st_size, stat.st_mtime, root_id, storage_type))
            row.pop("_tag_error", None)
            row["downloaded"] = 1 if downloaded else 0
            row["file_path"] = str(p)
            row["file_size"] = stat.st_size
            row["file_mtime"] = stat.st_mtime
            row["genre_raw"] = row["genre"]
            row["genre_normalized"] = normalize_genre(row["genre"])
            row["duration_sec"] = row["duration"]
            rows.append(row)
        upsert_rows(conn, rows)
        conn.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Percurso de pastas (com limite de profundidade)
# ---------------------------------------------------------------------------
def walk_audio(
    root: Path, max_depth: Optional[int], should_stop: Callable[[], bool] = lambda: False
) -> Iterator[tuple[str, int, float]]:
    """
    Gera (caminho, tamanho, mtime) dos arquivos de Ã¡udio.
    max_depth = quantos nÃ­veis de subpastas descer (0 = sÃ³ a pasta raiz; None = sem limite).
    """
    stack: list[tuple[str, int]] = [(str(root), 0)]
    while stack:
        if should_stop():
            return
        current, depth = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() in SKIP_DIR_NAMES or name.startswith(SKIP_DIR_PREFIXES):
                                continue
                            if max_depth is None or depth < max_depth:
                                stack.append((entry.path, depth + 1))
                        elif (
                            entry.is_file()
                            and os.path.splitext(name)[1].lower() in SUPPORTED_EXTENSIONS
                            and not name.startswith((".tmp_", "._"))
                        ):
                            stat = entry.stat()
                            yield entry.path, stat.st_size, stat.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue


def is_unchanged(known: dict, key: str, size: int, mtime: float) -> bool:
    prev = known.get(key)
    return prev is not None and prev[1] == size and abs(prev[0] - mtime) <= 1.0


# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
class RootCreate(BaseModel):
    path: str
    storage_type: Optional[str] = None
    label: Optional[str] = None


class EstimateRequest(BaseModel):
    root_ids: Optional[list[int]] = None
    max_depth: Optional[int] = None


class ScanRequest(BaseModel):
    root_ids: Optional[list[int]] = None
    max_depth: Optional[int] = None


class IndexPathRequest(BaseModel):
    path: str


class RevealRequest(BaseModel):
    id: str


# ---------------------------------------------------------------------------
# Estimativa (conta arquivos sem ler tags)
# ---------------------------------------------------------------------------
@router.post("/estimate")
def estimate_scan(req: EstimateRequest):
    if req.max_depth is not None and req.max_depth < 0:
        raise HTTPException(status_code=422, detail="O nÃ­vel de subpastas nÃ£o pode ser negativo.")

    with closing(connect()) as conn:
        roots = select_roots(conn, req.root_ids)
        known = load_known(conn)

    if not roots:
        raise HTTPException(status_code=404, detail="Nenhuma pasta cadastrada na biblioteca.")

    budget_each = max(3.0, ESTIMATE_TIME_BUDGET / max(1, len(roots)))
    result_roots: list[dict] = []
    total_files = 0
    total_new = 0
    total_seconds = 0.0
    any_truncated = False

    for root in roots:
        info = {
            "root_id": root["id"], "path": root["path"], "storage_type": root["storage_type"],
            "exists": False, "files": 0, "to_index": 0, "truncated": False, "estimated_seconds": 0,
        }
        root_path = Path(root["path"])
        if root_path.is_dir():
            info["exists"] = True
            deadline = time.monotonic() + budget_each
            files = new = 0
            for path, size, mtime in walk_audio(root_path, req.max_depth):
                files += 1
                if not is_unchanged(known, norm_key(path), size, mtime):
                    new += 1
                if files >= ESTIMATE_MAX_FILES or time.monotonic() > deadline:
                    info["truncated"] = True
                    break
            rate = RATE_LOCAL if root["storage_type"] == "local" else RATE_CLOUD
            info.update(files=files, to_index=new, estimated_seconds=round(new / rate))
        result_roots.append(info)
        total_files += info["files"]
        total_new += info["to_index"]
        total_seconds += info["estimated_seconds"]
        any_truncated = any_truncated or info["truncated"]

    return {
        "roots": result_roots,
        "total_files": total_files,
        "to_index": total_new,
        "truncated": any_truncated,
        "estimated_seconds": round(total_seconds),
        "slow": any_truncated or total_seconds > SLOW_THRESHOLD_SECONDS,
        "max_depth": req.max_depth,
    }


# ---------------------------------------------------------------------------
# Varredura em segundo plano
# ---------------------------------------------------------------------------
ACTIVE_PHASES = {"walking", "reading", "cleanup"}
SCAN_LOCK = threading.Lock()
SCAN_CANCEL = threading.Event()
SCAN_STATE: dict = {"phase": "idle"}


def new_scan_state(max_depth: Optional[int]) -> dict:
    return {
        "scan_id": uuid.uuid4().hex,
        "phase": "walking",
        "message": "Procurando arquivos...",
        "max_depth": max_depth,
        "partial": max_depth is not None,
        "discovered": 0,
        "to_index": 0,
        "indexed": 0,
        "unchanged": 0,
        "failed": 0,
        "removed": 0,
        "current": "",
        "warnings": [],
        "error": "",
        "started_at": time.time(),
        "finished_at": None,
    }


def run_scan(state: dict, root_ids: Optional[list[int]], max_depth: Optional[int]) -> None:
    try:
        with closing(connect()) as conn:
            roots = select_roots(conn, root_ids)
            known = load_known(conn)
            pending: list[tuple] = []
            seen_by_root: dict[int, set[str]] = {}

            # Fase 1: descobrir o que Ã© novo ou mudou
            for root in roots:
                if SCAN_CANCEL.is_set():
                    break
                root_path = Path(root["path"])
                if not root_path.is_dir():
                    state["warnings"].append(f"Pasta indisponÃ­vel (desconectada?): {root['path']}")
                    continue
                seen: set[str] = set()
                seen_by_root[root["id"]] = seen
                for path, size, mtime in walk_audio(root_path, max_depth, SCAN_CANCEL.is_set):
                    key = norm_key(path)
                    seen.add(key)
                    state["discovered"] += 1
                    if is_unchanged(known, key, size, mtime):
                        state["unchanged"] += 1
                    else:
                        pending.append((path, size, mtime, root["id"], root["storage_type"]))
                        state["to_index"] += 1
                    if state["discovered"] % 200 == 0:
                        state["current"] = path

            # Fase 2: ler as tags e gravar no Ã­ndice
            if not SCAN_CANCEL.is_set():
                state["phase"] = "reading"
                state["message"] = "Lendo tags das mÃºsicas..."
                with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
                    for start in range(0, len(pending), READ_CHUNK):
                        if SCAN_CANCEL.is_set():
                            break
                        chunk = pending[start:start + READ_CHUNK]
                        rows = list(pool.map(read_item, chunk))
                        for row in rows:
                            if row.pop("_tag_error", False):
                                state["failed"] += 1
                        upsert_rows(conn, rows)
                        conn.commit()
                        state["indexed"] += len(rows)
                        state["current"] = chunk[-1][0]

            # Fase 3: remover do Ã­ndice o que sumiu (sÃ³ em varredura completa e nÃ£o cancelada)
            if not SCAN_CANCEL.is_set():
                state["phase"] = "cleanup"
                state["message"] = "Finalizando..."
                for root in roots:
                    rid = root["id"]
                    if rid not in seen_by_root:
                        continue
                    if max_depth is None:
                        stored = [r["path"] for r in conn.execute("SELECT path FROM tracks WHERE root_id = ?", (rid,))]
                        stale = [p for p in stored if norm_key(p) not in seen_by_root[rid]]
                        for i in range(0, len(stale), 500):
                            batch = stale[i:i + 500]
                            marks = ",".join("?" for _ in batch)
                            conn.execute(f"DELETE FROM tracks WHERE path IN ({marks})", batch)
                        state["removed"] += len(stale)
                    complete_flag = "1" if max_depth is None else "last_scan_complete"
                    conn.execute(
                        f"UPDATE roots SET last_scan = ?, last_scan_complete = {complete_flag} WHERE id = ?",
                        (time.time(), rid),
                    )
                conn.commit()

        if SCAN_CANCEL.is_set():
            state["phase"] = "cancelled"
            state["message"] = "Varredura cancelada. O que jÃ¡ foi lido continua no Ã­ndice."
        else:
            from .analyzer import start_analysis
            try:
                start_analysis()
            except Exception:
                log.exception("A varredura terminou, mas não foi possível iniciar a análise das faixas.")
                state["warnings"].append("A varredura terminou, mas a análise de áudio não pôde ser iniciada.")
            state["phase"] = "done"
            state["message"] = "Varredura concluída."
    except Exception as exc:
        log.exception("Falha na varredura")
        state["phase"] = "error"
        state["error"] = str(exc)
        state["message"] = "A varredura falhou."
    finally:
        state["finished_at"] = time.time()


@router.post("/scan")
def start_scan(req: ScanRequest):
    global SCAN_STATE
    if req.max_depth is not None and req.max_depth < 0:
        raise HTTPException(status_code=422, detail="O nÃ­vel de subpastas nÃ£o pode ser negativo.")

    with SCAN_LOCK:
        if SCAN_STATE.get("phase") in ACTIVE_PHASES:
            return {"scan_id": SCAN_STATE["scan_id"], "already_running": True}
        SCAN_CANCEL.clear()
        state = new_scan_state(req.max_depth)
        SCAN_STATE = state

    threading.Thread(target=run_scan, args=(state, req.root_ids, req.max_depth), daemon=True).start()
    return {"scan_id": state["scan_id"], "already_running": False}


@router.get("/scan/status")
def scan_status():
    state = dict(SCAN_STATE)
    if state.get("phase") == "idle":
        return state
    end = state.get("finished_at") or time.time()
    state["elapsed"] = round(end - state["started_at"], 1)
    if state["phase"] == "done":
        state["percent"] = 100
    elif state["phase"] in ("reading", "cleanup") and state["to_index"] > 0:
        state["percent"] = min(100, round(state["indexed"] / state["to_index"] * 100))
    else:
        state["percent"] = None
    return state


@router.post("/scan/cancel")
def cancel_scan():
    if SCAN_STATE.get("phase") in ACTIVE_PHASES:
        SCAN_CANCEL.set()
        return {"status": "cancelling"}
    return {"status": "idle"}


# ---------------------------------------------------------------------------
# Pastas da biblioteca
# ---------------------------------------------------------------------------
@router.get("/roots")
def list_roots():
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT r.*, (SELECT COUNT(*) FROM tracks t WHERE t.root_id = r.id) AS track_count "
            "FROM roots r ORDER BY r.id"
        ).fetchall()
    return {
        "roots": [
            {
                "id": r["id"], "path": r["path"], "storage_type": r["storage_type"], "label": r["label"],
                "last_scan": r["last_scan"], "last_scan_complete": bool(r["last_scan_complete"]),
                "track_count": r["track_count"], "exists": os.path.isdir(r["path"]),
            }
            for r in rows
        ]
    }


@router.post("/roots")
def add_root(req: RootCreate):
    raw = (req.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(status_code=422, detail="Informe o caminho da pasta.")
    path = Path(raw).expanduser()
    if not path.is_dir():
        raise HTTPException(status_code=422, detail="Pasta nÃ£o encontrada. Confira o caminho.")

    resolved = str(path.resolve())
    storage_type = req.storage_type if req.storage_type in STORAGE_TYPES else guess_storage_type(resolved)

    with closing(connect()) as conn:
        for existing in conn.execute("SELECT path FROM roots"):
            if norm_key(existing["path"]) == norm_key(resolved):
                raise HTTPException(status_code=409, detail="Essa pasta jÃ¡ estÃ¡ cadastrada.")
        cursor = conn.execute(
            "INSERT INTO roots (path, storage_type, label) VALUES (?, ?, ?)",
            (resolved, storage_type, (req.label or "").strip() or None),
        )
        conn.commit()
        root_id = cursor.lastrowid
    from .watcher import watcher
    watcher.refresh_roots()
    return {"id": root_id, "path": resolved, "storage_type": storage_type}


@router.post("/roots/{root_id}/remove")
def remove_root(root_id: int):
    with closing(connect()) as conn:
        found = conn.execute("SELECT id FROM roots WHERE id = ?", (root_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="Pasta nÃ£o encontrada.")
        removed = conn.execute("DELETE FROM tracks WHERE root_id = ?", (root_id,)).rowcount
        conn.execute("DELETE FROM roots WHERE id = ?", (root_id,))
        conn.commit()
    from .watcher import watcher
    watcher.refresh_roots()
    return {"status": "removed", "tracks_removed": removed}


@router.get("/select-folder")
def select_folder():
    return {"path": dialogs.pick_folder("Selecione a pasta de mÃºsicas")}


# ---------------------------------------------------------------------------
# Abrir a pasta da mÃºsica no Explorador de Arquivos
# ---------------------------------------------------------------------------
@router.post("/reveal")
def reveal_in_explorer(req: RevealRequest):
    """
    Abre o Explorador de Arquivos com a mÃºsica selecionada.
    SÃ³ aceita mÃºsicas que estÃ£o no Ã­ndice (pelo id): nÃ£o executa caminhos arbitrÃ¡rios.
    """
    with closing(connect()) as conn:
        row = conn.execute("SELECT path FROM tracks WHERE id = ?", (req.id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="MÃºsica nÃ£o encontrada no Ã­ndice. Atualize a biblioteca.")
    if not config.IS_WINDOWS:
        raise HTTPException(status_code=501, detail="Abrir a pasta sÃ³ estÃ¡ disponÃ­vel no Windows.")

    path = os.path.normpath(row["path"])
    if '"' in path:
        raise HTTPException(status_code=422, detail="Caminho invÃ¡lido.")

    if os.path.isfile(path):
        # O Explorer devolve cÃ³digo de saÃ­da 1 mesmo quando funciona; por isso nÃ£o checamos o retorno.
        subprocess.Popen(f'explorer /select,"{path}"')
        return {"status": "selected"}

    folder = os.path.dirname(path)
    if os.path.isdir(folder):
        os.startfile(folder)  # type: ignore[attr-defined]
        return {"status": "folder", "warning": "O arquivo nÃ£o existe mais. Abri a pasta dele."}

    raise HTTPException(
        status_code=404,
        detail="Pasta nÃ£o encontrada. Se a mÃºsica estÃ¡ na nuvem, confira se o Drive/Dropbox/iCloud estÃ¡ conectado.",
    )


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------
SORT_OPTIONS = {
    "recent": "mtime DESC",
    "artist": "artist COLLATE NOCASE, title COLLATE NOCASE",
    "title": "title COLLATE NOCASE",
    "genre": "genre COLLATE NOCASE, artist COLLATE NOCASE",
}


def track_to_dict(row: sqlite3.Row) -> dict:
    result = {
        "id": row["id"],
        "title": row["title"] or "",
        "artist": row["artist"] or "",
        "album": row["album"] or "",
        "genre": row["genre"] or "",
        "genre_normalized": row["genre_normalized"] or "Outros",
        "year": row["year"] or "",
        "bpm": row["bpm"],
        "mtime": row["mtime"],
        "duration": row["duration"] or 0,
        "bitrate": row["bitrate"] or 0,
        "energy_score": row["energy_score"],
        "camelot_key": row["camelot_key"],
        "musical_key": row["musical_key"],
        "waveform": json.loads(row["waveform_json"]) if row["waveform_json"] else None,
        "lufs_integrated": row["lufs_integrated"],
        "lufs_true_peak": row["lufs_true_peak"],
        "replaygain_track_gain": row["replaygain_track_gain"],
        "replaygain_track_peak": row["replaygain_track_peak"],
        "cutoff_khz": row["cutoff_khz"],
        "is_transcoded": bool(row["is_transcoded"]),
        "analyzed_at": row["analyzed_at"],
        "cover_available": bool(row["cover_art_path"]),
        "storage_type": row["storage_type"],
        "file_path": row["path"],
    }
    return result


@router.get("")
def get_library(
    q: Optional[str] = Query("", description="Busca por tÃ­tulo, artista, Ã¡lbum ou gÃªnero"),
    source: str = Query("all", description="all | local | gdrive | dropbox | icloud"),
    genre: str = Query("", description="GÃªnero exato; '__none__' para mÃºsicas sem gÃªnero"),
    sort: str = Query("recent"),
    crate_id: Optional[int] = Query(None, ge=1),
    track_id: Optional[str] = Query(None, min_length=1),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    where: list[str] = []
    params: list = []

    if source != "all":
        where.append("storage_type = ?")
        params.append(source)
    if track_id is not None:
        where.append("id = ?")
        params.append(track_id)
    if crate_id is not None:
        from .crates import compile_rules

        with closing(connect()) as conn:
            crate = conn.execute("SELECT rules_json FROM smart_crates WHERE id=?", (crate_id,)).fetchone()
        if crate is None:
            raise HTTPException(status_code=404, detail="Smart Crate não encontrada.")
        rule_sql, rule_params = compile_rules(json.loads(crate["rules_json"]))
        where.append(rule_sql)
        params.extend(rule_params)
    for term in normalize_text(q or "").split():
        where.append("search LIKE ? ESCAPE '\\'")
        params.append(f"%{like_escape(term)}%")
    if genre == "__none__":
        where.append(
            "(genre IS NULL OR TRIM(genre) = '' OR LOWER(genre) IN ('music','musica','música','m?sica','audio','video')) "
            "AND (genre_normalized IS NULL OR genre_normalized = '' OR genre_normalized = 'Outros')"
        )
    elif genre:
        where.append(
            "(genre = ? COLLATE NOCASE OR genre_raw = ? COLLATE NOCASE "
            "OR genre_normalized = ? COLLATE NOCASE)"
        )
        params.extend([genre, genre, genre])

    clause = f"WHERE {' AND '.join(where)}" if where else ""
    order = SORT_OPTIONS.get(sort, SORT_OPTIONS["recent"])

    with closing(connect()) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM tracks {clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM tracks {clause} ORDER BY {order} LIMIT ? OFFSET ?", [*params, limit, offset]
        ).fetchall()

        cue_rows = []
        if rows:
            marks = ",".join("?" for _ in rows)
            cue_rows = conn.execute(
                f"SELECT track_id,slot,label,position_ms,color FROM track_cues WHERE track_id IN ({marks}) ORDER BY slot",
                [row["id"] for row in rows],
            ).fetchall()
    cues_by_track: dict[str, list[dict]] = {}
    for cue in cue_rows:
        cues_by_track.setdefault(cue["track_id"], []).append({
            "slot": cue["slot"], "label": cue["label"],
            "position_ms": cue["position_ms"], "color": cue["color"],
        })
    tracks = []
    for row in rows:
        track = track_to_dict(row)
        track["cues"] = cues_by_track.get(row["id"], [])
        tracks.append(track)
    return {"total": total, "limit": limit, "offset": offset, "tracks": tracks}


@router.get("/stats")
def library_stats():
    with closing(connect()) as conn:
        total = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        by_source = {
            r["storage_type"]: r["c"]
            for r in conn.execute("SELECT storage_type, COUNT(*) AS c FROM tracks GROUP BY storage_type")
        }
        last_scan = conn.execute("SELECT MAX(last_scan) FROM roots").fetchone()[0]
        roots = conn.execute("SELECT COUNT(*) FROM roots").fetchone()[0]
    return {"total": total, "by_source": by_source, "last_scan": last_scan, "roots": roots}


@router.get("/genres")
def library_genres():
    with closing(connect()) as conn:
        detailed_rows = conn.execute(
            "SELECT id, genre, genre_raw, genre_normalized, artist, album, file_path, path, manual_override "
            "FROM tracks"
        ).fetchall()
        for row in detailed_rows:
            if row["manual_override"]:
                continue
            normalized = resolved_track_genre(
                row["genre_raw"] or row["genre"] or "",
                row["genre_normalized"] or "",
                row["artist"] or "",
                row["album"] or "",
                row["file_path"] or row["path"] or "",
            )
            if normalized != row["genre_normalized"]:
                conn.execute(
                    "UPDATE tracks SET genre_normalized=? WHERE id=? AND manual_override=0",
                    (normalized, row["id"]),
                )
        conn.commit()
        indexed_rows = conn.execute(
            "SELECT genre, genre_raw, genre_normalized, energy_score FROM tracks"
        ).fetchall()
        pending = conn.execute(
            "SELECT COUNT(*) FROM tracks WHERE analyzed_at IS NULL"
        ).fetchone()[0]

    counts: dict[str, int] = {}
    energy_totals: dict[str, int] = {}
    energy_counts: dict[str, int] = {}
    labels: dict[str, str] = {}
    for row in indexed_rows:
        raw_genre = (row["genre_raw"] or row["genre"] or "").strip()
        normalized = (row["genre_normalized"] or "").strip()
        if raw_genre and normalize_text(raw_genre) not in GENERIC_GENRE_TAGS:
            effective = normalize_genre(raw_genre)
        elif normalized and normalize_text(normalized) != "outros":
            effective = normalize_genre(normalized)
        else:
            effective = "Sem gênero"
        key = effective.casefold()
        labels[key] = effective
        counts.setdefault(key, 0)
        energy_totals.setdefault(key, 0)
        energy_counts.setdefault(key, 0)
        counts[key] += 1
        if row["energy_score"] is not None:
            energy_totals[key] += row["energy_score"]
            energy_counts[key] += 1
    result = [
        {
            "genre": labels.get(key, key),
            "count": count,
            "avg_energy": round(energy_totals[key] / energy_counts[key], 1) if energy_counts[key] else None,
        }
        for key, count in counts.items()
    ]
    result.sort(key=lambda item: (normalize_text(item["genre"]) == "sem genero", -item["count"], item["genre"].casefold()))
    return {"genres": result, "pending_analysis": pending}


# ---------------------------------------------------------------------------
# IndexaÃ§Ã£o rÃ¡pida de arquivos recÃ©m-baixados
# ---------------------------------------------------------------------------
@router.post("/index-path")
def index_path(req: IndexPathRequest):
    """
    Indexa um arquivo (e os Ã¡udios novos da mesma pasta) ou uma pasta (recursivo).
    Mantido por compatibilidade: o app jÃ¡ indexa cada download assim que ele termina.
    """
    raw = (req.path or "").strip().strip('"')
    target = Path(raw)
    if not target.is_absolute() or not target.exists():
        raise HTTPException(status_code=422, detail="Caminho invÃ¡lido ou inexistente.")

    candidates: list[tuple[str, int, float]] = []
    if target.is_file():
        if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
            return {"indexed": 0}
        stat = target.stat()
        candidates.append((str(target), stat.st_size, stat.st_mtime))
        for path, size, mtime in walk_audio(target.parent, 0):
            if norm_key(path) != norm_key(str(target)):
                candidates.append((path, size, mtime))
            if len(candidates) > INDEX_PATH_MAX_FILES:
                break
    else:
        for item in walk_audio(target, None):
            candidates.append(item)
            if len(candidates) > INDEX_PATH_MAX_FILES:
                raise HTTPException(
                    status_code=413,
                    detail=f"Mais de {INDEX_PATH_MAX_FILES} arquivos. Use \"Atualizar biblioteca\".",
                )

    with closing(connect()) as conn:
        known = load_known(conn)
        rows: list[dict] = []
        for path, size, mtime in candidates:
            if is_unchanged(known, norm_key(path), size, mtime):
                continue
            root = root_for_path(conn, path)
            root_id = root["id"] if root else None
            storage_type = root["storage_type"] if root else guess_storage_type(path)
            row = read_item((path, size, mtime, root_id, storage_type))
            row.pop("_tag_error", None)
            rows.append(row)
        upsert_rows(conn, rows)
        conn.commit()

    return {"indexed": len(rows)}

def index_single_file(file_path: Path | str) -> dict | None:
    """Processa imediatamente um arquivo recem-baixado: sincroniza tags, calcula BPM/waveform e grava no SQLite."""
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return None
    try:
        st = p.stat()
        row = build_row(str(p), st.st_size, st.st_mtime, None, "local")
        with connect() as con:
            cols = [r[1] for r in con.execute("PRAGMA table_info(tracks)").fetchall()]
            valid = {k: v for k, v in row.items() if k in cols}
            if valid:
                placeholders = ", ".join("?" for _ in valid)
                col_names = ", ".join(valid.keys())
                con.execute(
                    f"INSERT OR REPLACE INTO tracks ({col_names}) VALUES ({placeholders})",
                    list(valid.values()),
                )
                con.commit()
        return row
    except Exception as exc:
        log.warning("Falha ao indexar arquivo pos-download %s: %s", p, exc)
        return None
