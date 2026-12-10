"""Large radio covers are shrunk for the panel, not dropped.

Bridge issue #23: an internet radio on a Squeezelite player sent covers of
2.9-3.4 MB. The Bridge stopped at a 1.5 MB fetch limit and logged
"Tab5 media cover skipped ... > fetch limit", although every cover is shrunk
to a 240x240 JPEG before it goes to the panel. Covers now take the limit and
the time of an image entity's picture.
"""

from __future__ import annotations

import ast
import logging
import os
import random
import unittest
from io import BytesIO
from pathlib import Path
from typing import Optional, Tuple

from test_announcement_guard import extract

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "tab5_lvgl"
SOURCE = (ROOT / "__init__.py").read_text(encoding="utf-8")
REPORTED_COVER_BYTES = 3_448_539


def constant(name: str):
  for node in ast.parse(SOURCE).body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
      return ast.literal_eval(node.value)
  raise AssertionError(f"{name} not found")


def function_source(name: str) -> str:
  tree = ast.parse(SOURCE)
  bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Tab5Bridge")
  for node in [*tree.body, *bridge.body, *[n for b in tree.body for n in getattr(b, "body", [])]]:
    if getattr(node, "name", None) == name:
      return ast.get_source_segment(SOURCE, node)
  raise AssertionError(f"{name} not found")


class MediaCoverFetchLimitTest(unittest.TestCase):
  def test_the_reported_cover_fits_the_fetch_limit(self) -> None:
    self.assertGreater(constant("MEDIA_COVER_FETCH_MAX_BYTES"), REPORTED_COVER_BYTES)
    self.assertEqual(constant("MEDIA_COVER_FETCH_MAX_BYTES"), constant("IMAGE_PICTURE_MAX_BYTES"),
                     "a cover may be as large as an image entity's picture")

  def test_covers_get_the_picture_time(self) -> None:
    self.assertGreaterEqual(constant("MEDIA_COVER_FETCH_TIMEOUT_S"), constant("IMAGE_PICTURE_TIMEOUT_S"))
    download = function_source("_async_download_media_cover")
    self.assertIn("session.get(url, timeout=MEDIA_COVER_FETCH_TIMEOUT_S)", download)
    self.assertIn("if received > MEDIA_COVER_FETCH_MAX_BYTES:", download)
    picture_fetch = function_source("fetch")
    self.assertIn("session.get(url, timeout=IMAGE_PICTURE_TIMEOUT_S)", picture_fetch)

  def test_a_multi_megabyte_cover_becomes_a_panel_cover(self) -> None:
    try:
      from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is part of Home Assistant
      self.skipTest("Pillow not installed")
    # Noise does not compress: a 1100x1100 PNG of it is about 3.6 MB.
    rng = random.Random(23)
    image = Image.frombytes("RGB", (1100, 1100), bytes(rng.getrandbits(8) for _ in range(1100 * 1100 * 3)))
    source = BytesIO()
    image.save(source, format="PNG")
    data = source.getvalue()
    self.assertGreater(len(data), REPORTED_COVER_BYTES)
    self.assertLessEqual(len(data), constant("MEDIA_COVER_FETCH_MAX_BYTES"))

    scope = extract({"_resize_media_cover"}, {
        "BytesIO": BytesIO,
        "Optional": Optional,
        "Tuple": Tuple,
        "_LOGGER": logging.getLogger("test"),
        "MEDIA_COVER_THUMBNAIL_SIZE": constant("MEDIA_COVER_THUMBNAIL_SIZE"),
        "MEDIA_COVER_MAX_BYTES": constant("MEDIA_COVER_MAX_BYTES"),
    })
    resized = scope["_resize_media_cover"](data)
    self.assertIsNotNone(resized)
    cover, mime = resized
    self.assertEqual(mime, "image/jpeg")
    self.assertTrue(cover.startswith(b"\xff\xd8\xff"))
    with Image.open(BytesIO(cover)) as shrunk:
      self.assertLessEqual(max(shrunk.size), constant("MEDIA_COVER_THUMBNAIL_SIZE"))


if __name__ == "__main__":
  unittest.main()
