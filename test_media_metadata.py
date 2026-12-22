import datetime as dt
import io
import json
import os
import threading
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from unittest import mock

import media_metadata as metadata


class ImageWarningTests(unittest.TestCase):
    def test_concurrent_image_warnings_keep_their_own_paths_and_operations(self):
        barrier = threading.Barrier(2)
        paths = [os.path.abspath(name) for name in ("first.jpg", "second.jpg")]

        def warn(index):
            with metadata.image_warnings(paths[index], "operation %d" % index):
                barrier.wait(timeout=5)
                warnings.warn_explicit("Metadata Warning, tag 2 had too many entries: 3, expected 1",
                                       UserWarning, "PIL warning source", 773)

        output = io.StringIO()
        with warnings.catch_warnings(), redirect_stderr(output):
            warnings.simplefilter("always")
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(warn, range(2)))

        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        for index, path in enumerate(paths):
            line = next(line for line in lines if path in line)
            self.assertIn("operation %d" % index, line)
            self.assertIn("UserWarning: Metadata Warning, tag 2 had too many entries: 3, expected 1", line)
            self.assertNotIn(paths[1 - index], line)

    def test_nested_context_is_restored_after_an_exception_and_does_not_leak(self):
        outer, inner = (os.path.abspath(name) for name in ("outer.jpg", "inner.jpg"))
        output = io.StringIO()
        with warnings.catch_warnings(), redirect_stderr(output):
            warnings.simplefilter("always")
            with metadata.image_warnings(outer, "outer operation"):
                with self.assertRaisesRegex(ValueError, "failed"):
                    with metadata.image_warnings(inner, "inner operation"):
                        warnings.warn_explicit("inner warning", UserWarning, "warning source", 1)
                        raise ValueError("failed")
                warnings.warn_explicit("outer warning", UserWarning, "warning source", 1)
            warnings.warn_explicit("unrelated warning", UserWarning, "warning source", 1)

        inner_line, outer_line, unrelated_line = output.getvalue().splitlines()
        self.assertIn("[inner operation: %s]" % inner, inner_line)
        self.assertIn("[outer operation: %s]" % outer, outer_line)
        self.assertNotIn(inner, outer_line)
        self.assertNotIn(outer, unrelated_line)
        self.assertNotIn(inner, unrelated_line)
        self.assertIn("UserWarning: unrelated warning", unrelated_line)


class ProvenanceTests(unittest.TestCase):
    def test_provider_capture_evidence_survives_migration(self):
        apple = {"date_taken": "2017-01-15T00:28:36Z", "original_filename": "IMG_1234.JPG"}
        self.assertEqual(metadata.source_metadata({"iphoto": apple}, "iphoto"), apple)
        self.assertEqual(metadata.source_metadata({"import_info": [
            {"source": "filesystem", "original_filename": "other.jpg"},
            {"source": "iphoto", "metadata": apple},
        ]}, "iphoto"), apple)
        for records in ({}, [None], [{"source": "iphoto", "metadata": []}]):
            with self.subTest(records=records), self.assertRaises(ValueError):
                metadata.source_metadata({"import_info": records}, "iphoto")


class DateTests(unittest.TestCase):
    def test_exif_junk_is_rejected(self):
        self.assertIsNone(metadata.parse_exif_datetime("\x00" * 19))
        self.assertIsNone(metadata.parse_exif_datetime("0000:00:00 00:00:00"))
        self.assertEqual(metadata.parse_exif_datetime("2005:12:17 20:59:32"), dt.datetime(2005, 12, 17, 20, 59, 32))

    def test_utc_override_crosses_back_over_midnight(self):
        tags = {"creation_time": "2009-08-09T03:17:58.000000Z"}
        when, source, flag = metadata.resolve_video_time(tags, metadata.parse_utc_offset("-07:00"))
        self.assertEqual(when.isoformat(), "2009-08-08T20:17:58-07:00")
        self.assertEqual((source, flag), ("video_utc", None))

    def test_apple_local_time_wins_over_utc(self):
        tags = {"creation_time": "2011-11-11T02:13:50.000000Z",
                "com.apple.quicktime.creationdate": "2011-11-11T12:13:50+1000"}
        when, _, flag = metadata.resolve_video_time(tags)
        self.assertEqual(when.isoformat(), "2011-11-11T12:13:50+10:00")
        self.assertIsNone(flag)

    def test_utc_marker_without_override_is_local_and_flagged(self):
        when, _, flag = metadata.resolve_video_time({"creation_time": "2010-11-24T18:58:24.000000Z"})
        self.assertEqual(when, dt.datetime(2010, 11, 24, 18, 58, 24))
        self.assertEqual(flag, "utc_marker_treated_as_local")

    def test_naive_avi_time(self):
        when, _, flag = metadata.resolve_video_time({"creation_time": "2003-02-23 17:46:05"})
        self.assertEqual((when, flag), (dt.datetime(2003, 2, 23, 17, 46, 5), None))

    def test_capture_offset_validation_rejects_impossible_offsets(self):
        for value in ("+15:00", "+14:30", "+09:60", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    metadata.parse_utc_offset(value)
        self.assertIsNone(metadata.parse_capture_datetime("2017-01-15T09:28:36+15:00"))
        self.assertEqual(metadata.parse_capture_datetime("2017-01-15T09:28:36+09:00").isoformat(),
                         "2017-01-15T09:28:36+09:00")


class LocationTests(unittest.TestCase):
    def test_hemisphere_refs_set_signs(self):
        gps = {1: "S", 2: (23.0, 30.0, 0.0), 3: "E", 4: (151.0, 0.0, 0.0)}
        self.assertEqual(metadata.exif_location(gps), {"lat": -23.5, "lon": 151.0, "source": "exif"})

    def test_missing_refs_assume_north_west(self):
        loc = metadata.exif_location({2: (49.0, 14.76, 0.0), 4: (123.0, 10.19, 0.0)})
        self.assertEqual(loc["source"], "exif_assumed_nw")
        self.assertGreater(loc["lat"], 0)
        self.assertLess(loc["lon"], 0)

    def test_null_island_is_rejected(self):
        self.assertIsNone(metadata.exif_location({1: "N", 2: (0.0, 0.0, 0.0), 3: "E", 4: (0.0, 0.0, 0.0)}))

    def test_iso6709(self):
        self.assertEqual(metadata.parse_iso6709("-28.0733+153.4105+000.000/"),
                         {"lat": -28.0733, "lon": 153.4105, "source": "video"})


class NamingTests(unittest.TestCase):
    def test_capture_time_names_keep_the_original_stem_and_pair_the_sidecar(self):
        media, sidecar = metadata.dest_names("library", "IMG_1234.JPG", dt.datetime(2005, 12, 17, 20, 59, 32))
        self.assertEqual(media, os.path.join("library", "2005", "12", "20051217-205932.IMG_1234.jpg"))
        self.assertEqual(sidecar, os.path.join("library", "2005", "12", "20051217-205932.IMG_1234.json"))


class CodecTests(unittest.TestCase):
    def test_compatible_audio_is_selected_in_either_stream_order(self):
        for codecs in [("aac", "apple_apac"), ("apple_apac", "aac"), ("apple_apac", "mp3")]:
            with self.subTest(codecs=codecs):
                streams = [{"index": 0, "codec_type": "video", "codec_name": "hevc"}]
                streams += [{"index": i + 1, "codec_type": "audio", "codec_name": codec}
                            for i, codec in enumerate(codecs)]
                result = mock.Mock(returncode=0, stdout=json.dumps({"streams": streams}))
                with mock.patch.object(metadata.subprocess, "run", return_value=result):
                    found = metadata.probe_video("clip.mov", "ffprobe")
                selected = next(i + 1 for i, codec in enumerate(codecs) if codec in {"aac", "mp3"})
                self.assertEqual((found["vcodec"], found["acodec"], found["audio_stream"]),
                                 ("hevc", codecs[selected - 1], selected))

    def test_spatial_only_and_silent_video_remain_distinct(self):
        video = {"index": 0, "codec_type": "video", "codec_name": "hevc"}
        apac = {"index": 1, "codec_type": "audio", "codec_name": "apple_apac"}
        self.assertEqual(metadata.playback_streams([video, apac]), (video, apac))
        self.assertEqual(metadata.playback_streams([video]), (video, None))


if __name__ == "__main__":
    unittest.main()
