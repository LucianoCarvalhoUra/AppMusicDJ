import json
import os
import re
import secrets
import shutil
import time
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from xml.dom import minidom

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import config, library
from .analyzer import start_analysis
from .scanner import scan_all
from .set_generator import generate_set, candidate_pool, phase_and_target

router = APIRouter(tags=["playlists"])


class LockedTrack(BaseModel):
    position: int
    track_id: str


class GenerateRequest(BaseModel):
    genres: list[str] = []
    profile: str = "party_arc"
    target_minutes: int = 90
    locked_tracks: list[LockedTrack] = []
    prioritize_harmony: bool = True


class SwapRequest(BaseModel):
    genres: list[str] = []
    preferred_genre: str = ""
    target_energy: int = 5
    target_bpm: float = 120.0
    exclude_track_ids: list[str] = []


class PatchTrackRequest(BaseModel):
    genre: str | None = None
    genre_normalized: str | None = None
    bpm: float | None = None
    energy_score: int | None = None


class SavePlaylistRequest(BaseModel):
    name: str
    profile: str
    genres: list[str] = []
    target_minutes: int
    total_duration_sec: float = 0
    tracks: list[dict] = []


class ExportRequest(BaseModel):
    format: str
    destination_dir: str | None = None
    name: str | None = None
    tracks: list[dict] = []
    remove_stale: bool = False


class ConfirmExportRequest(BaseModel):
    plan_id: str
    remove_stale: bool = False


def slugify(value):
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE).strip().lower()
    return re.sub(r"[-\s]+", "_", value) or "playlist"


def valid_track(row):
    return {
        "id": row["track_id"] if "track_id" in row.keys() else row["id"],
        "title": row["title"] or "",
        "artist": row["artist"] or "Desconhecido",
        "genre_normalized": row["genre_normalized"] or "Outros",
        "duration_sec": float(row["duration"] or row["duration_sec"] or 0),
        "bpm": row["bpm"],
        "energy_score": row["energy_score"],
        "camelot_key": row["camelot_key"],
        "musical_key": row["musical_key"],
        "waveform": json.loads(row["waveform_json"]) if row["waveform_json"] else None,
        "cover_available": bool(row["cover_art_path"]),
        "cues": [],
        "file_path": row["file_path"] or row["path"],
    }


@router.post("/api/library/scan")
def api_scan():
    result = scan_all()
    if result.get("already_running"):
        return result
    start_analysis()
    return result


@router.get("/api/library/folders")
def api_folders():
    with closing(library.connect()) as conn:
        rows = conn.execute(
            "SELECT r.*, (SELECT COUNT(*) FROM tracks t WHERE t.root_id=r.id) AS track_count "
            "FROM roots r ORDER BY r.id"
        ).fetchall()
    return [
        {
            "id": r["id"], "path": r["path"], "enabled": 1,
            "last_scanned_at": r["last_scan"], "track_count": r["track_count"],
        }
        for r in rows
    ]


@router.post("/api/library/folders")
def api_add_folder(payload: dict):
    path = str(payload.get("path", "")).strip().strip('"')
    if not path or not os.path.isdir(path):
        raise HTTPException(status_code=422, detail="Pasta não encontrada.")
    resolved = str(Path(path).resolve())
    with closing(library.connect()) as conn:
        if conn.execute("SELECT id FROM roots WHERE path=?", (resolved,)).fetchone():
            raise HTTPException(status_code=409, detail="Essa pasta já está cadastrada.")
        cursor = conn.execute("INSERT INTO roots(path,storage_type,label) VALUES (?, 'local', NULL)",
                              (resolved,))
        conn.execute("INSERT OR IGNORE INTO library_folders(path,enabled) VALUES (?,1)", (resolved,))
        conn.commit()
    from .watcher import watcher
    watcher.refresh_roots()
    scan_all([cursor.lastrowid])
    start_analysis()
    return {"id": cursor.lastrowid, "path": resolved}


@router.delete("/api/library/folders/{folder_id}")
def api_remove_folder(folder_id: int, remove_tracks: bool = True):
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT * FROM roots WHERE id=?", (folder_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Pasta não encontrada.")
        removed = 0
        if remove_tracks:
            removed = conn.execute("DELETE FROM tracks WHERE root_id=? OR file_path LIKE ?",
                                   (folder_id, row["path"] + os.sep + "%")).rowcount
        conn.execute("DELETE FROM library_folders WHERE path=?", (row["path"],))
        conn.execute("DELETE FROM roots WHERE id=?", (folder_id,))
        conn.commit()
    from .watcher import watcher
    watcher.refresh_roots()
    return {"status": "removed", "tracks_removed": removed}


@router.get("/api/library/genres")
def api_genres():
    result = library.library_genres()
    if result["pending_analysis"]:
        start_analysis()
    return result


@router.patch("/api/library/tracks/{track_id}")
def api_patch_track(track_id: str, payload: PatchTrackRequest):
    requested_genre = payload.genre if payload.genre is not None else payload.genre_normalized
    track_path = None
    if requested_genre is not None:
        with closing(library.connect()) as conn:
            row = conn.execute(
                "SELECT path,file_path,title,artist,album FROM tracks WHERE id=? OR file_path=?",
                (track_id, track_id),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Faixa não encontrada.")
        track_path = row["file_path"] or row["path"]
        if not track_path or not os.path.isfile(track_path):
            raise HTTPException(status_code=404, detail="Arquivo de áudio não encontrado.")
        try:
            from mutagen import File as MutagenFile
            from mutagen.id3 import ID3, TCON
            audio = MutagenFile(track_path, easy=True)
            if audio is None:
                raise HTTPException(status_code=422, detail="O formato do arquivo não permite editar tags.")
            if audio.tags is None:
                audio.add_tags()
            if isinstance(audio.tags, ID3):
                if requested_genre.strip():
                    audio.tags.add(TCON(encoding=3, text=[requested_genre.strip()]))
                else:
                    audio.tags.delall("TCON")
            elif track_path.lower().endswith((".m4a", ".mp4", ".m4b")):
                if requested_genre.strip():
                    audio.tags["©gen"] = [requested_genre.strip()]
                else:
                    audio.tags.pop("©gen", None)
            elif requested_genre.strip():
                audio.tags["genre"] = [requested_genre.strip()]
            else:
                audio.tags.pop("genre", None)
            audio.save()
        except HTTPException:
            raise
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Não foi possível gravar o gênero no arquivo: {exc}")

    values = []
    sets = []
    if requested_genre is not None:
        genre = requested_genre.strip()
        normalized_genre = genre or "Outros"
        sets.append("genre=?")
        values.append(genre)
        sets.append("genre_raw=?")
        values.append(genre)
        sets.append("genre_normalized=?")
        values.append(normalized_genre)
        if row is not None:
            sets.append("search=?")
            values.append(library.normalize_text(
                f"{row['title'] or ''} {row['artist'] or ''} {row['album'] or ''} {genre}"
            ))
    if payload.bpm is not None:
        sets.append("bpm=?")
        values.append(payload.bpm)
    if payload.energy_score is not None:
        sets.append("energy_score=?")
        values.append(max(1, min(10, payload.energy_score)))
    if not sets:
        raise HTTPException(status_code=422, detail="Nenhum campo informado.")
    sets.append("manual_override=1")
    with closing(library.connect()) as conn:
        cursor = conn.execute(
            f"UPDATE tracks SET {','.join(sets)} WHERE id=? OR file_path=?",
            (*values, track_id, track_id),
        )
        conn.commit()
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Faixa não encontrada.")
    return {"status": "updated"}


@router.get("/api/library/stream/{track_id}")
def api_stream(track_id: str, request: Request):
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT path,file_path FROM tracks WHERE id=? OR file_path=?", (track_id, track_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Faixa não encontrada.")
    path = row["file_path"] or row["path"]
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Arquivo de áudio não encontrado.")
    size = os.path.getsize(path)
    range_header = request.headers.get("range")
    start = 0
    end = size - 1
    status_code = 200
    headers = {"Accept-Ranges": "bytes"}
    if range_header:
        match = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if match:
            status_code = 206
            if match.group(1):
                start = int(match.group(1))
            if match.group(2):
                end = int(match.group(2))
            end = min(end, size - 1)
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            headers["Content-Length"] = str(end - start + 1)
    else:
        headers["Content-Length"] = str(size)

    def iterator():
        with open(path, "rb") as audio:
            audio.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = audio.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    media_type = "audio/mpeg"
    if path.lower().endswith(".flac"):
        media_type = "audio/flac"
    elif path.lower().endswith(".m4a"):
        media_type = "audio/mp4"
    elif path.lower().endswith(".ogg"):
        media_type = "audio/ogg"
    elif path.lower().endswith(".aac"):
        media_type = "audio/aac"
    elif path.lower().endswith(".wav"):
        media_type = "audio/wav"
    return StreamingResponse(iterator(), status_code=status_code, headers=headers, media_type=media_type)


@router.post("/api/playlists/generate")
def api_generate(payload: GenerateRequest):
    try:
        return generate_set(payload.genres, payload.profile, payload.target_minutes,
                            [{"position": x.position, "track_id": x.track_id} for x in payload.locked_tracks],
                            payload.prioritize_harmony)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/playlists/swap-candidates")
def api_swap(payload: SwapRequest):
    pool = candidate_pool(payload.genres)
    preferred = payload.preferred_genre
    excluded = {str(x) for x in payload.exclude_track_ids}

    def distance(track):
        score = abs((track["energy_score"] or 1) - payload.target_energy) * 2.0
        if track["bpm"] and payload.target_bpm:
            score += abs(float(track["bpm"]) - payload.target_bpm) / 10.0
        if preferred and track["genre_normalized"] == preferred:
            score -= 2.0
        return score

    candidates = [track for track in pool if str(track["id"]) not in excluded]
    candidates.sort(key=distance)
    return candidates[:5]


@router.post("/api/playlists")
def api_save(payload: SavePlaylistRequest):
    with closing(library.connect()) as conn:
        cursor = conn.execute(
            "INSERT INTO playlists(name,profile,genres_json,target_minutes,total_duration_sec) "
            "VALUES (?,?,?,?,?)",
            (payload.name, payload.profile, json.dumps(payload.genres, ensure_ascii=False),
             payload.target_minutes, payload.total_duration_sec),
        )
        playlist_id = cursor.lastrowid
        for item in payload.tracks:
            track = item.get("track", item)
            conn.execute(
                "INSERT INTO playlist_tracks(playlist_id,track_id,position,phase,locked) VALUES (?,?,?,?,?)",
                (playlist_id, str(track["id"]), int(item["position"]), item.get("phase", "warmup"),
                 1 if item.get("locked") else 0),
            )
        conn.commit()
    return {"id": playlist_id, "status": "saved"}


@router.get("/api/playlists")
def api_list():
    with closing(library.connect()) as conn:
        rows = conn.execute("SELECT * FROM playlists ORDER BY created_at DESC").fetchall()
    return [{
        "id": r["id"], "name": r["name"], "profile": r["profile"],
        "genres": json.loads(r["genres_json"]), "target_minutes": r["target_minutes"],
        "total_duration_sec": r["total_duration_sec"], "created_at": r["created_at"],
    } for r in rows]


@router.get("/api/playlists/{playlist_id}")
def api_detail(playlist_id: int):
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Playlist não encontrada.")
        track_rows = conn.execute(
            "SELECT pt.*,t.*,t.id AS track_id FROM playlist_tracks pt JOIN tracks t ON t.id=pt.track_id "
            "WHERE pt.playlist_id=? ORDER BY pt.position",
            (playlist_id,),
        ).fetchall()
        cue_rows = conn.execute(
            "SELECT track_id,slot,label,position_ms,color FROM track_cues WHERE track_id IN "
            "(SELECT track_id FROM playlist_tracks WHERE playlist_id=?) ORDER BY slot",
            (playlist_id,),
        ).fetchall()
    cues = {}
    for cue in cue_rows:
        cues.setdefault(cue["track_id"], []).append({
            "slot": cue["slot"], "label": cue["label"],
            "position_ms": cue["position_ms"], "color": cue["color"],
        })
    tracks = [{
        "position": r["position"], "phase": r["phase"], "locked": bool(r["locked"]),
        "track": valid_track(r),
    } for r in track_rows]
    for item in tracks:
        item["track"]["cues"] = cues.get(item["track"]["id"], [])
    return {
        "id": row["id"], "name": row["name"], "profile": row["profile"],
        "genres": json.loads(row["genres_json"]), "target_minutes": row["target_minutes"],
        "total_duration_sec": row["total_duration_sec"], "tracks": tracks,
    }


@router.delete("/api/playlists/{playlist_id}")
def api_delete(playlist_id: int):
    with closing(library.connect()) as conn:
        cursor = conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
        conn.commit()
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Playlist não encontrada.")
    return {"status": "deleted"}


def rekordbox_location(path):
    clean = path.replace("\\", "/").lstrip("/")
    return f"file://localhost/{urllib.parse.quote(clean, safe='/:')}"


def _resolved_tracks(tracks):
    ids = []
    by_id = {}
    for item in tracks:
        track = item.get("track", item)
        track_id = str(track.get("id", ""))
        if not track_id:
            raise HTTPException(status_code=422, detail="A exportação contém uma faixa sem identificador.")
        ids.append(track_id)
        by_id[track_id] = item
    if not ids:
        raise HTTPException(status_code=422, detail="Adicione faixas ao set antes de exportar.")
    marks = ",".join("?" for _ in set(ids))
    with closing(library.connect()) as conn:
        rows = conn.execute(f"SELECT * FROM tracks WHERE id IN ({marks})", list(set(ids))).fetchall()
    resolved = {row["id"]: valid_track(row) for row in rows}
    if any(track_id not in resolved for track_id in ids):
        raise HTTPException(status_code=404, detail="Uma ou mais faixas não estão mais na biblioteca.")
    result = []
    for item in tracks:
        original = item.get("track", item)
        result.append({**item, "track": {**resolved[str(original["id"])], **{
            key: value for key, value in original.items()
            if key in {"position", "phase", "locked"}
        }}})
    return result


def _safe_track_name(value, fallback):
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", value or fallback).strip().rstrip(". ")
    return clean[:150] or fallback


def _sha256(path):
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


PENDING_USB_EXPORTS = {}
USB_PLAN_TTL_SECONDS = 600


def plan_usb_export(name, tracks, destination_dir=None, remove_stale=False):
    resolved_tracks = _resolved_tracks(tracks)
    destination = Path(destination_dir).expanduser().resolve() if destination_dir else config.EXPORT_DIR.resolve()
    folder = destination / slugify(name)
    expected = []
    total_bytes = 0
    unchanged = 0
    changed = 0
    for index, item in enumerate(resolved_tracks, 1):
        track = item.get("track", item)
        source = Path(track["file_path"]).resolve()
        if not source.is_file():
            raise HTTPException(status_code=404, detail=f"Arquivo de origem indisponível: {source.name}")
        filename = f"{index:02d} - {_safe_track_name(track.get('artist'), 'Desconhecido')} - {_safe_track_name(track.get('title'), source.stem)}{source.suffix.lower()}"
        target = folder / filename
        digest = _sha256(source)
        action = "new"
        size = source.stat().st_size
        if target.is_file():
            if target.stat().st_size == size and _sha256(target) == digest:
                action = "unchanged"
                unchanged += 1
            else:
                action = "changed"
                changed += 1
                total_bytes += size
        else:
            total_bytes += size
        target_exists = target.is_file()
        expected.append({
            "source": str(source), "target": str(target), "size": size, "sha256": digest,
            "action": action, "target_exists": target_exists,
            "target_size": target.stat().st_size if target_exists else None,
            "target_sha256": _sha256(target) if target_exists else None,
        })

    expected_paths = {os.path.normcase(item["target"]) for item in expected}
    stale = []
    if folder.is_dir():
        stale = [
            str(path) for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in library.SUPPORTED_EXTENSIONS
            and os.path.normcase(str(path.resolve())) not in expected_paths
        ]
    token = secrets.token_urlsafe(24)
    PENDING_USB_EXPORTS[token] = {
        "created": time.monotonic(), "folder": str(folder), "files": expected,
        "stale": stale, "remove_stale": bool(remove_stale),
    }
    now = time.monotonic()
    for key, value in list(PENDING_USB_EXPORTS.items()):
        if now - value["created"] > USB_PLAN_TTL_SECONDS:
            PENDING_USB_EXPORTS.pop(key, None)
    copy_count = len(expected) - unchanged
    return {
        "status": "confirmation_required", "plan_id": token, "folder": str(folder),
        "new_count": sum(item["action"] == "new" for item in expected),
        "changed_count": changed, "unchanged_count": unchanged,
        "stale_count": len(stale), "estimated_seconds": round(total_bytes / (15 * 1024 * 1024), 1),
        "copy_count": copy_count,
    }


def confirm_usb_export(plan_id, remove_stale=False):
    plan = PENDING_USB_EXPORTS.pop(plan_id, None)
    if not plan or time.monotonic() - plan["created"] > USB_PLAN_TTL_SECONDS:
        raise HTTPException(status_code=410, detail="A confirmação expirou. Gere uma nova prévia.")
    for item in plan["files"]:
        source = Path(item["source"])
        target = Path(item["target"])
        if not source.is_file() or source.stat().st_size != item["size"] or _sha256(source) != item["sha256"]:
            raise HTTPException(status_code=409, detail=f"A faixa mudou após a prévia: {source.name}. Gere outra prévia.")
        if target.is_file() != item["target_exists"]:
            raise HTTPException(status_code=409, detail=f"O destino mudou após a prévia: {target.name}. Gere outra prévia.")
        if item["target_exists"] and (
            target.stat().st_size != item["target_size"] or _sha256(target) != item["target_sha256"]
        ):
            raise HTTPException(status_code=409, detail=f"O destino mudou após a prévia: {target.name}. Gere outra prévia.")
    folder = Path(plan["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in plan["files"]:
        source = Path(item["source"])
        target = Path(item["target"])
        if item["action"] == "unchanged":
            continue
        temporary = target.with_name(target.name + ".part")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"Falha ao copiar {source.name}: {exc}") from exc
        copied += 1
    trashed = 0
    if remove_stale and plan["stale"]:
        try:
            from send2trash import send2trash
        except ImportError as exc:
            raise HTTPException(status_code=501, detail="Instale send2trash para remover arquivos com segurança.") from exc
        for path in plan["stale"]:
            stale_path = Path(path)
            try:
                if stale_path.exists() and stale_path.parent.resolve() == folder.resolve():
                    send2trash(str(stale_path))
                    trashed += 1
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"Falha ao enviar {stale_path.name} à Lixeira: {exc}") from exc
    return {"status": "exported", "path": str(folder), "copied": copied,
            "unchanged": len(plan["files"]) - copied, "sent_to_trash": trashed}


def export_tracks(playlist_name, tracks, format, destination_dir=None):
    destination = Path(destination_dir).expanduser().resolve() if destination_dir else config.EXPORT_DIR
    destination.mkdir(parents=True, exist_ok=True)
    normalized = []
    for item in tracks:
        track = item.get("track", item)
        normalized.append((item, track))
    if format == "m3u8":
        target = destination / f"{slugify(playlist_name)}.m3u8"
        lines = ["#EXTM3U", f"#PLAYLIST:{playlist_name}"]
        for item, track in normalized:
            artist = track.get("artist") or "Desconhecido"
            title = track.get("title") or Path(track["file_path"]).stem
            lines.append(f"#EXTINF:{int(track.get('duration_sec') or 0)},{artist} - {title}")
            lines.append(track["file_path"].replace("\\", "/"))
        target.write_text("\n".join(lines), encoding="utf-8")
        return str(target)
    if format == "rekordbox_xml":
        target = destination / f"rekordbox_set_{slugify(playlist_name)}.xml"
        root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
        ET.SubElement(root, "PRODUCT", Name=config.APP_TITLE, Version="1.0.0", Company="Custom")
        collection = ET.SubElement(root, "COLLECTION", Entries=str(len(normalized)))
        playlists = ET.SubElement(root, "PLAYLISTS")
        node = ET.SubElement(playlists, "NODE", Type="1", Name=playlist_name, Entries=str(len(normalized)))
        for index, (item, track) in enumerate(normalized, 1):
            track_id = str(index)
            path = track["file_path"]
            rekordbox_track = ET.SubElement(collection, "TRACK",
                           TrackID=track_id,
                           Name=track.get("title") or Path(path).stem,
                           Artist=track.get("artist") or "",
                           Genre=track.get("genre_normalized") or "",
                           TotalTime=str(int(track.get("duration_sec") or 0)),
                           AverageBpm=str(int(round(track.get("bpm") or 0))),
                           Comments=f"[Energia: {track.get('energy_score') or 0}/10 | {track.get('genre_normalized') or ''}]",
                           Location=rekordbox_location(path))
            for cue in track.get("cues", []):
                position = max(0, int(cue.get("position_ms", 0))) / 1000
                color = str(cue.get("color", "#EF4444")).lstrip("#")
                try:
                    red, green, blue = (int(color[i:i + 2], 16) for i in (0, 2, 4))
                except ValueError:
                    red, green, blue = (239, 68, 68)
                ET.SubElement(rekordbox_track, "POSITION_MARK",
                              Name=str(cue.get("label") or "Hot Cue"), Type="0",
                              Start=f"{position:.3f}", Num=str(max(0, int(cue.get("slot", 1)) - 1)),
                              Red=str(red), Green=str(green), Blue=str(blue))
            ET.SubElement(node, "TRACK", Key=track_id)
        payload = minidom.parseString(ET.tostring(root, encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8")
        target.write_bytes(payload)
        return str(target)
    if format == "usb_folder":
        tracks = _resolved_tracks(tracks)
        folder = destination / slugify(playlist_name)
        folder.mkdir(parents=True, exist_ok=True)
        for index, (item, track) in enumerate(normalized, 1):
            source = Path(track["file_path"])
            if not source.is_file():
                continue
            artist = _safe_track_name(track.get("artist"), "Desconhecido")
            title = _safe_track_name(track.get("title"), source.stem)
            target = folder / f"{index:02d} - {artist} - {title}{source.suffix.lower()}"
            shutil.copy2(source, target)
        return str(folder)
    raise HTTPException(status_code=422, detail="Formato de exportação inválido.")


@router.post("/api/playlists/{playlist_id}/export")
def api_export_saved(playlist_id: int, payload: ExportRequest):
    detail = api_detail(playlist_id)
    if payload.format == "usb_folder":
        return plan_usb_export(payload.name or detail["name"], detail["tracks"], payload.destination_dir, payload.remove_stale)
    return {"status": "exported", "path": export_tracks(
        detail["name"], detail["tracks"], payload.format, payload.destination_dir)}


@router.post("/api/playlists/export-preview")
def api_export_preview(payload: ExportRequest):
    name = payload.name or "Set"
    if payload.format == "usb_folder":
        return plan_usb_export(name, payload.tracks, payload.destination_dir, payload.remove_stale)
    return {"status": "exported", "path": export_tracks(
        name, payload.tracks, payload.format, payload.destination_dir)}


@router.post("/api/playlists/export-confirm")
def api_export_confirm(payload: ConfirmExportRequest):
    return confirm_usb_export(payload.plan_id, payload.remove_stale)
