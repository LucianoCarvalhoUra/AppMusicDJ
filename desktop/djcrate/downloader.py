"""Downloads (antigo ms-downloader), agora chamando o yt-dlp direto, sem .bat."""
import asyncio
import json
import logging
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TCON, TIT2, TPE1, TRCK
from .library import index_single_file, infer_genre
from pydantic import BaseModel, model_validator

from . import bridge, config, dialogs, library, tools
from .analyzer import start_analysis
from .hub import hub

log = logging.getLogger("djcrate.downloader")
router = APIRouter(prefix="/api/download", tags=["download"])

# 1 = vídeo MP4 | 3 = MP3 | 4 = playlist MP3 | 7 = atualizar yt-dlp | 9 = dividir em faixas
SPLIT_OPTION = "9"
ALLOWED_OPTIONS = {"1", "3", "4", "7", "9"}
AUDIO_OPTIONS = {"3", "4", "9"}
MULTI_OPTIONS = {"1", "3", "4"}  # opções que aceitam vários links de uma vez
MAX_TRACKS = 300
MAX_LINKS = 50

# Depois de separar as faixas, o MP3 do mix completo é descartado.
# Troque para True se quiser guardar o mix inteiro também.
KEEP_FULL_MIX_AFTER_SPLIT = False

UPDATE_LABEL = "Atualizando yt-dlp"

_download_slots: Optional[asyncio.Semaphore] = None


def get_download_slots() -> asyncio.Semaphore:
    """Cria o semáforo dentro do loop em execução."""
    global _download_slots
    if _download_slots is None:
        _download_slots = asyncio.Semaphore(config.MAX_PARALLEL_DOWNLOADS)
    return _download_slots


PCT_REGEX = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
DEST_REGEX = re.compile(r"Destination:\s+(.+)")
FILE_DEST_REGEX = re.compile(
    r'(?:\[ExtractAudio\]\s+Destination:|\[Merger\]\s+Merging formats into)\s+"?(.+?\.(?:mp3|mp4))"?\s*$',
    re.IGNORECASE,
)
ITEM_REGEX = re.compile(r"Downloading item (\d+) of (\d+)", re.IGNORECASE)
CHAPTERS_FOUND_REGEX = re.compile(r"(\d+)\s+chapters?\s+found", re.IGNORECASE)
SPLIT_DEST_REGEX = re.compile(
    r"\[SplitChapters\]\s+Chapter\s+(\d+);\s+Destination:\s+(.+?\.mp3)\s*$", re.IGNORECASE
)
SECTION_PREFIX_REGEX = re.compile(r"^(\d+)\s*-\s*(.+)$")

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_WINDOWS_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}

# (trechos em minúsculas procurados no log, mensagem amigável)
ERROR_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("private video", "video unavailable", "this video is unavailable", "has been removed"),
     "Vídeo indisponível, privado ou removido."),
    (("confirm your age", "age-restricted", "age restricted"),
     "O vídeo tem restrição de idade e não pôde ser baixado."),
    (("not a bot", "sign in to confirm"),
     "O YouTube pediu verificação anti-robô. Use o botão \"Atualizar yt-dlp\" e tente novamente."),
    (("http error 403", "http error 429", "too many requests"),
     "O YouTube recusou ou limitou a requisição. Aguarde alguns minutos e use o botão \"Atualizar yt-dlp\"."),
    (("unsupported url",),
     "Link não suportado. Use o link de um vídeo ou playlist válido."),
    (("is not a valid url", "invalid url"),
     "O link informado não é válido."),
    (("ffmpeg not found", "ffprobe and ffmpeg not found", "ffmpeg is not installed", "ffmpeg could not be found"),
     "FFmpeg não encontrado. Reinstale o aplicativo."),
    (("permission denied", "winerror 5", "access is denied"),
     "Sem permissão para gravar na pasta de destino. Escolha outra pasta."),
    (("no space left", "not enough space"),
     "Sem espaço em disco na pasta de destino."),
    (("getaddrinfo failed", "urlopen error", "timed out", "unable to download"),
     "Falha de conexão com a internet durante o download."),
    (("nenhum link informado", "no url provided"),
     "Informe o link antes de iniciar."),
]


# ---------------------------------------------------------------------------
# Modelos e validação
# ---------------------------------------------------------------------------
class TrackSpec(BaseModel):
    index: int = 1
    title: str = ""
    start: float
    end: float


class BatchJobRequest(BaseModel):
    url: str = ""
    urls: Optional[list[str]] = None
    option: str = "3"
    output_dir: Optional[str] = None
    tracks: Optional[list[TrackSpec]] = None
    mix_title: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def normalize_fields(cls, data):
        """Aceita nomes alternativos do front. Campos extras (genre, album) são ignorados."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if data.get("option") is None and data.get("mode") is not None:
            data["option"] = data["mode"]
        if data.get("option") is not None:
            data["option"] = str(data["option"]).strip()
        if not data.get("output_dir"):
            data["output_dir"] = data.get("folder") or data.get("path") or None
        if data.get("url") is None:
            data["url"] = ""
        return data


def validate_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise HTTPException(status_code=422, detail="Informe o link antes de iniciar.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(status_code=422, detail="O link deve começar com http:// ou https://")
    if any(ch in url for ch in ('"', "\n", "\r", "\x00")):
        raise HTTPException(status_code=422, detail="O link contém caracteres inválidos.")
    return url


def clean_url_list(urls: Optional[list[str]]) -> list[str]:
    """Remove vazios e repetidos, mantendo a ordem."""
    return list(dict.fromkeys(u.strip() for u in (urls or []) if u and u.strip()))


def validate_request(req: BatchJobRequest) -> None:
    if req.option not in ALLOWED_OPTIONS:
        raise HTTPException(
            status_code=422,
            detail="Modo de download não suportado. Use 1 (vídeo), 3 (MP3), 4 (playlist MP3), 7 (atualizar) ou 9 (dividir em faixas).",
        )

    if req.urls is not None:
        if req.option not in MULTI_OPTIONS:
            raise HTTPException(status_code=422, detail="Vários links só funcionam nas opções 1, 3 e 4.")
        if req.tracks is not None:
            raise HTTPException(status_code=422, detail="Não é possível combinar vários links com lista de faixas.")
        cleaned = clean_url_list(req.urls)
        if not cleaned:
            raise HTTPException(status_code=422, detail="Informe ao menos um link.")
        if len(cleaned) > MAX_LINKS:
            raise HTTPException(status_code=422, detail=f"Limite de {MAX_LINKS} links por envio.")
        for link in cleaned:
            validate_url(link)
    elif req.option != "7":
        validate_url(req.url)

    if req.output_dir and any(ch in req.output_dir for ch in ("\n", "\r", "\x00")):
        raise HTTPException(status_code=422, detail="A pasta de destino contém caracteres inválidos.")

    if req.tracks is not None:
        if req.option != SPLIT_OPTION:
            raise HTTPException(status_code=422, detail="A lista de faixas só vale para a opção 9.")
        if not req.tracks:
            raise HTTPException(status_code=422, detail="Selecione ao menos uma faixa para baixar.")
        if len(req.tracks) > MAX_TRACKS:
            raise HTTPException(status_code=422, detail=f"Limite de {MAX_TRACKS} faixas por download.")
        for track in req.tracks:
            if track.start < 0 or track.end <= track.start:
                raise HTTPException(status_code=422, detail=f"Intervalo de tempo inválido na faixa {track.index}.")


def safe_filename(name: str, fallback: str = "Faixa", max_len: int = 120) -> str:
    """Remove caracteres proibidos no Windows e nomes reservados."""
    cleaned = INVALID_FILENAME_CHARS.sub("", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = cleaned[:max_len].strip(" .")
    if cleaned.upper() in RESERVED_WINDOWS_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned or fallback


def resolve_target_dir(custom_dir: Optional[str]) -> Path:
    if custom_dir and custom_dir.strip():
        target = Path(custom_dir.strip().strip('"')).expanduser().resolve()
    else:
        target = config.DEFAULT_MUSIC_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


# ---------------------------------------------------------------------------
# Progresso
# ---------------------------------------------------------------------------
async def publish_progress(
    job_id: str,
    track_label: str,
    status: str,
    progress: float,
    message: str,
    file_path: str = "",
    detail: str = "",
) -> None:
    await hub.update(
        {
            "job_id": job_id,
            "track_label": track_label,
            "status": status,
            "progress": round(min(100.0, max(0.0, progress)), 1),
            "message": message,
            "detail": detail,
            "file_path": file_path,
        }
    )


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------
def apply_id3_tags_if_needed(mp3_path: Path) -> tuple[str, str]:
    """Preenche só título e artista quando faltam (deduzidos de 'Artista - Título')."""
    stem_parts = mp3_path.stem.split(" - ", 1)
    artist = stem_parts[0].strip() if len(stem_parts) == 2 else "DJ Import"
    title = stem_parts[1].strip() if len(stem_parts) == 2 else mp3_path.stem

    try:
        tags = ID3(mp3_path)
    except ID3NoHeaderError:
        tags = ID3()

    if "TIT2" not in tags:
        tags.add(TIT2(encoding=3, text=title))
    if "TPE1" not in tags:
        tags.add(TPE1(encoding=3, text=artist))
    existing_genre_frame = tags.get("TCON")
    existing_genre_values = getattr(existing_genre_frame, "text", [])
    existing_genre = str(existing_genre_values[0]).strip() if existing_genre_values else ""
    if existing_genre.lower() in {"", "music", "m?sica", "musica", "audio", "video"}:
        artist_frame = tags.get("TPE1")
        artist_values = getattr(artist_frame, "text", [])
        tagged_artist = str(artist_values[0]).strip() if artist_values else artist
        album_frame = tags.get("TALB")
        album_values = getattr(album_frame, "text", [])
        album = str(album_values[0]).strip() if album_values else mp3_path.parent.name
        detected_genre = infer_genre(Path(mp3_path), tagged_artist, album)
        if detected_genre:
            tags.delall("TCON")
            tags.add(TCON(encoding=3, text=detected_genre))
    tags.save(mp3_path, v2_version=4)
    # Regra pos-download: ajusta todas as tags, calcula BPM/energia/waveform e atualiza o banco imediatamente
    index_single_file(mp3_path)

    return artist, title


def tag_split_track(mp3_path: Path, album: str) -> tuple[str, str]:
    """
    Tags de uma faixa separada. O nome do arquivo é 'NN - Artista - Título'
    (ou 'NN - Título'). Sobrescreve qualquer título herdado do vídeo completo.
    """
    stem = mp3_path.stem
    prefix = SECTION_PREFIX_REGEX.match(stem)
    number = prefix.group(1) if prefix else ""
    name = (prefix.group(2) if prefix else stem).strip()

    parts = name.split(" - ", 1)
    artist = parts[0].strip() if len(parts) == 2 else ""
    title = parts[1].strip() if len(parts) == 2 else name

    try:
        tags = ID3(mp3_path)
    except ID3NoHeaderError:
        tags = ID3()

    tags.delall("TIT2")
    tags.add(TIT2(encoding=3, text=title))
    if artist:
        tags.delall("TPE1")
        tags.add(TPE1(encoding=3, text=artist))
    elif "TPE1" not in tags:
        tags.add(TPE1(encoding=3, text="DJ Import"))
    tags.delall("TALB")
    tags.add(TALB(encoding=3, text=album))
    if number:
        tags.delall("TRCK")
        tags.add(TRCK(encoding=3, text=str(int(number))))
    tags.save(mp3_path, v2_version=4)

    final_artist = artist or str(tags.get("TPE1", "DJ Import"))
    return final_artist, title


async def index_after_download(paths: list[Path]) -> None:
    """Coloca os arquivos recém-baixados no índice da biblioteca e agenda a exportação para o Rekordbox."""
    if not paths:
        return
    try:
        await asyncio.to_thread(library.index_files, [str(p) for p in paths], True)
        await asyncio.to_thread(start_analysis)
        bridge.schedule_export()
        from .enricher import auto_enrichment_enabled, enrich_track

        if auto_enrichment_enabled():
            async def enrich_downloaded_tracks():
                for path in paths:
                    track_id = library.track_id_for(str(path))
                    try:
                        await asyncio.to_thread(enrich_track, track_id)
                        await hub.broadcast_json({"type": "track_enriched", "job_id": None, "track_id": track_id})
                    except Exception:
                        log.exception("Enriquecimento automático falhou para %s.", path)

            asyncio.create_task(enrich_downloaded_tracks())
    except Exception:
        log.exception("Falha ao indexar os arquivos baixados")


# ---------------------------------------------------------------------------
# Erros
# ---------------------------------------------------------------------------
def explain_error(lines: list[str], return_code: Optional[int]) -> tuple[str, str]:
    """Devolve (mensagem amigável, detalhe técnico)."""
    error_lines = [ln for ln in lines if "error" in ln.lower()]
    detail = " | ".join((error_lines or lines)[-3:])[:400]
    haystack = " ".join(lines).lower()

    for needles, friendly in ERROR_HINTS:
        if any(n in haystack for n in needles):
            return friendly, detail

    if error_lines:
        return "O download falhou. Veja os detalhes técnicos abaixo.", detail
    return f"O download não foi concluído (código {return_code}).", detail


def same_path(a: Path, b: Optional[Path]) -> bool:
    if b is None:
        return False
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return str(a) == str(b)


def collect_split_chapters(
    chapter_files: list[Path],
    full_mix: Optional[Path],
    target_dir: Path,
    started_at: float,
    allow_scan: bool = False,
) -> list[Path]:
    """
    Faixas separadas pelo yt-dlp: as detectadas no log. A varredura das subpastas (plano B, quando o log
    falha em informar os arquivos) só é permitida se o log confirmou que havia capítulos; sem isso ela
    poderia pegar arquivos de outros downloads.
    """
    found: dict[str, Path] = {}
    for p in chapter_files:
        if p.exists() and not same_path(p, full_mix):
            found[str(p)] = p

    if not found and allow_scan and full_mix is not None:
        for p in target_dir.rglob("*.mp3"):
            try:
                if p.stat().st_mtime >= started_at and not same_path(p, full_mix):
                    found[str(p)] = p
            except OSError:
                continue

    return sorted(found.values(), key=lambda p: p.name.lower())


# ---------------------------------------------------------------------------
# Prévia das faixas (capítulos) de um vídeo
# ---------------------------------------------------------------------------
TIMESTAMP_LINE_RE = re.compile(
    r"(?:^|[\s\-\[\(\|?])((?:\d{1,2}:)?\d{1,2}:\d{2})(?:[\]\)\-\|\s?]+)(.+)$"
)


def _parse_ts_seconds(ts: str) -> float:
    parts = [int(x) for x in ts.strip().split(":")]
    if len(parts) == 3:
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    return 0.0


def parse_description_chapters(description: str, total_duration: float) -> list[dict]:
    """Extrai tracklist com timestamps (ex: 00:00 Livin on a Prayer) da descricao do video."""
    entries: list[tuple[float, str]] = []
    for raw_line in (description or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = TIMESTAMP_LINE_RE.search(line)
        if not m:
            continue
        sec = _parse_ts_seconds(m.group(1))
        name = re.sub(r"^[\d\s.\-\)\]]+", "", m.group(2)).strip(" -|?")
        if len(name) >= 2:
            entries.append((sec, name))

    # Remove duplicados e ordena por tempo
    dedup: list[tuple[float, str]] = []
    seen_t: set[int] = set()
    for sec, name in sorted(entries, key=lambda x: x[0]):
        key = int(sec)
        if key not in seen_t:
            seen_t.add(key)
            dedup.append((sec, name))

    if len(dedup) < 2:
        return []

    chapters: list[dict] = []
    for idx, (start_t, name) in enumerate(dedup):
        end_t = dedup[idx + 1][0] if idx + 1 < len(dedup) else (total_duration if total_duration > start_t else start_t + 240.0)
        if end_t - start_t >= 25.0:
            chapters.append({
                "title": name,
                "start_time": round(start_t, 2),
                "end_time": round(end_t, 2),
            })
    return chapters


def split_audio_by_silence_or_chapters(
    mp3_path: Path,
    chapters: list[dict],
    album_title: str,
) -> list[Path]:
    """Divide um MP3 longo usando capitulos extraidos ou deteccao de silencio via ffmpeg."""
    ffmpeg = tools.ffmpeg_exe() if hasattr(tools, "ffmpeg_exe") else "ffmpeg"
    out_dir = mp3_path.parent
    segments: list[tuple[float, float, str]] = []

    if chapters:
        for idx, ch in enumerate(chapters, 1):
            st = float(ch.get("start_time") or 0.0)
            en = float(ch.get("end_time") or 0.0)
            t_name = re.sub(r'[\\/:*?"<>|]+', " ", str(ch.get("title") or f"Faixa {idx:02d}")).strip()
            if en > st + 15.0:
                segments.append((st, en, f"{idx:02d} - {t_name}"))
    else:
        # Fallback: detecta pausas de silencio (>= 1.8s a -36dB)
        cmd_det = [
            ffmpeg, "-hide_banner", "-i", str(mp3_path),
            "-af", "silencedetect=noise=-36dB:d=1.8",
            "-f", "null", "-",
        ]
        _, _, stderr = tools.run_capture(cmd_det, timeout=180)
        silences: list[tuple[float, float]] = []
        cur_start: Optional[float] = None
        for ln in stderr.splitlines():
            ms = re.search(r"silence_start:\s*([0-9.]+)", ln)
            me = re.search(r"silence_end:\s*([0-9.]+)", ln)
            if ms:
                cur_start = float(ms.group(1))
            elif me and cur_start is not None:
                silences.append((cur_start, float(me.group(1))))
                cur_start = None

        cut_points = [0.0]
        for s_start, s_end in silences:
            mid = (s_start + s_end) / 2.0
            if mid - cut_points[-1] >= 75.0:
                cut_points.append(mid)

        if len(cut_points) >= 2:
            clean_album = re.sub(r'[\\/:*?"<>|]+', " ", album_title).strip()[:45] or "Album"
            for idx in range(len(cut_points)):
                st = cut_points[idx]
                en = cut_points[idx + 1] if idx + 1 < len(cut_points) else 0.0
                segments.append((st, en, f"{idx + 1:02d} - {clean_album} (Parte {idx + 1:02d})"))

    created_files: list[Path] = []
    for st, en, safe_name in segments:
        dest = out_dir / f"{safe_name}.mp3"
        cmd_cut = [ffmpeg, "-y", "-v", "error", "-ss", f"{st:.2f}"]
        if en > st:
            cmd_cut += ["-to", f"{en:.2f}"]
        cmd_cut += ["-i", str(mp3_path), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(dest)]
        code, _, _ = tools.run_capture(cmd_cut, timeout=180)
        if code == 0 and dest.exists() and dest.stat().st_size > 10_000:
            created_files.append(dest)

    if created_files:
        try:
            library.index_files([str(p) for p in created_files], True)
        except Exception as exc:
            log.warning("Falha ao indexar faixas divididas: %s", exc)
        if not KEEP_FULL_MIX_AFTER_SPLIT:
            try:
                mp3_path.unlink(missing_ok=True)
            except Exception:
                pass
    return created_files


def fetch_chapters(url: str) -> dict:
    cmd = [
        *tools.ytdlp_cmd(),
        *tools.base_flags(),
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        "--print", "%(title)s",
        "--print", "%(duration)s",
        "--print", "%(chapters)j",
        "--", url,
    ]
    try:
        code, stdout, stderr = tools.run_capture(cmd, timeout=90)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="A consulta ao YouTube demorou demais. Tente novamente.")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="yt-dlp não encontrado. Reinstale o aplicativo.")

    out_lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    if code != 0 or len(out_lines) < 3:
        friendly, _ = explain_error(stderr.splitlines(), code)
        raise HTTPException(status_code=422, detail=friendly)

    title = out_lines[0]
    try:
        duration = float(out_lines[1])
    except ValueError:
        duration = 0.0

    chapters: list[dict] = []
    try:
        raw = json.loads(out_lines[2])
    except json.JSONDecodeError:
        raw = None

    if not raw:
        cmd_desc = [
            *tools.ytdlp_cmd(),
            *tools.base_flags(),
            "--no-playlist",
            "--skip-download",
            "--no-warnings",
            "--print", "%(description)s",
            "--", url,
        ]
        c_d, out_d, _ = tools.run_capture(cmd_desc, timeout=60)
        if c_d == 0 and out_d.strip():
            desc_chapters = parse_description_chapters(out_d, duration)
            if desc_chapters:
                return {"title": title, "duration": duration, "chapters": desc_chapters}

    if isinstance(raw, list):
        for position, chapter in enumerate(raw, start=1):
            try:
                start = float(chapter.get("start_time", 0))
                end = float(chapter.get("end_time", 0))
            except (TypeError, ValueError, AttributeError):
                continue
            if end <= start:
                continue
            chapters.append(
                {
                    "index": position,
                    "title": str(chapter.get("title") or f"Faixa {position:02d}").strip(),
                    "start": start,
                    "end": end,
                    "duration": end - start,
                }
            )

    return {
        "title": title,
        "duration": duration,
        "has_chapters": len(chapters) > 0,
        "chapters": chapters,
    }


# ---------------------------------------------------------------------------
# Opção 9 com lista de faixas: baixa o mix uma vez e corta com o ffmpeg
# ---------------------------------------------------------------------------
def cut_track(src: Path, dst: Path, start: float, end: float) -> tuple[bool, str]:
    ffmpeg = tools.ffmpeg_exe()
    if not ffmpeg:
        return False, "ffmpeg não encontrado"
    duration = max(0.5, end - start)
    cmd = [
        ffmpeg,
        "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", str(src),
        "-t", f"{duration:.3f}",
        "-c", "copy",
        "-map_metadata", "-1",
        str(dst),
    ]
    try:
        code, _, stderr = tools.run_capture(cmd, timeout=300)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, str(exc)

    ok = code == 0 and dst.exists() and dst.stat().st_size > 0
    return ok, stderr.strip()[-200:]


async def run_split_with_tracks(job_id: str, req: BatchJobRequest, target_dir: Path) -> None:
    tracks = req.tracks or []
    total = len(tracks)
    state = {"label": (req.mix_title or req.url).strip(), "best": 1.0, "reported": -1}
    last_lines: list[str] = []
    work_dir = target_dir / f"_work_{job_id[:8]}"

    async def report(status: str, pct: float, message: str, force: bool = False) -> None:
        value = max(state["best"], min(99.0, pct))
        state["best"] = value
        if not force and status == "downloading" and int(value) <= state["reported"]:
            return
        state["reported"] = int(value)
        await publish_progress(job_id, state["label"], status, value, message)

    if not tools.ffmpeg_exe():
        await publish_progress(job_id, state["label"], "error", 0.0, "ffmpeg não encontrado. Reinstale o aplicativo.")
        return

    async def on_line(line: str) -> None:
        last_lines.append(line)
        del last_lines[:-40]
        pct_match = PCT_REGEX.search(line)
        if pct_match:
            raw_pct = float(pct_match.group(1))
            await report("downloading", raw_pct * 0.60, f"Baixando o mix completo: {raw_pct:.0f}%")
        elif "[ExtractAudio]" in line or "Converting" in line:
            await report("converting", 65.0, "Convertendo o mix para MP3 (pode demorar)...", force=True)

    try:
        command = tools.build_command("3", req.url.strip(), work_dir)
        return_code = await tools.run_command(command, on_line)

        candidates = list(work_dir.glob("*.mp3")) if work_dir.exists() else []
        full_mp3 = max(candidates, key=lambda p: p.stat().st_size, default=None)
        if full_mp3 is None:
            friendly, detail = explain_error(last_lines, return_code)
            await publish_progress(job_id, state["label"], "error", state["best"], friendly, detail=detail)
            return

        album = safe_filename(req.mix_title or full_mp3.stem, "Mix", 80)
        state["label"] = album
        album_dir = target_dir / album
        album_dir.mkdir(parents=True, exist_ok=True)

        await report("converting", 70.0, f"Separando {total} faixa(s)...", force=True)

        outputs: list[Path] = []
        failures: list[str] = []
        for position, track in enumerate(tracks, start=1):
            name = safe_filename(track.title, f"Faixa {track.index:02d}")
            out_path = album_dir / f"{track.index:02d} - {name}.mp3"
            ok, err = await asyncio.to_thread(cut_track, full_mp3, out_path, track.start, track.end)
            if ok:
                outputs.append(out_path)
            else:
                failures.append(f"{track.index:02d} - {name}: {err or 'falha no ffmpeg'}")
            await report(
                "converting",
                70 + 29 * position / total,
                f"Separando faixa {position}/{total}: {name}",
                force=True,
            )

        for out_path in outputs:
            try:
                tag_split_track(out_path, album)
            except Exception:
                log.exception("Falha ao gravar tags ID3 em %s", out_path)

        notes: list[str] = []
        if KEEP_FULL_MIX_AFTER_SPLIT:
            try:
                shutil.move(str(full_mp3), str(album_dir / f"{album} (mix completo).mp3"))
            except OSError as exc:
                notes.append(f"Não foi possível guardar o mix completo: {exc}")
        shutil.rmtree(work_dir, ignore_errors=True)

        if return_code != 0:
            notes.append(f"O processo terminou com código {return_code}, mas o mix foi baixado normalmente.")
        if failures:
            notes.append("Faixas com falha: " + " | ".join(failures))

        if not outputs:
            await publish_progress(
                job_id, album, "error", state["best"],
                "Não foi possível separar nenhuma faixa. Veja os detalhes técnicos.",
                detail=" ".join(notes),
            )
            return

        await index_after_download(outputs)

        message = f"Concluído: {len(outputs)} faixa(s) salva(s) em {album_dir}"
        if failures:
            message += f" ({len(failures)} falharam)"
        await publish_progress(job_id, album, "completed", 100.0, message, str(album_dir), " ".join(notes))

    except Exception as exc:
        log.exception("Falha na separação de faixas do job %s", job_id)
        shutil.rmtree(work_dir, ignore_errors=True)
        await publish_progress(
            job_id, state["label"], "error", state["best"], "Erro inesperado ao separar as faixas.", detail=str(exc)
        )


# ---------------------------------------------------------------------------
# Job principal
# ---------------------------------------------------------------------------
def _sanitize_album_folder_name(raw_name: str, fallback: str = "Album Dividido") -> str:
    """Gera nome seguro e limpo de subpasta para o album/mix dividido."""
    name = (raw_name or "").strip()
    if not name or name.startswith("http://") or name.startswith("https://"):
        name = fallback
    name = re.sub(r'[\\/:*?"<>|]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .-_")
    if not name:
        name = fallback
    return name[:90].strip(" .-_") or fallback


def _resolve_split_album_dir(base_dir: Path, req_output_dir: Optional[str], album_label: str) -> Path:
    """Quando o destino estiver na raiz ou vazio na opcao dividir, cria subpasta com o nome do album."""
    default_root = Path(config.DEFAULT_MUSIC_DIR).resolve()
    resolved_base = base_dir.resolve()
    req_clean = (req_output_dir or "").strip()

    is_at_root = (
        not req_clean
        or resolved_base == default_root
        or str(resolved_base).lower() == str(default_root).lower()
    )
    if not is_at_root:
        return base_dir

    folder_name = _sanitize_album_folder_name(album_label)
    album_dir = base_dir / folder_name
    album_dir.mkdir(parents=True, exist_ok=True)
    return album_dir


async def run_batch_process(job_id: str, req: BatchJobRequest) -> None:
    is_update = req.option == "7"
    is_split = req.option == SPLIT_OPTION
    state = {
        "label": UPDATE_LABEL if is_update else (req.url.strip() or f"Opção {req.option}"),
        "idx": 1,
        "total": 1,
        "best": 1.0,
        "reported": -1,
        "chapters_total": 0,
        "chapters_done": 0,
    }

    async def report(
        status: str, frac: float, message: str, force: bool = False, absolute: bool = False
    ) -> None:
        """
        frac = fração (0..1) da faixa atual, ou do progresso total quando absolute=True.
        O progresso global nunca diminui.
        """
        if absolute:
            overall = frac * 100
        else:
            overall = (state["idx"] - 1 + frac) / max(1, state["total"]) * 100
        pct = max(state["best"], min(99.0, overall))
        state["best"] = pct
        if not force and status == "downloading" and int(pct) <= state["reported"]:
            return
        state["reported"] = int(pct)
        await publish_progress(job_id, state["label"], status, pct, message)

    try:
        raw_target = Path(config.DEFAULT_MUSIC_DIR if is_update else resolve_target_dir(req.output_dir))
        if is_split and not is_update:
            album_hint = (req.mix_title or "").strip()
            if not album_hint and req.url.strip():
                try:
                    ch_info = await asyncio.to_thread(fetch_chapters, validate_url(req.url))
                    if isinstance(ch_info, dict) and ch_info.get("title"):
                        album_hint = str(ch_info["title"])
                        state["label"] = album_hint
                except Exception:
                    album_hint = ""
            target_dir = _resolve_split_album_dir(raw_target, req.output_dir, album_hint or state["label"])
        else:
            target_dir = raw_target
    except OSError as exc:
        await publish_progress(job_id, state["label"], "error", 0.0, "Não foi possível usar a pasta informada.", detail=str(exc))
        return

    if is_update:
        start_msg = "Verificando atualização do yt-dlp..."
    else:
        start_msg = f"Iniciando. Salvando em: {target_dir}"
    await publish_progress(job_id, state["label"], "downloading", 1.0, start_msg)

    if not tools.ytdlp_available():
        await publish_progress(
            job_id, state["label"], "error", 0.0, "yt-dlp não encontrado. Reinstale o aplicativo.",
            detail=" ".join(tools.ytdlp_cmd()),
        )
        return

    # Opção 9 com lista de faixas escolhida na tela: baixa o mix e corta com o ffmpeg
    if is_split and req.tracks:
        await run_split_with_tracks(job_id, req, target_dir)
        return

    started_at = time.time() - 2  # margem para diferenças de relógio do sistema de arquivos
    command = tools.build_command(req.option, req.url.strip(), target_dir)
    expected_ext = ".mp3" if req.option in AUDIO_OPTIONS else (".mp4" if req.option == "1" else "")

    download_scale = 0.60 if is_split else 0.85
    convert_frac = 0.65 if is_split else 0.92
    convert_msg = (
        "Convertendo para MP3 (pode demorar em mixes longos)..." if is_split else "Convertendo para MP3..."
    )

    detected_files: list[Path] = []
    chapter_files: list[Path] = []
    last_lines: list[str] = []
    ctx: dict = {"full_mix": None, "already_exists": False}

    async def handle_line(line: str) -> None:
        last_lines.append(line)
        del last_lines[:-40]
        lowered = line.lower()

        if "has already been downloaded" in lowered or "already in target format" in lowered:
            ctx["already_exists"] = True

        item_match = ITEM_REGEX.search(line)
        if item_match:
            state["idx"] = int(item_match.group(1))
            state["total"] = max(1, int(item_match.group(2)))

        if not is_update:
            dest_match = DEST_REGEX.search(line)
            if dest_match:
                extracted_name = Path(dest_match.group(1).strip()).stem
                if extracted_name:
                    state["label"] = extracted_name

        file_match = FILE_DEST_REGEX.search(line)
        if file_match:
            found_path = Path(file_match.group(1).strip())
            detected_files.append(found_path)
            if is_split:
                ctx["full_mix"] = found_path

        if is_split:
            total_match = CHAPTERS_FOUND_REGEX.search(line)
            if total_match:
                state["chapters_total"] = int(total_match.group(1))
                await report(
                    "converting", 0.70, f"Separando {state['chapters_total']} faixas...",
                    force=True, absolute=True,
                )

            split_match = SPLIT_DEST_REGEX.search(line)
            if split_match:
                chapter_files.append(Path(split_match.group(2).strip()))
                state["chapters_done"] += 1
                done = state["chapters_done"]
                chapters_total = max(state["chapters_total"], done)
                pct = 70 + 29 * (done / chapters_total)
                await report(
                    "converting", pct / 100, f"Separando faixas: {done}/{chapters_total}",
                    force=True, absolute=True,
                )

        pct_match = PCT_REGEX.search(line)
        if pct_match and not is_update:
            raw_pct = float(pct_match.group(1))
            suffix = f" (faixa {state['idx']}/{state['total']})" if state["total"] > 1 else ""
            await report("downloading", raw_pct / 100 * download_scale, f"Baixando{suffix}: {raw_pct:.0f}%")
        elif "[ExtractAudio]" in line or "Converting" in line:
            await report("converting", convert_frac, convert_msg, force=True)
        elif "[Merger]" in line:
            await report("converting", convert_frac, "Unindo vídeo e áudio...", force=True)

    try:
        return_code = await tools.run_command(command, handle_line)
        full_mix: Optional[Path] = ctx["full_mix"]

        # ---------- Opção 9 sem lista (usa --split-chapters do yt-dlp) ----------
        if is_split:
            chapters = collect_split_chapters(
                chapter_files, full_mix, target_dir, started_at,
                allow_scan=state["chapters_total"] >= 2 and return_code == 0,
            )
            if len(chapters) >= 2:
                album_name = chapters[0].parent.name
                for mp3_file in chapters:
                    try:
                        tag_split_track(mp3_file, album_name)
                    except Exception:
                        log.exception("Falha ao gravar tags ID3 em %s", mp3_file)

                notes: list[str] = []
                if full_mix is not None and full_mix.exists() and not KEEP_FULL_MIX_AFTER_SPLIT:
                    try:
                        full_mix.unlink()
                        notes.append("O MP3 do mix completo foi removido após a separação.")
                    except OSError as exc:
                        notes.append(f"Não foi possível remover o mix completo: {exc}")
                if return_code != 0:
                    notes.append(f"O processo terminou com código {return_code}, mas as faixas foram geradas normalmente.")

                await index_after_download(chapters)
                state["label"] = album_name
                await publish_progress(
                    job_id, album_name, "completed", 100.0,
                    f"Concluído: {len(chapters)} faixas salvas em {chapters[0].parent}",
                    str(chapters[0].parent), " ".join(notes),
                )
                return

        # ---------- Fluxo padrão (opções 1, 3, 4, 7 e 9 sem capítulos) ----------
        # Primeiro usa o caminho que o próprio yt-dlp informou no log. Isso evita pegar
        # arquivos de outros downloads que rodam em paralelo na mesma pasta.
        produced: dict[str, Path] = {}
        for p in detected_files:
            if p.exists():
                produced[str(p)] = p
        # Só recorre à data de modificação se o yt-dlp terminou com sucesso mas o log não revelou o arquivo
        # (com erro, qualquer arquivo recente na pasta seria de outro download).
        if not produced and expected_ext and return_code == 0:
            for p in target_dir.glob(f"*{expected_ext}"):
                try:
                    if p.stat().st_mtime >= started_at:
                        produced[str(p)] = p
                except OSError:
                    continue
        for produced_path in produced.values():
            index_single_file(produced_path)
        files = sorted(produced.values(), key=lambda p: p.stat().st_mtime, reverse=True)

        if files or return_code == 0:
            final_file_str = ""
            for media_file in files:
                if media_file.suffix.lower() == ".mp3":
                    try:
                        apply_id3_tags_if_needed(media_file)
                    except Exception:
                        log.exception("Falha ao gravar tags ID3 em %s", media_file)
                final_file_str = str(media_file)
                state["label"] = media_file.stem

            await index_after_download(files)

            detail = ""
            if is_update:
                message = "yt-dlp atualizado (ou já estava na versão mais recente)."
            elif is_split:
                message = "Este vídeo não tem capítulos, então não foi possível separar as faixas. Salvo como arquivo único."
                detail = (
                    "Só é possível dividir vídeos com capítulos. O YouTube cria capítulos quando a descrição "
                    "tem uma lista de tempos começando em 0:00."
                )
            elif files:
                message = f"Concluído: {len(files)} arquivo(s) salvo(s) em {target_dir}"
            elif ctx["already_exists"]:
                message = "Este arquivo já existia na pasta de destino."
            else:
                message = f"Concluído em: {target_dir}"

            if return_code != 0:
                extra = f"O processo terminou com código {return_code}, mas o arquivo foi gerado normalmente."
                detail = f"{detail} {extra}".strip()
            if req.option == SPLIT_OPTION and not req.tracks and final_file_str and Path(final_file_str).exists():
                p_mix = Path(final_file_str)
                if p_mix.stat().st_size > 12 * 1024 * 1024:
                    await publish_progress(job_id, state["label"], "running", 95.0, "Dividindo ?lbum em faixas individuais...")
                    try:
                        detected_chapters: list[dict] = []
                        try:
                            info = await asyncio.to_thread(fetch_chapters, validate_url(req.url))
                            if isinstance(info, dict) and info.get("chapters"):
                                detected_chapters = list(info["chapters"])
                        except Exception:
                            detected_chapters = []
                        split_list = await asyncio.to_thread(
                            split_audio_by_silence_or_chapters,
                            p_mix,
                            detected_chapters,
                            state["label"],
                        )
                        if split_list:
                            await index_after_download(split_list)
                            final_file_str = str(split_list[0])
                            message = f"?lbum dividido em {len(split_list)} faixas!"
                    except Exception as split_exc:
                        log.warning("Falha parcial ao dividir ?lbum %s: %s", p_mix, split_exc)
            await publish_progress(job_id, state["label"], "completed", 100.0, message, final_file_str, detail)
        else:
            friendly, detail = explain_error(last_lines, return_code)
            # Mantém o último progresso: a barra não volta para 0%
            await publish_progress(job_id, state["label"], "error", state["best"], friendly, detail=detail)

    except Exception as exc:
        log.exception("Falha na execução do job %s", job_id)
        await publish_progress(
            job_id, state["label"], "error", state["best"], "Erro inesperado no serviço de download.", detail=str(exc)
        )


async def run_job_queued(job_id: str, req: BatchJobRequest) -> None:
    """Respeita o limite de downloads simultâneos; os demais aguardam vaga."""
    slots = get_download_slots()
    if slots.locked():
        label = UPDATE_LABEL if req.option == "7" else (req.url.strip() or f"Opção {req.option}")
        await publish_progress(job_id, label, "queued", 0.0, "Aguardando vaga na fila...")
    async with slots:
        await run_batch_process(job_id, req)


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
@router.post("")
@router.post("/start")
async def start_download(req: BatchJobRequest, background_tasks: BackgroundTasks):
    validate_request(req)

    urls = clean_url_list(req.urls) if req.urls is not None else [req.url.strip()]

    created: list[dict] = []
    for link in urls:
        job_req = req.model_copy(update={"url": link, "urls": None})
        job_id = uuid.uuid4().hex
        label = UPDATE_LABEL if req.option == "7" else (link or f"Opção {req.option}")

        hub.register(
            {
                "job_id": job_id,
                "track_label": label,
                "status": "queued",
                "progress": 0.0,
                "message": "Na fila...",
                "detail": "",
                "file_path": "",
            }
        )
        background_tasks.add_task(run_job_queued, job_id, job_req)
        created.append({"job_id": job_id, "track": label})

    return {
        "status": "started",
        "job_id": created[0]["job_id"],
        "track": created[0]["track"],
        "jobs": created,
    }


@router.get("/chapters")
async def download_chapters(url: str):
    clean_url = validate_url(url)
    return await asyncio.to_thread(fetch_chapters, clean_url)


@router.get("/ytdlp-version")
async def ytdlp_version():
    version = await asyncio.to_thread(tools.ytdlp_version)
    return {"version": version}


@router.get("/status/{job_id}")
async def download_status(job_id: str):
    job = hub.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return job


@router.get("/select-folder")
async def select_folder():
    selected = await asyncio.to_thread(
        dialogs.pick_folder, "Selecione a pasta para salvar os downloads", str(config.DEFAULT_MUSIC_DIR)
    )
    return {"path": selected}
