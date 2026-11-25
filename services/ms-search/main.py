import asyncio
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

app = FastAPI(title="MS-Search", version="1.1.0")

load_dotenv(Path(__file__).with_name(".env"))

AUDIOUS_API = os.getenv("AUDIOUS_API", "https://discoveryprovider.audius.co/v1")
AUDIOUS_APP_NAME = os.getenv("AUDIOUS_APP_NAME", "DJCrateManager")
JAMENDO_API = "https://api.jamendo.com/v3.0"
JAMENDO_CLIENT_ID = os.getenv("JAMENDO_CLIENT_ID", "").strip()
REQUEST_TIMEOUT = httpx.Timeout(12.0, connect=5.0)


class TrackSearchResult(BaseModel):
    id: str
    source_id: str
    title: str
    artist: str
    album: str
    genre: str
    duration: str
    bitrate: int
    source: str
    download_url: str
    license: str | None = None


def format_duration(seconds: int | float) -> str:
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f"{mins}:{secs:02d}"


def normalize_audius_track(
    item: dict[str, Any], artist_filter: str = "", genre_filter: str = ""
) -> TrackSearchResult | None:
    track_id = str(item.get("id") or "")
    track_artist = str((item.get("user") or {}).get("name") or "")
    track_genre = str(item.get("genre") or "Electronic")
    title = str(item.get("title") or "").strip()

    if not track_id or not title or not track_artist or item.get("is_downloadable") is not True:
        return None
    if item.get("is_download_gated") or item.get("download_conditions"):
        return None
    if artist_filter and artist_filter.casefold() not in track_artist.casefold():
        return None
    if genre_filter and genre_filter.casefold() not in track_genre.casefold():
        return None

    return TrackSearchResult(
        id=f"audius:{track_id}",
        source_id=track_id,
        title=title,
        artist=track_artist,
        album=str(item.get("album_name") or item.get("mood") or "Single"),
        genre=track_genre,
        duration=format_duration(item.get("duration") or 0),
        bitrate=max(0, int(item.get("bitrate") or 0)),
        source="Audius",
        download_url=(
            f"{AUDIOUS_API}/tracks/{quote(track_id, safe='')}/download"
            f"?app_name={quote(AUDIOUS_APP_NAME, safe='')}"
        ),
        license=str(item.get("license") or "Download permitido pelo artista"),
    )


def normalize_jamendo_track(
    item: dict[str, Any], artist_filter: str = "", genre_filter: str = ""
) -> TrackSearchResult | None:
    track_id = str(item.get("id") or "")
    title = str(item.get("name") or "").strip()
    track_artist = str(item.get("artist_name") or "").strip()
    download_url = str(item.get("audiodownload") or "").strip()
    if (
        not track_id
        or not title
        or not track_artist
        or item.get("audiodownload_allowed") is not True
        or not download_url.startswith("https://")
    ):
        return None

    musicinfo = item.get("musicinfo") or {}
    tags = musicinfo.get("tags") or {}
    genres = tags.get("genres") or []
    track_genre = str(genres[0] if genres else "Uncategorized")
    if artist_filter and artist_filter.casefold() not in track_artist.casefold():
        return None
    if genre_filter and genre_filter.casefold() not in track_genre.casefold():
        return None

    return TrackSearchResult(
        id=f"jamendo:{track_id}",
        source_id=track_id,
        title=title,
        artist=track_artist,
        album=str(item.get("album_name") or "Single"),
        genre=track_genre,
        duration=format_duration(item.get("duration") or 0),
        bitrate=0,
        source="Jamendo",
        download_url=download_url,
        license=str(item.get("license_ccurl") or "Download permitido pelo artista"),
    )


async def search_audius(
    terms: str, artist: str, genre: str
) -> list[TrackSearchResult]:
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.get(
            f"{AUDIOUS_API}/tracks/search",
            params={"query": terms, "app_name": AUDIOUS_APP_NAME},
        )
        response.raise_for_status()

    items = (response.json().get("data") or [])[:25]
    return [
        track
        for item in items
        if (track := normalize_audius_track(item, artist, genre)) is not None
    ]


async def search_jamendo(
    terms: str, artist: str, genre: str
) -> list[TrackSearchResult]:
    if not JAMENDO_CLIENT_ID:
        return []

    params: dict[str, str | int] = {
        "client_id": JAMENDO_CLIENT_ID,
        "format": "json",
        "limit": 25,
        "search": terms,
        "include": "licenses+musicinfo",
        "audiodlformat": "mp32",
    }
    if genre:
        params["fuzzytags"] = genre

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.get(f"{JAMENDO_API}/tracks/", params=params)
        response.raise_for_status()

    items = (response.json().get("results") or [])[:25]
    return [
        track
        for item in items
        if (track := normalize_jamendo_track(item, artist, genre)) is not None
    ]


@app.get("/search")
async def search_tracks(
    q: str = Query("", description="Nome da música ou álbum"),
    artist: str = Query("", description="Nome do artista"),
    genre: str = Query("", description="Gênero musical"),
):
    terms = " ".join(part.strip() for part in (q, artist, genre) if part.strip())
    if not terms:
        raise HTTPException(status_code=400, detail="Informe música, artista ou gênero.")

    providers = [("Audius", search_audius(terms, artist, genre))]
    warnings: list[str] = []
    if JAMENDO_CLIENT_ID:
        providers.append(("Jamendo", search_jamendo(terms, artist, genre)))
    else:
        warnings.append(
            "Jamendo desativado: configure JAMENDO_CLIENT_ID em services/ms-search/.env."
        )

    outcomes = await asyncio.gather(
        *(task for _, task in providers), return_exceptions=True
    )
    results: list[TrackSearchResult] = []
    successful_providers = 0
    for (provider_name, _), outcome in zip(providers, outcomes):
        if isinstance(outcome, Exception):
            warnings.append(f"{provider_name} está indisponível nesta busca.")
            continue
        successful_providers += 1
        results.extend(outcome)

    if successful_providers == 0:
        raise HTTPException(
            status_code=502,
            detail="Os catálogos autorizados estão indisponíveis. Tente novamente.",
        )

    results.sort(key=lambda track: (track.bitrate == 0, -track.bitrate, track.title.casefold()))
    return {"count": len(results), "results": results, "warnings": warnings}


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "ms-search",
        "providers": {
            "audius": True,
            "jamendo": bool(JAMENDO_CLIENT_ID),
        },
    }
