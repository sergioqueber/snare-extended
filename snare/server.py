import asyncio
import json
import logging
import os
import sqlite3

from snare.profile_events import ProfileEvents

from snare.profile import SnapshotProfile
import aiohttp
import aiohttp_jinja2
import jinja2

from aiohttp import web
from aiohttp.web import StaticResource as StaticRoute

from snare.middlewares import SnareMiddleware
from snare.tanner_handler import TannerHandler


class HttpRequestHandler:
    def __init__(self, meta, run_args, snare_uuid, debug=False, keep_alive=75, **kwargs):
        self.run_args = run_args
        self.dir = run_args.full_page_path
        profile = os.environ.get("SNARE_PROFILE")
        self.profile = SnapshotProfile(profile, meta, self.dir) if profile else None
        self.meta = meta
        self.snare_uuid = snare_uuid
        self.logger = logging.getLogger(__name__)
        self.sroute = StaticRoute(name=None, prefix="/", directory=self.dir)
        self.tanner_handler = TannerHandler(run_args, meta, snare_uuid)

    async def submit_slurp(self, data):
        try:
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(verify_ssl=False)) as session:
                r = await session.post(
                    "https://{0}:8080/api?auth={1}&chan=snare_test&msg={2}".format(
                        self.run_args.slurp_host, self.run_args.slurp_auth, data
                    ),
                    json=data,
                    timeout=10.0,
                )
                assert r.status == 200
                r.close()
        except Exception as e:
            self.logger.error("Error submitting slurp: %s", e)

    async def handle_request(self, request):
        self.logger.info("Request path: {0}".format(request.path_qs))
        prepared = edition = action = None
        if self.profile:
            try:
                edition = self.profile.active_edition()
                prepared = self.profile.resolve(request.path, request.method, edition)
                if prepared[2] == 200 and request.path in self.profile.actions:
                    action = self.profile.actions[request.path]["handler"]
            except (OSError, ValueError):
                self.logger.exception("Cannot read publication state")
                prepared = self.profile.error(500)
        data = self.tanner_handler.create_data(request, prepared[2] if prepared else 200)
        if prepared:
            data["application_profile"] = "snapshot-v1"
            if edition is not None:
                data["publication_edition"] = edition
        if request.method == "POST" and not prepared:
            post_data = await request.post()
            self.logger.info("POST data:")
            for key, val in post_data.items():
                self.logger.info("\t- {0}: {1}".format(key, val))
            data["post_data"] = dict(post_data)

        if prepared and request.method == "POST" and request.content_type == "application/x-www-form-urlencoded":
            form = await request.post()
            data["post_data"] = dict(form)

        result_body = None
        if prepared and prepared[2] == 200 and request.path in self.profile.emulated:
            try:
                decision = await self.tanner_handler.submit_data(data, strict=True, endpoint="decision")
                route = self.profile.emulated[request.path]
                if (not isinstance(decision, dict) or decision.get("handler") != route["handler"]
                        or "emulator" not in decision
                        or (decision["emulator"] is not None and decision["emulator"] not in route["emulators"])):
                    raise ValueError("Invalid profiled decision")
                result_body = decision.get("body")
                if result_body is None and route["handler"] == "text-preview" and isinstance(decision.get("text"), str):
                    # Support TANNER's original preview response during a rolling upgrade.
                    result_body = {"text": decision["text"]}
                if not isinstance(result_body, dict):
                    raise ValueError("Expected a JSON object from the profiled handler")
                data["observed_action"] = route["handler"]
                data["selected_emulator"] = decision["emulator"]
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                result_body = None
                prepared = self.profile.error(503)
                data["status"] = 503

        event_result = visitor = None
        try:
            if self.profile:
                visitor, saved = self.events.record(request.cookies.get("sess_uuid"), data, action)
                if result_body is not None:
                    result_body.update(publication_edition=edition, saved_edition=saved)
                    body = json.dumps(result_body).encode()
                    prepared = body, prepared[1], 200
                if action:
                    body = json.dumps({"saved_edition": saved}).encode()
                    prepared = body, prepared[1], 200
            else:
                event_result = await self.tanner_handler.submit_data(data)
        except (sqlite3.Error, BufferError):
            self.logger.exception("Cannot record profile request")
            prepared = self.profile.error(503)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            if not prepared:
                raise
            self.logger.warning("TANNER event delivery failed", exc_info=True)

        # Log the event to slurp service if enabled
        if self.run_args.slurp_enabled:
            await self.submit_slurp(request.path_qs)

        content, headers, status_code = prepared or await self.tanner_handler.parse_tanner_response(
            request.path_qs, event_result["response"]["message"]["detection"]
        )

        if self.run_args.server_header:
            headers["Server"] = self.run_args.server_header

        response = web.Response(body=content, status=status_code, headers=headers)
        if visitor:
            response.set_cookie("sess_uuid", visitor, path="/", httponly=True,
                                max_age=self.events.IDLE_SECONDS)
        elif not self.profile:
            message = event_result["response"]["message"]
            if isinstance(message, dict):
                token = message.get("sess_uuid")
                if token and token != request.cookies.get("sess_uuid"):
                    response.set_cookie("sess_uuid", token, path="/", httponly=True)
        return response

    async def start(self):
        app = web.Application()
        app.add_routes([web.route("*", "/{tail:.*}", self.handle_request)])
        aiohttp_jinja2.setup(app, loader=jinja2.FileSystemLoader(self.dir))
        middleware = SnareMiddleware(
            error_404=self.meta["/status_404"].get("hash"),
            headers=self.meta["/status_404"].get("headers", []),
            server_header=self.run_args.server_header,
        )
        if not self.profile:
            middleware.setup_middlewares(app)

        if self.profile:
            directory = os.path.join(self.run_args.path, "snare", "profile-state")
            os.makedirs(directory, mode=0o700, exist_ok=True)
            self.events = ProfileEvents(os.path.join(directory, "events.sqlite"), self.tanner_handler.submit_data,
                                        session_start=self.profile.session_start)

        async def close_client(app):
            if self.profile:
                await self.events.close()
            await self.tanner_handler.close()

        app.on_cleanup.append(close_client)

        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, self.run_args.host_ip, self.run_args.port)

        await site.start()
        names = sorted(str(s.name) for s in self.runner.sites)
        print("======== Running on {} ========\n" "(Press CTRL+C to quit)".format(", ".join(names)))

    async def stop(self):
        await self.runner.cleanup()
