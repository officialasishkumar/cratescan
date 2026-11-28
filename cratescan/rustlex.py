"""A small Rust lexer: blank out comments (and optionally string contents) while keeping offsets and line numbers."""


def _blank(chunk):
    return "".join(c if c == "\n" else " " for c in chunk)


def scan(src):
    """Yield (kind, start, end) spans for comments and string/char literals. kind is 'comment' or 'string'."""
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            yield "comment", i, j
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif src.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            yield "comment", i, j
            i = j
            continue
        # raw strings: r"..", r#".."#, br"..", cr".."
        if c in "rbc" and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
            j = i + 1
            if c in "bc" and j < n and src[j] == "r":
                j += 1
            if src[j - 1] == "r" and j < n and src[j] in '#"':
                k = j
                while k < n and src[k] == "#":
                    k += 1
                if k < n and src[k] == '"':
                    hashes = k - j
                    end = src.find('"' + "#" * hashes, k + 1)
                    end = n if end < 0 else end + 1 + hashes
                    yield "string", i, end
                    i = end
                    continue
            if c in "bc" and i + 1 < n and src[i + 1] == '"':
                i += 1
                c = '"'
                start = i - 1
                j = i + 1
                while j < n and src[j] != '"':
                    j += 2 if src[j] == "\\" else 1
                yield "string", start, min(j + 1, n)
                i = j + 1
                continue
        if c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            yield "string", i, min(j + 1, n)
            i = j + 1
            continue
        if c == "'":
            # char literal or lifetime/label
            if i + 1 < n and src[i + 1] == "\\":
                j = src.find("'", i + 2)
                if src.startswith("\\'", i + 1):
                    j = src.find("'", i + 3)
                j = n if j < 0 else j + 1
                yield "string", i, j
                i = j
                continue
            if i + 2 < n and src[i + 2] == "'":
                yield "string", i, i + 3
                i += 3
                continue
            # multi-byte char like 'é' is a single Python char, so it is covered above
            i += 1
            continue
        i += 1


def strip(src, strings=False):
    """Return src with comments blanked (and string contents blanked too if strings=True).

    Quote characters of strings are kept so that the code still reads as code.
    """
    out, last = [], 0
    for kind, s, e in scan(src):
        if kind == "comment":
            out.append(src[last:s])
            out.append(_blank(src[s:e]))
            last = e
        elif strings:
            out.append(src[last:s + 1])
            out.append(_blank(src[s + 1:e - 1]))
            out.append(src[e - 1:e])
            last = e
    out.append(src[last:])
    return "".join(out)


def string_literals(src):
    """Return [(offset, value)] for every string literal outside comments (escapes left as written)."""
    res = []
    for kind, s, e in scan(src):
        if kind != "string" or src[s] == "'":
            continue
        lit = src[s:e]
        q = lit.find('"')
        body = lit[q + 1:]
        body = body.rstrip("#")
        res.append((s, body[:-1] if body.endswith('"') else body))
    return res


def line_of(src, offset):
    return src.count("\n", 0, offset) + 1


def balanced(src, open_at):
    """Given the index of an opening '(' return the text up to its matching ')'. Strings must be pre-blanked."""
    depth, j = 0, open_at
    while j < len(src):
        ch = src[j]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return src[open_at + 1:j]
        j += 1
    return src[open_at + 1:]
