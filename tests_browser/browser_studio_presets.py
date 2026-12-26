"""Studio presets in a real browser: save in one project, apply in another, replace and delete.

Run with: python -m unittest discover -s tests_browser -t . -p 'browser_*.py'
"""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

import luna.app as app_module
from luna import studio_service
from tests_browser.browser_smoke import _free_port


class BrowserStudioPresetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        for name, folder, action in (
            ("clip-a", "01-AI-Clips", "type_yt_ai_clip"),
            ("clip-b", "01-AI-Clips", "type_yt_ai_clip"),
            ("full-a", "02-YouTube-Full", "type_yt_video"),
            ("full-b", "02-YouTube-Full", "type_yt_video"),
        ):
            path = os.path.join(cls.tmp.name, folder, name)
            os.makedirs(path)
            video = os.path.join(path, "video.mp4")
            with open(video, "wb") as f:
                f.write(b"0" * 1024)
            with open(os.path.join(path, "meta.json"), "w", encoding="utf-8") as f:
                json.dump([{
                    "project_id": name, "workspace_name": name, "platform": "youtube", "action": action,
                    "folder_path": path, "created_at": time.time(),
                    "files": [{"id": "c1", "title": "Clip", "filename": "video.mp4", "file_path": video}],
                }], f)
        for patcher in (
            patch.dict(os.environ, {"MEDIA_STORAGE_DIR": cls.tmp.name}),
            patch.object(app_module, "BASE_DIR", cls.tmp.name),
            patch.object(studio_service, "_probe_video_info", return_value=(10.0, 1920, 1080)),
        ):
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        port = _free_port()
        cls.origin = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        def stop_server():
            server.should_exit = True
            thread.join(10)

        cls.addClassCleanup(stop_server)
        deadline = time.time() + 20
        while not server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.1)
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.page.set_default_navigation_timeout(90000)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.addCleanup(self.page.close)

    def _open(self, project):
        self.page.goto(f"{self.origin}/studio/{project}")
        expect(self.page.locator("#projectTitle")).to_have_text(project)
        self.page.wait_for_function("WORKSPACE_CLIPS.length === 1")

    def _open_presets(self):
        self.page.click("#studioPresetBtn")
        expect(self.page.locator("#studioPresetMenu")).to_be_visible()

    def _save(self, name):
        self.page.fill("#studioPresetName", name)
        self.page.click("#btnSaveStudioPreset")

    def test_subtitle_preset_is_reused_in_another_project(self):
        page = self.page
        self._open("clip-a")
        page.click('.sub-style-card[data-style="luna-karaoke"]')
        page.click('.size-chip[data-size="large"]')
        page.click('.pos-chip[data-pos="top"]')
        self._open_presets()
        self._save("<b>Podcast</b>")
        row = page.get_by_role("button", name="Apply preset <b>Podcast</b>")
        expect(row).to_have_text("<b>Podcast</b>")

        self._open("clip-b")
        self.assertEqual(page.evaluate("state.subStyle"), "none")
        self._open_presets()
        with page.expect_response(lambda r: r.url.endswith("/clip-b/save")) as saved:
            row.click()
        self.assertEqual(saved.value.status, 200)
        expect(page.locator("#studioPresetMenu")).to_be_hidden()
        self.assertEqual(
            page.evaluate("[state.subStyle, state.subSize, state.subPos]"), ["luna-karaoke", "large", "top"]
        )
        expect(page.locator('.size-chip[data-size="large"]')).to_have_class("flat-chip size-chip is-active")

        # Same name: nothing is overwritten until the user confirms.
        page.click('.size-chip[data-size="small"]')
        self._open_presets()
        self._save("<b>podcast</b>")
        expect(page.locator("#studioPresetStatus")).to_contain_text("already exists")
        page.get_by_role("button", name="Replace").click()
        expect(page.locator("#studioPresetName")).to_have_value("")
        self.assertEqual(page.evaluate("studioPresets.map((p) => p.settings.subSize)"), ["small"])

        # Leaving the confirmation cancels it; the second click deletes.
        delete = page.locator(".studio-preset-delete")
        delete.click()
        expect(delete).to_have_text("Delete?")
        page.click("#studioPresetName")
        expect(delete).to_have_text("")
        delete.click()
        delete.click()
        expect(page.locator("#studioPresetList")).to_contain_text("No presets yet")

        page.keyboard.press("Escape")
        expect(page.locator("#studioPresetMenu")).to_be_hidden()
        page.click('.right-tab[data-tab="caption"]')
        expect(page.locator("#studioPresetBtn")).to_be_hidden()
        self.assertEqual(self.errors, [])

    def test_full_video_preset_applies_and_can_be_undone(self):
        page = self.page
        self._open("full-a")
        page.click('.fv-crop-chip[data-crop="9:16"]')
        page.click('.fv-ae-row[data-ae="normalize"]')
        page.click('.fv-right-tab[data-fv-tab="adjust"]')
        page.click('.fv-color-chip[data-color="warm"]')
        color = page.evaluate("activeClip().color")
        self._open_presets()
        self._save("Warm vertical")
        row = page.get_by_role("button", name="Apply preset Warm vertical")
        expect(row).to_be_visible()

        self._open("full-b")
        self._open_presets()
        row.click()
        self.assertEqual(page.evaluate("activeClip().color"), color)
        self.assertEqual(page.evaluate("[activeClip().cropRatio, activeClip().audioEnhance.normalize]"), ["9:16", True])
        page.click("#btnFvUndo")
        self.assertEqual(
            page.evaluate("[activeClip().color.preset, activeClip().cropRatio, activeClip().audioEnhance.normalize]"),
            ["natural", "original", False],
        )
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
