import base64
import io
import os
import struct
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pillow_heif
import pytest
from PIL import Image, ImageDraw

from wine_registry import contracts, settings
from wine_registry.ingest import photos

TAKEN = "2026:03:04 18:30:05"
SECRETS = (b"Exif", b"GPS", b"SecretCam", b"xmp", b"comment")


def picture(size=(300, 400), seed=0):
    """Light and dark patches, so that the hash has something to hold on to."""
    image = Image.new("RGB", size, "gray")
    draw = ImageDraw.Draw(image)
    for i in range(12):
        x, y = (i * 67 + seed * 41) % size[0], (i * 97 + seed * 59) % size[1]
        draw.ellipse(
            (x - 60, y - 60, x + 60, y + 60), fill=(i * 20 % 255, (i * 53 + seed) % 255, i * 37 % 255)
        )
    return image


def exif(orientation=1, taken=TAKEN):
    tags = Image.Exif()
    tags[0x0112], tags[0x010F] = orientation, "SecretCam"
    tags.get_ifd(0x8769)[36867] = taken
    gps = tags.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (48.0, 51.0, 30.0), "E", (2.0, 17.0, 40.0)
    return tags


def encoded(image, kind="JPEG", **options):
    out = io.BytesIO()
    if kind == "HEIC":
        pillow_heif.from_pillow(image).save(out, quality=90, **options)
    else:
        image.save(out, kind, **options)
    return out.getvalue()


@pytest.mark.parametrize(
    ("kind", "media_type", "extension"),
    [
        ("JPEG", "image/jpeg", "jpg"),
        ("PNG", "image/png", "png"),
        ("WEBP", "image/webp", "webp"),
        ("HEIC", "image/heic", "heic"),
    ],
)
def test_the_type_comes_from_the_bytes_and_the_time_from_exif(tmp_path, kind, media_type, extension):
    tags = exif().tobytes() if kind == "HEIC" else exif()
    path = tmp_path / "misnamed.txt"
    path.write_bytes(encoded(picture(), kind, exif=tags))
    photo = photos.read_image(path)
    assert (photo.media_type, photo.extension) == (media_type, extension)
    assert photo.captured_at == datetime(2026, 3, 4, 18, 30, 5) and photo.captured_at_source == "exif"
    assert photo.sha256 == photos.read_image(path.read_bytes()).sha256


def test_every_type_the_lake_holds_is_handled():
    assert set(photos._EXTENSIONS) == set(contracts.enum("raw_bottle_photos", "media_type"))


def test_the_copy_for_the_model_is_upright_small_enough_and_holds_no_metadata():
    sideways = picture((3000, 4000)).transpose(Image.Transpose.ROTATE_90)
    data = encoded(sideways, exif=exif(orientation=6), xmp=b"<x>xmp GPS</x>", comment=b"comment GPS")
    assert b"GPS" in data
    photo = photos.read_image(data)
    copy = Image.open(io.BytesIO(photo.preview))
    assert copy.format == "JPEG" and copy.size == (1932, 2576)
    assert not copy.getexif() and not [s for s in SECRETS if s in photo.preview]
    assert photos.hamming(photo.dhash, photos.read_image(encoded(picture((3000, 4000)))).dhash) <= 2


def test_a_transparent_image_is_read_on_white():
    clear = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    copy = Image.open(io.BytesIO(photos.read_image(encoded(clear, "PNG")).preview))
    assert min(copy.getpixel((25, 25))) > 250


def test_a_photo_taken_again_is_near_and_another_one_is_not():
    first = photos.read_image(encoded(picture()))
    brighter = picture().resize((240, 320)).point(lambda v: min(255, int(v * 1.1)))
    again = photos.read_image(encoded(brighter, quality=60))
    other = photos.read_image(encoded(picture(seed=5)))
    limit = settings.config("extraction")["photo"]["near_duplicate_distance"]
    assert first.sha256 != again.sha256
    assert (
        photos.near_duplicate(again.dhash, [("other", other.dhash), ("first", first.dhash)], limit) == "first"
    )
    assert photos.near_duplicate(other.dhash, [("first", first.dhash), ("undecoded", None)], limit) is None
    assert photos.near_duplicate(None, [("first", first.dhash)], limit) is None


def test_hamming_counts_bits():
    assert (
        photos.hamming("0" * 16, "f" * 16) == 64
        and photos.hamming("00000000000000ff", "00000000000000fe") == 1
    )


@pytest.mark.parametrize("cut", [40, 0.5])
def test_a_broken_image_is_kept_without_a_hash_or_a_copy(cut):
    data = encoded(picture((900, 1200)), exif=exif())
    photo = photos.read_image(data[: cut if cut > 1 else int(len(data) * cut)])
    assert photo.dhash is None and photo.preview is None and "does not decode" in photo.problem


@pytest.mark.parametrize("taken", ["0000:00:00 00:00:00", "yesterday", ""])
def test_a_senseless_exif_time_is_the_time_of_ingestion(taken):
    before = settings.utcnow()
    photo = photos.read_image(encoded(picture(), exif=exif(taken=taken)))
    assert photo.captured_at_source == "ingest" and before <= photo.captured_at <= settings.utcnow()


def test_one_pixel_is_an_image():
    photo = photos.read_image(encoded(Image.new("RGB", (1, 1), "red"), "PNG"))
    assert len(photo.dhash) == 16 and photo.preview


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"root:x:0:0:",
        b"%PDF-1.7",
        b"GIF89a" + b"0" * 50,
        b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf",
    ],
)
def test_what_is_not_a_storable_image_is_refused(tmp_path, data):
    path = tmp_path / "label.jpg"
    path.write_bytes(data)
    for source in (data, path):
        with pytest.raises(photos.PhotoError) as error:
            photos.read_image(source)
        assert "x:0:0" not in str(error.value), "the file's content is not repeated"


def test_only_a_regular_file_is_opened(tmp_path):
    os.mkfifo(tmp_path / "pipe")  # opening it would wait for ever
    for path in (tmp_path / "absent.jpg", tmp_path, tmp_path / "pipe"):
        with pytest.raises(photos.PhotoError):
            photos.read_image(path)


def test_a_file_or_an_image_over_the_limit_is_refused(tmp_path, monkeypatch):
    limits = settings.config("extraction")["photo"]
    data = encoded(picture())
    path = tmp_path / "label.jpg"
    path.write_bytes(data)
    monkeypatch.setitem(limits, "max_bytes", len(data) - 1)
    for source in (data, path):
        with pytest.raises(photos.PhotoError, match="limit"):
            photos.read_image(source)
    with pytest.raises(photos.PhotoError, match="limit"):
        photos.from_base64(base64.b64encode(data + b"0" * 9).decode())
    monkeypatch.setitem(limits, "max_bytes", len(data))
    assert photos.read_image(path).data == data
    monkeypatch.setitem(limits, "max_pixels", 300 * 400 - 1)
    with pytest.raises(photos.PhotoError, match="300 x 400"):
        photos.read_image(path)


def test_a_decompression_bomb_is_refused_before_it_is_unpacked():
    header = b"\x00\x00\xff\xff\x00\x00\xff\xff\x01\x00\x00\x00\x00"  # 65535 x 65535 pixels, 1 bit each

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    bomb = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"0"))
        + chunk(b"IEND", b"")
    )
    with pytest.raises(photos.PhotoError, match="pixels"):
        photos.read_image(bomb)


def test_base64_comes_with_or_without_a_data_url():
    data = encoded(picture((20, 20)))
    text = base64.encodebytes(data).decode()  # with line breaks
    assert photos.from_base64(text) == photos.from_base64(f"data:image/jpeg;base64,{text}") == data
    for bad in ("not base64!", "", "abc"):
        with pytest.raises(photos.PhotoError):
            photos.from_base64(bad)


def test_photos_are_worked_on_one_at_a_time(monkeypatch):
    """One of 80 million pixels needs more than a gigabyte: four at once would end a small server."""
    under_way, most = [], []

    def read(_):
        under_way.append(1)
        most.append(len(under_way))
        time.sleep(0.05)
        under_way.pop()

    monkeypatch.setattr(photos, "_read_image", read)
    with ThreadPoolExecutor() as pool:
        list(pool.map(photos.read_image, [b""] * 4))
    assert most == [1, 1, 1, 1]
