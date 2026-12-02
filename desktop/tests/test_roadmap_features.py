import uuid
import sys
from types import SimpleNamespace

import numpy as np
from mutagen.id3 import ID3, TBPM

from djcrate import library
from djcrate.analyzer import calculate_energy_score, detect_hot_cues
from djcrate.crates import compile_rules
from djcrate.hygiene import duplicate_groups
from djcrate.set_generator import candidate_pool, harmonic_transition_score


def insert_track(path, track_id, title="Night Drive", artist="DJ Test", genre="Samba", bpm=104, camelot="8A"):
    with library.closing(library.connect()) as conn:
        conn.execute(
            "INSERT INTO tracks(id,path,storage_type,title,artist,genre,genre_raw,genre_normalized,"
            "bpm,energy_score,duration,size,mtime,search,file_path,file_size,file_mtime,duration_sec,camelot_key) "
            "VALUES(?,?, 'local', ?, ?, ?, ?, ?, ?, 6, 210, ?, 1, ?, ?, ?, 1, 210, ?)",
            (track_id, str(path), title, artist, genre, genre, genre, bpm, path.stat().st_size,
             f"{title} {artist} {genre}".lower(), str(path), path.stat().st_size, camelot),
        )
        conn.commit()


def delete_track(track_id):
    with library.closing(library.connect()) as conn:
        conn.execute("DELETE FROM tracks WHERE id=?", (track_id,))
        conn.commit()


def test_harmonic_transition_scores_match_camelot_rules():
    previous = {"camelot_key": "8A"}
    assert harmonic_transition_score({"camelot_key": "8A"}, previous) == 40
    assert harmonic_transition_score({"camelot_key": "8B"}, previous) == 40
    assert harmonic_transition_score({"camelot_key": "9A"}, previous) == 30
    assert harmonic_transition_score({"camelot_key": "10A"}, previous) == 15
    assert harmonic_transition_score({"camelot_key": "4B"}, previous) == 0
    assert harmonic_transition_score({"camelot_key": None}, previous) == 0


def test_genre_tags_map_to_generator_categories():
    assert library.normalize_genre("MPB") == "MPB"
    assert library.normalize_genre("Bossa Nova") == "MPB"
    assert library.normalize_genre("Piseiro") == "Forró"
    assert library.normalize_genre("Indie Rock") == "Pop/Rock"
    assert library.normalize_genre("Tech House") == "Eletrônica"
    assert library.normalize_genre("Sem gênero") == "Outros"


def test_scanned_id3_genre_is_normalized(tmp_dir):
    from mutagen.id3 import ID3, TCON, TIT2, TPE1

    path = tmp_dir / "MPB Artist - Song.mp3"
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.write_bytes(frame * 10)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Song"))
    tags.add(TPE1(encoding=3, text="MPB Artist"))
    tags.add(TCON(encoding=3, text="MPB"))
    tags.save(path)

    stat = path.stat()
    row = library.build_row(str(path), stat.st_size, stat.st_mtime, None, "local")
    assert row["genre_normalized"] == "MPB"


def test_raw_genres_are_normalized_for_set_generation(client, tmp_dir):
    path = tmp_dir / "mpb track.mp3"
    path.write_bytes(b"audio bytes used by genre tests")
    track_id = f"genre-{uuid.uuid4().hex[:12]}"
    insert_track(path, track_id, genre="MPB")
    with library.closing(library.connect()) as conn:
        conn.execute(
            "UPDATE tracks SET genre_normalized='Outros',genre_raw='MPB' WHERE id=?",
            (track_id,),
        )
        conn.commit()

    try:
        response = client.get("/api/library/genres")
        assert response.status_code == 200
        assert any(item["genre"] == "MPB" for item in response.json()["genres"])
        assert any(track["id"] == track_id for track in candidate_pool(["MPB"]))
        with library.closing(library.connect()) as conn:
            row = conn.execute(
                "SELECT genre_normalized FROM tracks WHERE id=?",
                (track_id,),
            ).fetchone()
        assert row["genre_normalized"] == "MPB"
    finally:
        delete_track(track_id)


def test_library_track_id_lookup_respects_active_filters(client, tmp_dir):
    path = tmp_dir / "event track.mp3"
    path.write_bytes(b"audio bytes used by event lookup")
    track_id = f"event-{uuid.uuid4().hex[:12]}"
    insert_track(path, track_id, title="Night Drive", artist="DJ Test", genre="Samba")
    with library.closing(library.connect()) as conn:
        conn.execute(
            "UPDATE tracks SET album=?,search=? WHERE id=?",
            ("Blue Moon", library.normalize_text("Night Drive DJ Test Blue Moon Samba"), track_id),
        )
        conn.commit()

    try:
        matched = client.get("/api/library", params={
            "track_id": track_id,
            "q": "blue moon",
            "genre": "Samba",
        })
        assert matched.status_code == 200
        assert [track["id"] for track in matched.json()["tracks"]] == [track_id]

        excluded = client.get("/api/library", params={"track_id": track_id, "genre": "MPB"})
        assert excluded.status_code == 200
        assert excluded.json()["tracks"] == []
    finally:
        delete_track(track_id)


def test_energy_analysis_and_hot_cues_are_bounded_and_ordered():
    waveform = [[0.1, 0.1, 0.1] for _ in range(120)]
    waveform[12] = [0.3, 0.3, 0.3]
    waveform[13] = [0.25, 0.25, 0.25]
    for index in range(14, 70):
        waveform[index] = [0.4, 0.4, 0.4]
    waveform[70] = [0.9, 0.9, 0.9]
    for index in range(71, 100):
        waveform[index] = [0.7, 0.7, 0.7]
    waveform[100] = [0.2, 0.2, 0.2]

    cues = detect_hot_cues(waveform, 120)
    assert [cue["label"] for cue in cues] == ["Intro", "Build-up", "Drop / Refrão", "Outro"]
    assert [cue["position_ms"] for cue in cues] == [12000, 13000, 70000, 100000]
    assert 1 <= calculate_energy_score(120, -8, 5, "Samba", waveform) <= 10
    assert detect_hot_cues([], 120) == []


def test_smart_crate_rules_are_parameterized_and_whitelisted():
    sql, values = compile_rules({
        "operator": "AND",
        "conditions": [
            {"field": "genre", "op": "in", "value": ["Samba", "MPB"]},
            {"field": "bpm", "op": "between", "value": [95, 115]},
            {"field": "camelot_key", "op": "eq", "value": "8A"},
        ],
    })
    assert "genre_normalized" in sql and "BETWEEN" in sql and "camelot_key" in sql
    assert values == ["Samba", "MPB", 95, 115, "8A"]
    try:
        compile_rules({"conditions": [{"field": "title; DROP TABLE tracks", "value": "x"}]})
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid rule field must be rejected.")


def test_duplicate_groups_respect_three_second_duration_tolerance():
    rows = [
        {"id": "a", "artist": "DJ Test", "title": "Night Drive", "duration": 200, "bitrate": 128, "size": 1, "cutoff_khz": 14, "lufs_integrated": -10, "path": "a.mp3"},
        {"id": "b", "artist": "DJ Test", "title": "Night Drive", "duration": 203, "bitrate": 320, "size": 2, "cutoff_khz": 20, "lufs_integrated": -9, "path": "b.mp3"},
        {"id": "c", "artist": "DJ Test", "title": "Night Drive", "duration": 206, "bitrate": 256, "size": 3, "cutoff_khz": 19, "lufs_integrated": -8, "path": "c.mp3"},
    ]
    groups = duplicate_groups(rows)
    assert len(groups) == 1
    assert groups[0]["recommended_id"] == "b"
    assert [len(group["tracks"]) for group in groups] == [2]


def test_smart_crate_filter_and_usb_export_require_confirmation(client, tmp_dir):
    path = tmp_dir / "delta track.mp3"
    path.write_bytes(b"audio bytes used by export tests")
    track_id = f"feature-{uuid.uuid4().hex[:12]}"
    insert_track(path, track_id)
    crate_name = f"Feature crate {uuid.uuid4().hex[:6]}"
    crate_response = client.post("/api/library/crates", json={
        "name": crate_name,
        "rules": {"operator": "AND", "conditions": [
            {"field": "genre", "op": "eq", "value": "Samba"},
            {"field": "bpm", "op": "between", "value": [100, 110]},
        ]},
    })
    assert crate_response.status_code == 200
    crate_id = crate_response.json()["id"]
    try:
        filtered = client.get("/api/library", params={"crate_id": crate_id}).json()
        assert any(track["id"] == track_id for track in filtered["tracks"])

        destination = tmp_dir / "usb"
        request = {
            "format": "usb_folder", "name": "Night Set", "destination_dir": str(destination),
            "tracks": [{"position": 1, "track": {"id": track_id}}],
        }
        preview = client.post("/api/playlists/export-preview", json=request)
        assert preview.status_code == 200
        plan = preview.json()
        assert plan["new_count"] == 1 and plan["unchanged_count"] == 0
        assert not (destination / "night_set").exists()

        confirmed = client.post("/api/playlists/export-confirm", json={"plan_id": plan["plan_id"]})
        assert confirmed.status_code == 200
        assert confirmed.json()["copied"] == 1
        copied = list((destination / "night_set").glob("*.mp3"))
        assert len(copied) == 1 and copied[0].read_bytes() == path.read_bytes()

        second_preview = client.post("/api/playlists/export-preview", json=request).json()
        assert second_preview["new_count"] == 0 and second_preview["unchanged_count"] == 1
    finally:
        client.delete(f"/api/library/crates/{crate_id}")
        delete_track(track_id)


def test_bpm_fallback_works_when_ffmpeg_is_unavailable(monkeypatch, tmp_dir):
    from djcrate import analyzer

    path = tmp_dir / "fallback.mp3"
    path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 22050)
    monkeypatch.setattr(analyzer.tools, "ffmpeg_exe", lambda: None)

    fake_librosa = SimpleNamespace(
        load=lambda *args, **kwargs: (np.ones(22050 * 9, dtype=np.float32), 22050),
        onset=SimpleNamespace(onset_strength=lambda *args, **kwargs: np.ones(100)),
        beat=SimpleNamespace(beat_track=lambda *args, **kwargs: (np.array([128.0]), np.array([0]))),
    )
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    assert analyzer.estimate_bpm(str(path), "Eletrônica") == 128.0


def test_bpm_fallback_rejects_zero_tempo(monkeypatch, tmp_dir):
    from djcrate import analyzer

    path = tmp_dir / "silent.mp3"
    path.write_bytes(b"audio")
    monkeypatch.setattr(analyzer.tools, "ffmpeg_exe", lambda: None)
    fake_librosa = SimpleNamespace(
        load=lambda *args, **kwargs: (np.ones(22050 * 9, dtype=np.float32), 22050),
        onset=SimpleNamespace(onset_strength=lambda *args, **kwargs: np.ones(100)),
        beat=SimpleNamespace(beat_track=lambda *args, **kwargs: (np.array([0.0]), np.array([]))),
    )
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    assert analyzer.estimate_bpm(str(path)) is None


def test_waveform_fallback_works_when_ffmpeg_is_unavailable(monkeypatch, tmp_dir):
    from djcrate import analyzer

    path = tmp_dir / "fallback.mp3"
    path.write_bytes(b"audio")
    samples = np.sin(np.linspace(0, 100, 22050 * 9, dtype=np.float32))
    fake_librosa = SimpleNamespace(load=lambda *args, **kwargs: (samples, 22050))
    monkeypatch.setattr(analyzer.tools, "ffmpeg_exe", lambda: None)
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    waveform, cues = analyzer.extract_waveform(str(path), 9)

    assert len(waveform) == 120
    assert all(len(frame) == 3 for frame in waveform)
    assert any(max(frame) > 0 for frame in waveform)
    assert len(cues) == 4


def test_analysis_bpm_is_persisted_in_compatibility_tag(tmp_dir):
    from djcrate import analyzer

    path = tmp_dir / "tagged.mp3"
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.write_bytes(frame * 20)
    tags = ID3()
    tags.save(path)

    analyzer._write_analysis_tags(str(path), 128.4, None, None, None, None)
    saved = ID3(path)
    frame = saved.get("TBPM")
    assert isinstance(frame, TBPM)
    assert str(frame.text[0]) == "128.4"
    saved_mtime = path.stat().st_mtime_ns
    analyzer._write_analysis_tags(str(path), 128.4, None, None, None, None)
    assert path.stat().st_mtime_ns == saved_mtime


def test_analysis_updates_indexed_file_stat_after_writing_bpm(tmp_dir, monkeypatch):
    from djcrate import analyzer

    path = tmp_dir / "analyzed.mp3"
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.write_bytes(frame * 20)
    ID3().save(path)
    assert library.index_files([str(path)]) == 1
    track_id = library.track_id_for(str(path))
    monkeypatch.setattr(analyzer, "read_tag_bpm", lambda _: None)
    monkeypatch.setattr(analyzer, "estimate_bpm", lambda *_: 128.4)
    monkeypatch.setattr(analyzer, "extract_loudness", lambda _: (None, None, None))
    monkeypatch.setattr(analyzer, "extract_waveform", lambda *_: ([[0.2, 0.3, 0.4]] * 120, []))
    monkeypatch.setattr(analyzer, "detect_musical_key", lambda _: (None, None))

    assert analyzer.analyze_track(track_id)

    stat = path.stat()
    with library.closing(library.connect()) as conn:
        row = conn.execute("SELECT bpm,file_size,file_mtime,analyzed_at FROM tracks WHERE id=?", (track_id,)).fetchone()
    assert row["bpm"] == 128.4
    assert row["file_size"] == stat.st_size
    assert row["file_mtime"] == stat.st_mtime
    assert row["analyzed_at"] is not None


def test_reindex_preserves_unchanged_analysis_and_invalidates_changed_file(tmp_dir):
    path = tmp_dir / "stable.mp3"
    path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 100)
    assert library.index_files([str(path)]) == 1

    track_id = library.track_id_for(str(path))
    with library.closing(library.connect()) as conn:
        conn.execute(
            "UPDATE tracks SET bpm=?,analyzed_at=datetime('now'),waveform_json=?,camelot_key=? WHERE id=?",
            (126.0, "[[0.5,0.5,0.5]]", "8A", track_id),
        )
        conn.execute(
            "INSERT INTO track_cues(track_id,slot,label,position_ms,color) VALUES(?,1,'Intro',0,'#10B981')",
            (track_id,),
        )
        conn.commit()

    assert library.index_files([str(path)]) == 1
    with library.closing(library.connect()) as conn:
        preserved = conn.execute(
            "SELECT bpm,analyzed_at,waveform_json,camelot_key FROM tracks WHERE id=?",
            (track_id,),
        ).fetchone()
        cue_count = conn.execute("SELECT COUNT(*) FROM track_cues WHERE track_id=?", (track_id,)).fetchone()[0]
    assert preserved["bpm"] == 126.0
    assert preserved["analyzed_at"] is not None
    assert preserved["waveform_json"] == "[[0.5,0.5,0.5]]"
    assert preserved["camelot_key"] == "8A"
    assert cue_count == 1

    path.write_bytes(path.read_bytes() + b"changed")
    assert library.index_files([str(path)]) == 1
    with library.closing(library.connect()) as conn:
        changed = conn.execute(
            "SELECT bpm,analyzed_at,waveform_json,camelot_key FROM tracks WHERE id=?",
            (track_id,),
        ).fetchone()
        changed_cue_count = conn.execute("SELECT COUNT(*) FROM track_cues WHERE track_id=?", (track_id,)).fetchone()[0]
    assert changed["bpm"] is None
    assert changed["analyzed_at"] is None
    assert changed["waveform_json"] is None
    assert changed["camelot_key"] is None
    assert changed_cue_count == 0


def test_watcher_queues_modified_aac_and_ogg_files(monkeypatch, tmp_dir):
    from djcrate import watcher as watcher_module

    scheduled = []

    class FakeTimer:
        def __init__(self, interval, function, args=()):
            self.interval = interval
            self.function = function
            self.args = args
            scheduled.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    monkeypatch.setattr(watcher_module.threading, "Timer", FakeTimer)
    watcher = watcher_module.LibraryWatcher()
    watcher._running = True
    handler = watcher_module._Handler(watcher)

    for extension in (".aac", ".ogg"):
        handler.on_modified(SimpleNamespace(
            is_directory=False,
            src_path=str(tmp_dir / f"updated{extension}"),
        ))

    handler.on_modified(SimpleNamespace(is_directory=True, src_path=str(tmp_dir / "ignored.aac")))

    assert [timer.args[1].suffix for timer in scheduled] == [".aac", ".ogg"]
