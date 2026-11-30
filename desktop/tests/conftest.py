"""Configura um ambiente isolado ANTES de importar o app (as pastas vêm de variáveis de ambiente)."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="djcrate-test-"))
os.environ["DJCRATE_DATA_DIR"] = str(TMP / "data")
os.environ["DJCRATE_MUSIC_DIR"] = str(TMP / "music")
os.environ["DJCRATE_YTDLP_PATH"] = str(ROOT / "tests" / "fake_ytdlp.py")
os.environ["DJCRATE_EXPORT_DELAY"] = "0.1"
os.environ.pop("DJCRATE_DEV", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PORT = 8765


@pytest.fixture(scope="session")
def tmp_dir() -> Path:
    return TMP


@pytest.fixture(scope="session")
def client():
    from djcrate.app import create_app

    with TestClient(create_app(PORT), base_url=f"http://127.0.0.1:{PORT}") as test_client:
        yield test_client
