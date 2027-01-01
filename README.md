SNARE
=====

[![Documentation Status](https://readthedocs.org/projects/snare/badge/?version=latest)](http://snare.readthedocs.io/en/latest/?badge=latest)
[![Build Status](https://travis-ci.org/mushorg/snare.svg?branch=master)](https://travis-ci.org/mushorg/snare)
[![Coverage Status](https://coveralls.io/repos/github/mushorg/snare/badge.svg?branch=master)](https://coveralls.io/github/mushorg/snare?branch=master)

_**Super Next generation Advanced Reactive honEypot**_

About
-----

SNARE is a web application honeypot sensor attracting all sort of maliciousness from the Internet.

Documentation
--------------

The documentation can be found [here](http://snare.readthedocs.io).

Basic Concepts
--------------

- Surface first. Focus on the attack surface generation.
- Sensors and masters. Lightweight collectors (SNARE) and central decision maker (tanner).

Getting started
---------------

- You need Python3.6 to run SNARE
- This was tested with a recent Ubuntu based Linux.

#### Steps to setup

1. Get SNARE: `git clone https://github.com/mushorg/snare.git` and `cd snare`
2. [Optional] Make virtual environment: `python3 -m venv venv`
3. [Optional] Activate virtual environment: `. venv/bin/activate`

**Note:** Do not use sudo with below commands if you're running snare in virtual environment.

4. Install requirements: `sudo pip3 install -r requirements.txt`
5. Setup snare: `sudo python3 setup.py install`
6. Clone a page: `sudo clone --target http://example.com --path <path to base dir>`
7. Run SNARE: `sudo snare --port 8080 --page-dir example.com --path <path to base dir>`
8. Test: Visit http://localhost:8080/index.html
9. (Optionally) Have your own [tanner](https://github.com/mushorg/tanner) service running.

[Note : Cloner clones the whole website, to restrict to a desired depth of cloning add `--max-depth` parameter]

#### Docker build instructions

1. Change current directory to `snare` project directory
2. `docker-compose build`
3. `docker-compose up`
4. Snare will start on 0.0.0.0 with port 80.
More information about running `docker-compose` can be found [here.](https://docs.docker.com/compose/gettingstarted/)

In case of an error while running `docker-compose up`, check the availability of port 80, if it is occupied then refer to Docker documentation to change the default port.

You obviously want to bind to 0.0.0.0 and port 80 when running in _production_.

## Testing

In order to run the tests and receive a test coverage report, we recommend running `pytest`:

```
    pip install pytest pytest-cov
    sudo pytest --cov-report term-missing --cov=snare snare/tests/
```

## Sample Output

```shell

    # sudo snare --port 8080 --page-dir example.com

       _____ _   _____    ____  ______
      / ___// | / /   |  / __ \/ ____/
      \__ \/  |/ / /| | / /_/ / __/
     ___/ / /|  / ___ |/ _, _/ /___
    /____/_/ |_/_/  |_/_/ |_/_____/


    privileges dropped, running as "nobody:nogroup"
    serving with uuid 9c10172f-7ce2-4fb4-b1c6-abc70141db56
    Debug logs will be stored in /opt/snare/snare.log
    Error logs will be stored in /opt/snare/snare.err
    ======== Running on http://127.0.0.1:8080 ========
    (Press CTRL+C to quit)
    you are running the latest version

```
## Prepared read-only sites

Set `SNARE_PROFILE` to a JSON manifest when deploying a small, read-only snapshot. For example:

```json
{
  "type": "snapshot-v1",
  "routes": {"/": "/index.html", "/notes": "/notes"},
  "not_found": "/status_404"
}
```

Values reference entries in the selected page directory's meta.json. SNARE reads the listed files at startup and serves the prepared bytes on GET and HEAD. Unknown paths use the configured 404 page. Other methods on an existing route return 405. Deploy edited files by restarting the web process. Budget memory for the total size of the selected resources.

SNARE validates the visitor cookie locally and commits profile events to a SQLite outbox under its sensor directory before replying. One background sender reuses the backend HTTP client, retries after outages, and removes an event after extended TANNER acknowledges its ID. Delivery is at least once. The outbox admits up to 10,000 pending events. Exhausted capacity or unavailable local storage yields 503. SNARE stores the reading list and 75-second idle deadline on the visitor row. Existing visitors renew the cookie on admitted requests. The session_start manifest option defaults to first-request for older profiles. With session-route, the first admitted session action creates the visitor. Public reads by a fresh browser generate anonymous observations.

### Application handlers and clone fallback

The optional `application` field selects `publication` (the default for existing snapshot-v1 manifests) or `static`. The latter serves cloned resources without edition metadata. Registered application operations receive their own state namespace inside SNARE's local transaction. The sensor limits the combined serialized application state to 4096 bytes per visitor. Exceeding that limit rolls back the operation and its event and returns 503. Remote decisions complete before the transaction begins.

Set `"fallback": "clone"` to serve undeclared GET and HEAD paths indexed in the base clone's meta.json. The default `not-found` keeps the closed route table. The sensor prepares fallback resources under the same byte budget and response-header policy as declared resources. Paths declared in any edition stay reserved, even before publication. Declared method restrictions take precedence. List any additional indexed paths to withhold in `hidden_routes`. Error fixtures are excluded from fallback. Files outside the index cannot be requested through fallback.

### Publishing prepared editions

An optional `releases` array lists subsequent editions in publication order. Each entry supplies a `directory` relative to the manifest and a `routes` map pointing to entries in that directory's meta.json. Each edition inherits previous routes. Override the moving URLs and add a new permanent URL for the new release. Omit earlier permanent URLs from the overrides to preserve their content.

Supply an `edition_file` path for a multi-edition profile. An absent file selects edition 1. The publisher advances the site by atomically replacing the file with the next edition number. SNARE samples this number once per request and attaches it to the TANNER event. The number describes the active site edition even for requests to older bookmarks. Prepared assets are loaded at startup, so the memory budget includes all configured editions. The lab stores the marker on tmpfs for process-restart experiments.

### Session routes

A snapshot manifest can declare a separate session route. Its path must be distinct from every prepared resource.

```json
"session_routes": {
  "/reading-list/current": {
    "handler": "saved-edition",
    "methods": ["GET", "HEAD", "POST", "DELETE"]
  }
}
```

POST saves the active edition for the current SNARE visitor. GET returns JSON containing saved_edition (initially null), and DELETE clears it. Upgrading a database with locally saved editions migrates the selection into the reading-list state namespace and preserves visitor IDs, expiry deadlines and pending events. For profiled errors, an optional errors object maps numeric HTTP status strings to base metadata keys, for example {"503": "/unavailable.html"}. The configured not_found resource supplies the default 404.

Prepared resource bodies across editions and error pages share a configurable max_asset_bytes startup budget (default 32 MiB). Size the budget for the full publication history loaded by one sensor. Route metadata and Python object overhead are additional.

The publication manifest can declare an emulated_routes entry such as
`"/release-notes/preview": {"handler": "text-preview", "emulators": ["xss"]}`.
GET and HEAD on that path obtain a typed preview from extended TANNER's /decision endpoint. SNARE renders the result as JSON with the current publication and saved edition. Both services must load the same manifest. A decision failure returns 503 and is recorded as an observation.

### Automatic origin refresh

A snapshot-v1 profile can replace prepared releases with an optional `refresh` object.
For example, `{"origin":"https://docs.example.org","interval_seconds":60,"resources":{"/":"/","/notes":"/notes"}}`
checks two public pages after each polling interval. The keys are local routes and the values are source paths. Configure related assets explicitly. Only same-origin GETs are issued, with redirects disabled. The profile continues to own session and emulation routes. A configured optional route may be absent with a 404; any failed required fetch rejects the whole candidate.

The worker uses ETag or Last-Modified validators when available and compares content when validators are absent. It keeps only public response bytes and Content-Type from the origin. A local SQLite transaction saves each accepted snapshot, then a single in-memory view swap exposes it to new requests. A process restart restores the last accepted snapshot for the same configuration and base resources. Session storage is independent. A publication application's edition counts observed content changes starting at one; it does not infer a publisher's version number from arbitrary HTML.

Set `version_header` when the origin supplies a generation marker shared by all watched responses (including 304 and optional 404 responses). Mixed or missing markers reject the candidate. Without an origin marker, local activation remains atomic but an upstream change between two successful GETs can yield a mixed candidate. Snapshot bodies use the remaining prepared-resource budget per generation; the previous and candidate generations can coexist during an update. Refresh performs no origin I/O in request handlers.
