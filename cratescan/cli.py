"""cratescan: what does compiling popular Rust crates run and download?

  python3 -m cratescan top --n 1000              # top crates by all-time downloads (crates.io API, 1 req/s)
  python3 -m cratescan static                    # index + .crate downloads, static analysis, dependency closures
  python3 -m cratescan scan path/to/x.crate      # analyse one local .crate and print JSON
  python3 -m cratescan sample --n 30 --seed 1    # draw findings for a manual precision check
  python3 -m cratescan dynamic --n 100           # build the top-n crates with a build script in Docker
  python3 -m cratescan report                    # write results/RESULTS.md from the raw data
"""
import argparse
import json
import os
import random
import sys

from . import census, report
from .analyze import analyse_crate


def cmd_top(a):
    store = census.Store(a.data)
    top = census.fetch_top(store, a.n, a.sort)
    os.makedirs(a.results, exist_ok=True)
    with open(os.path.join(a.results, "top.json"), "w") as f:
        json.dump(top, f, indent=1)
    print(f"{len(top['crates'])} crates written to {a.results}/top.json")


def cmd_static(a):
    store = census.Store(a.data)
    top = census.load_top(store)
    census.prefetch_index(store, [c["name"] for c in top["crates"]])
    roots = census.target_versions(store, top)
    closures = census.compute_closures(store, roots, a.triple)
    pairs = set(roots)
    for members in closures.values():
        for m in members:
            n, v = m.rsplit("@", 1)
            pairs.add((n, v))
    census.log(f"analysing {len(pairs)} crate versions ({len(roots)} roots + closure members)")
    res = census.analyse_all(store, pairs, a.workers)
    rank = {f"{n}@{v}": i + 1 for i, (n, v) in enumerate(roots)}
    rows = []
    for k in sorted(res, key=lambda k: (rank.get(k, 10 ** 6), k)):
        r = res[k]
        r["top_rank"] = rank.get(k)
        rows.append(r)
    os.makedirs(a.results, exist_ok=True)
    census.write_jsonl_gz(os.path.join(a.results, "static.jsonl.gz"), rows)
    with open(os.path.join(a.results, "closure.json"), "w") as f:
        json.dump({"triple": a.triple, "closures": closures}, f, separators=(",", ":"))
    os.system(f"gzip -f {os.path.join(a.results, 'closure.json')}")
    print(f"{len(rows)} crate versions analysed; {len(closures)} closures")


def cmd_scan(a):
    with open(a.crate, "rb") as f:
        data = f.read()
    print(json.dumps(analyse_crate(data), indent=1, sort_keys=True))


def cmd_sample(a):
    rows = census.read_jsonl_gz(os.path.join(a.results, "static.jsonl.gz"))
    pool = []
    for r in rows:
        if not r.get("top_rank") or not r.get("has_build_script"):
            continue
        b = r["build"]
        for p in b["programs"]:
            pool.append((r, "spawns process", p))
        if b["can_network"]:
            pool.append((r, "can do network", ", ".join(b["net_code"] + b["network_build_deps"] + b["spawns_network_tool"])))
        if b["writes_outside_out_dir"]:
            pool.append((r, "writes outside OUT_DIR", ""))
        if "out_dir" in b["writes"]:
            pool.append((r, "writes into OUT_DIR", ""))
        for e in b["env_external"]:
            pool.append((r, "reads external env var", e))
        for l in b["link_directives"]:
            pool.append((r, "emits link directive", l))
    rnd = random.Random(a.seed)
    pick = rnd.sample(pool, min(a.n, len(pool)))
    out = []
    for r, claim, detail in pick:
        ev = [f for f in r.get("findings", []) if (claim == "spawns process" and f["kind"] == "spawn" and f["detail"] == detail)
              or (claim == "reads external env var" and f["kind"] == "env" and f["detail"] == detail)
              or (claim == "emits link directive" and f["kind"] == "link" and f["detail"] == detail)
              or (claim == "writes outside OUT_DIR" and f["kind"] == "write" and f["detail"] in ("source_tree", "absolute"))
              or (claim == "writes into OUT_DIR" and f["kind"] == "write" and f["detail"] == "out_dir")
              or (claim == "can do network" and f["kind"] == "net_code")]
        out.append({"crate": f"{r['name']}@{r['version']}", "claim": claim, "detail": detail,
                    "evidence": [f"{e['file']}:{e['line']}: {e['text']}" for e in ev[:3]]})
    print(json.dumps(out, indent=1))


def cmd_dynamic(a):
    from . import dynamic
    dynamic.run(a)


def cmd_report(a):
    report.write(a.results)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cratescan", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data", help="cache for index files and .crate downloads (default: data/)")
    ap.add_argument("--results", default="results")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("top")
    p.add_argument("--n", type=int, default=1000)
    p.add_argument("--sort", default="downloads", choices=["downloads", "recent-downloads"])
    p.set_defaults(fn=cmd_top)
    p = sub.add_parser("static")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--triple", default="x86_64-unknown-linux-gnu")
    p.set_defaults(fn=cmd_static)
    p = sub.add_parser("scan")
    p.add_argument("crate")
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("sample")
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(fn=cmd_sample)
    p = sub.add_parser("dynamic")
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--image", default="cratescan-build")
    p.add_argument("--volume", default="cratescan-cargo-registry")
    p.add_argument("--timeout", type=int, default=1200)
    p.add_argument("--min-free", type=int, default=15, help="pause while system free memory is below this percent")
    p.add_argument("--only", nargs="*", help="crate names to (re)run")
    p.set_defaults(fn=cmd_dynamic)
    p = sub.add_parser("report")
    p.set_defaults(fn=cmd_report)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main(sys.argv[1:])
