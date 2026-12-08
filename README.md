# tuneshine-agent

Shows a slow red-to-purple animation on a [Tuneshine](https://www.tuneshine.rocks/) while your work calendar has a meeting. It's a quiet "busy" signal that still looks fine on a webcam.

What the Tuneshine shows, from highest priority to lowest:

1. **Music artwork** (Apple Music etc.)
2. **The busy animation**, while the work calendar has a meeting
3. **The Tuneshine's own idle screen** (the clock)

## How it works

- Every 2 minutes it downloads the work calendar's ICS feed. It works out the busy blocks, merges back-to-back meetings, and ignores "free" holds, cancelled meetings, all-day events and blocks over 8 hours.
- Every 5 seconds it reads the Tuneshine's local `/state`:
  - **Meeting now, no music:** it uploads `assets/busy-drift.webp` as a normal image, which covers the clock. The image expires on its own at the meeting's end.
  - **Music starts:** it removes its image right away, so the artwork shows. The image comes back when the music stops.
  - **Meeting over:** the image has already expired, or the agent removes it.
- It only ever touches its own image (`itemId: tuneshine-agent:busy`). If another app has put an image on the Tuneshine, the agent leaves it alone.
- On shutdown it takes its image down.

Idle images (`idle: true`) would be simpler, but the Tuneshine draws its clock on top of them. That's why the agent uses normal images and handles music priority itself.

## Configuration

| Env var | Default | What it does |
|---|---|---|
| `TUNESHINE_URL` | required | e.g. `http://192.168.4.24` |
| `CALENDAR_URL_FILE` | | File containing the ICS URL (e.g. a tinysecret file) |
| `CALENDAR_URL` | | ICS URL directly (prefer the file) |
| `POLL_SECONDS` | `5` | How often to check the Tuneshine |
| `CALENDAR_REFRESH_SECONDS` | `120` | How often to download the calendar |
| `MAX_EVENT_HOURS` | `8` | Ignore timed blocks longer than this |
| `MERGE_GAP_SECONDS` | `60` | Treat meetings this close together as one |
| `INCLUDE_ALL_DAY` | `false` | Count all-day busy events |
| `BUSY_IMAGE` | `assets/busy-drift.webp` | 64x64 WebP to show (animated is fine, max 768 kB) |
| `FAKE_MEETING` | | Testing: `START:DURATION` in seconds from now, e.g. `10:40` |
| `LOG_LEVEL` | `INFO` | |

The logs only show counts and times. They never include the calendar URL or meeting titles.

## Deploy on TrueNAS

1. In tinysecret, add a secret named `WORK_CALENDAR_ICS_URL` with the calendar's ICS URL.
2. In your router, reserve the Tuneshine's IP address.
3. **Apps → Discover Apps → ⋮ → Install via YAML**. Name it `tuneshine-agent` and paste in [`compose.yaml`](compose.yaml).
4. Check the app logs for a line like `calendar: 6 busy blocks in the next 2 days, next Tue 09:00`.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
TZ=America/Los_Angeles .venv/bin/python -m unittest -v test_agent.py
TUNESHINE_URL=http://192.168.4.24 FAKE_MEETING=10:40 .venv/bin/python agent.py
```

`tools/make_busy_animations.py` regenerates the animations. It needs `pillow` and `numpy`.

## Tuneshine API notes

The device serves its own OpenAPI spec at `/openapi.json`, and announces itself over mDNS as `_tuneshine._tcp`. The endpoints used here are `GET /state`, `POST /image` (multipart: `image` + `metadata` JSON) and `DELETE /image`.
