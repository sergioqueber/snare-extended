"""Resolve a read-only site from prepared clone resources at startup."""
import json
from pathlib import Path

from multidict import CIMultiDict


class SnapshotProfile:
    def __init__(self, filename, metadata, directory):
        config = json.loads(Path(filename).read_text())
        if config["type"] != "snapshot-v1":
            raise ValueError("Unsupported SNARE profile type")
        root = Path(directory).resolve()
        self.routes = {}
        assets = {}
        for route, key in config["routes"].items():
            if not route.startswith("/") or "?" in route:
                raise ValueError("Expected an absolute route path")
            if key not in assets:
                assets[key] = self.load(root, metadata[key])
            self.routes[route] = assets[key]
        # Later editions replace only explicitly listed routes. Older permanent
        # links keep referencing the bytes prepared for their original edition.
        self.editions = [self.routes]
        for release in config.get("releases", []):
            bundle = (Path(filename).parent / release["directory"]).resolve()
            entries = json.loads((bundle / "meta.json").read_text())
            routes = self.editions[-1].copy()
            prepared = {}
            for route, key in release["routes"].items():
                if not route.startswith("/") or "?" in route:
                    raise ValueError("Expected an absolute release route")
                if key not in prepared:
                    prepared[key] = self.load(bundle, entries[key])
                routes[route] = prepared[key]
            self.editions.append(routes)
        self.state = Path(config["edition_file"]) if len(self.editions) > 1 else None
        self.missing = self.load(root, metadata[config["not_found"]])

    @staticmethod
    def load(root, entry):
        path = (root / entry["hash"]).resolve()
        path.relative_to(root)
        headers = CIMultiDict()
        for header in entry.get("headers", []):
            for name, value in header.items():
                if name.lower() not in ("content-length", "transfer-encoding", "set-cookie", "connection"):
                    headers.add(name, value)
        if entry.get("content_type"):
            headers["Content-Type"] = entry["content_type"]
        return path.read_bytes(), headers

    def active_edition(self):
        if self.state is None:
            return 1
        try:
            edition = int(self.state.read_text())
        except FileNotFoundError:
            return 1
        if not 1 <= edition <= len(self.editions):
            raise ValueError("Publication state refers to an unavailable edition")
        return edition

    def resolve(self, path, method, edition=None):
        routes = self.editions[(self.active_edition() if edition is None else edition) - 1]
        if path not in routes:
            body, headers = self.missing
            return body, headers.copy(), 404
        if method not in ("GET", "HEAD"):
            return b"Method not allowed", CIMultiDict({"Allow": "GET, HEAD", "Content-Type": "text/plain"}), 405
        body, headers = routes[path]
        return body, headers.copy(), 200
