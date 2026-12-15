"""
Unit and integration tests for the Import Playlist feature:
- Auth isolation (401 when unauthenticated)
- SSRF / scheme blocking on playlist URLs
- YouTube / YouTube Music playlist import creating a MongoDB playlist
- Spotify embed playlist parsing & track resolution
- Apple Music serialized-server-data parsing & track resolution
- yt-dlp fallback playlist extraction
- Empty/invalid playlist error handling
- Frontend profile menu placement, right-drawer DOM, CSS & JS bindings
"""

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.utils.security import get_current_user


class _FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _InMemoryPlaylistCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        stored = copy.deepcopy(doc)
        if "_id" not in stored:
            stored["_id"] = ObjectId()
        self.docs.append(stored)
        return _FakeInsertResult(stored["_id"])

    def aggregate(self, pipeline):
        user_id = None
        for stage in pipeline:
            if "$match" in stage and "user_id" in stage["$match"]:
                user_id = stage["$match"]["user_id"]
        matched = [
            copy.deepcopy(d) for d in self.docs
            if user_id is None or d.get("user_id") == user_id
        ]

        class _AggCursor:
            def __init__(self, items):
                self._items = items

            async def to_list(self, length=100):
                out = []
                for d in self._items[:length]:
                    out.append({
                        "_id": d["_id"],
                        "name": d.get("name", ""),
                        "description": d.get("description", ""),
                        "cover_url": d.get("cover_url", ""),
                        "is_public": d.get("is_public", False),
                        "created_at": d.get("created_at"),
                        "updated_at": d.get("updated_at"),
                        "track_count": d.get("track_count", len(d.get("tracks", []))),
                    })
                return out

        return _AggCursor(matched)

    async def find_one(self, query):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return copy.deepcopy(d)
        return None


class _FakeDB:
    def __init__(self):
        self.playlists = _InMemoryPlaylistCollection()


class TestPlaylistImport(unittest.TestCase):
    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent.parent
        self.fake_db = _FakeDB()
        self.test_user = {
            "_id": "507f1f77bcf86cd799439011",
            "username": "lokesh",
            "email": "lokesh@example.com",
        }
        app.dependency_overrides.clear()

    def tearDown(self):
        app.dependency_overrides.clear()

    def _authenticated_client(self) -> TestClient:
        app.dependency_overrides[get_current_user] = lambda: self.test_user
        app.dependency_overrides[get_db] = lambda: self.fake_db
        return TestClient(app)

    def test_import_playlist_requires_auth(self):
        """Unauthenticated POST /api/playlists/import must return 401."""
        client = TestClient(app)
        res = client.post(
            "/api/playlists/import",
            json={"url": "https://www.youtube.com/playlist?list=PL123456"},
        )
        self.assertEqual(res.status_code, 401)

    def test_import_playlist_blocks_ssrf_and_bad_schemes(self):
        """Private/loopback/metadata/non-HTTP URLs must be rejected with 400."""
        client = self._authenticated_client()
        blocked = [
            "http://127.0.0.1:8000/playlist",
            "http://localhost/playlist",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.5/playlist",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ]
        for url in blocked:
            res = client.post("/api/playlists/import", json={"url": url})
            self.assertEqual(res.status_code, 400, f"SSRF URL not blocked: {url} -> {res.status_code}")

    def test_import_youtube_playlist_creates_playlist_with_custom_name(self):
        """Importing a YouTube playlist stores all unique tracks and keeps user-supplied name."""
        client = self._authenticated_client()
        mock_tracks = [
            {
                "video_id": "dQw4w9WgXcQ",
                "title": "Song One",
                "artist": "Artist A",
                "duration": 210,
                "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            },
            {
                "video_id": "9bZkp7q19f0",
                "title": "Song Two",
                "artist": "Artist B",
                "duration": 252,
                "thumbnail": "https://i.ytimg.com/vi/9bZkp7q19f0/hqdefault.jpg",
            },
            # Duplicate video_id should be deduplicated
            {
                "video_id": "dQw4w9WgXcQ",
                "title": "Song One",
                "artist": "Artist A",
                "duration": 210,
                "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            },
        ]

        with patch(
            "app.services.playlist_import_service._fetch_ytmusic_playlist_sync",
            return_value=("Original YT Title", "https://lh3.googleusercontent.com/cover.jpg", mock_tracks),
        ):
            res = client.post(
                "/api/playlists/import",
                json={
                    "url": "https://www.youtube.com/playlist?list=PL4fGSI1pDJn6puJdseH2Rt9sMvt9E2M4i",
                    "name": "My Roadtrip Mix",
                },
            )

        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["playlist"]["name"], "My Roadtrip Mix")
        self.assertEqual(body["playlist"]["track_count"], 2)
        self.assertEqual(body["imported_count"], 2)
        self.assertEqual(body["source_platform"], "youtube")
        self.assertEqual(len(self.fake_db.playlists.docs), 1)
        saved_doc = self.fake_db.playlists.docs[0]
        self.assertEqual(saved_doc["name"], "My Roadtrip Mix")
        self.assertEqual([t["video_id"] for t in saved_doc["tracks"]], ["dQw4w9WgXcQ", "9bZkp7q19f0"])

        # Verify GET /api/playlists lists it cleanly without tracks array bloat
        list_res = client.get("/api/playlists")
        self.assertEqual(list_res.status_code, 200)
        listed = list_res.json()["playlists"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["name"], "My Roadtrip Mix")
        self.assertEqual(listed[0]["track_count"], 2)

    def test_import_spotify_playlist_resolves_tracks_and_uses_source_name_fallback(self):
        """Importing a Spotify playlist parses __NEXT_DATA__, resolves tracks, and uses source title if name omitted."""
        client = self._authenticated_client()
        next_data = {
            "props": {
                "pageProps": {
                    "state": {
                        "data": {
                            "entity": {
                                "name": "Late Night Vibes",
                                "coverArt": {
                                    "sources": [{"url": "https://i.scdn.co/image/cover640", "width": 640}]
                                },
                                "trackList": [
                                    {"title": "Arabic Kuthu", "subtitle": "Anirudh Ravichander", "duration": 279000},
                                    {"title": "Naatu Naatu", "subtitle": "Rahul Sipligunj", "duration": 215000},
                                ],
                            }
                        }
                    }
                }
            }
        }
        fake_html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></html>'
        fake_resp = MagicMock(status_code=200, text=fake_html)
        fake_http = MagicMock()
        fake_http.get = AsyncMock(return_value=fake_resp)

        def _fake_resolve(seed):
            mapping = {
                "Arabic Kuthu": {
                    "video_id": "KUN5Tk9mK2U",
                    "title": seed["title"],
                    "artist": seed["artist"],
                    "duration": 279,
                    "thumbnail": "https://i.ytimg.com/vi/KUN5Tk9mK2U/hqdefault.jpg",
                },
                "Naatu Naatu": {
                    "video_id": "OsU0CGZoV8E",
                    "title": seed["title"],
                    "artist": seed["artist"],
                    "duration": 215,
                    "thumbnail": "https://i.ytimg.com/vi/OsU0CGZoV8E/hqdefault.jpg",
                },
            }
            return mapping.get(seed["title"])

        with patch("app.services.playlist_import_service.get_http_client", return_value=fake_http), patch(
            "app.services.playlist_import_service._resolve_track_to_youtube_sync",
            side_effect=_fake_resolve,
        ):
            res = client.post(
                "/api/playlists/import",
                json={"url": "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"},
            )

        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["playlist"]["name"], "Late Night Vibes")
        self.assertEqual(body["source_platform"], "spotify")
        self.assertEqual(body["imported_count"], 2)
        self.assertEqual(len(body["tracks"]), 2)
        self.assertEqual(body["tracks"][0]["video_id"], "KUN5Tk9mK2U")

    def test_import_apple_music_playlist_parses_serialized_data(self):
        """Importing an Apple Music playlist parses serialized-server-data and creates a playlist."""
        client = self._authenticated_client()
        apple_payload = {
            "data": [
                {
                    "data": {
                        "sections": [
                            {
                                "itemKind": "containerDetailHeaderLockup",
                                "items": [
                                    {
                                        "title": "Top Hits Apple",
                                        "artwork": {"url": "https://is1-ssl.mzstatic.com/image/thumb/{w}x{h}bb.{f}"},
                                    }
                                ],
                            },
                            {
                                "itemKind": "trackLockup",
                                "items": [
                                    {
                                        "title": "Blinding Lights",
                                        "artistName": "The Weeknd",
                                        "duration": 200000,
                                        "artwork": {"url": "https://is1-ssl.mzstatic.com/image/thumb/{w}x{h}bb.{f}"},
                                    }
                                ],
                            },
                        ]
                    }
                }
            ]
        }
        fake_html = f'<script id="serialized-server-data" type="application/json">{json.dumps(apple_payload)}</script>'
        fake_resp = MagicMock(status_code=200, text=fake_html)
        fake_http = MagicMock()
        fake_http.get = AsyncMock(return_value=fake_resp)

        with patch("app.services.playlist_import_service.get_http_client", return_value=fake_http), patch(
            "app.services.playlist_import_service._resolve_track_to_youtube_sync",
            return_value={
                "video_id": "4NRXx6U8ABQ",
                "title": "Blinding Lights",
                "artist": "The Weeknd",
                "duration": 200,
                "thumbnail": "https://is1-ssl.mzstatic.com/image/thumb/600x600bb.jpg",
            },
        ):
            res = client.post(
                "/api/playlists/import",
                json={
                    "url": "https://music.apple.com/us/playlist/todays-hits/pl.f4d106fed2bd41149aaacabb233eb5eb",
                    "name": "Apple Import",
                },
            )

        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["playlist"]["name"], "Apple Import")
        self.assertEqual(body["source_platform"], "apple_music")
        self.assertEqual(body["imported_count"], 1)

    def test_import_empty_playlist_returns_422(self):
        """Empty or non-playlist links must fail cleanly with 422 without saving an empty playlist."""
        client = self._authenticated_client()
        with patch(
            "app.services.playlist_import_service._fetch_ytmusic_playlist_sync",
            return_value=("", "", []),
        ), patch(
            "app.services.playlist_import_service._extract_playlist_ytdlp_sync",
            return_value=("", "", [], []),
        ):
            res = client.post(
                "/api/playlists/import",
                json={"url": "https://www.youtube.com/playlist?list=PLempty"},
            )
        self.assertEqual(res.status_code, 422)
        self.assertEqual(len(self.fake_db.playlists.docs), 0)

    def test_frontend_profile_dropdown_and_drawer_wiring(self):
        """Verify Import Playlist appears below Notifications in profile menu and opens a right-side drawer."""
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        index_css = (self.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")

        notif_idx = index_html.find('id="btn-dropdown-notifications"')
        import_idx = index_html.find('id="btn-dropdown-import-playlist"')
        pair_idx = index_html.find('id="btn-dropdown-pair"')
        self.assertGreater(notif_idx, 0)
        self.assertGreater(import_idx, notif_idx)
        self.assertGreater(pair_idx, import_idx)

        for dom_id in (
            "import-playlist-drawer",
            "import-playlist-form",
            "import-playlist-url-input",
            "import-playlist-name-input",
            "btn-import-playlist-paste",
            "btn-import-playlist-submit",
            "btn-close-import-playlist",
            "btn-import-open-playlist",
            "btn-import-play-playlist",
        ):
            self.assertIn(f'id="{dom_id}"', index_html)

        self.assertIn(".import-playlist-drawer", index_css)
        self.assertIn(".import-playlist-input", index_css)
        self.assertIn("openImportPlaylistDrawer", library_js)
        self.assertIn("submitImportPlaylist", library_js)
        self.assertIn("/api/playlists/import", library_js)

    def test_playlists_top_level_nav_and_immediate_mutation_refresh(self):
        """Verify Playlists is placed next to Library as a top-level page and mutations bypass stale cache."""
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        app_js = (self.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")

        lib_btn_idx = index_html.find('id="sidebar-library-btn"')
        pl_btn_idx = index_html.find('id="sidebar-playlists-btn"')
        self.assertGreater(lib_btn_idx, 0)
        self.assertGreater(pl_btn_idx, lib_btn_idx)

        self.assertIn('data-page="playlists"', index_html)
        self.assertIn('id="page-playlists"', index_html)
        self.assertIn('id="playlists-page-content"', index_html)
        self.assertNotIn('data-tab="playlists"', index_html)
        self.assertIn("onclick=\"navigateTo('playlists')\"", index_html)

        self.assertIn("hash.startsWith('#playlists')", app_js)
        playlists_hash_idx = app_js.find("hash.startsWith('#playlists')")
        playlist_hash_idx = app_js.find("hash.startsWith('#playlist')", playlists_hash_idx + 1)
        self.assertGreater(playlist_hash_idx, playlists_hash_idx)
        self.assertIn("Library.renderPlaylistsPage()", app_js)

        del_body = library_js.split("async deleteCurrentPlaylist() {")[1].split("async removeTrackFromPlaylist(")[0]
        self.assertIn("await this.loadPlaylistsNav(true);", del_body)
        self.assertIn("navigateTo('playlists');", del_body)
        self.assertIn("renderPlaylistsGrid", del_body)

        create_body = library_js.split("async createPlaylist() {")[1].split("openImportPlaylistDrawer()")[0]
        self.assertIn("await this.loadPlaylistsNav(true);", create_body)

        rem_body = library_js.split("async removeTrackFromPlaylist(")[1].split("openAddToPlaylistModal(")[0]
        self.assertIn("this.loadPlaylistsNav(true)", rem_body)

        add_body = library_js.split("async addSelectedTrackTo(")[1].split("playAllLiked(")[0]
        self.assertIn("await this.loadPlaylistsNav(true);", add_body)

        self.assertIn("API.get('/api/playlists', { cache: 'no-store' })", library_js)

    def test_unified_create_or_import_playlist_modal_and_clean_cards(self):
        """Verify Playlists header text is removed, description field is deleted, modal supports Import checkbox, and cards are unified."""
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        index_css = (self.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")

        # 1. Removed redundant Playlists page header & subtitle
        playlists_section = index_html.split('id="page-playlists"')[1].split("</section>")[0]
        self.assertNotIn("Create, import, and manage your playlists", playlists_section)
        self.assertNotIn("page-title", playlists_section)

        # 2. Modal updated to Create or Import Playlist without Description (optional)
        modal_section = index_html.split('id="playlist-modal"')[1].split("<!--      ADD TO PLAYLIST MODAL")[0]
        self.assertIn("Create or Import Playlist", modal_section)
        self.assertNotIn("Description (optional)", modal_section)
        self.assertNotIn("playlist-desc-input", modal_section)

        name_idx = modal_section.find('id="playlist-name-input"')
        checkbox_idx = modal_section.find('id="playlist-import-checkbox"')
        url_group_idx = modal_section.find('id="playlist-import-url-group"')
        url_input_idx = modal_section.find('id="playlist-modal-url-input"')
        self.assertGreater(name_idx, 0)
        self.assertGreater(checkbox_idx, name_idx)
        self.assertGreater(url_group_idx, checkbox_idx)
        self.assertGreater(url_input_idx, url_group_idx)
        self.assertIn('id="btn-playlist-modal-paste"', modal_section)

        # 3. JS wiring for Create or Import mode + clean playlist cards
        self.assertIn("togglePlaylistImportMode", library_js)
        self.assertIn("playlist-import-checkbox", library_js)
        self.assertIn("playlist-modal-url-input", library_js)
        self.assertIn("_importPlaylistFromApi", library_js)
        self.assertIn("playlist-card-create", library_js)
        self.assertIn("Create or Import", library_js)
        self.assertNotIn("playlist-desc-input", library_js)

        # 4. Clean playlist card CSS classes
        self.assertIn(".playlist-card-create-cover", index_css)
        self.assertIn(".playlist-card-meta", index_css)
        self.assertIn(".playlist-import-toggle", index_css)

    def test_like_ui_sync_logout_cleanup_and_extract_history_race_fixes(self):
        """Verify like row sync, logout cache cleanup, and Extract history race-safe refresh."""
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")
        extract_js = (self.root_dir / "frontend" / "js" / "extract.js").read_text(encoding="utf-8")
        auth_js = (self.root_dir / "frontend" / "js" / "auth.js").read_text(encoding="utf-8")

        self.assertIn("document.querySelectorAll('.btn-like[data-video-id]')", library_js)
        self.assertIn("AppState.user.liked_tracks = list;", library_js)
        self.assertIn("API.get('/api/auth/liked', { cache: 'no-store' })", library_js)
        self.assertIn('data-video-id="${safeVid}"', extract_js)

        self.assertIn("localStorage.removeItem('wave_extract_history')", auth_js)
        self.assertIn("Extract._historyRequestSeq += 1", auth_js)

        self.assertIn("async loadHistory(force = false)", extract_js)
        self.assertIn("_historyRequestSeq", extract_js)
        self.assertIn("API.get('/api/extract/history?limit=15', { cache: 'no-store' })", extract_js)
        self.assertIn("await this.loadHistory(true);", extract_js)


if __name__ == "__main__":
    unittest.main()
