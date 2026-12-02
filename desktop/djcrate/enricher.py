import io
import logging
import threading
import time
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from mutagen import File as MutagenFile
from mutagen.id3 import APIC, ID3, TDRC, TCON
from PIL import Image
from pydantic import BaseModel

from . import config, library

log = logging.getLogger("djcrate.enricher")
router = APIRouter(prefix="/api/library/tracks", tags=["enrichment"])
settings_router = APIRouter(prefix="/api/library/enrichment", tags=["enrichment"])
USER_AGENT = f"AppMusicDJ/{__import__('djcrate').__version__} (local music library)"
MAX_ART_BYTES = 12 * 1024 * 1024
MUSICBRAINZ_LOCK = threading.Lock()
LAST_MUSICBRAINZ_REQUEST = 0.0


def _musicbrainz_match(client: httpx.Client, title: str, artist: str) -> dict:
    global LAST_MUSICBRAINZ_REQUEST
    with MUSICBRAINZ_LOCK:
        delay = 1.0 - (time.monotonic() - LAST_MUSICBRAINZ_REQUEST)
        if delay > 0:
            time.sleep(delay)
        LAST_MUSICBRAINZ_REQUEST = time.monotonic()
    escaped_title = title.replace("\\", "\\\\").replace('"', '\\"')
    escaped_artist = artist.replace("\\", "\\\\").replace('"', '\\"')
    response = client.get(
        "https://musicbrainz.org/ws/2/recording/",
        params={
            "query": f'recording:"{escaped_title}" AND artist:"{escaped_artist}"',
            "fmt": "json", "limit": 5, "inc": "releases+tags",
        },
    )
    response.raise_for_status()
    recordings = response.json().get("recordings", [])
    if not recordings:
        raise HTTPException(status_code=404, detail="Nenhuma correspondência encontrada no MusicBrainz.")
    candidates = [item for item in recordings if int(item.get("score", 0)) >= 90]
    if not candidates:
        raise HTTPException(status_code=404, detail="Correspondência de metadados insuficiente para aplicar.")
    return candidates[0]


def _best_genre(match: dict) -> str:
    tags = match.get("tags", [])
    if not tags:
        return ""
    ranked = sorted(tags, key=lambda tag: int(tag.get("count", 0)), reverse=True)
    return str(ranked[0].get("name", "")).strip()


def _cover_bytes(client: httpx.Client, releases: list[dict]) -> bytes | None:
    for release in releases:
        release_id = release.get("id")
        if not release_id:
            continue
        response = client.get(f"https://coverartarchive.org/release/{release_id}/front-500")
        if response.status_code == 404:
            continue
        response.raise_for_status()
        if len(response.content) > MAX_ART_BYTES:
            raise HTTPException(status_code=413, detail="A capa recebida excede o limite de tamanho.")
        return response.content
    return None


def enrich_track(track_id: str) -> dict:
    with closing(library.connect()) as conn:
        row = conn.execute(
            "SELECT id,path,title,artist,album,genre,year,cover_art_path FROM tracks WHERE id=?", (track_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Faixa não encontrada.")
    if not Path(row["path"]).is_file():
        raise HTTPException(status_code=404, detail="O arquivo de áudio não está disponível.")
    if not row["title"] or not row["artist"]:
        raise HTTPException(status_code=422, detail="A faixa precisa de título e artista para buscar metadados.")

    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(12.0, connect=5.0), follow_redirects=True
        ) as client:
            match = _musicbrainz_match(client, row["title"], row["artist"])
            releases = match.get("releases", [])
            year = next(
                (str(release.get("date", ""))[:4] for release in releases if release.get("date")),
                "",
            )
            genre = _best_genre(match) if not row["genre"] else ""
            art = _cover_bytes(client, releases)
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        log.warning("MusicBrainz/Cover Art Archive indisponível: %s", exc)
        raise HTTPException(status_code=502, detail="Falha ao consultar MusicBrainz/Cover Art Archive.") from exc

    cover_path = None
    if art:
        try:
            image = Image.open(io.BytesIO(art)).convert("RGB")
            image.thumbnail((500, 500))
            cover_dir = config.DATA_DIR / "covers"
            cover_dir.mkdir(parents=True, exist_ok=True)
            cover_file = cover_dir / f"{track_id}.jpg"
            image.save(cover_file, format="JPEG", quality=90, optimize=True)
            cover_path = str(cover_file)
        except Exception as exc:
            log.warning("A resposta do Cover Art Archive não é uma imagem válida: %s", exc)
            raise HTTPException(status_code=502, detail="A capa recebida não pôde ser processada.") from exc

    if year or genre or cover_path:
        path = Path(row["path"])
        try:
            audio = MutagenFile(path)
            if audio is None:
                raise HTTPException(status_code=422, detail="Formato de áudio não compatível com tags.")
            if path.suffix.lower() == ".mp3":
                if audio.tags is None:
                    audio.add_tags()
                if year and not row["year"]:
                    audio.tags.add(TDRC(encoding=3, text=year))
                if cover_path:
                    audio.tags.delall("APIC")
                    audio.tags.add(APIC(
                        encoding=3, mime="image/jpeg", type=3, desc="Cover",
                        data=Path(cover_path).read_bytes(),
                    ))
            else:
                easy_audio = MutagenFile(path, easy=True)
                if easy_audio is None:
                    raise HTTPException(status_code=422, detail="Formato de áudio não compatível com tags.")
                if easy_audio.tags is None:
                    easy_audio.add_tags()
                if year and not row["year"]:
                    easy_audio.tags["date"] = [year]
                if genre:
                    easy_audio.tags["genre"] = [genre]
                easy_audio.save()
            if genre and path.suffix.lower() == ".mp3":
                audio.tags.add(TCON(encoding=3, text=genre))
                audio.save()
        except HTTPException:
            raise
        except Exception as exc:
            log.exception("Falha ao gravar metadados em %s.", path)
            raise HTTPException(status_code=500, detail="Não foi possível gravar as tags no arquivo.") from exc

    with closing(library.connect()) as conn:
        if year and not row["year"]:
            conn.execute("UPDATE tracks SET year=? WHERE id=?", (year, track_id))
        if genre and not row["genre"]:
            from .scanner import normalize_genre
            conn.execute(
                "UPDATE tracks SET genre=?,genre_raw=?,genre_normalized=?,search=? WHERE id=?",
                (genre, genre, normalize_genre(genre),
                 library.normalize_text(
                     f"{row['title']} {row['artist']} {row['album'] or ''} {genre}"
                 ), track_id),
            )
        if cover_path:
            conn.execute("UPDATE tracks SET cover_art_path=? WHERE id=?", (cover_path, track_id))
        conn.commit()
    return {"status": "enriched", "year": year or row["year"], "cover_available": bool(cover_path)}


@router.post("/{track_id}/enrich")
def api_enrich_track(track_id: str):
    return enrich_track(track_id)


@router.get("/{track_id}/cover")
def api_track_cover(track_id: str):
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT cover_art_path FROM tracks WHERE id=?", (track_id,)).fetchone()
    if not row or not row["cover_art_path"]:
        raise HTTPException(status_code=404, detail="Capa não encontrada.")
    cover = Path(row["cover_art_path"]).resolve()
    cover_root = (config.DATA_DIR / "covers").resolve()
    if cover_root not in cover.parents or not cover.is_file():
        raise HTTPException(status_code=404, detail="Capa não encontrada.")
    return FileResponse(cover, media_type="image/jpeg")


_BG_ENRICH_LOCK = threading.Lock()
_BG_ENRICH_RUNNING = False


def _background_enrich_worker() -> None:
    """Varre silenciosamente faixas sem capa, ano ou genero em baixa prioridade."""
    global _BG_ENRICH_RUNNING
    try:
        with connect() as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(tracks)").fetchall()]
            conds = ["COALESCE(year, '') = ''", "COALESCE(genre, '') = ''"]
            if "cover_path" in cols:
                conds.append("COALESCE(cover_path, '') = ''")
            where_sql = " OR ".join(conds)
            rows = conn.execute(
                f"SELECT id FROM tracks WHERE ({where_sql}) AND COALESCE(title, '') != '' ORDER BY rowid DESC"
            ).fetchall()

        for row in rows:
            if not auto_enrichment_enabled():
                break
            track_id = row[0] if isinstance(row, tuple) else row["id"]
            try:
                enrich_track(str(track_id))
            except Exception:
                # Silencioso: ignora faixas nao encontradas no MusicBrainz sem travar a fila
                pass
            time.sleep(0.35)
    except Exception as exc:
        log.debug("Worker silencioso de enriquecimento finalizado: %s", exc)
    finally:
        with _BG_ENRICH_LOCK:
            _BG_ENRICH_RUNNING = False


def trigger_background_enrichment() -> None:
    """Inicia a varredura em background caso ainda nao esteja rodando."""
    global _BG_ENRICH_RUNNING
    if not auto_enrichment_enabled():
        return
    with _BG_ENRICH_LOCK:
        if _BG_ENRICH_RUNNING:
            return
        _BG_ENRICH_RUNNING = True
    t = threading.Thread(target=_background_enrich_worker, name="djcrate-bg-enrich", daemon=True)
    t.start()


class AutoEnrichRequest(BaseModel):
    enabled: bool


@settings_router.get("/auto")
def get_auto_enrichment():
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key='auto_enrich'").fetchone()
    return {"enabled": bool(row and row["value"] == "1")}


@settings_router.post("/auto")
def set_auto_enrichment(payload: AutoEnrichRequest):
    with closing(library.connect()) as conn:
        conn.execute(
            "INSERT INTO app_settings(key,value) VALUES('auto_enrich',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if payload.enabled else "0",),
        )
        conn.commit()
    if payload.enabled:
        trigger_background_enrichment()
    return {"enabled": payload.enabled}


def auto_enrichment_enabled() -> bool:
    with closing(library.connect()) as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key='auto_enrich'").fetchone()
    return bool(row and row["value"] == "1")
