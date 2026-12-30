#!/usr/bin/env python3

import copy
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mandela
import mc_isa
import mc_rt
import mc_wasm
import mc_x64
import mc_a64
import mc_elf

class NativeError(Exception):
    def __init__(self, msg, line=0, col=0):
        super().__init__(msg)
        self.msg = msg
        self.line = line
        self.col = col

def where(n):
    if isinstance(n, list) and len(n) > 0 and isinstance(n[-1], int):
        return n[-1], n[-2] if isinstance(n[-2], int) else 0
    return 0, 0

STRRET2 = {"x86-64": "R2", "arm64": "R1"}
ARGI = {"x86-64": mc_isa.X64_ARG_I, "arm64": mc_a64 and mc_isa.A64_ARG_I}
ARGF = {"x86-64": mc_isa.X64_ARG_F, "arm64": mc_isa.A64_ARG_F}

INT_REGS_MAX = {"x86-64": 6, "arm64": 8}

GEN_OP_WIDTHS = ("i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64")


def gen_targ_supports(op, t):
    if t in ("int", "f32", "f64") or t in GEN_OP_WIDTHS:
        return True
    if t in ("bool", "str"):
        return op in ("==", "!=")
    if t.startswith("list[") or t.startswith("dict["):
        return op in ("==", "!=")
    return True
FLT_REGS_MAX = 8

UNSUPPORTED_STMT = {
    "struct": "`struct` definitions",
    "enum": "`enum` definitions",
    "match": "`match` statements",
    "unsafe": "`unsafe` blocks",
    "import": "module imports",
    "from": "module imports",
}
UNSUPPORTED_EXPR = {
    "slit": "struct literals",
    "field": "field access",
}

COOP_TYPES = {
    "spawn": ("thread[nil]", 1),
    "join": ("nil", 1),
    "mutex_new": ("Mutex", 0),
    "mutex_lock": ("nil", 1),
    "mutex_unlock": ("nil", 1),
    "atomic_new": ("Atomic", 1),
    "atomic_add": ("int", 2),
    "atomic_get": ("int", 1),
    "atomic_set": ("nil", 2),
    "now_millis": ("int", 0),
    "mono_millis": ("int", 0),
}

COOP_LABELS = {
    "spawn": "rt_fiber_spawn",
    "join": "rt_fiber_join",
    "mutex_new": "rt_fiber_mutex_new",
    "mutex_lock": "rt_fiber_mutex_lock",
    "mutex_unlock": "rt_fiber_mutex_unlock",
    "atomic_new": "rt_fiber_atomic_new",
    "atomic_add": "rt_fiber_atomic_add",
    "atomic_get": "rt_fiber_atomic_get",
    "atomic_set": "rt_fiber_atomic_set",
    "now_millis": "rt_fiber_now_millis",
    "mono_millis": "rt_fiber_mono_millis",
}

def type_of_ann(ann, ln):
    if ann in ("int", "f64", "bool", "str", "nil", ""):
        return ann if ann else "nil"
    if ann == "list[int]":
        return "list"
    if is_fn_type(ann):
        return ann
    if ann.startswith("list[") and ann.endswith("]"):
        inner = ann[5:-1]
        if is_fn_type(inner):
            return "list[" + inner + "]"
    raise NativeError("native backend: type `%s` is not supported yet "
                      "(dicts, structs, pointers and other list element "
                      "types stay on the C backend)" % ann, ln, 0)

def is_fn_type(t):
    if len(t) < 5 or t[:3] != "fn(":
        return False
    return fn_paren_end(t) >= 0

def fn_paren_end(t):
    depth = 0
    for i in range(2, len(t)):
        c = t[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1

def fn_params_of(t):
    ci = fn_paren_end(t)
    if ci < 0:
        return []
    inner = t[3:ci]
    if inner == "":
        return []
    return split_targs(inner)

def fn_ret_of(t):
    ci = fn_paren_end(t)
    if ci < 0:
        return "nil"
    return t[ci + 3:]

def fn_sig(pts, ret):
    return "fn(" + ",".join(pts) + ")->" + ret

def split_targs(s):
    out = []
    depth = 0
    start = 0
    for i in range(len(s)):
        c = s[i]
        if c == "[" or c == "(":
            depth += 1
        elif c == "]" or c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            out.append(s[start:i])
            start = i + 1
    out.append(s[start:])
    return out

def top_bracket(t):
    for i in range(len(t)):
        if t[i] == "[":
            return i
    return -1

def comma_at(s):
    depth = 0
    for i in range(len(s)):
        c = s[i]
        if c == "[" or c == "(":
            depth += 1
        elif c == "]" or c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            return i
    return -1

def type_subst(t, tps, tas):
    for i in range(len(tps)):
        if t == tps[i]:
            return tas[i]
    if is_fn_type(t):
        ps = [type_subst(p, tps, tas) for p in fn_params_of(t)]
        return fn_sig(ps, type_subst(fn_ret_of(t), tps, tas))
    if t.startswith("ptr[") and t.endswith("]"):
        return "ptr[" + type_subst(t[4:-1], tps, tas) + "]"
    if len(t) >= 7 and t[:5] == "list[" and t[-1] == "]":
        return "list[" + type_subst(t[5:-1], tps, tas) + "]"
    if len(t) >= 8 and t[:5] == "dict[" and t[-1] == "]":
        inner = t[5:-1]
        ci = comma_at(inner)
        if ci >= 0:
            return "dict[" + type_subst(inner[:ci], tps, tas) + "," + \
                type_subst(inner[ci + 1:], tps, tas) + "]"
        return t
    bi = top_bracket(t)
    if bi >= 0:
        args = split_targs(t[bi + 1:-1])
        out = t[:bi] + "[" + type_subst(args[0], tps, tas)
        for j in range(1, len(args)):
            out = out + "," + type_subst(args[j], tps, tas)
        return out + "]"
    return t

def tp_name(t):
    i = t.find(":")
    return t if i < 0 else t[:i]

class Lowering:
    def __init__(self, arch):
        self.arch = arch
        self.ops = []
        self.ro = {}
        self._rl = 0
        self.strret2 = STRRET2[arch]
        self.argi = mc_isa.X64_ARG_I if arch == "x86-64" else mc_isa.A64_ARG_I
        self.argf = mc_isa.X64_ARG_F if arch == "x86-64" else mc_isa.A64_ARG_F
        self.ni = INT_REGS_MAX[arch]

        self.fns = {}
        self.gen_fns = {}
        self.ginst = {}
        self.seeding = False
        self.seed_out = None
        self.wasm = False
        self.coop = False
        self.globals = {}
        self.gsize = 0
        self.scopes = [{}]
        self.slot = 0
        self.maxslot = 0
        self.spill = 0
        self.maxspill = 0
        self.loopstack = []
        self.epilogue = None
        self.fret = "nil"
        self._uniq = 0
        self._fl = {}
        self.fnpairs = {}
        self.lams = []
        self._lam_n = 0
        self.capcells = {}
        self._lamreg = {}

    def uniq(self):
        self._uniq += 1
        return "..%d" % self._uniq

    def type_of_ann(self, ann, ln):
        if self.coop and ann in ("Atomic", "Mutex", "thread[nil]"):
            return ann
        return type_of_ann(ann, ln)

    def type_of_ann_relaxed(self, ann, tps, ln):
        if ann in tps:
            return ann
        probe = type_subst(ann, tps, ["int"] * len(tps))
        try:
            return self.type_of_ann(probe, ln)
        except NativeError:
            raise NativeError("native backend: type `%s` is not supported "
                              "yet (dicts, structs, pointers and other list "
                              "element types stay on the C backend)" % ann,
                              ln, 0)

    def emit(self, *op):
        self.ops.append(op)

    def L(self, name):
        self.emit("label", name)

    def slit(self, text):
        name = "u_s%d" % self._rl
        self._rl += 1
        self.ro[name] = text.encode("utf-8")
        return name, len(self.ro[name])

    def fconst(self, value):
        key = struct.pack("<d", value)
        if key not in self._fl:
            name = "u_f%d" % self._rl
            self._rl += 1
            self.ro[name] = key
            self._fl[key] = name
        return self._fl[key]

    def newscope(self):
        self.scopes.append({})

    def endscope(self):
        self.scopes.pop()

    def declare(self, name, ty):
        n = 2 if ty == "str" else 1
        idx = self.slot
        self.slot += n
        self.maxslot = max(self.maxslot, self.slot)
        self.scopes[-1][name] = (idx, ty, False)
        if os.environ.get("MND_SLOTS"):
            sys.stderr.write("slot %s = %d (%s)\n" % (name, idx, ty))
        return idx

    def lookup(self, name):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        if name in self.globals:
            return self.globals[name]
        return None

    def ldslot(self, r, idx):
        self.emit("load", r, "FREG", 8 * idx)

    def stslot(self, r, idx):
        self.emit("store", r, "FREG", 8 * idx)

    def ldfslot(self, f, idx):
        self.emit("fload", f, "FREG", 8 * idx)

    def stfslot(self, f, idx):
        self.emit("fstore", f, "FREG", 8 * idx)

    def spill_alloc(self, n):
        base = self.maxslot + self.spill
        self.spill += n
        self.maxspill = max(self.maxspill, self.spill)
        return base

    def panic(self, label, ln_):
        self.emit("addr", "A0", label)
        self.emit("set", "A1", ln_)
        self.emit("jmp", "rt_panic")

    def expr_type(self, n):
        tag = n[0]
        if tag == "num":
            return "int"
        if tag == "fnum":
            return "f64"
        if tag == "str":
            return "str"
        if tag == "bool":
            return "bool"
        if tag == "nil":
            return "nil"
        if tag == "var":
            v = self.lookup(n[1])
            if v is None:
                return self.fn_value_type(n[1])
            return v[1]
        if tag == "bin":
            op = n[1]
            if op in ("==", "!=", "<", "<=", ">", ">=", "and", "or"):
                return "bool"
            lt = self.expr_type(n[2])
            if op == "+" and lt == "str":
                return "str"
            rt = self.expr_type(n[3])
            if lt == "f64" or rt == "f64":
                return "f64"
            return "int"
        if tag == "un":
            if n[1] == "!":
                return "bool"
            return self.expr_type(n[2])
        if tag == "call":
            return self.call_type(n)
        if tag == "index":
            bt = self.expr_type(n[1])
            if bt == "str":
                return "str"
            if bt == "list":
                return "int"
            if bt.startswith("list["):
                return "bool" if bt == "list[bool]" else bt[5:-1]
            if bt == "dict":
                return "int"
            raise NativeError("native backend: indexing is only supported on "
                              "`str`, `list[int]` and `dict[int, int]`")
        if tag == "list":
            if len(n[1]) == 0:
                return "list"
            et = self.expr_type(n[1][0])
            if et != "int" and not is_fn_type(et):
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: list literals other than "
                                  "`list[int]` are not supported", ln)
            for el in n[1][1:]:
                if self.expr_type(el) != et:
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: list literal elements "
                                      "must share one type", ln)
            return "list" if et == "int" else "list[" + et + "]"
        if tag == "dict":
            ln = n[-1] if isinstance(n[-1], int) else 0
            for pair in n[1]:
                if self.expr_type(pair[0]) != "int":
                    raise NativeError("native backend: dict literals support "
                                      "`int` keys only; `str` keys stay on "
                                      "the C backend", ln)
                if self.expr_type(pair[1]) != "int":
                    raise NativeError("native backend: dict literal values "
                                      "other than `int` are not supported", ln)
            return "dict"
        if tag == "fnexpr":
            ln = n[4] if len(n) > 4 and isinstance(n[4], int) else 0
            pts = [self.type_of_ann(p[1], ln) for p in n[1]]
            ret = self.type_of_ann(n[2], ln)
            return fn_sig(pts, ret)
        raise NativeError("native backend: unsupported expression `%s`"
                          % UNSUPPORTED_EXPR.get(tag, tag))

    def fn_value_type(self, name):
        if name in self.gen_fns:
            raise NativeError("native backend: generic function `%s` as a "
                              "value is not supported yet; call it with "
                              "explicit type arguments" % name)
        if name in self.fns:
            pts, ret = self.fns[name]
            return fn_sig(pts, ret)
        raise NativeError("undefined variable `%s`" % name)

    def coop_check(self, name, args, ln):
        ret, nargs = COOP_TYPES[name]
        if len(args) != nargs:
            raise NativeError("%s() takes exactly %d argument%s"
                              % (name, nargs, "" if nargs == 1 else "s"), ln)
        if name == "spawn":
            ft = self.expr_type(args[0])
            if not is_fn_type(ft) or fn_params_of(ft) or \
                    fn_ret_of(ft) != "nil":
                raise NativeError("native backend: `spawn` expects a "
                                  "`fn() -> nil` value", ln)
        elif nargs:
            for a in args:
                self.expr_type(a)
        return ret

    def call_type(self, n):
        f = n[1]
        if f[0] == "field":
            bt = self.expr_type(f[1])
            name = f[2]
        else:
            bt = None
        if bt is None and self.coop and f[1] in COOP_TYPES:
            ln = n[-1] if isinstance(n[-1], int) else 0
            return self.coop_check(f[1], n[2], ln)
        if f[0] == "field" and bt == "dict":
            if name == "has":
                if len(n[2]) != 1 or self.expr_type(n[2][0]) != "int":
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: `has` expects one "
                                      "`int` key", ln)
                return "bool"
            if name == "remove":
                if len(n[2]) != 1 or self.expr_type(n[2][0]) != "int":
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: `remove` expects one "
                                      "`int` key", ln)
                return "bool"
            if name == "keys":
                if n[2]:
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: `keys` takes no "
                                      "arguments", ln)
                return "list"
            if name == "values":
                if n[2]:
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: `values` takes no "
                                      "arguments", ln)
                return "list"
        if f[0] != "var":
            if f[0] == "field":
                raise NativeError("native backend: method calls are not "
                                  "supported yet")
            ct = self.expr_type(f)
            if not is_fn_type(ct):
                raise NativeError("native backend: method calls are not "
                                  "supported yet")
            fps = fn_params_of(ct)
            if len(n[2]) != len(fps):
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: the function value takes "
                                  "%d arguments but %d were given"
                                  % (len(fps), len(n[2])), ln)
            return fn_ret_of(ct)
        name = f[1]
        if name in ("print", "eprint", "exit", "fatal"):
            return "nil"
        if name == "len":
            return "int"
        if name == "str":
            return "str"
        if name in ("int", "f64", "chr", "ord", "abs", "sqrt", "floor",
                    "ceil", "round", "substr"):
            sig = {"int": None, "f64": None, "chr": "str", "ord": "int",
                   "abs": None, "sqrt": "f64", "floor": "f64", "ceil": "f64",
                   "round": "f64", "substr": "str"}
            if name in ("int",):
                return "int"
            if name in ("f64",):
                return "f64"
            if name == "abs":
                return self.expr_type(n[2][0])
            return sig[name]
        if name == "push":
            if len(n[2]) != 2:
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("push() takes exactly 2 arguments", ln)
            at = self.expr_type(n[2][0])
            if at != "list":
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: `push` expects a list", ln)
            vt = self.expr_type(n[2][1])
            if vt != "int":
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: only `int` values can be "
                                  "pushed onto a list here", ln)
            return "list"
        if name == "pop":
            if len(n[2]) != 1:
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("pop() takes exactly 1 argument", ln)
            at = self.expr_type(n[2][0])
            if at != "list":
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: `pop` expects a list", ln)
            return "int"
        if name in ("map", "filter"):
            ln = n[-1] if isinstance(n[-1], int) else 0
            return self.map_filter_type(name, n[2], ln)
        if name == "sort":
            if len(n[2]) != 1:
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("sort() takes exactly 1 argument", ln)
            at = self.expr_type(n[2][0])
            if at != "list":
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: `sort` expects a list", ln)
            return at
        if name in self.fns:
            return self.fns[name][1]
        if name in self.gen_fns:
            targs = n[5] if len(n) > 5 else []
            if not targs and self.seeding:
                it = self.infer_call_targs(n, name)
                if it:
                    targs = it
            if not targs:
                raise NativeError("native backend: type inference at generic "
                                  "call sites is not supported yet; give "
                                  "explicit type arguments to `%s`" % name)
            tps, _, ret, _ = self.gen_fns[name]
            if len(targs) != len(tps):
                raise NativeError("native backend: `%s` takes %d type "
                                  "arguments but %d were given"
                                  % (name, len(tps), len(targs)))
            return type_subst(ret, tps, targs)
        if f[0] == "var":
            v = self.lookup(name)
            if v is not None and is_fn_type(v[1]):
                fps = fn_params_of(v[1])
                if len(n[2]) != len(fps):
                    ln = n[-1] if isinstance(n[-1], int) else 0
                    raise NativeError("native backend: the function in `%s` "
                                      "takes %d arguments but %d were given"
                                      % (name, len(fps), len(n[2])), ln)
                return fn_ret_of(v[1])
        raise NativeError("native backend: `%s` is not supported yet" % name)

    def gate(self, n):
        tag = n[0]
        ln = n[-1] if isinstance(n[-1], int) else 0
        if tag in UNSUPPORTED_STMT:
            raise NativeError("native backend: %s are not supported yet"
                              % UNSUPPORTED_STMT[tag], ln)
        if tag in UNSUPPORTED_EXPR:
            raise NativeError("native backend: %s are not supported yet"
                              % UNSUPPORTED_EXPR[tag], ln)
        if tag == "def":
            if n[1] in self.gen_fns:
                return
            fname = n[1]
            pts = [self.type_of_ann(p[1], ln) for p in n[2]]
            ret = self.type_of_ann(n[3], ln)
            self.fns[fname] = (pts, ret)
            self.newscope()
            for p, pt in zip(n[2], pts):
                self.scopes[-1][p[0]] = (0, pt, False)
            for s in n[4]:
                self.gate(s)
            self.endscope()
        elif tag == "let":
            self.expr_type_gate(n[3])
            ty = self.expr_type(n[3])
            self.scopes[-1][n[1]] = (0, ty, False)
        elif tag == "assign":
            if n[1][0] == "index":
                self.expr_type_gate(n[1][1])
                self.expr_type_gate(n[1][2])
            else:
                if n[1][0] != "var":
                    raise NativeError("native backend: only plain variables can "
                                      "be assigned in v0.6", ln)
                self.expr_type_gate(n[2])
        elif tag == "expr":
            self.expr_type_gate(n[1])
        elif tag == "return":
            if n[1] is not None:
                self.expr_type_gate(n[1])
        elif tag == "if":
            for cond, body in n[1]:
                self.expr_type_gate(cond)
                self.newscope()
                for s in body:
                    self.gate(s)
                self.endscope()
            if n[2] is not None:
                self.newscope()
                for s in n[2]:
                    self.gate(s)
                self.endscope()
        elif tag == "while":
            self.expr_type_gate(n[1])
            self.newscope()
            for s in n[2]:
                self.gate(s)
            self.endscope()
        elif tag == "for":
            it = n[2]
            if it[0] == "call" and it[1][0] == "var" and it[1][1] == "range":
                for a in it[2]:
                    self.expr_type_gate(a)
                self.newscope()
                self.scopes[-1][n[1]] = (0, "int", False)
            else:
                vt = self.expr_type(it)
                if vt == "dict" or vt == "list":
                    vt = "int"
                elif vt.startswith("list["):
                    vt = vt[5:-1]
                self.newscope()
                self.scopes[-1][n[1]] = (0, vt, False)
            for s in n[3]:
                self.gate(s)
            self.endscope()
        elif tag == "forpair":
            vt = self.expr_type(n[3])
            if vt != "dict":
                raise NativeError("native backend: `for (k, v) in` is only "
                                  "supported over `dict[int, int]` here", ln)
            self.newscope()
            self.scopes[-1][n[1]] = (0, "int", False)
            self.scopes[-1][n[2]] = (0, "int", False)
            for s in n[4]:
                self.gate(s)
            self.endscope()
        elif tag in ("break", "continue"):
            pass

    def expr_type_gate(self, n):
        tag = n[0]
        ln = n[-1] if isinstance(n[-1], int) else 0
        if tag in UNSUPPORTED_EXPR:
            raise NativeError("native backend: %s are not supported yet"
                              % UNSUPPORTED_EXPR[tag], ln)
        if tag == "fnexpr":
            self.gate_fnexpr(n)
            return
        if tag == "call":
            f = n[1]
            if f[0] == "field":
                bt = self.expr_type(f[1])
                name = f[2]
                if bt == "dict" and name in ("has", "remove", "keys",
                                             "values"):
                    for a in n[2]:
                        self.expr_type_gate(a)
                    return
                raise NativeError("native backend: method calls are not "
                                  "supported yet", ln)
            if f[0] != "var":
                self.expr_type_gate(f)
                for a in n[2]:
                    self.expr_type_gate(a)
                return
            name = f[1]
            if name in ("split", "read_file", "write_file",
                        "args", "pow", "alloc", "arena_new", "arena_alloc",
                        "arena_free", "ptr_len", "is_null", "spawn", "join",
                        "mutex_new", "mutex_lock", "mutex_unlock",
                        "atomic_new", "atomic_add", "atomic_get",
                        "atomic_set", "now_millis", "mono_millis",
                        "env_get", "env_set", "exec", "exec_capture",
                        "list_dir", "file_size", "rename_file",
                        "remove_file", "bytes_new", "bytes_len",
                        "bytes_get", "bytes_set", "str_to_bytes",
                        "bytes_to_str", "read_chunk", "write_stdout", "tcp_listen", "tcp_accept",
                        "tcp_connect", "sock_port", "unix_listen",
                        "unix_connect", "sock_send", "sock_recv",
                        "fd_read", "fd_write", "fd_close",
                        "sig_watch", "sig_last", "sig_default",
                        "raise_sig", "pid_kill", "shm_create",
                        "shm_map", "shm_unmap", "shm_unlink",
                        "shm_get_i64", "shm_set_i64", "poll_read",
                        "poll_write", "poll_many", "pipe_pair"):
                if not (self.coop and name in COOP_TYPES):
                    raise NativeError("native backend: `%s` is not supported "
                                      "yet" % name, ln)
            for a in n[2]:
                self.expr_type_gate(a)
        elif tag == "bin":
            self.expr_type_gate(n[2])
            self.expr_type_gate(n[3])
        elif tag == "un":
            self.expr_type_gate(n[2])
        elif tag == "index":
            bt = self.expr_type(n[1])
            if bt != "str" and bt != "dict" and bt != "list" and \
                    not bt.startswith("list["):
                raise NativeError("native backend: indexing is only "
                                  "supported on `str`, `list[int]` and "
                                  "`dict[int, int]`", ln)
            self.expr_type_gate(n[1])
            self.expr_type_gate(n[2])
        elif tag == "list":
            for el in n[1]:
                self.expr_type_gate(el)
        elif tag == "dict":
            for pair in n[1]:
                self.expr_type_gate(pair[0])
                self.expr_type_gate(pair[1])
        elif tag == "var":
            self.expr_type(n)

    def gen_expr(self, n):
        tag = n[0]
        if tag == "question":
            raise NativeError("native backend: `?` is not supported yet; "
                              "use the C backend (`mandela build`)",
                              n[-1] if isinstance(n[-1], int) else 0)
        if tag == "num":
            v = n[1]
            if v > (1 << 63) - 1:
                v = mandela.wrap64(v)
            if v == -(1 << 63):
                self.emit("set64", "R0", 0x8000000000000000)
            elif -(1 << 31) <= v < (1 << 31):
                self.emit("set", "R0", v)
            else:
                self.emit("set64", "R0", v & 0xFFFFFFFFFFFFFFFF)
            return "int"
        if tag == "fnum":
            lbl = self.fconst(n[1])
            self.emit("fset", "F0", lbl)
            return "f64"
        if tag == "str":
            lbl, ln_ = self.slit(n[1])
            self.emit("addr", "R0", lbl)
            self.emit("set", self.strret2, ln_)
            return "str"
        if tag == "bool":
            self.emit("set", "R0", 1 if n[1] else 0)
            return "bool"
        if tag == "nil":
            self.emit("set", "R0", 0)
            return "nil"
        if tag == "var":
            v = self.lookup(n[1])
            if v is None:
                ty = self.fn_value_type(n[1])
                if n[1] not in self.fnpairs:
                    self.fnpairs[n[1]] = len(self.fnpairs)
                k = self.fnpairs[n[1]]
                self.emit("addr", "R8", "mnd_fp")
                self.emit("mov", "R0", "R8")
                if k:
                    self.emit("add", "R0", "R0", 16 * k)
                return ty
            idx, ty, isg = v
            if idx in self.capcells:
                self.ldslot("R8", idx)
                self.emit("load", "R0", "R8", 0)
                if ty == "str":
                    self.emit("load", self.strret2, "R8", 8)
                elif ty == "f64":
                    self.emit("gprf", "F0", "R0")
                return ty
            if isg:
                self.emit("addr", "R8", "mnd_g")
                if ty == "f64":
                    self.emit("fload", "F0", "R8", idx)
                elif ty == "str":
                    self.emit("load", "R0", "R8", idx)
                    self.emit("load", self.strret2, "R8", idx + 8)
                else:
                    self.emit("load", "R0", "R8", idx)
                return ty
            if ty == "f64":
                self.ldfslot("F0", idx)
            elif ty == "str":
                self.ldslot("R0", idx)
                self.ldslot(self.strret2, idx + 1)
            else:
                self.ldslot("R0", idx)
            return ty
        if tag == "bin":
            return self.gen_bin(n)
        if tag == "un":
            ty = self.expr_type(n[2])
            self.gen_expr(n[2])
            if n[1] == "-":
                if ty == "f64":
                    self.emit("fneg", "F0", "F0")
                else:
                    self.emit("neg", "R0", "R0")
            else:
                self.emit("xor", "R0", "R0", 1)
            return ty
        if tag == "call":
            return self.gen_call(n)
        if tag == "index":
            entry = self.spill
            bt = self.expr_type(n[1])
            self.gen_expr(n[1])
            if bt == "dict":
                sb = self.spill_alloc(1)
                self.stslot("R0", sb)
                self.spill = sb + 1
                self.gen_expr(n[2])
                self.emit("mov", "A1", "R0")
                self.ldslot("A0", sb)
                self.spill = entry
                self.emit("call", "rt_dict_get")
                self.emit("mov", "R0", "RET")
                return "int"
            if bt == "list" or bt.startswith("list["):
                sb = self.spill_alloc(1)
                self.stslot("R0", sb)
                self.spill = sb + 1
                self.gen_expr(n[2])
                self.emit("mov", "A1", "R0")
                self.ldslot("A0", sb)
                self.spill = entry
                self.emit("call", "rt_list_get")
                self.emit("mov", "R0", "RET")
                if bt == "list[bool]":
                    return "bool"
                if bt.startswith("list["):
                    return bt[5:-1]
                return "int"
            sb = self.spill_alloc(2)
            self.stslot("R0", sb)
            self.stslot(self.strret2, sb + 1)
            self.spill = sb + 2
            self.gen_expr(n[2])
            self.emit("mov", "A2", "R0")
            self.ldslot("A0", sb)
            self.ldslot("A1", sb + 1)
            self.spill = entry
            self.emit("call", "rt_str_index")
            self.emit("mov", self.strret2, "RET2")
            self.emit("mov", "R0", "RET")
            return "str"
        if tag == "list":
            ln = n[-1] if isinstance(n[-1], int) else 0
            items = n[1]
            et0 = self.expr_type(items[0]) if items else "int"
            entry = self.spill
            self.emit("set", "A0", len(items))
            self.emit("call", "rt_list_new")
            h = self.spill_alloc(1)
            self.stslot("RET", h)
            self.spill = h + 1
            for it in items:
                ity = self.expr_type(it)
                if ity != et0:
                    raise NativeError("native backend: list literal elements "
                                      "must share one type", ln)
                self.gen_expr(it)
                self.ldslot("A0", h)
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_list_push")
            self.spill = entry
            self.ldslot("R0", h)
            return "list" if et0 == "int" else "list[" + et0 + "]"
        if tag == "dict":
            ln = n[-1] if isinstance(n[-1], int) else 0
            entry = self.spill
            self.emit("call", "rt_dict_new")
            h = self.spill_alloc(1)
            self.stslot("RET", h)
            self.spill = h + 1
            for pair in n[1]:
                k, v = pair[0], pair[1]
                if self.expr_type(k) != "int" or self.expr_type(v) != "int":
                    raise NativeError("native backend: dict literals support "
                                      "`int` keys and `int` values only; "
                                      "the rest stays on the C backend", ln)
                sb = self.spill_alloc(3)
                self.gen_expr(k)
                self.stslot("R0", sb)
                self.spill = sb + 1
                self.gen_expr(v)
                self.stslot("R0", sb + 1)
                self.spill = sb + 2
                self.ldslot("A0", h)
                self.ldslot("A1", sb)
                self.ldslot("A2", sb + 1)
                self.spill = h + 1
                self.emit("call", "rt_dict_set")
                self.spill = h + 1
            self.spill = entry
            self.ldslot("R0", h)
            return "dict"
        if tag == "fnexpr":
            return self.gen_fnexpr_value(n)
        raise NativeError("native backend: unsupported expression `%s`" % tag)

    def gen_bin(self, n):
        op = n[1]
        ln = n[-1] if isinstance(n[-1], int) else 0
        if op in ("and", "or"):
            self.gen_expr(n[2])
            l1 = self.uniq() + "r"
            ld = self.uniq() + "d"
            if op == "and":
                self.emit("tj", "R0", l1)
                self.emit("set", "R0", 0)
                self.emit("jmp", ld)
                self.L(l1)
                self.gen_expr(n[3])
                self.L(ld)
            else:
                self.emit("tj", "R0", ld)
                self.gen_expr(n[3])
                self.L(ld)
            return "bool"
        lt = self.expr_type(n[2])
        rt = self.expr_type(n[3])
        if lt == "list" or rt == "list" or lt.startswith("list[") or \
                rt.startswith("list["):
            raise NativeError("native backend: binary operations on lists "
                              "are not supported yet", ln)
        if op == "+" and lt == "str" and rt == "str":
            return self.gen_str_concat(n)
        if lt == "f64" or rt == "f64":
            return self.gen_fbin(n, op, ln)
        return self.gen_ibin(n, op, ln)

    def gen_str_concat(self, n):
        entry = self.spill
        self.gen_expr(n[2])
        sb = self.spill_alloc(2)
        self.stslot("R0", sb)
        self.stslot(self.strret2, sb + 1)
        self.spill = sb + 2
        self.gen_expr(n[3])

        self.emit("mov", "A3", self.strret2)
        self.emit("mov", "A2", "R0")
        self.ldslot("A0", sb)
        self.ldslot("A1", sb + 1)
        self.spill = entry
        self.emit("call", "rt_str_concat")
        self.emit("mov", self.strret2, "RET2")
        self.emit("mov", "R0", "RET")
        return "str"

    def gen_ibin(self, n, op, ln):
        entry = self.spill
        self.gen_expr(n[2])
        sb = self.spill_alloc(1)
        self.stslot("R0", sb)
        self.spill = sb + 1
        self.gen_expr(n[3])
        self.emit("mov", "R1", "R0")
        self.ldslot("R0", sb)
        self.spill = entry
        if op in ("==", "!=", "<", "<=", ">", ">="):
            cc = {"==": "e", "!=": "ne", "<": "l", "<=": "le",
                  ">": "g", ">=": "ge"}[op]
            self.emit("cset", "R0", "R0", "R1", cc)
            return "bool"
        if op == "+":
            self.emit("add", "R0", "R0", "R1")
        elif op == "-":
            self.emit("sub", "R0", "R0", "R1")
        elif op == "*":
            self.emit("mul", "R0", "R0", "R1")
        elif op in ("/", "%"):
            n1 = self.uniq() + "n"
            self.emit("cji", "R1", 0, "ne", n1)
            msg, mlen = self.slit("attempt to divide by zero" if op == "/"
                                  else "attempt to calculate the remainder "
                                       "with a divisor of zero")
            self.emit("addr", "A0", msg)
            self.emit("set", "A1", mlen)
            self.emit("jmp", "rt_panic")
            self.L(n1)
            if op == "/":
                dodiv = self.uniq() + "dv"
                done = self.uniq() + "dn"
                self.emit("cji", "R1", -1, "ne", dodiv)
                self.emit("set64", "R2", 0x8000000000000000)
                self.emit("cj", "R0", "R2", "ne", dodiv)
                self.emit("neg", "R0", "R0")
                self.emit("jmp", done)
                self.L(dodiv)
                self.emit("div", "R0", "R0", "R1")
                self.L(done)
            else:
                rem1 = self.uniq() + "r1"
                done = self.uniq() + "dn"
                self.emit("cji", "R1", -1, "ne", rem1)
                self.emit("set", "R0", 0)
                self.emit("jmp", done)
                self.L(rem1)
                self.emit("rem", "R0", "R0", "R1")
                self.L(done)
        return "int"

    def gen_fbin(self, n, op, ln):
        entry = self.spill
        self.gen_expr(n[2])
        sb = self.spill_alloc(1)
        self.emit("fstore", "F0", "FREG", 8 * sb)
        self.spill = sb + 1
        self.gen_expr(n[3])
        self.emit("fload", "F1", "FREG", 8 * sb)
        self.spill = entry
        if op in ("==", "!=", "<", "<=", ">", ">="):
            cc = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le",
                  ">": "gt", ">=": "ge"}[op]
            self.emit("fcset", "R0", "F1", "F0", cc)
            return "bool"
        if op == "%":
            self.emit("call", "rt_fmod")
            return "f64"
        self.emit({"+" : "fadd", "-": "fsub", "*": "fmul",
                   "/": "fdiv"}[op], "F0", "F1", "F0")
        return "f64"

    def gen_call(self, n):
        f = n[1]
        if f[0] == "field":
            bt = self.expr_type(f[1])
            name = f[2]
            if bt == "dict":
                entry = self.spill
                self.gen_expr(f[1])
                sb = self.spill_alloc(1)
                self.stslot("R0", sb)
                self.spill = sb + 1
                if name == "has":
                    self.gen_expr(n[2][0])
                    self.emit("mov", "A1", "R0")
                    self.ldslot("A0", sb)
                    self.spill = entry
                    self.emit("call", "rt_dict_has")
                    self.emit("mov", "R0", "RET")
                    return "bool"
                if name == "remove":
                    self.gen_expr(n[2][0])
                    self.emit("mov", "A1", "R0")
                    self.ldslot("A0", sb)
                    self.spill = entry
                    self.emit("call", "rt_dict_remove")
                    self.emit("mov", "R0", "RET")
                    return "bool"
                if name == "keys":
                    self.ldslot("A0", sb)
                    self.spill = entry
                    self.emit("call", "rt_dict_keys")
                    self.emit("mov", "R0", "RET")
                    return "list"
                if name == "values":
                    self.ldslot("A0", sb)
                    self.spill = entry
                    self.emit("call", "rt_dict_values")
                    self.emit("mov", "R0", "RET")
                    return "list"
        if f[0] not in ("var", "field"):
            ct = self.expr_type(f)
            if not is_fn_type(ct):
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: method calls are not "
                                  "supported yet", ln)
            fps = fn_params_of(ct)
            if len(n[2]) != len(fps):
                ln = n[-1] if isinstance(n[-1], int) else 0
                raise NativeError("native backend: the function value takes "
                                  "%d arguments but %d were given"
                                  % (len(fps), len(n[2])), ln)
            return self.emit_user_call(None, f, fn_ret_of(ct), n[2])
        name = f[1] if f[0] == "var" else f[2]
        args = n[2]
        ln = n[-1] if isinstance(n[-1], int) else 0

        if self.coop and name in COOP_TYPES:
            ret = self.coop_check(name, args, ln)
            entry = self.spill
            slots = []
            for a in args:
                self.gen_expr(a)
                sb = self.spill_alloc(1)
                self.stslot("R0", sb)
                slots.append(sb)
            self.spill = entry
            for i, s in enumerate(slots):
                self.ldslot("A%d" % i, s)
            self.emit("call", COOP_LABELS[name])
            if ret != "nil":
                self.emit("mov", "R0", "RET")
            return ret
        if name in ("Ok", "Err"):
            raise NativeError("native backend: `Result` is not supported yet; "
                              "use the C backend (`mandela build`)", ln)
        if name in ("map", "filter"):
            return self.gen_map_call(name, args, ln)
        if name == "sort":
            return self.gen_sort_call(args, ln)
        if name in ("print", "eprint"):
            if len(args) != 1:
                raise NativeError("%s() takes exactly 1 argument" % name, ln)
            fd = 1 if name == "print" else 2
            ty = self.gen_expr(args[0])
            self.emit("set", "A0", fd)
            if ty == "dict":
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_print_dict")
                return "nil"
            if ty == "list":
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_print_list")
                return "nil"
            if ty == "list[bool]":
                self.print_bool_list(fd)
                return "nil"
            if ty.startswith("list[") and is_fn_type(ty[5:-1]):
                raise NativeError("native backend: print() of a list of "
                                  "function values is not supported yet; use "
                                  "the C backend (`mandela build`)", ln)
            if ty == "f64":
                self.emit("call", "rt_print_f64")
            elif ty == "str":
                self.emit("mov", "A2", self.strret2)
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_print_str")

            elif ty == "bool":
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_print_bool")
            elif ty == "nil":
                self.emit("call", "rt_print_nil")
            else:
                self.emit("mov", "A1", "R0")
                self.emit("call", "rt_print_int")
            return "nil"
        if name == "len":
            ty = self.expr_type(args[0])
            self.gen_expr(args[0])
            if ty == "str":
                self.emit("mov", "R0", self.strret2)
            elif ty == "dict" or ty == "list" or ty.startswith("list["):
                self.emit("load", "R0", "R0", 0)
            return "int"
        if name == "push":
            entry = self.spill
            self.gen_expr(args[0])
            sb = self.spill_alloc(1)
            self.stslot("R0", sb)
            self.spill = sb + 1
            self.gen_expr(args[1])
            self.emit("mov", "A1", "R0")
            self.ldslot("A0", sb)
            self.spill = entry
            self.emit("call", "rt_list_push")
            self.emit("mov", "R0", "RET")
            return "list"
        if name == "pop":
            self.gen_expr(args[0])
            self.emit("mov", "A0", "R0")
            self.emit("call", "rt_list_pop")
            self.emit("mov", "R0", "RET")
            return "int"
        if name == "str":
            ty = self.expr_type(args[0])
            if ty == "list":
                raise NativeError("str() of a list is not supported by the "
                                  "native backend yet; use the C backend", ln)
            self.gen_expr(args[0])
            if ty == "int":
                self.emit("mov", "A0", "R0")
                self.emit("call", "rt_str_from_int")
                self.emit("mov", self.strret2, "RET2")
                self.emit("mov", "R0", "RET")
            elif ty == "bool":
                t_lbl, t_len = self.slit("true")
                f_lbl, f_len = self.slit("false")
                z = self.uniq() + "z"
                self.emit("cji", "R0", 0, "ne", z)
                self.emit("addr", "R0", f_lbl)
                self.emit("set", self.strret2, f_len)
                self.emit("jmp", z + "e")
                self.L(z)
                self.emit("addr", "R0", t_lbl)
                self.emit("set", self.strret2, t_len)
                self.L(z + "e")
            elif ty == "nil":
                lbl, llen = self.slit("nil")
                self.emit("addr", "R0", lbl)
                self.emit("set", self.strret2, llen)
            elif ty == "f64":
                self.emit("call", "rt_str_from_f64")
                self.emit("mov", self.strret2, "RET2")
                self.emit("mov", "R0", "RET")
            return "str"
        if name == "int":
            entry = self.spill
            ty = self.expr_type(args[0])
            self.gen_expr(args[0])
            self.spill = entry
            if ty == "str":
                self.emit("mov", "A0", "R0")
                self.emit("mov", "A1", self.strret2)
                self.emit("call", "rt_parse_int")
            elif ty == "f64":
                bad = self.uniq() + "b"
                ok = self.uniq() + "k"
                self.emit("fjisnan", "F0", bad)
                self.emit("fset", "F2", self.fconst(9223372036854775808.0))
                self.emit("fabs_f", "F3", "F0")
                self.emit("fj", "F3", "F2", "lt", ok)
                msg, mlen = self.slit("number too large to fit in target type")
                self.emit("addr", "A0", msg)
                self.emit("set", "A1", mlen)
                self.emit("jmp", "rt_panic")
                L_bad = bad
                self.L(L_bad)
                msg2, mlen2 = self.slit("cannot convert `nan` to `int`")
                self.emit("addr", "A0", msg2)
                self.emit("set", "A1", mlen2)
                self.emit("jmp", "rt_panic")
                self.L(ok)
                self.emit("ftoi", "R0", "F0")
            return "int"
        if name == "f64":
            ty = self.expr_type(args[0])
            self.gen_expr(args[0])
            if ty == "int":
                self.emit("itof", "F0", "R0")
            elif ty == "str":
                self.emit("mov", "A0", "R0")
                self.emit("mov", "A1", self.strret2)
                self.emit("call", "rt_parse_f64" if False else "rt_parse_f64")
            return "f64"
        if name == "chr":
            self.gen_expr(args[0])
            self.emit("mov", "A0", "R0")
            self.emit("call", "rt_chr")
            self.emit("mov", self.strret2, "RET2")
            self.emit("mov", "R0", "RET")
            return "str"
        if name == "ord":
            self.gen_expr(args[0])
            self.emit("mov", "A0", "R0")
            self.emit("mov", "A1", self.strret2)
            self.emit("call", "rt_ord")
            self.emit("mov", "R0", "RET")
            return "int"
        if name == "abs":
            ty = self.expr_type(args[0])
            self.gen_expr(args[0])
            if ty == "f64":
                self.emit("fabs_f", "F0", "F0")
            else:
                z = self.uniq() + "z"
                self.emit("cji", "R0", 0, "ge", z)
                self.emit("neg", "R0", "R0")
                self.L(z)
            return ty
        if name in ("sqrt", "floor", "ceil", "round"):
            self.gen_expr(args[0])
            self.emit({"sqrt": "fsqrt", "floor": "ffloor",
                       "ceil": "fceil", "round": "fround"}[name], "F0", "F0")
            return "f64"
        if name == "substr":
            entry = self.spill
            self.gen_expr(args[0])
            sb = self.spill_alloc(2)
            self.stslot("R0", sb)
            self.stslot(self.strret2, sb + 1)
            self.spill = sb + 2
            self.gen_expr(args[1])
            self.emit("mov", "A2", "R0")
            self.gen_expr(args[2])
            self.emit("mov", "A3", "R0")
            self.ldslot("A0", sb)
            self.ldslot("A1", sb + 1)
            self.spill = entry
            self.emit("call", "rt_substr")
            self.emit("mov", self.strret2, "RET2")
            self.emit("mov", "R0", "RET")
            return "str"
        if name == "exit":
            self.gen_expr(args[0])
            self.emit("mov", "A0", "R0")
            self.emit("call", "rt_exit")
            return "nil"
        if name == "fatal":
            self.gen_expr(args[0])
            self.emit("mov", "A1", self.strret2)
            self.emit("mov", "A0", "R0")
            self.emit("call", "rt_fatal")
            return "nil"
        if name == "range":
            raise NativeError("`range` is only allowed in `for` loops", ln)

        mangled = name
        if name in self.gen_fns:
            targs = n[5] if len(n) > 5 else []
            if not targs:
                raise NativeError("native backend: type inference at generic "
                                  "call sites is not supported yet; give "
                                  "explicit type arguments to `%s`" % name, ln)
            key = (name, tuple(targs))
            if key not in self.ginst:
                raise NativeError("native backend: generic call `%s` was not "
                                  "monomorphized" % name, ln)
            mangled = self.ginst[key]
        if mangled in self.fns:
            ptypes, ret = self.fns[mangled]
            if len(args) != len(ptypes):
                raise NativeError("native backend: `%s` takes %d arguments but "
                                  "%d were given" % (name, len(ptypes),
                                                     len(args)), ln)
            for a, pt in zip(args, ptypes):
                if is_fn_type(pt):
                    at = self.expr_type(a)
                    if at != pt:
                        raise NativeError("native backend: cannot pass `%s` "
                                          "where `%s` is expected" % (at, pt),
                                          ln)
            return self.emit_user_call("fn_" + mangled, None, ret, args)
        if f[0] == "var":
            v = self.lookup(name)
            if v is not None and is_fn_type(v[1]):
                fps = fn_params_of(v[1])
                if len(args) != len(fps):
                    raise NativeError("native backend: the function in `%s` "
                                      "takes %d arguments but %d were given"
                                      % (name, len(fps), len(args)), ln)
                return self.emit_user_call(None, f, fn_ret_of(v[1]), args)
        raise NativeError("native backend: `%s` is not supported yet" % name,
                          ln)

    def emit_user_call(self, label, fnode, ret, args):
        entry = self.spill
        caddr = -1
        if label is None:
            self.gen_expr(fnode)
            caddr = self.spill_alloc(1)
            self.stslot("R0", caddr)
        staging = []
        for a in args:
            ty = self.gen_expr(a)
            if ty == "f64":
                base = self.spill_alloc(1)
                self.emit("fstore", "F0", "FREG", 8 * base)
                staging.append(("f", base))
            elif ty == "str":
                base = self.spill_alloc(2)
                self.stslot("R0", base)
                self.stslot(self.strret2, base + 1)
                staging.append(("s", base))
            else:
                base = self.spill_alloc(1)
                self.stslot("R0", base)
                staging.append(("i", base))

        ireg = 0
        freg = 0
        snext = 0
        stack_args = []
        reg_args = []
        for kind, base in staging:
            if kind == "f":
                if freg < len(self.argf):
                    reg_args.append(("f", freg, base))
                    freg += 1
                else:
                    stack_args.append(("f", snext, base))
                    snext += 1
            elif kind == "s":
                if ireg + 1 < self.ni:
                    reg_args.append(("s", ireg, base))
                    ireg += 2
                else:
                    stack_args.append(("s", snext, base))
                    snext += 2
            else:
                if ireg < self.ni:
                    reg_args.append(("i", ireg, base))
                    ireg += 1
                else:
                    stack_args.append(("i", snext, base))
                    snext += 1
        self.spill = entry
        if snext:
            nbytes = ((snext * 8 + 15) // 16) * 16
            self.emit("subsp", nbytes)
            for kind, soff, base in stack_args:
                if kind == "f":
                    self.ldfslot("F7", base)
                    self.emit("fstore", "F7", "SP", soff * 8)
                elif kind == "s":
                    self.ldslot("R8", base)
                    self.emit("store", "R8", "SP", soff * 8)
                    self.ldslot("R8", base + 1)
                    self.emit("store", "R8", "SP", (soff + 1) * 8)
                else:
                    self.ldslot("R8", base)
                    self.emit("store", "R8", "SP", soff * 8)
        for kind, k, base in reg_args:
            if kind == "f":
                self.ldfslot(self.argf[k], base)
            elif kind == "s":
                self.ldslot(self.argi[k], base)
                self.ldslot(self.argi[k + 1], base + 1)
            else:
                self.ldslot(self.argi[k], base)
        if caddr >= 0:
            self.ldslot("R8", caddr)
            self.emit("load", "ENV", "R8", 8)
            self.emit("load", "R8", "R8", 0)
            self.emit("callr", "R8")
        else:
            self.emit("call", label)
        if snext:
            nbytes = ((snext * 8 + 15) // 16) * 16
            self.emit("addsp", nbytes)
        if ret == "f64":
            return "f64"
        if ret == "str":
            self.emit("mov", self.strret2, "RET2")
            self.emit("mov", "R0", "RET")
            return "str"
        self.emit("mov", "R0", "RET")
        return ret

    def gen_stmt(self, n, top=False):
        tag = n[0]
        if tag == "forpair":
            self.gen_forpair(n)
            return
        if tag == "let":
            ty = self.expr_type(n[3])
            idx = self.declare(n[1], ty)
            self.gen_expr(n[3])
            if ty == "f64":
                self.stfslot("F0", idx)
            elif ty == "str":
                self.stslot("R0", idx)
                self.stslot(self.strret2, idx + 1)
            else:
                self.stslot("R0", idx)
            return
        if tag == "assign":
            if n[1][0] == "index":
                bt = self.expr_type(n[1][1])
                if bt == "dict":
                    entry = self.spill
                    self.gen_expr(n[1][1])
                    sb = self.spill_alloc(2)
                    self.stslot("R0", sb)
                    self.spill = sb + 2
                    self.gen_expr(n[1][2])
                    self.stslot("R0", sb + 1)
                    self.gen_expr(n[2])
                    self.emit("mov", "A2", "R0")
                    self.ldslot("A1", sb + 1)
                    self.ldslot("A0", sb)
                    self.spill = entry
                    self.emit("call", "rt_dict_set")
                    return
                if bt != "list":
                    raise NativeError("native backend: indexed assignment is "
                                      "only supported on `list[int]` and "
                                      "`dict[int, int]` here")
                entry = self.spill
                self.gen_expr(n[1][1])
                sb = self.spill_alloc(2)
                self.stslot("R0", sb)
                self.spill = sb + 2
                self.gen_expr(n[1][2])
                self.stslot("R0", sb + 1)
                self.gen_expr(n[2])
                self.emit("mov", "A2", "R0")
                self.ldslot("A1", sb + 1)
                self.ldslot("A0", sb)
                self.spill = entry
                self.emit("call", "rt_list_set")
                return
            v = self.lookup(n[1][1])
            if v is None:
                raise NativeError("undefined variable `%s`" % n[1][1])
            idx, ty, isg = v
            if idx in self.capcells:
                self.gen_expr(n[2])
                self.ldslot("R8", idx)
                if ty == "f64":
                    self.emit("fgpr", "R0", "F0")
                    self.emit("store", "R0", "R8", 0)
                elif ty == "str":
                    self.emit("store", "R0", "R8", 0)
                    self.emit("store", self.strret2, "R8", 8)
                else:
                    self.emit("store", "R0", "R8", 0)
                return
            self.gen_expr(n[2])
            if isg:
                self.emit("addr", "R8", "mnd_g")
                if ty == "f64":
                    self.emit("fstore", "F0", "R8", idx)
                elif ty == "str":
                    self.emit("store", "R0", "R8", idx)
                    self.emit("store", self.strret2, "R8", idx + 8)
                else:
                    self.emit("store", "R0", "R8", idx)
                return
            if ty == "f64":
                self.stfslot("F0", idx)
            elif ty == "str":
                self.stslot("R0", idx)
                self.stslot(self.strret2, idx + 1)
            else:
                self.stslot("R0", idx)
            return
        if tag == "expr":
            self.gen_expr(n[1])
            return
        if tag == "return":
            if n[1] is not None:
                self.gen_expr(n[1])
            else:
                self.emit("set", "R0", 0)
            self.emit("jmp", self.epilogue)
            return
        if tag == "if":
            end = self.uniq() + "end"
            first = True
            for cond, body in n[1]:
                nxt = self.uniq() + "nx"
                self.gen_expr(cond)
                self.emit("cji", "R0", 0, "e", nxt)
                self.newscope()
                for s in body:
                    self.gen_stmt(s)
                self.endscope()
                self.emit("jmp", end)
                self.L(nxt)
            if n[2] is not None:
                self.newscope()
                for s in n[2]:
                    self.gen_stmt(s)
                self.endscope()
            self.L(end)
            return
        if tag == "while":
            top_l = self.uniq() + "w"
            body_l = self.uniq() + "b"
            end_l = self.uniq() + "e"
            self.L(top_l)
            self.gen_expr(n[1])
            self.emit("cji", "R0", 0, "e", end_l)
            self.loopstack.append((end_l, top_l))
            self.newscope()
            for s in n[2]:
                self.gen_stmt(s)
            self.endscope()
            self.loopstack.pop()
            self.emit("jmp", top_l)
            self.L(end_l)
            return
        if tag == "for":
            self.gen_for(n)
            return
        if tag == "break":
            self.emit("jmp", self.loopstack[-1][0])
            return
        if tag == "continue":
            self.emit("jmp", self.loopstack[-1][1])
            return
        raise NativeError("native backend: unsupported statement `%s`" % tag)

    def gen_forpair(self, n):
        k, v, it, body = n[1], n[2], n[3], n[4]
        ty = self.expr_type(it)
        if ty != "dict":
            ln = n[-1] if isinstance(n[-1], int) else 0
            raise NativeError("native backend: `for (k, v) in` is only "
                              "supported over `dict[int, int]` here", ln)
        self.gen_expr(it)
        sb = self.slot
        self.slot += 3
        self.maxslot = max(self.maxslot, self.slot)
        self.stslot("R0", sb)
        self.ldslot("R0", sb)
        self.emit("load", "R0", "R0", 0)
        self.stslot("R0", sb + 1)
        self.emit("set", "R0", 0)
        self.stslot("R0", sb + 2)
        self.newscope()
        kidx = self.declare(k, "int")
        vidx = self.declare(v, "int")
        cond_l = self.uniq() + "pc"
        body_l = self.uniq() + "pb"
        end_l = self.uniq() + "pe"
        self.L(cond_l)
        self.ldslot("R0", sb + 2)
        self.ldslot("R1", sb + 1)
        self.emit("cj", "R0", "R1", "ge", end_l)
        self.L(body_l)
        self.ldslot("A0", sb)
        self.ldslot("A1", sb + 2)
        self.emit("call", "rt_dict_at")
        self.stslot("RET", kidx)
        self.stslot("RET2", vidx)
        self.loopstack.append((end_l, cond_l))
        for s in body:
            self.gen_stmt(s)
        self.loopstack.pop()
        self.ldslot("R0", sb + 2)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", sb + 2)
        self.emit("jmp", cond_l)
        self.L(end_l)
        self.endscope()

    def gen_for(self, n):
        name, it, body = n[1], n[2], n[3]
        if it[0] == "call" and it[1][0] == "var" and it[1][1] == "range":
            args = it[2]
            self.newscope()
            idx = self.declare(name, "int")

            sb = self.slot
            self.slot += 3
            self.maxslot = max(self.maxslot, self.slot)
            if len(args) == 1:
                self.gen_expr(args[0])
                self.stslot("R0", sb + 1)
                self.emit("set", "R0", 0)
                self.stslot("R0", sb)
                self.emit("set", "R0", 1)
                self.stslot("R0", sb + 2)
            elif len(args) == 2:
                self.gen_expr(args[0])
                self.stslot("R0", sb)
                self.gen_expr(args[1])
                self.stslot("R0", sb + 1)
                self.emit("set", "R0", 1)
                self.stslot("R0", sb + 2)
            else:
                self.gen_expr(args[0])
                self.stslot("R0", sb)
                self.gen_expr(args[1])
                self.stslot("R0", sb + 1)
                self.gen_expr(args[2])
                self.stslot("R0", sb + 2)
                z = self.uniq() + "z"
                self.ldslot("R0", sb + 2)
                self.emit("cji", "R0", 0, "ne", z)
                msg, mlen = self.slit("range() arg 3 must not be zero")
                self.emit("addr", "A0", msg)
                self.emit("set", "A1", mlen)
                self.emit("jmp", "rt_panic")
                self.L(z)
            self.emit("set", "R0", 0)

            self.ldslot("R0", sb)
            self.stslot("R0", idx)
            cond_l = self.uniq() + "fc"
            body_l = self.uniq() + "fb"
            end_l = self.uniq() + "fe"
            self.L(cond_l)
            self.ldslot("R0", idx)
            self.ldslot("R1", sb + 1)
            self.ldslot("R2", sb + 2)
            sld = self.uniq() + "s"
            self.emit("cji", "R2", 0, "le", sld)
            self.emit("cj", "R0", "R1", "ge", end_l)
            self.emit("jmp", body_l)
            self.L(sld)
            self.emit("cj", "R0", "R1", "le", end_l)
            self.L(body_l)
            self.loopstack.append((end_l, cond_l))
            for s in body:
                self.gen_stmt(s)
            self.loopstack.pop()
            self.ldslot("R0", idx)
            self.ldslot("R1", sb + 2)
            self.emit("add", "R0", "R0", "R1")
            self.stslot("R0", idx)
            self.emit("jmp", cond_l)
            self.L(end_l)
            self.endscope()
            return

        ty = self.expr_type(it)
        if ty == "dict":
            self.gen_expr(it)
            sb = self.slot
            self.slot += 3
            self.maxslot = max(self.maxslot, self.slot)
            self.stslot("R0", sb)
            self.ldslot("R0", sb)
            self.emit("load", "R0", "R0", 0)
            self.stslot("R0", sb + 1)
            self.emit("set", "R0", 0)
            self.stslot("R0", sb + 2)
            self.newscope()
            idx = self.declare(name, "int")
            cond_l = self.uniq() + "dc"
            body_l = self.uniq() + "db"
            end_l = self.uniq() + "de"
            self.L(cond_l)
            self.ldslot("R0", sb + 2)
            self.ldslot("R1", sb + 1)
            self.emit("cj", "R0", "R1", "ge", end_l)
            self.L(body_l)
            self.ldslot("A0", sb)
            self.ldslot("A1", sb + 2)
            self.emit("call", "rt_dict_at")
            self.stslot("RET", idx)
            self.loopstack.append((end_l, cond_l))
            for s in body:
                self.gen_stmt(s)
            self.loopstack.pop()
            self.ldslot("R0", sb + 2)
            self.emit("add", "R0", "R0", 1)
            self.stslot("R0", sb + 2)
            self.emit("jmp", cond_l)
            self.L(end_l)
            self.endscope()
            return
        if ty == "list" or ty.startswith("list["):
            elem = ty[5:-1] if ty.startswith("list[") else "int"
            self.gen_expr(it)
            sb = self.slot
            self.slot += 3
            self.maxslot = max(self.maxslot, self.slot)
            self.stslot("R0", sb)
            self.ldslot("R0", sb)
            self.emit("load", "R0", "R0", 0)
            self.stslot("R0", sb + 1)
            self.emit("set", "R0", 0)
            self.stslot("R0", sb + 2)
            self.newscope()
            idx = self.declare(name, elem)
            cond_l = self.uniq() + "lc"
            body_l = self.uniq() + "lb"
            end_l = self.uniq() + "le"
            self.L(cond_l)
            self.ldslot("R0", sb + 2)
            self.ldslot("R1", sb + 1)
            self.emit("cj", "R0", "R1", "ge", end_l)
            self.L(body_l)
            self.ldslot("A0", sb)
            self.ldslot("A1", sb + 2)
            self.emit("call", "rt_list_get")
            self.stslot("RET", idx)
            self.loopstack.append((end_l, cond_l))
            for s in body:
                self.gen_stmt(s)
            self.loopstack.pop()
            self.ldslot("R0", sb + 2)
            self.emit("add", "R0", "R0", 1)
            self.stslot("R0", sb + 2)
            self.emit("jmp", cond_l)
            self.L(end_l)
            self.endscope()
            return
        if ty != "str":
            raise NativeError("native backend: `for` over `str` and "
                              "`list[int]` only (use range() for numbers)")
        self.gen_expr(it)
        sb = self.slot
        self.slot += 3
        self.maxslot = max(self.maxslot, self.slot)
        self.stslot("R0", sb)
        self.stslot(self.strret2, sb + 1)
        self.emit("set", "R0", 0)
        self.stslot("R0", sb + 2)
        self.newscope()
        idx = self.declare(name, "str")
        cond_l = self.uniq() + "sc"
        body_l = self.uniq() + "sb"
        end_l = self.uniq() + "se"
        self.L(cond_l)
        self.ldslot("R0", sb + 2)
        self.ldslot("R1", sb + 1)
        self.emit("cj", "R0", "R1", "ge", end_l)
        self.L(body_l)
        self.ldslot("A0", sb)
        self.ldslot("A1", sb + 1)
        self.ldslot("A2", sb + 2)
        self.emit("call", "rt_str_index")
        self.stslot("RET", idx)
        self.stslot("RET2", idx + 1)
        self.loopstack.append((end_l, cond_l))
        for s in body:
            self.gen_stmt(s)
        self.loopstack.pop()
        self.ldslot("R0", sb + 2)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", sb + 2)
        self.emit("jmp", cond_l)
        self.L(end_l)
        self.endscope()

    def plan_params(self, params, ptypes):
        pro = []
        ii = 0
        fi = 0
        sn = 0
        for p, pt in zip(params, ptypes):
            idx = self.declare(p[0], pt)
            if pt == "f64":
                if fi < len(self.argf):
                    pro.append(("f", idx, fi, -1))
                    fi += 1
                else:
                    pro.append(("f", idx, -1, sn))
                    sn += 1
            elif pt == "str":
                if ii + 1 < self.ni:
                    pro.append(("s", idx, ii, -1))
                    ii += 2
                else:
                    pro.append(("s", idx, -1, sn))
                    sn += 2
            else:
                if ii < self.ni:
                    pro.append(("i", idx, ii, -1))
                    ii += 1
                else:
                    pro.append(("i", idx, -1, sn))
                    sn += 1
        return pro

    def emit_param_copies(self, pro, fbytes):
        base = fbytes if self.wasm else fbytes + 16
        for kind, idx, k, so in pro:
            if so >= 0:
                if kind == "f":
                    self.emit("fload", "F7", "FREG", base + 8 * so)
                    self.emit("fstore", "F7", "FREG", 8 * idx)
                elif kind == "s":
                    self.emit("load", "R8", "FREG", base + 8 * so)
                    self.stslot("R8", idx)
                    self.emit("load", "R8", "FREG", base + 8 * (so + 1))
                    self.stslot("R8", idx + 1)
                else:
                    self.emit("load", "R8", "FREG", base + 8 * so)
                    self.stslot("R8", idx)
            elif kind == "f":
                self.emit("fstore", self.argf[k], "FREG", 8 * idx)
            elif kind == "s":
                self.stslot(self.argi[k], idx)
                self.stslot(self.argi[k + 1], idx + 1)
            else:
                self.stslot(self.argi[k], idx)

    def gen_fn(self, n):
        name, params, body = n[1], n[2], n[4]
        ptypes = self.fns[name][0]

        saved_ops = self.ops
        self.ops = []
        self.slot = 0
        self.maxslot = 0
        self.spill = 0
        self.maxspill = 0
        self.capcells = {}
        self.newscope()
        pro = self.plan_params(params, ptypes)
        self.epilogue = self.uniq() + "ep"
        for s in body:
            self.gen_stmt(s)
        self.emit("set", "R0", 0)
        self.L(self.epilogue)
        self.endscope()
        body_ops = self.ops
        fbytes = self.frame_bytes()

        self.ops = saved_ops
        self.L("fn_" + name)
        self.emit_prologue(fbytes)
        self.emit_param_copies(pro, fbytes)
        for op in body_ops:
            self.ops.append(op)
        self.emit_epilogue(fbytes)

    def frame_bytes(self):
        frame_slots = self.maxslot + self.maxspill + 2
        return (frame_slots * 8 + 15) // 16 * 16

    def emit_prologue(self, fbytes):
        if self.arch == "x86-64":
            self.emit("push_rbp")
            self.emit("subsp", fbytes)
            self.emit("mov", "FREG", "SP")
        else:
            self.emit("subsp", fbytes + 16)
            self.emit("mov", "FREG", "SP")
            self.emit("store_lr", fbytes)

    def emit_epilogue(self, fbytes):
        if self.arch == "x86-64":
            self.emit("mov", "SP", "FREG")
            self.emit("addsp", fbytes)
            self.emit("pop_rbp")
            self.emit("ret")
        else:
            self.emit("load_lr", fbytes)
            self.emit("mov", "SP", "FREG")
            self.emit("addsp", fbytes + 16)
            self.emit("ret")

    def need_walk_stmts(self, stmts, bound, out, skip):
        for s in stmts:
            self.need_walk_stmt(s, bound, out, skip)

    def need_walk_stmt(self, s, bound, out, skip):
        t = s[0]
        if t == "let" or t == "const":
            self.need_walk_expr(s[3], bound, out, skip)
            out.add(s[1])
        elif t == "assign":
            if s[1][0] != "var":
                self.need_walk_expr(s[1], bound, out, skip)
            self.need_walk_expr(s[2], bound, out, skip)
        elif t == "expr":
            self.need_walk_expr(s[1], bound, out, skip)
        elif t == "return":
            if s[1] is not None:
                self.need_walk_expr(s[1], bound, out, skip)
        elif t == "if":
            for cond, body in s[1]:
                self.need_walk_expr(cond, bound, out, skip)
                self.need_walk_stmts(body, set(bound), out, skip)
            if s[2] is not None:
                self.need_walk_stmts(s[2], set(bound), out, skip)
        elif t == "while":
            self.need_walk_expr(s[1], bound, out, skip)
            self.need_walk_stmts(s[2], set(bound), out, skip)
        elif t == "for":
            self.need_walk_expr(s[2], bound, out, skip)
            b2 = set(bound)
            b2.add(s[1])
            self.need_walk_stmts(s[3], b2, out, skip)
        elif t == "forpair":
            self.need_walk_expr(s[3], bound, out, skip)
            b3 = set(bound)
            b3.add(s[1])
            b3.add(s[2])
            self.need_walk_stmts(s[4], b3, out, skip)

    def need_walk_expr(self, e, bound, out, skip):
        t = e[0]
        if t == "var":
            if e[1] not in bound and e[1] not in skip:
                out.add(e[1])
        elif t == "bin":
            self.need_walk_expr(e[2], bound, out, skip)
            self.need_walk_expr(e[3], bound, out, skip)
        elif t == "un":
            self.need_walk_expr(e[2], bound, out, skip)
        elif t == "question":
            self.need_walk_expr(e[1], bound, out, skip)
        elif t == "call":
            self.need_walk_expr(e[1], bound, out, skip)
            for a in e[2]:
                self.need_walk_expr(a, bound, out, skip)
        elif t == "index":
            self.need_walk_expr(e[1], bound, out, skip)
            self.need_walk_expr(e[2], bound, out, skip)
        elif t == "field":
            self.need_walk_expr(e[1], bound, out, skip)
        elif t == "list":
            for x in e[1]:
                self.need_walk_expr(x, bound, out, skip)
        elif t == "dict":
            for kv in e[1]:
                self.need_walk_expr(kv[0], bound, out, skip)
                self.need_walk_expr(kv[1], bound, out, skip)
        elif t == "fnexpr":
            inner = set(bound)
            for p in e[1]:
                inner.add(p[0])
            self.need_walk_stmts(e[3], inner, out, skip)

    def lam_node(self, n):
        key = id(n)
        if key in self._lamreg:
            return self._lamreg[key]
        ln = n[4] if len(n) > 4 and isinstance(n[4], int) else 0
        ptypes = [self.type_of_ann(p[1], ln) for p in n[1]]
        ret = self.type_of_ann(n[2], ln)
        muts = []
        for cn in (n[6] if len(n) > 6 else []):
            if cn not in muts:
                muts.append(cn)
        bound = set(p[0] for p in n[1])
        need = set()
        self.need_walk_stmts(n[3], bound, need, set(muts))
        caps = []
        for cn in muts:
            v = self.lookup(cn)
            if v is None:
                raise NativeError("native backend: cannot capture `%s`: it is "
                                  "not a local variable" % cn, ln)
            if v[2]:
                raise NativeError("native backend: `%s` is a global and cannot "
                                  "be mutably captured" % cn, ln)
            caps.append((cn, "m", v[1]))
        for nm in sorted(need):
            if nm in muts:
                continue
            v = self.lookup(nm)
            if v is None or v[2]:
                continue
            caps.append((nm, "v", v[1]))
        name = "lam_%d" % self._lam_n
        self._lam_n += 1
        lam = (name, n[1], ptypes, ret, n[3], caps, fn_sig(ptypes, ret))
        self.lams.append(lam)
        self._lamreg[key] = lam
        return lam

    def gate_fnexpr(self, n):
        ln = n[4] if len(n) > 4 and isinstance(n[4], int) else 0
        ptypes = [self.type_of_ann(p[1], ln) for p in n[1]]
        self.type_of_ann(n[2], ln)
        muts = []
        for cn in (n[6] if len(n) > 6 else []):
            if cn not in muts:
                muts.append(cn)
        bound = set(p[0] for p in n[1])
        need = set()
        self.need_walk_stmts(n[3], bound, need, set(muts))
        self.newscope()
        for p, pt in zip(n[1], ptypes):
            self.scopes[-1][p[0]] = (0, pt, False)
        for cn in muts:
            v = self.lookup(cn)
            if v is None:
                raise NativeError("native backend: cannot capture `%s`: it is "
                                  "not a local variable" % cn, ln)
            if v[2]:
                raise NativeError("native backend: `%s` is a global and cannot "
                                  "be mutably captured" % cn, ln)
            self.scopes[-1][cn] = (0, v[1], False)
        for nm in sorted(need):
            if nm in muts:
                continue
            v = self.lookup(nm)
            if v is None or v[2]:
                continue
            self.scopes[-1][nm] = (0, v[1], False)
        for s in n[3]:
            self.gate(s)
        self.endscope()

    def gen_fnexpr_value(self, n):
        lam = self.lam_node(n)
        entry = self.spill
        envslot = -1
        if lam[5]:
            words = 0
            for _, kind, cty in lam[5]:
                words += 2 if (kind == "v" and cty == "str") else 1
            self.emit("set", "A0", words * 8)
            self.emit("call", "rt_alloc")
            envslot = self.spill_alloc(1)
            self.stslot("RET", envslot)
            self.spill = envslot + 1
            off = 0
            for cname, kind, cty in lam[5]:
                if kind == "m":
                    v = self.lookup(cname)
                    if v[0] in self.capcells:
                        self.ldslot("R0", v[0])
                    else:
                        self.emit("faddr", "R0", 8 * v[0])
                    self.ldslot("R8", envslot)
                    self.emit("store", "R0", "R8", off)
                else:
                    self.gen_expr(["var", cname])
                    if cty == "f64":
                        self.emit("fgpr", "R0", "F0")
                    self.ldslot("R8", envslot)
                    self.emit("store", "R0", "R8", off)
                    if cty == "str":
                        self.emit("store", self.strret2, "R8", off + 8)
                off += 16 if (kind == "v" and cty == "str") else 8
        self.emit("set", "A0", 16)
        self.emit("call", "rt_alloc")
        pslot = self.spill_alloc(1)
        self.stslot("RET", pslot)
        self.spill = pslot + 1
        self.ldslot("R8", pslot)
        self.emit("addr", "R0", "fn_" + lam[0])
        self.emit("store", "R0", "R8", 0)
        if envslot < 0:
            self.emit("set", "R0", 0)
        else:
            self.ldslot("R0", envslot)
        self.emit("store", "R0", "R8", 8)
        self.ldslot("R0", pslot)
        self.spill = entry
        return lam[6]

    def gen_lambda(self, lam):
        name, params, ptypes, body, caps = lam[0], lam[1], lam[2], lam[4], lam[5]
        saved_ops = self.ops
        self.ops = []
        self.slot = 0
        self.maxslot = 0
        self.spill = 0
        self.maxspill = 0
        self.capcells = {}
        self.newscope()
        pro = self.plan_params(params, ptypes)
        cells = []
        off = 0
        for cname, kind, cty in caps:
            cs = self.slot
            self.slot += 1
            self.maxslot = max(self.maxslot, self.slot)
            self.scopes[-1][cname] = (cs, cty, False)
            self.capcells[cs] = cty
            cells.append((cs, off, kind))
            off += 16 if (kind == "v" and cty == "str") else 8
        self.epilogue = self.uniq() + "ep"
        for s in body:
            self.gen_stmt(s)
        self.emit("set", "R0", 0)
        self.L(self.epilogue)
        self.endscope()
        body_ops = self.ops
        fbytes = self.frame_bytes()
        self.ops = saved_ops
        self.L("fn_" + name)
        self.emit_prologue(fbytes)
        self.emit_param_copies(pro, fbytes)
        for cs, coff, ckind in cells:
            if ckind == "m":
                self.emit("load", "R0", "ENV", coff)
            else:
                self.emit("mov", "R0", "ENV")
                if coff:
                    self.emit("add", "R0", "R0", coff)
            self.stslot("R0", cs)
        for op in body_ops:
            self.ops.append(op)
        self.emit_epilogue(fbytes)
        self.capcells = {}

    def map_filter_type(self, name, args, ln):
        if len(args) != 2:
            raise NativeError("%s() takes exactly 2 arguments" % name, ln)
        lt = self.expr_type(args[0])
        if lt != "list" and not lt.startswith("list["):
            raise NativeError("native backend: `%s` expects a list as its "
                              "first argument" % name, ln)
        ft = self.expr_type(args[1])
        if not is_fn_type(ft):
            raise NativeError("native backend: `%s` expects a function as "
                              "its second argument" % name, ln)
        fps = fn_params_of(ft)
        if len(fps) != 1:
            raise NativeError("native backend: `%s` expects a function of "
                              "one argument" % name, ln)
        fret = fn_ret_of(ft)
        if name == "filter":
            if fret != "bool":
                raise NativeError("native backend: `filter` expects a "
                                  "function returning `bool`", ln)
            return lt
        if fret not in ("int", "bool"):
            raise NativeError("native backend: `map` to element type `%s` is "
                              "not supported yet" % fret, ln)
        return "list[bool]" if fret == "bool" else "list"

    def gen_map_call(self, name, args, ln):
        ty = self.map_filter_type(name, args, ln)
        entry = self.spill
        self.gen_expr(args[0])
        lslot = self.spill_alloc(1)
        self.stslot("R0", lslot)
        self.spill = lslot + 1
        self.gen_expr(args[1])
        pslot = self.spill_alloc(1)
        self.stslot("R0", pslot)
        self.spill = pslot + 1
        self.emit("set", "A0", 0)
        self.emit("call", "rt_list_new")
        oslot = self.spill_alloc(1)
        self.stslot("RET", oslot)
        self.spill = oslot + 1
        islot = self.spill_alloc(1)
        self.emit("set", "R0", 0)
        self.stslot("R0", islot)
        self.spill = islot + 1
        rslot = self.spill_alloc(1)
        self.spill = rslot + 1
        reslot = self.spill_alloc(1)
        self.spill = reslot + 1
        ltop = self.uniq() + "ml"
        lskip = self.uniq() + "ms"
        lend = self.uniq() + "me"
        self.L(ltop)
        self.ldslot("R0", lslot)
        self.emit("load", "R0", "R0", 0)
        self.ldslot("R1", islot)
        self.emit("cj", "R1", "R0", "ge", lend)
        self.ldslot("A0", lslot)
        self.ldslot("A1", islot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.stslot("R0", rslot)
        self.ldslot("A0", rslot)
        self.ldslot("R8", pslot)
        self.emit("load", "ENV", "R8", 8)
        self.emit("load", "R8", "R8", 0)
        self.emit("callr", "R8")
        self.emit("mov", "R0", "RET")
        self.stslot("R0", reslot)
        if name == "filter":
            self.emit("cji", "R0", 0, "e", lskip)
        self.ldslot("A0", oslot)
        if name == "map":
            self.ldslot("A1", reslot)
        else:
            self.ldslot("A1", rslot)
        self.emit("call", "rt_list_push")
        self.emit("mov", "R0", "RET")
        self.stslot("R0", oslot)
        self.L(lskip)
        self.ldslot("R0", islot)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", islot)
        self.emit("jmp", ltop)
        self.L(lend)
        self.ldslot("R0", oslot)
        self.spill = entry
        return ty

    def gen_sort_call(self, args, ln):
        ty = self.expr_type(args[0])
        if ty != "list":
            raise NativeError("native backend: sort() of a list of `%s` is "
                              "not supported by the machine backend yet; use "
                              "the C backend (`mandela build`)" % ty, ln)
        entry = self.spill
        self.gen_expr(args[0])
        lslot = self.spill_alloc(1)
        self.stslot("R0", lslot)
        self.spill = lslot + 1
        self.emit("set", "A0", 0)
        self.emit("call", "rt_list_new")
        oslot = self.spill_alloc(1)
        self.stslot("RET", oslot)
        self.spill = oslot + 1
        islot = self.spill_alloc(1)
        self.emit("set", "R0", 0)
        self.stslot("R0", islot)
        nslot = self.spill_alloc(1)
        self.ldslot("R0", lslot)
        self.emit("load", "R0", "R0", 0)
        self.stslot("R0", nslot)
        jslot = self.spill_alloc(1)
        kslot = self.spill_alloc(1)
        self.spill = kslot + 1
        ctop = self.uniq() + "sl"
        cend = self.uniq() + "se"
        stop = self.uniq() + "sf"
        skey = self.uniq() + "sk"
        splace = self.uniq() + "sp"
        send = self.uniq() + "sd"
        self.L(ctop)
        self.ldslot("R0", islot)
        self.ldslot("R1", nslot)
        self.emit("cj", "R0", "R1", "ge", cend)
        self.ldslot("A0", lslot)
        self.ldslot("A1", islot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.ldslot("A0", oslot)
        self.emit("mov", "A1", "R0")
        self.emit("call", "rt_list_push")
        self.emit("mov", "R0", "RET")
        self.stslot("R0", oslot)
        self.ldslot("R0", islot)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", islot)
        self.emit("jmp", ctop)
        self.L(cend)
        self.emit("set", "R0", 1)
        self.stslot("R0", islot)
        self.L(stop)
        self.ldslot("R0", islot)
        self.ldslot("R1", nslot)
        self.emit("cj", "R0", "R1", "ge", send)
        self.ldslot("A0", oslot)
        self.ldslot("A1", islot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.stslot("R0", kslot)
        self.ldslot("R0", islot)
        self.emit("sub", "R0", "R0", 1)
        self.stslot("R0", jslot)
        self.L(skey)
        self.ldslot("R0", jslot)
        self.emit("cji", "R0", 0, "l", splace)
        self.ldslot("A0", oslot)
        self.ldslot("A1", jslot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.ldslot("R1", kslot)
        self.emit("cj", "R1", "R0", "g", splace)
        self.ldslot("A0", oslot)
        self.ldslot("A1", jslot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.ldslot("A0", oslot)
        self.ldslot("A1", jslot)
        self.emit("add", "A1", "A1", 1)
        self.emit("mov", "A2", "R0")
        self.emit("call", "rt_list_set")
        self.ldslot("R0", jslot)
        self.emit("sub", "R0", "R0", 1)
        self.stslot("R0", jslot)
        self.emit("jmp", skey)
        self.L(splace)
        self.ldslot("A0", oslot)
        self.ldslot("A1", jslot)
        self.emit("add", "A1", "A1", 1)
        self.ldslot("A2", kslot)
        self.emit("call", "rt_list_set")
        self.ldslot("R0", islot)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", islot)
        self.emit("jmp", stop)
        self.L(send)
        self.ldslot("R0", oslot)
        self.spill = entry
        return ty

    def print_bool_list(self, fd):
        entry = self.spill
        lslot = self.spill_alloc(1)
        self.stslot("R0", lslot)
        self.spill = lslot + 1
        islot = self.spill_alloc(1)
        self.emit("set", "R0", 0)
        self.stslot("R0", islot)
        self.spill = islot + 1
        nslot = self.spill_alloc(1)
        self.spill = nslot + 1
        sl_l, ll_l = self.slit("[")
        sl_c, ll_c = self.slit(", ")
        sl_r, ll_r = self.slit("]")
        sl_t, ll_t = self.slit("true")
        sl_f, ll_f = self.slit("false")
        sl_n, ll_n = self.slit("\n")
        ltop = self.uniq() + "bl"
        lnc = self.uniq() + "bc"
        lwr = self.uniq() + "bw"
        lisf = self.uniq() + "bf"
        lend = self.uniq() + "be"
        self.emit("set", "A0", fd)
        self.emit("addr", "A1", sl_l)
        self.emit("set", "A2", ll_l)
        self.emit("call", "rt_write")
        self.ldslot("R0", lslot)
        self.emit("load", "R0", "R0", 0)
        self.stslot("R0", nslot)
        self.L(ltop)
        self.ldslot("R0", nslot)
        self.ldslot("R1", islot)
        self.emit("cj", "R1", "R0", "ge", lend)
        self.ldslot("R1", islot)
        self.emit("cji", "R1", 0, "e", lnc)
        self.emit("set", "A0", fd)
        self.emit("addr", "A1", sl_c)
        self.emit("set", "A2", ll_c)
        self.emit("call", "rt_write")
        self.L(lnc)
        self.ldslot("A0", lslot)
        self.ldslot("A1", islot)
        self.emit("call", "rt_list_get")
        self.emit("mov", "R0", "RET")
        self.emit("set", "A0", fd)
        self.emit("cji", "R0", 0, "e", lisf)
        self.emit("addr", "A1", sl_t)
        self.emit("set", "A2", ll_t)
        self.emit("jmp", lwr)
        self.L(lisf)
        self.emit("addr", "A1", sl_f)
        self.emit("set", "A2", ll_f)
        self.L(lwr)
        self.emit("call", "rt_write")
        self.ldslot("R0", islot)
        self.emit("add", "R0", "R0", 1)
        self.stslot("R0", islot)
        self.emit("jmp", ltop)
        self.L(lend)
        self.emit("set", "A0", fd)
        self.emit("addr", "A1", sl_r)
        self.emit("set", "A2", ll_r)
        self.emit("call", "rt_write")
        self.emit("set", "A0", fd)
        self.emit("addr", "A1", sl_n)
        self.emit("set", "A2", ll_n)
        self.emit("call", "rt_write")
        self.spill = entry

    def infer_reject(self, t):
        if t == "" or t == "nil":
            return True
        if t == "list" or t.startswith("list[") or t.startswith("ptr["):
            return True
        if t == "dict" or t.startswith("dict["):
            return True
        return False

    def infer_gen_targs(self, name, ats):
        tps, ptypes, _, node = self.gen_fns[name]
        raw = node[7] if len(node) > 7 else []
        bound = ["" for _ in tps]
        for i in range(min(len(ats), len(ptypes))):
            at = ats[i]
            if self.infer_reject(at):
                continue
            for k in range(len(tps)):
                if ptypes[i] == tps[k] and (k >= len(raw) or ":" not in raw[k]):
                    if bound[k] == "":
                        bound[k] = at
                    elif bound[k] != at:
                        return None
        for k in range(len(tps)):
            if bound[k] == "":
                return None
        return bound

    def infer_call_targs(self, n, name):
        try:
            ats = [self.expr_type(a) for a in n[2]]
        except NativeError:
            return None
        it = self.infer_gen_targs(name, ats)
        if it is None:
            return None
        if len(n) > 5:
            n[5] = it
        else:
            n.append(it)
        if self.seed_out is not None:
            self.seed_out.append((name, it))
        return it

    def monomorphize(self, items):
        seeds = []
        saved_scopes = self.scopes
        self.scopes = [{}]
        self.seeding = True
        try:
            self.seed_out = seeds
            for it in items:
                if it[0] == "def":
                    if it[1] not in self.gen_fns:
                        self.newscope()
                        for p in it[2]:
                            try:
                                pt = self.type_of_ann(p[1], 0)
                            except NativeError:
                                pt = ""
                            if pt:
                                self.scopes[-1][p[0]] = (0, pt, False)
                        self.walk_stmts(it[4], seeds)
                        self.endscope()
                else:
                    self.walk_stmt(it, seeds)
            queue = []
            seen = set()
            for name, targs in seeds:
                key = (name, tuple(targs))
                if key not in seen:
                    seen.add(key)
                    queue.append(key)
            used = set(self.fns)
            used |= set(self.gen_fns)
            while queue:
                name, targs = queue.pop(0)
                key = (name, tuple(targs))
                if key in self.ginst:
                    continue
                tps, _, _, node = self.gen_fns[name]
                if len(targs) != len(tps):
                    raise NativeError("native backend: `%s` takes %d type "
                                      "arguments but %d were given"
                                      % (name, len(tps), len(targs)), node[5])
                self.check_gen_ops(name, node, targs)
                mangled = self.mangle(name, targs, used)
                self.ginst[key] = mangled
                clone = copy.deepcopy(node)
                clone[1] = mangled
                clone[7] = []
                for p in clone[2]:
                    p[1] = type_subst(p[1], tps, targs)
                clone[3] = type_subst(clone[3], tps, targs)
                more = []
                self.seed_out = more
                self.newscope()
                for p in clone[2]:
                    self.scopes[-1][p[0]] = (0, p[1], False)
                self.walk_stmts(clone[4], more, (tps, targs))
                self.endscope()
                self.seed_out = seeds
                self.fns[mangled] = ([p[1] for p in clone[2]], clone[3])
                items.append(clone)
                for cname, ctargs in more:
                    ckey = (cname, tuple(ctargs))
                    if ckey not in seen:
                        seen.add(ckey)
                        queue.append(ckey)
        finally:
            self.seeding = False
            self.seed_out = None
            self.scopes = saved_scopes

    def gen_op_uses(self, stmts, tps, vtypes, out):
        for s in stmts:
            self.gen_op_stmt(s, tps, vtypes, out)

    def gen_op_stmt(self, s, tps, vtypes, out):
        tag = s[0]
        if tag == "let" or tag == "const":
            ann = s[2]
            if ann == "" and isinstance(s[3], list) and len(s[3]) > 0 \
                    and s[3][0] == "var" and vtypes.get(s[3][1]) in tps:
                ann = vtypes[s[3][1]]
            if ann:
                vtypes = dict(vtypes)
                vtypes[s[1]] = ann
            self.gen_op_expr(s[3], tps, vtypes, out)
        elif tag == "assign":
            if s[1][0] == "index":
                self.gen_op_expr(s[1][1], tps, vtypes, out)
                self.gen_op_expr(s[1][2], tps, vtypes, out)
            self.gen_op_expr(s[2], tps, vtypes, out)
        elif tag == "expr":
            self.gen_op_expr(s[1], tps, vtypes, out)
        elif tag == "return":
            if s[1] is not None:
                self.gen_op_expr(s[1], tps, vtypes, out)
        elif tag == "if":
            for cond, body in s[1]:
                self.gen_op_expr(cond, tps, vtypes, out)
                self.gen_op_uses(body, tps, dict(vtypes), out)
            if s[2] is not None:
                self.gen_op_uses(s[2], tps, dict(vtypes), out)
        elif tag == "while":
            self.gen_op_expr(s[1], tps, vtypes, out)
            self.gen_op_uses(s[2], tps, dict(vtypes), out)
        elif tag == "for":
            it = s[2]
            if isinstance(it, list) and len(it) > 0 and it[0] == "var":
                et = vtypes.get(it[1], "")
                if len(et) >= 6 and et[:5] == "list[" and et.endswith("]") \
                        and et[5:-1] in tps:
                    vtypes = dict(vtypes)
                    vtypes[s[1]] = et[5:-1]
            self.gen_op_expr(s[2], tps, vtypes, out)
            self.gen_op_uses(s[3], tps, vtypes, out)
        elif tag == "forpair":
            self.gen_op_expr(s[3], tps, vtypes, out)
            self.gen_op_uses(s[4], tps, dict(vtypes), out)
        elif tag == "defer":
            self.gen_op_expr(s[1], tps, vtypes, out)

    def gen_op_expr(self, n, tps, vtypes, out):
        if not isinstance(n, list) or len(n) == 0:
            return
        tag = n[0]
        if tag == "bin":
            for k in (2, 3):
                if len(n) > k and isinstance(n[k], list) and len(n[k]) > 0 \
                        and n[k][0] == "var" and vtypes.get(n[k][1]) in tps:
                    out.append((vtypes[n[k][1]], n[1]))
            self.gen_op_expr(n[2], tps, vtypes, out)
            self.gen_op_expr(n[3], tps, vtypes, out)
        elif tag == "un":
            self.gen_op_expr(n[2], tps, vtypes, out)
        elif tag == "index":
            self.gen_op_expr(n[1], tps, vtypes, out)
            self.gen_op_expr(n[2], tps, vtypes, out)
        elif tag == "list":
            for el in n[1]:
                self.gen_op_expr(el, tps, vtypes, out)
        elif tag == "dict":
            for pair in n[1]:
                self.gen_op_expr(pair[0], tps, vtypes, out)
                self.gen_op_expr(pair[1], tps, vtypes, out)
        elif tag == "field" or tag == "question":
            self.gen_op_expr(n[1], tps, vtypes, out)
        elif tag == "rng":
            self.gen_op_expr(n[1], tps, vtypes, out)
            self.gen_op_expr(n[2], tps, vtypes, out)
        elif tag == "call":
            self.gen_op_expr(n[1], tps, vtypes, out)
            for a in n[2]:
                self.gen_op_expr(a, tps, vtypes, out)

    def check_gen_ops(self, name, node, targs):
        ftps = node[7] if len(node) > 7 else []
        if len(ftps) == 0:
            return
        nonconst = [tp_name(t) for t in ftps if ":" not in t]
        if len(nonconst) == 0:
            return
        vtypes = {}
        for p in node[2]:
            vtypes[p[0]] = p[1]
        uses = []
        self.gen_op_uses(node[4], nonconst, vtypes, uses)
        opmap = {}
        for tpn, op in uses:
            ops = opmap.setdefault(tpn, [])
            if op not in ops:
                ops.append(op)
        if len(opmap) == 0:
            return
        for i, tpi in enumerate(ftps):
            if ":" in tpi or i >= len(targs):
                continue
            pn = tp_name(tpi)
            if pn not in opmap:
                continue
            for op in opmap[pn]:
                if not gen_targ_supports(op, targs[i]):
                    raise NativeError(
                        "type `%s` does not support operator `%s` "
                        "(used in the body of `%s[%s]`)"
                        % (targs[i], op, name,
                           ",".join(tp_name(t) for t in ftps)), node[5])

    def mangle(self, name, targs, used):
        parts = []
        for t in targs:
            parts.append("".join(c if c.isalnum() else "_" for c in t))
        base = name + "__" + "_".join(parts)
        m = base
        k = 0
        while m in used:
            k += 1
            m = "%s_%d" % (base, k)
        used.add(m)
        return m

    def walk_stmts(self, stmts, out, sub=None):
        for s in stmts:
            self.walk_stmt(s, out, sub)

    def walk_stmt(self, s, out, sub=None):
        tag = s[0]
        if tag == "let" or tag == "const":
            self.walk_expr(s[3], out, sub)
            ty = ""
            if s[2]:
                try:
                    ty = self.type_of_ann(s[2], 0)
                except NativeError:
                    ty = ""
            if ty == "":
                try:
                    ty = self.expr_type(s[3])
                except NativeError:
                    ty = ""
            if ty:
                self.scopes[-1][s[1]] = (0, ty, False)
        elif tag == "assign":
            if s[1][0] == "index":
                self.walk_expr(s[1][1], out, sub)
                self.walk_expr(s[1][2], out, sub)
            self.walk_expr(s[2], out, sub)
        elif tag == "expr":
            self.walk_expr(s[1], out, sub)
        elif tag == "return":
            if s[1] is not None:
                self.walk_expr(s[1], out, sub)
        elif tag == "if":
            for cond, body in s[1]:
                self.walk_expr(cond, out, sub)
                self.newscope()
                self.walk_stmts(body, out, sub)
                self.endscope()
            if s[2] is not None:
                self.newscope()
                self.walk_stmts(s[2], out, sub)
                self.endscope()
        elif tag == "while":
            self.walk_expr(s[1], out, sub)
            self.newscope()
            self.walk_stmts(s[2], out, sub)
            self.endscope()
        elif tag == "for":
            self.walk_expr(s[2], out, sub)
            vt = ""
            it = s[2]
            if it[0] == "call" and it[1][0] == "var" and it[1][1] == "range":
                vt = "int"
            else:
                try:
                    vt = self.expr_type(it)
                except NativeError:
                    vt = ""
                if vt == "dict" or vt == "list":
                    vt = "int"
                elif vt.startswith("list["):
                    vt = vt[5:-1]
            self.newscope()
            if vt:
                self.scopes[-1][s[1]] = (0, vt, False)
            self.walk_stmts(s[3], out, sub)
            self.endscope()
        elif tag == "forpair":
            self.walk_expr(s[3], out, sub)
            self.newscope()
            self.scopes[-1][s[1]] = (0, "int", False)
            self.scopes[-1][s[2]] = (0, "int", False)
            self.walk_stmts(s[4], out, sub)
            self.endscope()

    def walk_expr(self, n, out, sub=None):
        tag = n[0]
        if tag == "call":
            if sub is not None and len(n) > 5 and n[5]:
                n[5] = [type_subst(t, sub[0], sub[1]) for t in n[5]]
            f = n[1]
            if self.seeding and f[0] == "var" and f[1] in self.gen_fns \
                    and not (len(n) > 5 and n[5]):
                try:
                    self.expr_type(n)
                except NativeError:
                    pass
            if f[0] == "var" and len(n) > 5 and n[5] and f[1] in self.gen_fns:
                out.append((f[1], n[5]))
            else:
                self.walk_expr(f, out, sub)
            for a in n[2]:
                self.walk_expr(a, out, sub)
        elif tag == "bin":
            self.walk_expr(n[2], out, sub)
            self.walk_expr(n[3], out, sub)
        elif tag == "un":
            self.walk_expr(n[2], out, sub)
        elif tag == "index":
            self.walk_expr(n[1], out, sub)
            self.walk_expr(n[2], out, sub)
        elif tag == "list":
            for el in n[1]:
                self.walk_expr(el, out, sub)
        elif tag == "dict":
            for pair in n[1]:
                self.walk_expr(pair[0], out, sub)
                self.walk_expr(pair[1], out, sub)
        elif tag == "field" or tag == "question":
            self.walk_expr(n[1], out, sub)
        elif tag == "rng":
            self.walk_expr(n[1], out, sub)
            self.walk_expr(n[2], out, sub)

    def program(self, ast):
        items = ast[1]

        for it in items:
            if it[0] == "extern":
                raise NativeError("native backend: extern functions are not "
                                  "supported yet; build through the C "
                                  "toolchain instead", it[5])

        for it in items:
            if it[0] == "def":
                tps = it[7] if len(it) > 7 else []
                if tps:
                    names = [tp_name(t) for t in tps]
                    for p in it[2]:
                        self.type_of_ann_relaxed(p[1], names, 0)
                    self.type_of_ann_relaxed(it[3], names, 0)
                    self.gen_fns[it[1]] = (names, [p[1] for p in it[2]],
                                           it[3], it)
                else:
                    pts = [self.type_of_ann(p[1], 0) for p in it[2]]
                    self.fns[it[1]] = (pts, self.type_of_ann(it[3], 0))

        self.monomorphize(items)

        saved_scopes = self.scopes
        self.scopes = [{}]
        try:
            for it in items:
                self.gate(it)
        finally:
            self.scopes = saved_scopes

        goff = 0
        for it in items:
            if it[0] == "let":
                ty = self.expr_type(it[3])
                n = 2 if ty == "str" else 1
                self.globals[it[1]] = (goff, ty, True)
                goff += n * 8
        self.gsize = goff

        for it in items:
            if it[0] == "def" and it[1] not in self.gen_fns:
                self.gen_fn(it)

        saved_ops = self.ops
        self.ops = []
        self.slot = 0
        self.maxslot = 0
        self.spill = 0
        self.maxspill = 0
        self.capcells = {}
        self.newscope()
        for it in items:
            if it[0] in ("def", "struct"):
                continue
            if it[0] == "let":
                ty = self.expr_type(it[3])
                goff = self.globals[it[1]][0]
                self.gen_expr(it[3])
                self.emit("addr", "R8", "mnd_g")
                if ty == "f64":
                    self.emit("fstore", "F0", "R8", goff)
                elif ty == "str":
                    self.emit("store", "R0", "R8", goff)
                    self.emit("store", self.strret2, "R8", goff + 8)
                else:
                    self.emit("store", "R0", "R8", goff)
                continue
            self.gen_stmt(it)
        self.emit("set", "R0", 0)
        self.endscope()
        main_ops = self.ops
        fbytes = self.frame_bytes()
        self.ops = saved_ops
        self.L("mandela_main")
        self.emit_prologue(fbytes)
        for op in main_ops:
            self.ops.append(op)
        self.emit_epilogue(fbytes)

        i = 0
        while i < len(self.lams):
            self.gen_lambda(self.lams[i])
            i += 1
        start_ops = [("label", "_start"), ("call", "rt_init")]
        for nm, k in sorted(self.fnpairs.items(), key=lambda kv: kv[1]):
            start_ops.append(("addr", "R8", "fn_" + nm))
            start_ops.append(("addr", "R6", "mnd_fp"))
            start_ops.append(("store", "R8", "R6", 16 * k))
            start_ops.append(("set", "R8", 0))
            start_ops.append(("store", "R8", "R6", 16 * k + 8))
        start_ops.append(("call", "mandela_main"))
        if self.coop:
            start_ops.append(("call", "rt_fiber_drain"))
        start_ops.append(("set", "A0", 0))
        start_ops.append(("call", "rt_exit"))
        self.ops = start_ops + self.ops

TARGETS = {
    "x86_64-linux": "x86-64",
    "x86-64-linux": "x86-64",
    "amd64-linux": "x86-64",
    "x86_64": "x86-64",
    "x86-64": "x86-64",
    "amd64": "x86-64",
    "aarch64-linux": "arm64",
    "arm64-linux": "arm64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "wasm32-wasi": "wasm",
    "wasm32-wasi-preview1": "wasm",
    "wasm32": "wasm",
}

def target_arch(t):
    a = TARGETS.get(t)
    if a is None:
        known = "x86_64-linux, aarch64-linux, wasm32-wasi"
        sys.stderr.write("error: unknown target triple '%s' (supported: "
                         "%s)\n" % (t, known))
        sys.exit(2)
    return a

def main():
    argv = sys.argv[1:]
    src = None
    out = None
    arch = None
    triple = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-o" and i + 1 < len(argv):
            out = argv[i + 1]
            i += 2
        elif a == "--arch" and i + 1 < len(argv):
            arch = argv[i + 1]
            i += 2
        elif a.startswith("--arch="):
            arch = a[7:]
            i += 1
        elif a == "--target" and i + 1 < len(argv):
            triple = argv[i + 1]
            i += 2
        elif a.startswith("--target="):
            triple = a[9:]
            i += 1
        elif a in ("--freestanding", "--minsize", "--static"):
            i += 1
        elif a in ("-h", "--help"):
            usage()
        elif src is None:
            src = a
            i += 1
        else:
            sys.stderr.write("error: unexpected argument '%s'\n" % a)
            usage()
    if src is None:
        usage()
    if triple is not None:
        tarch = target_arch(triple)
        if arch is not None and arch != tarch:
            sys.stderr.write("error: --target %s and --arch %s disagree\n"
                             % (triple, arch))
            sys.exit(2)
        arch = tarch
    if arch is None:
        m = os.uname().machine
        arch = {"x86_64": "x86-64", "aarch64": "arm64"}.get(m)
        if arch is None:
            sys.stderr.write("error: cannot detect architecture; pass "
                             "--target x86_64-linux or "
                             "--target aarch64-linux\n")
            sys.exit(2)
    if arch not in ("x86-64", "arm64", "wasm"):
        sys.stderr.write("error: unknown architecture '%s' (expected "
                         "x86-64, arm64 or wasm)\n" % arch)
        sys.exit(2)
    if out is None:
        out = src[:-4] if src.endswith(".mnd") else src
    if arch == "wasm" and not out.endswith(".wasm"):
        out += ".wasm"
    try:
        with open(src, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("error: cannot open file '%s'\n" % src)
        sys.exit(1)
    try:
        toks = mandela.tokenize(text)
        ast = mandela.Parser(toks).parse()
        mandela.expand_macros(ast[1])
    except mandela.CompileError as e:
        sys.stderr.write("error: %s\n  --> %s:%d:%d\n"
                         % (e.msg, src, e.line, e.col))
        sys.exit(1)
    lw = Lowering("x86-64" if arch == "wasm" else arch)
    lw.wasm = arch == "wasm"
    lw.coop = os.environ.get("MANDELA_SCHED", "") == "coop" \
        and arch != "wasm"
    try:
        lw.program(ast)
    except NativeError as e:
        sys.stderr.write("error: %s\n" % e.msg)
        if e.line:
            sys.stderr.write("  --> %s:%d:0\n" % (src, e.line))
        sys.exit(1)

    rt_ops, rt_ro = mc_rt.gen_runtime(coop=lw.coop)
    ops = rt_ops + lw.ops
    ro = dict(rt_ro)
    ro.update(lw.ro)

    if arch == "wasm":
        blob = mc_wasm.build_wasm(ops, ro, lw.gsize, len(lw.fnpairs))
        with open(out, "wb") as fh:
            fh.write(blob)
        return

    if arch == "x86-64":
        a = mc_x64.Asm()
        for op in ops:
            mc_isa.emit_x64(a, op)
        machine = mc_elf.EM_X86_64
    else:
        a = mc_a64.Asm()
        for op in ops:
            mc_isa.emit_a64(a, op)
        machine = mc_elf.EM_AARCH64

    while len(a.buf) % 8:
        a.byte(0)
    code_end = len(a.buf)
    for lbl in sorted(ro):
        while len(a.buf) % 4:
            a.byte(0)
        a.labels[lbl] = len(a.buf)
        a.buf.extend(ro[lbl])

    if "_start" not in a.labels:
        raise SystemExit("internal: no _start")

    text_base = mc_elf.BASE + 64 + 2 * 56

    rw_vaddr = mc_elf.BASE + ((len(a.buf) + 64 + 2 * 56 + 4095) // 4096) * 4096

    coop_extra = mc_rt.RT_COOP_SIZE if lw.coop else 0
    bss_abs = {"rt_data": rw_vaddr,
               "mnd_g": rw_vaddr + 80 + mc_rt.RT_SCRATCH + coop_extra}
    if lw.fnpairs:
        bss_abs["mnd_fp"] = rw_vaddr + 80 + mc_rt.RT_SCRATCH + coop_extra \
            + lw.gsize
    bss_size = 80 + mc_rt.RT_SCRATCH + coop_extra + lw.gsize \
        + 16 * len(lw.fnpairs)
    a.bss_abs = bss_abs
    a.text_base = text_base
    code = resolve_with_bss(a, arch)

    # v1.41: the source map rides along as a .mndmap section - one record
    # per Mandela function with its code range and definition position.
    fns = []
    for it in ast[1]:
        if it[0] == "def":
            lbl = "fn_" + it[1]
            if lbl in a.labels:
                fns.append((a.labels[lbl], it[1], src, it[5]))
    if "mandela_main" in a.labels:
        fns.append((a.labels["mandela_main"], "<main>", src, 1))
    fns.sort()
    mndmap = bytearray(b"MNDMAP1\x00")
    mndmap += len(fns).to_bytes(4, "little")
    for i, (start, name, fname, line) in enumerate(fns):
        end = fns[i + 1][0] if i + 1 < len(fns) else code_end
        nb = name.encode("utf-8")
        fb = fname.encode("utf-8")
        mndmap += len(nb).to_bytes(4, "little") + nb
        mndmap += len(fb).to_bytes(4, "little") + fb
        mndmap += line.to_bytes(8, "little")
        mndmap += start.to_bytes(8, "little")
        mndmap += end.to_bytes(8, "little")

    elf = mc_elf.build_elf(code, bss_size, a.labels["_start"], machine,
                           mndmap=bytes(mndmap))
    with open(out, "wb") as fh:
        fh.write(elf)
    os.chmod(out, 0o755)

def resolve_with_bss(a, arch):
    buf = a.buf
    for pos, label, kind in a.fixups:
        if label in a.bss_abs:
            target = a.bss_abs[label]
        else:
            if label not in a.labels:
                raise SystemExit("internal: unbound label %s" % label)
            target = a.text_base + a.labels[label]
        if kind == "rel32":
            rel = target - (a.text_base + pos + 4)
            for i in range(4):
                buf[pos + i] = (rel >> (8 * i)) & 0xFF
        elif kind == "abs64":
            for i in range(8):
                buf[pos + i] = (target >> (8 * i)) & 0xFF
        elif kind in ("b", "bcond", "adr"):
            rel = target - (a.text_base + pos)
            insn = int.from_bytes(bytes(buf[pos:pos + 4]), "little")
            if kind == "b":
                assert rel % 4 == 0 and -(1 << 27) <= rel < (1 << 27)
                insn |= ((rel >> 2) & 0x3FFFFFF)
            elif kind == "bcond":
                assert rel % 4 == 0 and -1048576 <= rel < 1048576
                insn |= ((rel >> 2) & 0x7FFFF) << 5
            else:
                assert rel % 4 == 0 and -(1 << 20) <= rel < (1 << 20)
                insn |= ((rel >> 2) & 0x7FFFF) << 5
            buf[pos:pos + 4] = insn.to_bytes(4, "little")
        else:
            raise SystemExit("internal: bad fixup %s" % kind)
    return bytes(buf)

def usage():
    sys.stderr.write(
        "usage: mandela build --backend native <file.mnd> [-o out] "
        "[--target x86_64-linux|aarch64-linux|wasm32-wasi] "
        "[--arch x86-64|arm64|wasm]\n"
        "       the native backend emits freestanding static ELF with "
        "direct syscalls, no libc; wasm32-wasi emits a WASI module\n")
    sys.exit(2)

if __name__ == "__main__":
    main()
