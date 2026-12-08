# tuneshine-agent

Shows a slow red-to-purple animation on a [Tuneshine](https://www.tuneshine.rocks/) while your work calendar has a meeting. It's a quiet "busy" signal that still looks fine on a webcam. The rest of the time, it rotates through pixel-art idle animations and your own images.

What the Tuneshine shows, from highest priority to lowest:

1. **Music artwork** (Apple Music etc.)
2. **The busy animation**, while the work calendar has a meeting
3. **A plant reminder**, while a Home Assistant plant needs water (see below)
4. **Idle art**, rotating: the built-in animations in `assets/idle/` plus anything in `IMAGES_DIR`
5. **The Tuneshine's own idle screen**

## Web app

Add it to your phone's home screen for a pixel-art Tuneshine icon (`tools/make_icon.py` draws it).

Open `http://<your NAS>:8765` on any device at home. On a phone or tablet it has three tabs at the bottom: **Now**, **Idle art** and **Settings**. On a computer they sit side by side, with the art on the right.

- **Now**: a live LED-style mirror of the Tuneshine, with **Next** and **Pin** for the idle art, plus your next meeting and how Dumbo is doing. If the Tuneshine or the agent can't be reached, the mirror greys out and says so, with **Retry**.
- **Idle art**: tap any image to play it now (it stays until the next change), play and pin it, or take it out of the rotation. If music, a meeting or sleep is on top, the button says **Play next** and tells you when it will show. Built-in art can only be switched off; your own uploads can also be renamed (the name saves when you leave the box), moved to a folder, or deleted.
- **Folders**: **+ Folder** makes one, and each folder gets its own filter. **Play only this folder** makes the rotation pick from just that folder (the Now card and a banner show it, with **Play everything** to go back; if nothing in the folder can play, everything rotates). A folder can be taken out of the rotation as a whole, or renamed or deleted from its **⋯** menu (deleting moves its images back to Mine; nothing is deleted). Folders are ordinary subfolders of the images folder, one level deep, so you can also manage them over the NAS share. Uploads go into the folder you're looking at, or pick one in the upload preview.
- **Add image or video**: upload a photo, GIF, WebP or video from your phone or computer. You see exactly how it will look on the LEDs before it joins the rotation. Drag the square (or tap where to centre it) and use Zoom to choose the crop. For videos, choose **Animation** (pick where the clip starts and how long it is, 3–20 seconds or the whole clip if it's shorter, sampled at 12 frames a second) or **Still** (pick one frame). Live Photos and other clips of 3.5 seconds or less start as a still, on the middle frame. Clips on a dark background look best: white lights every LED at full brightness. Once you've changed anything, closing the preview asks before throwing the work away.
- **Next meeting**: **Skip this meeting** turns the busy light off until your next meeting starts (back-to-back meetings count separately); **Undo** brings it back. Before a meeting, **Skip it** does the same for the next one.
- **Smart scenes** (in Settings): the busy light and the Dumbo reminder, each with an on/off switch and buttons to try its scenes on the Tuneshine for a minute. They can't be deleted.
- **Sleep**: set a sleep schedule (and evening dimming) in the official Tuneshine app; the Tuneshine runs it itself. While it's asleep the agent takes its own image off so the screen stays dark, posts nothing (no idle changes, busy light or Dumbo), and the web app shows "Sleeping until 8:00 AM". Anything you pick meanwhile shows when it wakes.
- **Settings**: the smart scenes, how often idle art changes, and the Tuneshine's idle and active brightness.

There's no login, so keep it on your home network (don't forward the port or put it behind a public tunnel). Changes only go through same-site requests, so other websites can't drive it from your browser.

Music still always wins, and the busy light still covers idle art during meetings. A scene you try from the web app shows above Dumbo and the idle art for its minute.

## Idle art

- Built-in scenes are lossless 64x64 pixel art: ocean, sunrise, forest, night, and a sleeping Russian Blue cat. The cat wakes up and yawns about every 2 minutes. `tools/make_idle_animations.py` and `tools/make_cat_animation.py` regenerate them.
- Designing for the LEDs:
  - Values below about 20 per channel are off.
  - At idle brightness, anything meant to be seen needs a channel value of at least about 48–64.
  - Use black or flat fills near black. Dithering into black turns into scattered dots.
  - Saturated colours look best. Dark navy, brown and charcoal turn to mud.
- To add your own, drop PNG, JPEG, GIF, WebP or BMP files, or videos (MP4, MOV, M4V, WebM, MKV, AVI; the first 10 seconds are used), into `IMAGES_DIR`, or upload them in the web app. The agent:
  - centre-crops each one to a square (uploads in the web app can pick the crop instead) and scales it to 64x64. Pixel art is scaled without smoothing; photos get a light sharpening and colour boost.
  - keeps GIF and WebP animation.
  - turns transparency black, since black means the LEDs are off.
  - saves lossless when it fits the 768 kB limit, and drops frames if it has to.
- New and changed files are picked up automatically.
- It shows one image every `ROTATE_MINUTES`, in shuffled order, never the same one twice in a row.
- Idle art is sent with `idle: true, overridable: true`. The Tuneshine puts music on top of it by itself and restores it afterwards.
- **Turn the Tuneshine clock off** in the Tuneshine app: the clock is drawn over idle images. If the clock is on, the agent logs a warning.
- Idle art shows at the Tuneshine's idle brightness.

## Plant reminder

- Set `PLANT_ENTITY` (e.g. `plant.dumbo`) plus the Home Assistant URL and a long-lived access token, and the agent checks the plant every minute.
- When the plant's state is `problem` and its problem includes `moisture low`, the Tuneshine shows a sad Monstera: drooping, yellowing leaves and a sad pot that sighs and sheds a tear. The drier the soil, the lower the leaves hang (most wilted below 5%, then a little less every 5%).
- When the problem clears, a "watered" scene plays (water falls in, the leaves lift and green up, the pot smiles) for `PLANT_HAPPY_SECONDS`, then idle art returns.
- Other plant problems (battery, temperature, light) don't change the display; leave those to Home Assistant notifications.
- The scenes are idle images, so music still wins over them. The busy light wins too.
- `tools/make_plant_animations.py` regenerates them.
- Use Home Assistant's **LAN address** (e.g. `http://192.168.1.10:8123`). An external domain often doesn't work from inside the network and the check times out. On startup the log says `plant: watching plant.dumbo (state ok)`; if it can't connect, the warning says why.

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
| `IMAGES_DIR` | | Folder(s) of your own idle images, `:`-separated |
| `INCLUDE_BUILTIN_IDLE` | `true` | Include the built-in idle scenes |
| `ROTATE_MINUTES` | `10` | How long each idle image stays up |
| `HASS_URL_FILE` | | File with the Home Assistant address, e.g. `192.168.1.10:8123` or `https://ha.example.com` |
| `HASS_TOKEN_FILE` | | File with a Home Assistant long-lived access token |
| `PLANT_ENTITY` | | Plant entity to watch, e.g. `plant.dumbo`. Off when empty |
| `PLANT_POLL_SECONDS` | `60` | How often to check the plant |
| `PLANT_HAPPY_SECONDS` | `180` | How long the "watered" scene stays up |
| `WEB_PORT` | | Port for the web app, e.g. `8765`. Off when empty |
| `STATE_DIR` | | Folder where the web app saves its settings (must be writable) |
| `FAKE_MEETING` | | Testing: `START:DURATION` in seconds from now, e.g. `10:40` |
| `LOG_LEVEL` | `INFO` | |

The logs only show counts and times. They never include the calendar URL, meeting titles, or the Home Assistant address or token. `HASS_URL` and `HASS_TOKEN` also work as plain variables, but the files are better.

## Deploy on TrueNAS

1. In tinysecret, add a secret named `WORK_CALENDAR_ICS_URL` with the calendar's ICS URL. For the plant reminder, also add `HASS_URL` (Home Assistant's LAN address and port, e.g. `192.168.7.213:8123`) and `HASS_TOKEN`.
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
