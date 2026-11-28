"""Read-only HTTP helpers: a descriptive User-Agent, a rate limit for the crates.io API, and a disk cache."""
import gzip
import json
import os
import threading
import time
import urllib.error
import urllib.request

USER_AGENT = "cratescan research (github.com/officialasishkumar)"
API = "https://crates.io/api/v1"
INDEX = "https://index.crates.io"
STATIC = "https://static.crates.io/crates"

_api_lock = threading.Lock()
_api_last = [0.0]


def get(url, timeout=120, retries=4):
    """GET a URL and return the body as bytes. Returns None on 404."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(2 ** attempt)
    return None


def api(path):
    """GET a crates.io API path, never faster than one request per second."""
    with _api_lock:
        wait = 1.0 - (time.monotonic() - _api_last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            body = get(API + path)
        finally:
            _api_last[0] = time.monotonic()
    return json.loads(body) if body is not None else None


def index_path(name):
    n = name.lower()
    if len(n) == 1:
        return f"1/{n}"
    if len(n) == 2:
        return f"2/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def crate_url(name, version):
    return f"{STATIC}/{name}/{name}-{version}.crate"


def cached(path, url):
    """Return the bytes at url, caching them at path. None if the server says 404."""
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    if os.path.exists(path + ".404"):
        return None
    body = get(url)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if body is None:
        open(path + ".404", "w").close()
        return None
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, path)
    return body
