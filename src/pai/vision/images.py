"""Which kind of image a byte string really is. The file name and the staged media type are not trusted."""
from __future__ import annotations

from typing import Optional


def sniff_image_type(data: bytes) -> Optional[str]:
    """`image/png|jpeg|webp|gif` from the first bytes, or None when it is anything else."""
    head = bytes(data[:12])
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None
