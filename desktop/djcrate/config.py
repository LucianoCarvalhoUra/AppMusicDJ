"""Caminhos e configurações do aplicativo."""
import os
import sys
from pathlib import Path

APP_NAME = "App Music DJ"  # nome do app (ex.: no menu Iniciar do Windows)
APP_TITLE = "App Music DJ"  # título do app (ex.: na barra de título do navegador)
IS_FROZEN = bool(getattr(sys, "frozen", False))
IS_WINDOWS = os.name == "nt"

PACKAGE_DIR = Path(__file__).resolve().parent


def _bundle_dir() -> Path:
    """Pasta onde estão os recursos embutidos (no .exe: a pasta _internal do PyInstaller)."""
    if IS_FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return PACKAGE_DIR.parent


def _default_data_dir() -> Path:
    custom = os.getenv("DJCRATE_DATA_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    base = os.getenv("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".local" / "share") / APP_NAME


BUNDLE_DIR = _bundle_dir()
BUNDLED_BIN_DIR = BUNDLE_DIR / "bin"
WEB_DIR = BUNDLE_DIR / "web" if IS_FROZEN else PACKAGE_DIR / "web"

# Dados do usuário: ficam FORA do OneDrive e sobrevivem a atualizações/desinstalação
DATA_DIR = _default_data_dir()
USER_BIN_DIR = DATA_DIR / "bin"
LOGS_DIR = DATA_DIR / "logs"
PORT_FILE = DATA_DIR / "port.txt"
DB_PATH = Path(os.getenv("STORAGE_DB", "").strip() or DATA_DIR / "library_index.db")

# Onde as músicas baixadas são salvas quando a pessoa não escolhe uma pasta
DEFAULT_MUSIC_DIR = Path(
    os.getenv("DJCRATE_MUSIC_DIR", "").strip() or Path.home() / "Music" / "DJ Crate Manager"
).expanduser()
EXPORT_DIR = Path(os.getenv("DJCRATE_EXPORT_DIR", "").strip() or DEFAULT_MUSIC_DIR / "_dj_export")

PREFERRED_PORT = int(os.getenv("DJCRATE_PORT", "8765"))
DEV_MODE = os.getenv("DJCRATE_DEV", "") == "1"

# Qualidade do MP3: 0 = VBR de melhor qualidade | 320K = taxa fixa
MP3_QUALITY = os.getenv("DJCRATE_MP3_QUALITY", "0")
MAX_PARALLEL_DOWNLOADS = max(1, int(os.getenv("MAX_PARALLEL_DOWNLOADS", "2")))
EXPORT_DELAY_SECONDS = float(os.getenv("DJCRATE_EXPORT_DELAY", "3"))


def ensure_dirs() -> None:
    for folder in (DATA_DIR, USER_BIN_DIR, LOGS_DIR, DEFAULT_MUSIC_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def allowed_origins(port: int) -> set[str]:
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    if DEV_MODE:
        origins |= {"http://localhost:5173", "http://127.0.0.1:5173"}
    return origins
