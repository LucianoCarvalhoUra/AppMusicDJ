"""Intelig?ncia Artificial: DJ Copilot (Set por Prompt) & Descoberta de Links para Download."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from typing import Any, Optional

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import tools
from .library import connect

log = logging.getLogger("djcrate.ai_copilot")
router = APIRouter(prefix="/api/ai", tags=["ai"])


# ---------------------------------------------------------------------------
# Modelos de Entrada/Sa?da
# ---------------------------------------------------------------------------
class AiSettingsPayload(BaseModel):
    provider: str = "ollama"  # ollama | gemini | claude | local_smart
    model: str = ""
    api_key: str = ""
    ollama_url: str = "http://localhost:11434"


class PromptSetRequest(BaseModel):
    prompt: str
    duration_minutes: int = 30
    max_tracks: int = 15


class FindLinksRequest(BaseModel):
    query: str
    limit: int = 8
    mode: str = "all"  # all | playlist | track


# ---------------------------------------------------------------------------
# Persist?ncia de Configura??es de IA no SQLite
# ---------------------------------------------------------------------------
def _ensure_settings_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )


def load_ai_settings() -> dict[str, str]:
    defaults = {
        "provider": "ollama",
        "model": "",
        "api_key": "",
        "ollama_url": "http://localhost:11434",
    }
    try:
        with connect() as conn:
            _ensure_settings_table(conn)
            for k in defaults:
                row = conn.execute(
                    "SELECT value FROM app_settings WHERE key = ?", (f"ai_{k}",)
                ).fetchone()
                if row and row[0] is not None:
                    defaults[k] = str(row[0])
    except Exception:
        pass
    return defaults


@router.get("/settings")
def get_ai_settings() -> dict[str, Any]:
    cfg = load_ai_settings()
    masked_key = ""
    if cfg["api_key"]:
        k = cfg["api_key"]
        masked_key = f"{k[:4]}...{k[-4:]}" if len(k) > 8 else "****"
    return {
        "provider": cfg["provider"],
        "model": cfg["model"],
        "ollama_url": cfg["ollama_url"],
        "has_api_key": bool(cfg["api_key"]),
        "masked_api_key": masked_key,
    }


@router.post("/settings")
def save_ai_settings(payload: AiSettingsPayload) -> dict[str, str]:
    with connect() as conn:
        _ensure_settings_table(conn)
        current = load_ai_settings()
        final_key = payload.api_key.strip() if payload.api_key.strip() else current["api_key"]
        updates = {
            "ai_provider": payload.provider.strip() or "ollama",
            "ai_model": payload.model.strip(),
            "ai_api_key": final_key,
            "ai_ollama_url": (payload.ollama_url.strip() or "http://localhost:11434").rstrip("/"),
        }
        for k, v in updates.items():
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, v),
            )
        conn.commit()
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Cliente Unificado de LLM (Ollama Local / Gemini / Claude)
# ---------------------------------------------------------------------------
def _extract_json_block(text: str) -> Any:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if m:
            return json.loads(m.group(1))
        raise


def _call_llm(system_prompt: str, user_prompt: str) -> Optional[str]:
    cfg = load_ai_settings()
    provider = cfg["provider"]
    api_key = cfg["api_key"]
    model = cfg["model"]

    try:
        if provider == "gemini" and api_key:
            mdl = model or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={api_key}"
            body = {
                "contents": [{"parts": [{"text": f"{system_prompt}\n\n{user_prompt}"}]}],
                "generationConfig": {"temperature": 0.3},
            }
            with httpx.Client(timeout=45) as client:
                r = client.post(url, json=body)
                r.raise_for_status()
                data = r.json()
                return data["candidates"][0]["content"]["parts"][0]["text"]

        if provider == "claude" and api_key:
            mdl = model or "claude-3-5-haiku-latest"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = {
                "model": mdl,
                "max_tokens": 1800,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            with httpx.Client(timeout=45) as client:
                r = client.post("https://api.anthropic.com/v1/messages", headers=headers, json=body)
                r.raise_for_status()
                data = r.json()
                return data["content"][0]["text"]

        if provider == "ollama":
            base_url = cfg["ollama_url"]
            with httpx.Client(timeout=45) as client:
                mdl = model
                if not mdl:
                    tags_r = client.get(f"{base_url}/api/tags", timeout=3)
                    if tags_r.status_code == 200:
                        models = tags_r.json().get("models") or []
                        if models:
                            mdl = models[0]["name"]
                if not mdl:
                    return None
                r = client.post(
                    f"{base_url}/api/chat",
                    json={
                        "model": mdl,
                        "stream": False,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                    },
                )
                r.raise_for_status()
                return r.json().get("message", {}).get("content", "")
    except Exception as exc:
        log.warning("LLM indispon?vel (%s), usando motor inteligente local: %s", provider, exc)
    return None


# ---------------------------------------------------------------------------
# 1. DJ COPILOT: Gerador de Set por Prompt Natural
# ---------------------------------------------------------------------------
def _fallback_smart_set(prompt: str, tracks: list[dict], max_tracks: int) -> dict[str, Any]:
    """Motor determin?stico inteligente caso Ollama/API externa n?o esteja configurado."""
    q = prompt.lower()
    keywords = [w for w in re.findall(r"[a-z?-?0-9]+", q) if len(w) >= 3]
    ascending = any(w in q for w in ("subindo", "crescente", "esquenta", "aquecimento", "pico", "explos"))
    chill = any(w in q for w in ("calmo", "sunset", "lounge", "leve", "ambiente"))

    scored = []
    for t in tracks:
        hay = f"{t['title']} {t['artist']} {t['album']} {t['genre']}".lower()
        hits = sum(2 for kw in keywords if kw in hay)
        bpm = float(t.get("bpm") or 110)
        energy = int(t.get("energy") or 5)
        if chill and energy <= 6:
            hits += 2
        if ascending and energy >= 6:
            hits += 1
        scored.append((hits, bpm, energy, t))

    scored.sort(key=lambda x: (-x[0], x[1] if ascending else -x[1]))
    chosen = [item[3] for item in scored[:max_tracks]]
    if ascending:
        chosen.sort(key=lambda x: (int(x.get("energy") or 5), float(x.get("bpm") or 110)))

    result_tracks = []
    for idx, t in enumerate(chosen):
        note = "Abertura de clima" if idx == 0 else f"Transi??o suave ({t.get('bpm') or '?'} BPM ? {t.get('genre') or 'Geral'})"
        result_tracks.append({**t, "ai_note": note})

    return {
        "title": f"Set IA: {prompt[:48]}",
        "strategy": "Sele??o inteligente por afinidade sem?ntica, progress?o de BPM e curva de energia.",
        "source": "motor-local",
        "tracks": result_tracks,
    }


@router.post("/generate-set")
def ai_generate_set(req: PromptSetRequest) -> dict[str, Any]:
    prompt = req.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Descreva o estilo ou clima do set desejado.")

    with connect() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(tracks)").fetchall()]
        sel_cols = [c for c in ["id", "title", "artist", "album", "genre", "bpm", "energy", "camelot_key", "duration", "path"] if c in cols]
        rows = conn.execute(f"SELECT {', '.join(sel_cols)} FROM tracks LIMIT 250").fetchall()

    if not rows:
        raise HTTPException(status_code=404, detail="Sua biblioteca ainda n?o possui m?sicas indexadas.")

    tracks = [dict(zip(sel_cols, r)) for r in rows]
    track_map = {str(t["id"]): t for t in tracks}

    compact_catalog = [
        {
            "id": str(t["id"]),
            "title": t.get("title", ""),
            "artist": t.get("artist", ""),
            "genre": t.get("genre", ""),
            "bpm": t.get("bpm", 0),
            "energy": t.get("energy", 5),
            "key": t.get("camelot_key", ""),
        }
        for t in tracks[:160]
    ]

    sys_prompt = (
        "Voc? ? um DJ profissional especialista em pista, harmonia Camelot e leitura de p?blico. "
        "Dado o cat?logo JSON da biblioteca do usu?rio e um pedido de set, selecione e ordene as melhores faixas. "
        "Responda EXCLUSIVAMENTE em JSON v?lido no formato: "
        '{"title": "Nome do Set", "strategy": "Resumo curto da narrativa musical", '
        '"items": [{"id": "id_da_faixa", "note": "Motivo curto da escolha/transi??o"}]}'
    )
    user_prompt = (
        f"Pedido do DJ: {prompt}\n"
        f"Dura??o alvo: {req.duration_minutes} minutos (m?ximo {req.max_tracks} faixas).\n"
        f"Cat?logo dispon?vel:\n{json.dumps(compact_catalog, ensure_ascii=False)}"
    )

    raw_reply = _call_llm(sys_prompt, user_prompt)
    if raw_reply:
        try:
            parsed = _extract_json_block(raw_reply)
            items = parsed.get("items") or []
            ordered = []
            for it in items:
                tid = str(it.get("id", ""))
                if tid in track_map:
                    ordered.append({**track_map[tid], "ai_note": it.get("note", "")})
            if ordered:
                return {
                    "title": parsed.get("title") or f"Set IA: {prompt[:45]}",
                    "strategy": parsed.get("strategy") or "",
                    "source": "llm",
                    "tracks": ordered[: req.max_tracks],
                }
        except Exception as exc:
            log.warning("Falha ao interpretar JSON do LLM no set: %s", exc)

    return _fallback_smart_set(prompt, tracks, req.max_tracks)


# ---------------------------------------------------------------------------
# 2. DESCOBERTA DE LINKS PARA DOWNLOAD (AI Music Finder + yt-dlp search)
# ---------------------------------------------------------------------------
def _expand_search_queries(user_query: str, mode: str) -> list[str]:
    """Usa IA para transformar pedido natural (ex: '?lbum do Bon Jovi') em buscas precisas no YouTube."""
    sys_prompt = (
        "Voc? ? um assistente de curadoria musical para DJs. "
        "Converta o pedido do usu?rio em 2 ou 3 termos de busca altamente eficazes para encontrar ?lbuns completos, "
        "playlists ou ?udios oficiais no YouTube. "
        'Responda APENAS um array JSON de strings, ex.: ["Bon Jovi Greatest Hits full album", "Bon Jovi Slippery When Wet full album"]'
    )
    raw = _call_llm(sys_prompt, f"Pedido: {user_query} | Modo: {mode}")
    if raw:
        try:
            arr = _extract_json_block(raw)
            if isinstance(arr, list) and arr:
                return [str(x).strip() for x in arr if str(x).strip()][:3]
        except Exception:
            pass

    base = user_query.strip()
    if mode == "playlist" or any(w in base.lower() for w in ("album", "?lbum", "discografia", "playlist", "colet?nea")):
        return [f"{base} full album playlist", f"{base} official audio"]
    return [f"{base} official audio", f"{base} full album"]


@router.post("/find-links")
def ai_find_download_links(req: FindLinksRequest) -> dict[str, Any]:
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Digite o artista, ?lbum ou estilo que deseja buscar.")

    if not tools.ytdlp_available():
        raise HTTPException(status_code=500, detail="yt-dlp n?o encontrado no sistema.")

    search_queries = _expand_search_queries(query, req.mode)
    per_query = max(3, min(8, req.limit))
    seen_urls: set[str] = set()
    candidates: list[dict[str, Any]] = []

    for sq in search_queries:
        cmd = [
            *tools.ytdlp_cmd(),
            "--flat-playlist",
            "--dump-single-json",
            "--no-warnings",
            f"ytsearch{per_query}:{sq}",
        ]
        try:
            code, stdout, _ = tools.run_capture(cmd, timeout=35)
            if code != 0 or not stdout.strip():
                continue
            data = json.loads(stdout)
            entries = data.get("entries") or []
            for ent in entries:
                vid = ent.get("id") or ""
                url = ent.get("webpage_url") or ent.get("url") or ""
                if url and not url.startswith("http"):
                    url = f"https://www.youtube.com/watch?v={url}"
                elif not url and vid:
                    url = f"https://www.youtube.com/watch?v={vid}"
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)

                dur = ent.get("duration") or 0
                is_long_mix = isinstance(dur, (int, float)) and dur >= 1200  # >= 20 min (?lbum full / set)
                is_playlist = "list=" in url or ent.get("_type") == "playlist"
                suggested_option = "4" if is_playlist else ("9" if is_long_mix else "3")

                candidates.append({
                    "title": ent.get("title") or "Sem t?tulo",
                    "url": url,
                    "channel": ent.get("uploader") or ent.get("channel") or "YouTube",
                    "duration": int(dur) if isinstance(dur, (int, float)) else 0,
                    "is_playlist": is_playlist,
                    "is_full_album": is_long_mix or is_playlist,
                    "suggested_option": suggested_option,
                    "matched_query": sq,
                })
        except Exception as exc:
            log.warning("Erro na busca yt-dlp (%s): %s", sq, exc)

    # Prioriza ?lbuns completos / playlists quando o pedido mencionar ?lbum
    wants_album = any(w in query.lower() for w in ("album", "?lbum", "playlist", "colet?nea", "melhores"))
    if wants_album:
        candidates.sort(key=lambda c: (not c["is_full_album"], -c["duration"]))

    return {
        "query": query,
        "expanded_queries": search_queries,
        "results": candidates[: req.limit],
    }
