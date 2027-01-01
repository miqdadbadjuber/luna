"""Browser smoke test: the real page and server, with the job endpoints stubbed.

Run with: python -m unittest discover -s tests_browser -t . -p 'browser_*.py'
(The file name keeps it out of the plain unit test run, which has no browser.)
Needs: pip install playwright && python -m playwright install --with-deps chromium
"""
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

import luna.app as app_module

JOB = "deadbeef"
URL = "https://www.youtube.com/watch?v=abcdefghijk"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BrowserSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, {"MEDIA_STORAGE_DIR": cls.tmp.name})
        cls.base = patch.object(app_module, "BASE_DIR", cls.tmp.name)
        cls.env.start()
        cls.base.start()
        port = _free_port()
        cls.origin = f"http://127.0.0.1:{port}"
        cls.server = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.time() + 20
        while not cls.server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.1)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.should_exit = True
        cls.thread.join(10)
        cls.base.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.page = self.browser.new_page()
        self.page.add_init_script("try { if (location.protocol.startsWith('http')) localStorage.setItem('luna_whats_new_v310', '1'); } catch (_) {}")
        # The page head loads Tailwind and lucide from CDNs, which are sometimes slow.
        self.page.set_default_navigation_timeout(90000)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.addCleanup(self.page.close)

    def _stub_settings(self, *, has_gemini=True, has_groq=True, has_openai=False, studio_bg="obsidian"):
        payload = {
            "llm_provider": "",
            "transcribe_provider": "groq",
            "clip_language": "id",
            "studio_background": studio_bg,
            "nav_layout": "side",
            "ui_theme": "dark",
            "openai_api_key": "",
            "openai_api_key_set": has_openai,
            "has_openai_api_key": has_openai,
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "gemini_api_key": "••••1234" if has_gemini else "",
            "has_gemini_api_key": has_gemini,
            "gemini_model": "gemini-3.8-flash",
            "groq_api_key": "••••5678" if has_groq else "",
            "has_groq_api_key": has_groq,
            "groq_model": "whisper-large-v3-turbo",
            "storage_dir": self.tmp.name,
            "status": {
                "ffmpeg": True, "ytdlp": "2026", "js_runtime": False,
                "opencv": True, "storage": True, "cookies": {"exists": False},
            },
        }

        def handle(route):
            if route.request.method == "GET":
                route.fulfill(json=payload)
            else:
                route.continue_()

        self.page.route("**/api/settings", handle)

    def _stub_job(self, final_status):
        """Stub the job API: the job runs for one poll, then ends with final_status."""
        polls = {"n": 0}

        def status(route):
            polls["n"] += 1
            body = {"id": JOB, "action": "type_yt_video", "status": "processing", "stage": "downloading",
                    "progress": 40.0, "logs": [], "results": [], "retryable": False}
            if polls["n"] > 1:
                body.update(final_status)
            route.fulfill(json=body)

        self._stub_settings(has_gemini=True, has_groq=True)
        self.page.route("**/api/info", lambda r: r.fulfill(json={
            "title": "Smoke test video", "thumbnail": "", "duration": 60, "platform": "youtube"}))
        self.page.route("**/api/check-transcript*", lambda r: r.fulfill(json={"has_transcript": True}))
        self.page.route("**/api/process", lambda r: r.fulfill(json={"job_id": JOB, "status": "queued"}))
        self.page.route(f"**/api/status/{JOB}", status)

    def _open(self):
        # "load" waits on CDN fonts and the WebGL background; the app is usable once its script ran.
        self.page.goto(self.origin + "/", wait_until="domcontentloaded")
        self.page.wait_for_function("typeof triggerAction === 'function' && typeof saveSettings === 'function'")

    def _pick_ai_clips(self):
        self.page.click("#heroModeTabClipper")
        expect(self.page.locator("#drawer-ai-clip")).to_be_visible()

    def _open_settings(self, category=None, wait_for_get=False):
        if wait_for_get:
            with self.page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "GET"):
                self.page.click("#sbNavSettings")
        else:
            self.page.click("#sbNavSettings")
        expect(self.page.locator("#section-settings")).to_be_visible(timeout=5000)
        if category:
            self.page.click(f"#section-settings [data-settings-nav='{category}']")

    def _close_settings(self):
        self.page.click("#btnCloseSettingsModal")

    def _start_job(self):
        self._open()
        self.page.fill("#mainUrlInput", URL)
        # The page looks the URL up first; clicking before that lands does nothing.
        self.page.get_by_text("Smoke test video").first.wait_for()
        self.page.click("#mainActionBtn")
        self.page.click("#workspaceConfirmModal button:has-text('Start')")
        proceed = self.page.locator("#confirmModalProceedBtn")
        try:
            proceed.wait_for(state="visible", timeout=1500)
            proceed.click()
        except Exception:
            pass  # only some actions ask for confirmation

    def test_settings_save_writes_env(self):
        self._open()
        # Opening the modal reloads settings into the form, so change it after that lands.
        self._open_settings(wait_for_get=True)
        expect(self.page.locator("#transcribeTrigger")).to_be_visible(timeout=5000)
        self.page.click("#transcribeTrigger")
        self.page.click("#transcribeMenu [data-value='gemini']")
        self.page.click("#btnToastSaveSettings")
        expect(self.page.locator("#toastMessage")).to_contain_text("Settings saved")
        with open(os.path.join(self.tmp.name, ".env"), encoding="utf-8") as f:
            self.assertIn("LOCAL_TRANSCRIBE_PROVIDER=gemini", f.read())
        self.assertEqual(self.errors, [])

    def test_a_partial_storage_move_warns_until_dismissed(self):
        self._open()
        self._open_settings("storage", wait_for_get=True)
        self.page.route("**/api/settings/browse-folder", lambda r: r.fulfill(json={"path": "/new"}))
        self.page.route("**/api/settings", lambda r: r.fulfill(json={
            "status": "saved", "storage_dir": "/new",
            "migrated": {"migrated_files": 3, "status": "partial", "failed_count": 2,
                         "failed": ["/old/a.mp4: locked", "/old/b.mp4: locked"]}}))
        self.page.click("#btnBrowseFolder")
        warning = self.page.locator(".luna-toast-card[data-type='warning']")
        expect(warning).to_contain_text("2 files are still in the old folder")
        expect(warning).to_contain_text("/old/a.mp4")
        self.page.wait_for_timeout(5000)  # longer than any timed toast
        expect(warning).to_be_visible()
        warning.locator(".luna-toast-close").click()
        expect(warning).to_have_count(0)
        self.assertEqual(self.errors, [])

    def test_a_completed_job_shows_its_result(self):
        self._stub_job({"status": "completed", "stage": "done", "progress": 100.0, "workspace_name": "Workspace 01",
                        "results": [{"type": "video", "title": "clip.mp4", "filename": "clip.mp4",
                                     "url": f"/output/{JOB}/clip.mp4",
                                     "download_url": f"/api/download-file/{JOB}/clip.mp4"}]})
        self._start_job()
        expect(self.page.locator("#progressCompletionBanner")).to_be_visible(timeout=15000)
        self.assertEqual(self.errors, [])

    def test_a_failed_job_says_so(self):
        self._stub_job({"status": "failed", "error": "The video could not be found."})
        self._start_job()
        expect(self.page.locator("#noticeModalHeading")).to_have_text("Processing failed", timeout=15000)
        expect(self.page.locator("#noticeModalDesc")).to_contain_text("could not be found")
        expect(self.page.locator("#progressCompletionBanner")).to_be_hidden()
        self.assertEqual(self.errors, [])

    def test_qa1_preflight_blocks_missing_api_keys_and_links_to_settings(self):
        self._stub_settings(has_gemini=False, has_groq=False)
        self._open()
        self._pick_ai_clips()
        self.page.fill("#mainUrlInput", URL)
        self.page.click("#mainActionBtn")
        link = self.page.locator(".luna-toast-link")
        expect(link).to_be_visible(timeout=5000)
        expect(self.page.locator("#toastMessage")).to_contain_text("Gemini")
        expect(self.page.locator("#toastMessage")).to_contain_text("Groq")
        expect(self.page.locator("#workspaceConfirmModal")).to_be_hidden()
        link.click()
        expect(self.page.locator("#section-settings")).to_be_visible(timeout=5000)
        self.assertEqual(self.errors, [])

    def test_qa2_unsaved_settings_leave_guard_and_api_key_autosave(self):
        self._stub_settings(has_gemini=False, has_groq=False)
        self.page.route("**/api/settings/test-key", lambda r: r.fulfill(json={"valid": True, "message": "OK"}))
        self._open()
        self._open_settings()
        self.page.fill("#inputGemini", "AIzaSyTestAutoSave1234")
        # Attempting to leave Settings while dirty must stay on Settings and warn
        self._close_settings()
        expect(self.page.locator("#section-settings")).to_be_visible()
        expect(self.page.locator("#toastMessage")).to_contain_text("Save or cancel")
        # Valid Test Connection auto-saves key and unlocks navigation
        self.page.locator("button:has-text('Test Connection')").first.click()
        expect(self.page.locator("#inputGemini")).to_be_disabled(timeout=5000)
        self._close_settings()
        expect(self.page.locator("#section-settings")).to_be_hidden(timeout=5000)
        self.assertEqual(self.errors, [])

    def test_qa3_check_for_updates_modal_states_and_spinner_cleanup(self):
        state = {"available": True}

        def handle_check(route):
            if state["available"]:
                route.fulfill(json={
                    "update_available": True, "current_short_sha": "1111111",
                    "latest_short_sha": "2222222", "latest_message": "QA update test", "busy_jobs": False,
                })
            else:
                route.fulfill(json={
                    "update_available": False, "current_short_sha": "2222222",
                    "latest_short_sha": "2222222", "latest_message": "Up to date", "busy_jobs": False,
                })

        self.page.route("**/api/system/check-update", handle_check)
        self._open()
        self._open_settings(category="updates")
        expect(self.page.locator("#btnCheckUpdates")).to_be_visible(timeout=5000)
        # Update Available state
        self.page.click("#btnCheckUpdates")
        expect(self.page.locator("#updateModalHeading")).to_have_text("Update Available", timeout=5000)
        expect(self.page.locator("#updateModalActionBtn")).to_be_visible()
        self.page.click("#updateModalLaterBtn")
        expect(self.page.locator("#checkUpdatesSpinner")).to_be_hidden()
        expect(self.page.locator("#checkUpdatesIcon")).to_be_visible()
        # Up to date state
        state["available"] = False
        self.page.click("#btnCheckUpdates")
        expect(self.page.locator("#updateModalHeading")).to_have_text("You're up to date", timeout=5000)
        self.page.click("#updateModalOkBtn")
        expect(self.page.locator("#checkUpdatesSpinner")).to_be_hidden()
        self.assertEqual(self.errors, [])

    def test_qa3b_startup_update_toast_persists_until_dismissed(self):
        self.page.route("**/api/system/check-update*", lambda route: route.fulfill(json={
            "update_available": True,
            "latest_version": "v9.9.9",
            "current_version": "v3.3.5",
            "release_title": "v9.9.9: Persistent Update Toast",
            "busy_jobs": False,
        }))
        self._open()
        dismiss_btn = self.page.locator("#btnToastUpdateDismiss")
        update_btn = self.page.locator("#btnToastUpdateNow")
        expect(dismiss_btn).to_be_visible(timeout=5000)
        expect(update_btn).to_be_visible(timeout=5000)
        toast_card = self.page.locator("#toastNotification .luna-toast-card:has(#btnToastUpdateDismiss)")
        expect(toast_card.locator(".luna-toast-close")).to_have_count(0)

        # Transient toasts must not evict the persistent update toast, and it must stay past 5s.
        self.page.evaluate(
            "() => { for (let i = 0; i < 4; i++) lunaToast.add({ type: 'info', description: 'Transient ' + i, timeout: 250 }); }"
        )
        self.page.wait_for_timeout(5500)
        expect(dismiss_btn).to_be_visible()
        expect(update_btn).to_be_visible()

        # Opening Update now closes the toast temporarily without writing permanent dismissal.
        update_btn.click()
        expect(dismiss_btn).to_have_count(0)
        expect(self.page.locator("#updateModalHeading")).to_have_text("Update v9.9.9 Available", timeout=5000)
        self.page.click("#updateModalLaterBtn")
        expect(self.page.locator("#updateModal")).to_be_hidden(timeout=5000)

        # Reloading before clicking Dismiss brings the update toast back.
        self.page.reload(wait_until="domcontentloaded")
        expect(dismiss_btn).to_be_visible(timeout=5000)

        # Clicking Dismiss stores the version in localStorage and suppresses it across reloads.
        dismiss_btn.click()
        expect(dismiss_btn).to_have_count(0)
        stored = self.page.evaluate("() => localStorage.getItem('luna_dismissed_update_version')")
        self.assertEqual(stored, "v9.9.9")

        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_timeout(2000)
        expect(dismiss_btn).to_have_count(0)
        self.assertEqual(self.errors, [])

    def test_qa4_studio_background_preset_autosaves_without_leave_guard(self):
        self._open()
        self._open_settings(category="background")
        card = self.page.locator("#studioBackgroundGrid [data-bg-option='crimson-horizon']")
        expect(card).to_be_visible(timeout=5000)
        with self.page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"):
            card.click()
        expect(self.page.locator("#studioBackgroundContainer")).to_have_attribute("data-bg-id", "crimson-horizon")
        # Auto-saved preset must not block leaving Settings
        self._close_settings()
        expect(self.page.locator("#section-settings")).to_be_hidden(timeout=5000)
        # Preset must persist across a full page reload from backend settings
        self.page.reload(wait_until="domcontentloaded")
        self.page.wait_for_function("typeof triggerAction === 'function' && typeof saveSettings === 'function'")
        expect(self.page.locator("#studioBackgroundContainer")).to_have_attribute(
            "data-bg-id", "crimson-horizon", timeout=5000
        )
        self.assertEqual(self.errors, [])

    def test_qa5_url_validation_and_shorts_and_16_9_lock_rules(self):
        self._open()
        # Unsupported domain rejected upfront before Workspace modal
        self.page.fill("#mainUrlInput", "https://example.com/not-supported")
        self.page.click("#mainActionBtn")
        expect(self.page.locator("#noticeModalHeading")).to_have_text("Invalid URL", timeout=5000)
        self.page.click("#noticeModal button:has-text('OK')")
        self._pick_ai_clips()
        # 16:9 Wide locks Face Track pill
        self.page.click("#aspectRatioDropdownBtn")
        self.page.click("#aspectRatioMenu [data-ratio='16:9']")
        expect(self.page.locator("#faceDetectDropdownBtn")).to_be_disabled()
        # YouTube Shorts URL switches back to Studio Downloader and disables Shorts-locked items
        self.page.fill("#mainUrlInput", "https://www.youtube.com/shorts/abcdefghijk")
        expect(self.page.locator("#heroModeTabStudio")).to_have_attribute("aria-selected", "true", timeout=5000)
        self.assertEqual(self.errors, [])

    def test_qa6_workspace_projects_tab_and_trimmer_segment_alignment(self):
        self._stub_settings()
        self.page.route("**/api/vault/projects", lambda r: r.fulfill(json={
            "projects": [{
                "project_id": "proj_qa6",
                "workspace_name": "Workspace QA 01",
                "source_title": "Smoke QA Source Video",
                "platform": "youtube",
                "category": "ai-clips",
                "mode": "clips",
                "file_count": 2,
                "total_size_mb": 12.4,
                "created_at": 1700000000,
                "items": [],
            }],
            "stats": {"total_files": 2, "total_size_mb": 12.4, "storage_path": self.tmp.name},
            "next_workspace_index": 2,
        }))
        self._open()
        # Workspace tab renders mocked project without page errors
        self.page.click("#sbNavVault")
        expect(self.page.locator("#section-vault")).to_be_visible(timeout=5000)
        expect(self.page.locator("#vault-proj-card-proj_qa6")).to_be_visible(timeout=5000)
        expect(self.page.locator("#vault-proj-card-proj_qa6")).to_contain_text("Workspace QA 01")
        # Return to Studio, switch to Video Trimmer, add extra segment, and verify alignment after ratio change
        self.page.click("#sbNavCreate")
        expect(self.page.locator("#section-vault")).to_be_hidden(timeout=5000)
        self.page.click("#subFeatureDropdownBtn")
        self.page.click("#subFeatureMenu .sub-menu-item[data-sub='type_yt_clip']")
        expect(self.page.locator("#drawer-trimmer")).to_be_visible(timeout=5000)
        self.page.click("#btnAddTrimSegment")
        extra_start = self.page.locator("#trimExtraSegmentsWrapper .trim-extra-row .pill-control").first
        expect(extra_start).to_be_visible(timeout=5000)
        self.page.click("#trimRatioDropdownBtn")
        self.page.click("#trimRatioMenu [data-tratio='9:16']")
        self.page.wait_for_function(
            """() => {
                const a = document.getElementById('trimStartPill_0')?.getBoundingClientRect();
                const b = document.querySelector('#trimExtraSegmentsWrapper .trim-extra-row .pill-control')?.getBoundingClientRect();
                return Boolean(a && b && Math.abs(a.left - b.left) <= 2);
            }""",
            timeout=5000,
        )
        self.assertEqual(self.errors, [])

    def test_qa7_instagram_expired_link_shows_unavailable_without_hanging(self):
        self._stub_settings()
        self.page.route("**/api/info", lambda r: r.fulfill(json={
            "title": "Media Item",
            "duration": 0,
            "thumbnail": "",
            "platform": "instagram",
            "warning": "This link cannot be read anymore. Instagram and TikTok links expire, so copy a fresh link from the app and try again.",
        }))
        self._open()
        self.page.fill("#mainUrlInput", "https://www.instagram.com/reel/DfV5ZbDId02/")
        expect(self.page.locator("#videoInfoCard")).to_be_visible(timeout=5000)
        expect(self.page.locator("#previewPlatformTag")).to_have_text("Unavailable", timeout=5000)
        expect(self.page.locator("#previewTitle")).to_have_text("Link unavailable", timeout=5000)
        self.assertEqual(self.errors, [])

    def test_qa8_ai_clipper_hides_platform_dropdown_and_reels_has_video_and_mp3(self):
        self._stub_settings()
        self.page.route("**/api/info", lambda r: r.fulfill(json={
            "title": "Instagram Reel Smoke",
            "duration": 18,
            "thumbnail": "",
            "platform": "instagram",
        }))
        self._open()
        studio_height = self.page.locator("#heroInputCapsule").bounding_box()["height"]
        # AI Clipper hides platform dropdown wrapper cleanly while keeping the exact capsule height
        self._pick_ai_clips()
        expect(self.page.locator("#platformSelectorWrap")).to_be_hidden(timeout=5000)
        expect(self.page.locator("#platformMenu")).to_have_attribute("data-open", "false")
        clipper_height = self.page.locator("#heroInputCapsule").bounding_box()["height"]
        self.assertLessEqual(abs(studio_height - clipper_height), 1.0)

        # Switching to Reels in Studio (or pasting an Instagram link) opens Video MP4 + Audio MP3 options
        self.page.fill("#mainUrlInput", "https://www.instagram.com/reel/DfV5ZbDId02/")
        expect(self.page.locator("#heroModeTabStudio")).to_have_attribute("aria-selected", "true", timeout=5000)
        expect(self.page.locator("#platformSelectorWrap")).to_be_visible(timeout=5000)
        expect(self.page.locator("#currentPlatformLabel")).to_have_text("Reels", timeout=5000)
        expect(self.page.locator("#subChevron")).to_be_visible(timeout=5000)
        expect(self.page.locator("#currentSubFeatureLabel")).to_have_text("Video MP4", timeout=5000)

        self.page.click("#subFeatureDropdownBtn")
        expect(self.page.locator("#subFeatureMenu .sub-menu-item[data-sub='type_ig_reels']")).to_be_visible(timeout=5000)
        expect(self.page.locator("#subFeatureMenu .sub-menu-item[data-sub='type_ig_mp3']")).to_be_visible(timeout=5000)
        self.page.click("#subFeatureMenu .sub-menu-item[data-sub='type_ig_mp3']")
        expect(self.page.locator("#currentSubFeatureLabel")).to_have_text("Audio MP3", timeout=5000)

        # Fresh load directly at /#clipper shows AI Clipper immediately without flashing Download text
        self.page.add_init_script(
            """
            window.__clipperBtnHistory = [];
            new MutationObserver(() => {
              const btn = document.getElementById('mainBtnText');
              if (btn && !window.__clipperBtnObs) {
                if (document.documentElement.getAttribute('data-init-clipper-ready') === '1') {
                  window.__clipperBtnHistory.push(btn.textContent.trim());
                }
                window.__clipperBtnObs = new MutationObserver(() => {
                  if (document.documentElement.getAttribute('data-init-clipper-ready') === '1' || window.currentMainTab === 'clipper') {
                    window.__clipperBtnHistory.push(btn.textContent.trim());
                  }
                });
                window.__clipperBtnObs.observe(btn, { childList: true, characterData: true, subtree: true });
              }
            }).observe(document, { childList: true, subtree: true });
            """
        )
        self.page.goto("about:blank")
        self.page.goto(self.origin + "/#clipper", wait_until="domcontentloaded")
        self.page.wait_for_function("typeof triggerAction === 'function'")
        self.page.wait_for_timeout(150)
        btn_history = self.page.evaluate("window.__clipperBtnHistory")
        self.assertIsInstance(btn_history, list)
        self.assertNotIn("Download", btn_history)
        expect(self.page.locator("#heroModeTabClipper")).to_have_attribute("aria-selected", "true", timeout=5000)
        expect(self.page.locator("#platformSelectorWrap")).to_be_hidden(timeout=5000)
        expect(self.page.locator("#drawer-ai-clip")).to_be_visible(timeout=5000)
        expect(self.page.locator("#mainBtnText")).to_have_text("Generate", timeout=5000)
        expect(self.page.locator("#currentQualityLabel")).to_have_text("1080p FHD", timeout=5000)
        self.assertEqual(self.errors, [])

    def test_qa9_whats_new_modal_shows_once_and_opens_settings(self):
        page = self.browser.new_page()
        page.set_default_navigation_timeout(90000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(page.close)
        page.goto(self.origin + "/", wait_until="domcontentloaded")
        page.wait_for_function("typeof openWhatsNewModal === 'function'")
        expect(page.locator("#whatsNewModal")).to_be_visible(timeout=5000)
        expect(page.locator("#whatsNewModalHeading")).to_have_text("New Feature: Free & Fast Mode")
        page.click("#whatsNewOpenSettingsBtn")
        expect(page.locator("#whatsNewModal")).to_be_hidden(timeout=5000)
        expect(page.locator("#section-settings")).to_be_visible(timeout=5000)
        expect(page.locator("#settingsFreeFastBtn")).to_be_visible(timeout=5000)
        # Reload must never show the one-time announcement again
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("typeof openWhatsNewModal === 'function'")
        page.wait_for_timeout(900)
        expect(page.locator("#whatsNewModal")).to_be_hidden()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
