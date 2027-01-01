"""Resolve a read-only site from prepared clone resources at startup."""
import json
from pathlib import Path

from multidict import CIMultiDict

from snare.profile_applications import APPLICATIONS
from snare.refresh import OriginRefresh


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
        self._assets = {}
        self.fallback = config.get("fallback", "not-found")
        
        if self.fallback not in ("not-found", "clone"):
            raise ValueError("Unsupported profile fallback")
        application = config.get("application", "publication")
        
        if application not in APPLICATIONS:
            raise ValueError("Unknown profile application")
        
        if application == "static" and ("edition_file" in config or config.get("releases")):
            raise ValueError("Static application does not support publication releases")
        routes = self.prepare_routes(root, metadata, config["routes"])
        self.application = APPLICATIONS[application](config, Path(filename), routes, self.prepare_routes)
        self.actions = config.get("session_routes", {})
        
        for path, spec in self.actions.items():
            if not self.public_path(path) or path in self.application.reserved:
                raise ValueError("Invalid or conflicting session route: " + path)
            methods = spec["methods"]
            if (spec["handler"] not in self.application.handlers or not isinstance(methods, list)
                    or not methods or not set(methods) <= self.application.handlers[spec["handler"]][0]):
                raise ValueError("Unsupported session route configuration")
        
        self.emulated = config.get("emulated_routes", {})
        
        for path, spec in self.emulated.items():
            if (not self.public_path(path) or path in self.actions
                    or path in self.application.reserved
                    or not isinstance(spec, dict) or not isinstance(spec.get("handler"), str)
                    or not spec["handler"]):
                raise ValueError("Invalid emulated route: " + path)
            for key, default in (("methods", ["GET", "HEAD"]), ("emulators", [])):
                values = spec.setdefault(key, default)
                if (not isinstance(values, list) or (key == "methods" and not values)
                        or any(not isinstance(v, str) or not v for v in values)):
                    raise ValueError("Invalid " + key + " for " + path)
        
        errors = {404: config["not_found"]}
        errors.update({int(status): key for status, key in config.get("errors", {}).items()})
        self.errors = {status: self.asset(root, metadata, key) for status, key in errors.items()}
        hidden = config.get("hidden_routes", [])

        if not isinstance(hidden, list) or not all(self.public_path(path) for path in hidden):
            raise ValueError("Invalid hidden_routes")
        
        declared = self.application.reserved | set(self.actions) | set(self.emulated)
        
        if declared.intersection(hidden):
            raise ValueError("A hidden route cannot also be declared")
        self.hidden = set(hidden) | set(errors.values()) | {"/status_404"}
        self.clone = {}

        if self.fallback == "clone":
            excluded = declared | set(hidden) | set(errors.values()) | {"/status_404"}
            self.clone = {path: self.asset(root, metadata, path) for path in metadata
                          if self.public_path(path) and path not in excluded}

        if "refresh" in config and ("edition_file" in config or config.get("releases")):
            raise ValueError("Choose automatic refresh or prepared releases")
        self.refresh = OriginRefresh(config["refresh"], self) if "refresh" in config else None

    def snapshot(self):
        return self.refresh.view if self.refresh else self.application.snapshot()

    @staticmethod
    def public_path(path):
        return (isinstance(path, str) and path.startswith("/") and not path.startswith("//")
                and "?" not in path and "#" not in path and not {".", ".."}.intersection(path.split("/")))

    def asset(self, root, entries, key):
        identity = (root, key)
        if identity not in self._assets:
            self._assets[identity] = self.load(root, entries[key])
        return self._assets[identity]

    def prepare_routes(self, root, entries, mapping):
        if not all(self.public_path(path) for path in mapping):
            raise ValueError("Expected an absolute route path")
        return {path: self.asset(root, entries, key) for path, key in mapping.items()}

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

    def resolve(self, path, method, snapshot=None):
        routes, _ = snapshot if snapshot is not None else self.snapshot()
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
        resource = routes.get(path)
        if resource is None and not self.refresh:
            resource = self.clone.get(path)
        if resource is None:
            return self.error(404)
        if method not in ("GET", "HEAD"):
            return self.error(405, ("GET", "HEAD"))
        body, headers = resource
        return body, headers.copy(), 200
