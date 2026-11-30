"""Aplicativo FastAPI: API, WebSocket de progresso e o front (React) já compilado, tudo na mesma origem."""
import logging
import threading
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import APP_ID, __version__, bridge, config, downloader, library, tools
from .hub import hub

log = logging.getLogger("djcrate.app")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "appmusicdj", "appmusicdj.localhost"}


def create_app(port: Optional[int] = None) -> FastAPI:
    port = port or config.PREFERRED_PORT
    origins = set(config.allowed_origins(port)) | {
        f"http://appmusicdj:{port}",
        f"http://appmusicdj.localhost:{port}",
    }

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        config.ensure_dirs()
        library.init_db()
        threading.Thread(target=tools.ensure_ytdlp_seed, daemon=True).start()
        yield
        tools.terminate_all()

    app = FastAPI(title=config.APP_TITLE, version=__version__, lifespan=lifespan)
    app.state.port = port

    if config.DEV_MODE:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=sorted(origins),
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type"],
        )

    @app.middleware("http")
    async def local_only_guard(request: Request, call_next):
        """
        O servidor só atende a própria máquina e só a páginas do próprio app.
        Evita que outro site aberto no navegador dispare ações (download, pastas) por baixo dos panos.
        """
        host = request.headers.get("host", "").rsplit(":", 1)[0].lower()
        if host not in LOCAL_HOSTS:
            return JSONResponse({"detail": "Acesso negado."}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Acesso negado."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin not in origins:
            return JSONResponse({"detail": "Origem não permitida."}, status_code=403)
        return await call_next(request)

    app.include_router(downloader.router)
    app.include_router(library.router)
    app.include_router(bridge.router)

    @app.get("/health")
    async def health():
        return {"status": "ok", "app": APP_ID, "version": __version__}

    @app.get("/api/app/info")
    async def app_info():
        return {
            "app": APP_ID,
            "version": __version__,
            "data_dir": str(config.DATA_DIR),
            "music_dir": str(config.DEFAULT_MUSIC_DIR),
            "export_dir": str(config.EXPORT_DIR),
            "tools": {
                "yt_dlp": tools.ytdlp_available(),
                "ffmpeg": tools.ffmpeg_exe() is not None,
                "js_runtime": bool(tools.js_runtime_args()),
            },
        }

    @app.websocket("/ws")
    async def progress_socket(ws: WebSocket):
        origin = ws.headers.get("origin")
        if origin and origin not in origins:
            await ws.close(code=1008)
            return
        await hub.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(ws)

    index_file = config.WEB_DIR / "index.html"
    if index_file.exists():
        # Montado por último: as rotas da API e o /ws têm prioridade
        app.mount("/", StaticFiles(directory=str(config.WEB_DIR), html=True), name="web")
    else:

        @app.get("/")
        async def missing_front():
            return JSONResponse(
                {
                    "detail": "Front-end não encontrado. Rode o build do front (npm run build) e copie dist/ "
                    f"para {config.WEB_DIR}."
                },
                status_code=404,
            )

    return app