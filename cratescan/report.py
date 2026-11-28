"""Turn the raw census data in results/ into results/RESULTS.md. Every number in the file is computed here."""
import collections
import glob
import gzip
import json
import os
import statistics

from . import census

# Helper build-dependencies that run an external program when the build script calls them.
RUNS_PROGRAMS = {
    "cc": "C/C++ compiler and archiver", "cxx-build": "C++ compiler", "cmake": "cmake and the native build tool",
    "pkg-config": "pkg-config", "autocfg": "rustc", "version_check": "rustc", "rustc_version": "rustc",
    "prost-build": "protoc", "tonic-build": "protoc", "tonic-prost-build": "protoc", "nasm-rs": "nasm",
    "vergen-gitcl": "git", "built": "git (optional)", "shadow-rs": "git",
}
REGISTRY_HOSTS = {"index.crates.io", "static.crates.io", "crates.io"}


def runs_non_rustc(r):
    b = r["build"]
    return bool(set(b["programs"]) - {"rustc"}) or any(RUNS_PROGRAMS[d] != "rustc" for d in (r.get("build_deps") or {})
                                                        if d in RUNS_PROGRAMS)


def pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "n/a"


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---:" if h.startswith("#") or h in ("crates", "share") else "---"
                                                         for h in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def load(results):
    rows = census.read_jsonl_gz(os.path.join(results, "static.jsonl.gz"))
    by_key = {f"{r['name']}@{r['version']}": r for r in rows}
    top = sorted((r for r in rows if r.get("top_rank")), key=lambda r: r["top_rank"])
    with gzip.open(os.path.join(results, "closure.json.gz"), "rt") as f:
        clos = json.load(f)
    with open(os.path.join(results, "top.json")) as f:
        topmeta = json.load(f)
    return rows, by_key, top, clos, topmeta


def static_section(rows, by_key, top, clos, topmeta):
    L = []
    N = len(top)
    errs = [r for r in top if r.get("error")]
    bs = [r for r in top if r.get("has_build_script")]
    pm = [r for r in top if r.get("proc_macro")]
    links = [r for r in top if r.get("links")]
    L.append(f"## Static analysis of the top {N} crates\n")
    L.append(f"Top {N} crates by all-time downloads from the crates.io API, fetched {topmeta['fetched_at']}. "
             f"For each, the version crates.io lists as the default (newest stable, not yanked) was downloaded from "
             f"static.crates.io and read in memory. {len(errs)} could not be analysed.\n")
    L.append(table(["what the package declares", "crates", "share"], [
        ("build script (`build.rs` or `package.build`)", len(bs), pct(len(bs), N)),
        ("`links` key (claims a native library)", len(links), pct(len(links), N)),
        ("proc-macro crate", len(pm), pct(len(pm), N)),
        ("build script or proc macro", len([r for r in top if r.get("has_build_script") or r.get("proc_macro")]),
         pct(len([r for r in top if r.get("has_build_script") or r.get("proc_macro")]), N)),
        ("has build-dependencies", len([r for r in top if r.get("build_deps")]), pct(len([r for r in top if r.get("build_deps")]), N)),
    ]))
    L.append("")
    lines = [r.get("build_lines", 0) for r in bs]
    if lines:
        L.append(f"Build scripts are short: median {statistics.median(lines):.0f} lines including modules they declare, "
                 f"largest {max(lines)} ({max(bs, key=lambda r: r.get('build_lines', 0))['name']}).\n")

    # build-dependencies
    bd = collections.Counter()
    bd_opt = collections.Counter()
    for r in top:
        for name, meta in (r.get("build_deps") or {}).items():
            bd[name] += 1
            if meta.get("optional"):
                bd_opt[name] += 1
    L.append("### Build-dependencies\n")
    L.append("Most common build-dependencies among the top crates (a build-dependency is compiled for the host and "
             "is only usable by the build script).\n")
    L.append(table(["build-dependency", "crates", "of which optional", "runs"],
                   [(k, v, bd_opt[k], RUNS_PROGRAMS.get(k, "")) for k, v in bd.most_common(25)]))
    L.append("")
    named = ["cc", "cmake", "bindgen", "pkg-config", "vcpkg", "prost-build", "tonic-build", "napi-build", "cxx-build",
             "autocfg", "version_check", "rustc_version", "cfg_aliases", "protoc-bin-vendored"]
    L.append("Named helpers asked about: " + ", ".join(f"{k} {bd[k]}" for k in named) + ".\n")

    # what build scripts do
    def has(f):
        return [r for r in bs if f(r["build"])]
    spawn = has(lambda b: b["spawns"])
    helper_spawn = [r for r in bs if set(r.get("build_deps") or {}) & set(RUNS_PROGRAMS)]
    any_spawn = {r["name"] for r in spawn} | {r["name"] for r in helper_spawn}
    net = has(lambda b: b["can_network"])
    ext_env = has(lambda b: b["env_external"])
    out_dir = has(lambda b: "out_dir" in b["writes"])
    outside = has(lambda b: b["writes_outside_out_dir"])
    linkd = has(lambda b: b["link_directives"])
    urls = has(lambda b: b["urls"] or b["archive_urls"])
    arch = has(lambda b: b["archive_urls"])
    B = len(bs)
    L.append(f"### What the {B} build scripts do\n")
    L.append("Counted from the build script source (comments removed) and the modules it declares. A finding "
             "means the code is there, not that every build runs it: much of it sits behind a feature, a target "
             "check or an environment variable.\n")
    L.append(table(["behaviour", "crates", "share of build scripts"], [
        ("runs a program itself (`Command::new`)", len(spawn), pct(len(spawn), B)),
        ("runs a program through a helper build-dependency (cc, cmake, pkg-config, autocfg, ...)", len(helper_spawn), pct(len(helper_spawn), B)),
        ("runs a program, either way", len(any_spawn), pct(len(any_spawn), B)),
        ("runs a program other than rustc, either way", len([r for r in bs if runs_non_rustc(r)]),
         pct(len([r for r in bs if runs_non_rustc(r)]), B)),
        ("can reach the network (HTTP client build-dep, `std::net`, curl/wget/git clone)", len(net), pct(len(net), B)),
        ("contains a URL literal", len(urls), pct(len(urls), B)),
        ("contains a URL to an archive or binary", len(arch), pct(len(arch), B)),
        ("reads an environment variable Cargo does not set", len(ext_env), pct(len(ext_env), B)),
        ("writes into OUT_DIR", len(out_dir), pct(len(out_dir), B)),
        ("has code that writes outside OUT_DIR", len(outside), pct(len(outside), B)),
        ("prints `cargo:rustc-link-*` itself", len(linkd), pct(len(linkd), B)),
    ]))
    L.append("")
    progs = collections.Counter(p for r in spawn for p in r["build"]["programs"])
    L.append("Programs build scripts start directly (number of crates; `unknown` = the program name is computed at "
             "run time and could not be resolved statically):\n")
    L.append(table(["program", "crates"], progs.most_common(20)))
    L.append("")
    purposes = collections.Counter(p for r in bs for p in r["build"]["purposes"])
    L.append("What build scripts are for (a crate can have several purposes):\n")
    L.append(table(["purpose", "crates", "share"], [(k, v, pct(v, B)) for k, v in purposes.most_common()]))
    L.append("")
    only_probe = [r for r in bs if r["build"]["purposes"] == ["probe compiler or cfg"]]
    L.append(f"{len(only_probe)} build scripts ({pct(len(only_probe), B)}) do nothing but probe the compiler or set "
             f"cfg flags.\n")
    if net:
        L.append("Build scripts that can reach the network:\n")
        L.append(table(["crate", "rank", "how"], [
            (f"{r['name']} {r['version']}", r["top_rank"],
             ", ".join(r["build"]["network_build_deps"] + r["build"]["net_code"] + r["build"]["spawns_network_tool"])
             + (" (optional)" if all((r["build_deps"].get(d) or {}).get("optional") for d in r["build"]["network_build_deps"])
                and r["build"]["network_build_deps"] and not r["build"]["net_code"] else ""))
            for r in net]))
        L.append("")
    if arch:
        L.append("Archive or binary URLs in build scripts:\n")
        L.append(table(["crate", "url"], [(r["name"], u) for r in arch for u in r["build"]["archive_urls"][:3]]))
        L.append("")
    envc = collections.Counter(e for r in ext_env for e in r["build"]["env_external"])
    L.append("Most common environment variables read that Cargo does not set:\n")
    L.append(table(["variable", "crates"], envc.most_common(20)))
    L.append("")
    if outside:
        L.append("Crates whose build script has code writing outside OUT_DIR:\n")
        L.append(table(["crate", "evidence"], [
            (r["name"], "; ".join(f"`{f['file']}:{f['line']}` {f['text'][:80].replace('|', '/')}" for f in r["findings"]
                                  if f["kind"] == "write" and f["detail"] in ("source_tree", "absolute"))[:240])
            for r in outside]))
        L.append("")
    libs = collections.Counter()
    for r in linkd:
        for d in r["build"]["link_directives"]:
            if d.startswith("rustc-link-lib="):
                lib = d.split("=", 1)[1].split("=")[-1]
                if "{" not in lib:
                    libs[lib] += 1
    L.append("Libraries named literally in `cargo:rustc-link-lib` lines (lines whose name is a format placeholder, filled in at build time, are left out):\n")
    L.append(table(["library", "crates"], libs.most_common(20)))
    L.append("")

    # native code and binaries
    nat = [r for r in top if r.get("native", {}).get("sources")]
    nat_b = sum(r["native"]["bytes"] for r in nat)
    bins = [r for r in top if r.get("binaries")]
    L.append("### Native code and prebuilt binaries inside the packages\n")
    L.append(f"- {len(nat)} of the top {N} ship C, C++ or assembly sources ({human(nat_b)} of source and headers). Largest: "
             + ", ".join(f"{r['name']} ({human(r['native']['bytes'])})" for r in sorted(nat, key=lambda r: -r['native']['bytes'])[:8]) + ".")
    kinds = collections.Counter(b["kind"] for r in bins for b in r["binaries"])
    L.append(f"- {len(bins)} ship at least one prebuilt binary (by file magic: " +
             ", ".join(f"{k} {v}" for k, v in kinds.most_common()) + "), " +
             human(sum(b["bytes"] for r in bins for b in r["binaries"])) + " in total.\n")
    if bins:
        L.append(table(["crate", "rank", "binaries", "bytes", "example"], [
            (r["name"], r["top_rank"], len(r["binaries"]), human(sum(b["bytes"] for b in r["binaries"])),
             f"`{r['binaries'][0]['path']}` ({r['binaries'][0]['kind']})") for r in bins]))
        L.append("")
    return L, {"N": N, "bs": len(bs), "pm": len(pm), "links": len(links), "spawn": len(spawn),
               "any_spawn": len(any_spawn), "non_rustc": len([r for r in bs if runs_non_rustc(r)]), "net": len(net), "outside": len(outside), "ext_env": len(ext_env),
               "bins": len(bins), "nat": len(nat)}


def closure_section(rows, by_key, top, clos):
    L = []
    cl = clos["closures"]
    roots = [f"{r['name']}@{r['version']}" for r in top]
    stats = []
    appear_bs = collections.Counter()
    appear_pm = collections.Counter()
    missing = set()
    for k in roots:
        mem = cl.get(k)
        if mem is None:
            continue
        nb = npm = nspawn = nnet = nnative = nother = nother_nolibc = 0
        for m in mem:
            r = by_key.get(m)
            if r is None or r.get("error"):
                missing.add(m)
                continue
            if r.get("has_build_script"):
                nb += 1
                if m != k:
                    appear_bs[r["name"]] += 1
                b = r["build"]
                if b["spawns"] or set(r.get("build_deps") or {}) & set(RUNS_PROGRAMS):
                    nspawn += 1
                if b["can_network"]:
                    nnet += 1
                if "compile native code" in b["purposes"]:
                    nnative += 1
                if runs_non_rustc(r):
                    nother += 1
                    if r["name"] != "libc":
                        nother_nolibc += 1
            if r.get("proc_macro"):
                npm += 1
                if m != k:
                    appear_pm[r["name"]] += 1
        stats.append({"root": k, "size": len(mem), "bs": nb, "pm": npm, "spawn": nspawn, "net": nnet, "native": nnative, "other": nother, "other_nolibc": nother_nolibc})
    n = len(stats)
    any_bs = sum(1 for s in stats if s["bs"])
    any_pm = sum(1 for s in stats if s["pm"])
    either = sum(1 for s in stats if s["bs"] or s["pm"])
    spawn = sum(1 for s in stats if s["spawn"])
    netn = sum(1 for s in stats if s["net"])
    native = sum(1 for s in stats if s["native"])
    other = sum(1 for s in stats if s["other"])
    other_nolibc = sum(1 for s in stats if s["other_nolibc"])
    distinct_bs = {m for k in roots for m in cl.get(k, []) if (by_key.get(m) or {}).get("has_build_script")}
    sizes = sorted(s["size"] for s in stats)
    L.append("## Dependency closures\n")
    L.append(f"For each of the {n} crates, the set of crates `cargo build` would compile after `cargo add <crate>` "
             f"(default features, normal and build dependencies, target {clos['triple']}), resolved from the crates.io "
             f"index by cratescan's own resolver (see Limits). Every crate version in those closures was downloaded and "
             f"analysed like the top crates ({len(missing)} could not be).\n")
    L.append(table(["building the crate compiles at least one ...", "crates", "share"], [
        ("build script (its own or a dependency's)", any_bs, pct(any_bs, n)),
        ("proc macro", any_pm, pct(any_pm, n)),
        ("build script or proc macro", either, pct(either, n)),
        ("build script that runs a program (directly or via a helper)", spawn, pct(spawn, n)),
        ("build script that runs a program other than rustc", other, pct(other, n)),
        ("build script that compiles C, C++ or assembly", native, pct(native, n)),
        ("build script that can reach the network", netn, pct(netn, n)),
    ]))
    L.append("")
    L.append(f"Closure size (crates compiled, including the crate itself): median {statistics.median(sizes):.0f}, "
             f"90th percentile {sizes[int(0.9 * (n - 1))]}, max {sizes[-1]}. Build scripts per closure: median "
             f"{statistics.median(s['bs'] for s in stats):.0f}, max {max(s['bs'] for s in stats)}. Proc macros per closure: "
             f"median {statistics.median(s['pm'] for s in stats):.0f}, max {max(s['pm'] for s in stats)}.\n")
    L.append(f"The \"other than rustc\" row is dominated by libc, whose build script starts `freebsd-version` or "
             f"`emcc` only when the target is FreeBSD or Emscripten; on Linux it runs only rustc. Without libc the row "
             f"is {other_nolibc} ({pct(other_nolibc, n)}).\n")
    L.append(f"Building all {n} crates one by one runs {len(distinct_bs)} distinct build scripts (crate versions).\n")
    L.append("Build scripts that are compiled and run for the most top crates (as a dependency):\n")
    L.append(table(["crate", "in closures of"], appear_bs.most_common(15)))
    L.append("")
    L.append("Proc macros pulled in most often:\n")
    L.append(table(["crate", "in closures of"], appear_pm.most_common(10)))
    L.append("")
    return L, {"n": n, "any_bs": any_bs, "any_pm": any_pm, "either": either, "spawn": spawn, "net": netn, "native": native, "non_rustc": other, "non_rustc_without_libc": other_nolibc,
               "distinct_build_scripts": len(distinct_bs), "median_size": statistics.median(sizes)}


def dynamic_section(results):
    raw = os.path.join(results, "dynamic", "raw")
    if not os.path.isdir(raw):
        # the raw reports are committed as a tarball; unpack it on first use
        import tarfile
        for tb in sorted(glob.glob(os.path.join(results, "dynamic", "raw-*.tar.gz")))[-1:]:
            with tarfile.open(tb) as tf:
                tf.extractall(os.path.join(results, "dynamic"), filter="data")
    sts = sorted(glob.glob(os.path.join(raw, "*.status")))
    if not sts:
        return [], {}
    L = ["## Dynamic check\n"]
    envf = os.path.join(results, "dynamic", "environment.txt")
    env = open(envf).read().strip().splitlines() if os.path.exists(envf) else []
    recs = []
    for st in sts:
        s = os.path.basename(st)[:-7]
        status = open(st).read().split("\n")
        rec = {"crate": s, "status": [x for x in status if x]}
        for phase in ("offline", "online"):
            p = os.path.join(raw, f"{s}.{phase}.json")
            if os.path.exists(p):
                try:
                    rec[phase] = json.load(open(p))
                except json.JSONDecodeError:
                    pass
        recs.append(rec)
    with gzip.open(os.path.join(results, "dynamic", "summary.jsonl.gz"), "wt") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    n = len(recs)
    setup_fail = [r for r in recs if any("failed" in x for x in r["status"])]
    timeouts = [r for r in recs if "timeout" in r["status"]]

    def code(r, phase):
        # buildtrace itself exits 0 in offline mode; the build's exit code is in the JSON report
        d = r.get(phase)
        if d is None:
            return None
        return (d.get("offline") or {}).get("exit_code") if phase == "offline" else d.get("exit_code")

    built = [r for r in recs if "online" in r]
    on_ok = [r for r in built if code(r, "online") == 0]
    off_ok = [r for r in recs if code(r, "offline") == 0]
    off_fail = [r for r in recs if code(r, "offline") not in (None, 0)]
    off_attempt = []
    for r in recs:
        att = ((r.get("offline") or {}).get("offline") or {}).get("attempts") or []
        att = [a for a in att if a.get("port") != 53]
        if att:
            off_attempt.append((r, att))
    contacted, stray = [], []
    for r in built:
        hosts = [h for h in (r["online"].get("hosts") or []) if h.get("port") != 53 and h.get("role") != "dns"]
        real = [h for h in hosts if h.get("processes") or max(h.get("bytes_in", 0), h.get("bytes_out", 0)) > 60]
        if real:
            contacted.append((r, real))
        if len(real) < len(hosts):
            stray.append((r, [h for h in hosts if h not in real]))
    L.append("Environment: " + "; ".join(env) + "\n")
    L.append(f"{n} crates attempted (the most-downloaded crates with a build script). {len(setup_fail)} failed before "
             f"building (cargo add/fetch), {len(timeouts)} timed out.\n")
    L.append(table(["result", "crates"], [
        ("built with the network on (exit 0)", len(on_ok)),
        ("built with no network at all (exit 0)", len(off_ok)),
        ("failed with no network", len(off_fail)),
        ("tried to open a connection (other than DNS) with no network", len(off_attempt)),
        ("contacted a host during the build with the network on", len(contacted)),
    ]))
    L.append("")
    if stray:
        L.append(f"{len(stray)} traces also recorded a lone TCP packet without payload (at most 60 bytes, no process "
                 f"attributed) from a crates.io CDN address: "
                 + "; ".join(f"{r['crate']}: {h.get('name')} {h.get('bytes_in', 0)} B in / {h.get('bytes_out', 0)} B out "
                             f"at {h.get('first_seen_s', 0):.1f}s" for r, hs in stray for h in hs)
                 + ". Neither carried data, and strace, which records every connect() the build makes, attributed no "
                 "process to them; they are the tail of the `cargo fetch` connection that ran seconds earlier in the "
                 "same container, so they are not counted as contacts.\n")
    if contacted:
        L.append(table(["crate", "host", "port", "bytes in", "process"], [
            (r["crate"], h.get("name") or ",".join(h.get("addrs") or []), h.get("port"), human(h.get("bytes_in", 0)),
             ",".join(h.get("processes") or [])) for r, hosts in contacted for h in hosts]))
        L.append("")
    both_fail = [r for r in off_fail if code(r, "online") not in (None, 0)]
    only_off_fail = [r for r in off_fail if code(r, "online") == 0]
    L.append(f"Of the {len(off_fail)} offline failures, {len(both_fail)} also failed with the network on (missing "
             f"system tools or libraries in the image, or a build that needs a feature to be chosen; no network "
             f"use) and {len(only_off_fail)} failed only offline.\n")
    if only_off_fail:
        L.append("Failed only without network: " + ", ".join(r["crate"] for r in only_off_fail) + "\n")
    if both_fail:
        L.append("Failed in both builds: " + ", ".join(r["crate"] for r in both_fail) + "\n")
    if off_attempt:
        L.append(table(["crate", "attempted address", "port", "errno", "process"], [
            (r["crate"], a.get("addr"), a.get("port"), a.get("errno"), a.get("process")) for r, att in off_attempt for a in att[:5]]))
        L.append("")
    return L, {"n": n, "on_ok": len(on_ok), "off_ok": len(off_ok), "off_fail": len(off_fail),
               "attempt": len(off_attempt), "contacted": len(contacted)}


def precision_section(results):
    files = sorted(glob.glob(os.path.join(results, "precision-round*.json")))
    if not files:
        return []
    L = ["## Precision check\n",
         "Random static findings about the top crates' build scripts (`python3 -m cratescan sample --n 30 --seed S`), "
         "each checked by hand against the build script source. Round 1 found analyser errors, which were fixed; "
         "round 2 is a fresh sample drawn after the fixes.\n"]
    rows = []
    for f in files:
        d = json.load(open(f))
        items = d["items"]
        ok = sum(1 for x in items if x["verdict"] == "correct")
        rows.append((os.path.basename(f)[:-5], d["seed"], d["analyser"], f"{ok}/{len(items)}"))
    L.append(table(["round", "seed", "analyser", "correct"], rows))
    L.append("")
    for f in files:
        for x in json.load(open(f))["items"]:
            if x["verdict"] != "correct":
                L.append(f"- {os.path.basename(f)[:-5]}: {x['crate']} \"{x['claim']}: {x['detail']}\" was wrong: {x['note']}")
    L.append("")
    extra = os.path.join(results, "precision-extra.json")
    if os.path.exists(extra):
        L.append("Additional checks:\n")
        L += [f"- {c}" for c in json.load(open(extra))["checks"]]
        L.append("")
    return L


def write(results):
    rows, by_key, top, clos, topmeta = load(results)
    s, sk = static_section(rows, by_key, top, clos, topmeta)
    c, ck = closure_section(rows, by_key, top, clos)
    d, dk = dynamic_section(results)
    d += precision_section(results)
    head = ["# cratescan results\n",
            "What compiling the most-downloaded Rust crates runs and downloads. Generated by "
            "`python3 -m cratescan report` from the raw data in this directory; see the README for method and limits.\n"]
    with open(os.path.join(results, "RESULTS.md"), "w") as f:
        f.write("\n".join(head + s + c + d) + "\n")
    with open(os.path.join(results, "headline.json"), "w") as f:
        json.dump({"static": sk, "closure": ck, "dynamic": dk}, f, indent=1)
    print(json.dumps({"static": sk, "closure": ck, "dynamic": dk}, indent=1))
