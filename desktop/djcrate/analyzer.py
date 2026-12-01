import array
import asyncio
import json
import logging
import math
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from mutagen import File as MutagenFile
from mutagen.id3 import ID3, TBPM, TKEY, TXXX

from . import library, tools
from .hub import hub

ANALYSIS_LOCK = threading.Lock()
ANALYSIS_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="track-analysis")
ANALYSIS_STATE_LOCK = threading.Lock()
ANALYSIS_PENDING = False
ANALYSIS_STOPPING = False
ANALYSIS_LOOP = None


def set_event_loop(loop) -> None:
    global ANALYSIS_LOOP
    with ANALYSIS_STATE_LOCK:
        ANALYSIS_LOOP = loop

BPM_RANGES = {
    "Samba": (80.0, 126.0), "Pagode": (82.0, 124.0), "Axé": (105.0, 142.0),
    "MPB": (75.0, 122.0), "Sertanejo": (80.0, 134.0), "Forró": (95.0, 145.0),
    "Funk": (110.0, 150.0), "Pop/Rock": (88.0, 138.0),
    "Eletrônica": (116.0, 136.0), "Outros": (80.0, 135.0),
}


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def read_tag_bpm(path):
    try:
        audio = MutagenFile(path, easy=True)
        if audio:
            values = audio.get("bpm") if hasattr(audio, "get") else None
            if values:
                raw = values[0] if isinstance(values, (list, tuple)) else values
                bpm = float(str(raw).replace(",", "."))
                if 60 <= bpm <= 200:
                    return bpm
    except Exception:
        pass
    return None


def _estimate_bpm_librosa(path):
    try:
        import numpy as np
        import librosa

        samples, sample_rate = librosa.load(path, sr=22050, mono=True, duration=120)
        if samples.size < sample_rate * 8 or np.max(np.abs(samples)) < 1e-4:
            return None
        onset = librosa.onset.onset_strength(y=samples, sr=sample_rate)
        tempo, _ = librosa.beat.beat_track(onset_envelope=onset, sr=sample_rate)
        bpm = float(np.asarray(tempo).reshape(-1)[0])
        if not math.isfinite(bpm) or bpm <= 0:
            return None
        while bpm < 70:
            bpm *= 2
        while bpm > 160:
            bpm /= 2
        return round(bpm, 1) if 60 <= bpm <= 200 else None
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Estimativa de BPM via librosa falhou para %s: %s", path, exc)
        return None


def estimate_bpm(path, genre="Outros"):
    ffmpeg = tools.ffmpeg_exe()
    if not ffmpeg:
        return _estimate_bpm_librosa(path)
    try:
        duration = 0.0
        ffprobe = tools.find_tool("ffprobe")
        if ffprobe:
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
                capture_output=True, text=True, creationflags=tools.CREATION_FLAGS, timeout=30,
            )
            duration = float(probe.stdout.strip()) if probe.stdout.strip() else 0.0
        offset = max(0.0, (duration - 60.0) / 2.0)
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-ss", str(offset), "-t", "60", "-i", path,
             "-af", "lowpass=f=220", "-ac", "1", "-ar", "11025", "-f", "s16le", "pipe:1"],
            capture_output=True, timeout=90, creationflags=tools.CREATION_FLAGS,
        )
        if proc.returncode:
            return _estimate_bpm_librosa(path)
        samples = array.array("h")
        samples.frombytes(proc.stdout)
        if len(samples) < 256:
            return _estimate_bpm_librosa(path)
        window = 256
        energies = []
        for start in range(0, len(samples) - window + 1, window):
            chunk = samples[start:start + window]
            rms = math.sqrt(sum(v * v for v in chunk) / window)
            energies.append(rms)
        onset = []
        for i in range(1, len(energies)):
            onset.append(max(0.0, energies[i] - energies[i - 1]))
        if not onset:
            return _estimate_bpm_librosa(path)
        best_bpm = None
        best_score = -1.0
        low_bpm, high_bpm = 70.0, 160.0
        frame_rate = 11025.0 / window
        for bpm in range(int(low_bpm), int(high_bpm) + 1):
            lag = round(60.0 * frame_rate / bpm)
            if lag <= 0 or lag >= len(onset):
                continue
            score = sum(onset[i] * onset[i - lag] for i in range(lag, len(onset)))
            genre_lo, genre_hi = BPM_RANGES.get(genre, BPM_RANGES["Outros"])
            if genre_lo <= bpm <= genre_hi:
                score *= 1.12
            if score > best_score:
                best_score = score
                best_bpm = float(bpm)
        if best_bpm and best_score > 0:
            while best_bpm < 70:
                best_bpm *= 2
            while best_bpm > 160:
                best_bpm /= 2
            return round(best_bpm, 1)
        return _estimate_bpm_librosa(path)
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Estimativa de BPM via FFmpeg falhou para %s: %s", path, exc)
        return _estimate_bpm_librosa(path)


def extract_loudness(path):
    ffmpeg = tools.ffmpeg_exe()
    if not ffmpeg:
        return None, None
    try:
        proc = subprocess.run(
            [ffmpeg, "-nostats", "-i", path, "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
            capture_output=True, text=True, timeout=180, creationflags=tools.CREATION_FLAGS,
        )
        summary = proc.stderr.rsplit("Summary:", 1)[-1]
        integrated_match = re.search(r"I:\s*(-?(?:inf|\d+(?:\.\d+)?))", summary)
        lra_match = re.search(r"LRA:\s*(-?(?:inf|\d+(?:\.\d+)?))", summary)
        peak_match = re.search(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", summary)
        lufs = None if not integrated_match or integrated_match.group(1) == "-inf" else float(integrated_match.group(1))
        lra = None if not lra_match or lra_match.group(1) == "-inf" else float(lra_match.group(1))
        true_peak = float(peak_match.group(1)) if peak_match else None
        return lufs, lra, true_peak
    except Exception:
        return None, None, None


def calculate_energy_score(bpm, lufs_integrated, dynamic_range, genre="Outros", waveform=None):
    bpm_min, bpm_max = BPM_RANGES.get(genre, BPM_RANGES["Outros"])
    s_bpm = clamp(((bpm or bpm_min) - bpm_min) / (bpm_max - bpm_min), 0.0, 1.0)
    if lufs_integrated is None:
        s_base = 0.45
    else:
        s_base = clamp((lufs_integrated - (-20.0)) / 12.5, 0.0, 1.0)
    bonus = 0.0
    if dynamic_range is not None:
        if dynamic_range < 6.0:
            bonus = 0.10
        elif dynamic_range > 12.0:
            bonus = -0.10
    s_loud = clamp(s_base + bonus, 0.0, 1.0)
    transient = 0.45
    if waveform:
        levels = [sum(frame) / 3 for frame in waveform]
        rises = [max(0.0, current - previous) for previous, current in zip(levels, levels[1:])]
        transient = clamp((sum(rises) / max(1, len(rises))) * 3.5, 0.0, 1.0)
    raw = 0.35 * s_bpm + 0.45 * s_loud + 0.20 * transient
    return int(clamp(round(1 + raw * 9), 1, 10))


MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
CAMELOT_MAJOR = {11: "1B", 6: "2B", 1: "3B", 8: "4B", 3: "5B", 10: "6B",
                 5: "7B", 0: "8B", 7: "9B", 2: "10B", 9: "11B", 4: "12B"}
CAMELOT_MINOR = {8: "1A", 3: "2A", 10: "3A", 5: "4A", 0: "5A", 7: "6A",
                 2: "7A", 9: "8A", 4: "9A", 11: "10A", 6: "11A", 1: "12A"}


def detect_musical_key(path):
    try:
        import numpy as np
        import librosa

        audio = MutagenFile(path)
        duration = float(getattr(getattr(audio, "info", None), "length", 0) or 0)
        offset = min(30.0, max(0.0, (duration - 90.0) / 2.0))
        samples, sample_rate = librosa.load(path, sr=22050, mono=True, offset=offset, duration=90)
        if samples.size < sample_rate * 8:
            return None, None
        chroma = librosa.feature.chroma_cqt(y=samples, sr=sample_rate)
        profile = np.mean(chroma, axis=1)
        if not np.any(profile):
            return None, None
        profile = (profile - profile.mean()) / (profile.std() or 1)
        candidates = []
        for mode, reference in (("major", MAJOR_PROFILE), ("minor", MINOR_PROFILE)):
            ref = np.asarray(reference, dtype=float)
            ref = (ref - ref.mean()) / (ref.std() or 1)
            for tonic in range(12):
                rotated = np.roll(ref, tonic)
                correlation = float(np.dot(profile, rotated) / 12)
                candidates.append((correlation, tonic, mode))
        _, tonic, mode = max(candidates)
        key = f"{PITCH_NAMES[tonic]} {'major' if mode == 'major' else 'minor'}"
        camelot = (CAMELOT_MAJOR if mode == "major" else CAMELOT_MINOR)[tonic]
        return key, camelot
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Detecção de tonalidade indisponível para %s: %s", path, exc)
        return None, None


def _waveform_from_samples(samples, sample_rate, duration_seconds):
    import numpy as np

    if samples.size < 1024:
        return None, []
    boundaries = np.linspace(0, samples.size, 121, dtype=int)
    frames = []
    for index in range(120):
        block = samples[boundaries[index]:boundaries[index + 1]]
        if block.size < 64:
            frames.append([0.0, 0.0, 0.0])
            continue
        spectrum = np.abs(np.fft.rfft(block * np.hanning(block.size)))
        frequencies = np.fft.rfftfreq(block.size, 1 / sample_rate)
        bands = []
        for low, high in ((20, 250), (250, 4000), (4000, 10000)):
            selected = spectrum[(frequencies >= low) & (frequencies < high)]
            bands.append(float(np.sqrt(np.mean(selected ** 2))) if selected.size else 0.0)
        frames.append(bands)
    maxima = [max(frame[band] for frame in frames) or 1.0 for band in range(3)]
    waveform = [[round(clamp(value / maxima[band]), 3) for band, value in enumerate(frame)] for frame in frames]
    return waveform, detect_hot_cues(waveform, duration_seconds)


def _extract_waveform_librosa(path, duration_seconds):
    try:
        import librosa

        samples, sample_rate = librosa.load(path, sr=22050, mono=True, duration=duration_seconds)
        return _waveform_from_samples(samples, sample_rate, duration_seconds)
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Waveform via librosa indisponível para %s: %s", path, exc)
        return None, []


def extract_waveform(path, duration_seconds):
    captured_duration = min(max(float(duration_seconds or 0), 0), 600)
    if captured_duration <= 0:
        return None, []
    ffmpeg = tools.ffmpeg_exe()
    if ffmpeg:
        try:
            import numpy as np

            proc = subprocess.run(
                [ffmpeg, "-v", "error", "-i", path, "-t", str(captured_duration), "-ac", "1",
                 "-ar", "22050", "-f", "f32le", "pipe:1"],
                capture_output=True, timeout=max(60, captured_duration * 2),
                creationflags=tools.CREATION_FLAGS,
            )
            samples = np.frombuffer(proc.stdout, dtype="<f4")
            if proc.returncode == 0 and samples.size >= 1024:
                return _waveform_from_samples(samples, 22050, captured_duration)
            raise RuntimeError("FFmpeg não produziu amostras de áudio suficientes.")
        except Exception as exc:
            logging.getLogger("djcrate.analyzer").warning(
                "Waveform via FFmpeg falhou para %s; tentando librosa: %s", path, exc
            )
    return _extract_waveform_librosa(path, captured_duration)


def detect_hot_cues(waveform, duration_seconds):
    if not waveform or duration_seconds <= 0:
        return []
    levels = [sum(frame) / 3 for frame in waveform]
    peak_index = max(range(len(levels)), key=levels.__getitem__)
    active = next((i for i, level in enumerate(levels) if level >= max(0.08, levels[peak_index] * 0.25)), 0)
    buildup_end = max(active + 1, peak_index)
    buildup_start = max(active, min(range(active, buildup_end), key=lambda i: levels[i]))
    outro_candidates = [
        i for i in range(peak_index + 1, len(levels))
        if levels[i] <= levels[peak_index] * 0.45
    ]
    outro_index = outro_candidates[0] if outro_candidates else max(0, len(levels) - 1)
    points = [
        (1, "Intro", active, "#10B981"),
        (2, "Build-up", buildup_start, "#F59E0B"),
        (3, "Drop / Refrão", peak_index, "#EF4444"),
        (4, "Outro", outro_index, "#3B82F6"),
    ]
    return [
        {"slot": slot, "label": label, "position_ms": round(index * duration_seconds * 1000 / len(levels)),
         "color": color}
        for slot, label, index, color in points
    ]


def _write_analysis_tags(path, bpm, musical_key, camelot, lufs, true_peak):
    try:
        audio = MutagenFile(path)
        if audio is None:
            return
        if audio.tags is None:
            audio.add_tags()
        changed = False
        if isinstance(audio.tags, ID3):
            def update_id3(frame_id, frame, expected):
                nonlocal changed
                existing = audio.tags.get(frame_id)
                values = [str(value) for value in getattr(existing, "text", [])]
                if values == [expected]:
                    return
                audio.tags.delall(frame_id)
                audio.tags.add(frame)
                changed = True

            if bpm is not None:
                update_id3("TBPM", TBPM(encoding=3, text=f"{bpm:.1f}"), f"{bpm:.1f}")
            if musical_key:
                update_id3("TKEY", TKEY(encoding=3, text=musical_key), musical_key)
            if lufs is not None:
                gain = f"{-18.0 - lufs:.2f} dB"
                update_id3(
                    "TXXX:REPLAYGAIN_TRACK_GAIN",
                    TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=gain),
                    gain,
                )
            if true_peak is not None:
                peak = f"{10 ** (true_peak / 20):.6f}"
                update_id3(
                    "TXXX:REPLAYGAIN_TRACK_PEAK",
                    TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=peak),
                    peak,
                )
        elif hasattr(audio.tags, "__setitem__"):
            def update_tag(name, value):
                nonlocal changed
                current = audio.tags.get(name)
                values = current if isinstance(current, (list, tuple)) else [current]
                if [str(item) for item in values] == [value]:
                    return
                audio.tags[name] = [value]
                changed = True

            if bpm is not None:
                update_tag("bpm", f"{bpm:.1f}")
            if musical_key:
                update_tag("initialkey", musical_key)
            if lufs is not None:
                update_tag("replaygain_track_gain", f"{-18.0 - lufs:.2f} dB")
            if true_peak is not None:
                update_tag("replaygain_track_peak", f"{10 ** (true_peak / 20):.6f}")
        if changed:
            audio.save()
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Falha ao gravar tags de análise em %s: %s", path, exc)


def analyze_track(track_id):
    with closing(library.connect()) as conn:
        row = conn.execute(
            "SELECT id,path,genre_normalized,manual_override FROM tracks WHERE id=? OR file_path=?",
            (track_id, track_id),
        ).fetchone()
    if not row:
        return False
    path = row["path"]
    genre = row["genre_normalized"] or "Outros"
    bpm = read_tag_bpm(path)
    if bpm is None:
        bpm = estimate_bpm(path, genre)
    lufs, lra, true_peak = extract_loudness(path)
    try:
        info = MutagenFile(path)
        duration = float(getattr(getattr(info, "info", None), "length", 0) or 0)
    except Exception as exc:
        logging.getLogger("djcrate.analyzer").warning("Não foi possível ler a duração de %s: %s", path, exc)
        duration = 0.0
    waveform, cues = extract_waveform(path, duration)
    musical_key, camelot = detect_musical_key(path)
    rms_db = lufs - 3.0 if lufs is not None else None
    energy = calculate_energy_score(bpm, lufs, lra, genre, waveform)
    replaygain = -18.0 - lufs if lufs is not None else None
    replaygain_peak = 10 ** (true_peak / 20) if true_peak is not None else None
    _write_analysis_tags(path, bpm, musical_key, camelot, lufs, true_peak)
    try:
        file_stat = os.stat(path)
        file_size, file_mtime = file_stat.st_size, file_stat.st_mtime
    except OSError as exc:
        logging.getLogger("djcrate.analyzer").warning("Não foi possível atualizar o estado do arquivo %s: %s", path, exc)
        file_size = file_mtime = None
    with closing(library.connect()) as conn:
        conn.execute(
            "UPDATE tracks SET bpm=COALESCE(?,bpm),lufs_integrated=?,dynamic_range=?,rms_db=?,"
            "lufs_true_peak=?,replaygain_track_gain=?,replaygain_track_peak=?,energy_score=?,"
            "camelot_key=?,musical_key=?,waveform_json=?,file_size=COALESCE(?,file_size),"
            "file_mtime=COALESCE(?,file_mtime),analyzed_at=datetime('now') WHERE id=?",
            (bpm, lufs, lra, rms_db, true_peak, replaygain, replaygain_peak, energy,
             camelot, musical_key, json.dumps(waveform) if waveform else None,
             file_size, file_mtime, row["id"]),
        )
        conn.execute("DELETE FROM track_cues WHERE track_id=?", (row["id"],))
        if cues:
            conn.executemany(
                "INSERT INTO track_cues(track_id,slot,label,position_ms,color) VALUES(?,?,?,?,?)",
                [(row["id"], cue["slot"], cue["label"], cue["position_ms"], cue["color"]) for cue in cues],
            )
        conn.commit()
    return True


def start_analysis() -> dict:
    global ANALYSIS_PENDING
    with ANALYSIS_STATE_LOCK:
        if ANALYSIS_STOPPING:
            return {"stopping": True}
        if not ANALYSIS_LOCK.acquire(blocking=False):
            ANALYSIS_PENDING = True
            return {"already_running": True}
        ANALYSIS_PENDING = False
    try:
        with closing(library.connect()) as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM tracks WHERE analyzed_at IS NULL")]
        try:
            if ids:
                import numpy as np
                import librosa  # noqa: F401
                librosa.feature.chroma_cqt(y=np.zeros(22050 * 8, dtype=np.float32), sr=22050)
        except Exception:
            logging.getLogger("djcrate.analyzer").exception(
                "A análise de tonalidade não pôde ser inicializada; as demais análises continuarão."
            )
        futures = [ANALYSIS_EXECUTOR.submit(analyze_track, track_id) for track_id in ids]
    except Exception:
        ANALYSIS_LOCK.release()
        raise

    def release_when_complete():
        try:
            for future in futures:
                try:
                    future.result()
                except Exception:
                    logging.getLogger("djcrate.analyzer").exception("Falha na análise da faixa.")
        finally:
            ANALYSIS_LOCK.release()
            with ANALYSIS_STATE_LOCK:
                loop = ANALYSIS_LOOP
                restart = ANALYSIS_PENDING and not ANALYSIS_STOPPING
            if loop and loop.is_running():
                coroutine = hub.broadcast_json({"type": "analysis_completed", "tracks": len(futures)})
                try:
                    asyncio.run_coroutine_threadsafe(coroutine, loop)
                except RuntimeError as exc:
                    coroutine.close()
                    logging.getLogger("djcrate.analyzer").warning(
                        "Não foi possível notificar o fim da análise: %s", exc
                    )
            if restart:
                start_analysis()

    if futures:
        threading.Thread(target=release_when_complete, daemon=True).start()
    else:
        ANALYSIS_LOCK.release()
        with ANALYSIS_STATE_LOCK:
            restart = ANALYSIS_PENDING and not ANALYSIS_STOPPING
        if restart:
            start_analysis()
    return {"started": bool(futures), "tracks": len(futures)}


def resume_analysis() -> None:
    global ANALYSIS_STOPPING
    with ANALYSIS_STATE_LOCK:
        ANALYSIS_STOPPING = False


def stop_analysis() -> None:
    global ANALYSIS_PENDING, ANALYSIS_STOPPING
    with ANALYSIS_STATE_LOCK:
        ANALYSIS_STOPPING = True
        ANALYSIS_PENDING = False
