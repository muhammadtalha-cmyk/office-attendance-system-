#!/usr/bin/env python3
"""Heuristic Go checker for machines WITHOUT a Go toolchain. It is NOT a compiler. It catches the commonest compile errors
of hand-edited Go: unbalanced braces/parens, unused imports, missing imports for std packages, duplicate top-level
declarations in package main, and calls to same-package functions with the wrong number of arguments.
Real verification is:  go vet ./... && go build ./... && go test ./...      (see README)."""
import glob
import os
import re
import sys

STD = {"bytes", "bufio", "context", "encoding/json", "errors", "flag", "fmt", "image", "image/color", "image/draw", "image/jpeg",
       "io", "log", "math", "net/http", "net/url", "os", "os/exec", "os/signal", "path/filepath", "sort", "strconv", "strings",
       "sync", "sync/atomic", "syscall", "testing", "time", "net/http/pprof", "embed"}


def strip(src):
    """Remove comments, string and rune literals so braces inside them do not count."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            while i < n and src[i] != "\n":
                i += 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
            out.append('""')
        elif c == "`":
            j = src.find("`", i + 1)
            i = n if j < 0 else j + 1
            out.append('""')
        elif c == "'":
            i += 1
            while i < n and src[i] != "'":
                i += 2 if src[i] == "\\" else 1
            i += 1
            out.append("'x'")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def check(path, all_funcs):
    raw = open(path, encoding="utf-8").read()
    code = strip(raw)
    errs = []
    for a, b in ("{}", "()", "[]"):
        if code.count(a) != code.count(b):
            errs.append(f"unbalanced {a}{b}: {code.count(a)} vs {code.count(b)}")
    m = re.search(r"import\s*\((.*?)\)", raw, re.S)
    imports = {}
    if m:
        for line in m.group(1).splitlines():
            mm = re.match(r'\s*(?:(\w+|_)\s+)?"([^"]+)"', line)
            if mm:
                imports[mm.group(1) or mm.group(2).split("/")[-1]] = mm.group(2)
    else:
        for mm in re.finditer(r'^import\s+(?:(\w+)\s+)?"([^"]+)"', raw, re.M):
            imports[mm.group(1) or mm.group(2).split("/")[-1]] = mm.group(2)
    mc = re.search(r"import\s*\(.*?\)", code, re.S)
    body = code[mc.end():] if mc else code
    for name, full in imports.items():
        if name != "_" and not re.search(rf"\b{re.escape(name)}\.", body):
            errs.append(f'unused import "{full}"')
    for pkg in {p.split("/")[-1] for p in STD}:
        if re.search(rf"(?<![\w.]){pkg}\.[A-Z]", body) and pkg not in imports:
            if not re.search(rf"\b(\w+)\s*:?=\s*[^=]*\b{pkg}\b", body):      # a local variable named like a package is fine
                errs.append(f"uses {pkg}.* but does not import it")
    return errs, code


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    files = sorted(glob.glob(os.path.join(root, "*.go")))
    funcs, decls, problems = {}, {}, 0
    codes = {}
    for f in files:
        errs, code = check(f, funcs)
        codes[f] = code
        for e in errs:
            print(f"{os.path.basename(f)}: {e}")
            problems += 1
        if f.endswith("_test.go"):
            continue
        for mm in re.finditer(r"^func\s+(?:\([^)]*\)\s*)?(\w+)\s*\(", code, re.M):
            if not re.match(r"^func\s+\(", code[mm.start():mm.start() + 8]):      # top-level functions only
                decls.setdefault(("func", mm.group(1)), []).append(os.path.basename(f))
        for mm in re.finditer(r"^type\s+(\w+)\s", code, re.M):
            decls.setdefault(("type", mm.group(1)), []).append(os.path.basename(f))
    for (kind, name), where in decls.items():
        if len(where) > 1:
            print(f"duplicate {kind} {name} in {where}")
            problems += 1
    # same-package call arity for top-level funcs defined once
    sigs = {}
    for f, code in codes.items():
        for mm in re.finditer(r"^func\s+(\w+)\s*\(([^)]*)\)", code, re.M):
            params = [p for p in mm.group(2).split(",") if p.strip()]
            sigs[mm.group(1)] = (len(params), "..." in mm.group(2))
    for f, code in codes.items():
        for name, (n, variadic) in sigs.items():
            for mm in re.finditer(rf"(?<![\w.]){name}\(", code):
                if code[max(0, mm.start() - 5):mm.start()].strip().endswith("func"):
                    continue
                depth, i, args, cur = 1, mm.end(), 0, False
                while i < len(code) and depth:
                    ch = code[i]
                    depth += ch in "([{"
                    depth -= ch in ")]}"
                    if depth == 1 and ch == ",":
                        args += 1
                    cur = cur or (not ch.isspace() and depth >= 1 and ch != ")")
                    i += 1
                got = args + 1 if cur else 0
                if not variadic and got != n and (got == 0 or n > 0):
                    print(f"{os.path.basename(f)}: call {name}(...) has {got} arg(s), declared with {n}")
                    problems += 1
    print(f"checked {len(files)} Go files: {problems} problem(s)  (heuristic - run `go vet ./... && go build` for the real check)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
