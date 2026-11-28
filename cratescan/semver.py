"""Just enough of Cargo's semver rules to pick the version a requirement resolves to."""
import re

_VER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


class Version:
    __slots__ = ("major", "minor", "patch", "pre", "text")

    def __init__(self, text):
        m = _VER.match(text.strip())
        if not m:
            raise ValueError(f"bad version {text!r}")
        self.major, self.minor, self.patch = int(m[1]), int(m[2]), int(m[3])
        self.pre = tuple(m[4].split(".")) if m[4] else ()
        self.text = text

    def key(self):
        # A pre-release sorts before its release; numeric identifiers sort numerically.
        pre = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in self.pre)
        return (self.major, self.minor, self.patch, 0 if self.pre else 1, pre)

    def __lt__(self, other):
        return self.key() < other.key()

    def __eq__(self, other):
        return self.key() == other.key()

    def __hash__(self):
        return hash(self.key())

    def __repr__(self):
        return self.text


def _partial(s):
    """Parse '1', '1.2', '1.2.3', '1.2.3-alpha', '1.*' into (major, minor|None, patch|None, pre)."""
    s = s.strip()
    pre = ()
    if "-" in s:
        s, p = s.split("-", 1)
        pre = tuple(p.split("+")[0].split("."))
    s = s.split("+")[0]
    parts = [p for p in s.split(".") if p not in ("*", "x", "X")]
    nums = [int(p) for p in parts]
    while len(nums) < 3:
        nums.append(None)
    return nums[0], nums[1], nums[2], pre


def _cmp_bounds(op, major, minor, patch, pre):
    """Turn one comparator into a list of (op, Version) bounds."""
    def v(a, b, c, p=()):
        t = f"{a}.{b}.{c}" + ("-" + ".".join(p) if p else "")
        return Version(t)

    if major is None:
        return []
    if op in ("^", ""):
        lo = v(major, minor or 0, patch or 0, pre)
        if major > 0 or minor is None:
            hi = v(major + 1, 0, 0)
        elif minor > 0 or patch is None:
            hi = v(0, minor + 1, 0)
        else:
            hi = v(0, 0, patch + 1)
        return [(">=", lo), ("<", hi)]
    if op == "~":
        lo = v(major, minor or 0, patch or 0, pre)
        hi = v(major, minor + 1, 0) if minor is not None else v(major + 1, 0, 0)
        return [(">=", lo), ("<", hi)]
    if op == "=":
        if minor is None:
            return [(">=", v(major, 0, 0)), ("<", v(major + 1, 0, 0))]
        if patch is None:
            return [(">=", v(major, minor, 0)), ("<", v(major, minor + 1, 0))]
        return [("=", v(major, minor, patch, pre))]
    if op == "*":
        if minor is None:
            return [(">=", v(major, 0, 0)), ("<", v(major + 1, 0, 0))]
        return [(">=", v(major, minor, 0)), ("<", v(major, minor + 1, 0))]
    if op in (">", ">=", "<", "<="):
        if op == ">" and (minor is None or patch is None):
            # >1 means >=2.0.0, >1.2 means >=1.3.0
            nxt = v(major + 1, 0, 0) if minor is None else v(major, minor + 1, 0)
            return [(">=", nxt)]
        if op == "<=" and (minor is None or patch is None):
            nxt = v(major + 1, 0, 0) if minor is None else v(major, minor + 1, 0)
            return [("<", nxt)]
        return [(op, v(major, minor or 0, patch or 0, pre))]
    raise ValueError(op)


class Req:
    def __init__(self, text):
        self.text = text
        self.bounds = []
        self.allows_pre = set()
        for part in text.split(","):
            part = part.strip()
            if not part or part == "*":
                continue
            m = re.match(r"^(\^|~|=|>=|<=|>|<)?\s*(.+)$", part)
            op, rest = m[1] or "", m[2]
            if "*" in rest or rest.lower().endswith(".x"):
                op = "*" if op in ("", "=") else op
            major, minor, patch, pre = _partial(rest)
            self.bounds += _cmp_bounds(op, major, minor, patch, pre)
            if pre:
                self.allows_pre.add((major, minor, patch))

    def matches(self, ver):
        if ver.pre and (ver.major, ver.minor, ver.patch) not in self.allows_pre:
            return False
        for op, b in self.bounds:
            k, bk = ver.key(), b.key()
            if op == ">=" and not k >= bk:
                return False
            if op == ">" and not k > bk:
                return False
            if op == "<" and not k < bk:
                return False
            if op == "<=" and not k <= bk:
                return False
            if op == "=" and k != bk:
                return False
        return True


def best_match(req_text, versions):
    """Highest Version in versions (iterable of Version) matching the requirement, or None."""
    req = Req(req_text)
    best = None
    for v in versions:
        if req.matches(v) and (best is None or best < v):
            best = v
    return best
