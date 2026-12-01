import json
import random
import unicodedata
from contextlib import closing

from . import library

PROFILES = {
    "party_arc": [
        ("warmup", 0.0, 0.18, 3.0, 5.0),
        ("buildup", 0.18, 0.40, 5.0, 7.5),
        ("peak", 0.40, 0.80, 8.0, 10.0),
        ("sustain", 0.80, 1.0, 7.5, 9.0),
    ],
    "high_energy": [
        ("buildup", 0.0, 0.15, 6.0, 7.5),
        ("peak", 0.15, 1.0, 8.0, 10.0),
    ],
    "sunset_lounge": [
        ("warmup", 0.0, 0.50, 2.5, 4.0),
        ("buildup", 0.50, 1.0, 4.0, 6.0),
    ],
}


def clamp(value, low, high):
    return max(low, min(high, value))


def normalize_artist(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch)).lower()
    return "".join(ch for ch in value if ch.isalnum() or ch.isspace()).strip()


def get_profile(profile):
    return PROFILES.get(profile, PROFILES["party_arc"])


def phase_and_target(profile, progress):
    phases = get_profile(profile)
    for phase, start, end, energy_start, energy_end in phases:
        if progress <= end:
            local = clamp((progress - start) / max(end - start, 0.0001), 0.0, 1.0)
            target = energy_start + (energy_end - energy_start) * local
            return phase, target
    phase, start, end, energy_start, energy_end = phases[-1]
    return phase, energy_end


def track_dict(row):
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "artist": row["artist"] or "Desconhecido",
        "album": row["album"] or "",
        "genre_normalized": row["genre_normalized"] or "Outros",
        "duration_sec": float(row["duration"] or row["duration_sec"] or 0),
        "bpm": row["bpm"],
        "energy_score": row["energy_score"],
        "camelot_key": row["camelot_key"],
        "musical_key": row["musical_key"],
        "waveform": json.loads(row["waveform_json"]) if row["waveform_json"] else None,
        "cover_available": bool(row["cover_art_path"]),
        "file_path": row["file_path"] or row["path"],
    }


def candidate_pool(genres):
    genres = [library.normalize_genre(g) for g in genres if g]
    with closing(library.connect()) as conn:
        if genres:
            marks = ",".join("?" for _ in genres)
            rows = conn.execute(
                f"SELECT * FROM tracks WHERE genre_normalized IN ({marks}) AND energy_score IS NOT NULL",
                genres,
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM tracks WHERE energy_score IS NOT NULL").fetchall()
        cue_rows = []
        if rows:
            ids = [row["id"] for row in rows]
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                marks = ",".join("?" for _ in part)
                cue_rows.extend(conn.execute(
                    f"SELECT track_id,slot,label,position_ms,color FROM track_cues WHERE track_id IN ({marks}) ORDER BY slot",
                    part,
                ).fetchall())
    cues = {}
    for cue in cue_rows:
        cues.setdefault(cue["track_id"], []).append({
            "slot": cue["slot"], "label": cue["label"],
            "position_ms": cue["position_ms"], "color": cue["color"],
        })
    tracks = [track_dict(row) for row in rows]
    for track in tracks:
        track["cues"] = cues.get(track["id"], [])
    return tracks


def bpm_score(candidate_bpm, previous_bpm):
    if not candidate_bpm or not previous_bpm:
        return 0.0
    delta = abs(float(candidate_bpm) - float(previous_bpm))
    if delta <= 6:
        return 0.8
    if delta <= 12:
        return 0.0
    return -0.4 * (delta - 12)


def harmonic_transition_score(candidate, previous):
    candidate_key = candidate.get("camelot_key")
    previous_key = previous.get("camelot_key")
    if not candidate_key or not previous_key:
        return 0
    try:
        candidate_number, candidate_mode = int(candidate_key[:-1]), candidate_key[-1].upper()
        previous_number, previous_mode = int(previous_key[:-1]), previous_key[-1].upper()
    except (ValueError, TypeError):
        return 0
    if candidate_number not in range(1, 13) or previous_number not in range(1, 13):
        return 0
    if candidate_key == previous_key or (candidate_number == previous_number and candidate_mode != previous_mode):
        return 40
    distance = min((candidate_number - previous_number) % 12, (previous_number - candidate_number) % 12)
    if candidate_mode == previous_mode and distance == 1:
        return 30
    if candidate_mode == previous_mode and distance in (2, 7):
        return 15
    return 0


def generate_set(genres, profile="party_arc", target_minutes=90, locked_tracks=None, prioritize_harmony=True):
    locked_tracks = locked_tracks or []
    target_sec = max(30, int(target_minutes)) * 60
    pool = candidate_pool(genres)
    if not pool:
        raise ValueError("Nenhuma faixa analisada encontrada para os ritmos selecionados. Escaneie pastas ou selecione outros ritmos.")

    locked_by_position = {int(item["position"]): item["track_id"] for item in locked_tracks}
    pool_by_id = {str(track["id"]): track for track in pool}
    used = set()
    tracks = []
    elapsed = 0.0
    position = 1

    while elapsed < target_sec:
        progress = elapsed / target_sec
        phase, target_energy = phase_and_target(profile, progress)
        locked_id = locked_by_position.get(position)
        selected = pool_by_id.get(str(locked_id)) if locked_id is not None else None
        locked = selected is not None

        if selected is not None:
            used.add(str(selected["id"]))
        else:
            available = [c for c in pool if str(c["id"]) not in used]
            if not available:
                break
            previous = tracks[-1]["track"] if tracks else None
            scored = []
            streak = 0
            if previous:
                streak = 1
                for item in reversed(tracks[:-1]):
                    if item["track"]["genre_normalized"] == previous["genre_normalized"]:
                        streak += 1
                    else:
                        break
            for candidate in available:
                energy = candidate["energy_score"] or 1
                score = -2.5 * abs(energy - target_energy)
                if profile == "party_arc" and phase in ("peak", "sustain") and energy < 7:
                    score -= 4.0
                if previous:
                    score += bpm_score(candidate["bpm"], previous["bpm"])
                    if prioritize_harmony:
                        score += harmonic_transition_score(candidate, previous)
                        if candidate["bpm"] and previous["bpm"]:
                            bpm_delta_percent = abs(candidate["bpm"] - previous["bpm"]) / previous["bpm"]
                            if bpm_delta_percent <= 0.06:
                                score += 25
                        if candidate["energy_score"] and previous["energy_score"]:
                            energy_delta = abs(candidate["energy_score"] - previous["energy_score"])
                            if energy_delta in (2, 7):
                                score += 15
                    if candidate["genre_normalized"] == previous["genre_normalized"]:
                        score += 1.5 if streak < 3 else -3.5
                    for recent in tracks[-4:]:
                        recent_track = recent["track"]
                        if normalize_artist(candidate["artist"]) == normalize_artist(recent_track["artist"]):
                            score -= 10.0
                        if normalize_artist(candidate["title"]) == normalize_artist(recent_track["title"]):
                            score -= 12.0
                scored.append((score, candidate))
            scored.sort(key=lambda item: item[0], reverse=True)
            top = [(score + random.uniform(0, 0.8), candidate) for score, candidate in scored[:5]]
            top.sort(key=lambda item: item[0], reverse=True)
            selected = top[0][1]
            used.add(str(selected["id"]))

        duration = float(selected["duration_sec"] or 180)
        tracks.append({"position": position, "phase": phase, "locked": locked, "track": selected})
        elapsed += duration
        position += 1
        if position > 500:
            break

    total = sum(float(item["track"]["duration_sec"] or 180) for item in tracks)
    return {
        "profile": profile,
        "genres": genres,
        "target_minutes": target_minutes,
        "total_duration_sec": total,
        "track_count": len(tracks),
        "tracks": tracks,
    }
