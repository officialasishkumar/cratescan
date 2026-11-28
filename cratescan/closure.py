"""Approximate the crates a `cargo build` of one crate compiles, from the crates.io sparse index.

Model: the crate is added to a fresh project with default features; normal and build dependencies are followed
(dev-dependencies are not); optional dependencies are followed only when an enabled feature turns them on; features
are unified per crate across the graph; target-specific dependencies are evaluated for one target triple; each
requirement resolves to the highest non-yanked version that matches it. This is close to what Cargo does but it is
not Cargo's resolver: it does not pick a single version for semver-compatible requirements that resolve differently,
it ignores `rust-version`, and it does not see patches or lockfiles.
"""
import json

from . import cfg
from .semver import Version, best_match


def parse_index(text):
    """Return {version_text: entry} for the non-yanked releases in a sparse-index file."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        if e.get("yanked"):
            continue
        feats = dict(e.get("features") or {})
        feats.update(e.get("features2") or {})
        e["features"] = feats
        out[e["vers"]] = e
    return out


def latest(entries):
    """Highest non-prerelease version (or highest overall if there is no stable one)."""
    vs = []
    for t in entries:
        try:
            vs.append(Version(t))
        except ValueError:
            pass
    stable = [v for v in vs if not v.pre]
    pool = stable or vs
    return max(pool, key=Version.key).text if pool else None


class Resolver:
    def __init__(self, load_index, triple="x86_64-unknown-linux-gnu"):
        """load_index(name) -> {version: entry} or None."""
        self.load_index = load_index
        self.triple = triple
        self._idx = {}
        self._vers = {}
        self._match = {}

    def index(self, name):
        if name not in self._idx:
            self._idx[name] = self.load_index(name) or {}
            vs = []
            for t in self._idx[name]:
                try:
                    vs.append(Version(t))
                except ValueError:
                    pass
            self._vers[name] = vs
        return self._idx[name]

    def resolve(self, name, req):
        key = (name, req)
        if key not in self._match:
            self.index(name)
            try:
                v = best_match(req or "*", self._vers[name])
            except (ValueError, TypeError):
                v = None
            self._match[key] = v.text if v else None
        return self._match[key]

    def closure(self, root, version):
        """Return {(name, version): {"features": set, "kind": set(['normal','build'])}} reachable from root."""
        nodes = {}
        pending = [((root, version), "default", "normal")]
        enabled_deps = {}   # node -> set of dep keys (rename names) that are switched on
        weak = {}           # node -> list of (depname, feature) waiting for depname to be enabled

        def entry(node):
            return self.index(node[0]).get(node[1])

        def deps_of(node):
            e = entry(node)
            if not e:
                return []
            return [d for d in e.get("deps", []) if d.get("kind") in (None, "normal", "build")
                    and cfg.matches(d.get("target"), self.triple)]

        def dep_node(d):
            pkg = d.get("package") or d["name"]
            v = self.resolve(pkg, d.get("req", "*"))
            return (pkg, v) if v else None

        changed = True
        while changed:
            changed = False
            while pending:
                node, feat, kind = pending.pop()
                st = nodes.get(node)
                if st is None:
                    st = nodes[node] = {"features": set(), "kind": set(), "visited": False}
                    enabled_deps[node] = set()
                    weak[node] = []
                if kind not in st["kind"]:
                    st["kind"].add(kind)
                if feat is not None and feat in st["features"] and st["visited"]:
                    continue
                e = entry(node)
                if not e:
                    continue
                feats = e["features"]
                newly = []
                if feat is not None and feat not in st["features"]:
                    st["features"].add(feat)
                    for item in feats.get(feat, []):
                        if item.startswith("dep:"):
                            newly.append(item[4:])
                        elif "/" in item:
                            dn, df = item.split("/", 1)
                            if dn.endswith("?"):
                                weak[node].append((dn[:-1], df))
                            else:
                                newly.append(dn)
                                weak[node].append((dn, df))
                        elif item in feats:
                            pending.append((node, item, kind))
                        else:
                            newly.append(item)   # implicit feature of an optional dependency
                    if feat not in feats:
                        newly.append(feat)       # `--features foo` naming an optional dependency directly
                ds = deps_of(node)
                names = {d["name"] for d in ds}
                for dn in newly:
                    if dn in names and dn not in enabled_deps[node]:
                        enabled_deps[node].add(dn)
                        st["visited"] = False
                if st["visited"]:
                    continue
                st["visited"] = True
                for d in ds:
                    if d.get("optional") and d["name"] not in enabled_deps[node]:
                        continue
                    tgt = dep_node(d)
                    if not tgt:
                        continue
                    dk = "build" if d.get("kind") == "build" else kind
                    fs = list(d.get("features") or [])
                    if d.get("default_features", True):
                        fs.append("default")
                    pending.append((tgt, None, dk))
                    for f in fs:
                        pending.append((tgt, f, dk))
                    for wn, wf in weak[node]:
                        if wn == d["name"]:
                            pending.append((tgt, wf, dk))
                changed = True
            # weak features whose dependency got enabled later
            for node in list(nodes):
                for d in deps_of(node):
                    if d["name"] not in enabled_deps[node] and d.get("optional"):
                        continue
                    tgt = dep_node(d)
                    if not tgt:
                        continue
                    for wn, wf in weak[node]:
                        if wn == d["name"] and tgt in nodes and wf not in nodes[tgt]["features"]:
                            pending.append((tgt, wf, "normal"))
            changed = bool(pending)
        return {k: {"features": sorted(v["features"]), "kind": sorted(v["kind"])} for k, v in nodes.items()}
