import json
import tempfile
import unittest
from pathlib import Path

from snare.profile import SnapshotProfile


class ProfileTests(unittest.TestCase):
    def test_prepared_resources_and_routing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "home").write_bytes(b"<p>Home</p>")
            (root / "missing").write_bytes(b"Missing")
            manifest = root / "profile.json"
            manifest.write_text(json.dumps({"type": "snapshot-v1", "routes": {"/": "home"},
                                            "not_found": "missing"}))
            profile = SnapshotProfile(manifest, {k: {"hash": k} for k in ("home", "missing")}, root)
            (root / "home").unlink()
            body, headers, status = profile.resolve("/", "GET")
            self.assertEqual((body, status), (b"<p>Home</p>", 200))
            headers.add("Set-Cookie", "visitor=a")
            self.assertNotIn("Set-Cookie", profile.resolve("/", "HEAD")[1])
            self.assertEqual(profile.resolve("/missing", "GET")[2], 404)
            _, headers, status = profile.resolve("/", "POST")
            self.assertEqual((status, headers["Allow"]), (405, "GET, HEAD"))

    def test_publication_switch_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "edition"
            manifest = root / "profile.json"
            bundle = root / "second"
            bundle.mkdir()
            (root / "home").write_bytes(b"first")
            (bundle / "home").write_bytes(b"second")
            metadata = {"page": {"hash": "home"}}
            (bundle / "meta.json").write_text(json.dumps(metadata))
            manifest.write_text(json.dumps({
                "type": "snapshot-v1", "edition_file": str(state), "not_found": "page",
                "routes": {"/": "page", "/releases/1": "page"},
                "releases": [{"directory": "second", "routes": {"/": "page", "/releases/2": "page"}}],
            }))
            profile = SnapshotProfile(manifest, metadata, root)
            self.assertEqual(profile.resolve("/", "GET")[0], b"first")
            self.assertEqual(profile.resolve("/releases/2", "GET")[2], 404)
            state.write_text("2")
            for sensor in (profile, SnapshotProfile(manifest, metadata, root)):
                self.assertEqual(sensor.resolve("/", "GET")[0], b"second")
                self.assertEqual(sensor.resolve("/releases/2", "GET")[0], b"second")
                self.assertEqual(sensor.resolve("/releases/1", "GET")[0], b"first")
            state.unlink()
            self.assertEqual(profile.resolve("/", "GET")[0], b"first")
