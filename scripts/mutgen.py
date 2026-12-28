#!/usr/bin/env python3
import argparse
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

DECL_RE = re.compile(
    r"^(\s*)(let|const)\s+(mut\s+)?([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)\s*"
    r"=\s*(.+?)\s*$")
UDECL_RE = re.compile(
    r"^(\s*)(let|const)\s+(mut\s+)?([A-Za-z_]\w*)\s*=\s*(.+?)\s*$")
LET_IM_RE = re.compile(r"^(\s*)let\s+([A-Za-z_]\w*)\s*=")
DEF_RE = re.compile(r"^def\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(?:->\s*[^:]+)?:\s*$")
CLOSURE_RE = re.compile(
    r"^(\s*)let\s+([A-Za-z_]\w*)\s*=\s*fn\b.*capture\s+&mut\s+([A-Za-z_]\w*)")

INT_RE = re.compile(r"^[+-]?\d+$")
F64_RE = re.compile(r"^[+-]?\d+\.\d+$")
STR_RE = re.compile(r'^"[^"]*"$')
KEY_RE = re.compile(r"^[+-]?\d+\s*:|^\"[^\"]*\"\s*:")

INT_LITS = ["9", "4", "7"]
F64_LITS = ["7.75", "0.25"]
STR_LITS = ['"zmut"', '"q"']
BOOL_LITS = ["true", "false"]

NF_CODES = {
    "cross_type": "error[E0308]",
    "reassign_immutable": "error[E0384]",
    "call_arity": "error[E0061]",
    "unknown_ident": "error[E0425]",
    "nonbool_if": "error[E0308]",
    "frozen_use": "error[E0501]",
    "binop_mismatch": "error[E0369]",
    "dict_remove_immutable": "cannot call mutating method",
}

ARG_BY_TYPE = {"int": "1", "str": '"s"', "f64": "1.5", "bool": "true"}

SCALAR_RE = re.compile(r"^(int|str|f64|bool|i8|i16|i32|i64|u8|u16|u32|u64|f32)$")
CONCURRENCY_RE = re.compile(r"\bspawn\(|chan_|Mutex|atomic|Atomic|thread")


def literal_of(t):
    if re.match(r"^(i|u)\d+$|^int$", t):
        return ("int", lambda rng: rng.choice(INT_LITS))
    if t == "f64" or t == "f32":
        return ("f64", lambda rng: rng.choice(F64_LITS))
    if t == "str":
        return ("str", lambda rng: rng.choice(STR_LITS))
    if t == "bool":
        return ("bool", lambda rng: rng.choice(BOOL_LITS))
    return None


def parse_literal(t, rhs):
    kind = literal_of(t)
    if kind is None:
        return None
    k, _ = kind
    if k == "int" and INT_RE.match(rhs):
        return "int"
    if k == "f64" and F64_RE.match(rhs):
        return "f64"
    if k == "str" and STR_RE.match(rhs):
        return "str"
    if k == "bool" and rhs in ("true", "false"):
        return "bool"
    return None


def infer_literal(rhs):
    if INT_RE.match(rhs):
        return "int"
    if F64_RE.match(rhs):
        return "f64"
    if STR_RE.match(rhs):
        return "str"
    if rhs in ("true", "false"):
        return "bool"
    return None


def dict_key(rhs):
    body = rhs[1:]
    m = KEY_RE.match(body)
    if not m:
        return None
    colon = body.index(":")
    key = body[:colon].strip()
    if literal_kind(key) is None:
        return None
    return key


def literal_kind(text):
    if INT_RE.match(text):
        return "int"
    if STR_RE.match(text):
        return "str"
    return None


class Sample:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        with open(path) as fh:
            self.lines = fh.read().split("\n")
        self.concurrent = any(CONCURRENCY_RE.search(l) for l in self.lines)
        self.decl_sites = []
        self.let_sites = []
        self.def_sites = []
        self.closure_sites = []
        self.dict_sites = []
        for i, line in enumerate(self.lines):
            m = DECL_RE.match(line)
            if m:
                indent, mut = m.group(1), bool(m.group(3))
                name, t, rhs = m.group(4), m.group(5), m.group(6)
                if SCALAR_RE.match(t):
                    lt = parse_literal(t, rhs)
                    if lt is not None:
                        self.decl_sites.append(
                            (i, indent, name, t, rhs, lt, True,
                             m.group(2) == "const"))
                elif t.startswith("dict[") and not mut and rhs.startswith("{"):
                    kt = t[5:t.index(",")].strip()
                    key = dict_key(rhs)
                    if key is not None and literal_kind(key) == kt:
                        self.dict_sites.append((i, indent, name, key))
                continue
            m = UDECL_RE.match(line)
            if m:
                indent = m.group(1)
                mut = bool(m.group(3))
                konst = m.group(2) == "const"
                name, rhs = m.group(4), m.group(5)
                lt = infer_literal(rhs)
                if lt is not None:
                    self.decl_sites.append(
                        (i, indent, name, lt, rhs, lt, False, konst))
                elif not mut and rhs.startswith("{"):
                    key = dict_key(rhs)
                    if key is not None:
                        self.dict_sites.append((i, indent, name, key))
            m = LET_IM_RE.match(line)
            if m:
                indent = m.group(1)
                opens_block = False
                for j in range(i + 1, len(self.lines)):
                    l = self.lines[j]
                    if not l.strip():
                        continue
                    opens_block = len(l) - len(l.lstrip()) > len(indent)
                    break
                if not opens_block:
                    self.let_sites.append((i, indent, m.group(2)))
            m = DEF_RE.match(line)
            if m:
                params = []
                ok = True
                raw = [p.strip() for p in m.group(2).split(",") if p.strip()]
                for p in raw:
                    pm = re.match(r"^([A-Za-z_]\w*)\s*:\s*(\w+)$", p)
                    if not pm or pm.group(2) not in ARG_BY_TYPE:
                        ok = False
                        break
                    params.append(pm.group(2))
                if ok and params:
                    self.def_sites.append((i, m.group(1), params))
            m = CLOSURE_RE.match(line)
            if m:
                site = self.closure_site(i, m)
                if site:
                    self.closure_sites.append(site)

    def block_end(self, header, indent):
        i = header + 1
        while i < len(self.lines):
            l = self.lines[i]
            if l.strip():
                lead = len(l) - len(l.lstrip())
                if lead <= len(indent):
                    return i
            i += 1
        return len(self.lines)

    def closure_site(self, i, m):
        indent, name, root = m.group(1), m.group(2), m.group(3)
        end = self.block_end(i, indent)
        if end >= len(self.lines):
            return None
        root_line = None
        for j in range(i):
            rm = re.match(r"^\s*let\s+mut\s+" + root + r"\s*=\s*(\S+)\s*$",
                          self.lines[j])
            if rm:
                root_line = rm.group(1)
        if root_line is None or not re.match(r"^[+-]?\d+$", root_line):
            return None
        used_later = False
        scope = self.scope_end(i, indent)
        for j in range(end + 1, scope):
            if re.search(r"\b" + name + r"\b", self.lines[j]):
                used_later = True
        if not used_later:
            return None
        return (i, end, indent, name, root)

    def scope_end(self, header, indent):
        i = header + 1
        while i < len(self.lines):
            l = self.lines[i]
            if l.strip():
                lead = len(l) - len(l.lstrip())
                if lead <= len(indent):
                    return i
            i += 1
        return len(self.lines)


def mutate_decl(sample, site, rng, cross):
    i, indent, name, t, rhs, lt, annotated, konst = site
    new = list(sample.lines)
    if cross:
        if not annotated:
            return None
        others = [k for k in ("int", "f64", "str", "bool") if k != lt]
        bad = rng.choice(others)
        if (lt, bad) in (("int", "bool"), ("f64", "int"), ("f64", "bool")):
            return None
        if bad == "int":
            repl = rng.choice(INT_LITS)
        elif bad == "f64":
            repl = rng.choice(F64_LITS)
        elif bad == "str":
            repl = rng.choice(STR_LITS)
        else:
            repl = rng.choice(BOOL_LITS)
    else:
        if konst:
            return None
        kind = literal_of(t)
        if kind is None:
            return None
        repl = kind[1](rng)
    new[i] = new[i][:-len(rhs)] + repl
    return new


def op_cross_type(sample, site, rng):
    return mutate_decl(sample, site, rng, cross=True)


def op_same_type(sample, site, rng):
    return mutate_decl(sample, site, rng, cross=False)


def op_reassign_immutable(sample, site, rng):
    i, indent, name = site
    new = list(sample.lines)
    new.insert(i + 1, indent + name + " = " + name)
    return new


def op_call_arity(sample, site, rng):
    i, name, params = site
    n = len(params)
    args = [ARG_BY_TYPE[t] for t in params[:n - 1]]
    new = list(sample.lines)
    call = name + "(" + ", ".join(args) + ")"
    insert_at = len(new)
    while insert_at > 0 and not new[insert_at - 1].strip():
        insert_at -= 1
    new.insert(insert_at, call)
    return new


def op_unknown_ident(sample, site, rng):
    new = list(sample.lines)
    new.append("print(mnd_mut_" + str(rng.randrange(1000)) + ")")
    return new


def op_nonbool_if(sample, site, rng):
    new = list(sample.lines)
    new.append("if 1:")
    new.append("    print(0)")
    return new


def op_frozen_use(sample, site, rng):
    i, end, indent, name, root = site
    new = list(sample.lines)
    new.insert(end, indent + root + " = " + root + " + 1")
    return new


def op_binop_mismatch(sample, site, rng):
    new = list(sample.lines)
    new.append(rng.choice(['print(1 + "s")', 'print("s" + 1)']))
    return new


def op_dict_remove_immutable(sample, site, rng):
    i, indent, name, key = site
    new = list(sample.lines)
    new.insert(i + 1, indent + name + ".remove(" + key + ")")
    return new


OPS = [
    ("cross_type", 3, "decl", op_cross_type),
    ("same_type", 4, "decl", op_same_type),
    ("reassign_immutable", 3, "let", op_reassign_immutable),
    ("call_arity", 2, "def", op_call_arity),
    ("unknown_ident", 2, "any", op_unknown_ident),
    ("nonbool_if", 2, "any", op_nonbool_if),
    ("frozen_use", 2, "closure", op_frozen_use),
    ("binop_mismatch", 2, "any", op_binop_mismatch),
    ("dict_remove_immutable", 2, "dict", op_dict_remove_immutable),
]


def op_pool(opname, sitetype, samples):
    if opname == "cross_type":
        return [s for s in samples
                if any(st[6] for st in s.decl_sites)]
    if opname == "same_type":
        return [s for s in samples
                if not s.concurrent
                and any(not st[7] for st in s.decl_sites)]
    if sitetype == "decl":
        return [s for s in samples if s.decl_sites]
    if sitetype == "let":
        return [s for s in samples if s.let_sites]
    if sitetype == "def":
        return [s for s in samples if s.def_sites]
    if sitetype == "closure":
        return [s for s in samples if s.closure_sites]
    if sitetype == "dict":
        return [s for s in samples if s.dict_sites]
    return list(samples)


def make_mutant(rng, pools):
    pool = [op for op in OPS for _ in range(op[1]) if pools[op[0]]]
    for _ in range(120):
        opname, _, sitetype, fn = rng.choice(pool)
        candidates = pools[opname]
        sample = rng.choice(candidates)
        if sitetype == "decl":
            sites = sample.decl_sites
        elif sitetype == "let":
            sites = sample.let_sites
        elif sitetype == "def":
            sites = sample.def_sites
        elif sitetype == "closure":
            sites = sample.closure_sites
        elif sitetype == "dict":
            sites = sample.dict_sites
        else:
            sites = [(0, "", "")]
        if not sites:
            continue
        site = rng.choice(sites)
        lines = fn(sample, site, rng)
        if lines is None:
            continue
        return sample, opname, "\n".join(lines)
    return None


def run_cmd(cmd, timeout):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def oracle_nf(binpath, path, code):
    r = run_cmd([binpath, "check", path], 120)
    if r is None:
        return False, "check timeout"
    combined = r.stdout + r.stderr
    if r.returncode == 0:
        return False, "invalid mutant was accepted"
    if code not in combined:
        head = [l for l in combined.splitlines() if l.startswith("error[")]
        return False, "predicted %s, got %s" % (code, head[0] if head else
                                                combined.splitlines()[:1])
    return True, None


def oracle_wf(binpath, path):
    r = run_cmd([binpath, "check", path], 120)
    if r is None:
        return False, "check timeout"
    if r.returncode != 0:
        return False, "valid mutant was rejected: " + \
            (r.stderr or r.stdout).splitlines()[0][:120]
    r1 = run_cmd([binpath, "run", path], 60)
    if r1 is None:
        return False, "interp timeout"
    tmpbin = path + ".bin"
    r2 = run_cmd([binpath, "build", path, "-o", tmpbin], 300)
    if r2 is None or r2.returncode != 0:
        return False, "native build failed: " + \
            (r2.stderr if r2 else "")[:120]
    r3 = run_cmd([tmpbin], 60)
    if r3 is None:
        return False, "native timeout"
    if r1.returncode != r3.returncode:
        return False, "exit code differs: %d vs %d" % (r1.returncode,
                                                       r3.returncode)
    if r1.stdout != r3.stdout:
        return False, "stdout differs between engines"
    if r1.returncode != 0:
        e1 = (r1.stderr or "").splitlines()[:1]
        e3 = (r3.stderr or "").splitlines()[:1]
        if e1 != e3:
            return False, "panic message differs between engines"
    return True, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=15)
    ap.add_argument("--bin", default=None)
    ap.add_argument("--samples", default=None)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    binpath = args.bin or os.path.join(root, "bin", "mandela")
    samples_dir = args.samples or os.path.join(root, "tests", "pos")
    outdir = args.dir or tempfile.mkdtemp(prefix="mutgen_")
    os.makedirs(outdir, exist_ok=True)

    samples = []
    for fname in sorted(os.listdir(samples_dir)):
        if fname.endswith(".mnd"):
            samples.append(Sample(os.path.join(samples_dir, fname)))
    if not samples:
        sys.stderr.write("mutgen: no samples found in %s\n" % samples_dir)
        sys.exit(2)

    pools = {}
    for opname, _, sitetype, _ in OPS:
        pools[opname] = op_pool(opname, sitetype, samples)

    ok = 0
    fails = []
    for i in range(args.count):
        rng = random.Random(args.seed * 1000003 + i)
        made = make_mutant(rng, pools)
        if made is None:
            fails.append((i, "no mutant produced"))
            continue
        sample, opname, text = made
        path = os.path.join(outdir, "mut_%03d.mnd" % i)
        with open(path, "w") as fh:
            fh.write(text)
        if opname in NF_CODES:
            good, msg = oracle_nf(binpath, path, NF_CODES[opname])
        else:
            good, msg = oracle_wf(binpath, path)
        if good:
            ok += 1
            if not args.quiet:
                print("ok   mut_%03d %s %s" % (i, opname, sample.name))
        else:
            fails.append((i, "%s %s: %s" % (opname, sample.name, msg)))
    print("mutgen: seed=%d count=%d ok=%d fail=%d" %
          (args.seed, args.count, ok, len(fails)))
    for i, msg in fails:
        print("FAIL mut_%03d: %s" % (i, msg))
    if not fails and not args.keep:
        shutil.rmtree(outdir, ignore_errors=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
