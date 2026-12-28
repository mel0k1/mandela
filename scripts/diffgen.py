#!/usr/bin/env python3
import argparse
import os
import random
import shutil
import subprocess
import sys
import re
import tempfile

MASK = (1 << 64) - 1
SIGN = 1 << 63

INT_POOL = [-9, -3, -1, 0, 1, 2, 3, 5, 7, 12, 40, 100, 255]
F64_POOL = [0.5, 0.1, 1.5, 2.5, 3.25, 7.75, 100.0, 0.25]
STR_ALPHABET = ["mnd", "loop", "seed", "tag", "run", "x", "key", "part"]
KEY_POOL = [1, 2, 3, 5, 8, 13]
MATCH_POOL = [0, 1, 2, 3, 5, 7, 9]

HEADER = """enum Op:
    add
    mul
    less

struct Pt:
    x: int
    y: int

    def total(self) -> int:
        return self.x + self.y

    def scaled(self, k: int) -> int:
        return self.x * k + self.y

    def dot(self, other: Pt) -> int:
        return self.x * other.x + self.y * other.y

    def move_by(mut self, dx: int, dy: int):
        self.x = self.x + dx
        self.y = self.y + dy

def clamp3(n: int, lo: int, hi: int) -> int:
    if n < lo:
        return lo
    if n > hi:
        return hi
    return n

def tag(n: int, t: str) -> str:
    return t + ":" + str(n)

def main():
"""

FOOTER = """
main()
"""

CMP = {
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def wrap(x):
    x &= MASK
    return x - (1 << 64) if x >= SIGN else x


def mdiv(a, b):
    q = abs(a) // abs(b)
    return wrap(q if (a >= 0) == (b >= 0) else -q)


def mmod(a, b):
    return wrap(a - mdiv(a, b) * b)


def render(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        if v and isinstance(v[0], str):
            return "[" + ", ".join('"' + s + '"' for s in v) + "]"
        return "[" + ", ".join(str(x) for x in v) + "]"
    if isinstance(v, dict):
        if v and isinstance(next(iter(v)), str):
            body = ", ".join('"' + k + '": ' + render(x) for k, x in v.items())
        else:
            body = ", ".join(str(k) + ": " + render(x) for k, x in v.items())
        return "{" + body + "}"
    if isinstance(v, tuple) and v and v[0] == "Pt":
        return "Pt { x: " + str(v[1]) + ", y: " + str(v[2]) + " }"
    raise ValueError("unrenderable value")


class Gen:
    def __init__(self, rng):
        self.rng = rng
        self.body = []
        self.expected = []
        self.env = {}
        self.serial = 0

    def fresh(self, hint):
        self.serial += 1
        return hint + str(self.serial)

    def emit(self, depth, text):
        self.body.append("    " * depth + text)

    def pick(self, kind, mutable=None):
        cands = [n for n, (k, v, m) in self.env.items()
                 if k == kind and (mutable is None or m == mutable)]
        return self.rng.choice(cands) if cands else None

    def int_expr(self, depth=0):
        r = self.rng
        opts = ["lit", "var"]
        if depth < 2:
            opts += ["bin", "bin", "len"]
        if "pt" in self.env and depth < 1:
            opts.append("field")
        choice = r.choice(opts)
        if choice == "lit":
            v = r.choice(INT_POOL)
            return str(v), v
        if choice == "var":
            name = self.pick("int")
            if name is None:
                v = r.choice(INT_POOL)
                return str(v), v
            return name, self.env[name][1]
        if choice == "len":
            for kind in ("list_int", "dict_int", "str"):
                name = self.pick(kind)
                if name is not None:
                    return "len(" + name + ")", len(self.env[name][1])
            v = r.choice(INT_POOL)
            return str(v), v
        if choice == "field":
            pt = self.env["pt"][1]
            if r.random() < 0.5:
                return "pt.x", pt[1]
            return "pt.y", pt[2]
        a_t, a_v = self.int_expr(depth + 1)
        b_t, b_v = self.int_expr(depth + 1)
        op = r.choice(["+", "-", "*", "/", "%"])
        if op in ("/", "%") and b_v == 0:
            b_t, b_v = "3", 3
        if op == "+":
            return "(" + a_t + " + " + b_t + ")", wrap(a_v + b_v)
        if op == "-":
            return "(" + a_t + " - " + b_t + ")", wrap(a_v - b_v)
        if op == "*":
            return "(" + a_t + " * " + b_t + ")", wrap(a_v * b_v)
        if op == "/":
            return "(" + a_t + " / " + b_t + ")", mdiv(a_v, b_v)
        return "(" + a_t + " % " + b_t + ")", mmod(a_v, b_v)

    def f64_expr(self, depth=0):
        r = self.rng
        if depth >= 2 or r.random() < 0.4:
            v = r.choice(F64_POOL)
            return repr(v), v
        a_t, a_v = self.f64_expr(depth + 1)
        b_t, b_v = self.f64_expr(depth + 1)
        op = r.choice(["+", "-", "*"])
        if op == "+":
            return "(" + a_t + " + " + b_t + ")", a_v + b_v
        if op == "-":
            return "(" + a_t + " - " + b_t + ")", a_v - b_v
        return "(" + a_t + " * " + b_t + ")", a_v * b_v

    def str_expr(self, depth=0):
        r = self.rng
        opts = ["lit", "cat", "of_int", "helper"]
        if depth < 1:
            opts.append("method")
        choice = r.choice(opts)
        if choice == "lit":
            s = r.choice(STR_ALPHABET)
            return '"' + s + '"', s
        if choice == "cat":
            a_t, a_v = self.str_expr(depth + 1)
            b_t, b_v = self.str_expr(depth + 1)
            return "(" + a_t + " + " + b_t + ")", a_v + b_v
        if choice == "of_int":
            t, v = self.int_expr()
            return "str(" + t + ")", str(v)
        if choice == "helper":
            t, v = self.int_expr()
            s = r.choice(STR_ALPHABET)
            return "tag(" + t + ', "' + s + '")', s + ":" + str(v)
        name = self.pick("str")
        if name is None:
            s = r.choice(STR_ALPHABET)
            return '"' + s + '"', s
        val = self.env[name][1]
        if r.random() < 0.5:
            return name + ".upper()", val.upper()
        return name + ".lower()", val.lower()

    def bool_expr(self, depth=0):
        r = self.rng
        opts = ["cmp_int", "cmp_str", "has"]
        if depth < 1:
            opts += ["and", "or", "not"]
        choice = r.choice(opts)
        if choice == "cmp_int":
            a_t, a_v = self.int_expr()
            b_t, b_v = self.int_expr()
            op = r.choice(["<", ">", "<=", ">=", "==", "!="])
            return "(" + a_t + " " + op + " " + b_t + ")", CMP[op](a_v, b_v)
        if choice == "cmp_str":
            a_t, a_v = self.str_expr()
            b_t, b_v = self.str_expr()
            op = r.choice(["==", "!="])
            return "(" + a_t + " " + op + " " + b_t + ")", CMP[op](a_v, b_v)
        if choice == "has":
            name = self.pick("dict_int")
            if name is None:
                return "(1 < 2)", True
            cur = self.env[name][1]
            key = r.choice(list(cur.keys()) + [r.choice(KEY_POOL)])
            return name + ".has(" + str(key) + ")", key in cur
        if choice in ("and", "or"):
            a_t, a_v = self.bool_expr(depth + 1)
            b_t, b_v = self.bool_expr(depth + 1)
            joiner = " and " if choice == "and" else " or "
            val = (a_v and b_v) if choice == "and" else (a_v or b_v)
            return "(" + a_t + joiner + b_t + ")", val
        a_t, a_v = self.bool_expr(depth + 1)
        return "(not " + a_t + ")", not a_v

    def list_expr(self):
        r = self.rng
        name = self.pick("list_int")
        if name is not None and r.random() < 0.4:
            return name, self.env[name][1]
        vals = [r.choice(INT_POOL) for _ in range(r.randint(1, 4))]
        return "[" + ", ".join(str(v) for v in vals) + "]", vals

    def dict_expr(self):
        r = self.rng
        name = self.pick("dict_int")
        if name is not None and r.random() < 0.4:
            return name, self.env[name][1]
        pairs = {k: r.choice(INT_POOL) for k in r.sample(KEY_POOL, r.randint(1, 3))}
        body = ", ".join(str(k) + ": " + str(v) for k, v in pairs.items())
        return "{" + body + "}", pairs

    def st_let_int(self):
        name = self.fresh("n")
        t, v = self.int_expr()
        self.emit(1, "let " + name + " = " + t)
        self.env[name] = ("int", v, False)

    def st_letmut_int(self):
        name = self.fresh("m")
        t, v = self.int_expr()
        self.emit(1, "let mut " + name + " = " + t)
        self.env[name] = ("int", v, True)

    def st_assign_int(self):
        name = self.pick("int", mutable=True)
        if name is None:
            self.st_letmut_int()
            return
        t, v = self.int_expr()
        self.emit(1, name + " = " + t)
        self.env[name] = ("int", v, True)

    def st_print_int(self):
        t, v = self.int_expr()
        self.emit(1, "print(" + t + ")")
        self.expected.append(render(v))

    def st_print_str(self):
        t, v = self.str_expr()
        self.emit(1, "print(" + t + ")")
        self.expected.append(render(v))

    def st_print_bool(self):
        t, v = self.bool_expr()
        self.emit(1, "print(" + t + ")")
        self.expected.append(render(v))

    def st_print_f64(self):
        t, v = self.f64_expr()
        if self.rng.random() < 0.5:
            self.emit(1, "print(" + t + ")")
        else:
            self.emit(1, "print(str(" + t + "))")
        self.expected.append(render(v))

    def st_print_list(self):
        t, v = self.list_expr()
        self.emit(1, "print(" + t + ")")
        self.expected.append(render(v))

    def st_print_dict(self):
        t, v = self.dict_expr()
        self.emit(1, "print(" + t + ")")
        self.expected.append(render(v))

    def st_let_str(self):
        name = self.fresh("s")
        t, v = self.str_expr()
        self.emit(1, "let " + name + " = " + t)
        self.env[name] = ("str", v, False)

    def st_list_ops(self):
        name = self.fresh("xs")
        t, v = self.list_expr()
        self.emit(1, "let mut " + name + ": list[int] = " + t)
        self.env[name] = ("list_int", v, True)
        for _ in range(self.rng.randint(1, 3)):
            cur = self.env[name][1]
            act = self.rng.choice(["push", "push", "pop", "set", "print"])
            if act == "push":
                x = self.rng.choice(INT_POOL)
                self.emit(1, "push(" + name + ", " + str(x) + ")")
                cur.append(x)
            elif act == "pop" and cur:
                self.emit(1, "pop(" + name + ")")
                cur.pop()
            elif act == "set" and cur:
                idx = self.rng.randrange(len(cur))
                x = self.rng.choice(INT_POOL)
                self.emit(1, name + "[" + str(idx) + "] = " + str(x))
                cur[idx] = x
            elif act == "print":
                self.emit(1, "print(" + name + ")")
                self.expected.append(render(self.env[name][1]))
        if self.env[name][1]:
            self.st_for_list(name)

    def st_for_list(self, name):
        var = self.fresh("x")
        acc = self.fresh("acc")
        self.emit(1, "let mut " + acc + " = 0")
        self.env[acc] = ("int", 0, True)
        self.emit(1, "for " + var + " in " + name + ":")
        self.emit(2, "print(" + var + ")")
        self.emit(2, acc + " = " + acc + " + " + var)
        self.emit(1, "print(" + acc + ")")
        total = 0
        for x in self.env[name][1]:
            self.expected.append(render(x))
            total = wrap(total + x)
        self.expected.append(render(total))
        self.env[acc] = ("int", total, True)

    def st_dict_ops(self):
        name = self.fresh("d")
        t, v = self.dict_expr()
        self.emit(1, "let mut " + name + ": dict[int, int] = " + t)
        self.env[name] = ("dict_int", v, True)
        for _ in range(self.rng.randint(1, 3)):
            cur = self.env[name][1]
            act = self.rng.choice(["ins", "print", "iter", "remove", "pairs"])
            if act == "ins":
                k = self.rng.choice(KEY_POOL)
                x = self.rng.choice(INT_POOL)
                self.emit(1, name + "[" + str(k) + "] = " + str(x))
                cur[k] = x
            elif act == "print":
                self.emit(1, "print(" + name + ")")
                self.expected.append(render(cur))
            elif act == "iter" and cur:
                acc = self.fresh("acc")
                self.emit(1, "let mut " + acc + " = 0")
                self.env[acc] = ("int", 0, True)
                self.emit(1, "for k in " + name + ":")
                self.emit(2, "print(k)")
                self.emit(2, acc + " = " + acc + " + " + name + "[k]")
                self.emit(1, "print(" + acc + ")")
                total = 0
                for k, x in cur.items():
                    self.expected.append(render(k))
                    total = wrap(total + x)
                self.expected.append(render(total))
                self.env[acc] = ("int", total, True)
            elif act == "remove":
                k = self.rng.choice(list(cur.keys()) if cur else KEY_POOL)
                self.emit(1, "print(" + name + ".remove(" + str(k) + "))")
                self.expected.append("true" if k in cur else "false")
                if k in cur:
                    del cur[k]
            elif act == "pairs" and cur:
                self.emit(1, "for (k, v) in " + name + ":")
                self.emit(2, "print(k + v)")
                for k, x in cur.items():
                    self.expected.append(render(wrap(k + x)))

    def st_for_range(self):
        var = self.fresh("i")
        a = self.rng.randint(0, 2)
        b = a + self.rng.randint(1, 4)
        target = self.pick("int", mutable=True)
        mult = self.rng.choice([1, 2, 3, -1])
        if target:
            step = " * " + str(mult) if mult != 1 else ""
            self.emit(1, "for " + var + " in range(" + str(a) + ", " +
                      str(b) + "):")
            self.emit(2, target + " = " + target + " + " + var + step)
            acc = self.env[target][1]
            for i in range(a, b):
                acc = wrap(acc + i * mult)
            self.env[target] = ("int", acc, True)
        else:
            self.emit(1, "for " + var + " in range(" + str(a) + ", " +
                      str(b) + "):")
        kind = self.rng.choice(["i", "tag", "clamp"])
        if kind == "i":
            self.emit(2, "print(" + var + ")")
            self.expected.extend(render(i) for i in range(a, b))
        elif kind == "tag":
            self.emit(2, 'print(tag(' + var + ', "it"))')
            self.expected.extend("it:" + str(i) for i in range(a, b))
        else:
            self.emit(2, "print(clamp3(" + var + ", 0, 2))")
            self.expected.extend(render(min(max(i, 0), 2)) for i in range(a, b))

    def st_while(self):
        target = self.pick("int", mutable=True)
        mult = self.rng.choice([1, 2, -1])
        k = self.rng.choice([1, 2, 3, 5])
        g = self.fresh("g")
        n = self.rng.randint(1, 4)
        self.emit(1, "let mut " + g + " = " + str(n))
        self.env[g] = ("int", n, True)
        self.emit(1, "while " + g + " > 0:")
        self.emit(2, g + " = " + g + " - 1")
        if target:
            self.emit(2, target + " = " + target + " + " + str(k * mult))
        self.emit(2, "print(" + g + ")")
        acc = self.env[target][1] if target else 0
        for j in range(n):
            if target:
                acc = wrap(acc + k * mult)
                self.env[target] = ("int", acc, True)
            self.expected.append(render(n - j - 1))
        self.env[g] = ("int", 0, True)

    def branch_lines(self):
        lines = []
        prints = []
        for _ in range(self.rng.randint(1, 2)):
            name = self.pick("int", mutable=True)
            if name is None or self.rng.random() < 0.6:
                t, v = self.int_expr()
                lines.append("print(" + t + ")")
                prints.append(render(v))
            else:
                t, v = self.int_expr()
                lines.append(name + " = " + t)
                self.env[name] = ("int", v, True)
        return lines, prints

    def st_if(self):
        t, v = self.bool_expr()
        pre = dict(self.env)
        then_lines, then_prints = self.branch_lines()
        post_then = dict(self.env)
        self.env = dict(pre)
        else_lines, else_prints = self.branch_lines()
        post_else = dict(self.env)
        self.env = post_then if v else post_else
        self.emit(1, "if " + t + ":")
        for line in then_lines:
            self.emit(2, line)
        self.emit(1, "else:")
        for line in else_lines:
            self.emit(2, line)
        self.expected.extend(then_prints if v else else_prints)

    def st_match_int(self):
        t, v = self.int_expr()
        hit = v if v in MATCH_POOL else self.rng.choice(MATCH_POOL)
        others = [x for x in MATCH_POOL if x != hit]
        order = self.rng.sample(others, 2)
        order.append(hit)
        self.rng.shuffle(order)
        pre = dict(self.env)
        arms = {}
        for case in order:
            lines, prints = self.branch_lines()
            arms[case] = (lines, prints, dict(self.env))
            self.env = dict(pre)
        dlines, dprints = self.branch_lines()
        default = (dlines, dprints, dict(self.env))
        self.env = dict(pre)
        self.emit(1, "match " + t + ":")
        for case in order:
            self.emit(2, "case " + str(case) + ":")
            for line in arms[case][0]:
                self.emit(3, line)
        self.emit(2, "case _:")
        for line in default[0]:
            self.emit(3, line)
        taken = arms[v] if v in arms else default
        self.env = taken[2]
        self.expected.extend(taken[1])

    def st_enum_match(self):
        name = self.fresh("op")
        variant = self.rng.choice(["add", "mul", "less"])
        self.emit(1, "let " + name + " = Op." + variant)
        res = self.fresh("res")
        self.emit(1, "let mut " + res + " = 0")
        ks = {"add": self.rng.choice([1, 2, 3]),
              "mul": self.rng.choice([2, 3]),
              "less": self.rng.choice([10, 20])}
        self.emit(1, "match " + name + ":")
        for case, k in ks.items():
            self.emit(2, "case Op." + case + ":")
            self.emit(3, res + " = " + res + " + " + str(k))
        self.emit(2, "case _:")
        self.emit(3, res + " = " + res + " + 99")
        self.env[res] = ("int", wrap(ks[variant]), True)
        self.emit(1, "print(" + res + ")")
        self.expected.append(render(self.env[res][1]))

    def st_struct(self):
        if "pt" not in self.env:
            x = self.rng.choice([-3, 1, 4, 11])
            y = self.rng.choice([2, 5, 22])
            self.emit(1, "let pt = Pt { x: " + str(x) + ", y: " + str(y) + " }")
            self.env["pt"] = ("pt", ("Pt", x, y), False)
            return
        act = self.rng.choice(["print", "total", "scaled", "move", "set",
                               "dot"])
        pt = self.env["pt"][1]
        if act == "print":
            self.emit(1, "print(pt)")
            self.expected.append(render(pt))
        elif act == "total":
            self.emit(1, "print(pt.total())")
            self.expected.append(render(wrap(pt[1] + pt[2])))
        elif act == "scaled":
            k = self.rng.choice([2, 3, 5])
            self.emit(1, "print(pt.scaled(" + str(k) + "))")
            self.expected.append(render(wrap(pt[1] * k + pt[2])))
        elif act == "move":
            dx = self.rng.choice([-2, 1, 3, 10])
            dy = self.rng.choice([-1, 2, 4])
            self.emit(1, "let mut pt2 = Pt { x: " + str(pt[1]) + ", y: " +
                      str(pt[2]) + " }")
            self.emit(1, "pt2.move_by(" + str(dx) + ", " + str(dy) + ")")
            self.emit(1, "print(pt2)")
            self.expected.append(render(("Pt", wrap(pt[1] + dx),
                                         wrap(pt[2] + dy))))
        elif act == "set":
            newx = self.rng.choice([-7, 0, 9, 15])
            self.emit(1, "let mut pt3 = Pt { x: " + str(pt[1]) + ", y: " +
                      str(pt[2]) + " }")
            self.emit(1, "pt3.x = " + str(newx))
            self.emit(1, "print(pt3.total())")
            self.expected.append(render(wrap(newx + pt[2])))
        else:
            x2 = self.rng.choice([-1, 3, 8])
            y2 = self.rng.choice([1, 6, 14])
            self.emit(1, "let pt4 = Pt { x: " + str(x2) + ", y: " +
                      str(y2) + " }")
            self.emit(1, "print(pt.dot(pt4))")
            self.expected.append(render(wrap(pt[1] * x2 + pt[2] * y2)))

    def st_closure(self):
        name = self.fresh("f")
        k = self.rng.choice([1, 2, 5, 10])
        arg = self.rng.choice([0, 1, 3, 7, 20])
        if self.rng.random() < 0.5:
            self.emit(1, "let " + name + " = fn(x: int) -> int:")
            self.emit(2, "return x * " + str(k))
            self.emit(1, "print(" + name + "(" + str(arg) + "))")
            self.expected.append(render(arg * k))
        else:
            base = self.fresh("b")
            bv = self.rng.choice([3, 4, 9])
            self.emit(1, "let " + base + " = " + str(bv))
            self.emit(1, "let " + name + " = fn(x: int) -> int:")
            self.emit(2, "return x + " + base)
            self.emit(1, "print(" + name + "(" + str(arg) + "))")
            self.expected.append(render(arg + bv))

    def st_seed_std(self):
        name = self.fresh("seed")
        v = self.rng.choice([42, 99, 1234, -56])
        lo = self.rng.choice([0, -10, 1])
        hi = self.rng.choice([10, 100, 50])
        self.emit(1, "let " + name + " = " + str(v))
        self.emit(1, "print(clamp3(" + name + ", " + str(lo) + ", " +
                  str(hi) + "))")
        self.expected.append(render(min(max(v, lo), hi)))

    def finish(self):
        for n in list(self.env.keys()):
            k, v, m = self.env[n]
            if k not in ("int", "str", "list_int", "dict_int", "pt"):
                continue
            uses = [line for line in self.body
                    if re.search(r"\b" + n + r"\b", line)
                    and not re.match(r"\s*let (mut )?" + n + r"\b", line)]
            if not uses:
                self.emit(1, "print(" + n + ")")
                self.expected.append(render(v))

    def build(self, nstmt):
        self.st_seed_std()
        weights = [
            (self.st_let_int, 3),
            (self.st_letmut_int, 2),
            (self.st_assign_int, 3),
            (self.st_print_int, 3),
            (self.st_print_str, 2),
            (self.st_print_bool, 2),
            (self.st_print_f64, 2),
            (self.st_print_list, 1),
            (self.st_print_dict, 1),
            (self.st_let_str, 2),
            (self.st_list_ops, 2),
            (self.st_dict_ops, 2),
            (self.st_for_range, 2),
            (self.st_while, 1),
            (self.st_if, 2),
            (self.st_match_int, 2),
            (self.st_enum_match, 1),
            (self.st_struct, 2),
            (self.st_closure, 1),
        ]
        pool = [f for f, w in weights for _ in range(w)]
        for _ in range(nstmt):
            self.rng.choice(pool)()
        self.finish()
        text = HEADER + "\n".join(self.body) + FOOTER
        return text, "\n".join(self.expected) + "\n"


def run_engine(mandela_bin, path, native_out):
    r1 = subprocess.run([mandela_bin, "run", path], capture_output=True,
                        text=True, timeout=120)
    if r1.returncode != 0:
        return None, "interp rc=" + str(r1.returncode) + ": " + r1.stderr[:300]
    if r1.stderr:
        return None, "interp stderr: " + r1.stderr[:300]
    r2 = subprocess.run([mandela_bin, "build", path, "-o", native_out],
                        capture_output=True, text=True, timeout=300)
    if r2.returncode != 0:
        return None, "build rc=" + str(r2.returncode) + ": " + r2.stderr[:300]
    r3 = subprocess.run([native_out], capture_output=True, text=True,
                        timeout=120)
    if r3.returncode != 0:
        return None, "native rc=" + str(r3.returncode) + ": " + r3.stderr[:300]
    if r3.stderr:
        return None, "native stderr: " + r3.stderr[:300]
    return (r1.stdout, r3.stdout), None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--stmts", type=int, default=24)
    ap.add_argument("--bin", default=None)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mandela_bin = args.bin or os.path.join(root, "bin", "mandela")
    outdir = args.dir or tempfile.mkdtemp(prefix="diffgen_")
    os.makedirs(outdir, exist_ok=True)

    ok = 0
    fails = []
    for i in range(args.count):
        rng = random.Random(args.seed * 1000003 + i)
        gen = Gen(rng)
        try:
            text, expected = gen.build(args.stmts)
        except Exception as exc:
            fails.append((i, "gen error: " + repr(exc)))
            continue
        path = os.path.join(outdir, "prog_%03d.mnd" % i)
        expath = os.path.join(outdir, "prog_%03d.expected" % i)
        binpath = os.path.join(outdir, "prog_%03d" % i)
        with open(path, "w") as fh:
            fh.write(text)
        with open(expath, "w") as fh:
            fh.write(expected)
        outs, err = run_engine(mandela_bin, path, binpath)
        if outs is None:
            fails.append((i, err))
            continue
        problems = []
        if outs[0] != expected:
            problems.append("interp")
        if outs[1] != expected:
            problems.append("native")
        if problems:
            fails.append((i, "output mismatch (" + ", ".join(problems) +
                          "), artifacts in " + outdir))
        else:
            ok += 1
            if not args.quiet:
                print("ok   prog_%03d" % i)
    print("diffgen: seed=%d count=%d stmts=%d ok=%d fail=%d" %
          (args.seed, args.count, args.stmts, ok, len(fails)))
    for i, msg in fails:
        print("FAIL prog_%03d: %s" % (i, msg))
    if not fails and not args.keep:
        shutil.rmtree(outdir, ignore_errors=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
