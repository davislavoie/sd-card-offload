#!/usr/bin/env python3
"""Settings from ~/.config/sd-offload/config.toml (config.example.toml explains them).

    config.py                  check the settings
    config.py photos.dest      print one
"""
import os, sys
from pathlib import Path

FILE = Path(os.environ.get("SD_OFFLOAD_CONFIG") or Path.home() / ".config/sd-offload/config.toml")
DEFAULTS = {
    "photos": {"dest": "", "camera": "", "require_mount": ""},
    "immich": {"url": "http://localhost:2283/api", "library": "", "library_name": "", "inside": "", "cameras_inside": "",
               "trash_phone_copies": False, "album": ""},
    "extras": {"studio": "", "edits_library": "", "edits_dir": "", "edits_inside": "", "geotag": ""},
}
PATHS = ("photos.dest", "photos.require_mount", "extras.edits_dir", "extras.geotag")
SLASH = ("immich.inside", "immich.cameras_inside", "extras.edits_inside", "extras.studio")       # used as the start of a longer path


def load(file):
    """All settings as {"photos.dest": value, ...}. ValueError says what is wrong."""
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11 or newer is needed")
    import tomllib
    try:
        given = tomllib.loads(Path(file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{file} is missing: copy config.example.toml there and change it") from None
    except (OSError, ValueError) as e:
        raise ValueError(f"{file}: {e}") from None
    s = {f"{part}.{key}": value for part, keys in DEFAULTS.items() for key, value in keys.items()}
    for part, keys in given.items():
        for key, value in keys.items() if isinstance(keys, dict) else [("", keys)]:
            name = f"{part}.{key}".rstrip(".")
            if name not in s:
                raise ValueError(f"{file}: unknown setting {name}")
            if type(value) is not type(s[name]):
                raise ValueError(f"{file}: {name} must be {'true or false' if isinstance(s[name], bool) else 'text in quotes'}")
            s[name] = value
    for name in PATHS:
        s[name] = os.path.expanduser(s[name])
        if s[name] and not s[name].startswith("/"):
            raise ValueError(f"{file}: {name} must be a full path")
    for name in SLASH:
        s[name] = s[name] and s[name].rstrip("/") + "/"
    s["immich.url"] = s["immich.url"].rstrip("/")
    needed = ["photos.dest", "photos.camera"]
    if s["immich.library"]:
        needed += ["immich.library_name", "immich.inside"]
    if s["extras.edits_library"]:
        needed += ["extras.edits_dir", "extras.edits_inside"]
    for name in needed:
        if not s[name]:
            raise ValueError(f"{file}: {name} is empty")
    return s


try:
    SETTINGS = load(FILE)
except ValueError as e:
    print(e, file=sys.stderr)
    sys.exit(2)                 # not 1: notify.py then knows that nothing was reported yet


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(SETTINGS[sys.argv[1]])
    else:
        print(f"{FILE} is fine")
