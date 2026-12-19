# harness/haskap_agents/avatars.py
# Purpose: Each agent's picture, if the person gives it one (its View agent): shown in its round
#   mark beside its messages and on its chip in a group chat, in place of its first letter, its
#   color staying as the ring and its message's edge (harness.haskap_agents.colors). A picture is
#   a PNG, JPEG or WebP the person uploads, checked (its format by its content, at most MAX_BYTES,
#   at most MAX_SIDE pixels a side, so a crafted file cannot use up memory), cropped to its centre
#   square and re-encoded as a SIDE-pixel PNG with nothing else kept (no metadata, no other
#   frames), so only plain pixels are ever kept or served. It stays on this computer, with the
#   person's settings (one 0600 file per agent); it is not given to crew teammates or put in an
#   agent's export.
# Used by: harness.ui.agents_routes (GET and POST /api/agents/<id>/avatar), harness.ui.agents_page
#   (each agent's "avatar" version), harness.haskap_agents.groupchat (here: the conversation's),
#   tests/haskap_agents/test_avatars.py.

from __future__ import annotations

import hashlib
import io
import os
import re
from pathlib import Path

from harness.runtime import file_lock

MAX_BYTES = 5 * 1024 * 1024
MAX_SIDE = 6000
SIDE = 160
FORMATS = ("PNG", "JPEG", "WEBP")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")


class AvatarRefused(ValueError):
    pass


def _dir() -> Path:
    from harness.paths import config_dir

    return config_dir() / "agent-avatars"


def _path(agent_id: str) -> Path:
    if not _ID.match(str(agent_id or "")):
        raise AvatarRefused("there is no such agent")
    return _dir() / f"{agent_id}.png"


# Returns: Agent ``agent_id``'s picture as PNG bytes, or None when it has none.
def read(agent_id: str) -> bytes | None:
    try:
        return _path(agent_id).read_bytes()
    except (OSError, AvatarRefused):
        return None


# Returns: A short version of agent ``agent_id``'s picture (changes whenever it does), "" for none.
def version(agent_id: str) -> str:
    data = read(agent_id)
    return hashlib.sha256(data).hexdigest()[:12] if data else ""


# Saves ``raw`` (an uploaded image) as agent ``agent_id``'s picture: checked, centre square,
#   SIDE pixels, re-encoded as a PNG. Returns: Its version.
# Errors: AvatarRefused in plain words for a file too large, not a PNG, JPEG or WebP, too many
#   pixels, or that cannot be read; OSError.
def save(agent_id: str, raw: bytes) -> str:
    from PIL import Image, ImageOps

    path = _path(agent_id)
    if not raw:
        raise AvatarRefused("the picture is empty")
    if len(raw) > MAX_BYTES:
        raise AvatarRefused(f"a picture is at most {MAX_BYTES // (1024 * 1024)} MB")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in FORMATS:
                raise AvatarRefused("a picture is a PNG, JPEG or WebP")
            w, h = im.size
            if w > MAX_SIDE or h > MAX_SIDE or w < 1 or h < 1:
                raise AvatarRefused(f"a picture is at most {MAX_SIDE} pixels a side")
            im.seek(0)
            pic = ImageOps.exif_transpose(im).convert("RGBA")
    except AvatarRefused:
        raise
    except Exception:  # noqa: BLE001 - any file Pillow cannot read is refused in plain words
        raise AvatarRefused("the picture could not be read") from None
    side = min(pic.size)
    left, top = (pic.width - side) // 2, (pic.height - side) // 2
    pic = pic.crop((left, top, left + side, top + side)).resize((SIDE, SIDE), Image.LANCZOS)
    out = io.BytesIO()
    pic.save(out, format="PNG", optimize=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(out.getvalue())
    file_lock.replace(tmp, path)
    return version(agent_id)


# Removes agent ``agent_id``'s picture (its letter shows again). Returns: Whether it had one.
def remove(agent_id: str) -> bool:
    try:
        _path(agent_id).unlink()
        return True
    except (OSError, AvatarRefused):
        return False


# Returns: {agent id: version} of the agents among ``ids`` that have a picture.
def versions(ids) -> dict[str, str]:
    return {a: v for a in ids if (v := version(a))}
