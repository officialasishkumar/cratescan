"""The census pipeline: top list, index and crate downloads, static analysis, dependency closures."""
import concurrent.futures as cf
import datetime
import gzip
import json
import os
import sys

from . import net
from .analyze import analyse_crate
from .closure import Resolver, latest, parse_index


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Store:
    def __init__(self, data_dir):
        self.dir = data_dir
        os.makedirs(data_dir, exist_ok=True)

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def index_text(self, name):
        body = net.cached(self.path("index", net.index_path(name)), f"{net.INDEX}/{net.index_path(name)}")
        return body.decode("utf-8") if body is not None else None

    def index(self, name):
        t = self.index_text(name)
        return parse_index(t) if t is not None else None

    def crate(self, name, version):
        return net.cached(self.path("crates", name.lower(), f"{name}-{version}.crate"), net.crate_url(name, version))


def fetch_top(store, n=1000, sort="downloads"):
    """Top-n crates from the crates.io API (100 per page, one request per second)."""
    rows = []
    page = 1
    while len(rows) < n:
        d = net.api(f"/crates?page={page}&per_page=100&sort={sort}")
        if not d or not d.get("crates"):
            break
        for c in d["crates"]:
            rows.append({"rank": len(rows) + 1, "name": c["name"], "downloads": c.get("downloads"),
                         "recent_downloads": c.get("recent_downloads"),
                         "default_version": c.get("default_version") or c.get("max_stable_version") or c.get("max_version"),
                         "updated_at": c.get("updated_at")})
        log(f"top: page {page}, {len(rows)} crates")
        page += 1
    rows = rows[:n]
    out = {"fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "source": f"{net.API}/crates?sort={sort}", "crates": rows}
    with open(store.path("top.json"), "w") as f:
        json.dump(out, f, indent=1)
    return out


def load_top(store):
    with open(store.path("top.json")) as f:
        return json.load(f)


def prefetch_index(store, names, workers=8):
    names = sorted(set(names))
    done = 0
    with cf.ThreadPoolExecutor(workers) as ex:
        for _ in ex.map(store.index_text, names):
            done += 1
            if done % 250 == 0:
                log(f"index: {done}/{len(names)}")


def target_versions(store, top):
    """The version analysed for each top crate: crates.io's default version if still in the index, else latest."""
    res = []
    for c in top["crates"]:
        idx = store.index(c["name"]) or {}
        v = c["default_version"] if c["default_version"] in idx else latest(idx)
        res.append((c["name"], v))
    return res


def compute_closures(store, roots, triple="x86_64-unknown-linux-gnu"):
    # Warm the index cache breadth-first so that the resolver rarely waits on the network.
    seen, frontier = set(), {n for n, _ in roots}
    while frontier:
        prefetch_index(store, frontier)
        seen |= frontier
        nxt = set()
        for name in frontier:
            idx = store.index(name) or {}
            lv = latest(idx)
            for d in (idx.get(lv) or {}).get("deps", []):
                if d.get("kind") != "dev":
                    nxt.add(d.get("package") or d["name"])
        frontier = nxt - seen
    r = Resolver(store.index, triple)
    out = {}
    for i, (name, ver) in enumerate(roots, 1):
        if not ver:
            continue
        nodes = r.closure(name, ver)
        out[f"{name}@{ver}"] = sorted(f"{n}@{v}" for (n, v) in nodes)
        if i % 100 == 0:
            log(f"closure: {i}/{len(roots)}")
    return out


def analyse_all(store, pairs, workers=4):
    """Download and analyse each (name, version). Returns {name@version: result}."""
    def one(p):
        name, ver = p
        try:
            data = store.crate(name, ver)
            if data is None:
                return f"{name}@{ver}", {"name": name, "version": ver, "error": "404"}
            return f"{name}@{ver}", analyse_crate(data, name, ver)
        except Exception as e:  # keep going; the error is recorded in the output
            return f"{name}@{ver}", {"name": name, "version": ver, "error": f"{type(e).__name__}: {e}"}

    res = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        for i, (k, v) in enumerate(ex.map(one, sorted(set(pairs))), 1):
            res[k] = v
            if i % 200 == 0:
                log(f"analyse: {i}/{len(set(pairs))}")
    return res


def write_jsonl_gz(path, rows):
    with gzip.open(path, "wt") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def read_jsonl_gz(path):
    with gzip.open(path, "rt") as f:
        return [json.loads(l) for l in f if l.strip()]
