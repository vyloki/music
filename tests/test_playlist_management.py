"""
Unit and integration tests for Playlist Detail Management features:
- Reorder tracks (PUT /api/playlists/{id}/reorder)
- Shuffle playlist track order (POST /api/playlists/{id}/shuffle)
- Merge playlists ("into_current" and "new" modes, deduplication, self-merge & IDOR guards)
- Frontend DOM, CSS, and JS wiring for Add sidebar drawer, Shuffle button,
  Three-dots menu, Reorder mode buttons, and Merge modal.
"""

import copy
import unittest
from pathlib import Path

from bson import ObjectId
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.utils.security import get_current_user


class _FakeInsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _FakeUpdateResult:
    def __init__(self, matched_count):
        self.matched_count = matched_count


class _InMemoryPlaylistCollection:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        stored = copy.deepcopy(doc)
        if "_id" not in stored:
            stored["_id"] = ObjectId()
        self.docs.append(stored)
        return _FakeInsertResult(stored["_id"])

    def _matches(self, doc, query):
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif isinstance(v, dict) and "$exists" in v:
                exists = k in doc
                if exists != bool(v["$exists"]):
                    return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    async def find_one(self, query):
        for d in self.docs:
            if self._matches(d, query):
                return copy.deepcopy(d)
        return None

    async def update_one(self, query, update):
        for d in self.docs:
            if self._matches(d, query):
                if "$set" in update:
                    for k, v in update["$set"].items():
                        d[k] = copy.deepcopy(v)
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        d[k] = d.get(k, 0) + v
                if "$push" in update:
                    for k, v in update["$push"].items():
                        arr = d.setdefault(k, [])
                        if isinstance(v, dict) and "$each" in v:
                            arr.extend(copy.deepcopy(v["$each"]))
                        else:
                            arr.append(copy.deepcopy(v))
                return _FakeUpdateResult(1)
        return _FakeUpdateResult(0)


class _FakeDB:
    def __init__(self):
        self.playlists = _InMemoryPlaylistCollection()


def _make_track(vid: str, title: str, artist: str = "Artist", thumb: str = "") -> dict:
    return {
        "video_id": vid,
        "title": title,
        "artist": artist,
        "duration": 200,
        "thumbnail": thumb or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    }


class TestPlaylistManagement(unittest.TestCase):
    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent.parent
        self.fake_db = _FakeDB()
        self.user_id = ObjectId("507f1f77bcf86cd799439011")
        self.other_user_id = ObjectId("507f1f77bcf86cd799439099")
        self.test_user = {
            "_id": str(self.user_id),
            "username": "lokesh",
            "email": "lokesh@example.com",
        }

        self.pl_a_id = ObjectId()
        self.pl_b_id = ObjectId()
        self.other_pl_id = ObjectId()

        self.fake_db.playlists.docs = [
            {
                "_id": self.pl_a_id,
                "user_id": self.user_id,
                "name": "Playlist A",
                "description": "",
                "tracks": [
                    _make_track("vid00000001", "Song One"),
                    _make_track("vid00000002", "Song Two"),
                    _make_track("vid00000003", "Song Three"),
                ],
                "track_count": 3,
                "cover_url": "https://i.ytimg.com/vi/vid00000001/hqdefault.jpg",
            },
            {
                "_id": self.pl_b_id,
                "user_id": self.user_id,
                "name": "Playlist B",
                "description": "",
                "tracks": [
                    _make_track("vid00000002", "Song Two"),
                    _make_track("vid00000004", "Song Four"),
                    _make_track("vid00000005", "Song Five"),
                ],
                "track_count": 3,
                "cover_url": "https://i.ytimg.com/vi/vid00000002/hqdefault.jpg",
            },
            {
                "_id": self.other_pl_id,
                "user_id": self.other_user_id,
                "name": "Other User Mix",
                "tracks": [_make_track("vid00000099", "Secret Song")],
                "track_count": 1,
                "cover_url": "",
            },
        ]
        app.dependency_overrides.clear()

    def tearDown(self):
        app.dependency_overrides.clear()

    def _authenticated_client(self) -> TestClient:
        app.dependency_overrides[get_current_user] = lambda: self.test_user
        app.dependency_overrides[get_db] = lambda: self.fake_db
        return TestClient(app)

    def test_reorder_playlist_tracks_and_preserve_unlisted(self):
        """PUT /api/playlists/{id}/reorder updates track order and preserves any unlisted tracks."""
        client = self._authenticated_client()
        res = client.put(
            f"/api/playlists/{self.pl_a_id}/reorder",
            json={"video_ids": ["vid00000003", "vid00000001"]},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual([t["video_id"] for t in body["tracks"]], ["vid00000003", "vid00000001", "vid00000002"])
        self.assertEqual(body["track_count"], 3)

    def test_reorder_rejects_bad_id_and_idor(self):
        """Invalid ObjectId returns 400 and another user's playlist returns 404."""
        client = self._authenticated_client()
        bad_res = client.put("/api/playlists/not-a-valid-id/reorder", json={"video_ids": ["vid1"]})
        self.assertEqual(bad_res.status_code, 400)

        idor_res = client.put(f"/api/playlists/{self.other_pl_id}/reorder", json={"video_ids": ["vid00000099"]})
        self.assertEqual(idor_res.status_code, 404)

    def test_shuffle_playlist_order_persists_all_tracks(self):
        """POST /api/playlists/{id}/shuffle preserves all tracks and updates order when >= 2 songs."""
        client = self._authenticated_client()
        res = client.post(f"/api/playlists/{self.pl_a_id}/shuffle")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["track_count"], 3)
        self.assertEqual(
            sorted(t["video_id"] for t in body["tracks"]),
            ["vid00000001", "vid00000002", "vid00000003"],
        )
        self.assertNotEqual(
            [t["video_id"] for t in body["tracks"]],
            ["vid00000001", "vid00000002", "vid00000003"],
        )

    def test_merge_into_current_playlist_deduplicates(self):
        """POST /api/playlists/{id}/merge with mode=into_current appends unique songs only."""
        client = self._authenticated_client()
        res = client.post(
            f"/api/playlists/{self.pl_a_id}/merge",
            json={"source_playlist_id": str(self.pl_b_id), "mode": "into_current"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["mode"], "into_current")
        self.assertEqual(body["added_count"], 2)
        self.assertEqual(body["skipped_count"], 1)
        self.assertEqual(body["track_count"], 5)

        updated = self.fake_db.playlists.docs[0]
        self.assertEqual(
            [t["video_id"] for t in updated["tracks"]],
            ["vid00000001", "vid00000002", "vid00000003", "vid00000004", "vid00000005"],
        )

    def test_merge_with_another_playlist_creates_new_playlist(self):
        """POST /api/playlists/{id}/merge with mode=new creates a combined playlist without altering sources."""
        client = self._authenticated_client()
        res = client.post(
            f"/api/playlists/{self.pl_a_id}/merge",
            json={"source_playlist_id": str(self.pl_b_id), "mode": "new", "name": "Mega Mix"},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["mode"], "new")
        self.assertEqual(body["playlist"]["name"], "Mega Mix")
        self.assertEqual(body["playlist"]["track_count"], 5)
        self.assertEqual(body["skipped_count"], 1)
        self.assertEqual(len(self.fake_db.playlists.docs), 4)
        self.assertEqual(len(self.fake_db.playlists.docs[0]["tracks"]), 3)
        self.assertEqual(len(self.fake_db.playlists.docs[1]["tracks"]), 3)

    def test_merge_blocks_self_merge_and_idor(self):
        """Self-merge returns 400 and merging another user's playlist returns 404."""
        client = self._authenticated_client()
        self_res = client.post(
            f"/api/playlists/{self.pl_a_id}/merge",
            json={"source_playlist_id": str(self.pl_a_id), "mode": "into_current"},
        )
        self.assertEqual(self_res.status_code, 400)

        idor_res = client.post(
            f"/api/playlists/{self.pl_a_id}/merge",
            json={"source_playlist_id": str(self.other_pl_id), "mode": "into_current"},
        )
        self.assertEqual(idor_res.status_code, 404)

    def test_frontend_playlist_controls_and_drawers_wired(self):
        """Verify HTML, CSS, and JS contain Add drawer, Shuffle, Three-dots menu, Reorder, and Merge."""
        index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        library_js = (self.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")
        index_css = (self.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")

        for dom_id in (
            'id="btn-playlist-add"',
            'id="btn-shuffle-playlist"',
            'id="btn-playlist-more"',
            'id="playlist-more-menu"',
            'id="btn-playlist-reorder"',
            'id="btn-playlist-shuffle-order"',
            'id="btn-playlist-merge-with"',
            'id="btn-playlist-merge-into"',
            'id="btn-delete-playlist"',
            'id="playlist-reorder-bar"',
            'id="btn-playlist-reorder-done"',
            'id="playlist-add-drawer"',
            'id="playlist-add-search-input"',
            'id="playlist-add-results"',
            'id="playlist-merge-modal"',
            'id="playlist-merge-list"',
        ):
            self.assertIn(dom_id, index_html)

        for method_name in (
            "openPlaylistAddDrawer",
            "searchSongsForPlaylist",
            "addTrackFromDrawer",
            "shufflePlayCurrentPlaylist",
            "shuffleCurrentPlaylistOrder",
            "toggleReorderMode",
            "movePlaylistTrack",
            "openMergePlaylistModal",
            "submitMergePlaylist",
        ):
            self.assertIn(method_name, library_js)

        for css_sel in (
            ".playlist-more-menu",
            ".playlist-reorder-bar",
            ".btn-reorder-move",
            ".playlist-add-drawer",
            ".playlist-add-row-btn",
            ".merge-playlist-option",
        ):
            self.assertIn(css_sel, index_css)


if __name__ == "__main__":
    unittest.main()
