"""Ponto de entrada do aplicativo: sobe o servidor local, abre o navegador e fica na bandeja do Windows."""
import argparse
import ctypes
import json
import logging
import os
import platform
import socket
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from . import APP_ID, __version__, config, tools

log = logging.getLogger("djcrate.launcher")

MUTEX_NAME = "DJCrateManagerMutex"  # o instalador (Inno Setup) usa o mesmo nome em AppMutex
_mutex_handle = None  # mantém o mutex vivo enquanto o app roda


# ---------------------------------------------------------------------------
# Log em arquivo (o app roda sem console)
# ---------------------------------------------------------------------------
def setup_logging() -> None:
    config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(config.LOGS_DIR / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)

    # Sem console, sys.stdout/sys.stderr são None e várias bibliotecas quebram ao imprimir
    if sys.stdout is None or sys.stderr is None:
        console = open(config.LOGS_DIR / "console.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = console
        if sys.stderr is None:
            sys.stderr = console


# ---------------------------------------------------------------------------
# Instância única
# ---------------------------------------------------------------------------
def resolve_local_host() -> str:
    try:
        socket.gethostbyname("appmusicdj")
        return "appmusicdj.localhost"
    except OSError:
        return "127.0.0.1"


def acquire_single_instance() -> bool:
    """True se esta é a única instância. No Windows usa um mutex nomeado."""
    global _mutex_handle
    if not config.IS_WINDOWS:
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _mutex_handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return ctypes.get_last_error() != 183  # 183 = ERROR_ALREADY_EXISTS


def open_running_instance() -> None:
    try:
        port = int(config.PORT_FILE.read_text().strip())
    except (OSError, ValueError):
        port = config.PREFERRED_PORT
    webbrowser.open(f"http://{resolve_local_host()}:{port}")


def find_free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------------------
# Autoteste (usado pelo build para conferir que o pacote está completo)
# ---------------------------------------------------------------------------
def run_selftest() -> int:
    results: dict = {
        "app": APP_ID,
        "version": __version__,
        "windows": platform.platform(),
        "frozen": config.IS_FROZEN,
        "checks": {},
    }
    ok = True

    def check(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        results["checks"][name] = {"ok": bool(passed), "detail": detail}
        ok = ok and bool(passed)

    web_index = config.WEB_DIR / "index.html"
    check("front-end embutido", web_index.exists(), str(web_index))

    for name in ("yt-dlp", "ffmpeg", "ffprobe", "deno"):
        found = tools.find_tool(name)
        version = ""
        if found:
            try:
                flag = "--version" if name == "yt-dlp" else ("-version" if name.startswith("ff") else "--version")
                code, out, _err = tools.run_capture([found, flag], timeout=60)
                version = out.strip().splitlines()[0] if out.strip() else ""
                passed = code == 0
            except Exception as exc:  # noqa: BLE001
                passed, version = False, str(exc)
        else:
            passed = False
        check(name, passed, f"{found or 'não encontrado'} | {version}")

    ffmpeg = tools.ffmpeg_exe()
    if ffmpeg:
        try:
            _code, out, _err = tools.run_capture([ffmpeg, "-hide_banner", "-encoders"], timeout=60)
            check("conversão para MP3 (libmp3lame)", "libmp3lame" in out)
        except Exception as exc:  # noqa: BLE001
            check("conversão para MP3 (libmp3lame)", False, str(exc))

    try:
        from . import library

        config.ensure_dirs()
        library.init_db()
        check("banco de dados da biblioteca", config.DB_PATH.exists(), str(config.DB_PATH))
    except Exception as exc:  # noqa: BLE001
        check("banco de dados da biblioteca", False, str(exc))

    try:
        import tkinter  # noqa: F401

        check("seletor de pastas (tkinter)", True)
    except Exception as exc:  # noqa: BLE001
        check("seletor de pastas (tkinter)", False, str(exc))

    results["ok"] = ok
    config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOGS_DIR / "selftest.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# Bandeja do sistema
# ---------------------------------------------------------------------------
def open_folder(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        log.exception("Não foi possível abrir %s", path)


def run_tray(url: str, server) -> bool:
    """Mostra o ícone na bandeja e bloqueia até o usuário escolher Sair. False se a bandeja não estiver disponível."""
    try:
        import pystray

        from .icon import draw_icon
    except Exception:
        log.exception("Bandeja indisponível")
        return False

    def quit_app(icon, _item=None) -> None:
        server.should_exit = True
        tools.terminate_all()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Abrir AppMusicDJ", lambda _i, _m: webbrowser.open(url), default=True),
        pystray.MenuItem("Abrir pasta de músicas", lambda _i, _m: open_folder(config.DEFAULT_MUSIC_DIR)),
        pystray.MenuItem("Abrir exportação Rekordbox", lambda _i, _m: open_folder(config.EXPORT_DIR)),
        pystray.MenuItem("Abrir pasta de logs", lambda _i, _m: open_folder(config.LOGS_DIR)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sair", quit_app),
    )
    try:
        icon = pystray.Icon(config.APP_NAME, draw_icon(64), f"{config.APP_TITLE} {__version__}", menu)
        icon.run()
        return True
    except Exception:
        log.exception("Falha ao exibir o ícone da bandeja")
        return False


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------
def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog=config.APP_NAME)
    parser.add_argument("--selftest", action="store_true", help="verifica o pacote e sai")
    parser.add_argument("--no-browser", action="store_true", help="não abre o navegador ao iniciar")
    parser.add_argument("--no-tray", action="store_true", help="não mostra o ícone da bandeja (modo console)")
    parser.add_argument("--port", type=int, default=config.PREFERRED_PORT)
    args = parser.parse_args(argv)

    config.ensure_dirs()
    setup_logging()

    if args.selftest:
        return run_selftest()

    if not acquire_single_instance():
        open_running_instance()
        return 0

    import uvicorn

    from .app import create_app

    port = find_free_port(args.port)
    config.PORT_FILE.write_text(str(port), encoding="utf-8")

    url = f"http://{resolve_local_host()}:{port}"

    server = uvicorn.Server(
        uvicorn.Config(
            create_app(port),
            host="127.0.0.1",  # somente esta máquina; não abre porta para a rede
            port=port,
            log_config=None,
            access_log=False,
        )
    )
    server_thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    server_thread.start()

    deadline = time.time() + 30
    while not server.started and server_thread.is_alive() and time.time() < deadline:
        time.sleep(0.1)
    if not server.started:
        log.error("O servidor local não iniciou")
        return 1

    log.info("%s %s rodando em %s", config.APP_TITLE, __version__, url)
    if not args.no_browser:
        webbrowser.open(url)

    if args.no_tray or not run_tray(url, server):
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True
            tools.terminate_all()

    server_thread.join(timeout=10)
    return 0

    log.info("%s %s rodando em %s", config.APP_TITLE, __version__, url)
    if not args.no_browser:
        webbrowser.open(url)

    if args.no_tray or not run_tray(url, server):
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True

    tools.terminate_all()
    server_thread.join(timeout=2)
    logging.shutdown()
    os._exit(0)