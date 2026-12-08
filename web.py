"""The Tuneshine agent's web app: pick what plays, preview, upload, settings.

Meant for your home network only: there is no login. To keep other websites
from driving it through your browser, every change is a POST that needs a
JSON body (or the X-Filename header for uploads) and a matching Origin, so
cross-site requests are refused.
"""
from __future__ import annotations

import io
import json
import logging
import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import agent as core

log = logging.getLogger("tuneshine-agent.web")

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC = {  # files served as-is from web/
    "/favicon.png": "image/png", "/icon-180.png": "image/png", "/apple-touch-icon.png": "image/png",
    "/icon-192.png": "image/png", "/icon-512.png": "image/png",
    "/manifest.webmanifest": "application/manifest+json",
}
MAX_UPLOAD_BYTES = 40 * 1024 * 1024      # images
MAX_VIDEO_BYTES = 1024 * 1024 * 1024     # videos are streamed to disk
MAX_CLIP_SECONDS = 20
STAGED_TTL = 3600


def safe_stem(name: str) -> str:
    return core.clean_name(Path(name).stem)


def describe_webp(data: bytes) -> dict:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        frames = getattr(im, "n_frames", 1)
        total = 0
        if frames > 1:
            for i in range(frames):
                im.seek(i)
                im.load()  # the frame's duration is only known once it's decoded
                total += im.info.get("duration", 100) or 100
    return {"frames": frames, "seconds": round(total / 1000, 1), "kb": round(len(data) / 1024, 1)}


class App:
    """Shared state for request handlers."""

    def __init__(self, agent: "core.Agent"):
        self.agent = agent
        # token -> {"time", "name", "data" (webp), "crop", and "raw" (the
        # original image) or, for videos, "video" (temp file), "duration",
        # "start", "seconds", "still"}
        self.staged: dict[str, dict] = {}
        self.now_cache: dict[str, bytes] = {}
        self.lock = threading.Lock()
        base = agent.cfg.state_dir or Path(tempfile.gettempdir())
        self.upload_tmp = base / "incoming"
        try:
            if self.upload_tmp.exists():  # leftovers from before a restart
                for f in self.upload_tmp.iterdir():
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    def stage(self, name: str, data: bytes, **extra) -> str:
        token = secrets.token_urlsafe(12)
        with self.lock:
            cutoff = time.time() - STAGED_TTL
            for k in [k for k, v in self.staged.items() if v["time"] < cutoff]:
                self._drop(k)
            self.staged[token] = {"time": time.time(), "name": name, "data": data, **extra}
        return token

    def _drop(self, token: str) -> None:
        entry = self.staged.pop(token, None)
        if entry and entry.get("video"):
            Path(entry["video"]).unlink(missing_ok=True)

    def discard(self, token: str) -> None:
        with self.lock:
            self._drop(token)

    def now_image(self, key: str | None = None) -> bytes | None:
        """What the Tuneshine is showing, as a 64x64 WebP.

        key is the image_key from /api/status. Only the current key, or one
        already cached, is fetched, so this can't be used to fetch other URLs.
        """
        a = self.agent
        current = a._image_key()
        key = key or current
        if key in self.now_cache:
            return self.now_cache[key]
        if key != current:
            return None
        data = None
        if key.startswith("local:"):
            data = a.sent.get(key[len("local:"):])
            if data is None:  # someone else's image: ask the Tuneshine for it
                try:
                    data = core._http("GET", f"{a.cfg.tuneshine_url}/artwork", timeout=5)
                except Exception:
                    data = None
        else:
            url = key[len("remote:"):]
            if url.startswith(("http://", "https://")):
                try:
                    data = core.to_tuneshine_webp(core._http("GET", url, timeout=8), "artwork")
                except Exception:
                    data = None
        if data:
            if len(self.now_cache) > 20:
                self.now_cache.clear()
            self.now_cache[key] = data
        return data


LIBRARY_ACTIONS = {
    "/api/rename": lambda a, b: {"id": a.rename_item(str(b.get("id") or ""), str(b.get("name") or ""))},
    "/api/move": lambda a, b: {"id": a.move_item(str(b.get("id") or ""), str(b.get("folder") or ""))},
    "/api/folder/create": lambda a, b: {"name": a.create_folder(str(b.get("name") or ""))},
    "/api/folder/rename": lambda a, b: {"name": a.rename_folder(str(b.get("name") or ""),
                                                                str(b.get("new_name") or ""))},
    "/api/folder/delete": lambda a, b: {"moved": a.delete_folder(str(b.get("name") or ""))},
}


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "tuneshine-agent"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.address_string(), fmt % args)

    # -- responses ---------------------------------------------------------

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _error(self, code: int, message: str) -> None:
        if self.command == "POST":
            self.close_connection = True  # the body may still be unread on the socket
        self._json({"error": message}, code)

    def _webp(self, data: bytes | None, cache: str = "no-cache") -> None:
        if data is None:
            self._error(404, "not found")
        else:
            self._send(200, data, "image/webp", cache)

    # -- requests ----------------------------------------------------------

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).netloc == self.headers.get("Host")

    def _read_body(self, limit: int) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("too large")
        return self.rfile.read(length) if length else b""

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        a = self.app.agent
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                self._send(200, (WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path in STATIC:
                name = "icon-180.png" if path == "/apple-touch-icon.png" else path[1:]
                self._send(200, (WEB_DIR / name).read_bytes(), STATIC[path], "max-age=86400")
            elif path == "/api/status":
                self._json(a.snapshot())
            elif path == "/api/library":
                self._json(a.library_listing())
            elif path == "/api/now":
                key = (parse_qs(urlparse(self.path).query).get("k") or [None])[0]
                self._webp(self.app.now_image(key))
            elif path.startswith("/media/special/"):
                self._webp(a.special(unquote(path[len("/media/special/"):])))
            elif path.startswith("/media/"):
                self._webp(a.library.get(unquote(path[len("/media/"):])))
            elif path.startswith("/api/staged/") and path.endswith(".webp"):
                token = path[len("/api/staged/"):-len(".webp")]
                staged = self.app.staged.get(token)
                self._webp(staged["data"] if staged else None, "no-store")
            elif path.startswith("/api/staged/") and path.endswith("/source.jpg"):
                token = path[len("/api/staged/"):-len("/source.jpg")]
                at = (parse_qs(urlparse(self.path).query).get("t") or ["0"])[0]
                self._source(token, at)
            else:
                self._error(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("GET %s failed", path)
            self._error(500, "something went wrong")

    def do_POST(self):
        path = urlparse(self.path).path
        if not self._same_origin():
            return self._error(403, "cross-site request refused")
        try:
            if path == "/api/upload":
                return self._upload()
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._error(415, "send JSON")
            body = json.loads(self._read_body(64 * 1024) or b"{}")
            self._route(path, body)
        except KeyError:
            self._error(404, "no such image")
        except ValueError as exc:
            self._error(400, str(exc) or "bad request")
        except Exception:
            log.exception("POST %s failed", path)
            self._error(500, "something went wrong")

    def _route(self, path: str, body: dict) -> None:
        a = self.app.agent
        if path == "/api/play":
            a.play(str(body["id"]), pin=bool(body.get("pin")))
        elif path == "/api/pin":
            a.set_pinned(bool(body.get("pinned")))
        elif path == "/api/skip":
            a.skip()
        elif path == "/api/try":
            a.try_scene(str(body["id"]), int(body.get("seconds") or 60))
        elif path == "/api/meeting/skip":
            return self._json({"ok": True, "until": a.skip_meeting().isoformat()})
        elif path == "/api/meeting/unskip":
            a.unskip_meeting()
        elif path == "/api/try/stop":
            a.stop_preview()
        elif path == "/api/settings":
            try:
                a.update_settings(body)
            except LookupError as exc:
                return self._error(404, str(exc.args[0] if exc.args else exc))
        elif path == "/api/brightness":
            a.set_brightness(body.get("active"), body.get("idle"))
        elif path.startswith("/api/staged/") and path.endswith("/save"):
            return self._save_staged(path[len("/api/staged/"):-len("/save")], body)
        elif path.startswith("/api/staged/") and path.endswith("/render"):
            return self._render(path[len("/api/staged/"):-len("/render")], body)
        elif path.startswith("/api/staged/") and path.endswith("/discard"):
            self.app.discard(path[len("/api/staged/"):-len("/discard")])
        elif path == "/api/delete":
            return self._delete(str(body.get("id") or ""))
        elif path in LIBRARY_ACTIONS:
            return self._library_action(path, body)
        else:
            return self._error(404, "not found")
        self._json({"ok": True})

    def _upload(self) -> None:
        name = unquote(self.headers.get("X-Filename") or "")
        if not name:
            return self._error(400, "missing X-Filename header")
        if self.app.agent.library.upload_dir is None:
            return self._error(409, "no images folder is set up (IMAGES_DIR)")
        ctype = self.headers.get("Content-Type") or ""
        if Path(name).suffix.lower() in core.VIDEO_SUFFIXES or ctype.startswith("video/"):
            return self._upload_video(name)
        try:
            raw = self._read_body(MAX_UPLOAD_BYTES)
        except ValueError:
            return self._error(413, "that file is over 40 MB")
        try:
            webp = core.to_tuneshine_webp(raw, name)
        except Exception as exc:
            return self._error(422, f"couldn't read that image ({type(exc).__name__})")
        info = describe_webp(webp)
        token = self.app.stage(safe_stem(name), webp, raw=raw, crop=None, still=False)
        self._json({"token": token, "name": safe_stem(name), "video": False,
                    "animated": info["frames"] > 1, "still": False, **info})

    def _upload_video(self, name: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_VIDEO_BYTES:
            return self._error(413, "that video is over 1 GB")
        tmp_dir = self.app.upload_tmp
        tmp_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(name).suffix.lower() if Path(name).suffix.lower() in core.VIDEO_SUFFIXES else ".mp4"
        fd, tmp_name = tempfile.mkstemp(suffix=suffix, dir=tmp_dir)
        tmp = Path(tmp_name)
        try:
            with open(fd, "wb") as f:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        raise ConnectionError("upload interrupted")
                    f.write(chunk)
                    left -= len(chunk)
            probe = core.video_probe(tmp)
            duration = probe["duration"]
            seconds = min(core.VIDEO_SECONDS, duration) if duration else core.VIDEO_SECONDS
            # Live Photos start as a still: the photo is about halfway through the clip.
            still = probe["live_photo"]
            start = round((duration or 0) / 2, 1) if still else 0.0
            webp = core.video_to_webp(tmp, start, seconds, still=still)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            msg = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__
            return self._error(422, f"couldn't read that video ({msg})")
        token = self.app.stage(safe_stem(name), webp, video=str(tmp), duration=duration,
                               start=start, seconds=seconds, still=still, crop=None)
        self._json({"token": token, "name": safe_stem(name), "video": True,
                    "live_photo": probe["live_photo"], "still": still,
                    "duration": duration, "start": start, "clip": seconds, **describe_webp(webp)})

    def _source(self, token: str, at: str) -> None:
        """The uncropped upload, upright and small, for the crop picker."""
        staged = self.app.staged.get(token)
        if not staged:
            return self._error(404, "that upload expired, add it again")
        try:
            if staged.get("video"):
                t = max(0.0, min(float(at or 0), max(0.0, (staged.get("duration") or 0) - 0.1)))
                jpeg = core.video_frame_jpeg(Path(staged["video"]), t)
            else:
                im = core.open_upright(staged["raw"])
                im.thumbnail((480, 480))
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=82)
                jpeg = buf.getvalue()
        except (ValueError, OSError):
            return self._error(422, "couldn't show that frame")
        self._send(200, jpeg, "image/jpeg", "no-store")

    def _render(self, token: str, body: dict) -> None:
        """Re-convert a staged upload with a new crop, clip or still frame."""
        staged = self.app.staged.get(token)
        if not staged:
            return self._error(404, "that upload expired, add it again")
        crop = core.normal_crop(body.get("crop")) if "crop" in body else staged.get("crop")
        if not staged.get("video"):
            still = bool(body.get("still", staged.get("still")))
            try:
                webp = core.to_tuneshine_webp(staged["raw"], staged["name"], crop=crop, still=still)
            except Exception as exc:
                return self._error(422, f"couldn't crop that image ({type(exc).__name__})")
            staged.update(data=webp, crop=crop, still=still)
            return self._json({"crop": crop, "still": still, **describe_webp(webp)})
        duration = staged.get("duration") or 0
        still = bool(body.get("still", staged.get("still")))
        seconds = body.get("seconds", staged.get("seconds"))
        seconds = max(1.0, min(float(seconds or core.VIDEO_SECONDS), MAX_CLIP_SECONDS))
        start = max(0.0, float(body.get("start", staged.get("start")) or 0))
        if duration:
            seconds = min(seconds, duration)
            last = max(0.0, duration - 0.1) if still else max(0.0, duration - seconds)
            start = min(start, last)
        try:
            webp = core.video_to_webp(Path(staged["video"]), start, seconds, still=still, crop=crop)
        except Exception as exc:
            return self._error(422, f"couldn't convert that part of the video ({exc})")
        staged.update(data=webp, start=start, seconds=seconds, still=still, crop=crop)
        self._json({"start": start, "clip": seconds, "still": still, "crop": crop,
                    **describe_webp(webp)})

    def _save_staged(self, token: str, body: dict) -> None:
        a = self.app.agent
        staged = self.app.staged.get(token)
        if not staged:
            return self._error(404, "that upload expired, add it again")
        try:
            item_id = a.save_upload(staged["data"], safe_stem(str(body.get("name") or staged["name"])),
                                    str(body.get("folder") or ""))
        except (ValueError, LookupError) as exc:
            return self._error(400, str(exc))
        self.app.discard(token)
        log.info("added %s", item_id)
        if body.get("play"):
            a.play(item_id)
        self._json({"ok": True, "id": item_id})

    def _library_action(self, path: str, body: dict) -> None:
        try:
            result = LIBRARY_ACTIONS[path](self.app.agent, body)
        except LookupError as exc:
            return self._error(404, str(exc.args[0] if exc.args else exc))
        except ValueError as exc:
            return self._error(400, str(exc))
        except OSError as exc:
            log.warning("%s failed: %s", path, exc)
            return self._error(409, f"couldn't do that in the images folder ({exc.strerror or exc})")
        self.app.agent.wake.set()
        self._json({"ok": True, **result})

    def _delete(self, item_id: str) -> None:
        a = self.app.agent
        path = a.library.items().get(item_id)
        if not path or not item_id.startswith("mine/"):
            return self._error(404, "only your own images can be deleted")
        path.unlink()
        a.update_settings({"enabled": {item_id: True}})  # forget it in settings
        if a.idle_id == item_id:
            a.skip()
        log.info("deleted %s", item_id)
        self._json({"ok": True})


def start(agent: "core.Agent", port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": App(agent)})
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    log.info("web app on http://0.0.0.0:%d", port)
    return server
