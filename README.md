# frame-tv

Control a Samsung **The Frame** TV's Art Mode from your computer over the local network, using the unofficial [`samsungtvws`](https://github.com/xchwarze/samsung-tv-ws-api) API.

## Setup

```
pip install "samsungtvws[encrypted]" pillow
python frame.py discover          # find the TV
python frame.py setip 192.168.1.50
python frame.py status            # accept the "Allow" prompt on the TV the first time
```

The TV address and access token are saved next to the script (`frame_config.json`, `frame_token.txt`) and are git-ignored.

## Commands

| Command | What it does |
|---|---|
| `upload <file-or-folder> [--show] [--matte none] [--no-crop]` | Upload images (auto-cropped to 3840x2160) |
| `list` / `show <id>` / `random` | Browse and display uploaded art |
| `art on` / `art off` | Toggle Art Mode |
| `brightness <n>` | Art Mode brightness |
| `slideshow <minutes>` | TV's built-in rotation of your photos (`0` = off) |
| `rotate <folder> --minutes 30` | This PC uploads a new image on a timer, deleting the previous one |
| `mattes` / `matte <id> <style>` | List or change mattes |
| `delete <id>...` / `delete --all` | Remove uploaded images |
| `power` / `key KEY_HOME` / `browser <url>` | Remote-control extras |

## Troubleshooting

Some firmware updates (notably on 2024 models) break parts of the Art API. If uploads fail, try the community fork:

```
pip install git+https://github.com/NickWaterton/samsung-tv-ws-api.git
```
