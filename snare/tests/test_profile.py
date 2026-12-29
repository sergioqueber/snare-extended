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

    def test_clone_fallback_uses_only_visible_indexed_resources_within_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "page").write_bytes(b"page")
            (root / "private-file").write_bytes(b"private")
            keys = ("/status_404", "/asset", "/hidden", "/future")
            metadata = {k: {"hash": "page", "headers": [{"Set-Cookie": "copied"}]} for k in keys}
            second = root / "second"
            second.mkdir()
            (second / "page").write_bytes(b"next")
            (second / "meta.json").write_text(json.dumps({"/future": {"hash": "page"}}))
            manifest = root / "profile.json"
            config = dict(type="snapshot-v1", routes={}, fallback="clone", hidden_routes=["/hidden"],
                          not_found="/status_404", edition_file=str(root / "edition"),
                          releases=[{"directory": "second", "routes": {"/future": "/future"}}],
                          max_asset_bytes=12)
            manifest.write_text(json.dumps(config))
            profile = SnapshotProfile(manifest, metadata, root)
            for path in ("/hidden", "/private-file", "/future", "/status_404"):
                self.assertEqual(profile.resolve(path, "GET")[2], 404)
            body, headers, status = profile.resolve("/asset", "HEAD")
            self.assertEqual((body, status), (b"page", 200))
            self.assertNotIn("Set-Cookie", headers)
            self.assertEqual(profile.resolve("/asset", "POST")[2], 405)
            (root / "edition").write_text("2")
            self.assertEqual(profile.resolve("/future", "GET")[0], b"next")
            config["max_asset_bytes"] = 11
            manifest.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                SnapshotProfile(manifest, metadata, root)

    def test_session_route_enforces_declared_methods(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "missing").write_text("missing")
            config = {"type": "snapshot-v1", "routes": {}, "not_found": "missing",
                      "session_routes": {"/saved": {"handler": "saved-edition", "methods": ["GET"]}}}
            manifest = root / "profile.json"
            manifest.write_text(json.dumps(config))
            profile = SnapshotProfile(manifest, {"missing": {"hash": "missing"}}, root)
            self.assertEqual(profile.resolve("/saved", "GET")[1]["Cache-Control"], "no-store")
            _, headers, status = profile.resolve("/saved", "DELETE")
            self.assertEqual((headers["Allow"], status), ("GET", 405))
