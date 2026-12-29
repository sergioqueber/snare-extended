import unittest
from unittest.mock import Mock, patch
import asyncio
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import multidict
import os
import aiohttp
from aiohttp.http_parser import RawRequestMessage
from aiohttp import HttpVersion
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from yarl import URL
from snare.server import HttpRequestHandler
from snare.profile_events import ProfileEvents
from snare.utils.asyncmock import AsyncMock
from snare.utils.page_path_generator import generate_unique_path


class TestHandleRequest(unittest.TestCase):
    def setUp(self):
        meta = {}
        run_args = argparse.ArgumentParser()
        run_args.add_argument("--tanner")
        run_args.add_argument("--page-dir")
        self.main_page_path = generate_unique_path()
        os.makedirs(self.main_page_path)
        self.page_dir = self.main_page_path.rsplit("/")[-1]
        args = run_args.parse_args(["--page-dir", self.page_dir])
        args_dict = vars(args)
        args_dict["full_page_path"] = self.main_page_path
        uuid = "9c10172f-7ce2-4fb4-b1c6-abc70141db56".encode("utf-8")
        args.tanner = "tanner.mushmush.org"
        args.no_dorks = True
        args.server_header = "test_server"
        args.slurp_enabled = True
        self.handler = HttpRequestHandler(meta, args, uuid)
        self.request_data = {
            "method": "GET",
            "path": "/",
            "headers": {
                "Host": "test_host",
                "Content-Type": "test_type",
            },
            "status": 200,
            "cookies": {
                "sess_uuid": "prev_test_uuid",
            },
        }
        self.loop = asyncio.new_event_loop()
        self.response_content = "<html><body></body></html>"
        self.response_headers = multidict.CIMultiDict([("Content-Type", "text/html")])
        self.response_status = 200
        event_result = dict(response=dict(message=dict(detection={"type": 1}, sess_uuid="test_uuid")))
        RequestHandler = Mock()
        protocol = RequestHandler()
        message = RawRequestMessage(
            method="POST",
            path="/",
            version=HttpVersion(major=1, minor=1),
            headers=self.request_data["headers"],
            raw_headers=None,
            should_close=None,
            compression=None,
            upgrade=None,
            chunked=None,
            url=URL("http://test_url/"),
        )
        self.request = web.Request(
            message=message,
            payload=None,
            protocol=protocol,
            payload_writer=None,
            task="POST",
            loop=self.loop,
        )
        self.handler.tanner_handler.create_data = Mock(return_value=self.request_data)
        self.handler.tanner_handler.submit_data = AsyncMock(return_value=event_result)
        self.handler.submit_slurp = AsyncMock()
        web.Response.add_header = Mock()
        web.Response.write = Mock()
        web.Response.send_headers = Mock()
        web.Response.write_eof = AsyncMock()
        aiohttp.streams.EmptyStreamReader.read = AsyncMock(return_value=b"con1=test1&con2=test2")
        self.handler.tanner_handler.parse_tanner_response = AsyncMock(
            return_value=(
                self.response_content,
                self.response_headers,
                self.response_status,
            )
        )

    def test_create_request_data(self):
        async def test():
            await self.handler.handle_request(self.request)

        self.loop.run_until_complete(test())
        self.handler.tanner_handler.create_data.assert_called_with(self.request, 200)

    def test_submit_request_data(self):
        async def test():
            await self.handler.handle_request(self.request)

        self.loop.run_until_complete(test())
        self.handler.tanner_handler.submit_data.assert_called_with(self.request_data)

    def test_submit_request_slurp(self):
        async def test():
            await self.handler.handle_request(self.request)

        self.loop.run_until_complete(test())
        self.handler.submit_slurp.assert_called_with(self.request.path_qs)

    def test_parse_response(self):
        async def test():
            await self.handler.handle_request(self.request)

        self.loop.run_until_complete(test())
        self.handler.tanner_handler.parse_tanner_response.assert_called_with(self.request.path_qs, {"type": 1})

    def test_no_prev_sess_uuid(self):
        self.request_data = {
            "method": "GET",
            "path": "/",
            "headers": {
                "Host": "test_host",
                "Content-Type": "test_type",
            },
            "status": 200,
        }
        self.handler.tanner_handler.create_data = Mock(return_value=self.request_data)

        async def test():
            await self.handler.handle_request(self.request)

        self.loop.run_until_complete(test())
        self.handler.tanner_handler.parse_tanner_response.assert_called_with(self.request.path_qs, {"type": 1})

    def tearDown(self):
        shutil.rmtree(self.main_page_path)


class TestProfileTransactionFailure(unittest.TestCase):
    def test_outbox_insert_failure_rolls_back_visitor_and_withholds_cookie(self):
        async def scenario(root):
            manifest = root / "profile.json"
            manifest.write_text(json.dumps({
                "type": "snapshot-v1", "routes": {}, "not_found": "missing",
                "session_start": "session-route", "fallback": "clone",
                "session_routes": {"/saved": {"handler": "saved-edition", "methods": ["GET", "POST", "DELETE"]}},
            }))
            (root / "missing").write_text("missing")
            args = argparse.Namespace(full_page_path=str(root), no_dorks=True, tanner="localhost",
                                      slurp_enabled=False, server_header=None)
            with patch.dict(os.environ, SNARE_PROFILE=str(manifest)):
                handler = HttpRequestHandler({key: {"hash": "missing"} for key in ("missing", "/asset", "/saved")},
                                             args, b"test-sensor")

            async def offline(event, strict):
                await asyncio.Future()

            handler.events = ProfileEvents(":memory:", offline, session_start=handler.profile.session_start)
            db = handler.events.db
            transport = Mock()
            transport.get_extra_info.return_value = ("127.0.0.1", 12345)

            async def request(method, cookie=None, path="/saved"):
                headers = {"Cookie": "sess_uuid=" + cookie} if cookie else {}
                req = make_mocked_request(method, path, headers=headers, transport=transport)
                return await handler.handle_request(req)

            try:
                with patch("snare.profile_events.time.time", return_value=100):
                    created = await request("POST")
                self.assertEqual(created.status, 200)
                visitor = created.cookies["sess_uuid"].value
                with patch("snare.profile_events.time.time", return_value=110):
                    asset = await request("GET", visitor, "/asset")
                    self.assertEqual((asset.status, asset.body), (200, b"missing"))
                    self.assertEqual(asset.cookies["sess_uuid"].value, visitor)
                    denied = await request("PUT", visitor)
                    self.assertEqual((denied.status, denied.headers["Allow"]), (405, "GET, POST, DELETE"))
                    selection = await request("GET", visitor)
                    self.assertEqual(json.loads(selection.body), {"saved_edition": 1})
                events = [json.loads(payload) for payload, in db.execute("SELECT payload FROM pending ORDER BY sequence")]
                self.assertEqual([e["status"] for e in events], [200, 200, 405, 200])
                self.assertEqual({e["profile_visitor"] for e in events}, {visitor})
                self.assertEqual(len({e["event_id"] for e in events}), 4)
                # Fail the last write, after the visitor and saved selection have been updated.
                db.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON pending
                              BEGIN SELECT RAISE(ABORT, 'outbox insert failed'); END""")
                for method, cookie in [("POST", None), ("DELETE", visitor)]:
                    with self.subTest(method=method), patch("snare.profile_events.time.time", return_value=130):
                        response = await request(method, cookie)
                        self.assertEqual(response.status, 503)
                        self.assertFalse(response.cookies)
                        self.assertNotIn("Set-Cookie", response.headers)
                        stored = db.execute("SELECT token, expires, app_state FROM visitors").fetchall()
                        self.assertEqual(len(stored), 1)
                        token, expiry, state = stored[0]
                        self.assertEqual((token, expiry), (visitor, 110 + ProfileEvents.IDLE_SECONDS))
                        self.assertEqual(json.loads(state), {"reading-list": {"saved_edition": 1}})
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM pending").fetchone()[0], 4)
            finally:
                await handler.events.close()

        loop = asyncio.new_event_loop()
        try:
            with TemporaryDirectory() as directory:
                loop.run_until_complete(scenario(Path(directory)))
        finally:
            loop.close()
