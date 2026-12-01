import logging
import os
import re
import subprocess
import threading
import unicodedata
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from mutagen import File as MutagenFile

from . import config, library, tools

log = logging.getLogger("djcrate.hygiene")
router = APIRouter(prefix="/api/library/hygiene", tags=["library-hygiene"])
SCAN_LOCK = threading.Lock()
SCAN_STATE = {"status": "idle", "processed": 0, "total": 0, "error": ""}


class TrashDuplicateRequest(BaseModel):
    duplicate_id: str
    keep_id: str


def normalize_track_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(char for char in value if not unicodedata.combining(char)).lower()
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def spectral_cutoff(path: str) -> float | None:
    ffmpeg = tools.ffmpeg_exe()
    if not ffmpeg:
        return None
    try:
        import numpy as np

        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-ss", "20", "-t", "12", "-i", path, "-ac", "1",
             "-ar", "44100", "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=30, creationflags=tools.CREATION_FLAGS,
        )
        samples = np.frombuffer(proc.stdout, dtype="<f4")
        if samples.size < 44100:
            return None
        samples = samples[:44100 * 12]
        window_size = 8192
        usable = samples[: (samples.size // window_size) * window_size].reshape(-1, window_size)
        spectrum = np.mean(np.abs(np.fft.rfft(usable * np.hanning(window_size), axis=1)) ** 2, axis=0)
        frequencies = np.fft.rfftfreq(window_size, 1 / 44100)
        max_power = float(spectrum.max())
        if max_power <= 0:
            return None
        above_floor = spectrum > max_power * 1e-7
        indices = np.flatnonzero(above_floor & (frequencies >= 5000))
        if not len(indices):
            return None
        return round(float(frequencies[indices[-1]]) / 1000, 1)
    except Exception as exc:
        log.warning("Não foi possível medir o espectro de %s: %s", path, exc)
        return None


def _quality_score(row):
    return (float(row["cutoff_khz"] or 0), int(row["bitrate"] or 0), int(row["size"] or 0))


def duplicate_groups(rows):
    candidates: dict[tuple[str, str], list] = {}
    for row in rows:
        key = (normalize_track_text(row["artist"]), normalize_track_text(row["title"]))
        if key == ("", ""):
            continue
        candidates.setdefault(key, []).append(row)
    groups = []
    for tracks in candidates.values():
        tracks.sort(key=lambda row: (float(row["duration"] or 0), row["id"]))
        group: list = []
        for row in tracks:
            if group and abs(float(row["duration"] or 0) - float(group[0]["duration"] or 0)) > 3:
                _append_duplicate_group(groups, group)
                group = []
            group.append(row)
        _append_duplicate_group(groups, group)
    return groups


def _append_duplicate_group(groups, rows):
    if len(rows) < 2:
        return
    ranked = sorted(rows, key=_quality_score, reverse=True)
    size_recoverable = sum(max(0, int(row["size"] or 0)) for row in ranked[1:])
    groups.append({
        "key": f"{normalize_track_text(rows[0]['artist'])}|{normalize_track_text(rows[0]['title'])}",
        "recommended_id": ranked[0]["id"],
        "recoverable_bytes": size_recoverable,
        "tracks": [{
            "id": row["id"], "title": row["title"] or "", "artist": row["artist"] or "",
            "path": row["path"], "bitrate": row["bitrate"] or 0,
            "cutoff_khz": row["cutoff_khz"], "lufs_integrated": row["lufs_integrated"],
            "duration": row["duration"] or 0, "size": row["size"] or 0,
            "recommended": row["id"] == ranked[0]["id"],
        } for row in ranked],
    })


def _scan():
    global SCAN_STATE
    try:
        with closing(library.connect()) as conn:
            rows = conn.execute("SELECT id,path,bitrate FROM tracks").fetchall()
        SCAN_STATE = {"status": "scanning", "processed": 0, "total": len(rows), "error": ""}
        ffmpeg = tools.ffmpeg_exe()
        if not ffmpeg:
            raise RuntimeError("FFmpeg não está disponível para medir o espectro.")
        for row in rows:
            cutoff = spectral_cutoff(row["path"])
            transcoded = int(bool(row["bitrate"] and row["bitrate"] >= 256 and cutoff is not None and cutoff < 16))
            with closing(library.connect()) as conn:
                conn.execute(
                    "UPDATE tracks SET cutoff_khz=?,is_transcoded=? WHERE id=?",
                    (cutoff, transcoded, row["id"]),
                )
                conn.commit()
            SCAN_STATE = {
                "status": "scanning", "processed": SCAN_STATE["processed"] + 1,
                "total": len(rows), "error": "",
            }
        SCAN_STATE["status"] = "done"
    except Exception as exc:
        log.exception("A análise de curadoria falhou.")
        SCAN_STATE = {**SCAN_STATE, "status": "error", "error": str(exc)}
    finally:
        SCAN_LOCK.release()


@router.post("/scan")
def start_hygiene_scan():
    global SCAN_STATE
    if not SCAN_LOCK.acquire(blocking=False):
        return {**SCAN_STATE, "already_running": True}
    SCAN_STATE = {"status": "scanning", "processed": 0, "total": 0, "error": ""}
    threading.Thread(target=_scan, daemon=True, name="library-hygiene").start()
    return dict(SCAN_STATE)


@router.get("/status")
def hygiene_status():
    return dict(SCAN_STATE)


@router.get("")
def hygiene_report():
    with closing(library.connect()) as conn:
        rows = conn.execute(
            "SELECT id,path,title,artist,duration,bitrate,size,cutoff_khz,is_transcoded,lufs_integrated "
            "FROM tracks ORDER BY artist COLLATE NOCASE,title COLLATE NOCASE"
        ).fetchall()
    duplicates = duplicate_groups(rows)
    compressed = [{
        "id": row["id"], "title": row["title"] or "", "artist": row["artist"] or "",
        "path": row["path"], "bitrate": row["bitrate"] or 0, "cutoff_khz": row["cutoff_khz"],
        "lufs_integrated": row["lufs_integrated"],
    } for row in rows if row["is_transcoded"] or (row["cutoff_khz"] is not None and row["cutoff_khz"] < 16)]
    return {
        "duplicates": duplicates, "duplicate_count": sum(len(group["tracks"]) - 1 for group in duplicates),
        "recoverable_bytes": sum(group["recoverable_bytes"] for group in duplicates),
        "compressed": compressed, "compressed_count": len(compressed), "scan": SCAN_STATE,
    }


@router.post("/trash")
def trash_duplicate(payload: TrashDuplicateRequest):
    with closing(library.connect()) as conn:
        duplicate = conn.execute("SELECT * FROM tracks WHERE id=?", (payload.duplicate_id,)).fetchone()
        keep = conn.execute("SELECT * FROM tracks WHERE id=?", (payload.keep_id,)).fetchone()
    if not duplicate or not keep:
        raise HTTPException(status_code=404, detail="Uma das faixas não está mais na biblioteca.")
    same_title = normalize_track_text(duplicate["title"]) == normalize_track_text(keep["title"])
    same_artist = normalize_track_text(duplicate["artist"]) == normalize_track_text(keep["artist"])
    same_duration = abs(float(duplicate["duration"] or 0) - float(keep["duration"] or 0)) <= 3
    if not (same_title and same_artist and same_duration):
        raise HTTPException(status_code=409, detail="As faixas não correspondem ao mesmo grupo de duplicatas.")
    if _quality_score(keep) < _quality_score(duplicate):
        raise HTTPException(status_code=409, detail="A faixa escolhida para manter não é a recomendada.")
    path = Path(duplicate["path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="O arquivo duplicado já não existe.")
    try:
        from send2trash import send2trash
        send2trash(str(path))
    except ImportError as exc:
        raise HTTPException(status_code=501, detail="send2trash não está instalado; nenhum arquivo foi removido.") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Não foi possível enviar a duplicata à Lixeira: {exc}") from exc
    with closing(library.connect()) as conn:
        conn.execute("DELETE FROM tracks WHERE id=?", (payload.duplicate_id,))
        conn.commit()
    return {"status": "trashed", "id": payload.duplicate_id}
