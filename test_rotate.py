import io
import os
import tempfile
import unittest

from PIL import Image, ImageChops, ImageOps

import rotate

QUADRANTS = [(250, 0, 0), (0, 250, 0), (0, 0, 250), (250, 250, 0)]  # top-left, top-right, bottom-left, bottom-right


def picture(width=32, height=32):
    """Four flat colours, one per quadrant, so a rotation shows up in the pixels."""
    im = Image.new("RGB", (width, height))
    for n, colour in enumerate(QUADRANTS):
        left, top = (n % 2) * width // 2, (n // 2) * height // 2
        im.paste(Image.new("RGB", (width // 2, height // 2), colour), (left, top))
    return im


def jpeg(orientation=None, exif_date=False, width=32, height=32):
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    if exif_date:
        exif.get_ifd(0x8769)[0x9003] = "2012:01:02 03:04:05"
        exif[0x8769] = exif.get_ifd(0x8769)
    buffer = io.BytesIO()
    picture(width, height).save(buffer, "JPEG", quality=100, subsampling=0, exif=exif if len(exif) else b"")
    return buffer.getvalue()


def shown(data):
    """The picture as a viewer shows it: orientation applied."""
    with Image.open(io.BytesIO(data)) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


def same_picture(a, b):
    if a.size != b.size:
        return False
    w, h = a.size
    centres = [(w // 4, h // 4), (3 * w // 4, h // 4), (w // 4, 3 * h // 4), (3 * w // 4, 3 * h // 4)]
    return all(max(abs(x - y) for x, y in zip(a.getpixel(c), b.getpixel(c))) < 20 for c in centres)


class JpegTests(unittest.TestCase):
    def test_every_orientation_turns_the_displayed_picture_a_quarter_clockwise(self):
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                original = jpeg(orientation, width=48, height=32)

                rotated = rotate.rotate_jpeg_bytes(original)

                expected = shown(original).transpose(Image.Transpose.ROTATE_270)
                self.assertTrue(same_picture(shown(rotated), expected))

    def test_an_existing_orientation_changes_only_those_two_bytes(self):
        original = jpeg(6)

        rotated = rotate.rotate_jpeg_bytes(original)

        self.assertEqual(len(rotated), len(original))
        self.assertLessEqual(sum(a != b for a, b in zip(original, rotated)), 2)

    def test_exif_without_an_orientation_keeps_its_other_fields_and_the_image_data(self):
        original = jpeg(exif_date=True)

        rotated = rotate.rotate_jpeg_bytes(original)

        with Image.open(io.BytesIO(rotated)) as im:
            exif = im.getexif()
            self.assertEqual(exif[0x0112], 6)
            self.assertEqual(exif.get_ifd(0x8769)[0x9003], "2012:01:02 03:04:05")
        self.assertTrue(rotated.endswith(original[original.index(b"\xff\xdb"):]))
        self.assertTrue(same_picture(shown(rotated), shown(original).transpose(Image.Transpose.ROTATE_270)))

    def test_a_file_without_exif_gets_an_orientation(self):
        original = jpeg()
        self.assertNotIn(b"Exif", original)

        rotated = rotate.rotate_jpeg_bytes(original)

        with Image.open(io.BytesIO(rotated)) as im:
            self.assertEqual(im.getexif()[0x0112], 6)
        self.assertTrue(rotated.endswith(original[original.index(b"\xff\xdb"):]))
        self.assertTrue(same_picture(shown(rotated), shown(original).transpose(Image.Transpose.ROTATE_270)))

    def test_four_turns_come_back_to_the_start(self):
        for original in (jpeg(3), jpeg(exif_date=True), jpeg()):
            data = original
            for _ in range(4):
                data = rotate.rotate_jpeg_bytes(data)
            with self.subTest(size=len(original)):
                self.assertTrue(same_picture(shown(data), shown(original)))

    def test_something_that_is_not_a_jpeg_is_not_rotated(self):
        with self.assertRaises(rotate.Unsupported):
            rotate.rotate_jpeg_bytes(b"not a picture at all")


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def test_a_jpeg_is_rewritten_in_place_and_leaves_nothing_behind(self):
        with open(self.path("a.jpg"), "wb") as f:
            f.write(jpeg(1))

        rotate.rotate_file(self.path("a.jpg"))

        with open(self.path("a.jpg"), "rb") as f:
            self.assertTrue(same_picture(shown(f.read()), picture().transpose(Image.Transpose.ROTATE_270)))
        self.assertEqual(os.listdir(self.tmp.name), ["a.jpg"])

    def test_a_png_is_turned_losslessly(self):
        original = picture(40, 24)
        original.save(self.path("a.png"))

        rotate.rotate_file(self.path("a.png"))

        with Image.open(self.path("a.png")) as im:
            self.assertIsNone(ImageChops.difference(im.convert("RGB"),
                                                    original.transpose(Image.Transpose.ROTATE_270)).getbbox())

    def read(self, name):
        with open(self.path(name), "rb") as f:
            return f.read()

    def test_a_png_with_exif_is_left_for_the_sidecar(self):
        exif = Image.Exif()
        exif[0x0112] = 1
        picture().save(self.path("a.png"), exif=exif)
        before = self.read("a.png")

        with self.assertRaises(rotate.Unsupported):
            rotate.rotate_file(self.path("a.png"))

        self.assertEqual(self.read("a.png"), before)
        self.assertEqual(os.listdir(self.tmp.name), ["a.png"])

    def test_other_formats_are_unsupported(self):
        with open(self.path("a.heic"), "wb") as f:
            f.write(b"x")

        with self.assertRaises(rotate.Unsupported):
            rotate.rotate_file(self.path("a.heic"))


if __name__ == "__main__":
    unittest.main()
