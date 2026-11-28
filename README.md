# cratescan

What does compiling popular Rust crates run and download?

`cargo build` runs code from the packages it builds: every build script
(`build.rs`) is compiled and executed on the build machine, and every proc
macro runs inside the compiler. cratescan measures what that code does for
the 1,000 most-downloaded crates on crates.io, first by reading every build
script, then by building the 100 most-downloaded crates that have one, with
the network removed and with every connection traced.

## Results (28 November 2026)

Full tables, every list and the precision check: [results/RESULTS.md](results/RESULTS.md).

**The packages themselves.** Of the top 1,000 crates (crates.io API, all-time
downloads, default version of each):

- 132 (13.2%) have a build script, 79 (7.9%) are proc macros, 18 (1.8%)
  declare a `links` key.
- 61 of the 132 build scripts (46%) do nothing but probe the compiler and set
  cfg flags. 65 start a program, but for most that program is `rustc`
  (asking for its version); 21 start something else (C compilers through
  `cc`/`cmake`, `pkg-config`, `git`, `nasm`, `make`, `sh`, ...). 15 compile C,
  C++ or assembly.
- **None of the 132 build scripts can reach the network**: no HTTP client in
  any build-dependency, no `std::net`, no `curl`/`wget`/`git clone`, no URL of
  an archive or binary. (A keyword search of every build script line,
  done to check the analyser's recall, agrees.)
- 1 build script has code that writes outside `OUT_DIR` (ring, and only in a
  maintainer mode switched on by `RING_PREGENERATE_ASM`). 28 read an
  environment variable Cargo does not set; 30 print `cargo:rustc-link-*`
  lines themselves.
- 27 crates ship C, C++ or assembly sources (108 MB, 46% of it in
  aws-lc-sys). 15 ship prebuilt binaries by file magic, 162 MB in all; 10 of
  them are the Windows import-library crates (`windows_*`,
  `winapi-*-pc-windows-gnu`, the latter about 1,400 `.a` files each).

**Through dependencies.** Resolving what `cargo add <crate>` followed by
`cargo build` compiles (default features, x86_64 Linux):

- 534 of the 1,000 (53.4%) compile and run at least one build script;
  541 (54.1%) at least one build script or proc macro.
- Building all 1,000 one at a time runs 168 distinct build scripts. The ones
  pulled in most often are proc-macro2 (255 closures), quote (253) and libc
  (171), all three of which only run `rustc` to probe the compiler and then
  set cfg flags (libc starts other programs only for FreeBSD and Emscripten
  targets).
- 73 (7.3%) pull in a build script that starts a program other than `rustc`
  on Linux; 57 (5.7%) one that compiles C, C++ or assembly. 0 pull in one
  that can reach the network.

**Building them.** The 100 most-downloaded crates with a build script (ranks
3 to 703), each in a fresh Linux container (Rust 1.100.0, Debian bookworm,
arm64), dependencies fetched first, then built twice:

- With no network at all (`buildtrace offline`): **98 built**, and **no build
  attempted a single connection or DNS lookup**.
- With the network on, under `buildtrace run`: **no build contacted any
  host**. 98 built.
- The 2 that failed failed both ways, for reasons that have nothing to do with
  the network: clang-sys did not find `libclang`, and tiny-keccak refuses to
  build unless a hash-function feature is chosen.

For comparison, our earlier [buildtrace](https://github.com/officialasishkumar/buildtrace)
census found 9 of 25 well-known npm packages with native parts downloading
about 600 MB from outside the registry during `npm install`. Among popular
Rust crates the equivalent number is zero.

**Precision.** 30 random static findings were checked by hand against the
source: 25 were right. The 5 errors (a `set_var` counted as a read, reads
inside `#[cfg(test)]` modules, a `rerun-if-env-changed` counted as a read)
were fixed, and a fresh sample of 30 drawn after the fixes was 30 of 30 right.
Details and the one known remaining error are in RESULTS.md.

## Method

1. **Top list.** `GET /api/v1/crates?sort=downloads`, 10 pages of 100, one
   request per second, User-Agent `cratescan research
   (github.com/officialasishkumar)`. Saved as `results/top.json`.
2. **Versions and closures.** For each crate, the sparse index
   (`index.crates.io`) gives every release with its dependencies, features
   and `links`. cratescan takes crates.io's default version, then resolves
   what a fresh `cargo add <crate>` + `cargo build` would compile: normal and
   build dependencies (not dev), optional dependencies only when an enabled
   feature turns them on, features unified per crate across the graph
   (`dep:`, `crate/feature` and weak `crate?/feature` syntax), target-specific
   dependencies evaluated for `x86_64-unknown-linux-gnu`, each requirement
   resolved to the highest non-yanked matching version.
3. **Static analysis.** Every crate version in the top list or in any closure
   (1,270 in all) is downloaded from `static.crates.io` and read from the
   tarball in memory; nothing is extracted or executed. From `Cargo.toml`:
   build script path (`package.build`, or `build.rs` when not disabled),
   `links`, `[lib] proc-macro`, build-dependencies (including
   target-specific ones). From the build script and every module it declares
   (`mod x;`, `#[path]`, `include!`), after removing comments and
   `#[cfg(test)]` items with a small Rust lexer:
   - `Command::new(...)`, with the program resolved from a literal, a `let`
     binding, a `const`, or an environment variable such as `RUSTC`;
   - network use: `std::net`, `TcpStream`/`UdpSocket`, HTTP client crates
     (`reqwest`, `ureq`, `curl`, `attohttpc`, `minreq`, `hyper`, `isahc`, ...)
     in code or in build-dependencies, `git2`/`gix` clone or fetch, programs
     such as `curl`, `wget`, `git clone`;
   - URL literals, and URLs of archives or binaries;
   - environment variables read (`env::var`, `var_os`, helper functions,
     `env!`, `option_env!`), split into Cargo-set and other;
   - file writes (`fs::write`, `File::create`, `fs::copy`, `create_dir*`,
     `rename`, `OpenOptions::open`), with the destination traced through
     `let` bindings and classified as `OUT_DIR`, source tree, absolute path
     or unknown;
   - `cargo:` / `cargo::` directives, including `rustc-link-lib`,
     `rustc-link-search` and `rustc-link-arg`.
   Every finding keeps file, line and source text as evidence. The package
   is also scanned for C/C++/assembly sources and for binaries by file magic
   (ELF, PE, Mach-O, `ar`, wasm).
4. **Dynamic check.** For each of the 100 most-downloaded crates with a build
   script, one container (`--memory 3g --cpus 2`, `CARGO_BUILD_JOBS=2`, one
   shared registry cache volume, one container at a time): `cargo new`,
   `cargo add <crate>@=<version>`, `cargo fetch` with the network on; then
   `buildtrace offline -- cargo build --locked` (an empty network namespace,
   every connection attempt recorded with its errno and process); then
   `cargo clean` and `buildtrace run -- cargo build --locked` with the network
   on (every host contacted, with bytes and the process that opened the
   connection). With the lock file and every source already in place, Cargo
   has no reason to touch the network during either build, so any traffic
   would come from a build script, a program it starts, or a compiler.
   [buildtrace](https://github.com/officialasishkumar/buildtrace) does the
   tracing.
5. **Report.** `results/RESULTS.md` is generated from the raw data; no number
   in it is typed by hand.

## Limits, stated plainly

- **A static finding means the code is there, not that it runs.** Much of it
  sits behind a feature, a target check or an environment variable (libc
  starts `freebsd-version` only for FreeBSD targets; openssl-sys starts
  `bindgen` only with a feature). The dynamic check measures what actually
  runs, but only for default features on one target.
- **It is a lexer and regular expressions, not a Rust compiler.** Macros are
  not expanded, types are not resolved, program names computed at run time
  are reported as `unknown` (4 build scripts). A variable name held in a
  `const` is missed as an environment read; reads guarded by `cfg!(test)` are
  still counted. Helper crates (`cc`, `cmake`, `pkg-config`, `autocfg`, ...)
  are classified from a fixed list of what they do, not analysed.
- **"Can reach the network" covers the usual ways, not every way.** A build
  script could start a program that downloads (cmake's `FetchContent`, a
  Makefile calling curl) without any of the patterns above. The dynamic check
  covers that for the 100 crates it built.
- **The top 1,000 by all-time downloads**, at their current default version.
  Older versions still in wide use (syn 1, earlier `windows_*` releases) are
  analysed only when a closure reaches them. Crates outside the top 1,000,
  where unusual build scripts are more common, were not surveyed except as
  dependencies.
- **The closure resolver is not Cargo's.** It does not merge
  semver-compatible requirements onto one version, ignores `rust-version`,
  and models a fresh project with default features. Real projects enable
  more features, which can pull in more build scripts (bindgen, vendored
  OpenSSL, cmake builds).
- **The dynamic environment is generous.** `rust:1.100.0-bookworm` is built
  on Debian's buildpack-deps image, which already has `libssl-dev`,
  `libsqlite3-dev`, Python and many other development packages; on a minimal
  image more builds would fail (for missing libraries, not for network). It
  ran on arm64 Linux in Docker Desktop on a Mac; debug profile; one run per
  crate.
- **Downloads by Cargo itself are not counted.** The question is what build
  scripts and compilers fetch; `cargo fetch` from crates.io is the intended
  path and was done before tracing.

## Repeat it

Python 3.12 or newer, standard library only. The dynamic phase needs Docker
and the buildtrace Linux binary plus its IP database (set
`BUILDTRACE_CENSUS_DIR` to the directory holding `buildtrace-linux` and
`ip2asn-combined.tsv.gz`).

```
python3 -m unittest                      # tests
python3 -m cratescan top --n 1000        # 10 API requests, ~10 s
python3 -m cratescan static              # index + 1,270 .crate files (~170 MB, cached in data/), ~5 min
python3 -m cratescan dynamic --n 100     # ~30 min on a laptop, one container at a time
python3 -m cratescan report              # writes results/RESULTS.md and results/headline.json
python3 -m cratescan sample --n 30 --seed 7   # draw findings for a manual precision check
python3 -m cratescan scan some.crate     # analyse one .crate file and print JSON
```

`dynamic` pauses while macOS reports less than 15% free memory
(`--min-free`), and skips crates that already have a result.

## Files

- `cratescan/`: the tool (`analyze.py` static analysis, `rustlex.py` lexer,
  `closure.py` + `semver.py` + `cfg.py` resolver, `dynamic.py` container
  runs, `report.py` tables).
- `docker/Dockerfile`: the build image (stock Rust image plus strace and
  buildtrace).
- `results/top.json`: the top-1,000 list as fetched.
- `results/static.jsonl.gz`: one record per analysed crate version, with
  every finding and its evidence.
- `results/closure.json.gz`: the resolved closure of each top crate.
- `results/dynamic/`: `summary.jsonl.gz` (status and both buildtrace reports
  per crate), `raw-2026-11-28.tar.gz` (every buildtrace JSON, build log and
  `Cargo.lock`), `environment.txt`.
- `results/precision-round*.json`: the hand-checked samples with verdicts.

## License

MIT.
