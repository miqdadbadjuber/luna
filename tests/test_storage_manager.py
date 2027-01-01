import datetime
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from luna import storage_manager, vault_service


class TestStorageManager(unittest.TestCase):
    def setUp(self):
        # Create a temporary directory for isolated file operations during testing
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_constants(self):
        """Verify required constants and category mapping."""
        expected_default = r"D:\Luna-Media" if os.name == "nt" else storage_manager.FALLBACK_PATH
        self.assertEqual(storage_manager.DEFAULT_D_PATH, expected_default)
        self.assertEqual(
            storage_manager.FALLBACK_PATH,
            os.path.join(storage_manager.BASE_DIR, "output"),
        )
        expected_category_map = {
            "youtube_ai_clip": "01-AI-Clips",
            "youtube_video": "02-YouTube-Full",
            "instagram_video": "03-Instagram-Reels",
            "tiktok_video": "04-TikTok-Clean",
            "youtube_audio": "05-Audio-MP3",
            "kick_video": "06-Kick",
        }
        self.assertEqual(storage_manager.CATEGORY_MAP, expected_category_map)

    def test_sanitize_name(self):
        """Test removal of invalid chars (\\/*?:\"<>|#) and whitespace normalization."""
        dirty = 'Video\\Title/With:Bad*Chars?"And<Arrows>|Pipe#Hash'
        cleaned = storage_manager.sanitize_name(dirty)
        self.assertEqual(cleaned, "VideoTitleWithBadCharsAndArrowsPipeHash")

        # Test spacing and trimming
        spaced = "   My   Video  :  Title   #1   "
        self.assertEqual(storage_manager.sanitize_name(spaced), "My Video Title 1")

        # Test empty or falsy inputs
        self.assertEqual(storage_manager.sanitize_name(""), "")
        self.assertEqual(storage_manager.sanitize_name(None), "")
        self.assertEqual(storage_manager.sanitize_name(":::###???"), "")

        # Test preserved valid characters (alphanumeric, dash, parentheses, underscore)
        normal = "Podcast-Episode_(1080p)_v2"
        self.assertEqual(storage_manager.sanitize_name(normal), normal)

    def test_sanitize_name_escapes_superscript_windows_devices(self):
        for prefix in ("com", "LPT"):
            for digit in "¹²³":
                for extension in ("", ".mp4"):
                    name = f"{prefix}{digit}{extension}"
                    with self.subTest(name=name):
                        self.assertEqual(storage_manager.sanitize_name(name), f"_{name}")

        self.assertEqual(storage_manager.sanitize_name("COM⁴.mp4"), "COM⁴.mp4")

    def test_format_media_filename(self):
        """Test formatting of media filenames."""
        # Without prefix
        fn1 = storage_manager.format_media_filename(
            "Sample Video", "mp4", date="2026-09-07"
        )
        self.assertEqual(fn1, "2026-09-07_Sample Video.mp4")

        # With prefix
        fn2 = storage_manager.format_media_filename(
            "Podcast Interview", "mp4", prefix="1080p", date="2026-09-07"
        )
        self.assertEqual(fn2, "2026-09-07_1080p_Podcast Interview.mp4")

        # Prefix with trailing underscore and ext with leading dot
        fn3 = storage_manager.format_media_filename(
            "Song Audio", ".mp3", prefix="320kbps_", date="2026-09-07"
        )
        self.assertEqual(fn3, "2026-09-07_320kbps_Song Audio.mp3")

        # Dirty title with invalid characters
        fn4 = storage_manager.format_media_filename(
            "Great / Video: #1?", "mp4", prefix="clean", date="2026-09-07"
        )
        self.assertEqual(fn4, "2026-09-07_clean_Great Video 1.mp4")

        # Default date should match today
        today_str = datetime.date.today().strftime("%Y-%m-%d")
        fn_today = storage_manager.format_media_filename("Daily Vlog", "mp4")
        self.assertTrue(fn_today.startswith(f"{today_str}_"))
        self.assertTrue(fn_today.endswith("Daily Vlog.mp4"))

        # Empty title fallback
        fn_empty = storage_manager.format_media_filename("", "mp4", date="2026-09-07")
        self.assertEqual(fn_empty, "2026-09-07_media.mp4")

    def test_format_clip_folder(self):
        """Test formatting of clip folder names."""
        folder = storage_manager.format_clip_folder(
            "How to Make AI Shorts", date="2026-09-07"
        )
        self.assertEqual(folder, "2026-09-07_How to Make AI Shorts")

        # Dirty title
        dirty_folder = storage_manager.format_clip_folder(
            "Tutorial: AI Shorts #Viral?", date="2026-09-07"
        )
        self.assertEqual(dirty_folder, "2026-09-07_Tutorial AI Shorts Viral")

        # Default date should match today
        today_str = datetime.date.today().strftime("%Y-%m-%d")
        folder_today = storage_manager.format_clip_folder("Live Stream")
        self.assertEqual(folder_today, f"{today_str}_Live Stream")

        # Empty title fallback
        folder_empty = storage_manager.format_clip_folder("", date="2026-09-07")
        self.assertEqual(folder_empty, "2026-09-07_media")

    def test_get_storage_root_fallback_when_d_not_present(self):
        """Verify fallback to FALLBACK_PATH when D drive does not exist."""
        # By default on machines without D:\ or with default non-existent path
        with patch.dict(os.environ, {}, clear=False):
            if "MEDIA_STORAGE_DIR" in os.environ:
                del os.environ["MEDIA_STORAGE_DIR"]

            # If D:\Luna-Media is not writable, must return FALLBACK_PATH
            if not storage_manager.is_writable(storage_manager.DEFAULT_D_PATH):
                root = storage_manager.get_storage_root()
                self.assertEqual(root, os.path.abspath(storage_manager.FALLBACK_PATH))
                self.assertTrue(os.path.isdir(root))

    def test_get_storage_root_custom_env_writable(self):
        """Verify that a writable path (via env MEDIA_STORAGE_DIR) is used."""
        custom_vault = os.path.join(self.test_dir, "Custom-Vault")
        with patch.dict(os.environ, {"MEDIA_STORAGE_DIR": custom_vault}):
            root = storage_manager.get_storage_root()
            self.assertEqual(root, os.path.abspath(custom_vault))
            self.assertTrue(os.path.isdir(root))

    def test_get_storage_root_writable_default_d_path(self):
        """Verify that when DEFAULT_D_PATH is writable, it returns it."""
        mock_d = os.path.join(self.test_dir, "Mock-D-Drive")
        with patch.object(storage_manager, "DEFAULT_D_PATH", mock_d):
            with patch.dict(os.environ, {}, clear=False):
                if "MEDIA_STORAGE_DIR" in os.environ:
                    del os.environ["MEDIA_STORAGE_DIR"]
                root = storage_manager.get_storage_root()
                self.assertEqual(root, os.path.abspath(mock_d))
                self.assertTrue(os.path.isdir(root))

    def test_get_category_folder_creates_and_returns_path(self):
        """Verify get_category_folder for all actions creates and returns directory."""
        custom_vault = os.path.join(self.test_dir, "Vault-Categories")
        with patch.dict(os.environ, {"MEDIA_STORAGE_DIR": custom_vault}):
            for action, folder_name in storage_manager.CATEGORY_MAP.items():
                cat_dir = storage_manager.get_category_folder(action)
                expected_dir = os.path.join(os.path.abspath(custom_vault), folder_name)
                self.assertEqual(cat_dir, expected_dir)
                self.assertTrue(os.path.isdir(cat_dir))

    def test_get_category_folder_unmapped_action(self):
        """Verify get_category_folder handles unmapped action cleanly."""
        custom_vault = os.path.join(self.test_dir, "Vault-Unmapped")
        with patch.dict(os.environ, {"MEDIA_STORAGE_DIR": custom_vault}):
            cat_dir = storage_manager.get_category_folder("custom_action")
            expected_dir = os.path.join(os.path.abspath(custom_vault), "custom_action")
            self.assertEqual(cat_dir, expected_dir)
            self.assertTrue(os.path.isdir(cat_dir))


class TestMigrateStorageCollisions(unittest.TestCase):
    """Two storage folders can each hold a "Workspace 01"; moving one must keep both."""

    WS = os.path.join("01-AI-Clips", "Workspace 01")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = os.path.join(tmp.name, "old")
        self.new = os.path.join(tmp.name, "new")
        for patcher in (
            patch.object(storage_manager, "FALLBACK_PATH", os.path.join(tmp.name, "output")),
            patch.dict(os.environ, {"MEDIA_STORAGE_DIR": self.new}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        storage_manager.invalidate_storage_root_cache()
        self.addCleanup(storage_manager.invalidate_storage_root_cache)

    def _write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _read(self, *parts):
        with open(os.path.join(*parts), "rb") as f:
            return f.read()

    def _workspace(self, root, project_id, clip, rel=WS, name=None):
        folder = os.path.join(root, rel)
        url = "/media-vault/" + rel.replace(os.sep, "/").replace(" ", "%20")
        clip_path = self._write(os.path.join(folder, "short_00.mp4"), clip)
        cover = self._write(os.path.join(folder, "covers", "c.jpg"), b"cover " + clip)
        vault_service.save_project_metadata(folder, {
            "project_id": project_id,
            "workspace_name": name or os.path.basename(rel),
            "folder_path": folder,
            "files": [{
                "id": f"clip_{project_id}",
                "filename": "short_00.mp4",
                "file_path": clip_path,
                "url": f"{url}/short_00.mp4",
                "thumbnail": f"{url}/covers/c.jpg",
                "thumbnail_path": cover,
            }],
        })
        return folder

    def _projects(self):
        return {p["project_id"]: p for p in vault_service.list_vault_projects()}

    def test_workspaces_with_the_same_name_are_kept_apart(self):
        for clip in (b"video-two", b"video-two, longer"):
            with self.subTest(clip=clip):
                shutil.rmtree(self.new, ignore_errors=True)
                self._workspace(self.new, "proj_b", b"video-one")
                self._workspace(self.old, "proj_a", clip)

                result = storage_manager.migrate_storage(self.old, self.new)

                self.assertEqual((result["status"], result["failed_count"]), ("success", 0))
                self.assertEqual(result["renamed"], [{"from": self.WS, "to": f"{self.WS} (2)"}])
                self.assertEqual(self._read(self.new, self.WS, "short_00.mp4"), b"video-one")
                self.assertFalse(os.path.exists(os.path.join(self.old, self.WS)))

                projects = self._projects()
                self.assertEqual(projects["proj_b"]["workspace_name"], "Workspace 01")
                moved, folder = projects["proj_a"], os.path.join(self.new, f"{self.WS} (2)")
                self.assertEqual(moved["workspace_name"], "Workspace 01 (2)")
                self.assertEqual(moved["folder_path"], folder)
                record = moved["files"][0]
                self.assertEqual(record["file_path"], os.path.join(folder, "short_00.mp4"))
                self.assertEqual(self._read(record["file_path"]), clip)
                self.assertEqual(self._read(record["thumbnail_path"]), b"cover " + clip)
                url = "/media-vault/01-AI-Clips/Workspace%2001%20%282%29"
                self.assertEqual(record["url"], f"{url}/short_00.mp4")
                self.assertEqual(record["thumbnail"], f"{url}/covers/c.jpg")

    def test_deleting_the_renamed_workspace_leaves_the_other_one(self):
        self._workspace(self.new, "proj_b", b"video-one")
        self._workspace(self.old, "proj_a", b"video-two")
        storage_manager.migrate_storage(self.old, self.new)
        self.assertEqual(vault_service.delete_vault_project("proj_a"), "deleted")
        self.assertEqual(self._read(self.new, self.WS, "short_00.mp4"), b"video-one")
        self.assertEqual(list(self._projects()), ["proj_b"])

    def test_a_number_used_in_either_folder_is_skipped(self):
        self._workspace(self.new, "proj_b", b"video-one")
        self._workspace(self.new, "proj_c", b"video-c", rel=f"{self.WS} (2)")
        self._workspace(self.old, "proj_a", b"video-two")
        self._workspace(self.old, "proj_d", b"video-d", rel=f"{self.WS} (3)")
        storage_manager.migrate_storage(self.old, self.new)
        names = {pid: p["workspace_name"] for pid, p in self._projects().items()}
        self.assertEqual(names, {
            "proj_b": "Workspace 01",
            "proj_c": "Workspace 01 (2)",
            "proj_d": "Workspace 01 (3)",
            "proj_a": "Workspace 01 (4)",
        })

    def test_a_free_custom_name_is_kept(self):
        self._workspace(self.new, "proj_b", b"video-one")
        self._workspace(self.old, "proj_a", b"video-two", name="Podcast")
        storage_manager.migrate_storage(self.old, self.new)
        moved = self._projects()["proj_a"]
        self.assertEqual(moved["workspace_name"], "Podcast")
        self.assertEqual(moved["folder_path"], os.path.join(self.new, f"{self.WS} (2)"))

    def test_the_shared_output_folder_cannot_collide_either(self):
        self._workspace(self.old, "proj_a", b"video-one")
        self._workspace(storage_manager.FALLBACK_PATH, "proj_f", b"video-two")
        result = storage_manager.migrate_storage(self.old, self.new)
        self.assertEqual(result["status"], "success")
        names = {pid: p["workspace_name"] for pid, p in self._projects().items()}
        self.assertEqual(names, {"proj_a": "Workspace 01", "proj_f": "Workspace 01 (2)"})

    def test_legacy_ids_do_not_make_two_workspaces_the_same(self):
        # Hashed from the relative path, so both folders produce the same one.
        self._workspace(self.new, "proj_leg_12345678", b"video-one")
        self._workspace(self.old, "proj_leg_12345678", b"video-two")
        storage_manager.migrate_storage(self.old, self.new)
        projects = self._projects()
        self.assertEqual(len(projects), 2)
        self.assertEqual({p["workspace_name"] for p in projects.values()}, {"Workspace 01", "Workspace 01 (2)"})

    def test_an_interrupted_move_is_finished_in_the_same_folder(self):
        for taken, target in ((False, self.WS), (True, f"{self.WS} (2)")):
            with self.subTest(taken=taken):
                shutil.rmtree(self.new, ignore_errors=True)
                if taken:
                    self._workspace(self.new, "proj_b", b"video-one")
                self._workspace(self.old, "proj_a", b"video-two")
                real_copy = shutil.copy2

                def fail_on_meta(src, dst, *args, **kwargs):
                    if os.path.basename(src) == "meta.json":
                        raise OSError("disk full")
                    return real_copy(src, dst, *args, **kwargs)

                with patch("shutil.copy2", fail_on_meta):
                    first = storage_manager.migrate_storage(self.old, self.new)
                self.assertEqual((first["status"], first["failed_count"]), ("partial", 1))

                self.assertEqual(storage_manager.migrate_storage(self.old, self.new)["status"], "success")
                moved = self._projects()["proj_a"]
                self.assertEqual(moved["folder_path"], os.path.join(self.new, target))
                self.assertEqual(self._read(moved["files"][0]["file_path"]), b"video-two")

    def test_an_unreadable_file_is_kept_and_does_not_stop_the_move(self):
        name = os.path.join("05-Audio-MP3", "song.mp3")
        self._write(os.path.join(self.new, name), b"song-a")
        source = self._write(os.path.join(self.old, name), b"song-a")
        self._workspace(self.old, "proj_a", b"video-one")
        with patch("filecmp.cmp", side_effect=PermissionError("locked")):
            result = storage_manager.migrate_storage(self.old, self.new)
        self.assertEqual((result["status"], result["failed_count"]), ("partial", 1))
        self.assertTrue(os.path.exists(source))
        self.assertIn("proj_a", self._projects())

    def test_only_identical_loose_files_count_as_duplicates(self):
        name = os.path.join("05-Audio-MP3", "song.mp3")
        for old_data, status in ((b"song-b", "partial"), (b"song-a", "success")):
            with self.subTest(status=status):
                self._write(os.path.join(self.new, name), b"song-a")
                source = self._write(os.path.join(self.old, name), old_data)
                result = storage_manager.migrate_storage(self.old, self.new)
                self.assertEqual(result["status"], status)
                self.assertEqual(self._read(self.new, name), b"song-a")
                self.assertEqual(os.path.exists(source), status == "partial")


if __name__ == "__main__":
    unittest.main()
