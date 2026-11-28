"""Static analysis of one .crate file: manifest facts, build script behaviour, shipped native code and binaries.

Nothing in the archive is executed or extracted to disk; files are read from the tarball in memory.
"""
import io
import posixpath
import re
import tarfile
import tomllib

from . import rustlex

# Build-dependency categories. A crate can be in more than one.
BUILD_DEP_CATEGORIES = {
    "compile_native": {"cc", "cmake", "cxx-build", "autotools", "meson-next", "nasm-rs", "cc-version"},
    "system_library": {"pkg-config", "vcpkg", "system-deps", "metadeps", "pkg_config"},
    "codegen": {"bindgen", "prost-build", "tonic-build", "tonic-prost-build", "protobuf-codegen", "protoc-bin-vendored",
                "protobuf-codegen-pure", "lalrpop", "cbindgen", "capnpc", "phf_codegen", "uniffi_build", "uniffi",
                "napi-build", "built", "vergen", "vergen-gitcl", "vergen-git2", "shadow-rs", "tauri-build", "pest_generator",
                "glib-build-tools", "embed-resource", "winres", "winresource", "csbindgen", "flatc-rust", "typify",
                "progenitor", "cynic-codegen", "slint-build", "windows-bindgen", "tera", "handlebars", "askama"},
    "probe_rustc": {"autocfg", "version_check", "rustc_version", "cfg_aliases", "rustversion", "rustc-cfg",
                    "rustc_version_runtime", "semver"},
    "network": {"reqwest", "ureq", "curl", "attohttpc", "minreq", "hyper", "isahc", "http_req", "ehttp", "surf",
                "hyper-util", "awc"},
    "git": {"git2", "gix"},
    "archive": {"tar", "flate2", "zip", "xz2", "bzip2", "zstd", "lzma-rs", "liblzma", "async-compression", "sevenz-rust"},
    "checksum": {"sha2", "sha256", "sha1", "md5", "md-5", "blake3", "ring", "hex"},
}
# HTTP clients: as build-dependencies they are only available to the build script, so their presence means the
# build script can fetch over the network. git2/gix are not counted here because build scripts mostly use them to
# read the local commit; a clone or fetch through them is caught by NET_CODE instead.
NETWORK_CLIENTS = BUILD_DEP_CATEGORIES["network"]

CARGO_ENV_EXACT = {"OUT_DIR", "TARGET", "HOST", "NUM_JOBS", "OPT_LEVEL", "DEBUG", "PROFILE", "RUSTC", "RUSTDOC",
                   "RUSTC_LINKER", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO"}
CARGO_ENV_PREFIX = ("CARGO_", "DEP_")

NATIVE_SRC_EXT = {".c", ".cc", ".cpp", ".cxx", ".c++", ".s", ".asm", ".m", ".mm", ".cu", ".f", ".f90"}
NATIVE_HDR_EXT = {".h", ".hh", ".hpp", ".hxx", ".inc", ".inl"}

ARCHIVE_EXT = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".zip", ".tar.zst", ".tar", ".gz", ".xz", ".7z",
               ".whl", ".jar", ".deb", ".rpm", ".dmg", ".exe", ".msi", ".so", ".dll", ".dylib", ".a", ".lib", ".bin")

NET_CODE = re.compile(
    r"\b(?:std\s*::\s*net\b|TcpStream\b|UdpSocket\b|TcpListener\b|ToSocketAddrs\b|"
    r"(?:reqwest|ureq|curl|attohttpc|minreq|isahc|http_req|ehttp|surf|hyper|awc)\s*::|"
    r"use\s+(?:reqwest|ureq|curl|attohttpc|minreq|isahc|http_req|ehttp|surf|hyper|awc)\b|"
    r"extern\s+crate\s+(?:reqwest|ureq|curl|attohttpc|minreq|isahc|http_req)\b|"
    r"(?:git2|gix)\s*::\s*(?:build\s*::\s*RepoBuilder|Remote|FetchOptions|clone|prepare_clone)|"
    r"\bRepository\s*::\s*clone\b)")
SPAWN = re.compile(r"\b(?:Command|process\s*::\s*Command)\s*::\s*new\s*\(")
ENV_READ = re.compile(r"\b(?!set_|remove_)(?:[a-z_]*_)?(?:var|var_os|getenv|get_env|tracked_env|env_var)\s*\(\s*\"([A-Za-z_][A-Za-z0-9_]*)\"")
ENV_MACRO = re.compile(r"\b(?:env|option_env)\s*!\s*\(\s*\"([A-Za-z_][A-Za-z0-9_]*)\"")
RERUN_ENV = re.compile(r"rerun-if-env-changed=([A-Za-z_][A-Za-z0-9_]*)")
WRITE = re.compile(r"\b(?:(?:fs\s*::\s*)(write|copy|create_dir_all|create_dir|remove_file|remove_dir_all|rename|hard_link)"
                   r"|File\s*::\s*(create|create_new)|(OpenOptions)\s*::\s*new\s*\(\s*\)(?:[^;]*?)\.open)\s*\(")
DIRECTIVE = re.compile(r"cargo::?(rustc-link-lib|rustc-link-search|rustc-link-arg[a-z-]*|rustc-cdylib-link-arg|"
                       r"rustc-cfg|rustc-check-cfg|rustc-env|rustc-flags|rerun-if-changed|rerun-if-env-changed|warning|"
                       r"error|metadata)=?([^\"\n]*)")
URL = re.compile(r"\b(?:https?|ftp)://[^\s\"'<>)\\]+")
MOD_DECL = re.compile(r"(?:#\s*\[\s*path\s*=\s*\"([^\"]+)\"\s*\]\s*)?(?:pub(?:\s*\([^)]*\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;")
INCLUDE = re.compile(r"\binclude\s*!\s*\(\s*\"([^\"]+)\"\s*\)")


CFG_TEST = re.compile(r"#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\]")


def drop_test_items(full, nostr):
    """Blank items marked #[cfg(test)] (unit tests inside build script modules never run during a build)."""
    spans = []
    for m in CFG_TEST.finditer(nostr):
        semi, brace = nostr.find(";", m.end()), nostr.find("{", m.end())
        if brace < 0 or (0 <= semi < brace):
            end = semi + 1 if semi >= 0 else m.end()
        else:
            body = rustlex.balanced(nostr, brace)
            end = brace + len(body) + 2
        spans.append((m.start(), end))
    if not spans:
        return full, nostr

    def blank(text):
        out, last = [], 0
        for a, b in spans:
            if a < last:
                continue
            out.append(text[last:a])
            out.append("".join(c if c == "\n" else " " for c in text[a:b]))
            last = b
        out.append(text[last:])
        return "".join(out)
    return blank(full), blank(nostr)


def classify_env(name):
    if name in CARGO_ENV_EXACT or name.startswith(CARGO_ENV_PREFIX):
        return "cargo"
    return "external"


def _magic(data, path):
    if data[:4] == b"\x7fELF":
        return "ELF"
    if data[:8] == b"!<arch>\n":
        return "ar archive (static library)"
    if data[:4] in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe"):
        return "Mach-O"
    if data[:2] == b"MZ" and len(data) > 0x40:
        off = int.from_bytes(data[0x3C:0x40], "little")
        if data[off:off + 4] == b"PE\0\0":
            return "PE"
    if data[:4] == b"\0asm":
        return "wasm"
    if data[:4] == b"\xca\xfe\xba\xbe" and path.endswith((".dylib", ".so", "")) and not path.endswith(".class"):
        return "Mach-O universal"
    return None


def read_crate(data):
    """Return {relative_path: bytes} for regular files in a .crate (gzipped tar with one top-level directory)."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf:
            if not m.isfile():
                continue
            parts = m.name.split("/", 1)
            if len(parts) != 2:
                continue
            f = tf.extractfile(m)
            files[parts[1]] = f.read() if f else b""
    return files


def _deps_from(table):
    out = {}
    for key, spec in (table or {}).items():
        if isinstance(spec, str):
            out[key] = {"package": key, "optional": False, "req": spec}
        elif isinstance(spec, dict):
            out[key] = {"package": spec.get("package", key), "optional": bool(spec.get("optional", False)),
                        "req": spec.get("version", "")}
    return out


def manifest_facts(manifest, files):
    pkg = manifest.get("package", {})
    lib = manifest.get("lib", {}) or {}
    build = pkg.get("build")
    if build is False:
        build_path, build_how = None, "disabled"
    elif isinstance(build, str):
        build_path, build_how = build, "explicit"
    elif build is True or "build.rs" in files:
        build_path, build_how = "build.rs", "auto"
    else:
        build_path, build_how = None, "none"
    if build_path is not None:
        build_path = posixpath.normpath(build_path.lstrip("./")) if build_path.startswith("./") else build_path
    deps, bdeps = _deps_from(manifest.get("dependencies")), _deps_from(
        manifest.get("build-dependencies") or manifest.get("build_dependencies"))
    for tgt, t in (manifest.get("target") or {}).items():
        for k, v in _deps_from(t.get("dependencies")).items():
            deps.setdefault(k, dict(v, target=tgt))
        for k, v in _deps_from(t.get("build-dependencies") or t.get("build_dependencies")).items():
            bdeps.setdefault(k, dict(v, target=tgt))
    return {
        "build_path": build_path,
        "build_how": build_how,
        "links": pkg.get("links"),
        "proc_macro": bool(lib.get("proc-macro") or lib.get("proc_macro")),
        "edition": pkg.get("edition"),
        "rust_version": pkg.get("rust-version"),
        "deps": {k: v["package"] for k, v in deps.items()},
        "build_deps": {v["package"]: {"optional": v["optional"], "alias": k, "target": v.get("target")}
                       for k, v in bdeps.items()},
    }


def build_script_sources(files, build_path, limit=60):
    """The build script plus the modules it declares (`mod x;`) and files it include!s, as {path: text}."""
    out = {}
    todo = [(build_path, True)]
    while todo and len(out) < limit:
        path, is_root = todo.pop()
        if path in out or path not in files:
            continue
        text = files[path].decode("utf-8", "replace")
        out[path] = text
        code, _ = drop_test_items(rustlex.strip(text), rustlex.strip(text, strings=True))
        d = posixpath.dirname(path)
        stem = posixpath.splitext(posixpath.basename(path))[0]
        sub = d if is_root or stem == "mod" else posixpath.join(d, stem)
        for m in MOD_DECL.finditer(code):
            if m[1]:
                todo.append((posixpath.normpath(posixpath.join(d, m[1])), False))
            else:
                todo.append((posixpath.join(sub, m[2] + ".rs") if sub else m[2] + ".rs", False))
                todo.append((posixpath.join(sub, m[2], "mod.rs") if sub else f"{m[2]}/mod.rs", True))
        for m in INCLUDE.finditer(code):
            if m[1].endswith(".rs"):
                todo.append((posixpath.normpath(posixpath.join(d, m[1])), False))
    return out


def _lookup_let(code, ident, before):
    """Text of the last `let [mut] ident = ...;` (or `ident = ...;`) that appears before offset."""
    best = None
    for m in re.finditer(r"\blet\s+(?:mut\s+)?" + re.escape(ident) + r"\b[^=;]*=([^;]*);", code):
        if m.start() < before:
            best = m[1]
    if best is None:
        for m in re.finditer(r"\b(?:const|static)\s+" + re.escape(ident) + r"\b[^=;]*=([^;]*);", code):
            best = m[1]
    if best is None:
        # function parameter or struct field: look at a fn signature mentioning it
        return None
    return best


def _resolve(code, expr, before, depth=3):
    """Expand a bare identifier, or the identifier at the head of a method chain, through `let` bindings."""
    text = expr
    for _ in range(depth):
        m = re.match(r"\s*&?\s*(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\b(?!\s*[(!:])", text)
        if not m:
            break
        val = _lookup_let(code, m[1], before)
        if val is None:
            break
        text = val + text[m.end():]
    return text


PROGRAM_HINTS = [
    ("rustc", re.compile(r"rustc|wrapper", re.I)),
    ("C/C++ compiler", re.compile(r"\b(?:cc|cxx|compiler|gcc|clang|\"CC\"|\"CXX\"|get_compiler)\b")),
    ("cargo", re.compile(r"\bCARGO\b|\bcargo\b")),
    ("make", re.compile(r"\bmake(?:_cmd|_program|_tool)?\b", re.I)),
    ("strip", re.compile(r"\bstrip\b")),
    ("llvm-config", re.compile(r"llvm_config|llvm-config", re.I)),
]


def _prog_name(text):
    base = posixpath.basename(text.replace("\\\\", "/")) or text
    return re.sub(r"\.(?:exe|bat|cmd)$", "", base, flags=re.I)


def program_of(code_full, code_nostr, args_start, args_end):
    """Best-effort name of the program a Command::new(...) call runs."""
    args = code_full[args_start:args_end]
    lit = re.match(r"\s*&?\s*\"([^\"]*)\"", args)
    if lit:
        return _prog_name(lit[1]), "literal"
    if PROGRAM_HINTS[0][1].search(args):
        return "rustc", "identifier"
    expr = _resolve(code_full, args.strip(), args_start)
    # drop cfg!(...) and comparisons, whose string literals are not program names
    expr = re.sub(r"cfg!\s*\([^)]*\)", " ", expr)
    expr = re.sub(r"[!=]=\s*\"[^\"]*\"|\"[^\"]*\"\s*[!=]=", " ", expr)
    env = re.search(r"\b(?:[a-z_]*_)?(?:var|var_os|getenv|env_var)\s*\(\s*\"([A-Z_][A-Z0-9_]*)\"", expr)
    lit = re.search(r"\"([^\"]+)\"", expr)
    if not env and lit and re.fullmatch(r"[A-Z][A-Z0-9_]*", lit[1]):
        env = lit   # a helper such as cargo_env_var("RUSTC") or a const holding the variable name
    if env:
        name = env[1]
        if name in ("RUSTC", "RUSTC_WRAPPER", "RUSTDOC"):
            return "rustc", "env " + name
        if name == "CARGO":
            return "cargo", "env CARGO"
        if name in ("CC", "CXX", "HOST_CC", "TARGET_CC", "AR"):
            return "C/C++ compiler", "env " + name
        return f"${name}", "env"
    if lit and re.fullmatch(r"[A-Za-z0-9_.+/-]+", lit[1]):
        return _prog_name(lit[1]), "resolved literal"
    for name, rx in PROGRAM_HINTS:
        if rx.search(expr):
            return name, "identifier"
    return "unknown", "dynamic"


def classify_write_target(code_full, expr, before):
    text = _resolve(code_full, expr, before)
    if re.search(r"out_?dir|\bout\b|out_path|outdir|\bdst\b|\bdest\b|out_file|outfile|target_dir|OUT_DIR", text, re.I):
        return "out_dir"
    if re.search(r"manifest_dir|CARGO_MANIFEST_DIR|current_dir\s*\(|\bsrc_dir\b|crate_dir|root_dir", text, re.I):
        return "source_tree"
    if re.search(r"\"/(?:tmp|usr|etc|var|home)", text):
        return "absolute"
    lit = re.fullmatch(r"\s*&?\s*(?:(?:Path\s*::\s*new|PathBuf\s*::\s*from)\s*\(\s*)?\"([^\"]+)\"\s*\)?\s*", text)
    if lit:
        # a relative path is resolved against the build script's working directory, the package root
        return "absolute" if lit[1].startswith("/") else "source_tree"
    return "unknown"


def analyse_build_script(sources):
    """Findings for a build script given {path: text}."""
    findings = []
    for path, text in sources.items():
        full = rustlex.strip(text)            # comments blanked, strings kept
        nostr = rustlex.strip(text, strings=True)
        full, nostr = drop_test_items(full, nostr)
        live = set()                          # offsets of string literals that survive the cfg(test) blanking
        for off, _ in rustlex.string_literals(text):
            if nostr[off:off + 1] != " ":
                live.add(off)

        def add(kind, detail, off, how=None):
            ln = rustlex.line_of(text, off)
            line = text.splitlines()[ln - 1].strip() if text.splitlines() else ""
            f = {"kind": kind, "detail": detail, "file": path, "line": ln, "text": line[:200]}
            if how:
                f["how"] = how
            findings.append(f)

        for m in SPAWN.finditer(nostr):
            open_at = m.end() - 1
            inner = rustlex.balanced(nostr, open_at)
            prog, how = program_of(full, nostr, open_at + 1, open_at + 1 + len(inner))
            add("spawn", prog, m.start(), how)
        for m in NET_CODE.finditer(nostr):
            add("net_code", re.sub(r"\s+", "", m[0]), m.start())
        seen_env = set()
        for rx in (ENV_READ, ENV_MACRO):
            for m in rx.finditer(full):
                # only count the first quoted argument if it is inside the call (strings are kept in `full`)
                if m[1] not in seen_env:
                    seen_env.add(m[1])
                    add("env", m[1], m.start(), classify_env(m[1]))
        for m in WRITE.finditer(nostr):
            op = m[1] or m[2] or m[3]
            open_at = m.end() - 1
            inner = rustlex.balanced(nostr, open_at)
            args = full[open_at + 1:open_at + 1 + len(inner)]
            # split at top-level commas; the destination is the second argument of copy/rename/hard_link
            depth, cuts = 0, []
            for i, ch in enumerate(inner):
                depth += ch in "([{"
                depth -= ch in ")]}"
                if ch == "," and depth == 0:
                    cuts.append(i)
            bounds = [-1] + cuts + [len(inner)]
            parts = [args[bounds[i] + 1:bounds[i + 1]] for i in range(len(bounds) - 1)]
            args = parts[1] if op in ("copy", "rename", "hard_link") and len(parts) > 1 else parts[0]
            add("write", classify_write_target(full, args.strip(), m.start()), m.start(), op)
        for off, lit in rustlex.string_literals(text):
            if off not in live:
                continue
            for d in DIRECTIVE.finditer(lit):
                kind = d[1]
                if kind.startswith("rustc-link") or kind in ("rustc-flags", "rustc-cdylib-link-arg"):
                    add("link", f"{kind}={d[2]}", off)
                else:
                    add("directive", kind, off)
            for u in URL.finditer(lit):
                url = u[0].rstrip(".,;:")
                kind = "archive_url" if url.lower().split("?")[0].endswith(ARCHIVE_EXT) else "url"
                add(kind, url, off)
            for e in RERUN_ENV.finditer(lit):
                # declared as an input via rerun-if-env-changed; not counted as a read
                add("env_watch", e[1], off, classify_env(e[1]))
    return findings


def summarise_build(findings, build_deps):
    """Derive the boolean flags the census counts from raw findings and build-dependencies."""
    kinds = {}
    for f in findings:
        kinds.setdefault(f["kind"], []).append(f)
    progs = sorted({f["detail"] for f in kinds.get("spawn", [])})
    bd = set(build_deps)
    cats = {c for c, names in BUILD_DEP_CATEGORIES.items() if bd & names}
    net_deps = sorted(bd & NETWORK_CLIENTS)
    spawn_net = sorted(p for p in progs if p in ("curl", "wget", "git", "aria2c", "fetch", "scp", "rsync", "npm", "pip",
                                                  "pip3", "go", "docker", "gh", "svn", "hg"))
    git_net = False
    if "git" in progs:
        git_net = any(re.search(r"\"(?:clone|fetch|pull|ls-remote|submodule)\"", f["text"]) for f in findings
                      if f["kind"] == "spawn") or any("clone" in f["text"] or "submodule" in f["text"]
                                                       for f in findings if f["kind"] == "spawn")
    s = {
        "spawns": bool(progs),
        "programs": progs,
        "net_code": sorted({f["detail"] for f in kinds.get("net_code", [])}),
        "network_build_deps": net_deps,
        "spawns_network_tool": [p for p in spawn_net if p != "git"] + (["git (clone/fetch)"] if git_net else []),
        "urls": sorted({f["detail"] for f in kinds.get("url", [])}),
        "archive_urls": sorted({f["detail"] for f in kinds.get("archive_url", [])}),
        "env_external": sorted({f["detail"] for f in kinds.get("env", []) if f.get("how") == "external"}),
        "env_cargo": sorted({f["detail"] for f in kinds.get("env", []) if f.get("how") == "cargo"}),
        "env_watched": sorted({f["detail"] for f in kinds.get("env_watch", [])}),
        "writes": sorted({f["detail"] for f in kinds.get("write", []) if f.get("how") not in ("remove_file", "remove_dir_all")}),
        "writes_outside_out_dir": any(f["detail"] in ("source_tree", "absolute") and
                                      f.get("how") not in ("remove_file", "remove_dir_all")
                                      for f in kinds.get("write", [])),
        "link_directives": sorted({f["detail"] for f in kinds.get("link", [])}),
        "directives": sorted({f["detail"] for f in kinds.get("directive", [])}),
        "build_dep_categories": sorted(cats),
    }
    s["can_network"] = bool(s["net_code"] or net_deps or s["spawns_network_tool"])
    # What is the build script for? (multi-label)
    purposes = set()
    if "compile_native" in cats or any(p in ("cc", "gcc", "g++", "clang", "clang++", "make", "cmake", "C/C++ compiler",
                                             "nasm", "yasm", "ar", "meson", "ninja", "autoreconf", "configure", "sh",
                                             "bash", "perl") for p in progs):
        purposes.add("compile native code")
    if "system_library" in cats or s["link_directives"] or "pkg-config" in progs:
        purposes.add("link native library")
    if "codegen" in cats or "out_dir" in s["writes"] or "protoc" in progs:
        purposes.add("generate code")
    if "probe_rustc" in cats or "rustc" in progs or "rustc-cfg" in s["directives"]:
        purposes.add("probe compiler or cfg")
    if s["can_network"]:
        purposes.add("network")
    if not purposes:
        purposes.add("other (metadata, rerun, env only)")
    s["purposes"] = sorted(purposes)
    return s


def analyse_crate(data, name=None, version=None):
    files = read_crate(data)
    res = {"name": name, "version": version, "crate_bytes": len(data), "files": len(files),
           "unpacked_bytes": sum(len(v) for v in files.values())}
    try:
        manifest = tomllib.loads(files.get("Cargo.toml", b"").decode("utf-8", "replace"))
    except tomllib.TOMLDecodeError as e:
        res["error"] = f"Cargo.toml: {e}"
        manifest = {}
    res.update(manifest_facts(manifest, files))
    if res["build_path"] and res["build_path"] not in files:
        res["build_missing"] = True
    res["has_build_script"] = bool(res["build_path"]) and not res.get("build_missing")
    if res["has_build_script"]:
        srcs = build_script_sources(files, res["build_path"])
        res["build_files"] = sorted(srcs)
        res["build_lines"] = sum(t.count("\n") + 1 for t in srcs.values())
        res["findings"] = analyse_build_script(srcs)
        res["build"] = summarise_build(res["findings"], res["build_deps"])
    # native code and prebuilt binaries shipped in the package
    nsrc = nhdr = nbytes = 0
    bins = []
    for p, b in files.items():
        ext = posixpath.splitext(p.lower())[1]
        if ext in NATIVE_SRC_EXT:
            nsrc += 1
            nbytes += len(b)
        elif ext in NATIVE_HDR_EXT:
            nhdr += 1
            nbytes += len(b)
        kind = _magic(b[:4096] if len(b) > 4096 else b, p.lower())
        if kind:
            bins.append({"path": p, "kind": kind, "bytes": len(b)})
    res["native"] = {"sources": nsrc, "headers": nhdr, "bytes": nbytes}
    res["binaries"] = bins
    return res
