"""Localização e execução das ferramentas externas (yt-dlp, ffmpeg, deno).

Substitui o downloader.bat: os mesmos comandos do yt-dlp, mas montados direto em Python,
sem cmd.exe (sem problemas de aspas, de código de saída ou de injeção de comando).
"""
import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Awaitable, Callable, Optional

from . import config

log = logging.getLogger("djcrate.tools")

CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def exe_name(name: str) -> str:
    return f"{name}.exe" if config.IS_WINDOWS else name


# ---------------------------------------------------------------------------
# Localização das ferramentas
# ---------------------------------------------------------------------------
def tool_dirs() -> list[Path]:
    """Pastas procuradas, em ordem: extra (testes), cópia atualizável do usuário, embutida."""
    dirs: list[Path] = []
    extra = os.getenv("DJCRATE_EXTRA_BIN", "").strip()
    if extra:
        dirs.append(Path(extra))
    dirs += [config.USER_BIN_DIR, config.BUNDLED_BIN_DIR]
    return [d for d in dirs if d.is_dir()]


def find_tool(name: str) -> Optional[str]:
    for folder in tool_dirs():
        candidate = folder / exe_name(name)
        if candidate.exists():
            return str(candidate)
    return shutil.which(name)


def ytdlp_cmd() -> list[str]:
    """Prefixo do comando do yt-dlp. DJCRATE_YTDLP_PATH permite apontar outro executável (ou .py, nos testes)."""
    override = os.getenv("DJCRATE_YTDLP_PATH", "").strip()
    if override:
        return [sys.executable, override] if override.lower().endswith(".py") else [override]
    return [find_tool("yt-dlp") or "yt-dlp"]


def ytdlp_available() -> bool:
    target = ytdlp_cmd()[-1]
    return Path(target).exists() or shutil.which(target) is not None


def ffmpeg_exe() -> Optional[str]:
    return find_tool("ffmpeg")


def ffmpeg_dir() -> Optional[str]:
    exe = ffmpeg_exe()
    return str(Path(exe).parent) if exe else None


def tool_env() -> dict:
    env = os.environ.copy()
    extra = [str(d) for d in tool_dirs()]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def js_runtime_args() -> list[str]:
    """O yt-dlp precisa de um runtime JavaScript para o desafio do YouTube. Preferimos o Deno embutido."""
    if find_tool("deno"):
        return ["--js-runtimes", "deno"]
    if find_tool("node"):
        return ["--js-runtimes", "node"]
    return []


def base_flags() -> list[str]:
    flags = [*js_runtime_args(), "--newline", "--no-colors", "--encoding", "utf-8"]
    ffdir = ffmpeg_dir()
    if ffdir:
        flags += ["--ffmpeg-location", ffdir]
    return flags


# ---------------------------------------------------------------------------
# Comandos (equivalentes às opções do antigo downloader.bat)
# ---------------------------------------------------------------------------
def build_command(option: str, url: str, out_dir: Path) -> list[str]:
    """1 = vídeo MP4 | 3 = MP3 | 4 = playlist MP3 | 7 = atualizar yt-dlp | 9 = dividir por capítulos."""
    exe = ytdlp_cmd()
    if option == "7":
        return [*exe, "-U"]

    template = str(out_dir / "%(title)s.%(ext)s")
    common = [*exe, *base_flags()]
    audio = ["-x", "--audio-format", "mp3", "--audio-quality", config.MP3_QUALITY, "--embed-metadata"]

    if option == "1":
        return [*common, "--no-playlist", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", template, "--", url]
    if option == "3":
        return [*common, "--no-playlist", *audio, "-o", template, "--", url]
    if option == "4":
        return [*common, "--yes-playlist", *audio, "-o", template, "--", url]
    if option == "9":
        chapter_template = str(out_dir / "%(title).80s" / "%(section_number)02d - %(section_title)s.%(ext)s")
        return [
            *common, "--no-playlist", *audio, "--split-chapters",
            "-o", template, "-o", f"chapter:{chapter_template}", "--", url,
        ]
    raise ValueError(f"Opção não suportada: {option}")


# ---------------------------------------------------------------------------
# Execução de processos
# ---------------------------------------------------------------------------
_ACTIVE: set[subprocess.Popen] = set()
_ACTIVE_LOCK = threading.Lock()


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if config.IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, creationflags=CREATION_FLAGS, timeout=10,
            )
        else:
            proc.kill()
    except Exception:
        log.exception("Falha ao encerrar o processo %s", proc.pid)


def terminate_all() -> None:
    """Encerra downloads em andamento (usado ao sair do aplicativo)."""
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE)
    for proc in procs:
        _kill_tree(proc)


def run_capture(cmd: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
    """Executa e devolve (código, stdout, stderr). Pode levantar TimeoutExpired/FileNotFoundError."""
    proc = subprocess.run(
        cmd,
        env=tool_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout,
        creationflags=CREATION_FLAGS,
    )
    return proc.returncode, proc.stdout, proc.stderr


async def run_command(cmd: list[str], on_line: Callable[[str], Awaitable[None]]) -> int:
    """Executa o comando numa thread e entrega cada linha de saída a on_line. Devolve o código de saída."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def reader() -> int:
        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                env=tool_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                bufsize=1,
                creationflags=CREATION_FLAGS,
            )
            with _ACTIVE_LOCK:
                _ACTIVE.add(proc)
            assert proc.stdout is not None
            for raw in proc.stdout:
                loop.call_soon_threadsafe(queue.put_nowait, raw.strip())
            return proc.wait()
        finally:
            if proc is not None:
                with _ACTIVE_LOCK:
                    _ACTIVE.discard(proc)
            loop.call_soon_threadsafe(queue.put_nowait, None)

    reader_task = asyncio.create_task(asyncio.to_thread(reader))
    while True:
        line = await queue.get()
        if line is None:
            break
        if line:
            await on_line(line)
    return await reader_task


# ---------------------------------------------------------------------------
# Versões e cópia atualizável do yt-dlp
# ---------------------------------------------------------------------------
def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def ytdlp_version() -> str:
    try:
        code, out, _ = run_capture([*ytdlp_cmd(), "--version"], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.strip().splitlines()[0] if code == 0 and out.strip() else ""


def ensure_ytdlp_seed() -> None:
    """
    O yt-dlp embutido é copiado para a pasta do usuário (gravável), onde o botão
    "Atualizar yt-dlp" consegue atualizá-lo. Se uma nova versão do app trouxer um
    yt-dlp mais novo que o da pasta do usuário, ele substitui o antigo.
    """
    bundled = config.BUNDLED_BIN_DIR / exe_name("yt-dlp")
    user = config.USER_BIN_DIR / exe_name("yt-dlp")
    if not bundled.exists():
        return
    try:
        config.USER_BIN_DIR.mkdir(parents=True, exist_ok=True)
        if not user.exists():
            shutil.copy2(bundled, user)
            return
        bundled_version = run_capture([str(bundled), "--version"], timeout=30)[1]
        user_version = run_capture([str(user), "--version"], timeout=30)[1]
        if _version_tuple(bundled_version) > _version_tuple(user_version):
            shutil.copy2(bundled, user)
    except Exception:
        log.exception("Não foi possível preparar a cópia do yt-dlp do usuário")
