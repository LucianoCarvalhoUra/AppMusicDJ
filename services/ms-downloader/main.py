import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

import httpx
import redis.asyncio as redis
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK
from pydantic import BaseModel, model_validator
from redis.exceptions import RedisError

app = FastAPI(title="MS-Downloader", version="3.7.0")
logger = logging.getLogger("ms-downloader")

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parents[1]

BAT_PATH = BASE_DIR / "downloader.bat"
YTDLP_PATH = BASE_DIR / "yt-dlp.exe"
FFMPEG_PATH = BASE_DIR / "ffmpeg.exe"
DEFAULT_OUTPUT_DIR = Path(
    os.getenv("MUSIC_OUTPUT_DIR", str(PROJECT_ROOT / "local_library" / "music"))
).expanduser().resolve()
DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

REDIS_URL = os.getenv("REDIS_URL", "").strip()
PROGRESS_URL = os.getenv("PROGRESS_URL", "http://127.0.0.1:3000/internal/progress")
DJ_BRIDGE_WEBHOOK = os.getenv("DJ_BRIDGE_WEBHOOK", "http://127.0.0.1:8004/sync-track")

ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]

# 1 = vídeo MP4 | 3 = MP3 | 4 = playlist MP3 | 7 = atualizar yt-dlp | 9 = dividir em faixas
SPLIT_OPTION = "9"
ALLOWED_OPTIONS = {"1", "3", "4", "7", "9"}
AUDIO_OPTIONS = {"3", "4", "9"}
MULTI_OPTIONS = {"1", "3", "4"}  # opções que aceitam vários links de uma vez
MAX_TRACKS = 300
MAX_LINKS = 50

# Quantos downloads rodam ao mesmo tempo; os demais ficam "aguardando vaga".
MAX_PARALLEL_DOWNLOADS = max(1, int(os.getenv("MAX_PARALLEL_DOWNLOADS", "2")))

# Depois de separar as faixas, o MP3 do mix completo é descartado.
# Troque para True se quiser guardar o mix inteiro também.
KEEP_FULL_MIX_AFTER_SPLIT = False

CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SUBPROCESS_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

JOBS: dict[str, dict] = {}
redis_client = redis.from_url(REDIS_URL, decode_responses=True) if REDIS_URL else None

_download_slots: Optional[asyncio.Semaphore] = None


def get_download_slots() -> asyncio.Semaphore:
    """Cria o semáforo dentro do loop em execução (evita problemas em versões antigas do Python)."""
    global _download_slots
    if _download_slots is None:
        _download_slots = asyncio.Semaphore(MAX_PARALLEL_DOWNLOADS)
    return _download_slots


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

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

UPDATE_LABEL = "Atualizando yt-dlp"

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
     "FFmpeg não encontrado. Confirme que ffmpeg.exe e ffprobe.exe estão na pasta do ms-downloader."),
    (("permission denied", "winerror 5", "access is denied"),
     "Sem permissão para gravar na pasta de destino. Escolha outra pasta."),
    (("no space left", "not enough space"),
     "Sem espaço em disco na pasta de destino."),
    (("getaddrinfo failed", "urlopen error", "timed out", "unable to download"),
     "Falha de conexão com a internet durante o download."),
    (("nenhum link informado", "no url provided"),
     "Informe o link antes de iniciar."),
]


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
        """Aceita nomes alternativos do front/gateway. Campos extras (genre, album) são ignorados."""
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
    """Os valores vão para o cmd.exe: bloqueia injeção de comando."""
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

    if req.output_dir and any(ch in req.output_dir for ch in ('"', "\n", "\r", "\x00")):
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
        target = Path(custom_dir.strip()).expanduser().resolve()
    else:
        target = DEFAULT_OUTPUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def open_windows_folder_dialog() -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    selected = filedialog.askdirectory(
        initialdir=str(DEFAULT_OUTPUT_DIR),
        title="Selecione a pasta para salvar os downloads",
    )
    root.destroy()
    return selected.replace("/", "\\") if selected else ""


async def publish_progress(
    job_id: str,
    track_label: str,
    status: str,
    progress: float,
    message: str,
    file_path: str = "",
    detail: str = "",
) -> None:
    payload = {
        "job_id": job_id,
        "track_label": track_label,
        "status": status,
        "progress": round(min(100.0, max(0.0, progress)), 1),
        "message": message,
        "detail": detail,
        "file_path": file_path,
    }
    JOBS[job_id] = payload

    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(PROGRESS_URL, json=payload)
    except httpx.HTTPError:
        pass

    if redis_client is not None:
        try:
            msg_json = json.dumps(payload)
            await redis_client.publish(f"download:progress:{job_id}", msg_json)
            await redis_client.publish("download:progress:all", msg_json)
        except RedisError:
            pass


def apply_id3_tags_if_needed(mp3_path: Path) -> tuple[str, str]:
    """Preenche só título e artista quando faltam (deduzidos de 'Artista - Título')."""
    stem_parts = mp3_path.stem.split(" - ", 1)
    artist = stem_parts[0].strip() if len(stem_parts) == 2 else "DJ Import"
    title = stem_parts[1].strip() if len(stem_parts) == 2 else mp3_path.stem

    try:
        tags = ID3(mp3_path)
    except ID3NoHeaderError:
        tags = ID3()

    changed = False
    if "TIT2" not in tags:
        tags.add(TIT2(encoding=3, text=title))
        changed = True
    if "TPE1" not in tags:
        tags.add(TPE1(encoding=3, text=artist))
        changed = True
    if changed:
        tags.save(mp3_path, v2_version=4)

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


async def sync_dj_bridge(title: str, artist: str, album: str, genre: str, file_path: Path) -> bool:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                DJ_BRIDGE_WEBHOOK,
                json={
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "genre": genre,
                    "file_path": str(file_path),
                },
            )
        return True
    except httpx.HTTPError as exc:
        logger.warning("DJ Bridge indisponível: %s", exc)
        return False


def build_bat_command(option: str, url: str, target_dir: Path) -> str:
    """
    Linha de comando única. O /s faz o cmd remover só o par externo de aspas,
    preservando caminhos com espaços (ex.: 'AppMusica - DJ').
    """
    return f'cmd.exe /d /s /c ""{BAT_PATH}" "{option}" "{url}" "{target_dir}""'


async def run_bat(command: str, on_line: Callable[[str], Awaitable[None]]) -> int:
    """Executa o .bat numa thread e entrega cada linha de saída para on_line. Devolve o código de saída."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def reader() -> int:
        try:
            proc = subprocess.Popen(
                command,
                cwd=str(BASE_DIR),
                env=SUBPROCESS_ENV,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                bufsize=1,
                creationflags=CREATION_FLAGS,
            )
            assert proc.stdout is not None
            for raw in proc.stdout:
                loop.call_soon_threadsafe(queue.put_nowait, raw.strip())
            return proc.wait()
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    reader_task = asyncio.create_task(asyncio.to_thread(reader))
    while True:
        line = await queue.get()
        if line is None:
            break
        if line:
            await on_line(line)
    return await reader_task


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
    chapter_files: list[Path], full_mix: Optional[Path], target_dir: Path, started_at: float
) -> list[Path]:
    """Faixas separadas pelo yt-dlp: as detectadas no log; se o log falhar, varre as subpastas novas."""
    found: dict[str, Path] = {}
    for p in chapter_files:
        if p.exists() and not same_path(p, full_mix):
            found[str(p)] = p

    if not found and full_mix is not None:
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
def fetch_chapters(url: str) -> dict:
    ytdlp = str(YTDLP_PATH) if YTDLP_PATH.exists() else "yt-dlp"
    cmd = [
        ytdlp,
        "--js-runtimes", "node",
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        "--encoding", "utf-8",
        "--print", "%(title)s",
        "--print", "%(duration)s",
        "--print", "%(chapters)j",
        url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            env=SUBPROCESS_ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=90,
            creationflags=CREATION_FLAGS,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="A consulta ao YouTube demorou demais. Tente novamente.")
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="yt-dlp.exe não encontrado na pasta do ms-downloader.")

    out_lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if proc.returncode != 0 or len(out_lines) < 3:
        friendly, _ = explain_error(proc.stderr.splitlines(), proc.returncode)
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

    if isinstance(raw, list):
        for position, chapter in enumerate(raw, start=1):
            try:
                start = float(chapter.get("start_time", 0))
                end = float(chapter.get("end_time", 0))
            except (TypeError, ValueError):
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


def read_ytdlp_version() -> str:
    exe = str(YTDLP_PATH) if YTDLP_PATH.exists() else "yt-dlp"
    proc = subprocess.run(
        [exe, "--version"],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=20,
        creationflags=CREATION_FLAGS,
    )
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# Opção 9 com lista de faixas: baixa o mix uma vez e corta com o ffmpeg
# ---------------------------------------------------------------------------
def cut_track(src: Path, dst: Path, start: float, end: float) -> tuple[bool, str]:
    duration = max(0.5, end - start)
    cmd = [
        str(FFMPEG_PATH),
        "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", str(src),
        "-t", f"{duration:.3f}",
        "-c", "copy",
        "-map_metadata", "-1",
        str(dst),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=300,
            creationflags=CREATION_FLAGS,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, str(exc)

    ok = proc.returncode == 0 and dst.exists() and dst.stat().st_size > 0
    return ok, proc.stderr.strip()[-200:]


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

    if not FFMPEG_PATH.exists():
        await publish_progress(
            job_id, state["label"], "error", 0.0,
            "ffmpeg.exe não encontrado na pasta do ms-downloader.", detail=str(FFMPEG_PATH),
        )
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
        command = build_bat_command("3", req.url.strip(), work_dir)
        return_code = await run_bat(command, on_line)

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

        bridge_ok = True
        for out_path in outputs:
            try:
                artist, title = tag_split_track(out_path, album)
            except Exception:
                logger.exception("Falha ao gravar tags ID3 em %s", out_path)
                artist, title = "DJ Import", out_path.stem
            if bridge_ok:
                bridge_ok = await sync_dj_bridge(title, artist, album, "", out_path)

        notes: list[str] = []
        if KEEP_FULL_MIX_AFTER_SPLIT:
            try:
                shutil.move(str(full_mp3), str(album_dir / f"{album} (mix completo).mp3"))
            except OSError as exc:
                notes.append(f"Não foi possível guardar o mix completo: {exc}")
        shutil.rmtree(work_dir, ignore_errors=True)

        if return_code != 0:
            notes.append(f"O script terminou com código {return_code}, mas o mix foi baixado normalmente.")
        if failures:
            notes.append("Faixas com falha: " + " | ".join(failures))

        if not outputs:
            await publish_progress(
                job_id, album, "error", state["best"],
                "Não foi possível separar nenhuma faixa. Veja os detalhes técnicos.",
                detail=" ".join(notes),
            )
            return

        message = f"Concluído: {len(outputs)} faixa(s) salva(s) em {album_dir}"
        if failures:
            message += f" ({len(failures)} falharam)"
        await publish_progress(job_id, album, "completed", 100.0, message, str(album_dir), " ".join(notes))

    except Exception as exc:
        logger.exception("Falha na separação de faixas do job %s", job_id)
        shutil.rmtree(work_dir, ignore_errors=True)
        await publish_progress(
            job_id, state["label"], "error", state["best"], "Erro inesperado ao separar as faixas.", detail=str(exc)
        )


# ---------------------------------------------------------------------------
# Job principal
# ---------------------------------------------------------------------------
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
        target_dir = DEFAULT_OUTPUT_DIR if is_update else resolve_target_dir(req.output_dir)
    except OSError as exc:
        await publish_progress(job_id, state["label"], "error", 0.0, "Não foi possível usar a pasta informada.", detail=str(exc))
        return

    if is_update:
        start_msg = "Verificando atualização do yt-dlp..."
    else:
        start_msg = f"Iniciando. Salvando em: {target_dir}"
    await publish_progress(job_id, state["label"], "downloading", 1.0, start_msg)

    if os.name != "nt":
        await publish_progress(job_id, state["label"], "error", 0.0, "Este serviço usa o downloader.bat e requer Windows.")
        return

    if not BAT_PATH.exists():
        await publish_progress(job_id, state["label"], "error", 0.0, "downloader.bat não encontrado.", detail=str(BAT_PATH))
        return

    # Opção 9 com lista de faixas escolhida na tela: baixa o mix e corta com o ffmpeg
    if is_split and req.tracks:
        await run_split_with_tracks(job_id, req, target_dir)
        return

    started_at = time.time() - 2  # margem para diferenças de relógio do sistema de arquivos
    command = build_bat_command(req.option, req.url.strip(), target_dir)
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
        return_code = await run_bat(command, handle_line)
        full_mix: Optional[Path] = ctx["full_mix"]

        # ---------- Opção 9 sem lista (usa --split-chapters do yt-dlp) ----------
        if is_split:
            chapters = collect_split_chapters(chapter_files, full_mix, target_dir, started_at)
            if len(chapters) >= 2:
                album_name = chapters[0].parent.name
                bridge_ok = True
                for mp3_file in chapters:
                    try:
                        artist, title = tag_split_track(mp3_file, album_name)
                    except Exception:
                        logger.exception("Falha ao gravar tags ID3 em %s", mp3_file)
                        artist, title = "DJ Import", mp3_file.stem
                    if bridge_ok:
                        bridge_ok = await sync_dj_bridge(title, artist, album_name, "", mp3_file)

                notes: list[str] = []
                if full_mix is not None and full_mix.exists() and not KEEP_FULL_MIX_AFTER_SPLIT:
                    try:
                        full_mix.unlink()
                        notes.append("O MP3 do mix completo foi removido após a separação.")
                    except OSError as exc:
                        notes.append(f"Não foi possível remover o mix completo: {exc}")
                if return_code != 0:
                    notes.append(f"O script terminou com código {return_code}, mas as faixas foram geradas normalmente.")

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
        # Só recorre à data de modificação se o log não revelou nenhum arquivo.
        if not produced and expected_ext:
            for p in target_dir.glob(f"*{expected_ext}"):
                try:
                    if p.stat().st_mtime >= started_at:
                        produced[str(p)] = p
                except OSError:
                    continue
        files = sorted(produced.values(), key=lambda p: p.stat().st_mtime, reverse=True)

        if files or return_code == 0:
            final_file_str = ""
            album_name = target_dir.name
            for media_file in files:
                if media_file.suffix.lower() == ".mp3":
                    try:
                        artist, title = apply_id3_tags_if_needed(media_file)
                    except Exception:
                        logger.exception("Falha ao gravar tags ID3 em %s", media_file)
                        artist, title = "DJ Import", media_file.stem
                    await sync_dj_bridge(title, artist, album_name, "", media_file)
                final_file_str = str(media_file)
                state["label"] = media_file.stem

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
                extra = f"O script terminou com código {return_code}, mas o arquivo foi gerado normalmente."
                detail = f"{detail} {extra}".strip()
            await publish_progress(job_id, state["label"], "completed", 100.0, message, final_file_str, detail)
        else:
            friendly, detail = explain_error(last_lines, return_code)
            # Mantém o último progresso: a barra não volta para 0%
            await publish_progress(job_id, state["label"], "error", state["best"], friendly, detail=detail)

    except Exception as exc:
        logger.exception("Falha na execução do job %s", job_id)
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


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "bat_found": BAT_PATH.exists(),
        "ffmpeg_found": FFMPEG_PATH.exists(),
        "output_dir": str(DEFAULT_OUTPUT_DIR),
        "max_parallel_downloads": MAX_PARALLEL_DOWNLOADS,
    }


@app.post("/download")
@app.post("/download/start")
async def start_download(req: BatchJobRequest, background_tasks: BackgroundTasks):
    validate_request(req)

    urls = clean_url_list(req.urls) if req.urls is not None else [req.url.strip()]

    created: list[dict] = []
    for link in urls:
        job_req = req.model_copy(update={"url": link, "urls": None})
        job_id = uuid.uuid4().hex
        label = UPDATE_LABEL if req.option == "7" else (link or f"Opção {req.option}")

        JOBS[job_id] = {
            "job_id": job_id,
            "track_label": label,
            "status": "queued",
            "progress": 0.0,
            "message": "Na fila...",
            "detail": "",
            "file_path": "",
        }
        background_tasks.add_task(run_job_queued, job_id, job_req)
        created.append({"job_id": job_id, "track": label})

    return {
        "status": "started",
        "job_id": created[0]["job_id"],
        "track": created[0]["track"],
        "jobs": created,
    }


@app.get("/download/chapters")
async def download_chapters(url: str):
    clean_url = validate_url(url)
    return await asyncio.to_thread(fetch_chapters, clean_url)


@app.get("/download/ytdlp-version")
async def ytdlp_version():
    try:
        version = await asyncio.to_thread(read_ytdlp_version)
    except (OSError, subprocess.SubprocessError):
        version = ""
    return {"version": version}


@app.get("/download/status/{job_id}")
async def download_status(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return job


@app.get("/download/select-folder")
async def select_folder():
    selected_path = await asyncio.to_thread(open_windows_folder_dialog)
    return {"path": selected_path}