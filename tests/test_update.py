"""trader-egx/update.py: installs a project zip, never touching trader/."""

import io
import os
import shutil
import tempfile
import unittest
import zipfile

from _load import load

up = load("trader-egx", "update")


def zip_of(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr("day-trader-skill-main/" + name, text)
    return buf.getvalue()


class Install(unittest.TestCase):
    def test_updates_tools_and_keeps_your_files(self):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "trader-egx"))
            os.makedirs(os.path.join(root, "trader"))
            with open(os.path.join(root, "trader-egx", "day.py"), "w") as fh:
                fh.write("old")
            with open(os.path.join(root, "trader", "config.json"), "w") as fh:
                fh.write("MINE")
            z = zip_of({"trader-egx/day.py": "new", "trader-egx/paper.py": "p", "trader/config.json": "REPO",
                        "../evil.py": "x"})
            changed, added = up.install(z, root)
            self.assertEqual((changed, added), (["trader-egx/day.py"], ["trader-egx/paper.py"]))
            with open(os.path.join(root, "trader", "config.json")) as fh:
                self.assertEqual(fh.read(), "MINE")
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(root), "evil.py")))
            self.assertEqual(up.install(z, root), ([], []))     # a second run changes nothing
        finally:
            shutil.rmtree(root)


if __name__ == "__main__":
    unittest.main()
