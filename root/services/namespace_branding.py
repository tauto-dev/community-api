"""Workspace branding: display-name and logo validation.

The logo is stored as uploaded, so it is validated strictly instead of being
re-encoded (no image library is a dependency): magic bytes, a parseable header
with sane dimensions, a size cap. Anything else, SVG included, is refused.
Metadata is stripped by copying only the wanted JPEG segments / PNG chunks
(no pixel decoding): EXIF/XMP/comments/text/time never reach the stored bytes.
"""

import hashlib
import struct

LOGO_MAX_BYTES = 512 * 1024
LOGO_MAX_SIDE = 1024
DISPLAY_NAME_MAX = 64

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"
# JPEG start-of-frame markers carrying the dimensions (not DHT/JPG/DAC).
_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
# APP1 (EXIF/XMP), APP3-APP13 (IPTC/Photoshop...), APP15, COM. Kept: APP0, APP2 (ICC), APP14 (Adobe).
_JPEG_DROP = {0xE1, *range(0xE3, 0xEE), 0xEF, 0xFE}
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


class BrandingError(ValueError):
    """Invalid branding input; the message is safe to show to the user."""


def clean_display_name(raw: str | None) -> str | None:
    """Trim; empty clears (None). 1-64 chars, no control characters."""
    name = (raw or "").strip()
    if not name:
        return None
    if len(name) > DISPLAY_NAME_MAX:
        raise BrandingError(f"Workspace name must be at most {DISPLAY_NAME_MAX} characters")
    if any(not c.isprintable() for c in name):
        raise BrandingError("Workspace name must not contain control characters")
    return name


def _png_size(data: bytes) -> tuple[int, int]:
    # signature, then the IHDR chunk (length 13) must come first.
    if data[12:16] != b"IHDR" or struct.unpack(">I", data[8:12])[0] != 13:
        raise BrandingError("Unreadable PNG header")
    if not data.endswith(_PNG_IEND):
        raise BrandingError("Truncated PNG")
    return struct.unpack(">II", data[16:24])


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in _SOF:
            if i + 9 > len(data):
                break
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return w, h
        if marker == 0xDA or marker == 0xD9:  # image data before any SOF
            break
        i += 2 + struct.unpack(">H", data[i + 2 : i + 4])[0]
    raise BrandingError("Unreadable JPEG header")


def _png_strip(data: bytes) -> bytes:
    out, i = [_PNG_MAGIC], 8
    while i < len(data):
        if i + 12 > len(data):
            raise BrandingError("Truncated PNG")
        n = struct.unpack(">I", data[i : i + 4])[0]
        end = i + 12 + n
        if end > len(data):
            raise BrandingError("Truncated PNG")
        if data[i + 4 : i + 8] not in _PNG_DROP:
            out.append(data[i:end])
        i = end
    return b"".join(out)


def _jpeg_strip(data: bytes) -> bytes:
    out, i = [data[:2]], 2
    while i + 2 <= len(data):
        if data[i] != 0xFF:
            raise BrandingError("Unreadable JPEG header")
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xDA:  # scan: header and entropy-coded data are copied as is
            out.append(data[i:])
            return b"".join(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD9:  # no length field
            out.append(data[i : i + 2])
            i += 2
            continue
        if i + 4 > len(data):
            break
        end = i + 2 + struct.unpack(">H", data[i + 2 : i + 4])[0]
        if end > len(data) or end < i + 4:
            break
        if marker not in _JPEG_DROP:
            out.append(data[i:end])
        i = end
    raise BrandingError("Unreadable JPEG header")


def validate_logo(data: bytes) -> tuple[str, bytes, str]:
    """``(content_type, stripped_bytes, etag)`` for an acceptable logo, else BrandingError."""
    if not data:
        raise BrandingError("Empty file")
    if len(data) > LOGO_MAX_BYTES:
        raise BrandingError(f"Logo must be at most {LOGO_MAX_BYTES // 1024} KB")
    if data.startswith(_PNG_MAGIC) and len(data) >= 24:
        content_type, (w, h) = "image/png", _png_size(data)
        data = _png_strip(data)
    elif data.startswith(b"\xff\xd8\xff"):
        content_type, (w, h) = "image/jpeg", _jpeg_size(data)
        data = _jpeg_strip(data)
        _jpeg_size(data)  # still parseable once stripped
    else:
        raise BrandingError("Logo must be a PNG or JPEG image")
    if not (0 < w <= LOGO_MAX_SIDE and 0 < h <= LOGO_MAX_SIDE):
        raise BrandingError(f"Logo dimensions must be within {LOGO_MAX_SIDE}x{LOGO_MAX_SIDE}")
    return content_type, data, hashlib.sha256(data).hexdigest()[:32]
