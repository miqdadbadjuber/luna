"""Pinterest and Threads link handling.

Pinterest videos go through yt-dlp (it has a Pinterest extractor); this module only
recognises the hosts and resolves pin.it short links. Threads has no yt-dlp extractor,
so the public post page is read here: Threads embeds the post as JSON inside
<script type="application/json"> blocks, with every image and video version listed.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from typing import Any, Callable, Dict, Iterable, List, Optional

# pinterest.com, pinterest.co.uk, pinterest.com.au, id.pinterest.com, pinterest.de ...
_PINTEREST_HOST_RE = re.compile(r"(?:^|\.)pinterest\.(?:[a-z]{2,4})(?:\.[a-z]{2})?$")
_PINTEREST_SHORT_HOSTS = ("pin.it",)
_THREADS_HOSTS = ("threads.net", "threads.com")

# Media URLs must come from Meta's CDNs, so a crafted page cannot point Luna anywhere else.
_THREADS_MEDIA_HOSTS = ("fbcdn.net", "cdninstagram.com")

_THREADS_POST_RE = re.compile(r"^/@(?P<user>[A-Za-z0-9._]+)/post/(?P<code>[A-Za-z0-9_-]+)")
_THREADS_SHORT_RE = re.compile(r"^/t/(?P<code>[A-Za-z0-9_-]+)")

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

_CONTENT_TYPE_EXT = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "image/gif": "gif",
}


class ThreadsError(RuntimeError):
    """A Threads link that cannot be read; the message is safe to show the user."""


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url).strip()).hostname or "").lower()
    except ValueError:
        return ""


def _host_matches(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def platform_for_host(host: str) -> Optional[str]:
    """'pinterest', 'threads' or None for a lower-case host name."""
    host = (host or "").lower().rstrip(".")
    if not host:
        return None
    if _host_matches(host, _PINTEREST_SHORT_HOSTS) or _PINTEREST_HOST_RE.search(host):
        return "pinterest"
    if _host_matches(host, _THREADS_HOSTS):
        return "threads"
    return None


def is_pinterest_short_url(url: str) -> bool:
    return _host_matches(_host(url), _PINTEREST_SHORT_HOSTS)


def parse_threads_url(url: str) -> Optional[Dict[str, Optional[str]]]:
    """{'username', 'code'} for a Threads post link, or None for anything else."""
    if platform_for_host(_host(url)) != "threads":
        return None
    try:
        path = urllib.parse.urlparse(url.strip()).path or ""
    except ValueError:
        return None
    m = _THREADS_POST_RE.match(path)
    if m:
        return {"username": m.group("user"), "code": m.group("code")}
    m = _THREADS_SHORT_RE.match(path)
    if m:
        return {"username": None, "code": m.group("code")}
    return None


def threads_page_url(url: str) -> str:
    """Canonical post page on threads.com (threads.net redirects there)."""
    parsed = parse_threads_url(url)
    if not parsed:
        raise ThreadsError("That is not a Threads post link. Open the post and copy its link.")
    if parsed["username"]:
        return f"https://www.threads.com/@{parsed['username']}/post/{parsed['code']}"
    return f"https://www.threads.com/t/{parsed['code']}"


# ---------------------------------------------------------------------------
# Threads page parsing
# ---------------------------------------------------------------------------

_JSON_SCRIPT_RE = re.compile(
    r"<script[^>]*type=[\"']application/json[\"'][^>]*>(.*?)</script>", re.S | re.I
)


def _iter_json_blocks(page_html: str) -> Iterable[Any]:
    for raw in _JSON_SCRIPT_RE.findall(page_html or ""):
        raw = raw.strip()
        if not raw or raw[0] not in "{[":
            continue
        try:
            yield json.loads(raw)
        except ValueError:
            continue


def _iter_post_nodes(obj: Any, code: str) -> Iterable[Dict[str, Any]]:
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if cur.get("code") == code and (
                "image_versions2" in cur or "video_versions" in cur or "carousel_media" in cur
            ):
                yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _area(item: Dict[str, Any]) -> int:
    try:
        return int(item.get("width") or 0) * int(item.get("height") or 0)
    except (TypeError, ValueError):
        return 0


def _best(candidates: Any) -> Optional[Dict[str, Any]]:
    """Largest version; the first one wins a tie, which is what Threads lists as best."""
    best = None
    for cand in candidates or []:
        if not isinstance(cand, dict) or not isinstance(cand.get("url"), str):
            continue
        if best is None or _area(cand) > _area(best):
            best = cand
    return best


def _media_from_node(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    video = _best(node.get("video_versions"))
    if video:
        return {
            "type": "video",
            "url": video["url"],
            "width": video.get("width"),
            "height": video.get("height"),
        }
    image = _best((node.get("image_versions2") or {}).get("candidates"))
    if image:
        return {
            "type": "image",
            "url": image["url"],
            "width": image.get("width"),
            "height": image.get("height"),
        }
    return None


def _node_score(node: Dict[str, Any]) -> int:
    score = 0
    if node.get("carousel_media"):
        score += 4
    if node.get("video_versions"):
        score += 2
    if (node.get("image_versions2") or {}).get("candidates"):
        score += 1
    return score


def extract_threads_media(page_html: str, code: str) -> Dict[str, Any]:
    """Media of the post with this shortcode, read from a Threads page.

    Returns {'code', 'username', 'caption', 'items': [{'type', 'url', 'width', 'height'}]}.
    Replies and other posts on the page are ignored because only the node whose "code"
    matches is used. Raises ThreadsError when the post has no image or video.
    """
    nodes: List[Dict[str, Any]] = []
    for block in _iter_json_blocks(page_html):
        nodes.extend(_iter_post_nodes(block, code))
    if not nodes:
        raise ThreadsError(
            "Luna could not find this post on Threads. It may be private, deleted, "
            "or only visible after logging in."
        )
    node = max(nodes, key=_node_score)

    items: List[Dict[str, Any]] = []
    children = node.get("carousel_media") or []
    sources = [c for c in children if isinstance(c, dict)] or [node]
    seen = set()
    for src in sources:
        media = _media_from_node(src)
        if not media:
            continue
        key = urllib.parse.urlparse(media["url"]).path
        if key in seen:
            continue
        seen.add(key)
        items.append(media)

    if not items:
        raise ThreadsError("This Threads post has no image or video to download.")

    user = node.get("user") if isinstance(node.get("user"), dict) else {}
    caption = node.get("caption") if isinstance(node.get("caption"), dict) else {}
    return {
        "code": code,
        "username": user.get("username"),
        "caption": (caption.get("text") or "").strip(),
        "items": items,
    }


def is_allowed_media_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and _host_matches((parsed.hostname or "").lower(), _THREADS_MEDIA_HOSTS)


def _extension_for(url: str, content_type: Optional[str], media_type: str) -> str:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in _CONTENT_TYPE_EXT:
        return _CONTENT_TYPE_EXT[ctype]
    path_ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower().lstrip(".")
    if path_ext in ("mp4", "mov", "jpg", "jpeg", "png", "webp", "heic", "gif"):
        return "jpg" if path_ext == "jpeg" else path_ext
    return "mp4" if media_type == "video" else "jpg"


def _safe_stem(text: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", text or "").strip("._")
    return stem[:60] or "threads"


def download_threads_post(
    url: str,
    output_dir: str,
    progress_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
    http_get: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Download every image and video of a public Threads post into output_dir.

    Returns the extract_threads_media() dict with 'file_path' and 'filename' set on
    each item. http_get defaults to requests.get and is a parameter for tests.
    """
    if http_get is None:
        import requests

        http_get = requests.get

    parsed = parse_threads_url(url)
    if not parsed:
        raise ThreadsError("That is not a Threads post link. Open the post and copy its link.")
    page_url = threads_page_url(url)
    resp = http_get(page_url, headers=BROWSER_HEADERS, timeout=20)
    status = getattr(resp, "status_code", 200)
    if status == 404:
        raise ThreadsError("This Threads post was not found. It may have been deleted.")
    if status and status >= 400:
        raise ThreadsError(f"Threads refused the request (HTTP {status}). Try again later.")
    post = extract_threads_media(resp.text, parsed["code"])

    os.makedirs(output_dir, exist_ok=True)
    owner = post.get("username") or parsed.get("username") or "threads"
    stem = _safe_stem(f"{owner}_{parsed['code']}")
    total_items = len(post["items"])
    t0 = time.time()
    done_bytes = 0

    for idx, item in enumerate(post["items"]):
        if not is_allowed_media_url(item["url"]):
            raise ThreadsError("Threads returned a media link from an unexpected host.")
        headers = {"User-Agent": BROWSER_HEADERS["User-Agent"], "Referer": "https://www.threads.com/"}
        with http_get(item["url"], headers=headers, timeout=120, stream=True) as media_resp:
            media_status = getattr(media_resp, "status_code", 200)
            if media_status and media_status >= 400:
                raise ThreadsError(f"Downloading media {idx + 1} failed (HTTP {media_status}).")
            resp_headers = getattr(media_resp, "headers", {}) or {}
            ext = _extension_for(item["url"], resp_headers.get("content-type"), item["type"])
            suffix = f"_{idx + 1:02d}" if total_items > 1 else ""
            filename = f"{stem}{suffix}.{ext}"
            out_path = os.path.join(output_dir, filename)
            try:
                item_total = int(resp_headers.get("content-length") or 0)
            except (TypeError, ValueError):
                item_total = 0
            item_done = 0
            with open(out_path, "wb") as fh:
                for chunk in media_resp.iter_content(chunk_size=512 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    item_done += len(chunk)
                    done_bytes += len(chunk)
                    if progress_hook:
                        frac = (item_done / item_total) if item_total else 0.5
                        overall = (idx + min(frac, 1.0)) / total_items * 100
                        speed = done_bytes / max(0.001, time.time() - t0)
                        progress_hook({
                            "status": "downloading",
                            "downloaded_bytes": done_bytes,
                            "_percent_str": f"{overall:.1f}%",
                            "speed": speed,
                        })
        item["file_path"] = out_path
        item["filename"] = filename

    if progress_hook:
        progress_hook({"status": "finished"})
    return post
