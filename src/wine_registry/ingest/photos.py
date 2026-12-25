"""One photo: its hashes, when it was taken, and an upright copy without metadata for the model to read.

The raw bytes are kept as they came, with the place where the photo was taken if the camera stored one, and a sync sends
them like that to the owner's private dataset. Whoever reads it is given the copy, which holds pixels and nothing else.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import threading
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pillow_heif
from PIL import ExifTags, Image, ImageOps

from .. import settings
from ..lake import Lake

pillow_heif.register_heif_opener()

_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
ASSISTANT_TYPE = "image/webp"  # half the size of a JPEG that reads as well
_WHOLE: dict[str, float] = {"left": 0, "top": 0, "right": 1, "bottom": 1}
_HEIC_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"hevm", b"hevs"}
_HEADER = 64  # bytes that are enough to tell an image type


# A photo of 80 million pixels needs more than a gigabyte while it is worked on: one at a time.
_worked_on = threading.Lock()


class PhotoError(ValueError):
    """The photo cannot be taken in: not there, too large, or not an image of a type the lake holds."""


@dataclass(frozen=True)
class Photo:
    """`dhash` and `preview` are null, and `problem` says why, when the bytes are an image but do not decode."""

    data: bytes = field(repr=False)
    sha256: str
    media_type: str
    extension: str
    dhash: str | None
    captured_at: datetime
    captured_at_source: str
    preview: bytes | None = field(repr=False)
    problem: str = ""


@dataclass(frozen=True)
class Shown:
    """A picture for the assistant, and what it shows: the part of the photo in fractions, and the sizes in pixels."""

    image: bytes = field(repr=False)
    part: dict[str, float]
    original_pixels: tuple[int, int]  # what the photo has there: no closer look shows more
    image_pixels: tuple[int, int]

    def facts(self) -> dict[str, Any]:
        sizes = {"original_pixels": [*self.original_pixels], "image_pixels": [*self.image_pixels]}
        return self.part | sizes


def read_image(source: Path | bytes) -> Photo:
    with _worked_on:
        return _read_image(source)


def _read_image(source: Path | bytes) -> Photo:
    data = source if isinstance(source, bytes) else _read_file(source)
    limits = settings.config("extraction")["photo"]
    if len(data) > limits["max_bytes"]:
        raise PhotoError(_too_large(len(data), limits["max_bytes"]))
    media_type = _sniff(data)
    if media_type is None:
        raise PhotoError(f"This is not one of the image types that can be stored: {', '.join(_EXTENSIONS)}.")

    taken, upright, problem = None, None, ""
    try:
        with warnings.catch_warnings():
            # Pillow warns about sizes that the limit below decides on.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > limits["max_pixels"]:
                    raise PhotoError(f"The image is {image.width} x {image.height} pixels; {_pixel_limit()}")
                taken = _taken_at(image)
                upright = _plain(image)
    except PhotoError:
        raise
    except Image.DecompressionBombError as e:
        raise PhotoError(f"The image has far too many pixels; {_pixel_limit()}") from e
    except (
        Exception
    ) as e:  # a decoder given broken bytes can raise anything; the bytes are still worth keeping
        problem = f"the image does not decode ({type(e).__name__}: {str(e)[:100]})"

    return Photo(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        media_type=media_type,
        extension=_EXTENSIONS[media_type],
        dhash=_dhash(upright) if upright else None,
        captured_at=taken or settings.utcnow(),
        captured_at_source="exif" if taken else "ingest",
        preview=_preview(upright, limits) if upright else None,
        problem=problem,
    )


def find(lake: Lake, source: Path | bytes | str) -> Photo:
    """A photo from a file, from its bytes, or, as text, by the SHA-256 under which the lake holds it."""
    if not isinstance(source, str):
        return read_image(source)
    if not re.fullmatch(r"[a-f0-9]{64}", source):
        raise PhotoError("A stored photo is named by its SHA-256: 64 digits and letters a to f.")
    stored = lake.stored_blob(source)
    if stored is None:
        raise PhotoError(
            f"No photo with the SHA-256 {source} is stored on this computer: send the photo itself."
        )
    photo = read_image(stored)
    if photo.sha256 != source:
        raise PhotoError(f"The stored photo {source} is damaged: send the photo itself.")
    return photo


def from_base64(text: str) -> bytes:
    """The bytes of a base64 image, with or without a data: URL in front."""
    text = re.sub(r"\s+", "", re.sub(r"^\s*data:[\w/+.;=-]*,", "", text))
    limit = settings.config("extraction")["photo"]["max_bytes"]
    if len(text) * 3 // 4 > limit + 2:
        raise PhotoError(_too_large(len(text) * 3 // 4, limit))
    try:
        data = base64.b64decode(text, validate=True)
    except binascii.Error as e:
        raise PhotoError("The image is not valid base64.") from e
    if not data:
        raise PhotoError("The image is empty.")
    return data


def hamming(a: str, b: str) -> int:
    """How many bits differ between two hashes written in hex."""
    return (int(a, 16) ^ int(b, 16)).bit_count()


def near_duplicate(
    dhash: str | None, others: Iterable[tuple[str, str | None]], max_distance: int
) -> str | None:
    """The name of the closest of `others`, (name, dhash) pairs, or None when none is within `max_distance` bits."""
    if dhash is None:
        return None
    distances = [(hamming(dhash, other), name) for name, other in others if other is not None]
    distance, name = min(distances, key=lambda d: d[0], default=(max_distance + 1, None))
    return name if distance <= max_distance else None


def _read_file(path: Path) -> bytes:
    """The bytes of an image file. A path can come from a tool caller, so nothing else is ever read."""
    if not path.is_file():
        raise PhotoError(f"{path} is not a file" if path.exists() else f"There is no file {path}")
    limit = settings.config("extraction")["photo"]["max_bytes"]
    with path.open("rb") as file:
        header = file.read(_HEADER)
        if _sniff(header) is None:
            raise PhotoError(
                f"{path} is not one of the image types that can be stored: {', '.join(_EXTENSIONS)}."
            )
        data = header + file.read(limit + 1)
    if len(data) > limit:
        raise PhotoError(_too_large(path.stat().st_size, limit))
    return data


def _sniff(data: bytes) -> str | None:
    """The media type the bytes say they are; a file name or a caller's word is not asked."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp":
        # The box lists the brands the file follows. AVIF uses the same box with other brands.
        box = data[: min(int.from_bytes(data[:4]), _HEADER)]
        brands = {box[8:12], *(box[i : i + 4] for i in range(16, len(box), 4))}
        if brands & _HEIC_BRANDS:
            return "image/heic"
    return None


def _taken_at(image: Image.Image) -> datetime | None:
    try:
        value = image.getexif().get_ifd(ExifTags.IFD.Exif).get(ExifTags.Base.DateTimeOriginal)
        return datetime.strptime(str(value).strip("\x00 "), "%Y:%m:%d %H:%M:%S")
    except Exception:  # broken EXIF says nothing, and is no reason to turn the photo away
        return None


def _plain(image: Image.Image) -> Image.Image:
    """The pixels alone, upright, on white where the image is transparent. A new canvas takes no metadata along."""
    upright = ImageOps.exif_transpose(image)
    canvas = Image.new("RGB", upright.size, "white")
    if upright.has_transparency_data:
        upright = upright.convert("RGBA")
        canvas.paste(upright, mask=upright.getchannel("A"))
    else:
        canvas.paste(upright.convert("RGB"))
    return canvas


def _dhash(image: Image.Image) -> str:
    """Whether brightness rises from each of 9 x 8 cells to the next: 64 bits that survive scaling and exposure."""
    cells = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = [cells[row * 9 + i] < cells[row * 9 + i + 1] for row in range(8) for i in range(8)]
    return f"{int(''.join('01'[b] for b in bits), 2):016x}"


def _preview(image: Image.Image, limits: dict[str, int]) -> bytes:
    side = limits["preview_longest_side"]
    small = image.copy()
    small.thumbnail((side, side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    small.save(out, "JPEG", quality=limits["preview_quality"])
    return out.getvalue()


def for_the_assistant(photo: Photo, part: Mapping[str, float] | None = None) -> Shown:
    """The photo, or a part of it in all the detail there is, small enough for a tool result of claude.ai.

    A part of a few pixels is shown with what is around it, and enlarged: a model reads tiny pictures badly.
    """
    if photo.preview is None:
        raise PhotoError(f"The photo cannot be shown: {photo.problem}.")
    with _worked_on:
        return _shown(photo, part)


def _shown(photo: Photo, part: Mapping[str, float] | None) -> Shown:
    limits = settings.config("extraction")["photo"]
    with Image.open(io.BytesIO(photo.data)) as image:
        upright = _plain(image)
    width, height = upright.size
    side, box = limits["assistant_longest_side"], (0, 0, width, height)
    if part is not None:
        side, box = limits["preview_longest_side"], _box(part, upright.size, limits["part_shortest_side"])
        upright = _enlarged(upright.crop(box), limits["part_enlarged_to"])
    data, size = _fitted(upright, side, limits["assistant_max_bytes"])
    edges = zip(_WHOLE, box, (width, height, width, height), strict=True)
    return Shown(
        image=data,
        part={edge: round(at / whole, 3) for edge, at, whole in edges},
        original_pixels=(box[2] - box[0], box[3] - box[1]),
        image_pixels=size,
    )


def _enlarged(image: Image.Image, side: int) -> Image.Image:
    """With its longest side as long as this at least."""
    factor = side / max(image.size)
    if factor <= 1:
        return image
    larger = (round(image.width * factor) or 1, round(image.height * factor) or 1)
    return image.resize(larger, Image.Resampling.LANCZOS)


def _fitted(image: Image.Image, side: int, most: int) -> tuple[bytes, tuple[int, int]]:
    """As WebP of at most so many bytes: first coarser, then smaller."""
    quality = 80
    while True:
        small, out = image.copy(), io.BytesIO()
        small.thumbnail((side, side), Image.Resampling.LANCZOS)
        small.save(out, "WEBP", quality=quality)
        if out.tell() <= most:
            return out.getvalue(), small.size
        side, quality = (side, quality - 10) if quality > 40 else (max(small.size) * 4 // 5, quality)


def _box(part: Mapping[str, float], size: tuple[int, int], shortest: int) -> tuple[int, int, int, int]:
    """The part in pixels, so many at least each way. An edge that is left out is the edge of the photo."""
    edges = _WHOLE | {k: v for k, v in part.items() if v is not None}
    numbers = all(isinstance(v, int | float) and 0 <= v <= 1 for v in edges.values())
    if len(edges) > 4 or not numbers or edges["left"] >= edges["right"] or edges["top"] >= edges["bottom"]:
        raise PhotoError(
            "A part of the photo is named by left, top, right and bottom, as fractions of it from 0 to 1: the middle one"
            ' of three bottles side by side is {"left": 0.3, "right": 0.7}.'
        )
    left, right = _widened(edges["left"], edges["right"], size[0], shortest)
    top, bottom = _widened(edges["top"], edges["bottom"], size[1], shortest)
    return left, top, right, bottom


def _widened(start: float, end: float, whole: int, shortest: int) -> tuple[int, int]:
    """From where to where, in pixels: a stretch that is too short grows to both sides, as far as the photo goes."""
    first, last = int(start * whole), round(end * whole)
    length = max(last - first, min(shortest, whole))
    first = min(max((first + last - length) // 2, 0), whole - length)
    return first, first + length


def _too_large(size: int, limit: int) -> str:
    return f"The image is {size / 1e6:.0f} MB; the limit is {limit / 1e6:.0f} MB (config/extraction.yaml)."


def _pixel_limit() -> str:
    limit = settings.config("extraction")["photo"]["max_pixels"]
    return f"the limit is {limit / 1e6:.0f} million (config/extraction.yaml)."
