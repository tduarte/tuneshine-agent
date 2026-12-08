"""A stand-in Tuneshine for local development, on http://127.0.0.1:8766.

Answers the parts of the local API the agent uses (/state, /image,
/brightness, /artwork) and keeps everything in memory. Point the agent at it
with TUNESHINE_URL=http://127.0.0.1:8766.

Extra switches, to try situations the real device gets into:
  GET /toggle-music   pretend music is playing (album artwork wins)
  GET /toggle-sleep   pretend the Tuneshine's sleep schedule is on, until 8:00
"""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
S = {"local": None, "image": None, "bright": {"base": 25, "active": 70, "idle": 25},
     "music": False, "sleep": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body=b"{}", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/state":
            remote = ({"itemId": "x", "idle": False, "trackName": "Weightless",
                       "artistName": "Marconi Union", "albumName": "Ambient",
                       "imageUrl": f"http://127.0.0.1:{PORT}/artwork"}
                      if S["music"] else {"itemId": "SQUARE", "idle": True})
            st = {"name": "Tuneshine (stand-in)", "config": {"brightness": S["bright"]},
                  "schedule": {"clockSynced": True, "sleepUntil": 480 if S["sleep"] else None},
                  "clock": {"enabled": False},
                  "remoteMetadata": remote, "localMetadata": S["local"]}
            self.send(200, json.dumps(st).encode())
        elif self.path.startswith("/artwork") and S["image"]:
            self.send(200, S["image"], "image/webp")
        elif self.path in ("/toggle-music", "/toggle-sleep"):
            key = self.path[len("/toggle-"):]
            S[key] = not S[key]
            print(key, "on" if S[key] else "off", flush=True)
            self.send(200, json.dumps({key: S[key]}).encode())
        else:
            self.send(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/image":
            m = re.search(rb'name="metadata"\r\n\r\n(.*?)\r\n--', body, re.S)
            S["local"] = json.loads(m.group(1))
            marker = b"Content-Type: image/webp\r\n\r\n"
            start = body.index(marker) + len(marker)
            S["image"] = body[start:body.rindex(b"\r\n--")]
            print("image", S["local"]["itemId"], flush=True)
        elif self.path == "/brightness":
            S["bright"].update(json.loads(body))
            print("brightness", S["bright"], flush=True)
        self.send(200, b'{"status":"ok"}')

    def do_DELETE(self):
        S["local"] = None
        print("image cleared", flush=True)
        self.send(200, b'{"status":"ok"}')


if __name__ == "__main__":
    print(f"stand-in Tuneshine on http://127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
