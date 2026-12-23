#!/usr/bin/env python3
"""Apply the RAZ port overlay on top of the pinned Cherrygram source tree.

The overlay contains every file changed or added for RAZ on top of Cherrygram
commit 7686fe17d85d8cf9529e21fcc1117f7db05bb08d (Telegram 13.4.6 base).
It keeps Cherrygram UI features and re-applies RAZ features (RAZ Settings,
RAZ Vault, RAZ Lock, RAZ AI, online translator, privacy, media, proxy,
calendar, Jalali/Hijri, local premium, backups, etc.).
"""
from __future__ import print_function

import os
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OVERLAY = ROOT / "assets" / "raz-port" / "overlay.tar.xz"
DELETED = ROOT / "assets" / "raz-port" / "deleted.txt"
DEFAULT_APP_ID = "4"
DEFAULT_APP_HASH = "014b35b6184100b085b0d0572f9b5103"


def fail(message):
    print("ERROR: " + message, file=sys.stderr)
    sys.exit(1)


def main():
    if len(sys.argv) != 2:
        fail("Usage: TG_API_ID=... TG_API_HASH=... python3 scripts/apply_cherrygram_port.py <cherrygram-dir>")
    upstream = Path(sys.argv[1]).resolve()
    if not upstream.is_dir():
        fail("Source folder does not exist: %s" % upstream)
    if not OVERLAY.is_file():
        fail("Overlay archive is missing: %s" % OVERLAY)

    with tarfile.open(str(OVERLAY)) as archive:
        for member in archive.getmembers():
            target = (upstream / member.name).resolve()
            if not str(target).startswith(str(upstream) + os.sep):
                fail("Overlay contains an unsafe path: %s" % member.name)
        archive.extractall(str(upstream))

    if DELETED.is_file():
        for line in DELETED.read_text(encoding="utf-8").splitlines():
            rel = line.strip()
            if not rel:
                continue
            target = upstream / rel
            if target.is_file():
                target.unlink()

    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    allow_test = os.environ.get("RAZ_ALLOW_UPSTREAM_TEST_API", "") == "1"
    if api_id or api_hash:
        if not api_id.isdigit() or int(api_id) <= 0:
            fail("TG_API_ID is invalid")
        if len(api_hash) != 32 or any(c not in "0123456789abcdefABCDEF" for c in api_hash):
            fail("TG_API_HASH is invalid")
    else:
        if not allow_test:
            fail("TG_API_ID/TG_API_HASH are missing. For a test-only build, explicitly set RAZ_ALLOW_UPSTREAM_TEST_API=1.")
        api_id = DEFAULT_APP_ID
        api_hash = DEFAULT_APP_HASH

    extra = upstream / "TMessagesProj/src/main/java/uz/unnarsx/cherrygram/Extra.kt"
    if not extra.is_file():
        fail("Extra.kt was not extracted from the overlay")
    source = extra.read_text(encoding="utf-8")
    updated, count_id = _replace_return(source, "getAppID", api_id)
    updated, count_hash = _replace_return(updated, "getAppHash", '"%s"' % api_hash)
    if count_id != 1 or count_hash != 1:
        fail("Could not patch Extra.kt API credentials (id=%d hash=%d)" % (count_id, count_hash))
    extra.write_text(updated, encoding="utf-8")

    # TMessagesProj_App/build.gradle loads this file before every build.
    (upstream / "secrets_for_ci.env").write_text("", encoding="utf-8")
    print("Applied RAZ overlay to %s" % upstream)


def _replace_return(source, function_name, value):
    marker = "fun %s() : " % function_name
    start = source.find(marker)
    if start < 0:
        return source, 0
    ret = source.find("return ", start)
    if ret < 0:
        return source, 0
    end = source.find("\n", ret)
    if end < 0:
        end = len(source)
    source = source[:ret] + "return " + value + source[end:]
    return source, 1


if __name__ == "__main__":
    main()
