import os
import hashlib
from pathlib import Path
from typing import List, Optional
from fastapi import FastAPI, Query
from pydantic import BaseModel
from mutagen import File as MutagenFile

app = FastAPI(title="MS-Storage-Indexer", version="1.0.0")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOCAL_MUSIC_DIR = Path(
    os.getenv("LOCAL_MUSIC_DIR", str(PROJECT_ROOT / "local_library" / "music"))
).resolve()
CLOUD_SYNC_DIR = Path(
    os.getenv("CLOUD_SYNC_DIR", str(PROJECT_ROOT / "local_library" / "cloud_sync"))
).resolve()

# Caminho real no host Windows/Mac para o Drag-and-Drop funcionar direto no Rekordbox/djay
HOST_BASE_PATH = os.getenv("HOST_LIBRARY_PATH", "")

LOCAL_MUSIC_DIR.mkdir(parents=True, exist_ok=True)
CLOUD_SYNC_DIR.mkdir(parents=True, exist_ok=True)

SUPPORTED_EXTENSIONS = {".mp3", ".flac", ".wav", ".m4a", ".aiff"}


class IndexedTrack(BaseModel):
    id: str
    title: str
    artist: str
    album: str
    genre: str
    bitrate: int
    storage_type: str  # local | gdrive | dropbox | icloud
    file_path: str


def detect_storage_provider(file_path: Path, is_cloud_root: bool) -> str:
    """Identifica a origem (Local, Google Drive, Dropbox ou iCloud) pelo nome da subpasta."""
    if not is_cloud_root:
        return "local"
    path_lower = str(file_path).lower()
    if "gdrive" in path_lower or "google" in path_lower:
        return "gdrive"
    if "dropbox" in path_lower:
        return "dropbox"
    if "icloud" in path_lower:
        return "icloud"
    return "gdrive"


def extract_audio_metadata(file_path: Path, is_cloud_root: bool) -> IndexedTrack:
    """Lê tags ID3/Vorbis e bitrate real do arquivo de áudio."""
    audio = MutagenFile(file_path, easy=True)
    raw_audio = MutagenFile(file_path)

    # Fallback para o nome do arquivo caso não tenha tags ID3
    stem_parts = file_path.stem.split(" - ", 1)
    default_artist = stem_parts[0] if len(stem_parts) == 2 else "Desconhecido"
    default_title = stem_parts[1] if len(stem_parts) == 2 else file_path.stem

    title = (audio.get("title", [default_title])[0]) if audio else default_title
    artist = (audio.get("artist", [default_artist])[0]) if audio else default_artist
    album = (audio.get("album", ["Single"])[0]) if audio else "Single"
    genre = (audio.get("genre", ["Electronic"])[0]) if audio else "Electronic"

    bitrate = 320
    if raw_audio and hasattr(raw_audio, "info") and hasattr(raw_audio.info, "bitrate"):
        bitrate = int(raw_audio.info.bitrate / 1000)

    track_hash = hashlib.md5(str(file_path).encode()).hexdigest()[:12]
    storage_type = detect_storage_provider(file_path, is_cloud_root)

    # Converte o caminho interno do container (/data/...) para o caminho real do seu PC se configurado
    resolved_path = str(file_path)
    if HOST_BASE_PATH:
        resolved_path = resolved_path.replace("/data", HOST_BASE_PATH)

    return IndexedTrack(
        id=track_hash,
        title=title,
        artist=artist,
        album=album,
        genre=genre,
        bitrate=bitrate,
        storage_type=storage_type,
        file_path=resolved_path,
    )


def scan_directories() -> List[IndexedTrack]:
    indexed: List[IndexedTrack] = []

    for root_dir, is_cloud in [(LOCAL_MUSIC_DIR, False), (CLOUD_SYNC_DIR, True)]:
        if not root_dir.exists():
            continue
        for file_path in root_dir.rglob("*"):
            if file_path.is_file() and file_path.suffix.lower() in SUPPORTED_EXTENSIONS:
                if file_path.name.startswith(".tmp_"):
                    continue
                try:
                    indexed.append(extract_audio_metadata(file_path, is_cloud))
                except Exception as e:
                    print(f"[MS-Storage] Falha ao ler {file_path.name}: {e}")

    return indexed


@app.get("/library")
async def get_library(
    q: Optional[str] = Query("", description="Filtro por título, artista, álbum ou gênero"),
    source: str = Query("all", description="all | local | gdrive | dropbox | icloud"),
):
    all_tracks = scan_directories()
    term = (q or "").lower().strip()

    filtered = []
    for t in all_tracks:
        if source != "all" and t.storage_type != source:
            continue
        if term:
            searchable = f"{t.title} {t.artist} {t.album} {t.genre}".lower()
            if term not in searchable:
                continue
        filtered.append(t)

    return {"total": len(filtered), "tracks": filtered}


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ms-storage"}