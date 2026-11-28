# Talk proposal

## Title

What does cargo build run? 1,000 popular crates, measured

(57 characters)

## Alternate titles

- Build scripts in the wild: a census of crates.io's top 1,000
- Half of popular crates run a build script. Here is what they do
- cargo build with the network unplugged: 100 crates, zero connections

## Abstract (about 900 characters)

Every `cargo build` compiles and runs build scripts and proc macros from the
packages it pulls in, on the developer's machine and in CI. Asish Kumar
measured what that code does for the 1,000 most-downloaded crates. He read
every build script with a purpose-built analyser, resolved each crate's
dependency graph, and built the top 100 crates with a build script in
containers, once with no network and once with every connection traced.
Only 132 of the 1,000 have a build script, but 534 run at least one through
their dependencies. Nearly half of the build scripts only ask rustc which
features it supports. None can reach the network, and none of the 100 builds
tried to connect. That is the opposite of npm, where similar packages
download hundreds of megabytes while installing. The talk covers how the
measurement works, where static analysis was wrong, and what is left to
watch: native code, prebuilt binaries and environment variables.

## Benefits to the ecosystem (about 900 characters)

Build-time code execution is the part of the Rust supply chain that people
worry about most and measure least. This talk replaces guesses with numbers
anyone can check: an open tool (Python standard library only), the raw data
for 1,270 crate versions with file-and-line evidence for every finding, and
200 traced builds. For maintainers of sandboxed and offline builds
(distributions, Bazel and Nix users, air-gapped CI) it shows which popular
crates build with no network, and that the two failures were missing system
libraries, not downloads. For security reviewers it narrows the attention to
the handful of build scripts that compile C, run external tools or ship
binaries. For crate authors it shows what common practice looks like, which
makes an unusual build script easy to spot. The method can be rerun at every
release to catch regressions.

## Short abstract (about 280 characters)

Asish Kumar read every build script among crates.io's 1,000 most-downloaded
crates and built the top 100 with the network removed and traced. 53% run a
build script through their dependencies; none can reach the network, and no
build tried to connect.

## Key numbers (measured 28 November 2026)

- Top 1,000 crates: 132 (13.2%) have a build script, 79 are proc macros,
  18 declare `links`.
- 534 (53.4%) compile and run at least one build script through their
  dependencies; 541 (54.1%) at least one build script or proc macro.
- 168 distinct build scripts run when building all 1,000; proc-macro2,
  quote and libc account for most appearances (255, 253 and 171 closures).
- 61 of 132 build scripts (46%) only probe the compiler and set cfg flags.
  21 start a program other than rustc; 15 compile C, C++ or assembly.
- 0 build scripts can reach the network (static), confirmed by a keyword
  search of every build-script line.
- 100 builds with the network removed: 98 succeeded, 0 connection attempts,
  0 DNS lookups. 100 builds with the network on, traced: 0 hosts contacted.
  The 2 failures failed with the network on too (no libclang; a crate that
  requires a feature to be chosen).
- 27 crates ship C/C++/assembly source (108 MB); 15 ship prebuilt binaries
  (162 MB), 10 of them Windows import-library crates.
- 28 build scripts read environment variables Cargo does not set; 1 has code
  that writes outside `OUT_DIR` (ring, maintainer mode only).
- Precision: 25 of 30 hand-checked findings right in the first round; after
  fixing the analyser, 30 of 30 in a fresh sample.
- Comparison from the earlier buildtrace census: 9 of 25 well-known npm
  packages with native parts fetched about 600 MB from outside the registry
  during install.

## Outline (25 minutes)

1. **The question** (2 min). What runs when you type `cargo build`: build
   scripts on the host, proc macros inside rustc. Why sandboxed builds and
   security reviews care.
2. **How it was measured** (5 min). Top-1,000 list from the API; reading
   1,270 `.crate` files without unpacking them; a small Rust lexer, not a
   parser; resolving dependency closures from the sparse index; the
   container setup with `buildtrace offline` and `buildtrace run`.
3. **What the packages declare** (3 min). 13% have a build script, 54%
   inherit one. The three build scripts that appear everywhere and what they
   actually do.
4. **What build scripts do** (5 min). Probing rustc, compiling C, linking
   system libraries, generating code. The programs they start. Environment
   variables nobody documents. The one write outside `OUT_DIR`.
5. **Network: static and dynamic** (4 min). Zero network-capable build
   scripts; 200 traced builds with zero connections. The two failures and
   why they are not network failures. Contrast with npm.
6. **Where the analyser was wrong** (3 min). The precision check: `set_var`
   read as a read, tests inside build scripts, rerun directives. What a
   lexer cannot see.
7. **What is left to watch** (3 min). Vendored C (108 MB), prebuilt binaries
   (162 MB), features that switch on bindgen or cmake, crates outside the top
   1,000. How to rerun the census and what to look for in a build script
   review.

## Events it suits

- RustConf (main track; community and tooling).
- EuroRust.
- Rust Nation UK.
- RustWeek (Utrecht).
- Supply-chain security tracks and devrooms, such as FOSDEM's software
  supply-chain devroom and packaging/distribution tracks, where offline and
  reproducible builds are the topic.
