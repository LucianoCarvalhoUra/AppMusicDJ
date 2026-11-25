import unittest

from main import normalize_audius_track, normalize_jamendo_track


class SearchProviderTests(unittest.TestCase):
    def test_audius_excludes_tracks_without_download_permission(self) -> None:
        track = normalize_audius_track(
            {
                "id": "track-1",
                "title": "Sempre assim",
                "genre": "Pop",
                "is_downloadable": False,
                "user": {"name": "Artista"},
            }
        )

        self.assertIsNone(track)

    def test_audius_returns_official_download_endpoint_only(self) -> None:
        track = normalize_audius_track(
            {
                "id": "track-1",
                "title": "Faixa liberada",
                "duration": 120,
                "genre": "House",
                "is_downloadable": True,
                "stream": {"url": "https://example.invalid/stream"},
                "user": {"name": "Artista"},
            }
        )

        self.assertIsNotNone(track)
        self.assertEqual(
            track.download_url,
            "https://discoveryprovider.audius.co/v1/tracks/track-1/download?app_name=DJCrateManager",
        )
        self.assertNotIn("example.invalid", track.download_url)
        self.assertEqual(track.bitrate, 0)

    def test_audius_excludes_download_gated_tracks(self) -> None:
        track = normalize_audius_track(
            {
                "id": "track-1",
                "title": "Faixa com condição",
                "is_downloadable": True,
                "download_conditions": {"follow_user_id": 12},
                "user": {"name": "Artista"},
            }
        )

        self.assertIsNone(track)

    def test_jamendo_requires_explicit_download_permission(self) -> None:
        item = {
            "id": "42",
            "name": "Faixa",
            "artist_name": "Artista",
            "audiodownload": "https://mp3d.jamendo.com/download/42",
            "audiodownload_allowed": False,
        }

        self.assertIsNone(normalize_jamendo_track(item))

        item["audiodownload_allowed"] = True
        track = normalize_jamendo_track(item)
        self.assertIsNotNone(track)
        self.assertEqual(track.source, "Jamendo")
        self.assertEqual(track.bitrate, 0)


if __name__ == "__main__":
    unittest.main()
