import re
import os
import multidict
import json
import logging
import aiohttp

from urllib.parse import unquote
from bs4 import BeautifulSoup
from snare.html_handler import HtmlHandler


class TannerHandler:
    def __init__(self, run_args, meta, snare_uuid):
        self.client = None
        self.run_args = run_args
        self.meta = meta
        self.dir = run_args.full_page_path
        self.snare_uuid = snare_uuid
        self.html_handler = HtmlHandler(run_args.no_dorks, run_args.tanner)
        self.logger = logging.getLogger(__name__)

    def create_data(self, request, response_status):
        data = dict(
            method=None,
            path=None,
            headers=None,
            uuid=self.snare_uuid.decode("utf-8"),
            peer=None,
            status=response_status,
        )
        if request.transport:
            peer = dict(
                ip=request.transport.get_extra_info("peername")[0],
                port=request.transport.get_extra_info("peername")[1],
            )
            data["peer"] = peer
        if request.path:
            # FIXME request.headers is a CIMultiDict, so items with the same
            # key will be overwritten when converting to dictionary
            header = {key: value for (key, value) in request.headers.items()}
            data["method"] = request.method
            data["headers"] = header
            data["path"] = request.path_qs
            if request.cookies:
                data["cookies"] = dict(request.cookies)
        return data

    async def submit_data(self, data, strict=False, endpoint="event"):
        if self.client is None:
            self.client = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        response = await self.client.post(
            "http://{0}:8090/{1}".format(self.run_args.tanner, endpoint), json=data, timeout=10.0
        )
        try:
            if strict:
                response.raise_for_status()
            return await response.json()
        except (json.decoder.JSONDecodeError, aiohttp.client_exceptions.ContentTypeError) as error:
            if strict:
                raise
            self.logger.error("Error submitting data: %s %s", error, data)
            return {"response": {"message": {"detection": {"name": "index", "type": 1}}}}
        finally:
            response.release()

    async def profile_decision(self, data, route):
        decision = await self.submit_data(data, strict=True, endpoint="decision")
        if (not isinstance(decision, dict) or decision.get("handler") != route["handler"]
                or "emulator" not in decision
                or (decision["emulator"] is not None and decision["emulator"] not in route["emulators"])):
            raise ValueError("Invalid profiled decision")
        body = decision.get("body")
        if body is None and route["handler"] == "text-preview" and isinstance(decision.get("text"), str):
            # Older backends returned the preview text directly.
            body = {"text": decision["text"]}
        if not isinstance(body, dict):
            raise ValueError("Expected a JSON object from the profiled handler")
        return body, decision["emulator"]

    async def close(self):
        if self.client is not None:
            await self.client.close()
            self.client = None

    async def parse_tanner_response(self, requested_name, detection):
        content = None
        status_code = 200
        headers = multidict.CIMultiDict()
        # Creating a regex object for the pattern of multiple contiguous forward slashes
        p = re.compile("/+")
        # Substituting all occurrences of the pattern with single forward slash
        requested_name = p.sub("/", requested_name)

        if detection["type"] == 1:
            possible_requests = [requested_name]
            query_start = requested_name.find("?")
            if query_start != -1:
                possible_requests.append(requested_name[:query_start])

            file_name = None
            for requested_name in possible_requests:
                if requested_name == "/":
                    requested_name = self.run_args.index_page
                if requested_name[-1] == "/":
                    requested_name = requested_name[:-1]
                requested_name = unquote(requested_name)
                try:
                    file_name = self.meta[requested_name]["hash"]
                    for header in self.meta[requested_name].get("headers", []):
                        for key, value in header.items():
                            headers.add(key, value)
                    # overwrite headers with legacy content-type if present and not none
                    content_type = self.meta[requested_name].get("content_type")
                    if content_type:
                        headers["Content-Type"] = content_type
                except KeyError:
                    pass
                else:
                    break

            if not file_name:
                status_code = 404
            else:
                path = os.path.join(self.dir, file_name)
                if os.path.isfile(path):
                    with open(path, "rb") as fh:
                        content = fh.read()
                    if headers.get("Content-Type", "").startswith("text/html"):
                        content = await self.html_handler.handle_content(content)

        elif detection["type"] == 2:
            payload_content = detection["payload"]
            if payload_content["page"]:
                try:
                    file_name = self.meta[payload_content["page"]]["hash"]
                    for header in self.meta[payload_content["page"]].get("headers", []):
                        for key, value in header.items():
                            headers.add(key, value)
                    # overwrite headers with legacy content-type if present and not none
                    content_type = self.meta[payload_content["page"]].get("content_type")
                    if content_type:
                        headers["Content-Type"] = content_type
                    page_path = os.path.join(self.dir, file_name)
                    with open(page_path, encoding="utf-8") as p:
                        content = p.read()
                except KeyError:
                    content = "<html><body></body></html>"
                    headers["Content-Type"] = "text/html"

                soup = BeautifulSoup(content, "html.parser")
                script_tag = soup.new_tag("div")
                script_tag.append(BeautifulSoup(payload_content["value"], "html.parser"))
                soup.body.append(script_tag)
                content = str(soup).encode()
            else:
                content_type = "text/plain"
                if content_type:
                    headers["Content-Type"] = content_type
                content = payload_content["value"].encode("utf-8")

            if "headers" in payload_content:
                # overwrite local headers with the tanner-provided ones
                headers.update(payload_content["headers"])

        else:  # type 3
            payload_content = detection["payload"]
            status_code = payload_content["status_code"]

        return content, headers, status_code
