import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import main


class DjBridgeTests(unittest.TestCase):
    def test_sync_is_idempotent_for_xml_and_m3u8(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            music_dir = root / "music"
            export_dir = root / "dj_export"
            music_dir.mkdir()
            track_path = music_dir / "Artist - Track.mp3"
            track_path.write_bytes(b"mp3")
            request = main.TrackRequest(
                title="Track",
                artist="Artist",
                album="Album",
                genre="House",
                file_path=str(track_path),
            )
            details = main.AudioDetails(size=3, duration=210, bitrate=320, sample_rate=44100)

            with (
                patch.object(main, "REKORDBOX_XML", export_dir / "rekordbox.xml"),
                patch.object(main, "M3U8_PLAYLIST", export_dir / "novas_faixas.m3u8"),
            ):
                main.upsert_rekordbox_track(track_path, request, details)
                main.upsert_m3u8_track(track_path, request)
                main.upsert_rekordbox_track(track_path, request, details)
                main.upsert_m3u8_track(track_path, request)

            tree = ET.parse(export_dir / "rekordbox.xml")
            collection = tree.getroot().find("COLLECTION")
            playlist = tree.getroot().find("./PLAYLISTS/NODE/NODE")
            playlist_content = (export_dir / "novas_faixas.m3u8").read_text(encoding="utf-8")

            self.assertEqual(collection.get("Entries"), "1")
            self.assertEqual(len(collection.findall("TRACK")), 1)
            self.assertEqual(playlist.get("Entries"), "1")
            self.assertEqual(len(playlist.findall("TRACK")), 1)
            self.assertEqual(playlist_content.count(track_path.as_posix()), 1)

    def test_resolve_track_path_rejects_files_outside_music_library(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            music_dir = root / "music"
            music_dir.mkdir()
            outside_file = root / "outside.mp3"
            outside_file.write_bytes(b"mp3")

            with self.assertRaises(HTTPException) as raised:
                main.resolve_track_path(str(outside_file), music_dir)

            self.assertEqual(raised.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
