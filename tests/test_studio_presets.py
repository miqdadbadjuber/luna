import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from luna import storage_manager, studio_presets, vault_service
from luna.app import app

SUBTITLE_LOOK = {
    "subStyle": "luna-karaoke", "subSize": "custom", "customScale": 130,
    "subPos": "custom", "posX": 40, "posY": 60,
}
VIDEO_LOOK = {
    "color": {"preset": "custom", "brightness": 5, "contrast": 12, "warmth": -8, "vignette": 20},
    "cropRatio": "9:16",
    "audioEnhance": {"normalize": True, "denoise": False, "autoDuck": True},
}


class TestStudioPresets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"MEDIA_STORAGE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = os.path.join(self.tmp.name, storage_manager.STUDIO_PRESETS_FILE)
        self.client = TestClient(app)

    def _save(self, name="My look", mode="ai_clip", settings=None, **extra):
        body = {"mode": mode, "name": name, "settings": settings or SUBTITLE_LOOK, **extra}
        return self.client.post("/api/studio-presets", json=body)

    def _list(self, mode="ai_clip"):
        res = self.client.get("/api/studio-presets", params={"mode": mode})
        self.assertEqual(res.status_code, 200)
        return res.json()["presets"]

    def test_save_list_and_delete_keep_modes_apart(self):
        self.assertEqual(self._list(), [])
        self.assertFalse(os.path.exists(self.path), "listing must not create the file")

        self.assertEqual(self._save().status_code, 200)
        self.assertEqual(self._save(mode="full_video", settings=VIDEO_LOOK).status_code, 200)

        clip_preset, = self._list("ai_clip")
        self.assertEqual(clip_preset["settings"], SUBTITLE_LOOK)
        video_preset, = self._list("full_video")
        self.assertEqual(video_preset["settings"]["cropRatio"], "9:16")
        self.assertEqual(video_preset["settings"]["color"]["warmth"], -8)
        self.assertEqual(video_preset["settings"]["audioEnhance"], VIDEO_LOOK["audioEnhance"])

        url = f"/api/studio-presets/{clip_preset['id']}"
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertEqual(self._list("ai_clip"), [])
        self.assertEqual(len(self._list("full_video")), 1)

    def test_a_taken_name_is_only_overwritten_when_asked(self):
        first = self._save("Podcast").json()["preset"]
        changed = {**SUBTITLE_LOOK, "subStyle": "selene"}
        self.assertEqual(self._save(" podcast ", settings=changed).status_code, 409)
        self.assertEqual(self._list()[0]["settings"]["subStyle"], "luna-karaoke")

        replaced = self._save("podcast", settings=changed, replace=True)
        self.assertEqual(replaced.status_code, 200)
        self.assertEqual(replaced.json()["preset"]["id"], first["id"])
        self.assertEqual([p["settings"]["subStyle"] for p in self._list()], ["selene"])

    def test_text_music_and_out_of_range_values_are_not_stored(self):
        self._save(settings={
            **SUBTITLE_LOOK, "subStyle": "unknown", "customScale": 9999, "posX": -5,
            "cues": [{"text": "secret line"}], "music": {"assetName": "song.mp3"}, "caption": "hello",
        })
        settings = self._list()[0]["settings"]
        self.assertEqual(set(settings), set(SUBTITLE_LOOK))
        self.assertEqual((settings["subStyle"], settings["customScale"], settings["posX"]), ("none", 200, 15.0))
        with open(self.path, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("secret line", raw)
        self.assertNotIn("song.mp3", raw)

    def test_invalid_requests_are_rejected(self):
        self.assertEqual(self._save(name="   ").status_code, 400)
        self.assertEqual(self._save(name="x" * 41).status_code, 400)
        self.assertEqual(self._save(mode="other").status_code, 400)
        self.assertEqual(self._save(mode="full_video", settings={"color": {"contrast": "abc"}}).status_code, 400)
        self.assertEqual(self.client.post("/api/studio-presets", json=["x"]).status_code, 400)
        self.assertEqual(self.client.post("/api/studio-presets", json={"mode": "ai_clip", "name": "x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/studio-presets", params={"mode": "other"}).status_code, 400)
        self.assertFalse(os.path.exists(self.path))

    def test_preset_limit(self):
        with patch.object(studio_presets, "MAX_PRESETS_PER_MODE", 1):
            self.assertEqual(self._save("One").status_code, 200)
            self.assertEqual(self._save("Two").status_code, 400)
            self.assertEqual(self._save("One", replace=True).status_code, 200)
            self.assertEqual(self._save("Two", mode="full_video", settings=VIDEO_LOOK).status_code, 200)

    def test_an_unreadable_file_is_never_overwritten(self):
        for broken in ("{not json", '{"presets": "oops"}'):
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(broken)
            self.assertEqual(self.client.get("/api/studio-presets").status_code, 500)
            self.assertEqual(self._save().status_code, 500)
            with open(self.path, encoding="utf-8") as f:
                self.assertEqual(f.read(), broken)

    def test_a_broken_entry_does_not_hide_the_others(self):
        self._save("Good")
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        data["presets"] += ["junk", {"id": "x", "name": "Bad", "mode": "nope", "settings": {}}]
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.assertEqual([p["name"] for p in self._list()], ["Good"])

    def test_presets_file_is_not_counted_as_media(self):
        self._save()
        self.assertEqual(vault_service.get_storage_stats()["total_files"], 0)

    def test_presets_move_with_the_storage_folder(self):
        with tempfile.TemporaryDirectory() as new_root, tempfile.TemporaryDirectory() as fallback:
            loose = os.path.join(fallback, "loose.mp4")
            with open(loose, "wb") as f:
                f.write(b"x")
            for source in (self.tmp.name, fallback):
                with self.subTest(source=source), patch.object(storage_manager, "FALLBACK_PATH", fallback):
                    src = os.path.join(source, storage_manager.STUDIO_PRESETS_FILE)
                    dst = os.path.join(new_root, storage_manager.STUDIO_PRESETS_FILE)
                    with open(src, "w", encoding="utf-8") as f:
                        f.write('{"presets": []}')
                    self.assertEqual(storage_manager.migrate_storage(source, new_root)["status"], "success")
                    self.assertTrue(os.path.isfile(dst))
                    self.assertFalse(os.path.exists(src))
                    os.remove(dst)
            self.assertTrue(os.path.isfile(loose), "other loose files stay in the shared output folder")


if __name__ == "__main__":
    unittest.main()
