#!/usr/bin/env python3
"""
frame_app.py - a control panel in your browser for a Samsung Frame TV.

    python frame_app.py           # control the real TV (address saved by: frame.py setip)
    python frame_app.py --demo    # no TV needed: uses a pretend TV stored in ./demo_tv

Then use the page that opens (http://127.0.0.1:8765): drop pictures in to upload them,
click a picture to put it on the TV, and use the switches for Art Mode, brightness
and automatic rotation.

The server only listens on this computer (127.0.0.1).
"""

import argparse
import io
import json
import random
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit("Missing library. Run:  pip install pillow")

import frame  # the command-line tool next to this file

HERE = Path(__file__).resolve().parent
DEMO_DIR = HERE / "demo_tv"
CACHE_DIR = HERE / ".thumb_cache"
MAX_UPLOAD = 100 * 1024 * 1024
THUMB_SIZE = (960, 540)


def make_thumb(data):
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail(THUMB_SIZE, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


# ---------------------------------------------------------------- pretend TV

class FakeTV:
    """Behaves like a Frame TV but keeps everything in ./demo_tv."""

    mode = "demo"

    def __init__(self):
        self.lock = threading.Lock()
        DEMO_DIR.mkdir(exist_ok=True)
        self.state_file = DEMO_DIR / "state.json"
        if self.state_file.exists():
            self.s = json.loads(self.state_file.read_text())
        else:
            self.s = {"artmode": True, "current": None, "brightness": 5,
                      "slideshow": 0, "changed": time.time(), "next_id": 1}
            self._seed()
        self.thumbs = {}

    def _save(self):
        self.state_file.write_text(json.dumps(self.s, indent=2))

    def _ids(self):
        return sorted(p.stem for p in DEMO_DIR.glob("MY_F*.jpg"))

    def _seed(self):
        """A few sample pictures so the demo is not empty."""
        palettes = [((24, 52, 92), (240, 170, 110)), ((30, 80, 70), (235, 225, 190)),
                    ((90, 30, 60), (250, 200, 150))]
        for top, bottom in palettes:
            w, h = 1920, 1080
            img = Image.new("RGB", (w, h))
            d = ImageDraw.Draw(img)
            for y in range(h):
                t = y / h
                d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
            r = random.randint(140, 260)
            cx, cy = random.randint(400, 1500), random.randint(300, 700)
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=tuple(min(255, c + 40) for c in bottom))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=90)
            self._add(buf.getvalue())
        self.s["current"] = self._ids()[0]
        self._save()

    def _add(self, data):
        cid = f"MY_F{self.s['next_id']:04d}"
        self.s["next_id"] += 1
        (DEMO_DIR / f"{cid}.jpg").write_bytes(data)
        return cid

    def _select(self, cid):
        self.s["current"] = cid
        self.s["changed"] = time.time()

    def state(self):
        with self.lock:
            ids = self._ids()
            # act out the TV's own slideshow
            mins = self.s["slideshow"]
            if mins and len(ids) > 1 and time.time() - self.s["changed"] >= mins * 60:
                self._select(random.choice([i for i in ids if i != self.s["current"]]))
                self._save()
            items = []
            for cid in ids:
                p = DEMO_DIR / f"{cid}.jpg"
                with Image.open(p) as im:
                    w, h = im.size
                items.append({"id": cid, "width": w, "height": h,
                              "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))})
            status = {k: self.s[k] for k in ("artmode", "current", "brightness", "slideshow")}
            return status, items

    def thumbnail(self, cid):
        if cid not in self.thumbs:
            p = DEMO_DIR / f"{cid}.jpg"
            if not p.exists() or not cid.startswith("MY_F"):
                return None
            self.thumbs[cid] = make_thumb(p.read_bytes())
        return self.thumbs[cid]

    def upload(self, data, ftype, show):
        with self.lock:
            cid = self._add(data)
            if show:
                self._select(cid)
            self._save()
            return cid

    def show(self, cid):
        with self.lock:
            if cid not in self._ids():
                raise ValueError(f"No picture {cid} on the TV")
            self._select(cid)
            self.s["artmode"] = True
            self._save()

    def delete(self, ids):
        with self.lock:
            for cid in ids:
                p = DEMO_DIR / f"{cid}.jpg"
                if cid.startswith("MY_F") and p.exists():
                    p.unlink()
                self.thumbs.pop(cid, None)
            left = self._ids()
            if self.s["current"] not in left:
                self._select(left[0] if left else None)
            self._save()

    def set_artmode(self, on):
        with self.lock:
            self.s["artmode"] = bool(on)
            self._save()

    def set_brightness(self, value):
        with self.lock:
            self.s["brightness"] = max(1, min(10, int(value)))
            self._save()

    def set_slideshow(self, minutes):
        with self.lock:
            self.s["slideshow"] = max(0, int(minutes))
            self.s["changed"] = time.time()
            self._save()


# ------------------------------------------------------------------- real TV

class RealTV:
    """Talks to the actual TV through samsungtvws. One request at a time."""

    mode = "tv"

    def __init__(self, host):
        self.host = host
        self.lock = threading.Lock()
        CACHE_DIR.mkdir(exist_ok=True)

    def _do(self, fn):
        with self.lock:
            art = frame.SamsungTVWS(host=self.host, port=8002, token_file=str(frame.TOKEN),
                                    timeout=10, name="FramePC").art()
            try:
                return fn(art)
            finally:
                try:
                    art.close()
                except Exception:
                    pass

    def state(self):
        def f(art):
            status = {"artmode": str(art.get_artmode()).lower() == "on",
                      "current": None, "brightness": 5, "slideshow": 0}
            try:
                status["current"] = (art.get_current() or {}).get("content_id")
            except Exception:
                pass
            try:
                status["brightness"] = int(art.get_brightness())
            except Exception:
                pass
            try:
                v = str((art.get_slideshow_status() or {}).get("value", "off"))
                status["slideshow"] = int(v) if v.isdigit() else 0
            except Exception:
                pass
            items = [{"id": i.get("content_id"), "width": i.get("width"), "height": i.get("height"),
                      "date": i.get("image_date", "")} for i in frame.my_photos(art)]
            return status, items
        return self._do(f)

    def thumbnail(self, cid):
        safe = "".join(c for c in cid if c.isalnum() or c in "_-")
        cached = CACHE_DIR / f"{safe}.jpg"
        if cached.exists():
            return cached.read_bytes()
        data = self._do(lambda art: art.get_thumbnail(cid))
        if not data:
            return None
        cached.write_bytes(bytes(data))
        return bytes(data)

    def upload(self, data, ftype, show):
        def f(art):
            cid = art.upload(data, file_type=ftype, matte="none", portrait_matte="none")
            if show:
                art.select_image(cid, show=True)
            return cid
        cid = self._do(f)
        try:
            (CACHE_DIR / f"{cid}.jpg").write_bytes(make_thumb(data))
        except Exception:
            pass
        return cid

    def show(self, cid):
        self._do(lambda art: art.select_image(cid, show=True))

    def delete(self, ids):
        self._do(lambda art: art.delete_list(ids))
        for cid in ids:
            (CACHE_DIR / f"{cid}.jpg").unlink(missing_ok=True)

    def set_artmode(self, on):
        self._do(lambda art: art.set_artmode(bool(on)))

    def set_brightness(self, value):
        self._do(lambda art: art.set_brightness(int(value)))

    def set_slideshow(self, minutes):
        self._do(lambda art: art.set_slideshow_status(duration=int(minutes), type=True, category=2))


# ---------------------------------------------------------------- web server

TV = None  # set in main()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", cache=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache or "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "local use only"})
        path = self.path.split("?")[0]
        try:
            if path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                status, items = TV.state()
                return self._send(200, {"mode": TV.mode, "status": status, "items": items})
            if path.startswith("/api/thumb/"):
                data = TV.thumbnail(path.rsplit("/", 1)[1])
                if not data:
                    return self._send(404, {"error": "no thumbnail"})
                return self._send(200, data, "image/jpeg", "max-age=3600")
            self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(502, {"error": f"The TV did not answer: {e}"})

    def do_POST(self):
        # The custom header blocks other websites from driving this server.
        if not self._local() or self.headers.get("X-Frame-App") != "1":
            return self._send(403, {"error": "local use only"})
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            return self._send(413, {"error": "File is too large (100 MB limit)"})
        body = self.rfile.read(length)
        try:
            if path == "/api/upload":
                opts = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                try:
                    data, ftype = frame.prepare_image(io.BytesIO(body), crop=opts.get("crop") != "0")
                except Exception:
                    return self._send(400, {"error": "That file is not a picture this app can read"})
                cid = TV.upload(data, ftype, opts.get("show") == "1")
                return self._send(200, {"id": cid})
            args = json.loads(body or b"{}")
            if path == "/api/show":
                TV.show(args["id"])
            elif path == "/api/delete":
                TV.delete(list(args["ids"]))
            elif path == "/api/artmode":
                TV.set_artmode(args["on"])
            elif path == "/api/brightness":
                TV.set_brightness(args["value"])
            elif path == "/api/slideshow":
                TV.set_slideshow(args["minutes"])
            else:
                return self._send(404, {"error": "not found"})
            self._send(200, {"ok": True})
        except (KeyError, ValueError, TypeError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            self._send(502, {"error": f"The TV did not answer: {e}"})


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Frame TV</title>
<style>
  :root {
    --bg: #f4f1ec; --panel: #fffdfa; --ink: #23201c; --muted: #6f6a62; --line: #ddd6cb;
    --accent: #2f5d50; --accent-ink: #fff; --danger: #a3372b; --bezel: #cdb893;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #171614; --panel: #201f1c; --ink: #ece8e1; --muted: #9c968c; --line: #35322d;
            --accent: #7fb8a4; --accent-ink: #10231d; --danger: #e0786b; --bezel: #5a4c36; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--ink);
         font: 15px/1.45 system-ui, "Segoe UI", sans-serif; }
  main { max-width: 1100px; margin: 0 auto; padding: 24px 20px 60px; }
  header { display: flex; align-items: baseline; gap: 12px; margin-bottom: 18px; }
  h1 { font-size: 22px; margin: 0; font-weight: 650; }
  h2 { font-size: 16px; margin: 0; font-weight: 650; }
  .badge { font-size: 12px; padding: 2px 8px; border-radius: 99px; border: 1px solid var(--line); color: var(--muted); }
  .top { display: grid; grid-template-columns: minmax(0, 3fr) minmax(240px, 2fr); gap: 20px; align-items: start; }
  @media (max-width: 760px) { .top { grid-template-columns: 1fr; } }
  .tv { background: var(--bezel); padding: 10px; border-radius: 4px; box-shadow: 0 8px 24px rgba(0,0,0,.25); }
  .screen { aspect-ratio: 16/9; background: #000; display: grid; place-items: center; overflow: hidden; }
  .screen img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .screen p { color: #8a8a8a; margin: 0; padding: 20px; text-align: center; }
  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 16px; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 0; }
  .row + .row { border-top: 1px solid var(--line); }
  .row label { font-weight: 550; }
  .hint { color: var(--muted); font-size: 13px; margin: 2px 0 0; }
  select, button { font: inherit; color: inherit; }
  select { background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 5px 8px; }
  input[type=range] { width: 130px; accent-color: var(--accent); }
  .switch { position: relative; width: 46px; height: 26px; border-radius: 99px; border: 0; background: var(--line); cursor: pointer; flex: none; }
  .switch::after { content: ""; position: absolute; top: 3px; left: 3px; width: 20px; height: 20px; border-radius: 50%; background: #fff; transition: left .15s; }
  .switch[aria-checked=true] { background: var(--accent); }
  .switch[aria-checked=true]::after { left: 23px; }
  .bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 28px 0 12px; flex-wrap: wrap; }
  .btn { background: var(--accent); color: var(--accent-ink); border: 0; border-radius: 7px; padding: 8px 14px; cursor: pointer; font-weight: 600; }
  .opts { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; color: var(--muted); font-size: 14px; }
  .drop { border: 2px dashed var(--line); border-radius: 10px; padding: 18px; text-align: center; color: var(--muted); margin-bottom: 16px; }
  .drop.over { border-color: var(--accent); color: var(--ink); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 14px; list-style: none; padding: 0; margin: 0; }
  .card { position: relative; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
  .card.current { outline: 3px solid var(--accent); outline-offset: 1px; }
  .pick { display: block; width: 100%; padding: 0; border: 0; background: #000; cursor: pointer; aspect-ratio: 16/9; }
  .pick img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .meta { display: flex; align-items: center; justify-content: space-between; padding: 6px 8px 6px 10px; font-size: 13px; color: var(--muted); }
  .meta strong { color: var(--accent); font-weight: 650; }
  .del { background: none; border: 0; color: var(--danger); cursor: pointer; padding: 4px 6px; border-radius: 5px; }
  .del:hover { background: color-mix(in srgb, var(--danger) 14%, transparent); }
  button:focus-visible, select:focus-visible, input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  #msg { min-height: 22px; margin: 10px 0 0; font-size: 14px; color: var(--muted); }
  #msg.err { color: var(--danger); }
  .empty { color: var(--muted); padding: 24px 0; }
</style>
</head>
<body>
<main>
  <header>
    <h1>Frame TV</h1>
    <span class="badge" id="mode"></span>
  </header>

  <div class="top">
    <div>
      <div class="tv"><div class="screen" id="screen"></div></div>
      <p id="msg" role="status"></p>
    </div>
    <div class="panel">
      <div class="row">
        <div><label id="art-l">Art Mode</label><p class="hint">Off means the TV shows regular TV.</p></div>
        <button class="switch" id="art" role="switch" aria-labelledby="art-l" aria-checked="false"></button>
      </div>
      <div class="row">
        <label for="bright">Brightness <span id="bright-v"></span></label>
        <input type="range" id="bright" min="1" max="10" step="1">
      </div>
      <div class="row">
        <div><label for="slide">Change picture automatically</label><p class="hint">The TV shuffles your pictures itself.</p></div>
        <select id="slide">
          <option value="0">Off</option>
          <option value="1">Every minute</option>
          <option value="15">Every 15 minutes</option>
          <option value="60">Every hour</option>
          <option value="720">Every 12 hours</option>
          <option value="1440">Every day</option>
        </select>
      </div>
    </div>
  </div>

  <div class="bar">
    <h2>Pictures on the TV <span id="count" class="badge"></span></h2>
    <div class="opts">
      <label><input type="checkbox" id="crop" checked> Crop to fill the screen</label>
      <label><input type="checkbox" id="showit" checked> Show after adding</label>
      <button class="btn" id="add">Add pictures</button>
      <input type="file" id="file" accept="image/*" multiple hidden>
    </div>
  </div>
  <div class="drop" id="drop">Drop pictures anywhere on this page to send them to the TV</div>
  <ul class="grid" id="grid"></ul>
</main>

<script>
const $ = id => document.getElementById(id);
let state = null, busy = false;

function say(text, err) { $('msg').textContent = text || ''; $('msg').className = err ? 'err' : ''; }

async function api(path, body, raw) {
  const opt = body === undefined ? {} : {
    method: 'POST', headers: {'X-Frame-App': '1'}, body: raw ? body : JSON.stringify(body) };
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'Something went wrong');
  return j;
}

async function refresh(quiet) {
  try {
    state = await api('/api/state');
    render();
    if (!quiet) say('');
  } catch (e) { say(e.message, true); }
}

async function act(path, body, done) {
  if (busy) return;
  busy = true; say('Working…');
  try { await api(path, body); await refresh(true); say(done); }
  catch (e) { say(e.message, true); }
  busy = false;
}

function render() {
  const s = state.status, items = state.items;
  $('mode').textContent = state.mode === 'demo' ? 'Demo: pretend TV' : 'Connected to your TV';
  $('art').setAttribute('aria-checked', s.artmode);
  $('bright').value = s.brightness; $('bright-v').textContent = s.brightness;
  if (![...$('slide').options].some(o => +o.value === s.slideshow)) {
    $('slide').add(new Option('Every ' + s.slideshow + ' minutes', s.slideshow));
  }
  $('slide').value = s.slideshow;
  $('count').textContent = items.length;

  const scr = $('screen');
  scr.replaceChildren();
  if (!s.artmode) {
    scr.append(Object.assign(document.createElement('p'), {textContent: 'Art Mode is off. The TV is showing regular TV.'}));
  } else if (!s.current) {
    scr.append(Object.assign(document.createElement('p'), {textContent: 'No picture selected.'}));
  } else {
    const img = new Image();
    img.src = '/api/thumb/' + encodeURIComponent(s.current);
    img.alt = 'Picture now on the TV';
    img.style.filter = 'brightness(' + (0.5 + s.brightness * 0.05) + ')';
    img.onerror = () => { scr.replaceChildren(Object.assign(document.createElement('p'),
      {textContent: 'The TV is showing ' + s.current + ' (no preview available).'})); };
    scr.append(img);
  }

  const grid = $('grid');
  grid.replaceChildren();
  if (!items.length) {
    grid.append(Object.assign(document.createElement('li'), {className: 'empty', textContent: 'No pictures yet. Add some above.'}));
  }
  for (const it of items) {
    const li = document.createElement('li');
    li.className = 'card' + (it.id === s.current ? ' current' : '');
    const pick = document.createElement('button');
    pick.className = 'pick'; pick.title = 'Show on the TV';
    const img = new Image(); img.loading = 'lazy';
    img.src = '/api/thumb/' + encodeURIComponent(it.id); img.alt = 'Show picture ' + it.id + ' on the TV';
    pick.append(img);
    pick.onclick = () => act('/api/show', {id: it.id}, 'Now showing on the TV.');
    const meta = document.createElement('div'); meta.className = 'meta';
    const label = document.createElement(it.id === s.current ? 'strong' : 'span');
    label.textContent = it.id === s.current ? 'On the TV now' : (it.date || it.id);
    const del = document.createElement('button');
    del.className = 'del'; del.textContent = 'Delete'; del.setAttribute('aria-label', 'Delete picture ' + it.id);
    del.onclick = () => { if (confirm('Delete this picture from the TV?')) act('/api/delete', {ids: [it.id]}, 'Picture deleted.'); };
    meta.append(label, del);
    li.append(pick, meta);
    grid.append(li);
  }
}

async function upload(files) {
  files = [...files].filter(f => f.type.startsWith('image/') || /\.(heic|tiff?)$/i.test(f.name));
  if (!files.length || busy) return;
  busy = true;
  let ok = 0, failed = [];
  for (let i = 0; i < files.length; i++) {
    say('Sending ' + (i + 1) + ' of ' + files.length + '…');
    const last = i === files.length - 1;
    const q = '?crop=' + ($('crop').checked ? 1 : 0) + '&show=' + ($('showit').checked && last ? 1 : 0);
    try { await api('/api/upload' + q, files[i], true); ok++; }
    catch (e) { failed.push(files[i].name + ': ' + e.message); }
  }
  await refresh(true);
  busy = false;
  if (failed.length) say(ok + ' added, ' + failed.length + ' failed. ' + failed.join('; '), true);
  else say(ok === 1 ? 'Picture added.' : ok + ' pictures added.');
}

$('art').onclick = () => {
  const on = $('art').getAttribute('aria-checked') !== 'true';
  act('/api/artmode', {on}, on ? 'Art Mode is on.' : 'Art Mode is off.');
};
$('bright').oninput = () => { $('bright-v').textContent = $('bright').value; };
$('bright').onchange = () => act('/api/brightness', {value: +$('bright').value}, 'Brightness set.');
$('slide').onchange = () => act('/api/slideshow', {minutes: +$('slide').value},
  +$('slide').value ? 'Automatic change is on.' : 'Automatic change is off.');
$('add').onclick = () => $('file').click();
$('file').onchange = () => { upload($('file').files); $('file').value = ''; };

addEventListener('dragover', e => { e.preventDefault(); $('drop').classList.add('over'); });
addEventListener('dragleave', e => { if (!e.relatedTarget) $('drop').classList.remove('over'); });
addEventListener('drop', e => { e.preventDefault(); $('drop').classList.remove('over'); upload(e.dataTransfer.files); });

refresh().then(() => {
  setInterval(() => { if (!busy && !document.hidden) refresh(true); }, state && state.mode === 'demo' ? 5000 : 20000);
});
</script>
</body>
</html>
"""


def main():
    global TV
    p = argparse.ArgumentParser(description="Browser control panel for a Samsung Frame TV.")
    p.add_argument("--demo", action="store_true", help="use a pretend TV (no real TV needed)")
    p.add_argument("--ip", help="TV address (overrides the saved one)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the page automatically")
    a = p.parse_args()

    host = a.ip or frame.load_config().get("ip")
    if a.demo or not host:
        if not a.demo:
            print("No TV address saved (python frame.py setip <address>), so starting in demo mode.")
        TV = FakeTV()
    else:
        TV = RealTV(host)

    url = f"http://127.0.0.1:{a.port}"
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"Frame TV control panel ({'demo' if TV.mode == 'demo' else host}): {url}   Ctrl+C to stop")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
