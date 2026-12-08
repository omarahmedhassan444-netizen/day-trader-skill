#!/usr/bin/env python3
"""Update every NASDAQ tool at once from GitHub, so no file is ever older than the others.

    python3 nasdaq/nasdaq-data/update.py

Downloads the whole project (one zip from github.com), then copies the files of the nasdaq/ folder,
and only those, into your nasdaq/ folder. The EGX tools (trader-*/) are never touched by it, and
neither are your own files: everything in trader-us/ (config.json, the logs, the journals, your
alerts) and in trader/ stays as it is. Prints what changed. Needs the internet; nothing else.
"""

import hashlib
import io
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

REPO = "omarahmedhassan444-netizen/day-trader-skill"
URL = "https://github.com/%s/archive/refs/heads/main.zip" % REPO
PACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # .../day-trader-skill/nasdaq
ROOT = os.path.dirname(PACK)                                           # .../day-trader-skill
ONLY = "nasdaq/"                # the files this updater may write: the NASDAQ pack, nothing else
KEEP = ("trader-us/", "trader/", "nasdaq/trader-us/")   # the user's own files: never overwritten
SKIP = ("__pycache__/", ".git/")


def _digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def install(zip_bytes, root=ROOT):
    """Copy the project files from a GitHub zip into root. -> (changed, added) lists of paths."""
    changed, added = [], []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if not names:
            raise ValueError("the download is empty")
        top = names[0].split("/")[0] + "/"
        for n in names:
            rel = n[len(top):] if n.startswith(top) else None
            if not rel or not rel.startswith(ONLY) or rel.startswith(KEEP) or any(x in rel for x in SKIP):
                continue
            dest = os.path.normpath(os.path.join(root, rel))
            pack = os.path.normpath(os.path.join(root, ONLY))
            if not dest.startswith(pack + os.sep):
                continue    # never write outside nasdaq/ ("nasdaq/../x" included)
            if os.path.relpath(dest, root).replace(os.sep, "/").startswith(KEEP):
                continue
            data = z.read(n)
            if os.path.exists(dest):
                if hashlib.sha256(data).hexdigest() == _digest(dest):
                    continue
                changed.append(rel)
            else:
                added.append(rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest))
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            if os.path.exists(dest):
                shutil.copymode(dest, tmp)
            os.replace(tmp, dest)
    return changed, added


def main():
    print("Downloading the latest tools from github.com ...")
    try:
        with urllib.request.urlopen(URL, timeout=60) as r:
            data = r.read()
    except (urllib.error.URLError, OSError) as e:
        print("Could not reach github.com: %s. Nothing was changed." % getattr(e, "reason", e))
        return 1
    try:
        changed, added = install(data)
    except (zipfile.BadZipFile, ValueError) as e:
        print("The download was not a valid project zip (%s). Nothing was changed." % e)
        return 1
    for p in changed:
        print("  updated  %s" % p)
    for p in added:
        print("  new      %s" % p)
    print("Up to date: %d updated, %d new. Only nasdaq/ was written: your trader-us/ folder (settings, logs, "
          "journals) and the EGX tools were not touched." % (len(changed), len(added)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
