"""Explicit bridge to the shared media metadata, identity and video conversion helpers."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_path = os.path.join(_here, "iphoto")
if _path not in sys.path:
    sys.path.insert(0, _path)

import media_metadata  # noqa: E402
import photo_id  # noqa: E402
import video_convert  # noqa: E402
