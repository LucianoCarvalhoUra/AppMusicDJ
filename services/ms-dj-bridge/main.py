import os
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional
from xml.dom import minidom

from fastapi import FastAPI
from pydantic import BaseModel
from mutagen import File as MutagenFile

app = FastAPI(title="MS-DJ-Bridge", version="1.0.0")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MUSIC_DIR = Path(
    os.getenv("MUSIC_DIR", str(PROJECT_ROOT / "local_library" / "music"))
).resolve()
DJ_EXPORT_DIR = Path(
    os.getenv("DJ_EXPORT_DIR", str(PROJECT_ROOT / "local_library" / "dj_export"))
).resolve()
HOST_LIBRARY_PATH = os.getenv("HOST_LIBRARY_PATH", "")

MUSIC_DIR.mkdir(parents=True, exist_ok=True)
DJ_EXPORT_DIR.mkdir(parents=True, exist_ok=True)

REKORDBOX_XML_PATH = DJ_EXPORT_DIR / "rekordbox.xml"
M3U8_PLAYLIST_PATH = DJ_EXPORT_DIR / "novas_faixas.m3u8"


class TrackSyncPayload(BaseModel):
    title: str
    artist: str
    album: Optional[str] = "Single"
    genre: Optional[str] = "Electronic"
    file_path: str


def to_host_path(container_path: str) -> str:
    """Converte o caminho interno do Docker (/data/...) para o caminho real do Windows/Mac."""
    if HOST_LIBRARY_PATH and container_path.startswith("/data"):
        return container_path.replace("/data", HOST_LIBRARY_PATH, 1).replace("\\", "/")
    return container_path.replace("\\", "/")


def to_rekordbox_location(host_path: str) -> str:
    """
    Formata o caminho no padrão URI exigido pelo Rekordbox XML:
    Ex: file://localhost/C:/Users/lucia/.../musica.mp3
    """
    clean_path = host_path.lstrip("/")
    encoded = urllib.parse.quote(clean_path, safe="/:")
    return f"file://localhost/{encoded}"


def get_audio_technical_info(file_path: Path) -> dict:
    """Extrai duração, tamanho, sample rate e bitrate reais do MP3."""
    info = {"duration": 0, "size": 0, "bitrate": 320, "sample_rate": 44100}
    if not file_path.exists():
        return info

    info["size"] = file_path.stat().st_size
    audio = MutagenFile(file_path)
    if audio and hasattr(audio, "info"):
        info["duration"] = int(getattr(audio.info, "length", 0))
        if hasattr(audio.info, "bitrate"):
            info["bitrate"] = int(audio.info.bitrate / 1000)
        if hasattr(audio.info, "sample_rate"):
            info["sample_rate"] = int(audio.info.sample_rate)
    return info


def regenerate_dj_exports():
    """
    Reconstrói o rekordbox.xml e as playlists .m3u8 a partir de todos os MP3s
    presentes na biblioteca local, evitando duplicatas e mantendo IDs consistentes.
    """
    tracks = sorted(MUSIC_DIR.glob("*.mp3"))

    # Estrutura raiz oficial do Rekordbox XML
    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    ET.SubElement(root, "PRODUCT", Name="DJ Crate Manager", Version="1.0.0", Company="Custom")
    collection = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks)))

    playlists_root = ET.SubElement(root, "PLAYLISTS")
    root_node = ET.SubElement(playlists_root, "NODE", Type="0", Name="ROOT", Count="1")
    main_playlist = ET.SubElement(
        root_node,
        "NODE",
        Name="Novas Faixas (320kbps)",
        Type="1",
        KeyType="0",
        Entries=str(len(tracks)),
    )

    m3u8_lines = ["#EXTM3U", "#PLAYLIST:Novas Faixas (DJ Crate Manager)"]

    for idx, mp3_path in enumerate(tracks, start=1):
        audio_easy = MutagenFile(mp3_path, easy=True)
        tech = get_audio_technical_info(mp3_path)

        stem_parts = mp3_path.stem.split(" - ", 1)
        fallback_artist = stem_parts[0] if len(stem_parts) == 2 else "Desconhecido"
        fallback_title = stem_parts[1] if len(stem_parts) == 2 else mp3_path.stem

        title = (audio_easy.get("title", [fallback_title])[0]) if audio_easy else fallback_title
        artist = (audio_easy.get("artist", [fallback_artist])[0]) if audio_easy else fallback_artist
        album = (audio_easy.get("album", ["Single"])[0]) if audio_easy else "Single"
        genre = (audio_easy.get("genre", ["Electronic"])[0]) if audio_easy else "Electronic"

        host_path = to_host_path(str(mp3_path))
        rb_location = to_rekordbox_location(host_path)
        track_id = str(idx)

        ET.SubElement(
            collection,
            "TRACK",
            TrackID=track_id,
            Name=title,
            Artist=artist,
            Album=album,
            Genre=genre,
            Kind="MP3 File",
            Size=str(tech["size"]),
            TotalTime=str(tech["duration"]),
            BitRate=str(tech["bitrate"]),
            SampleRate=str(tech["sample_rate"]),
            Location=rb_location,
        )

        ET.SubElement(main_playlist, "TRACK", Key=track_id)

        # Adiciona entrada na playlist .m3u8 (compatível com djay Pro e Rekordbox)
        m3u8_lines.append(f"#EXTINF:{tech['duration']},{artist} - {title}")
        m3u8_lines.append(host_path)

    # Formata e salva o XML identado
    rough_xml = ET.tostring(root, encoding="utf-8")
    pretty_xml = minidom.parseString(rough_xml).toprettyxml(indent="  ", encoding="utf-8")
    REKORDBOX_XML_PATH.write_bytes(pretty_xml)

    # Salva a playlist .m3u8 em UTF-8
    M3U8_PLAYLIST_PATH.write_text("\n".join(m3u8_lines), encoding="utf-8")

    return len(tracks)


@app.post("/sync-track")
async def sync_track(payload: TrackSyncPayload):
    """Webhook chamado pelo ms-downloader ao concluir um MP3."""
    total = regenerate_dj_exports()
    return {
        "status": "synced",
        "synced_track": f"{payload.artist} - {payload.title}",
        "total_in_xml": total,
        "xml_path": str(REKORDBOX_XML_PATH),
    }


@app.post("/rebuild-all")
async def rebuild_all():
    """Força a atualização completa do rekordbox.xml e da playlist .m3u8."""
    total = regenerate_dj_exports()
    return {"status": "rebuilt", "total_tracks": total}


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ms-dj-bridge"}