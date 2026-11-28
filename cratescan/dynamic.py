"""Dynamic phase: build crates in a Linux container, once without network and once under buildtrace.

For each crate: `cargo new`, `cargo add <crate>@=<version>` and `cargo fetch` with the network on; then
`buildtrace offline -- cargo build --locked` (an empty network namespace, every connection attempt recorded);
then `cargo clean` and `buildtrace run -- cargo build --locked` with the network on (every host contacted recorded,
with the process that opened the connection). Because every dependency was fetched beforehand and Cargo.lock is
locked, Cargo itself has no reason to touch the network during either build: any connection comes from a build
script, a program a build script runs, or a compiler.

One container at a time, --memory 3g --cpus 2, CARGO_BUILD_JOBS=2, one shared cargo registry volume. Between
builds the host's free memory is checked with `memory_pressure` (macOS) and the run pauses below a threshold.
"""
import os
import re
import shutil
import subprocess
import sys
import time

from . import census

BUILDTRACE_DIR = os.environ.get("BUILDTRACE_CENSUS_DIR", "/Users/asish/personal/buildtrace/census")

SCRIPT = r'''
set -u
o=/out/$SAFE
cargo new -q --vcs none probe >/dev/null 2>&1 && cd probe || { echo "new-failed" > $o.status; exit 0; }
cargo add "$CRATE@=$VER" > $o.add.log 2>&1 || { echo "add-failed" > $o.status; exit 0; }
cargo fetch > $o.fetch.log 2>&1 || { echo "fetch-failed" > $o.status; exit 0; }
cp Cargo.lock $o.Cargo.lock
s=$(date +%s)
buildtrace offline --json $o.offline.json -- cargo build --locked > $o.offline.log 2>&1
echo "offline $? $(( $(date +%s) - s ))" > $o.status
cargo clean -q 2>/dev/null
s=$(date +%s)
buildtrace run --json $o.online.json -- cargo build --locked > $o.online.log 2>&1
echo "online $? $(( $(date +%s) - s ))" >> $o.status
'''


def free_percent():
    try:
        out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=60).stdout
        m = re.search(r"free percentage:\s*(\d+)%", out)
        return int(m[1]) if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def wait_for_memory(min_free):
    while True:
        f = free_percent()
        if f is None or f >= min_free:
            return f
        census.log(f"memory: {f}% free (< {min_free}%), pausing 60s")
        time.sleep(60)


def safe(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def build_image(image, data_dir):
    ctx = os.path.join(data_dir, "docker")
    os.makedirs(ctx, exist_ok=True)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shutil.copy(os.path.join(here, "docker", "Dockerfile"), ctx)
    for f in ("buildtrace-linux", "ip2asn-combined.tsv.gz"):
        if not os.path.exists(os.path.join(ctx, f)):
            shutil.copy(os.path.join(BUILDTRACE_DIR, f), ctx)
    subprocess.run(["docker", "build", "-q", "-t", image, ctx], check=True)


def sample(results, n):
    rows = census.read_jsonl_gz(os.path.join(results, "static.jsonl.gz"))
    rows = [r for r in rows if r.get("top_rank") and r.get("has_build_script")]
    rows.sort(key=lambda r: r["top_rank"])
    return rows[:n]


def run(a):
    out = os.path.abspath(os.path.join(a.results, "dynamic", "raw"))
    os.makedirs(out, exist_ok=True)
    build_image(a.image, a.data)
    ver = subprocess.run(["docker", "run", "--rm", a.image, "sh", "-c", "rustc -V; cargo -V; echo arch $(uname -m); sha256sum /usr/local/bin/buildtrace; . /etc/os-release; echo $PRETTY_NAME"],
                         capture_output=True, text=True).stdout
    with open(os.path.join(out, "..", "environment.txt"), "w") as f:
        f.write(ver)
        f.write(time.strftime("started %Y-%m-%dT%H:%M:%S%z\n"))
    picks = sample(a.results, a.n)
    if a.only:
        picks = [r for r in picks if r["name"] in a.only]
    for i, r in enumerate(picks, 1):
        name, version = r["name"], r["version"]
        s = safe(name)
        st = os.path.join(out, s + ".status")
        if os.path.exists(st) and not a.only:
            content = open(st).read()
            if "online" in content or "failed" in content:
                continue
        free = wait_for_memory(a.min_free)
        cname = "cratescan-" + s.lower()[:50]
        cmd = ["docker", "run", "--rm", "--name", cname, "--memory", "3g", "--cpus", "2",
               "-e", "CARGO_BUILD_JOBS=2", "-e", f"CRATE={name}", "-e", f"VER={version}", "-e", f"SAFE={s}",
               "--cap-add", "NET_RAW", "--cap-add", "SYS_PTRACE", "--cap-add", "SYS_ADMIN",
               "--security-opt", "seccomp=unconfined", "--security-opt", "apparmor=unconfined",
               "-v", f"{a.volume}:/usr/local/cargo/registry", "-v", f"{out}:/out", a.image, "sh", "-c", SCRIPT]
        t0 = time.time()
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=a.timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", cname], capture_output=True)
            with open(st, "a") as f:
                f.write("timeout\n")
        status = open(st).read().strip().replace("\n", "; ") if os.path.exists(st) else "no status"
        census.log(f"[{i}/{len(picks)}] {name}@{version}: {status} ({time.time() - t0:.0f}s, {free}% free before)")
    with open(os.path.join(out, "..", "environment.txt"), "a") as f:
        f.write(time.strftime("finished %Y-%m-%dT%H:%M:%S%z\n"))
