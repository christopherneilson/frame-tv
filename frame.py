#!/usr/bin/env python3
"""
frame.py - control a Samsung "The Frame" TV over your home network.

Uses the unofficial local API (samsungtvws). The TV must be on (or in Art Mode)
and on the same network as this computer.

First run: the TV shows an "Allow this device?" prompt - accept it with the remote.
The access token is then saved next to this script, so you only do it once.

Examples:
    python frame.py discover                 # find the TV on your network
    python frame.py setip 192.168.1.50       # remember its address
    python frame.py status                   # art mode on/off, current art, brightness
    python frame.py upload photo.jpg --show  # upload a picture and display it
    python frame.py upload C:\\Pictures\\Art   # upload a whole folder
    python frame.py list                     # your uploaded pictures
    python frame.py show MY_F0003            # display a picture by its id
    python frame.py random                   # display a random uploaded picture
    python frame.py art on | off             # switch Art Mode
    python frame.py brightness 5             # Art Mode brightness (1-10 on most models)
    python frame.py slideshow 60             # TV rotates your photos every 60 min (0 = off)
    python frame.py rotate C:\\Pictures\\Art --minutes 30   # this PC rotates a folder
    python frame.py delete MY_F0003          # delete uploaded picture(s)
    python frame.py delete --all             # delete ALL your uploaded pictures
    python frame.py mattes                   # list matte (frame border) styles
    python frame.py power                    # press the power button
    python frame.py key KEY_VOLUP            # press any remote key
    python frame.py browser https://example.com  # open a web page on the TV
"""

import argparse
import io
import json
import random
import socket
import sys
import time
import urllib.request
from pathlib import Path

try:
    from samsungtvws import SamsungTVWS
except ImportError:
    sys.exit('Missing library. Run:  pip install "samsungtvws[encrypted]" pillow')

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "frame_config.json"
TOKEN = HERE / "frame_token.txt"
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".heic", ".tif", ".tiff"}
MY_PHOTOS = "MY-C0002"  # Art Mode category for user uploads
TV_SIZE = (3840, 2160)


# ---------- config / connection ----------

def load_config():
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2))


def get_tv(args):
    host = args.ip or load_config().get("ip")
    if not host:
        sys.exit("No TV address set. Run:  python frame.py discover   then   python frame.py setip <address>")
    return SamsungTVWS(host=host, port=8002, token_file=str(TOKEN), timeout=10, name="FramePC")


# ---------- discovery ----------

def discover(timeout=4):
    """SSDP search for Samsung TVs, then check which ones are Frames."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\nMX: 2\r\n'
        "ST: urn:samsung.com:device:RemoteControlReceiver:1\r\n\r\n"
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(timeout)
    sock.sendto(msg, ("239.255.255.250", 1900))
    found = set()
    end = time.time() + timeout
    try:
        while time.time() < end:
            _, (ip, _) = sock.recvfrom(4096)
            found.add(ip)
    except socket.timeout:
        pass
    finally:
        sock.close()

    if not found:
        print("No Samsung TVs answered. Make sure the TV is on and on the same Wi-Fi/network.")
        print("You can also find its IP on the TV: Settings > General > Network > Network Status.")
        return
    for ip in sorted(found):
        try:
            with urllib.request.urlopen(f"http://{ip}:8001/api/v2/", timeout=4) as r:
                dev = json.load(r).get("device", {})
            frame = "YES" if str(dev.get("FrameTVSupport")).lower() == "true" else "no"
            print(f"{ip:16} {dev.get('name', '?'):30} model={dev.get('modelName', '?'):18} Frame={frame}")
        except Exception:
            print(f"{ip:16} (Samsung TV, details unavailable)")
    print("\nSave it with:  python frame.py setip <address>")


# ---------- image prep ----------

def prepare_image(path, crop=True):
    """Return (bytes, type). Resizes/crops to 16:9 4K and converts to JPEG."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        data = Path(path).read_bytes()
        ext = Path(path).suffix.lower()
        return data, "png" if ext == ".png" else "jpg"

    img = Image.open(path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    if crop:
        img = ImageOps.fit(img, TV_SIZE, Image.LANCZOS)
    else:
        img.thumbnail(TV_SIZE, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue(), "jpg"


def image_files(target):
    p = Path(target)
    if p.is_dir():
        return sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_TYPES)
    if p.is_file():
        return [p]
    sys.exit(f"Not found: {target}")


def upload_one(art, path, matte, crop):
    data, ftype = prepare_image(path, crop)
    cid = art.upload(data, file_type=ftype, matte=matte, portrait_matte=matte)
    print(f"uploaded {path.name} -> {cid}")
    return cid


def my_photos(art):
    items = art.available(MY_PHOTOS) or []
    return [i for i in items if i.get("content_id", "").startswith("MY")]


# ---------- commands ----------

def cmd_status(tv, a):
    art = tv.art()
    print("Art Mode supported:", art.supported())
    print("Art Mode:", art.get_artmode())
    try:
        print("Current:", json.dumps(art.get_current(), indent=2))
    except Exception as e:
        print("Current: (unavailable)", e)
    try:
        print("Brightness:", art.get_brightness())
    except Exception:
        pass
    try:
        print("Slideshow:", art.get_slideshow_status())
    except Exception:
        pass


def cmd_list(tv, a):
    items = my_photos(tv.art()) if not a.all else tv.art().available()
    for i in items:
        print(f"{i.get('content_id'):14} {i.get('width', '')}x{i.get('height', '')}  "
              f"matte={i.get('matte_id', '')}  {i.get('image_date', '')}")
    print(f"{len(items)} item(s)")


def cmd_upload(tv, a):
    art = tv.art()
    last = None
    for f in image_files(a.path):
        last = upload_one(art, f, a.matte, not a.no_crop)
    if a.show and last:
        art.select_image(last, show=True)
        print("showing", last)


def cmd_show(tv, a):
    tv.art().select_image(a.content_id, show=True)
    print("showing", a.content_id)


def cmd_random(tv, a):
    items = my_photos(tv.art())
    if not items:
        sys.exit("No uploaded pictures yet.")
    cid = random.choice(items)["content_id"]
    tv.art().select_image(cid, show=True)
    print("showing", cid)


def cmd_delete(tv, a):
    art = tv.art()
    ids = [i["content_id"] for i in my_photos(art)] if a.all else a.content_ids
    if not ids:
        sys.exit("Nothing to delete.")
    if a.all and input(f"Delete all {len(ids)} uploaded pictures from the TV? [y/N] ").lower() != "y":
        return
    art.delete_list(ids)
    print("deleted", len(ids))


def cmd_art(tv, a):
    tv.art().set_artmode(a.state == "on")
    print("Art Mode", a.state)


def cmd_brightness(tv, a):
    tv.art().set_brightness(a.value)
    print("brightness", a.value)


def cmd_slideshow(tv, a):
    # duration in minutes, 0 = off; type True = shuffle
    tv.art().set_slideshow_status(duration=a.minutes, type=not a.in_order, category=2)
    print("slideshow off" if a.minutes == 0 else f"slideshow every {a.minutes} min")


def cmd_rotate(tv, a):
    """Upload a picture from a folder every N minutes, show it, delete the previous one."""
    files = image_files(a.folder)
    if not files:
        sys.exit("No images in that folder.")
    print(f"Rotating {len(files)} images every {a.minutes} min. Ctrl+C to stop.")
    prev = None
    while True:
        order = files[:]
        if not a.in_order:
            random.shuffle(order)
        for f in order:
            try:
                art = get_tv(a).art()
                cid = upload_one(art, f, a.matte, not a.no_crop)
                art.select_image(cid, show=True)
                if prev and not a.keep:
                    art.delete_list([prev])
                prev = cid
            except Exception as e:
                print(f"  failed ({e}); TV may be off - will retry next round")
            time.sleep(a.minutes * 60)
        files = image_files(a.folder)  # pick up new files


def cmd_mattes(tv, a):
    print(json.dumps(tv.art().get_matte_list(), indent=2))


def cmd_matte(tv, a):
    tv.art().change_matte(a.content_id, a.matte)
    print("matte set")


def cmd_power(tv, a):
    tv.shortcuts().power()


def cmd_key(tv, a):
    tv.send_key(a.key)


def cmd_browser(tv, a):
    tv.open_browser(a.url)


# ---------- CLI ----------

def main():
    p = argparse.ArgumentParser(description="Control a Samsung Frame TV.")
    p.add_argument("--ip", help="TV address (overrides saved one)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("discover", help="find Samsung TVs on the network")
    s = sub.add_parser("setip", help="save the TV's address"); s.add_argument("address")
    sub.add_parser("status", help="show Art Mode state")
    s = sub.add_parser("list", help="list uploaded pictures"); s.add_argument("--all", action="store_true", help="include Samsung art")

    def img_opts(s):
        s.add_argument("--matte", default="none", help="e.g. none, shadowbox_polar, modern_apricot (see 'mattes')")
        s.add_argument("--no-crop", action="store_true", help="fit instead of crop-to-fill 16:9")

    s = sub.add_parser("upload", help="upload an image or folder"); s.add_argument("path"); img_opts(s)
    s.add_argument("--show", action="store_true", help="display the (last) uploaded image")
    s = sub.add_parser("show", help="display a picture by id"); s.add_argument("content_id")
    sub.add_parser("random", help="display a random uploaded picture")
    s = sub.add_parser("delete", help="delete uploaded pictures"); s.add_argument("content_ids", nargs="*")
    s.add_argument("--all", action="store_true")
    s = sub.add_parser("art", help="Art Mode on/off"); s.add_argument("state", choices=["on", "off"])
    s = sub.add_parser("brightness", help="Art Mode brightness"); s.add_argument("value", type=int)
    s = sub.add_parser("slideshow", help="TV's built-in rotation of your photos"); s.add_argument("minutes", type=int)
    s.add_argument("--in-order", action="store_true")
    s = sub.add_parser("rotate", help="rotate a local folder from this PC"); s.add_argument("folder"); img_opts(s)
    s.add_argument("--minutes", type=float, default=60)
    s.add_argument("--in-order", action="store_true")
    s.add_argument("--keep", action="store_true", help="don't delete previous picture from the TV")
    sub.add_parser("mattes", help="list matte styles")
    s = sub.add_parser("matte", help="change a picture's matte"); s.add_argument("content_id"); s.add_argument("matte")
    sub.add_parser("power", help="press power")
    s = sub.add_parser("key", help="send a remote key, e.g. KEY_HOME"); s.add_argument("key")
    s = sub.add_parser("browser", help="open a URL in the TV browser"); s.add_argument("url")

    a = p.parse_args()

    if a.cmd == "discover":
        return discover()
    if a.cmd == "setip":
        cfg = load_config(); cfg["ip"] = a.address; save_config(cfg)
        return print("saved", a.address)
    if a.cmd == "rotate":
        return cmd_rotate(None, a)

    tv = get_tv(a)
    try:
        globals()["cmd_" + a.cmd](tv, a)
    except Exception as e:
        sys.exit(f"Error: {e}\n(Is the TV on, and did you accept the 'Allow' prompt on screen?)")


if __name__ == "__main__":
    main()
