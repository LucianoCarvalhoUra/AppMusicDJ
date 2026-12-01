"""Exportação para Rekordbox/djay (antigo ms-dj-bridge): rekordbox.xml e playlist .m3u8."""
import logging
import os
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Optional
from xml.dom import minidom

from fastapi import APIRouter
from . import dialogs

from . import config, library

log = logging.getLogger("djcrate.bridge")
router = APIRouter(prefix="/api/dj", tags=["dj"])

PLAYLIST_NAME = "Novas Faixas"

_lock = threading.Lock()
_timer: Optional[threading.Timer] = None


def rekordbox_xml_path() -> Path:
    return config.EXPORT_DIR / "rekordbox.xml"


def m3u8_path() -> Path:
    return config.EXPORT_DIR / "novas_faixas.m3u8"


def to_rekordbox_location(path: str) -> str:
    """Caminho no padrão URI do Rekordbox XML: file://localhost/C:/Users/..."""
    clean = path.replace("\\", "/").lstrip("/")
    return f"file://localhost/{urllib.parse.quote(clean, safe='/:')}"


def regenerate_dj_exports() -> int:
    """Reconstrói rekordbox.xml e a playlist .m3u8 com as músicas baixadas pelo app."""
    with closing(library.connect()) as conn:
        rows = conn.execute("SELECT * FROM tracks WHERE downloaded = 1 ORDER BY mtime").fetchall()
    tracks = [r for r in rows if os.path.isfile(r["path"])]

    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)

    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    ET.SubElement(root, "PRODUCT", Name=config.APP_TITLE, Version="1.0.0", Company="Custom")
    collection = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks)))

    playlists_root = ET.SubElement(root, "PLAYLISTS")
    root_node = ET.SubElement(playlists_root, "NODE", Type="0", Name="ROOT", Count="1")
    main_playlist = ET.SubElement(
        root_node, "NODE", Name=PLAYLIST_NAME, Type="1", KeyType="0", Entries=str(len(tracks))
    )

    m3u8_lines = ["#EXTM3U", f"#PLAYLIST:{PLAYLIST_NAME} ({config.APP_TITLE})"]

    for idx, row in enumerate(tracks, start=1):
        track_id = str(idx)
        path = row["path"]
        ET.SubElement(
            collection,
            "TRACK",
            TrackID=track_id,
            Name=row["title"] or Path(path).stem,
            Artist=row["artist"] or "",
            Album=row["album"] or "",
            Genre=row["genre"] or "",
            Kind="MP3 File" if path.lower().endswith(".mp3") else "Audio File",
            Size=str(row["size"] or 0),
            TotalTime=str(int(row["duration"] or 0)),
            BitRate=str(row["bitrate"] or 0),
            SampleRate="44100",
            Location=to_rekordbox_location(path),
        )
        ET.SubElement(main_playlist, "TRACK", Key=track_id)

        label = f"{row['artist']} - {row['title']}" if row["artist"] else (row["title"] or Path(path).stem)
        m3u8_lines.append(f"#EXTINF:{int(row['duration'] or 0)},{label}")
        m3u8_lines.append(path.replace("\\", "/"))

    pretty_xml = minidom.parseString(ET.tostring(root, encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8")

    # Grava em arquivo temporário e troca, para o Rekordbox nunca ler um arquivo pela metade
    for target, payload in (
        (rekordbox_xml_path(), pretty_xml),
        (m3u8_path(), "\n".join(m3u8_lines).encode("utf-8")),
    ):
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(payload)
        tmp.replace(target)

    return len(tracks)


def _run_export() -> None:
    try:
        total = regenerate_dj_exports()
        log.info("Exportação DJ atualizada: %s faixas", total)
    except Exception:
        log.exception("Falha ao gerar a exportação para Rekordbox/djay")


def schedule_export(delay: Optional[float] = None) -> None:
    """Agenda a exportação. Vários downloads seguidos geram uma única exportação (debounce)."""
    global _timer
    wait = config.EXPORT_DELAY_SECONDS if delay is None else delay
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(wait, _run_export)
        _timer.daemon = True
        _timer.start()


@router.post("/rebuild-all")
def rebuild_all():
    total = regenerate_dj_exports()
    return {"status": "rebuilt", "total_tracks": total, "xml_path": str(rekordbox_xml_path())}


@router.get("/status")
def export_status():
    xml = rekordbox_xml_path()
    return {
        "export_dir": str(config.EXPORT_DIR),
        "xml_exists": xml.exists(),
        "xml_path": str(xml),
        "m3u8_path": str(m3u8_path()),
    }


@router.get("/pick-folder")
def pick_folder():
    return {"path": dialogs.pick_folder("Selecione a pasta de músicas")}
