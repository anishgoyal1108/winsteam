"""winsteam/launcher_ui.py on its own: the list thumbnail and the toast."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication, QWidget

import winsteam.ui.art
from winsteam.launcher_ui import Toast, art_icon

APP = QApplication.instance() or QApplication([])


class ArtIconTests(unittest.TestCase):
    """art_icon reads the header art art_path finds and draws the thumbnail."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.header = Path(self._tmp.name) / "header.png"
        # Steam's header art is 460 x 215; one solid colour, so every pixel
        # of the thumbnail says what was done to it.
        image = QImage(460, 215, QImage.Format.Format_ARGB32)
        image.fill(QColor(200, 30, 30))
        self.assertTrue(image.save(str(self.header)))

    def found(self, path):
        return patch.object(winsteam.ui.art, "art_path", return_value=path)

    def thumbnail(self, **kwargs):
        with self.found(self.header) as art_path:
            icon = art_icon("620", **kwargs)
        art_path.assert_called_once_with("620", "header")
        self.assertIsNotNone(icon)
        (size,) = icon.availableSizes()
        return icon.pixmap(size).toImage()

    def test_no_art_is_no_icon(self):
        with self.found(None):
            self.assertIsNone(art_icon("620"))

    def test_a_file_that_is_not_an_image_is_no_icon(self):
        self.header.write_bytes(b"not a png")
        with self.found(self.header):
            self.assertIsNone(art_icon("620"))

    def test_an_error_finding_the_art_is_no_icon(self):
        with patch.object(winsteam.ui.art, "art_path",
                          side_effect=OSError(13, "Permission denied")):
            self.assertIsNone(art_icon("620"))

    def test_the_art_is_scaled_into_the_box_keeping_its_shape(self):
        # A square box: only art that keeps its own shape comes out 88 x 41.
        image = self.thumbnail(w=88, h=88)

        self.assertEqual(image.width(), 88)
        self.assertAlmostEqual(image.height(), 88 * 215 / 460, delta=1)

    def test_a_game_that_cannot_run_yet_is_faded(self):
        plain = self.thumbnail().pixelColor(10, 20)
        faded = self.thumbnail(dim=True).pixelColor(10, 20)

        self.assertEqual(plain.alpha(), 255)
        self.assertAlmostEqual(faded.alpha(), round(255 * 0.35), delta=3)
        # Faded, not greyed: the colour stays (premultiplied alpha rounds it
        # by a step at most).
        for a, b in ((faded.red(), plain.red()), (faded.green(), plain.green()),
                     (faded.blue(), plain.blue())):
            self.assertAlmostEqual(a, b, delta=2)

    def test_a_game_that_needs_attention_carries_the_warning_mark(self):
        plain = self.thumbnail()
        marked = self.thumbnail(warning=True)
        corner = [(x, y) for x in range(plain.width() - 20, plain.width() - 2)
                  for y in range(2, 20)]
        elsewhere = [(x, y) for x in range(0, 30) for y in range(0, 30)]

        self.assertTrue(any(marked.pixelColor(x, y) != plain.pixelColor(x, y)
                            for x, y in corner))
        self.assertTrue(all(marked.pixelColor(x, y) == plain.pixelColor(x, y)
                            for x, y in elsewhere))


class ToastTests(unittest.TestCase):
    def setUp(self):
        self.window = QWidget()
        self.window.resize(800, 600)
        self.addCleanup(self.window.deleteLater)
        self.toast = Toast(self.window)

    def test_a_message_is_shown_with_its_text(self):
        self.toast.show_message("Saved.")

        self.assertTrue(self.toast.isVisibleTo(self.window))
        self.assertEqual(self.toast.label.text(), "Saved.")

    def test_each_kind_has_its_tone(self):
        for kind, tone in (("good", "success"), ("warn", "warning"),
                           ("info", "info"), ("anything else", "info")):
            with self.subTest(kind=kind):
                self.toast.show_message("x", kind=kind)
                self.assertEqual(self.toast.property("tone"), tone)

    def test_it_goes_away_by_itself(self):
        self.toast.show_message("Saved.", msecs=50)
        deadline = time.monotonic() + 3
        while self.toast.isVisibleTo(self.window) and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)

        self.assertFalse(self.toast.isVisibleTo(self.window))

    def test_it_sits_in_the_top_right_corner_of_the_window(self):
        self.toast.show_message("Saved.")

        self.assertEqual(self.toast.y(), 18)
        self.assertEqual(self.toast.x(), 800 - self.toast.width() - 18)
        self.assertTrue(220 <= self.toast.width() <= 420)


if __name__ == "__main__":
    unittest.main()
