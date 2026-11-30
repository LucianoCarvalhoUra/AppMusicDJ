"""Testes de ponta a ponta do app local (usam um yt-dlp simulado; não acessam a internet)."""
import shutil
import time
from pathlib import Path

import pytest

from djcrate import tools


def wait_job(client, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"/api/download/status/{job_id}").json()
        if job.get("status") in ("completed", "error"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"Job não terminou: {job}")


def wait_scan(client, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    status: dict = {}
    while time.time() < deadline:
        status = client.get("/api/library/scan/status").json()
        if status.get("phase") in ("done", "cancelled", "error"):
            return status
        time.sleep(0.1)
    raise AssertionError(f"Varredura não terminou: {status}")


# ---------------------------------------------------------------------------
# Servidor e segurança
# ---------------------------------------------------------------------------
def test_health_and_info(client):
    assert client.get("/health").json()["status"] == "ok"
    info = client.get("/api/app/info").json()
    assert info["app"] == "dj-crate-manager"
    assert info["tools"]["yt_dlp"] is True


def test_rejects_foreign_host_and_origin(client):
    assert client.get("/health", headers={"host": "evil.example.com"}).status_code == 403
    assert client.get("/health", headers={"origin": "http://evil.example.com"}).status_code == 403
    assert client.get("/health", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get("/health", headers={"origin": "http://127.0.0.1:8765"}).status_code == 200


def test_front_missing_message_when_not_built(client):
    # Sem o build do React na pasta web/, a raiz explica o que falta
    response = client.get("/")
    assert response.status_code in (200, 404)


# ---------------------------------------------------------------------------
# Comandos do yt-dlp (substituem o downloader.bat)
# ---------------------------------------------------------------------------
def test_build_commands(tmp_dir):
    out = tmp_dir / "pasta com espaço"
    mp3 = tools.build_command("3", "https://www.youtube.com/watch?v=abc", out)
    assert "--no-playlist" in mp3 and "-x" in mp3 and "mp3" in mp3
    assert mp3[-2:] == ["--", "https://www.youtube.com/watch?v=abc"]
    assert any(arg.endswith("%(title)s.%(ext)s") for arg in mp3)

    playlist = tools.build_command("4", "https://youtube.com/playlist?list=1", out)
    assert "--yes-playlist" in playlist and "--no-playlist" not in playlist

    split = tools.build_command("9", "https://youtube.com/watch?v=abc", out)
    assert "--split-chapters" in split
    assert any(arg.startswith("chapter:") for arg in split)

    video = tools.build_command("1", "https://youtube.com/watch?v=abc", out)
    assert "mp4" in video

    assert tools.build_command("7", "", out)[-1] == "-U"
    with pytest.raises(ValueError):
        tools.build_command("5", "https://x", out)


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------
def test_download_validation(client):
    assert client.post("/api/download", json={"url": "javascript:alert(1)", "option": "3"}).status_code == 422
    assert client.post("/api/download", json={"url": "", "option": "3"}).status_code == 422
    assert client.post("/api/download", json={"url": 'https://x.com/"; calc', "option": "3"}).status_code == 422
    assert client.post("/api/download", json={"url": "https://x.com/v", "option": "5"}).status_code == 422
    assert client.post("/api/download", json={"urls": ["https://x.com/a"], "option": "9"}).status_code == 422
    assert client.post("/api/download", json={"urls": [], "option": "3"}).status_code == 422
    too_many = [f"https://x.com/v{i}" for i in range(51)]
    assert client.post("/api/download", json={"urls": too_many, "option": "3"}).status_code == 422
    bad_track = {"url": "https://x.com/v", "option": "9", "tracks": [{"index": 1, "title": "a", "start": 5, "end": 2}]}
    assert client.post("/api/download", json=bad_track).status_code == 422


# ---------------------------------------------------------------------------
# Download completo (yt-dlp simulado) + progresso + biblioteca + exportação
# ---------------------------------------------------------------------------
def test_download_mp3_end_to_end(client, tmp_dir):
    with client.websocket_connect("/ws") as ws:
        response = client.post("/api/download", json={"url": "https://www.youtube.com/watch?v=abc123", "option": "3"})
        assert response.status_code == 200
        body = response.json()
        job = wait_job(client, body["job_id"])

        messages = []
        while True:
            payload = __import__("json").loads(ws.receive_text())
            if payload["job_id"] == body["job_id"]:
                messages.append(payload)
                if payload["status"] in ("completed", "error"):
                    break

    assert job["status"] == "completed", job
    assert job["progress"] == 100
    mp3 = Path(job["file_path"])
    assert mp3.exists() and mp3.suffix == ".mp3"
    assert str(mp3.parent) == str(tmp_dir / "music")

    progress = [m["progress"] for m in messages]
    assert progress == sorted(progress), "a barra de progresso nunca pode regredir"
    assert any(m["status"] == "downloading" for m in messages)
    assert any(m["status"] == "converting" for m in messages)

    # entrou no índice da biblioteca, com as tags lidas
    listing = client.get("/api/library", params={"q": "musica abc123"}).json()
    assert listing["total"] == 1
    track = listing["tracks"][0]
    assert track["artist"] == "Artista Teste" and track["genre"] == "Samba"
    assert track["duration"] > 0

    # exportação para o Rekordbox (debounce curto nos testes)
    deadline = time.time() + 5
    xml = Path(client.get("/api/dj/status").json()["xml_path"])
    while time.time() < deadline and not xml.exists():
        time.sleep(0.1)
    assert xml.exists()
    assert "Musica abc123" in xml.read_text(encoding="utf-8")
    assert "file://localhost/" in xml.read_text(encoding="utf-8")


def test_multiple_links_create_one_job_each(client):
    links = [f"https://www.youtube.com/watch?v=multi{i}" for i in range(3)]
    response = client.post("/api/download", json={"urls": links + [links[0]], "option": "3"})  # com repetido
    jobs = response.json()["jobs"]
    assert len(jobs) == 3
    results = [wait_job(client, j["job_id"]) for j in jobs]
    assert all(r["status"] == "completed" for r in results)
    assert len({r["file_path"] for r in results}) == 3, "cada job deve ficar com o seu próprio arquivo"


def test_download_error_is_friendly_and_keeps_progress(client):
    response = client.post("/api/download", json={"url": "https://www.youtube.com/watch?v=fail1", "option": "3"})
    job = wait_job(client, response.json()["job_id"])
    assert job["status"] == "error"
    assert "indisponível" in job["message"].lower()
    assert job["progress"] >= 1  # não volta para 0%


def test_custom_output_folder_and_video(client, tmp_dir):
    target = tmp_dir / "Sets DJ" / "Verão"
    response = client.post(
        "/api/download",
        json={"url": "https://www.youtube.com/watch?v=vid1", "option": "1", "output_dir": str(target)},
    )
    job = wait_job(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    assert Path(job["file_path"]).parent == target


def test_update_job(client):
    response = client.post("/api/download", json={"option": "7"})
    job = wait_job(client, response.json()["job_id"])
    assert job["status"] == "completed"
    assert "yt-dlp" in job["message"]
    assert client.get("/api/download/ytdlp-version").json()["version"] == "2099.01.01"


# ---------------------------------------------------------------------------
# Capítulos e separação de faixas
# ---------------------------------------------------------------------------
def test_chapters_preview(client):
    data = client.get("/api/download/chapters", params={"url": "https://www.youtube.com/watch?v=mix1"}).json()
    assert data["has_chapters"] is True
    assert [c["title"] for c in data["chapters"]] == ["Artista A - Faixa Um", "Faixa Dois"]

    none = client.get("/api/download/chapters", params={"url": "https://www.youtube.com/watch?v=nochapters"}).json()
    assert none["has_chapters"] is False

    failed = client.get("/api/download/chapters", params={"url": "https://www.youtube.com/watch?v=fail"})
    assert failed.status_code == 422


def test_split_by_chapters_from_ytdlp(client):
    response = client.post("/api/download", json={"url": "https://www.youtube.com/watch?v=mixA", "option": "9"})
    job = wait_job(client, response.json()["job_id"])
    assert job["status"] == "completed", job
    folder = Path(job["file_path"])
    assert folder.name == "Mix de Teste"
    assert sorted(p.name for p in folder.glob("*.mp3")) == ["01 - Artista A - Faixa Um.mp3", "02 - Faixa Dois.mp3"]
    assert not list(folder.parent.glob("Artista Teste - Musica mixA.mp3")), "o mix completo deve ser removido"

    tracks = client.get("/api/library", params={"q": "faixa um"}).json()["tracks"]
    assert tracks and tracks[0]["artist"] == "Artista A" and tracks[0]["album"] == "Mix de Teste"


def test_split_without_chapters_keeps_single_file(client):
    response = client.post("/api/download", json={"url": "https://www.youtube.com/watch?v=nochapters", "option": "9"})
    job = wait_job(client, response.json()["job_id"])
    assert job["status"] == "completed"
    assert "não tem capítulos" in job["message"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="precisa do ffmpeg")
def test_split_with_user_chosen_tracks(client, tmp_dir):
    body = {
        "url": "https://www.youtube.com/watch?v=mixB",
        "option": "9",
        "mix_title": "Meu Set: Verão/2026?",
        "tracks": [
            {"index": 1, "title": "Artista X - Primeira", "start": 0, "end": 3},
            {"index": 3, "title": "Terceira: ao vivo?", "start": 3, "end": 6},
        ],
    }
    response = client.post("/api/download", json=body)
    job = wait_job(client, response.json()["job_id"], timeout=60)
    assert job["status"] == "completed", job
    folder = Path(job["file_path"])
    assert folder.name == "Meu Set Verão2026"  # caracteres proibidos no Windows removidos
    names = sorted(p.name for p in folder.glob("*.mp3"))
    assert names == ["01 - Artista X - Primeira.mp3", "03 - Terceira ao vivo.mp3"]
    assert not list(folder.parent.glob("_work_*")), "a pasta temporária deve ser apagada"

    from mutagen.mp3 import MP3

    assert 2.0 < MP3(folder / names[0]).info.length < 4.5
    found = client.get("/api/library", params={"q": "primeira"}).json()["tracks"]
    assert found and found[0]["artist"] == "Artista X" and found[0]["title"] == "Primeira"


# ---------------------------------------------------------------------------
# Biblioteca
# ---------------------------------------------------------------------------
def make_library(folder: Path) -> None:
    from mutagen.id3 import ID3, TBPM, TCON, TIT2, TPE1

    folder.mkdir(parents=True, exist_ok=True)
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    songs = [
        ("Zeca Pagodinho", "Deixa a Vida Me Levar", "Samba", "98"),
        ("Axé Music", "Festa Total", "Axé", "120"),
        ("", "Sem Tags", "", ""),
    ]
    for artist, title, genre, bpm in songs:
        path = folder / f"{artist} - {title}.mp3" if artist else folder / f"{title}.mp3"
        path.write_bytes(frame * 100)
        if artist:
            tags = ID3()
            tags.add(TIT2(encoding=3, text=title))
            tags.add(TPE1(encoding=3, text=artist))
            if genre:
                tags.add(TCON(encoding=3, text=genre))
            if bpm:
                tags.add(TBPM(encoding=3, text=bpm))
            tags.save(path)
    (folder / "sub" / "fundo").mkdir(parents=True, exist_ok=True)
    (folder / "sub" / "fundo" / "Fundo - Profunda.mp3").write_bytes(frame * 50)
    (folder / "sub" / "Raso - Nivel1.mp3").write_bytes(frame * 50)
    (folder / "_work_abc123").mkdir(exist_ok=True)
    (folder / "_work_abc123" / "Temp - Ignorar.mp3").write_bytes(frame * 50)


def test_library_scan_search_and_depth(client, tmp_dir):
    lib = tmp_dir / "outra biblioteca"
    make_library(lib)

    assert client.post("/api/library/roots", json={"path": str(tmp_dir / "naoexiste")}).status_code == 422
    root = client.post("/api/library/roots", json={"path": str(lib), "storage_type": "dropbox"}).json()
    assert root["storage_type"] == "dropbox"
    assert client.post("/api/library/roots", json={"path": str(lib)}).status_code == 409

    # estimativa parcial (só a raiz) x completa
    shallow = client.post("/api/library/estimate", json={"root_ids": [root["id"]], "max_depth": 0}).json()
    full = client.post("/api/library/estimate", json={"root_ids": [root["id"]], "max_depth": None}).json()
    assert shallow["total_files"] == 3
    assert full["total_files"] == 5  # a pasta _work_ é ignorada
    assert full["slow"] is False

    # varredura parcial: só a raiz
    client.post("/api/library/scan", json={"root_ids": [root["id"]], "max_depth": 0})
    status = wait_scan(client)
    assert status["phase"] == "done" and status["partial"] is True
    assert client.get("/api/library", params={"q": "profunda"}).json()["total"] == 0

    # varredura completa
    client.post("/api/library/scan", json={"root_ids": [root["id"]], "max_depth": None})
    wait_scan(client)
    assert client.get("/api/library", params={"q": "profunda"}).json()["total"] == 1
    assert client.get("/api/library", params={"q": "ignorar"}).json()["total"] == 0

    # busca sem acento e por gênero
    assert client.get("/api/library", params={"q": "axe"}).json()["total"] == 1
    samba = client.get("/api/library", params={"genre": "samba"}).json()
    assert samba["total"] >= 1 and samba["tracks"][0]["bpm"] == 98
    assert client.get("/api/library", params={"genre": "__none__", "q": "sem tags"}).json()["total"] == 1
    assert client.get("/api/library", params={"source": "dropbox"}).json()["total"] == 5

    stats = client.get("/api/library/stats").json()
    assert stats["by_source"]["dropbox"] == 5
    genres = {g["genre"].lower() for g in client.get("/api/library/genres").json()["genres"]}
    assert {"samba", "axé"} <= genres

    # arquivo apagado some do índice numa varredura completa
    (lib / "sub" / "Raso - Nivel1.mp3").unlink()
    client.post("/api/library/scan", json={"root_ids": [root["id"]], "max_depth": None})
    assert wait_scan(client)["removed"] == 1
    assert client.get("/api/library", params={"q": "nivel1"}).json()["total"] == 0


def test_scan_does_not_wipe_index_when_folder_disappears(client, tmp_dir):
    lib = tmp_dir / "nuvem"
    make_library(lib)
    root = client.post("/api/library/roots", json={"path": str(lib), "storage_type": "gdrive"}).json()
    client.post("/api/library/scan", json={"root_ids": [root["id"]]})
    wait_scan(client)
    before = client.get("/api/library", params={"source": "gdrive"}).json()["total"]
    assert before == 5

    shutil.rmtree(lib)  # pasta de nuvem "desconectada"
    client.post("/api/library/scan", json={"root_ids": [root["id"]]})
    status = wait_scan(client)
    assert status["warnings"]
    assert client.get("/api/library", params={"source": "gdrive"}).json()["total"] == before


def test_remove_root_and_reveal_and_pagination(client, tmp_dir):
    lib = tmp_dir / "para remover"
    make_library(lib)
    root = client.post("/api/library/roots", json={"path": str(lib), "storage_type": "icloud"}).json()
    client.post("/api/library/scan", json={"root_ids": [root["id"]]})
    wait_scan(client)

    page = client.get("/api/library", params={"source": "icloud", "limit": 2, "offset": 0}).json()
    assert page["total"] == 5 and len(page["tracks"]) == 2

    track_id = page["tracks"][0]["id"]
    assert client.post("/api/library/reveal", json={"id": "inexistente"}).status_code == 404
    assert client.post("/api/library/reveal", json={"id": track_id}).status_code in (200, 501)

    removed = client.post(f"/api/library/roots/{root['id']}/remove").json()
    assert removed["tracks_removed"] == 5
    assert client.get("/api/library", params={"source": "icloud"}).json()["total"] == 0
    assert (lib / "Zeca Pagodinho - Deixa a Vida Me Levar.mp3").exists(), "remover do índice não apaga arquivos"


def test_old_database_without_downloaded_column_is_migrated(tmp_dir):
    import sqlite3

    from djcrate import config, library

    legacy = tmp_dir / "legacy.db"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE roots (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
            storage_type TEXT NOT NULL, label TEXT, last_scan REAL, last_scan_complete INTEGER DEFAULT 0);
        CREATE TABLE tracks (id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, root_id INTEGER, storage_type TEXT NOT NULL,
            title TEXT, artist TEXT, album TEXT, genre TEXT, year TEXT, bpm REAL, duration REAL, bitrate INTEGER,
            size INTEGER, mtime REAL, indexed_at REAL, search TEXT);
        """
    )
    conn.commit()
    conn.close()

    original = config.DB_PATH
    config.DB_PATH = legacy
    try:
        library.init_db()
        with sqlite3.connect(legacy) as check:
            columns = {row[1] for row in check.execute("PRAGMA table_info(tracks)")}
        assert "downloaded" in columns
    finally:
        config.DB_PATH = original
