import gzip
import io
import json
import tarfile
import unittest

from cratescan import analyze, cfg, rustlex
from cratescan.closure import Resolver, latest, parse_index
from cratescan.semver import Req, Version, best_match


def make_crate(name, version, files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, text in files.items():
            data = text.encode() if isinstance(text, str) else text
            ti = tarfile.TarInfo(f"{name}-{version}/{path}")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


class SemverTest(unittest.TestCase):
    def m(self, req, ver):
        return Req(req).matches(Version(ver))

    def test_caret(self):
        self.assertTrue(self.m("1.2", "1.9.0"))
        self.assertFalse(self.m("1.2", "2.0.0"))
        self.assertTrue(self.m("^0.2.3", "0.2.9"))
        self.assertFalse(self.m("^0.2.3", "0.3.0"))
        self.assertFalse(self.m("^0.0.3", "0.0.4"))

    def test_tilde_wildcard_ranges(self):
        self.assertTrue(self.m("~1.2.3", "1.2.9"))
        self.assertFalse(self.m("~1.2.3", "1.3.0"))
        self.assertTrue(self.m("1.*", "1.7.0"))
        self.assertTrue(self.m(">=0.5, <0.8", "0.7.1"))
        self.assertFalse(self.m(">=0.5, <0.8", "0.8.0"))
        self.assertTrue(self.m("=1.0.5", "1.0.5"))
        self.assertFalse(self.m("=1.0.5", "1.0.6"))

    def test_prerelease_only_when_asked(self):
        self.assertFalse(self.m("1", "1.1.0-alpha.1"))
        self.assertTrue(self.m("^1.1.0-alpha.1", "1.1.0-alpha.2"))

    def test_best_match(self):
        vs = [Version(v) for v in ["1.0.0", "1.4.2", "2.0.0", "1.5.0-rc.1"]]
        self.assertEqual(best_match("1", vs).text, "1.4.2")
        self.assertEqual(best_match("*", vs).text, "2.0.0")


class CfgTest(unittest.TestCase):
    def test_cfg(self):
        self.assertTrue(cfg.matches(None))
        self.assertTrue(cfg.matches("cfg(unix)"))
        self.assertFalse(cfg.matches("cfg(windows)"))
        self.assertTrue(cfg.matches('cfg(all(target_os = "linux", not(target_env = "musl")))'))
        self.assertTrue(cfg.matches('cfg(any(target_os = "macos", target_arch = "x86_64"))'))
        self.assertFalse(cfg.matches('cfg(target_arch = "wasm32")'))
        self.assertTrue(cfg.matches("x86_64-unknown-linux-gnu"))
        self.assertFalse(cfg.matches("x86_64-pc-windows-msvc"))
        self.assertTrue(cfg.matches('cfg(target_arch = "aarch64")', "aarch64-unknown-linux-gnu"))


class LexTest(unittest.TestCase):
    def test_comments_and_strings(self):
        src = 'let a = "// not a comment"; // Command::new("x")\n/* outer /* nested */ Command::new("y") */ let c = \'"\';\n'
        stripped = rustlex.strip(src)
        self.assertEqual(len(stripped), len(src))
        self.assertNotIn("Command", stripped)
        self.assertIn('"// not a comment"', stripped)
        nostr = rustlex.strip(src, strings=True)
        self.assertNotIn("not a comment", nostr)
        self.assertEqual([v for _, v in rustlex.string_literals(src)], ["// not a comment"])

    def test_raw_strings_and_lifetimes(self):
        src = "fn f<'a>(x: &'a str) { let s = r#\"he said \"hi\"\"#; let c = 'x'; }"
        lits = [v for _, v in rustlex.string_literals(src)]
        self.assertEqual(lits, ['he said "hi"'])


BUILD_RS = r'''
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;
mod helper;

fn main() {
    // Command::new("ignored-in-comment")
    let out = PathBuf::from(env::var("OUT_DIR").unwrap());
    let rustc = env::var("RUSTC").unwrap();
    let v = Command::new(rustc).arg("--version").output();
    let _ = Command::new("git").args(["rev-parse", "HEAD"]).output();
    fs::write(out.join("gen.rs"), "pub const X: u8 = 1;").unwrap();
    fs::write("src/generated.rs", "// oops").unwrap();
    if env::var("FOO_STATIC").is_ok() {
        println!("cargo:rustc-link-lib=static=foo");
    }
    println!("cargo:rustc-link-search=native=/usr/local/lib");
    println!("cargo:rustc-cfg=has_foo");
    println!("cargo:rerun-if-env-changed=FOO_DIR");
}
'''

HELPER_RS = r'''
pub fn fetch() {
    let body = ureq::get("https://example.org/foo-1.0.tar.gz").call();
}
'''

CARGO_TOML = '''
[package]
name = "demo-sys"
version = "0.1.0"
edition = "2021"
build = "build.rs"
links = "foo"

[build-dependencies]
cc = "1"
ureq = { version = "2", optional = true }

[target.'cfg(windows)'.build-dependencies]
vcpkg = "0.2"
'''


class AnalyseTest(unittest.TestCase):
    def setUp(self):
        self.data = make_crate("demo-sys", "0.1.0", {
            "Cargo.toml": CARGO_TOML, "build.rs": BUILD_RS, "helper.rs": HELPER_RS, "src/lib.rs": "",
            "vendor/foo.c": "int foo(void){return 1;}", "vendor/foo.h": "int foo(void);",
            "prebuilt/libfoo.a": b"!<arch>\nxxxxxxxx", "prebuilt/x.so": b"\x7fELF" + b"\0" * 60,
        })
        self.r = analyze.analyse_crate(self.data, "demo-sys", "0.1.0")

    def test_manifest(self):
        r = self.r
        self.assertTrue(r["has_build_script"])
        self.assertEqual(r["links"], "foo")
        self.assertFalse(r["proc_macro"])
        self.assertEqual(set(r["build_deps"]), {"cc", "ureq", "vcpkg"})
        self.assertTrue(r["build_deps"]["ureq"]["optional"])
        self.assertEqual(r["build_files"], ["build.rs", "helper.rs"])

    def test_build_findings(self):
        b = self.r["build"]
        self.assertEqual(b["programs"], ["git", "rustc"])
        self.assertIn("ureq::", b["net_code"])
        self.assertEqual(b["network_build_deps"], ["ureq"])
        self.assertTrue(b["can_network"])
        self.assertEqual(b["archive_urls"], ["https://example.org/foo-1.0.tar.gz"])
        self.assertEqual(b["env_external"], ["FOO_STATIC"])
        self.assertEqual(b["env_watched"], ["FOO_DIR"])
        self.assertIn("OUT_DIR", b["env_cargo"])
        self.assertIn("RUSTC", b["env_cargo"])
        self.assertTrue(b["writes_outside_out_dir"])
        self.assertEqual(b["writes"], ["out_dir", "source_tree"])
        self.assertIn("rustc-link-lib=static=foo", b["link_directives"])
        self.assertIn("rustc-cfg", b["directives"])
        self.assertIn("compile native code", b["purposes"])
        self.assertIn("network", b["purposes"])

    def test_native_and_binaries(self):
        self.assertEqual(self.r["native"]["sources"], 1)
        self.assertEqual(self.r["native"]["headers"], 1)
        kinds = sorted(b["kind"] for b in self.r["binaries"])
        self.assertEqual(kinds, ["ELF", "ar archive (static library)"])

    def test_proc_macro_and_no_build(self):
        data = make_crate("m", "1.0.0", {"Cargo.toml": '[package]\nname="m"\nversion="1.0.0"\nbuild=false\n[lib]\nproc-macro=true\n',
                                         "build.rs": "fn main(){}", "src/lib.rs": ""})
        r = analyze.analyse_crate(data)
        self.assertTrue(r["proc_macro"])
        self.assertFalse(r["has_build_script"])

    def test_auto_detected_build_script_and_mod_dir(self):
        data = make_crate("a", "1.0.0", {
            "Cargo.toml": '[package]\nname="a"\nversion="1.0.0"\nbuild="build/main.rs"\n',
            "build/main.rs": "mod find;\nfn main(){ find::go(); }",
            "build/find.rs": 'pub fn go(){ let _ = std::process::Command::new("pkg-config").output(); }',
        })
        r = analyze.analyse_crate(data)
        self.assertEqual(r["build_files"], ["build/find.rs", "build/main.rs"])
        self.assertEqual(r["build"]["programs"], ["pkg-config"])
        data = make_crate("b", "1.0.0", {"Cargo.toml": '[package]\nname="b"\nversion="1.0.0"\n', "build.rs": "fn main(){}"})
        self.assertTrue(analyze.analyse_crate(data)["has_build_script"])

    def test_program_resolution(self):
        src = '''
        fn main() {
            let emcc = if cfg!(target_os = "windows") { "emcc.bat" } else { "emcc" };
            let _ = Command::new(emcc).output();
            let rustc = cargo_env_var("RUSTC");
            let _ = Command::new(rustc).output();
            let tool = std::env::var("PROTOC").unwrap();
            let _ = Command::new(&tool).output();
        }'''
        f = analyze.analyse_build_script({"build.rs": src})
        progs = [x["detail"] for x in f if x["kind"] == "spawn"]
        self.assertEqual(progs, ["emcc", "rustc", "$PROTOC"])

    def test_set_var_and_test_code_are_not_reads(self):
        src = '''
        fn main() {
            unsafe { std::env::set_var("CMAKE", "/usr/bin/cmake"); }
            let _ = std::env::var("REAL_ONE");
        }
        #[cfg(test)]
        mod tests {
            #[test]
            fn t() { assert!(std::env::var("TEST_ONLY").is_err()); println!("cargo:rustc-link-lib=testlib"); }
        }
        #[cfg(test)]
        mod more;
        '''
        f = analyze.analyse_build_script({"build.rs": src})
        self.assertEqual([x["detail"] for x in f if x["kind"] == "env"], ["REAL_ONE"])
        self.assertEqual([x for x in f if x["kind"] == "link"], [])

    def test_command_env_is_not_a_read(self):
        f = analyze.analyse_build_script({"build.rs": 'fn main(){ Command::new("make").env("CFLAGS", "-O2"); }'})
        self.assertEqual([x for x in f if x["kind"] == "env"], [])


def index_lines(entries):
    return "\n".join(json.dumps(e) for e in entries)


class ClosureTest(unittest.TestCase):
    def setUp(self):
        dep = lambda name, req, **kw: dict({"name": name, "req": req, "features": [], "optional": False,
                                            "default_features": True, "target": None, "kind": "normal"}, **kw)
        idx = {
            "app": [{"vers": "1.0.0", "deps": [dep("lib", "^1"), dep("tool", "^0.3", kind="build"),
                                                 dep("winonly", "1", target="cfg(windows)"),
                                                 dep("devonly", "1", kind="dev"),
                                                 dep("opt", "1", optional=True)],
                     "features": {"default": ["fancy"], "fancy": ["lib/extra"], "unused": ["dep:opt"]}, "yanked": False}],
            "lib": [{"vers": "1.2.0", "deps": [dep("extra-dep", "1", optional=True)],
                     "features": {"extra": ["dep:extra-dep"]}, "yanked": False},
                    {"vers": "1.3.0", "deps": [], "features": {}, "yanked": True}],
            "tool": [{"vers": "0.3.1", "deps": [], "features": {}, "yanked": False}],
            "extra-dep": [{"vers": "1.0.0", "deps": [], "features": {}, "yanked": False}],
            "winonly": [{"vers": "1.0.0", "deps": [], "features": {}, "yanked": False}],
            "opt": [{"vers": "1.0.0", "deps": [], "features": {}, "yanked": False}],
        }
        self.idx = {k: parse_index(index_lines(v)) for k, v in idx.items()}

    def test_closure(self):
        r = Resolver(lambda n: self.idx.get(n))
        nodes = r.closure("app", "1.0.0")
        self.assertEqual(sorted(n for n, _ in nodes), ["app", "extra-dep", "lib", "tool"])
        self.assertIn(("lib", "1.2.0"), nodes)          # 1.3.0 is yanked
        self.assertEqual(nodes[("tool", "0.3.1")]["kind"], ["build"])

    def test_latest(self):
        self.assertEqual(latest({"1.0.0": {}, "2.0.0-rc.1": {}, "1.5.0": {}}), "1.5.0")


if __name__ == "__main__":
    unittest.main()
