import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from qtpy import QtCore, QtGui, QtWidgets

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "hxn-gui"))
import screenshots


class Screen:
    def __init__(self, x, y, width, height):
        self.rect = QtCore.QRect(x, y, width, height)

    def geometry(self):
        return self.rect


class ScreenshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_all_displays_are_stacked_in_file_and_clipboard(self):
        screens = [Screen(-3, 1, 3, 2), Screen(0, 0, 2, 3), Screen(2, 1, 4, 1)]
        desktop = QtGui.QImage(9, 3, QtGui.QImage.Format.Format_RGB32)
        desktop.fill(QtCore.Qt.GlobalColor.black)
        painter = QtGui.QPainter(desktop)
        for rect, color in [(QtCore.QRect(0, 1, 3, 2), "red"),
                            (QtCore.QRect(3, 0, 2, 3), "green"),
                            (QtCore.QRect(5, 1, 4, 1), "blue")]:
            painter.fillRect(rect, QtGui.QColor(color))
        painter.end()

        with tempfile.TemporaryDirectory() as folder, \
                patch.object(screenshots, "list_displays", return_value=screens), \
                patch.object(screenshots, "grab_display", return_value=desktop):
            path = screenshots.take_screenshot(None, folder=folder)
            saved = QtGui.QImage(path)
            clipboard = self.app.clipboard().image()

        for image in (saved, clipboard):
            self.assertEqual((image.width(), image.height()), (4, 6))
            self.assertEqual(image.pixelColor(0, 0), QtGui.QColor("red"))
            self.assertEqual(image.pixelColor(0, 2), QtGui.QColor("green"))
            self.assertEqual(image.pixelColor(0, 5), QtGui.QColor("blue"))
            self.assertEqual(image.pixelColor(3, 0), QtGui.QColor("black"))

    def test_single_display_is_unchanged(self):
        image = QtGui.QImage(3, 2, QtGui.QImage.Format.Format_RGB32)
        image.fill(QtGui.QColor("red"))
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(screenshots, "grab_display", return_value=image) as grab, \
                patch.object(screenshots, "list_displays") as displays:
            path = screenshots.take_screenshot(2, folder=folder, copy_to_clipboard=False)
            saved = QtGui.QImage(path)
        grab.assert_called_once_with(2)
        displays.assert_not_called()
        self.assertEqual(saved, image)

    def test_stack_preserves_high_resolution_pixels(self):
        screens = [Screen(-2, 0, 2, 1), Screen(0, 0, 1, 1)]
        desktop = QtGui.QImage(6, 2, QtGui.QImage.Format.Format_RGB32)
        desktop.fill(QtGui.QColor("red"))
        desktop.setPixelColor(5, 1, QtGui.QColor("blue"))

        image = screenshots._stack_displays(desktop, screens)

        self.assertEqual((image.width(), image.height()), (4, 4))
        self.assertEqual(image.pixelColor(1, 3), QtGui.QColor("blue"))
        self.assertEqual(image.pixelColor(3, 3), QtGui.QColor("black"))


if __name__ == "__main__":
    unittest.main()
