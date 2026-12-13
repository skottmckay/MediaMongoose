"""Fills the thumbnail cache (both grid sizes) for every photo and video that is on this machine, so the grid is fast
and still has a picture for each one after OneDrive turns files online-only. Safe to stop and re-run: thumbnails that
exist are skipped. Online-only files are left alone (reading them would download them).

    python warm_thumbnails.py [--config PATH] [--workers 4]
"""
import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import config
import library
import media


def warm(index, thumbs, workers=4, report=print, every=500):
    """Makes the thumbnails; returns (items done, items skipped as online-only, [(item, error)])."""
    todo = [i for i in index.items if library.is_local(i.path)]
    skipped = len(index.items) - len(todo)
    failures, done = [], 0

    def one(item):
        for size in media.THUMB_SIZES:
            thumbs.thumbnail(item, size)

    with ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(one, item): item for item in todo}
        for future in as_completed(futures):
            done += 1
            error = future.exception()
            if error:
                failures.append((futures[future], error))
            if done % every == 0:
                report("  %d / %d" % (done, len(todo)))
    return len(todo) - len(failures), skipped, failures


def folder_size(path):
    return sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(path) for f in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)

    cfg = config.load(args.config)
    index = library.Index(cfg)
    index.scan()
    started = time.time()
    print("%d items in the library" % len(index.items))
    made, skipped, failures = warm(index, media.Media(cfg), args.workers)
    print("%d items have thumbnails, %d online-only skipped, %d failed; %.0f s, cache %.0f MB" % (
        made, skipped, len(failures), time.time() - started,
        folder_size(cfg.cache_path("cache", "thumbs")) / 1e6))
    for item, error in failures[:20]:
        print("  FAILED %s: %s: %s" % (item.path, type(error).__name__, error))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
