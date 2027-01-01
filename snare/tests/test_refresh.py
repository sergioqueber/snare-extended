import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from multidict import CIMultiDict

from snare.refresh import OriginRefresh


class RefreshTests(unittest.TestCase):
    def test_interrupted_candidate_and_restart(self):
        async def scenario(directory):
            state = {"revision": "1", "broken": False}
            requests = []

            async def page(req):
                version = state["revision"]
                requests.append((req.path, req.headers.get("If-None-Match")))
                headers = {"ETag": '"' + version + '"', "X-Revision": version}
                if state["broken"] and req.path == "/notes":
                    return web.Response(status=503, headers=headers)
                if req.headers.get("If-None-Match") == headers["ETag"]:
                    headers.update(state.get("revalidation_headers", {}))
                    return web.Response(status=304, headers=headers)
                return web.Response(body=version.encode(), headers=headers, content_type="text/plain")

            async def prepare_response(req, response):
                # aiohttp 3.7 can add a default Content-Type while preparing a 304.
                # Exercise an omitted header on the wire unless the fixture supplies it.
                if response.status == 304 and "Content-Type" not in state.get("revalidation_headers", {}):
                    response.headers.pop("Content-Type", None)

            app = web.Application()
            app.on_response_prepare.append(prepare_response)
            app.router.add_get("/{tail:.*}", page)
            origin = TestServer(app)
            await origin.start_server()
            config = dict(origin=str(origin.make_url("/")), resources={"/": "/", "/notes": "/notes"},
                          version_header="X-Revision")

            class Profile:
                clone = {}
                actions = emulated = {}
                hidden = set()
                asset_bytes = 2
                max_asset_bytes = 20
                public_path = staticmethod(lambda p: p.startswith("/"))

                def snapshot(self):
                    return {p: (b"1", CIMultiDict({"Content-Type": "text/plain"}))
                            for p in config["resources"]}, {"publication_edition": 1}

            profile = Profile()
            profile.application = profile
            refresh = OriginRefresh(config, profile)
            refresh.restore(directory)
            try:
                async with aiohttp.ClientSession() as client:
                    await refresh.poll(client)
                    await refresh.poll(client)
                    self.assertEqual(requests[-2:], [("/", '"1"'), ("/notes", '"1"')])
                    self.assertEqual(refresh.view[0]["/"][1]["Content-Type"], "text/plain")
                    self.assertEqual(refresh.generation, 1)
                    state.update(revision="2", broken=True)
                    with self.assertRaises(ValueError):
                        await refresh.poll(client)
                    self.assertEqual(refresh.view[0]["/"][0], b"1")
                    self.assertEqual(refresh.generation, 1)
                    state["broken"] = False
                    await refresh.poll(client)
                    self.assertEqual(refresh.view[0]["/notes"][0], b"2")
                    self.assertEqual(refresh.view[1]["publication_edition"], 2)

                    modified = "Tue, 15 Nov 1994 12:45:26 GMT"
                    state["revalidation_headers"] = {"Last-Modified": modified}
                    await refresh.poll(client)
                    self.assertEqual(refresh.entries["/"][3], modified)
                    self.assertEqual(refresh.generation, 2)

                    state["revalidation_headers"] = {"Content-Type": "text/html", "ETag": 'W/"2"'}
                    await refresh.poll(client)
                    body, headers = refresh.view[0]["/"]
                    self.assertEqual(body, b"2")
                    self.assertEqual(headers["Content-Type"], "text/html")
                    self.assertEqual(refresh.entries["/"][3], modified)
                    self.assertEqual(refresh.generation, 3)
            finally:
                refresh.db.close()
                await origin.close()
            restored = OriginRefresh(config, profile)
            restored.restore(directory)
            try:
                self.assertEqual(restored.view, refresh.view)
                self.assertEqual(restored.entries, refresh.entries)
                self.assertEqual(restored.entries["/"][2], 'W/"2"')
            finally:
                restored.db.close()

        loop = asyncio.new_event_loop()
        try:
            with TemporaryDirectory() as tmp:
                loop.run_until_complete(scenario(Path(tmp)))
        finally:
            loop.close()
