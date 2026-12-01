#!/usr/bin/env python3
"""Static pre-scan of a Vue 3 source tree.

Collects structural metrics and heuristic findings (performance + duplication)
so the model can spend its attention verifying and prioritizing rather than
grepping. Standard library only. Output is JSON (default) or Markdown.

Usage:
    python scan_vue.py <src_dir> [--format json|md] [--large 400]

Every finding is a *candidate*: regex heuristics produce false positives, so
the skill instructs the model to confirm each one in the source before
reporting it.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict

SKIP_DIRS = {"node_modules", "dist", ".git", "coverage"}


# ---------------------------------------------------------------- SFC parsing

def split_sfc(text):
    """Return {'template': (body, start_line), 'script': ..., 'style': [...]}.

    The template block is matched greedily to the LAST </template> because
    nested <template v-if> tags are common; a lazy match would cut it short.
    """
    blocks = {"template": None, "script": None, "style": []}
    m = re.search(r"<template[^>]*>(.*)</template>", text, re.S)
    if m:
        blocks["template"] = (m.group(1), text[: m.start(1)].count("\n") + 1)
    for m in re.finditer(r"<script([^>]*)>(.*?)</script>", text, re.S):
        blocks["script"] = (m.group(2), text[: m.start(2)].count("\n") + 1, m.group(1))
    for m in re.finditer(r"<style([^>]*)>(.*?)</style>", text, re.S):
        blocks["style"].append((m.group(2), text[: m.start(2)].count("\n") + 1, m.group(1)))
    return blocks


def line_of(body, start_line, idx):
    return start_line + body[:idx].count("\n")


def norm(code):
    """Normalize code for duplicate detection: strip comments and whitespace."""
    code = re.sub(r"//[^\n]*", "", code)
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    return re.sub(r"\s+", " ", code).strip()


def h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:10]


# ------------------------------------------------------------ template checks

TAG_RE = re.compile(r"<([a-zA-Z][\w-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.S)
HEAVY_ARRAY_OPS = re.compile(r"\.(filter|map|sort|reduce|slice|find|includes)\(")


def template_checks(rel, body, start, findings):
    for m in TAG_RE.finditer(body):
        tag, attrs = m.group(1), m.group(2)
        ln = line_of(body, start, m.start())
        vfor = re.search(r'v-for="([^"]+)"', attrs)
        if vfor:
            expr = vfor.group(1)
            key = re.search(r':key="([^"]+)"', attrs)
            if not key:
                findings.append(dict(file=rel, line=ln, rule="vfor-missing-key", category="performance",
                                     detail=f"<{tag} v-for=\"{expr}\"> has no :key"))
            else:
                # Key is the loop index -> DOM reuse bugs + full re-render on reorder.
                im = re.match(r"\s*\(\s*\w+\s*,\s*(\w+)\s*\)\s+(in|of)\s", expr)
                if im and key.group(1).strip() == im.group(1):
                    findings.append(dict(file=rel, line=ln, rule="vfor-index-key", category="performance",
                                         detail=f"v-for=\"{expr}\" keyed by index '{im.group(1)}'"))
            # Source is a function call / chained array op -> recomputed every render.
            src = re.split(r"\s+(?:in|of)\s+", expr, maxsplit=1)[-1]
            if "(" in src:
                findings.append(dict(file=rel, line=ln, rule="vfor-computed-source", category="performance",
                                     detail=f"v-for source '{src.strip()}' is a call evaluated on every render; consider a computed"))
            if re.search(r"\sv-if=", attrs):
                findings.append(dict(file=rel, line=ln, rule="vfor-with-vif", category="performance",
                                     detail="v-if on the same element as v-for; filter in a computed instead"))
    # Array ops inside interpolations/bindings (not event handlers).
    for m in re.finditer(r"\{\{(.*?)\}\}|(?<![@\w-]):[\w.-]+=\"([^\"]*)\"", body, re.S):
        expr = m.group(1) or m.group(2) or ""
        if HEAVY_ARRAY_OPS.search(expr):
            findings.append(dict(file=rel, line=line_of(body, start, m.start()), rule="template-array-op",
                                 category="performance",
                                 detail=f"array operation in template expression: {norm(expr)[:90]}"))
    # Long inline expressions hurt readability and are hard to reuse.
    for m in re.finditer(r"\{\{(.*?)\}\}", body, re.S):
        if len(norm(m.group(1))) > 100:
            findings.append(dict(file=rel, line=line_of(body, start, m.start()), rule="long-template-expression",
                                 category="reuse", detail=f"{len(norm(m.group(1)))}-char expression; move to computed/helper"))


# -------------------------------------------------------------- script checks

FUNC_DEF_RE = re.compile(
    r"(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>\s*\{|function\s+(\w+)\s*\(([^)]*)\)\s*\{")


def extract_body(code, brace_idx):
    """Return text from the opening brace at brace_idx to its matching close."""
    depth = 0
    for i in range(brace_idx, len(code)):
        c = code[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return code[brace_idx: i + 1]
    return code[brace_idx:]


def script_checks(rel, body, start, attrs, info, findings, functions):
    info["api_style"] = "script-setup" if "setup" in attrs else (
        "setup()" if re.search(r"\bsetup\s*\(", body) else "options")
    for name in ("ref", "reactive", "computed", "watch", "watchEffect", "shallowRef", "onMounted"):
        info[name] = len(re.findall(rf"\b{name}\s*\(", body))
    if info["api_style"] == "setup()":
        rm = re.search(r"return\s*\{([^}]*)\}\s*\}\s*\}\s*$", body.strip(), re.S)
        if rm:
            info["setup_return_count"] = len([x for x in rm.group(1).split(",") if x.strip()])

    for m in re.finditer(r"\bwatch\s*\(", body):
        # A fixed look-ahead window is enough for options/callback heuristics
        # and avoids mis-parsing parens inside the watched getter.
        seg = body[m.start(): m.start() + 600]
        ln = line_of(body, start, m.start())
        if re.search(r"deep\s*:\s*true", seg[:400]):
            findings.append(dict(file=rel, line=ln, rule="deep-watch", category="performance",
                                 detail="deep watcher traverses the whole object on every change"))
        # watch whose callback only assigns a ref is usually a computed in disguise.
        cb = re.search(r"=>\s*\{\s*(\w+)\.value\s*=\s*[^;\n]+;?\s*\}", seg[:300])
        if cb:
            findings.append(dict(file=rel, line=ln, rule="watch-could-be-computed", category="performance",
                                 detail=f"watch only assigns {cb.group(1)}.value; a computed is cheaper and simpler"))

    for m in re.finditer(r"\b(setInterval|addEventListener)\s*\(", body):
        cleanup = "clearInterval" if m.group(1) == "setInterval" else "removeEventListener"
        if cleanup not in body:
            findings.append(dict(file=rel, line=line_of(body, start, m.start()), rule="missing-cleanup",
                                 category="performance", detail=f"{m.group(1)} without {cleanup} (leak on unmount)"))

    for m in FUNC_DEF_RE.finditer(body):
        name = m.group(1) or m.group(3)
        fbody = extract_body(body, m.end() - 1)
        n = norm(fbody)
        if len(n) < 25:
            continue  # trivial one-liners are not worth extracting
        functions[name].append(dict(file=rel, line=line_of(body, start, m.start()), hash=h(n),
                                    lines=fbody.count("\n") + 1))


# --------------------------------------------------------------- style checks

CSS_RULE_RE = re.compile(r"([^{}@]+)\{([^{}]*)\}")


def style_checks(rel, styles, css_rules, info):
    info["style_lines"] = sum(s[0].count("\n") for s in styles)
    info["style_scoped"] = all("scoped" in s[2] for s in styles) if styles else None
    for body, start, _ in styles:
        for m in CSS_RULE_RE.finditer(body):
            decl = norm(m.group(2))
            if decl.count(";") < 3:
                continue  # tiny rules duplicate naturally; only report substantial ones
            css_rules[h(decl)].append(dict(file=rel, line=line_of(body, start, m.start()),
                                           selector=norm(m.group(1))[:60], decls=decl.count(";")))


# --------------------------------------------------------- template duplication

def template_windows(rel, body, start, windows, size=8):
    """Hash sliding windows of normalized template lines to find copy-paste markup."""
    lines = [(i, norm(l)) for i, l in enumerate(body.split("\n"))]
    lines = [(i, l) for i, l in lines if l and not l.startswith("<!--")]
    for k in range(len(lines) - size + 1):
        chunk = " ".join(l for _, l in lines[k: k + size])
        # Ignore windows that are almost all closing tags.
        if len(re.sub(r"</[\w-]+>", "", chunk)) < 120:
            continue
        # Replace i18n keys/literals so near-identical markup still collides.
        key = re.sub(r"'[^']*'|\"[^\"]*\"", "S", chunk)
        windows[h(key)].append((rel, start + lines[k][0]))


# ----------------------------------------------------------------------- main

def scan(src):
    files, findings = [], []
    functions = defaultdict(list)
    css_rules = defaultdict(list)
    windows = defaultdict(list)
    imports_eager_views = []

    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(names):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, src)
            if not name.endswith((".vue", ".js", ".ts")):
                continue
            text = open(path, encoding="utf-8", errors="replace").read()
            info = dict(file=rel, lines=text.count("\n") + 1)
            if name.endswith(".vue"):
                b = split_sfc(text)
                if b["template"]:
                    info["template_lines"] = b["template"][0].count("\n")
                    template_checks(rel, b["template"][0], b["template"][1], findings)
                    template_windows(rel, b["template"][0], b["template"][1], windows)
                    info["child_components"] = len(set(re.findall(r"<([A-Z]\w+)", b["template"][0])))
                if b["script"]:
                    info["script_lines"] = b["script"][0].count("\n")
                    script_checks(rel, b["script"][0], b["script"][1], b["script"][2], info, findings, functions)
                style_checks(rel, b["style"], css_rules, info)
                files.append(info)
            else:
                # Router: eagerly imported route components bloat the initial bundle.
                if "createRouter" in text:
                    for m in re.finditer(r"^import\s+(\w+)\s+from\s+['\"](.+?\.vue)['\"]", text, re.M):
                        if re.search(rf"component:\s*{m.group(1)}\b", text):
                            imports_eager_views.append(m.group(2))
                    if imports_eager_views:
                        findings.append(dict(file=rel, line=1, rule="eager-route-imports", category="performance",
                                             detail=f"{len(imports_eager_views)} route views imported eagerly; use () => import()"))
                for m in FUNC_DEF_RE.finditer(text):
                    fname = m.group(1) or m.group(3)
                    fbody = extract_body(text, m.end() - 1)
                    if len(norm(fbody)) >= 25:
                        functions[fname].append(dict(file=rel, line=text[: m.start()].count("\n") + 1,
                                                     hash=h(norm(fbody)), lines=fbody.count("\n") + 1, shared=True))

    # Same function name defined in 2+ files = extraction candidate. Identical
    # hash means copy-paste; differing hash means divergent re-implementations,
    # which is often worse (subtle inconsistencies).
    dup_functions = []
    for name, defs in functions.items():
        fset = {d["file"] for d in defs}
        if len(fset) > 1:
            dup_functions.append(dict(name=name, identical=len({d["hash"] for d in defs}) == 1,
                                      exists_in_shared=[d["file"] for d in defs if d.get("shared")],
                                      locations=[f"{d['file']}:{d['line']}" for d in defs]))
    dup_functions.sort(key=lambda d: -len(d["locations"]))

    dup_css = []
    for k, rules in css_rules.items():
        fset = {r["file"] for r in rules}
        if len(fset) > 1:
            dup_css.append(dict(selectors=sorted({r["selector"] for r in rules}), decls=rules[0]["decls"],
                                locations=[f"{r['file']}:{r['line']}" for r in rules]))
    dup_css.sort(key=lambda d: -len(d["locations"]) * d["decls"])

    # A long copied block produces many overlapping sliding windows. Merge a
    # group into an earlier one when it covers the same files and every
    # location sits within 10 lines of the earlier group's location, extending
    # that group's span instead of emitting a near-duplicate entry.
    groups = sorted((sorted(locs, key=lambda x: (x[0], x[1])) for locs in windows.values() if len(locs) > 1),
                    key=lambda g: (g[0][0], g[0][1]))
    merged = []
    for locs in groups:
        files_ = [f for f, _ in locs]
        for g in merged:
            if g["files"] == files_ and all(abs(l - e) <= 10 for (_, l), e in zip(locs, g["ends"])):
                g["ends"] = [max(e, l) for (_, l), e in zip(locs, g["ends"])]
                break
        else:
            merged.append(dict(files=files_, starts=[l for _, l in locs], ends=[l for _, l in locs]))
    dup_markup = [dict(span=max(e - s for s, e in zip(g["starts"], g["ends"])) + 8,
                       locations=[f"{f}:{s}-{e + 7}" for f, s, e in zip(g["files"], g["starts"], g["ends"])])
                  for g in merged]
    dup_markup.sort(key=lambda d: -d["span"] * len(d["locations"]))

    return dict(
        src=os.path.abspath(src),
        files=sorted(files, key=lambda f: -f["lines"]),
        findings=findings,
        duplicate_functions=dup_functions,
        duplicate_css_rules=dup_css[:40],
        duplicate_markup_blocks=dup_markup[:40],
    )


def to_markdown(r, large):
    out = [f"# Vue scan: {r['src']}", "", "## Components (largest first)", "",
           "| file | lines | tmpl | script | style | api | ref | computed | watch | children |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for f in r["files"]:
        flag = " **LARGE**" if f["lines"] >= large else ""
        out.append(f"| {f['file']}{flag} | {f['lines']} | {f.get('template_lines', '-')} | {f.get('script_lines', '-')} | "
                   f"{f.get('style_lines', '-')} | {f.get('api_style', '-')} | {f.get('ref', 0)} | {f.get('computed', 0)} | "
                   f"{f.get('watch', 0)} | {f.get('child_components', 0)} |")
    out += ["", "## Heuristic findings (verify each)", ""]
    for x in sorted(r["findings"], key=lambda x: (x["rule"], x["file"], x["line"])):
        out.append(f"- [{x['category']}/{x['rule']}] {x['file']}:{x['line']} - {x['detail']}")
    out += ["", "## Functions defined in multiple files", ""]
    for d in r["duplicate_functions"]:
        tag = "identical" if d["identical"] else "divergent"
        shared = f" (already in {', '.join(d['exists_in_shared'])})" if d["exists_in_shared"] else ""
        out.append(f"- `{d['name']}` [{tag}]{shared}: {', '.join(d['locations'])}")
    out += ["", "## CSS rule bodies repeated across files", ""]
    for d in r["duplicate_css_rules"]:
        out.append(f"- {d['decls']} decls, selectors {d['selectors']}: {', '.join(d['locations'])}")
    out += ["", "## Repeated markup blocks (8+ similar lines)", ""]
    for d in r["duplicate_markup_blocks"]:
        out.append(f"- {', '.join(d['locations'])}")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--format", choices=["json", "md"], default="md")
    ap.add_argument("--large", type=int, default=400, help="line count that flags a component as large")
    a = ap.parse_args()
    if not os.path.isdir(a.src):
        sys.exit(f"not a directory: {a.src}")
    res = scan(a.src)
    print(json.dumps(res, indent=2) if a.format == "json" else to_markdown(res, a.large))
