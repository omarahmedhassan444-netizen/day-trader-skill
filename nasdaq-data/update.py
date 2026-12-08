#!/usr/bin/env python3
"""Update every NASDAQ tool at once from GitHub, so no file is ever older than the others.

    python3 nasdaq-data/update.py          # from the nasdaq-trader folder

Downloads the whole project (one zip from github.com) and copies its files into this
nasdaq-trader folder: the nasdaq-* skills, tests/, .claude-plugin/, README.md, LICENSE and
.gitignore, and nothing else. Your own files are never touched: everything in trader-us/
(config.json, the logs, the journals, your alerts) stays as it is. Nothing outside this folder
is ever written. Prints what changed. Needs the internet; nothing else.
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

REPO = "omarahmedhassan444-netizen/nasdaq-trader"
URL = "https://github.com/%s/archive/refs/heads/main.zip" % REPO
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # .../nasdaq-trader
PACK = ROOT
ONLY_DIRS = ("tests", ".claude-plugin")                 # plus every nasdaq-* skill folder
ONLY_FILES = ("README.md", "LICENSE", ".gitignore")      # the pack's own files at the top
KEEP = ("trader-us/",)          # the user's own files: never overwritten
SKIP = ("__pycache__/", ".git/")


def allowed(rel):
    """Is this path (inside the project) one of the pack's own files?"""
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in ONLY_FILES
    return parts[0].startswith("nasdaq-") or parts[0] in ONLY_DIRS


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
            if not rel or not allowed(rel) or rel.startswith(KEEP) or any(x in rel for x in SKIP):
                continue
            dest = os.path.normpath(os.path.join(root, rel))
            home = os.path.normpath(root)
            if not dest.startswith(home + os.sep):
                continue    # never write outside this folder ("nasdaq-x/../../evil" included)
            back = os.path.relpath(dest, home).replace(os.sep, "/")
            if back.startswith(KEEP) or not allowed(back):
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
    print("Up to date: %d updated, %d new. Your trader-us/ folder (settings, logs, journals) was not touched."
          % (len(changed), len(added)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
