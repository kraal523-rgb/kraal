#!/usr/bin/env python3
"""
Merge Home.css + Home.classic.css into one file.

Usage:  python merge_css.py Home.css Home.classic.css Home.merged.css

What it does
  1. Parses both files (brace-aware; safe with data: URIs, strings, comments).
  2. For every rule in Home.css, removes any declaration that Home.classic.css
     redefines for the SAME selector (in the same @media context, or in no
     @media at all, since that always wins when it comes later).
  3. Removes rules / @media blocks left empty, and @keyframes that classic redefines.
  4. Writes trimmed Home.css followed by Home.classic.css (unchanged).

Because classic stays last, the cascade is identical to loading the two files
in order. CSS custom properties (--x) are never removed, since :root and .home
variables don't override each other (different scopes).
"""
import re
import sys

SHORTHANDS = ["background", "border", "margin", "padding", "font", "transition",
              "animation", "outline", "border-radius", "overflow", "flex", "gap"]


def ws(s):
    return re.sub(r"\s+", " ", s).strip()


def split_top(text, sep):
    """Split on `sep` outside (), [], strings, comments."""
    out, buf, depth, q, i = [], [], 0, None, 0
    while i < len(text):
        c = text[i]
        if q:
            buf.append(c)
            if c == "\\" and i + 1 < len(text):
                buf.append(text[i + 1]); i += 1
            elif c == q:
                q = None
        elif c in "\"'":
            q = c; buf.append(c)
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = len(text) if j == -1 else j + 2
            buf.append(text[i:j]); i = j - 1
        elif c in "([":
            depth += 1; buf.append(c)
        elif c in ")]":
            depth -= 1; buf.append(c)
        elif c == sep and depth == 0:
            out.append("".join(buf)); buf = []
        else:
            buf.append(c)
        i += 1
    out.append("".join(buf))
    return out


def parse(text):
    """Return list of nodes. Node = dict(kind, ...)."""
    nodes, i, n = [], 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1; continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2); j = n if j == -1 else j + 2
            nodes.append({"kind": "comment", "text": text[i:j]}); i = j; continue
        # read prelude up to '{' or ';' (outside strings/parens)
        j, q, depth = i, None, 0
        while j < n:
            c = text[j]
            if q:
                if c == "\\": j += 1
                elif c == q: q = None
            elif c in "\"'": q = c
            elif c == "(": depth += 1
            elif c == ")": depth -= 1
            elif depth == 0 and c in "{;": break
            j += 1
        prelude = text[i:j].strip()
        if j >= n or text[j] == ";":
            nodes.append({"kind": "stmt", "text": prelude + ";"}); i = j + 1; continue
        # block: find matching }
        k, d, q = j + 1, 1, None
        while k < n and d:
            c = text[k]
            if q:
                if c == "\\": k += 1
                elif c == q: q = None
            elif c in "\"'": q = c
            elif text.startswith("/*", k):
                k = text.find("*/", k + 2); k = n if k == -1 else k + 1
            elif c == "{": d += 1
            elif c == "}": d -= 1
            k += 1
        body = text[j + 1:k - 1]
        low = prelude.lower()
        if low.startswith(("@media", "@supports")):
            nodes.append({"kind": "group", "prelude": prelude, "children": parse(body)})
        elif prelude.startswith("@"):
            nodes.append({"kind": "raw", "prelude": prelude, "body": body})
        else:
            nodes.append({"kind": "rule", "selector": prelude, "body": body})
        i = k
    return nodes


def decls(body):
    """-> list of (prop, value, raw_text)"""
    res = []
    for part in split_top(body, ";"):
        p = part.strip()
        if not p or p.startswith("/*") and p.endswith("*/") and ":" not in p[2:-2]:
            continue
        m = re.match(r"^(?:/\*.*?\*/\s*)*([-\w]+)\s*:(.*)$", p, re.S)
        if m:
            res.append((m.group(1).lower(), m.group(2).strip(), p))
        else:
            res.append((None, None, p))
    return res


def selectors(sel):
    return [ws(s) for s in split_top(sel, ",") if s.strip()]


def index_classic(nodes, ctx=()):
    idx = {}  # (ctx, selector) -> {prop: important?}
    for nd in nodes:
        if nd["kind"] == "group":
            for k, v in index_classic(nd["children"], ctx + (ws(nd["prelude"]),)).items():
                idx.setdefault(k, {}).update(v)
        elif nd["kind"] == "rule":
            for s in selectors(nd["selector"]):
                for prop, val, _ in decls(nd["body"]):
                    if prop and not prop.startswith("--"):
                        idx.setdefault((ctx, s), {})[prop] = "!important" in val.lower()
    return idx


def keyframe_names(nodes):
    names = set()
    for nd in nodes:
        if nd["kind"] == "raw" and nd["prelude"].lower().startswith("@keyframes"):
            names.add(ws(nd["prelude"]).split(" ", 1)[1])
    return names


def overridden(idx, ctx, sels, prop, important):
    for s in sels:
        hit = False
        for c in {ctx, ()}:
            props = idx.get((c, s), {})
            for p, imp in props.items():
                if imp is False and important:
                    continue
                if p == prop or (prop.startswith(p + "-") and p in SHORTHANDS):
                    hit = True
        if not hit:
            return False
    return True


def trim(nodes, idx, kf, ctx=(), stats=None):
    out = []
    for nd in nodes:
        k = nd["kind"]
        if k == "group":
            kids = trim(nd["children"], idx, kf, ctx + (ws(nd["prelude"]),), stats)
            if any(x["kind"] != "comment" for x in kids):
                out.append({**nd, "children": kids})
        elif k == "rule":
            sels = selectors(nd["selector"])
            keep = []
            for prop, val, raw in decls(nd["body"]):
                if prop and not prop.startswith("--") and overridden(
                        idx, ctx, sels, prop, "!important" in val.lower()):
                    stats["props"] += 1
                    continue
                keep.append(raw)
            if keep:
                out.append({**nd, "decls": keep})
            else:
                stats["rules"] += 1
        elif k == "raw" and nd["prelude"].lower().startswith("@keyframes") \
                and ws(nd["prelude"]).split(" ", 1)[1] in kf:
            stats["rules"] += 1
        else:
            out.append(nd)
    return out


def dump(nodes, ind=""):
    s = []
    for nd in nodes:
        k = nd["kind"]
        if k == "comment":
            s.append(ind + nd["text"])
        elif k == "stmt":
            s.append(ind + nd["text"])
        elif k == "group":
            s.append(f"{ind}{ws(nd['prelude'])} {{\n{dump(nd['children'], ind + '  ')}\n{ind}}}")
        elif k == "raw":
            s.append(f"{ind}{ws(nd['prelude'])} {{{nd['body']}}}")
        else:
            items = nd["decls"] if "decls" in nd else [d[2] for d in decls(nd["body"])]
            lines = "\n".join(ind + "  " + l.strip() + ";" for l in items)
            s.append(f"{ind}{ws(nd['selector'])} {{\n{lines}\n{ind}}}")
    return "\n\n".join(s) if not ind else "\n".join(s)


def drop_orphan_comments(nodes):
    """Remove comments that no longer have a rule after them (section banners left empty)."""
    out = []
    for i, nd in enumerate(nodes):
        if nd["kind"] == "comment":
            nxt = next((x for x in nodes[i + 1:]), None)
            if nxt is None or nxt["kind"] == "comment":
                continue
        out.append(nd)
    return out


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    home_p, classic_p, out_p = sys.argv[1:]
    home = open(home_p, encoding="utf-8").read()
    classic = open(classic_p, encoding="utf-8").read()

    cn = parse(classic)
    idx, kf = index_classic(cn), keyframe_names(cn)
    stats = {"props": 0, "rules": 0}
    trimmed = drop_orphan_comments(trim(parse(home), idx, kf, stats=stats))

    result = (dump(trimmed) + "\n\n/* " + "=" * 60 + "\n   CLASSIC THEME (formerly Home.classic.css)\n   "
              + "=" * 60 + " */\n\n" + classic.strip() + "\n")
    open(out_p, "w", encoding="utf-8").write(result)
    print(f"Removed {stats['props']} overridden declarations and "
          f"{stats['rules']} fully-overridden rules/keyframes from {home_p}.")
    print(f"Wrote {out_p} ({len(result.splitlines())} lines; originals were "
          f"{len(home.splitlines())} + {len(classic.splitlines())}).")


if __name__ == "__main__":
    main()