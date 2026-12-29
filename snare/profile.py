"""Resolve a read-only site from prepared clone resources at startup."""
import json
from pathlib import Path

from multidict import CIMultiDict


class SnapshotProfile:
    def __init__(self, filename, metadata, directory):
        config = json.loads(Path(filename).read_text())
        if config["type"] != "snapshot-v1":
            raise ValueError("Unsupported SNARE profile type")
        self.session_start = config.get("session_start", "first-request")
        if self.session_start not in ("first-request", "session-route"):
            raise ValueError("Unsupported profile session_start policy")
        root = Path(directory).resolve()
        self.max_asset_bytes = config.get("max_asset_bytes", 32 * 1024 * 1024)
        if type(self.max_asset_bytes) is not int or self.max_asset_bytes <= 0:
            raise ValueError("max_asset_bytes must be a positive integer")
        self.asset_bytes = 0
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
        self.actions = config.get("session_routes", {})
        for path, spec in self.actions.items():
            if not path.startswith("/") or "?" in path or any(path in routes for routes in self.editions):
                raise ValueError("Invalid or conflicting session route: " + path)
            methods = spec["methods"]
            if (spec["handler"] != "saved-edition" or not isinstance(methods, list)
                    or not methods or not set(methods) <= {"GET", "HEAD", "POST", "DELETE"}):
                raise ValueError("Unsupported session route configuration")
        self.emulated = config.get("emulated_routes", {})
        for path, spec in self.emulated.items():
            if (not path.startswith("/") or "?" in path or path in self.actions
                    or any(path in routes for routes in self.editions)
                    or not isinstance(spec, dict) or not isinstance(spec.get("handler"), str)
                    or not spec["handler"]):
                raise ValueError("Invalid emulated route: " + path)
            for key, default in (("methods", ["GET", "HEAD"]), ("emulators", [])):
                values = spec.setdefault(key, default)
                if (not isinstance(values, list) or (key == "methods" and not values)
                        or any(not isinstance(v, str) or not v for v in values)):
                    raise ValueError("Invalid " + key + " for " + path)
        self.errors = {404: self.load(root, metadata[config["not_found"]])}
        for status, key in config.get("errors", {}).items():
            self.errors[int(status)] = self.load(root, metadata[key])

    def error(self, status, allow=None):
        messages = {405: b"Method not allowed", 500: b"Internal server error",
                    503: b"Service unavailable"}
        if status in self.errors:
            body, headers = self.errors[status]
            headers = headers.copy()
        else:
            body = messages[status]
            headers = CIMultiDict({"Content-Type": "text/plain"})
        if allow:
            headers["Allow"] = ", ".join(allow)
        return body, headers, status

    def load(self, root, entry):
        path = (root / entry["hash"]).resolve()
        path.relative_to(root)
        headers = CIMultiDict()
        for header in entry.get("headers", []):
            for name, value in header.items():
                if name.lower() not in ("content-length", "transfer-encoding", "set-cookie", "connection"):
                    headers.add(name, value)
        if entry.get("content_type"):
            headers["Content-Type"] = entry["content_type"]
        remaining = self.max_asset_bytes - self.asset_bytes
        if path.stat().st_size > remaining:
            raise ValueError("Prepared resources exceed max_asset_bytes")
        with path.open("rb") as stream:
            body = stream.read(remaining + 1)
        if len(body) > remaining:
            raise ValueError("Prepared resources exceed max_asset_bytes")
        self.asset_bytes += len(body)
        return body, headers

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
        if path in self.emulated:
            methods = self.emulated[path]["methods"]
            if method not in methods:
                return self.error(405, methods)
            return b"", CIMultiDict({"Content-Type": "application/json", "Cache-Control": "no-store",
                                     "X-Content-Type-Options": "nosniff"}), 200
        if path in self.actions:
            methods = self.actions[path]["methods"]
            if method not in methods:
                return self.error(405, methods)
            return b"", CIMultiDict({"Content-Type": "application/json", "Cache-Control": "no-store"}), 200
        if path not in routes:
            return self.error(404)
        if method not in ("GET", "HEAD"):
            return self.error(405, ("GET", "HEAD"))
        body, headers = routes[path]
        return body, headers.copy(), 200
