"""Application-specific resource views and synchronous session operations."""
import json
from collections import namedtuple
from pathlib import Path


SessionOperation = namedtuple("SessionOperation", "namespace starts_session apply")


class StaticApplication:
    handlers = {}

    def __init__(self, config, manifest, routes, prepare_routes):
        self.routes = routes
        self.reserved = set(routes)

    def snapshot(self):
        return self.routes, {}

    def operation(self, action, decision_body):
        if action:
            return self.handlers[action][1]
        return None


def saved_edition(state, event):
    method = event["method"]
    if method == "POST":
        state["saved_edition"] = event["publication_edition"]
    elif method == "DELETE":
        state.pop("saved_edition", None)
    saved = state.get("saved_edition")
    event.update(observed_action="saved-edition", saved_edition=saved)
    return {"saved_edition": saved}


class PublicationApplication(StaticApplication):
    handlers = {"saved-edition": ({"GET", "HEAD", "POST", "DELETE"},
                                  SessionOperation("reading-list", True, saved_edition))}

    def __init__(self, config, manifest, routes, prepare_routes):
        super().__init__(config, manifest, routes, prepare_routes)
        self.editions = [routes]
        for release in config.get("releases", []):
            root = (manifest.parent / release["directory"]).resolve()
            entries = json.loads((root / "meta.json").read_text())
            updated = self.editions[-1].copy()
            updated.update(prepare_routes(root, entries, release["routes"]))
            self.editions.append(updated)
            self.reserved.update(updated)
        self.marker = Path(config["edition_file"]) if len(self.editions) > 1 else None

    def snapshot(self):
        edition = 1
        if self.marker:
            try:
                edition = int(self.marker.read_text())
            except FileNotFoundError:
                pass
        if not 1 <= edition <= len(self.editions):
            raise ValueError("Publication state refers to an unavailable edition")
        return self.editions[edition - 1], {"publication_edition": edition}

    def operation(self, action, decision_body):
        if decision_body is None:
            return super().operation(action, decision_body)

        def render(state, event):
            saved = state.get("saved_edition")
            if event["profile_visitor"] is not None:
                event["saved_edition"] = saved
            return dict(decision_body, publication_edition=event["publication_edition"], saved_edition=saved)

        return SessionOperation("reading-list", False, render)


APPLICATIONS = {"static": StaticApplication, "publication": PublicationApplication}
