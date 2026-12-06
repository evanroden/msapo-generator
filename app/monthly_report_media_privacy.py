"""Remove authoring metadata from pictures inside a finished report package.

A generated report can carry pictures kept from an installed design, a source
report or an approved logo. Their EXIF, XMP, IPTC and comment records can name
the original author, software or device. This module strips those records from
the export derivative only:

* decoded pixels, dimensions, colour profiles (ICC), JFIF density, PNG pHYs and
  the display orientation stay the same; no picture is re-encoded;
* source originals, the design store and saved asset records are not touched;
* anything that is not a recognised JPEG, PNG, GIF or WebP container (XML parts,
  TIFF, BMP, EMF/WMF, malformed data) passes through unchanged.

When a JPEG or PNG declares a non-default orientation, a minimal EXIF record
holding only that orientation is kept so the picture still displays upright.

The separate transparency export pass below has a narrower, explicit support
contract. It clears hidden RGB only in bounded, static 8-bit RGBA PNGs; it does
not change the pixel-preserving contract of the metadata-only functions.
"""
from __future__ import annotations

from app.image_open import open_image
from contextlib import ExitStack
import shutil
import struct
import tempfile
import zlib
from io import BytesIO
from zipfile import BadZipFile, ZipFile, ZipInfo

_ORIENTATION_TAG = 0x0112
_EXIF_PREFIX = b"Exif\x00\x00"

# JPEG application segments that affect decoding or colour are kept. Everything
# else in APP0-APP15 and every COM segment is authoring/device metadata.
_JPEG_KEEP_APP = {
    0xE0: (b"JFIF\x00", b"AVI1"),   # JFIF density / Motion-JPEG layout
    0xE2: (b"ICC_PROFILE\x00",),    # colour profile
    0xEE: (b"Adobe",),              # colour transform flag used by decoders
}
_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf"}
_GIF_XMP = b"XMP DataXMP"
_MAX_TRANSPARENT_PNG_BYTES = 30 * 1024 * 1024
_MAX_TRANSPARENT_PNG_PIXELS = 4_000_000
_MAX_TRANSPARENT_PNG_CHUNKS = 1024


def _supported_rgba_png_chunks(raw: bytes):
    """Validated chunks for the narrow transparency path, otherwise None."""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) > _MAX_TRANSPARENT_PNG_BYTES:
        return None
    # Unsupported colour/depth/size can be rejected from IHDR without
    # retaining thousands of IDAT slices from a large opaque photograph.
    if len(raw) < 33 or raw[8:16] != b"\x00\x00\x00\x0dIHDR":
        return None
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", raw[16:29])
    if (not width or not height or width * height > _MAX_TRANSPARENT_PNG_PIXELS
            or (depth, colour, compression, filtering, interlace) != (8, 6, 0, 0, 0)):
        return None
    chunks, pos = [], 8
    while pos + 12 <= len(raw):
        if len(chunks) >= _MAX_TRANSPARENT_PNG_CHUNKS:
            return None
        length = int.from_bytes(raw[pos:pos + 4], "big")
        end = pos + 12 + length
        if end > len(raw):
            return None
        kind, data = raw[pos + 4:pos + 8], raw[pos + 8:pos + 8 + length]
        if zlib.crc32(kind + data) & 0xFFFFFFFF != int.from_bytes(raw[end - 4:end], "big"):
            return None
        chunks.append((kind, data, raw[pos:end]))
        pos = end
        if kind == b"IEND":
            break
    if (pos != len(raw) or not chunks or chunks[0][0] != b"IHDR"
            or len(chunks[0][1]) != 13 or chunks[-1][:2] != (b"IEND", b"")
            or sum(kind == b"IHDR" for kind, _, _ in chunks) != 1
            or any(kind in (b"acTL", b"fcTL", b"fdAT", b"tRNS") for kind, _, _ in chunks)):
        return None
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    if (not width or not height or width * height > _MAX_TRANSPARENT_PNG_PIXELS
            or (depth, colour, compression, filtering, interlace) != (8, 6, 0, 0, 0)):
        return None
    ids = [index for index, (kind, _, _) in enumerate(chunks) if kind == b"IDAT"]
    if not ids or ids != list(range(ids[0], ids[-1] + 1)):
        return None
    return chunks


def supports_transparent_png_sanitization(raw: bytes) -> bool:
    """Whether this input has the supported transparency container/size.

    Supported: static, non-interlaced RGBA PNG, 8 bits/channel, at most 4M
    pixels, 30 MiB compressed and 1024 chunks. Palette/gray-alpha/16-bit/interlaced/APNG,
    other formats and malformed containers are unsupported and unchanged.
    This identifies support, not a claim that arbitrary IDAT data decodes.
    """
    return _supported_rgba_png_chunks(raw) is not None


def clear_transparent_png_rgb(raw: bytes) -> bytes:
    """Clear alpha-zero RGB in a supported PNG export derivative only.

    Pillow handles the existing PNG codec; no custom scanline decoder or
    colour/orientation conversion is used. Only newly encoded IDAT chunks
    replace old IDAT chunks. IHDR, ICC, eXIf, pHYs and all other original
    chunks remain exact. Unsupported or undecodable data passes unchanged.
    """
    chunks = _supported_rgba_png_chunks(raw)
    if chunks is None:
        return raw
    from PIL import Image, ImageStat
    try:
        with open_image(BytesIO(raw), formats=("PNG",)) as image:
            if image.mode != "RGBA" or getattr(image, "n_frames", 1) != 1:
                return raw
            hidden = image.getchannel("A").point([255] + [0] * 255)
            if not hidden.getbbox() or not any(high for _, high in ImageStat.Stat(image, hidden).extrema[:3]):
                return raw
            image.paste((0, 0, 0, 0), mask=hidden)
            output = BytesIO()
            image.save(output, "PNG")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return raw
    encoded = _supported_rgba_png_chunks(output.getvalue())
    if encoded is None or encoded[0][1] != chunks[0][1]:
        return raw
    replacement = b"".join(chunk for kind, _, chunk in encoded if kind == b"IDAT")
    result, inserted = bytearray(raw[:8]), False
    for kind, _, chunk in chunks:
        if kind != b"IDAT":
            result += chunk
        elif not inserted:
            result += replacement
            inserted = True
    return bytes(result)


def _orientation(tiff: bytes) -> int:
    """Return the IFD0 orientation from a TIFF-structured EXIF block, or 1."""
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return 1
    order = "<" if tiff[:2] == b"II" else ">"
    try:
        offset = struct.unpack(order + "I", tiff[4:8])[0]
        (count,) = struct.unpack(order + "H", tiff[offset:offset + 2])
        for index in range(count):
            entry = tiff[offset + 2 + 12 * index:offset + 14 + 12 * index]
            if len(entry) < 12:
                return 1
            tag, kind, number = struct.unpack(order + "HHI", entry[:8])
            if tag == _ORIENTATION_TAG and kind == 3 and number == 1:
                value = struct.unpack(order + "H", entry[8:10])[0]
                return value if 1 <= value <= 8 else 1
    except struct.error:
        return 1
    return 1


def _orientation_tiff(value: int) -> bytes:
    """A TIFF block with one IFD0 entry: Orientation (SHORT, 1 value)."""
    return (b"MM\x00\x2a\x00\x00\x00\x08" + struct.pack(">H", 1)
            + struct.pack(">HHIHH", _ORIENTATION_TAG, 3, 1, value, 0)
            + b"\x00\x00\x00\x00")


def _jpeg_segment_kept(marker: int, payload: bytes) -> bool:
    if marker == 0xFE:
        return False  # COM
    if 0xE0 <= marker <= 0xEF:
        return payload.startswith(_JPEG_KEEP_APP.get(marker, ()))
    return True


def _strip_jpeg(raw: bytes) -> bytes:
    if not raw.startswith(b"\xff\xd8"):
        return raw
    out = bytearray(b"\xff\xd8")
    pos, size, orientation, after_app0 = 2, len(raw), 1, None
    in_scan = False
    while pos < size:
        if in_scan:
            # Entropy-coded data: 0xFF is followed by 0x00 (stuffing), a
            # restart marker or fill bytes; anything else is a real marker.
            mark = raw.find(b"\xff", pos)
            while mark != -1 and mark + 1 < size and (
                    raw[mark + 1] == 0x00 or 0xD0 <= raw[mark + 1] <= 0xD7 or raw[mark + 1] == 0xFF):
                mark = raw.find(b"\xff", mark + 2 if raw[mark + 1] != 0xFF else mark + 1)
            if mark == -1 or mark + 1 >= size:
                return raw  # no end of image: leave unusual data unchanged
            out += raw[pos:mark]
            pos = mark
            in_scan = False
            continue
        if raw[pos] != 0xFF:
            return raw
        while pos < size and raw[pos] == 0xFF:
            pos += 1
        if pos >= size:
            return raw
        marker = raw[pos]
        pos += 1
        if marker == 0xD9:  # end of the primary image; later data is dropped
            out += b"\xff\xd9"
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            out += bytes((0xFF, marker))
            continue
        if pos + 2 > size:
            return raw
        length = int.from_bytes(raw[pos:pos + 2], "big")
        if length < 2 or pos + length > size:
            return raw
        payload = raw[pos + 2:pos + length]
        segment = bytes((0xFF, marker)) + raw[pos:pos + length]
        pos += length
        if marker == 0xE1 and payload.startswith(_EXIF_PREFIX):
            orientation = _orientation(payload[len(_EXIF_PREFIX):]) if orientation == 1 else orientation
        if _jpeg_segment_kept(marker, payload):
            out += segment
            if marker == 0xE0 and after_app0 is None and len(out) == 2 + len(segment):
                after_app0 = len(out)
        if marker == 0xDA:
            in_scan = True
    else:
        return raw  # data ended before an end-of-image marker
    if orientation != 1:
        record = _EXIF_PREFIX + _orientation_tiff(orientation)
        at = after_app0 or 2
        out[at:at] = b"\xff\xe1" + struct.pack(">H", len(record) + 2) + record
    return bytes(out)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _strip_png(raw: bytes) -> bytes:
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw
    # An unchanged PNG is common. Verify the same chunk boundaries before
    # deciding it is unchanged, without building a second full image copy.
    scan, size = 8, len(raw)
    while scan < size:
        if scan + 12 > size:
            return raw
        length = struct.unpack(">I", raw[scan:scan + 4])[0]
        kind = raw[scan + 4:scan + 8]
        end = scan + 12 + length
        if end > size:
            return raw
        if kind in _PNG_DROP:
            break
        if kind == b"IEND":
            if end == size:
                return raw
            break  # The existing rewrite removes bytes after IEND.
        scan = end
    else:
        return raw
    out, pos, size = bytearray(raw[:8]), 8, len(raw)
    while pos < size:
        if pos + 12 > size:
            return raw
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        kind = raw[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > size:
            return raw
        data = raw[pos + 8:pos + 8 + length]
        if kind == b"eXIf":
            tiff = data[len(_EXIF_PREFIX):] if data.startswith(_EXIF_PREFIX) else data
            value = _orientation(tiff)
            if value != 1:
                out += _png_chunk(b"eXIf", _orientation_tiff(value))
        elif kind not in _PNG_DROP:
            out += raw[pos:end]
        pos = end
        if kind == b"IEND":
            return bytes(out)
    return raw


def _gif_sub_blocks(raw: bytes, pos: int) -> int:
    """Return the offset just after a GIF data sub-block sequence."""
    while True:
        if pos >= len(raw):
            raise ValueError("truncated GIF")
        length = raw[pos]
        pos += 1 + length
        if length == 0:
            return pos


def _strip_gif(raw: bytes) -> bytes:
    if not raw.startswith((b"GIF87a", b"GIF89a")) or len(raw) < 13:
        return raw
    try:
        pos = 13
        if raw[10] & 0x80:
            pos += 3 * (2 << (raw[10] & 0x07))
        out = bytearray(raw[:pos])
        while pos < len(raw):
            block = raw[pos]
            if block == 0x3B:  # trailer
                out += raw[pos:pos + 1]
                return bytes(out)
            if block == 0x21:  # extension
                label = raw[pos + 1]
                end = _gif_sub_blocks(raw, pos + 2)
                application = raw[pos + 3:pos + 14] if label == 0xFF else b""
                if label != 0xFE and application != _GIF_XMP:
                    out += raw[pos:end]
                pos = end
            elif block == 0x2C:  # image descriptor (+ local colour table) + LZW data
                flags = raw[pos + 9]
                start = pos
                pos += 10
                if flags & 0x80:
                    pos += 3 * (2 << (flags & 0x07))
                pos = _gif_sub_blocks(raw, pos + 1)
                out += raw[start:pos]
            else:
                return raw
    except (IndexError, ValueError):
        return raw
    return raw


def _strip_webp(raw: bytes) -> bytes:
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return raw
    chunks, pos, size, removed = [], 12, len(raw), False
    while pos < size:
        if pos + 8 > size:
            return raw
        kind = raw[pos:pos + 4]
        length = struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        end = pos + 8 + length + (length & 1)
        if end > size:
            return raw
        if kind in (b"EXIF", b"XMP "):
            removed = True
        else:
            chunks.append(bytearray(raw[pos:end]))
        pos = end
    if not removed:
        return raw
    for chunk in chunks:
        if chunk[:4] == b"VP8X" and len(chunk) >= 9:
            chunk[8] &= ~0x0C & 0xFF  # clear the EXIF and XMP presence flags
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def strip_image_metadata(raw: bytes) -> bytes:
    """Return the picture without authoring metadata, or the input unchanged."""
    if raw.startswith(b"\xff\xd8"):
        return _strip_jpeg(raw)
    if raw.startswith(b"\x89PNG"):
        return _strip_png(raw)
    if raw.startswith(b"GIF8"):
        return _strip_gif(raw)
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return _strip_webp(raw)
    return raw


def sanitize_package_media(package: bytes) -> bytes:
    """Strip picture metadata in a DOCX/ZIP package; other parts are untouched.

    Entry order, names, timestamps and compression are preserved. When no
    picture carries removable metadata, or the bytes are not a ZIP package,
    the original bytes are returned as-is.
    """
    return _transform_package_media(package, strip_image_metadata)


def sanitize_package_transparency(package: bytes) -> bytes:
    """Clear hidden RGB only for supported PNG entries in an export copy.

    See supports_transparent_png_sanitization for the intentionally narrow
    format/size contract. Unsupported images remain unchanged, not certified.
    Saved source packages and assets are never written by this operation.
    """
    return _transform_package_media(package, clear_transparent_png_rgb)


def _drain(stream, count=None):
    """Read bounded chunks through EOF so ZIP integrity checks still run."""
    while count is None or count:
        chunk = stream.read(1024 * 1024 if count is None else min(count, 1024 * 1024))
        if not chunk:
            return count is None or count == 0
        if count is not None:
            count -= len(chunk)
    return True


def _streamed_unchanged(source, info, transform):
    """Prove the two common no-change cases without loading a whole image."""
    if transform is clear_transparent_png_rgb:
        with source.open(info) as stream:
            head = stream.read(33)
            unsupported = (info.file_size > _MAX_TRANSPARENT_PNG_BYTES or len(head) < 33
                           or head[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
            if not unsupported:
                width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", head[16:29])
                unsupported = (not width or not height or width * height > _MAX_TRANSPARENT_PNG_PIXELS
                               or (depth, colour, compression, filtering, interlace) != (8, 6, 0, 0, 0))
            if unsupported:
                _drain(stream)
                return True
        return False
    if transform is not strip_image_metadata:
        return False
    with source.open(info) as stream:
        head = stream.read(12)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            if not (head.startswith(b"\xff\xd8") or head.startswith(b"GIF8")
                    or head.startswith(b"RIFF") and head[8:12] == b"WEBP"):
                _drain(stream)
                return True
            return False
        stream.seek(8)
        offset = 8
        while offset < info.file_size:
            header = stream.read(8)
            if len(header) != 8:
                return False
            length = struct.unpack(">I", header[:4])[0]
            kind = header[4:]
            end = offset + 12 + length
            if end > info.file_size or kind in _PNG_DROP:
                return False
            if not _drain(stream, length + 4):
                return False
            offset = end
            if kind == b"IEND":
                if offset != info.file_size:
                    return False
                _drain(stream)  # Complete the member and its ZIP CRC check.
                return True
    return False


def _check_transform_headroom(source, info, transform):
    """Refuse before allocating a potentially large privacy rewrite."""
    from app.monthly_report_render_jobs import memory_headroom
    available = memory_headroom()
    if available is None:
        available = 256 * 1024 * 1024
    required = 64 * 1024 * 1024 + 4 * info.file_size
    if transform is clear_transparent_png_rgb:
        with source.open(info) as stream:
            head = stream.read(33)
        if len(head) == 33 and head[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
            width, height = struct.unpack(">II", head[16:24])
            required += 16 * width * height
    if available < required:
        raise ValueError("Not enough free memory to prepare this report's pictures safely. "
                         "The original and saved report are unchanged; retry or use a smaller import copy.")


def _transform_package_media(package: bytes, transform) -> bytes:
    try:
        return _transform_package_media_with_scratch(package, transform)
    except OSError as exc:
        raise ValueError("The report pictures could not be prepared safely in temporary storage. "
                         "Your original and saved work are unchanged; retry when space is available.") from exc


def _transform_package_media_with_scratch(package: bytes, transform) -> bytes:
    try:
        source = ZipFile(BytesIO(package))
    except BadZipFile:
        return package
    with source, ExitStack() as temporary:
        infos = source.infolist()
        changes = {}
        for index, info in enumerate(infos):
            if info.is_dir():
                continue
            if _streamed_unchanged(source, info, transform):
                continue
            _check_transform_headroom(source, info, transform)
            data = source.read(info)
            clean = transform(data)
            if clean != data:
                staged = temporary.enter_context(tempfile.TemporaryFile(mode="w+b"))
                staged.write(clean)
                staged.seek(0)
                changes[index] = staged
            del data, clean
        if not changes:
            return package
        output = temporary.enter_context(tempfile.TemporaryFile(mode="w+b"))
        with ZipFile(output, "w") as target:
            for index, info in enumerate(infos):
                entry = ZipInfo(info.filename, info.date_time)
                entry.compress_type = info.compress_type
                entry.create_system = info.create_system
                entry.external_attr = info.external_attr
                with target.open(entry, "w") as destination:
                    if index in changes:
                        shutil.copyfileobj(changes[index], destination, 1024 * 1024)
                    else:
                        with source.open(info) as original:
                            shutil.copyfileobj(original, destination, 1024 * 1024)
        output.seek(0)
        return output.read()
