"""Pinterest and Threads downloads: URL parsing and media extraction, all offline."""

import json
import os
import socket
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import luna.app as app_module
from luna import social_media, storage_manager
from luna.app import (
    ProcessRequest,
    detect_platform,
    external_url_problem,
    get_action_workspace_bucket,
    get_project_workspace_bucket,
)
from luna.social_media import (
    ThreadsError,
    download_threads_post,
    extract_threads_media,
    is_allowed_media_url,
    is_pinterest_short_url,
    parse_threads_url,
    threads_page_url,
)

CDN = "https://scontent-sin6-2.cdninstagram.com"
VCDN = "https://instagram.fcgk15-1.fna.fbcdn.net"


def _img(name, w, h):
    return {"url": f"{CDN}/v/t51/{name}_{w}x{h}.jpg?stp=1", "width": w, "height": h}


def _vid(name, w, h, kind=101):
    return {"type": kind, "url": f"{VCDN}/o1/v/t2/{name}_{w}.mp4?efg=1", "width": w, "height": h}


# A carousel post (one image, one video), plus a reply on the same page that must be ignored.
CAROUSEL_POST = {
    "code": "DgCarousel1",
    "media_type": 8,
    "user": {"username": "studio.abadi"},
    "caption": {"text": "Moodboard undangan\nline two"},
    "image_versions2": {"candidates": [_img("cover", 1080, 1350)]},
    "video_versions": None,
    "carousel_media": [
        {
            "code": "DgChildImg",
            "media_type": 1,
            "image_versions2": {"candidates": [_img("photo", 640, 800), _img("photo", 1440, 1800), _img("photo", 320, 400)]},
            "video_versions": None,
        },
        {
            "code": "DgChildVid",
            "media_type": 2,
            "image_versions2": {"candidates": [_img("poster", 720, 1280)]},
            "video_versions": [_vid("clip", 480, 854, 102), _vid("clip", 1080, 1920, 101), _vid("clip", 720, 1280, 103)],
        },
    ],
}
REPLY_POST = {
    "code": "DgReplyXYZ",
    "media_type": 1,
    "user": {"username": "someone"},
    "image_versions2": {"candidates": [_img("reply", 1080, 1080)]},
    "video_versions": None,
    "carousel_media": None,
}
# Threads lists a post more than once; a slimmer copy without media must not win.
CAROUSEL_STUB = {"code": "DgCarousel1", "image_versions2": {"candidates": []}, "video_versions": None}

VIDEO_POST = {
    "code": "DgVideoOnly",
    "media_type": 2,
    "user": {"username": "mosseri"},
    "caption": None,
    "image_versions2": {"candidates": [_img("thumb", 640, 1136)]},
    "video_versions": [_vid("v", 720, 1280, 101), _vid("v", 720, 1280, 102)],
    "carousel_media": None,
}

TEXT_POST = {"code": "DgTextOnly", "media_type": 19, "image_versions2": {"candidates": []}, "video_versions": None}


def _page(*blocks):
    scripts = "".join(
        f'<script type="application/json" data-sjs>{json.dumps(b)}</script>' for b in blocks
    )
    return (
        "<!DOCTYPE html><html><head><title>Threads</title>"
        '<script type="application/json">not json at all</script>'
        f"</head><body>{scripts}</body></html>"
    )


def _wrap(post):
    # Roughly how Threads nests a post inside its relay payload.
    return {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"result": {"data": {"data": {"edges": [{"node": {"thread_items": [{"post": post}]}}]}}}}}]]]}


CAROUSEL_PAGE = _page(_wrap(CAROUSEL_STUB), _wrap(CAROUSEL_POST), _wrap(REPLY_POST))
VIDEO_PAGE = _page(_wrap(VIDEO_POST))
TEXT_PAGE = _page(_wrap(TEXT_POST))


class FakeResponse:
    def __init__(self, status_code=200, text="", body=b"", headers=None):
        self.status_code = status_code
        self.text = text
        self._body = body
        self.headers = headers or {}

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self._body), 4):
            yield self._body[i:i + 4]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestUrlParsing(unittest.TestCase):
    def test_detect_platform_pinterest(self):
        for url in (
            "https://www.pinterest.com/pin/664281013778109217/",
            "https://id.pinterest.com/pin/664281013778109217/",
            "https://pinterest.co.uk/pin/123/",
            "https://www.pinterest.com.au/pin/123/",
            "https://pin.it/4aBcDeF",
        ):
            self.assertEqual(detect_platform(url), "pinterest", url)

    def test_detect_platform_threads(self):
        for url in (
            "https://www.threads.net/@mosseri/post/DgIeirwgEn-",
            "https://www.threads.com/@mosseri/post/DgIeirwgEn-?xmt=abc",
            "https://threads.com/t/DgIeirwgEn-",
        ):
            self.assertEqual(detect_platform(url), "threads", url)

    def test_lookalike_hosts_stay_unknown(self):
        for url in (
            "https://evil.example/?u=pinterest.com",
            "https://pinterest.com.evil.example/pin/1",
            "https://notthreads.net/@a/post/b",
            "https://threads.net.evil.example/@a/post/b",
            "https://xpin.it/abc",
        ):
            self.assertEqual(detect_platform(url), "unknown", url)

    def test_pinterest_short_link(self):
        self.assertTrue(is_pinterest_short_url("https://pin.it/4aBcDeF"))
        self.assertFalse(is_pinterest_short_url("https://www.pinterest.com/pin/1/"))

    def test_parse_threads_url(self):
        self.assertEqual(
            parse_threads_url("https://www.threads.net/@studio.abadi/post/DgCarousel1/?igshid=x"),
            {"username": "studio.abadi", "code": "DgCarousel1"},
        )
        self.assertEqual(
            parse_threads_url("https://www.threads.com/@mosseri/post/DgIeirwgEn-/media"),
            {"username": "mosseri", "code": "DgIeirwgEn-"},
        )
        self.assertEqual(parse_threads_url("https://threads.com/t/DgIeirwgEn-"), {"username": None, "code": "DgIeirwgEn-"})
        self.assertIsNone(parse_threads_url("https://www.threads.com/@mosseri"))
        self.assertIsNone(parse_threads_url("https://www.instagram.com/p/DgIeirwgEn-/"))

    def test_threads_page_url_is_canonical_threads_com(self):
        self.assertEqual(
            threads_page_url("https://threads.net/@mosseri/post/DgIeirwgEn-?x=1"),
            "https://www.threads.com/@mosseri/post/DgIeirwgEn-",
        )
        with self.assertRaises(ThreadsError):
            threads_page_url("https://www.threads.com/@mosseri")

    def test_media_host_allowlist(self):
        self.assertTrue(is_allowed_media_url(f"{CDN}/v/a.jpg"))
        self.assertTrue(is_allowed_media_url(f"{VCDN}/o1/a.mp4"))
        self.assertFalse(is_allowed_media_url("http://scontent.cdninstagram.com/a.jpg"))
        self.assertFalse(is_allowed_media_url("https://evil.example/fbcdn.net/a.jpg"))
        self.assertFalse(is_allowed_media_url("https://127.0.0.1/a.jpg"))

    def test_external_url_problem_accepts_new_sites(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("157.240.1.1", 443))]
        with patch("luna.app.socket.getaddrinfo", return_value=public):
            self.assertIsNone(external_url_problem("https://www.threads.com/@a/post/b"))
            self.assertIsNone(external_url_problem("https://pin.it/abc"))
            self.assertIn("Pinterest", external_url_problem("https://vimeo.com/1"))


class TestThreadsExtraction(unittest.TestCase):
    def test_carousel_keeps_original_image_and_best_video(self):
        post = extract_threads_media(CAROUSEL_PAGE, "DgCarousel1")
        self.assertEqual(post["username"], "studio.abadi")
        self.assertEqual(post["caption"], "Moodboard undangan\nline two")
        self.assertEqual([i["type"] for i in post["items"]], ["image", "video"])
        image, video = post["items"]
        self.assertIn("photo_1440x1800", image["url"])
        self.assertEqual((image["width"], image["height"]), (1440, 1800))
        self.assertIn("clip_1080", video["url"])
        self.assertEqual((video["width"], video["height"]), (1080, 1920))

    def test_reply_on_the_same_page_is_ignored(self):
        post = extract_threads_media(CAROUSEL_PAGE, "DgCarousel1")
        self.assertFalse(any("reply" in i["url"] for i in post["items"]))
        reply = extract_threads_media(CAROUSEL_PAGE, "DgReplyXYZ")
        self.assertEqual(len(reply["items"]), 1)

    def test_single_video_post(self):
        post = extract_threads_media(VIDEO_PAGE, "DgVideoOnly")
        self.assertEqual(len(post["items"]), 1)
        self.assertEqual(post["items"][0]["type"], "video")
        # Equal sizes: the first listed version wins.
        self.assertTrue(post["items"][0]["url"].endswith("v_720.mp4?efg=1"))
        self.assertEqual(post["caption"], "")

    def test_text_only_post_raises(self):
        with self.assertRaises(ThreadsError) as ctx:
            extract_threads_media(TEXT_PAGE, "DgTextOnly")
        self.assertIn("no image or video", str(ctx.exception))

    def test_missing_post_raises(self):
        with self.assertRaises(ThreadsError) as ctx:
            extract_threads_media("<html>login wall</html>", "DgNothing")
        self.assertIn("could not find", str(ctx.exception))


class TestThreadsDownload(unittest.TestCase):
    def _fake_get(self, page_html, calls):
        def fake_get(url, headers=None, timeout=None, stream=False):
            calls.append(url)
            if "threads.com" in url:
                return FakeResponse(text=page_html)
            if url.split("?")[0].endswith(".mp4"):
                return FakeResponse(body=b"VIDEOBYTES!!", headers={"content-type": "video/mp4", "content-length": "12"})
            return FakeResponse(body=b"JPEGDATA", headers={"content-type": "image/jpeg", "content-length": "8"})
        return fake_get

    def test_download_carousel_writes_every_item(self):
        calls, events = [], []
        with tempfile.TemporaryDirectory() as out:
            post = download_threads_post(
                "https://www.threads.net/@studio.abadi/post/DgCarousel1",
                out,
                progress_hook=events.append,
                http_get=self._fake_get(CAROUSEL_PAGE, calls),
            )
            names = sorted(os.listdir(out))
            self.assertEqual(names, ["studio.abadi_DgCarousel1_01.jpg", "studio.abadi_DgCarousel1_02.mp4"])
            with open(os.path.join(out, names[1]), "rb") as fh:
                self.assertEqual(fh.read(), b"VIDEOBYTES!!")
            self.assertEqual(post["items"][0]["filename"], names[0])
        self.assertEqual(calls[0], "https://www.threads.com/@studio.abadi/post/DgCarousel1")
        self.assertEqual(events[-1], {"status": "finished"})
        pcts = [float(e["_percent_str"].rstrip("%")) for e in events if e.get("status") == "downloading"]
        self.assertEqual(pcts, sorted(pcts))
        self.assertAlmostEqual(pcts[-1], 100.0)

    def test_single_item_has_no_index_suffix(self):
        with tempfile.TemporaryDirectory() as out:
            download_threads_post(
                "https://www.threads.com/@mosseri/post/DgVideoOnly",
                out,
                http_get=self._fake_get(VIDEO_PAGE, []),
            )
            self.assertEqual(os.listdir(out), ["mosseri_DgVideoOnly.mp4"])

    def test_refuses_media_from_unexpected_host(self):
        bad = json.loads(json.dumps(VIDEO_POST))
        bad["video_versions"] = [{"url": "https://169.254.169.254/latest/meta-data", "width": 1, "height": 1}]
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(ThreadsError):
                download_threads_post(
                    "https://www.threads.com/@mosseri/post/DgVideoOnly",
                    out,
                    http_get=self._fake_get(_page(_wrap(bad)), []),
                )
            self.assertEqual(os.listdir(out), [])

    def test_http_404_is_a_friendly_error(self):
        def fake_get(url, **kw):
            return FakeResponse(status_code=404, text="")
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(ThreadsError) as ctx:
                download_threads_post("https://www.threads.com/@a/post/Gone", out, http_get=fake_get)
        self.assertIn("not found", str(ctx.exception))
        self.assertEqual(app_module.friendly_error_message(ctx.exception), str(ctx.exception))


class TestPinterestDownload(unittest.TestCase):
    def test_short_link_is_resolved_before_yt_dlp(self):
        seen = {}

        class FakeYDL:
            def __init__(self, opts):
                seen["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download):
                seen["url"] = url
                with open(os.path.join(out, "pin.mp4"), "wb") as fh:
                    fh.write(b"pinvideo")
                return {"id": "664281013778109217", "title": "Origami", "formats": [{"format_id": "V_720P"}]}

        with tempfile.TemporaryDirectory() as out, patch.object(
            app_module, "_resolve_safe_redirect", return_value="https://www.pinterest.com/pin/664281013778109217/"
        ) as resolver, patch.object(app_module, "create_youtube_dl", side_effect=FakeYDL):
            path = app_module.download_pinterest_video("https://pin.it/4aBcDeF", out)
            self.assertTrue(path.endswith(".mp4"))
            self.assertTrue(os.path.isfile(path))
            self.assertNotEqual(os.path.basename(path), "pin.mp4")
        resolver.assert_called_once()
        self.assertEqual(seen["url"], "https://www.pinterest.com/pin/664281013778109217/")
        self.assertEqual(seen["opts"]["format"], "bv*+ba/b")
        self.assertIn("pinterest.*", seen["opts"]["allowed_extractors"])
        self.assertNotIn("generic", seen["opts"]["allowed_extractors"])

    def test_dead_short_link_that_lands_on_home_page_explains_itself(self):
        # Pinterest answers an expired/private pin.it link with a redirect to its home page.
        with tempfile.TemporaryDirectory() as out, patch.object(
            app_module, "_resolve_safe_redirect", return_value="https://www.pinterest.com"
        ), patch.object(app_module, "create_youtube_dl") as ydl:
            with self.assertRaises(RuntimeError) as ctx:
                app_module.download_pinterest_video("https://pin.it/6LZGWP7zCS", out)
            ydl.assert_not_called()
        self.assertIn("does not open a pin", str(ctx.exception))
        self.assertIn("does not open a pin", app_module.friendly_error_message(ctx.exception))

    def test_short_link_to_elsewhere_is_refused(self):
        with tempfile.TemporaryDirectory() as out, patch.object(
            app_module, "_resolve_safe_redirect", return_value="https://example.com/landing"
        ), patch.object(app_module, "create_youtube_dl") as ydl:
            with self.assertRaises(RuntimeError):
                app_module.download_pinterest_video("https://pin.it/4aBcDeF", out)
            ydl.assert_not_called()


class TestJobsAndWorkspace(unittest.TestCase):
    def test_process_request_accepts_new_actions(self):
        for action in ("type_pin_video", "type_th_media"):
            self.assertEqual(ProcessRequest(url="https://pin.it/x", action=action).action, action)

    def test_workspace_buckets_and_folders(self):
        self.assertEqual(get_action_workspace_bucket("type_pin_video"), "pin_video")
        self.assertEqual(get_action_workspace_bucket("type_th_media"), "th_media")
        self.assertEqual(get_project_workspace_bucket({"action": "type_th_media", "platform": "threads"}), "th_media")
        self.assertEqual(get_project_workspace_bucket({"platform": "pinterest"}), "pin_video")
        self.assertEqual(storage_manager.ACTION_CATEGORY_MAP["type_pin_video"], "06-Pinterest")
        self.assertEqual(storage_manager.ACTION_CATEGORY_MAP["type_th_media"], "07-Threads")

    def test_threads_job_returns_every_file(self):
        job_id = "threads_job_test"
        with tempfile.TemporaryDirectory() as out:
            def fake_download(url, output_dir, progress_hook=None):
                items = []
                for name, kind in (("a_01.jpg", "image"), ("a_02.mp4", "video")):
                    path = os.path.join(output_dir, name)
                    with open(path, "wb") as fh:
                        fh.write(b"x")
                    items.append({"type": kind, "file_path": path, "filename": name})
                return {"code": "DgCarousel1", "username": "a", "caption": "Hello", "items": items}

            app_module.jobs[job_id] = {
                "id": job_id, "status": "queued", "stage": "queued", "progress": 0.0,
                "logs": [], "cancelled": False,
            }
            save = MagicMock(return_value=None)
            try:
                with patch.object(app_module, "OUTPUT_DIR", out), patch.object(
                    app_module, "download_threads_media", side_effect=fake_download
                ), patch.object(app_module, "_save_project_to_vault", save):
                    app_module._worker_process(
                        job_id,
                        ProcessRequest(url="https://www.threads.com/@a/post/DgCarousel1", action="type_th_media"),
                    )
                job = dict(app_module.jobs[job_id])
            finally:
                app_module.jobs.pop(job_id, None)
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual([r["type"] for r in job["results"]], ["image", "video"])
        self.assertEqual(job["results"][0]["url"], f"/output/{job_id}/a_01.jpg")
        kwargs = save.call_args.kwargs
        self.assertEqual(kwargs["platform"], "threads")
        self.assertEqual(kwargs["action"], "type_th_media")
        self.assertEqual(len(kwargs["files_to_save"]), 2)

    def test_rename_updates_finished_job_result_cards(self):
        job_id = "rename_sync_test"
        app_module.jobs[job_id] = {
            "id": job_id, "status": "completed", "logs": [],
            "results": [
                {"type": "video", "filename": "old.mp4", "title": "old.mp4", "url": "/media-vault/a/old.mp4", "vault_item_id": "f_1"},
                {"type": "image", "filename": "keep.jpg", "title": "keep.jpg", "url": "/media-vault/a/keep.jpg", "vault_item_id": "f_2"},
            ],
        }
        try:
            with patch.object(app_module, "_save_job") as save:
                app_module._sync_job_results_after_rename(
                    "f_1", {"filename": "undangan rustic.mp4", "url": "/media-vault/a/undangan%20rustic.mp4", "file_path": "D:/x/undangan rustic.mp4"}
                )
            results = app_module.jobs[job_id]["results"]
        finally:
            app_module.jobs.pop(job_id, None)
        save.assert_called_once_with(job_id)
        self.assertEqual(results[0]["filename"], "undangan rustic.mp4")
        self.assertEqual(results[0]["url"], "/media-vault/a/undangan%20rustic.mp4")
        self.assertEqual(results[1]["filename"], "keep.jpg")

    def test_threads_preview_uses_post_page(self):
        page = CAROUSEL_PAGE.replace(
            "<title>Threads</title>",
            '<title>Threads</title><meta property="og:image" content="https://scontent.cdninstagram.com/og.jpg" />',
        )
        with patch.object(app_module.requests, "get", return_value=FakeResponse(text=page)):
            info = app_module._fetch_threads_preview("https://www.threads.com/@studio.abadi/post/DgCarousel1")
        self.assertEqual(info["platform"], "threads")
        self.assertEqual(info["title"], "Moodboard undangan")
        self.assertEqual(info["channel"], "@studio.abadi")
        self.assertEqual(info["media_count"], 2)
        self.assertEqual(info["media_summary"], "1 video, 1 image")
        self.assertEqual(info["thumbnail"], "https://scontent.cdninstagram.com/og.jpg")


if __name__ == "__main__":
    unittest.main()
