#!/usr/bin/env python3
"""Builds the feeder's web UI: web/src/* -> micropython/www/index.html.gz (one self-contained, gzipped page).

    python3 web/build.py [--html FILE]     # --html also writes the page before gzip, for reading it
    python3 web/build.py --self-test       # checks the two minifiers on small cases, builds nothing

CPython standard library only. The same sources always give the same bytes (gzip mtime 0, no file name),
so the output can be committed. Exits 1 when the gzip is over the 40 KB budget of SPEC 2.1.

The minifiers are deliberately timid: they drop comments and whitespace that cannot matter and leave
everything else alone. Strings, regex literals and /*! ... */ comments are copied through untouched.
Template literals are refused instead of guessed at, so app.js stays in the subset this file understands.
The CSS "inset" shorthand is refused too: older phones drop it, and the sheet and dialogs depend on it.
"""
import gzip
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
OUT = os.path.join(HERE, "..", "micropython", "www", "index.html.gz")
LIMIT = 40 * 1024

# A "/" after one of these starts a regex literal, after anything else it divides.
RE_AFTER_CHARS = "(,=:[!&|?{};+-*%<>~^"
RE_AFTER_WORDS = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do", "else"}
# A line break after one of these never ends a statement, so it can go ("+" and "-" are not here: a++ / a--).
JOIN_AFTER = ";{,([=?:&|"
JOIN_BEFORE = "})],;."
# Two operators that would fuse into another token, or into a comment, if the space between them went.
KEEP_APART = {"++", "+-", "-+", "--", "//", "/*", "*/", "<!"}


class BuildError(Exception):
    pass


def read(name):
    with open(os.path.join(SRC, name), encoding="utf-8") as f:
        return f.read()


def is_word(ch):
    return ch.isalnum() or ch in "_$" or ord(ch) > 127


def js_tokens(src, name):
    """Splits JavaScript into (kind, text): 'ws', 'code' (one char or one word), 'lit' (string/regex/kept comment).

    There are never two 'ws' tokens in a row: white space and dropped comments that touch become one token,
    and it is a line break if any of them had one. (A line break, then a one-line comment, then code on the
    same line must stay a line break: it may be what ends the statement before it.)"""
    out = []
    i, n = 0, len(src)
    last = ""        # last significant token, decides whether "/" is a regex

    def ws(text):
        if out and out[-1][0] == "ws":
            if text == "\n":
                out[-1] = ("ws", "\n")
        else:
            out.append(("ws", text))
    while i < n:
        c = src[i]
        if c in " \t\r\n":
            j = i
            while j < n and src[j] in " \t\r\n":
                j += 1
            ws("\n" if "\n" in src[i:j] else " ")
            i = j
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise BuildError("%s: comment without an end" % name)
            if src.startswith("/*!", i):
                out.append(("lit", src[i:j + 2]))
                ws("\n")
            else:
                ws("\n" if "\n" in src[i:j] else " ")
            i = j + 2
        elif c in "'\"":
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\n":
                    raise BuildError("%s: string runs over a line end near %r" % (name, src[i:i + 30]))
                j += 2 if src[j] == "\\" else 1
            if j >= n:
                raise BuildError("%s: string without an end near %r" % (name, src[i:i + 30]))
            out.append(("lit", src[i:j + 1]))
            last = "x"
            i = j + 1
        elif c == "`":
            raise BuildError("%s: template literals are not supported by build.py, use '+'" % name)
        elif c == "/" and (last == "" or last in RE_AFTER_WORDS or (len(last) == 1 and last in RE_AFTER_CHARS)):
            j, in_class = i + 1, False
            while j < n and (in_class or src[j] != "/"):
                if src[j] == "\n":
                    raise BuildError("%s: regex runs over a line end near %r" % (name, src[i:i + 30]))
                if src[j] == "\\":
                    j += 1
                elif src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                j += 1
            j += 1
            while j < n and src[j].isalpha():
                j += 1
            out.append(("lit", src[i:j]))
            last = "x"
            i = j
        elif is_word(c):
            j = i
            while j < n and is_word(src[j]):
                j += 1
            out.append(("code", src[i:j]))
            last = src[i:j]
            i = j
        else:
            out.append(("code", c))
            last = c
            i += 1
    return out


def minify_js(src, name):
    toks = js_tokens(src, name)
    out = []
    for k, (kind, text) in enumerate(toks):
        if kind != "ws":
            out.append(text)
            continue
        prev = out[-1] if out else ""
        nxt = toks[k + 1][1] if k + 1 < len(toks) else ""
        if not prev or not nxt or prev == "\n":
            continue
        a, b = prev[-1], nxt[0]
        prev_lit = toks[k - 1][0] == "lit"
        if text == "\n":
            # Kept unless the line end plainly cannot end a statement; never joined onto a literal or a kept comment.
            if not prev_lit and (a in JOIN_AFTER or b in JOIN_BEFORE):
                continue
            out.append("\n")
        elif is_word(a) and is_word(b):
            out.append(" ")
        elif (prev_lit and is_word(b)) or a + b in KEEP_APART or (a.isdigit() and b == "."):
            out.append(" ")
    res = "".join(out).strip()
    if re.search(r"</script|<!--", res, re.I):
        raise BuildError("%s: contains '</script' or '<!--', which would end the inline script" % name)
    return res


CSS_TOKEN = re.compile(r"""(/\*.*?\*/)|("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')""", re.S)


def minify_css(src, name):
    # Comments and strings are found in one left-to-right pass, so a quote inside a comment (or the reverse) is harmless.
    parts, pos = [["code", ""]], 0
    for m in CSS_TOKEN.finditer(src):
        parts[-1][1] += src[pos:m.start()]
        pos = m.end()
        if m.group(1) and not m.group(1).startswith("/*!"):
            parts[-1][1] += " "
        else:
            parts += [["lit", m.group(0)], ["code", ""]]
    parts[-1][1] += src[pos:]
    out = []
    for kind, text in parts:
        if kind == "code":
            if "/*" in text:
                raise BuildError("%s: comment without an end" % name)
            text = re.sub(r"\s+", " ", text)
            text = re.sub(r" ?([{};,]) ?", r"\1", text)     # never around ">" or before ":" (".app :focus-visible")
            text = text.replace(": ", ":").replace(";}", "}")
            # Browsers without the shorthand (Safari before 14.1, Chrome before 87) drop the declaration, and a
            # sheet or dialog placed with it opens off screen there. "inset(...)" and "inset 0 0 ..." are values.
            if re.search(r"(?:^|[{;])inset:", text):
                raise BuildError("%s: the 'inset' shorthand is not used here, write top/right/bottom/left" % name)
        out.append(text)
    res = "".join(out).strip()
    if re.search(r"</style", res, re.I):
        raise BuildError("%s: contains '</style'" % name)
    return res


def build():
    html = read("index.html")
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    html = "\n".join(line.strip() for line in html.splitlines() if line.strip())
    # A function as the replacement: the inlined text is not scanned for backslash escapes.
    html, n_css = re.subn(r'<link rel="stylesheet" href="([\w.-]+)">',
                          lambda m: "<style>" + minify_css(read(m.group(1)), m.group(1)) + "</style>", html)
    html, n_js = re.subn(r'<script src="([\w.-]+)"></script>',
                         lambda m: "<script>" + minify_js(read(m.group(1)), m.group(1)) + "</script>", html)
    if n_css != 1 or n_js != 2 or re.search(r'<script[^>]+src=|rel="stylesheet"', html):
        raise BuildError("index.html: expected one stylesheet link and two script tags to inline")
    return (html + "\n").encode("utf-8")


# (name, source, what the minifier must give). Every expected text was run in Node next to its source and
# printed the same; the first three are the cases that used to lose their line break (a comment between a
# line break and code on the same line), which glued two statements together.
SELF_TEST = [
    ("line break, comment, code", "var a = 1\n/* note */ var b = 2\nlog(a + b)", "var a=1\nvar b=2\nlog(a+b)"),
    ("call, comment, call", "var x = f()\n/* n */ f()\nlog(x)", "var x=f()\nf()\nlog(x)"),
    ("two comments, one with a line break", "var a = 1 /* x */ /* y\n */ var b = 2", "var a=1\nvar b=2"),
    ("comment on its own line", "var a = 1\n/* note */\nvar b = 2", "var a=1\nvar b=2"),
    ("comment before the line break", "var a = 1 /* note */\nvar b = 2", "var a=1\nvar b=2"),
    ("comment inside a line", "var a = /* one */ 1;", "var a=1;"),
    ("line comments", "var a = 1 // note\nvar b = 2 // more\nlog(a + b)", "var a=1\nvar b=2\nlog(a+b)"),
    ("with semicolons (app.js style)", "var a = 1;\n/* note */ var b = 2;\nlog(a + b);", "var a=1;var b=2;log(a+b);"),
    ("signs that must not fuse", "var c = a + +b, d = a - -b\nlog(a++ + b, a + ++b)", "var c=a+ +b,d=a- -b\nlog(a++ +b,a+ ++b)"),
    ("a++ at a line end", "a++\n+b\nlog(a)", "a++\n+b\nlog(a)"),
    ("line break inside an expression", "function f() {\n  return 1 +\n    2\n}", "function f(){return 1+\n2}"),
    ("words stay apart", "var a = typeof 1\nif (a in {n: 1}) log(a)\nelse log(0)", "var a=typeof 1\nif(a in{n:1})log(a)\nelse log(0)"),
    ("number before a dot", "log(1 .toString())", "log(1 .toString())"),
    ("strings with comment marks", "var s = 'no // comment', t = \"no /* comment */ either\"", "var s='no // comment',t=\"no /* comment */ either\""),
    ("regex and division", "log(a / b / g, /\\/\\//.test(s), s.replace(/[/ ]/g, '-'))", "log(a/b/g,/\\/\\//.test(s),s.replace(/[/ ]/g,'-'))"),
    ("regex after a bracket", "if (s) /a b/.test(s) && log(1)", "if(s)/a b/.test(s)&&log(1)"),
    ("kept comment", "/*! keep me */\nvar a = 1", "/*! keep me */\nvar a=1"),
]
SELF_TEST_REFUSED = [("template literal", "var a = `x`"), ("end of the script element", "var a = '</script>'"),
                     ("comment without an end", "var a = 1 /* open"), ("string over a line end", "var a = 'x\n'")]
# The style sheet: what is kept as written, and the one property that is refused.
SELF_TEST_CSS = [
    ("placed with the four sides", ".o { position: fixed; top: 0; right: 0; bottom: 0; left: 0; }", ".o{position:fixed;top:0;right:0;bottom:0;left:0}"),
    ("inset as a value", ".a { clip-path: inset(50%); box-shadow: inset 0 0 0 1px red; }\n.empty.inset { padding: 0; }",
     ".a{clip-path:inset(50%);box-shadow:inset 0 0 0 1px red}.empty.inset{padding:0}"),
    ("safe-area-inset-*", ".f { padding-bottom: env(safe-area-inset-bottom); }", ".f{padding-bottom:env(safe-area-inset-bottom)}"),
    ("comment and string", "/* a 'quote */ .a::after { content: \"/* no */\"; }", ".a::after{content:\"/* no */\"}"),
]
SELF_TEST_CSS_REFUSED = [("inset shorthand", ".o { position: fixed; inset: 0; }"), ("inset shorthand, first in a rule", ".o {inset:0 auto}")]


def self_test():
    bad = 0
    for name, src, want in SELF_TEST:
        got = minify_js(src, name)
        if got != want:
            bad += 1
            print("FAIL  %s\n      source   %r\n      expected %r\n      got      %r" % (name, src, want, got))
    for name, src, want in SELF_TEST_CSS:
        got = minify_css(src, name)
        if got != want:
            bad += 1
            print("FAIL  css, %s\n      source   %r\n      expected %r\n      got      %r" % (name, src, want, got))
    for fn, cases in ((minify_js, SELF_TEST_REFUSED), (minify_css, SELF_TEST_CSS_REFUSED)):
        for name, src in cases:
            try:
                got = fn(src, name)
            except BuildError:
                continue
            bad += 1
            print("FAIL  %s: %r must be refused, got %r" % (name, src, got))
    n = len(SELF_TEST) + len(SELF_TEST_REFUSED) + len(SELF_TEST_CSS) + len(SELF_TEST_CSS_REFUSED)
    print("ran %d minifier cases, failed %d" % (n, bad))
    return 1 if bad else 0


def main(argv):
    if argv == ["--self-test"]:
        return self_test()
    try:
        raw = build()
    except (BuildError, OSError) as e:
        print("build failed: %s" % e, file=sys.stderr)
        return 1
    if len(argv) == 2 and argv[0] == "--html":
        with open(argv[1], "wb") as f:
            f.write(raw)
    elif argv:
        print(__doc__, file=sys.stderr)
        return 2
    buf = io.BytesIO()
    # GzipFile rather than gzip.compress(): the header it writes is the same on every platform.
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=buf, mtime=0) as z:
        z.write(raw)
    data = buf.getvalue()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "wb") as f:
        f.write(data)
    print("%s: %d bytes raw, %d bytes gzipped (limit %d)" % (os.path.relpath(OUT), len(raw), len(data), LIMIT))
    if len(data) > LIMIT:
        print("build failed: the gzip is over the %d byte budget" % LIMIT, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
