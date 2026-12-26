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

Each request still submits an event to TANNER with the route's status. The extended backend recognizes the read-only profile. SNARE reuses its backend HTTP client across requests and gives each browser the session cookie returned by TANNER.

### Publishing prepared editions

An optional `releases` array lists subsequent editions in publication order. Each entry supplies a `directory` relative to the manifest and a `routes` map pointing to entries in that directory's meta.json. Each edition inherits previous routes. Override the moving URLs and add a new permanent URL for the new release. Omit earlier permanent URLs from the overrides to preserve their content.

Supply an `edition_file` path for a multi-edition profile. An absent file selects edition 1. The publisher advances the site by atomically replacing the file with the next edition number. SNARE samples this number once per request and attaches it to the TANNER event. The number describes the active site edition even for requests to older bookmarks. Prepared assets are loaded at startup, so the memory budget includes all configured editions. The lab stores the marker on tmpfs for process-restart experiments.
