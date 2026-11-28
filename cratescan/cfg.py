"""Evaluate Cargo `[target.'cfg(...)'.dependencies]` keys for one target triple."""
import re

TARGETS = {
    "x86_64-unknown-linux-gnu": {
        "names": {"unix"},
        "kv": {
            "target_os": {"linux"}, "target_family": {"unix"}, "target_arch": {"x86_64"},
            "target_env": {"gnu"}, "target_vendor": {"unknown"}, "target_pointer_width": {"64"},
            "target_endian": {"little"}, "panic": {"unwind"},
            "target_has_atomic": {"8", "16", "32", "64", "ptr"},
            "target_feature": {"fxsr", "sse", "sse2"},
        },
    },
    "aarch64-unknown-linux-gnu": {
        "names": {"unix"},
        "kv": {
            "target_os": {"linux"}, "target_family": {"unix"}, "target_arch": {"aarch64"},
            "target_env": {"gnu"}, "target_vendor": {"unknown"}, "target_pointer_width": {"64"},
            "target_endian": {"little"}, "panic": {"unwind"},
            "target_has_atomic": {"8", "16", "32", "64", "128", "ptr"},
            "target_feature": {"neon"},
        },
    },
}

_TOKEN = re.compile(r'\s*(?:(\()|(\))|(,)|(=)|("(?:[^"\\]|\\.)*")|([A-Za-z_][A-Za-z0-9_]*))')


def _tokens(s):
    pos, out = 0, []
    s = s.strip()
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        if not m or m.end() == pos:
            raise ValueError(f"bad cfg {s!r}")
        pos = m.end()
        for i, kind in enumerate(("(", ")", ",", "=", "str", "ident")):
            if m[i + 1] is not None:
                out.append((kind, m[i + 1].strip('"') if kind == "str" else m[i + 1]))
                break
    return out


def _parse(toks, i, target):
    kind, val = toks[i]
    if kind != "ident":
        raise ValueError("expected ident")
    if val in ("all", "any", "not") and i + 1 < len(toks) and toks[i + 1][0] == "(":
        i += 2
        vals = []
        while toks[i][0] != ")":
            v, i = _parse(toks, i, target)
            vals.append(v)
            if toks[i][0] == ",":
                i += 1
        i += 1
        if val == "all":
            return all(vals), i
        if val == "any":
            return any(vals), i
        return (not vals[0]) if vals else True, i
    if i + 1 < len(toks) and toks[i + 1][0] == "=":
        value = toks[i + 2][1]
        return value in target["kv"].get(val, set()), i + 3
    return val in target["names"], i + 1


def matches(spec, triple="x86_64-unknown-linux-gnu"):
    """True if a dependency's `target` field applies to the triple. None/empty means all targets."""
    if not spec:
        return True
    spec = spec.strip()
    if not spec.startswith("cfg("):
        return spec == triple
    target = TARGETS[triple]
    try:
        toks = _tokens(spec[4:-1])
        v, _ = _parse(toks, 0, target)
        return v
    except (ValueError, IndexError):
        return False
