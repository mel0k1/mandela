#!/usr/bin/env python3

import struct

import mc_rt

MAGIC = b"\x00asm\x01\x00\x00\x00"

RO_BASE = 64
SCRATCH = 8
RT_DATA_SIZE = 80
STACK_BYTES = 1 << 20
PAGE = 65536
MASK32 = (1 << 32) - 1

I_I32 = 0x7F
I_I64 = 0x7E
I_F64 = 0x7C

R_REGS = ["R%d" % i for i in range(9)]
A_ABI = {"A0": "R4", "A1": "R3", "A2": "R2", "A3": "R1", "A4": "R5",
         "A5": "R6", "RET": "R0", "RET2": "R2", "SYSNO": "R0"}
F_REGS = ["F%d" % i for i in range(8)]

L_ENV = 17
L_FREG = 18
L_STATE = 19
L_SA = 20
L_SB = 21
L_SC = 22
L_SD = 23
L_SE = 24
L_SF = 25
L_SG = 26

LOCALS = [(1, I_I64), (1, I_I32), (1, I_I32), (6, I_I64)]

I64_BIN = {"add": 0x7C, "sub": 0x7D, "mul": 0x7E, "div": 0x7F, "rem": 0x81,
           "and": 0x83, "or": 0x84, "xor": 0x85}
SHIFT_IMM = {"shl": 0x86, "shr": 0x88, "sar": 0x87}
SHIFT_VAR = {"shlv": 0x86, "shrv": 0x88, "sarv": 0x87}
F64_BIN = {"fadd": 0xA0, "fsub": 0xA1, "fmul": 0xA2, "fdiv": 0xA3}
INT_CC = {"e": 0x51, "ne": 0x52, "l": 0x53, "b": 0x54, "g": 0x55, "a": 0x56,
          "le": 0x57, "be": 0x58, "ge": 0x59, "ae": 0x5A}
FLT_CC = {"eq": 0x61, "ne": 0x62, "lt": 0x63, "gt": 0x64, "le": 0x65,
          "ge": 0x66}
ROUND_OPS = {"ffloor": 0x9C, "fceil": 0x9B, "ftrunc": 0x9D}


def i64imm(v):
    v &= (1 << 64) - 1
    if v >= (1 << 63):
        v -= 1 << 64
    return v


def leb_u(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def leb_s(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if (n == 0 and not (b & 0x40)) or (n == -1 and (b & 0x40)):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def section(sid, payload):
    return bytes([sid]) + leb_u(len(payload)) + payload


def wname(s):
    b = s.encode("utf-8")
    return leb_u(len(b)) + b


def is_fn_start(name):
    return not name.startswith(".") and name != "rt_hang"


def split_functions(ops):
    fns = []
    cur = None
    for op in ops:
        if op[0] == "label" and is_fn_start(op[1]):
            cur = {"name": op[1], "ops": []}
            fns.append(cur)
            continue
        if cur is None:
            raise ValueError("ops before the first function label: %r" % (op,))
        cur["ops"].append(op)
    return fns


def fn_cases(fn):
    labels = ["..entry"]
    for op in fn["ops"]:
        if op[0] == "label" and op[1] not in labels:
            labels.append(op[1])
    cases = {lbl: [] for lbl in labels}
    cur = "..entry"
    for op in fn["ops"]:
        if op[0] == "label":
            cur = op[1]
            continue
        cases[cur].append(op)
    return labels, cases


class Emitter:
    def __init__(self, ro_addr, fn_index, fn_base):
        self.ro_addr = ro_addr
        self.fn_index = fn_index
        self.fn_base = fn_base
        self.out = bytearray()
        self.extra = 0
        self.pending_syscall = None
        self.labels = {}
        self.own_labels = set()
        self.case_depth = 0

    def reg(self, name):
        name = A_ABI.get(name, name)
        if name in R_REGS:
            return R_REGS.index(name)
        if name == "ENV":
            return L_ENV
        if name == "FREG":
            return L_FREG
        raise ValueError("unknown register %r" % name)

    def eget(self, buf, name):
        if name == "SP":
            buf.append(0x23)
            buf.append(0x00)
        else:
            buf.append(0x20)
            buf.extend(leb_u(self.reg(name)))

    def eset(self, buf, name):
        if name == "SP":
            buf.append(0x24)
            buf.append(0x00)
        else:
            buf.append(0x21)
            buf.extend(leb_u(self.reg(name)))

    def fget(self, buf, name):
        buf.append(0x20)
        buf.extend(leb_u(9 + F_REGS.index(name)))

    def fset(self, buf, name):
        buf.append(0x21)
        buf.extend(leb_u(9 + F_REGS.index(name)))

    def mem_addr(self, buf, base, off):
        self.eget(buf, base)
        if off:
            buf.append(0x42)
            buf.extend(leb_s(off))
            buf.append(0x7C)
        buf.append(0xA7)

    def cond_int(self, buf, a, b, cc):
        self.eget(buf, a)
        if isinstance(b, int):
            buf.append(0x42)
            buf.extend(leb_s(i64imm(b)))
        else:
            self.eget(buf, b)
        buf.append(INT_CC[cc])

    def cond_flt(self, buf, fa, fb, cc):
        if cc == "eq":
            self.fget(buf, fa)
            self.fget(buf, fb)
            buf.append(0x61)
            self.fget(buf, fa)
            self.fget(buf, fa)
            buf.append(0x61)
            buf.append(0x71)
        elif cc == "ne":
            self.fget(buf, fa)
            self.fget(buf, fb)
            buf.append(0x62)
            self.fget(buf, fa)
            self.fget(buf, fa)
            buf.append(0x62)
            buf.append(0x72)
        else:
            self.fget(buf, fa)
            self.fget(buf, fb)
            buf.append(FLT_CC[cc])

    def br_top(self, case_no):
        self.out.append(0x0C)
        self.out.extend(leb_u(self.case_depth - case_no - 1 + self.extra))

    def cond_jump(self, cond, target_label, case_no):
        self.out.extend(cond)
        self.out.append(0x04)
        self.out.append(0x40)
        self.extra += 1
        self.out.append(0x41)
        self.out.extend(leb_s(self.labels[target_label]))
        self.out.append(0x21)
        self.out.extend(leb_u(L_STATE))
        self.br_top(case_no)
        self.extra -= 1
        self.out.append(0x0B)

    def push_args(self):
        for r in R_REGS:
            self.out.append(0x20)
            self.out.extend(leb_u(R_REGS.index(r)))
        for fi in range(8):
            self.out.append(0x20)
            self.out.extend(leb_u(9 + fi))
        self.out.append(0x20)
        self.out.extend(leb_u(L_ENV))

    def call_fn(self, name):
        idx = self.fn_index[name]
        self.push_args()
        self.out.append(0x10)
        self.out.extend(leb_u(idx))

    def syscall_body(self, case_no):
        name = self.pending_syscall
        self.pending_syscall = None
        o = self.out
        if name == "write":
            self.eget(o, "A0")
            o.append(0xA7)
            o.append(0x41)
            o.extend(leb_s(SCRATCH))
            self.eget(o, "A1")
            o.append(0xA7)
            o.extend(bytes([0x36]) + leb_u(2) + leb_u(0))
            o.append(0x41)
            o.extend(leb_s(SCRATCH))
            self.eget(o, "A2")
            o.append(0xA7)
            o.extend(bytes([0x36]) + leb_u(2) + leb_u(4))
            o.append(0x41)
            o.extend(leb_s(SCRATCH))
            o.extend(bytes([0x41, 0x01]))
            o.append(0x41)
            o.extend(leb_s(SCRATCH + 8))
            self.out.append(0x10)
            o.extend(leb_u(0))
            o.append(0x1A)
            o.append(0x41)
            o.extend(leb_s(SCRATCH + 8))
            o.extend(bytes([0x28]) + leb_u(2) + leb_u(0))
            o.append(0xAD)
            self.eset(o, "RET")
        elif name == "exit":
            self.eget(o, "A0")
            o.append(0xA7)
            self.out.append(0x10)
            o.extend(leb_u(1))
            o.append(0x00)
        elif name == "mmap":
            self.eget(o, "A1")
            o.extend(bytes([0x42]) + leb_s(65535) + b"\x7C")
            o.extend(bytes([0x42]) + leb_s(16) + b"\x87")
            o.append(0xA7)
            o.extend(bytes([0x40, 0x00]))
            o.extend(bytes([0x21]) + leb_u(L_SA))
            o.extend(bytes([0x20]) + leb_u(L_SA))
            o.extend(bytes([0x41]) + leb_s(-1) + b"\x46")
            o.extend(bytes([0x04, 0x7E]))
            self.extra += 1
            o.extend(bytes([0x42]) + leb_s(0))
            o.append(0x05)
            o.extend(bytes([0x20]) + leb_u(L_SA))
            o.append(0xAD)
            o.extend(bytes([0x42]) + leb_s(16) + b"\x86")
            self.extra -= 1
            o.append(0x0B)
            self.eset(o, "RET")
        else:
            raise ValueError("unknown syscall %r" % name)

    def lget(self, idx):
        self.out.extend(bytes([0x20]) + leb_u(idx))

    def lset(self, idx):
        self.out.extend(bytes([0x21]) + leb_u(idx))

    def lconst(self, val):
        self.out.extend(bytes([0x42]) + leb_s(val))

    def mulu128(self, hi, lo, a, b):
        o = self.out
        sb, sc, sd, se, sf, sg = L_SB, L_SC, L_SD, L_SE, L_SF, L_SG
        self.eget(o, a)
        self.lconst(32)
        o.append(0x88)
        self.lset(sb)
        self.eget(o, a)
        self.lconst(MASK32)
        o.append(0x83)
        self.lset(sc)
        self.eget(o, b)
        self.lconst(32)
        o.append(0x88)
        self.lset(sd)
        self.eget(o, b)
        self.lconst(MASK32)
        o.append(0x83)
        self.lset(se)
        self.lget(sc)
        self.lget(se)
        o.append(0x7E)
        self.lset(sf)
        self.lget(sc)
        self.lget(sd)
        o.append(0x7E)
        self.lset(sg)
        self.lget(sb)
        self.lget(se)
        o.append(0x7E)
        self.lset(sc)
        self.lget(sb)
        self.lget(sd)
        o.append(0x7E)
        self.lset(se)
        self.lget(sf)
        self.lconst(32)
        o.append(0x88)
        self.lget(sg)
        self.lconst(MASK32)
        o.append(0x83)
        o.append(0x7C)
        self.lget(sc)
        self.lconst(MASK32)
        o.append(0x83)
        o.append(0x7C)
        self.lset(sb)
        self.lget(se)
        self.lget(sg)
        self.lconst(32)
        o.append(0x88)
        o.append(0x7C)
        self.lget(sc)
        self.lconst(32)
        o.append(0x88)
        o.append(0x7C)
        self.lget(sb)
        self.lconst(32)
        o.append(0x88)
        o.append(0x7C)
        self.eset(o, hi)
        self.eget(o, a)
        self.eget(o, b)
        o.append(0x7E)
        self.eset(o, lo)

    def emit(self, op, case_no):
        k = op[0]
        if k == "label":
            return
        o = self.out
        if k in ("set", "set64"):
            o.append(0x42)
            o.extend(leb_s(i64imm(op[2])))
            self.eset(o, op[1])
        elif k == "mov":
            self.eget(o, op[2])
            self.eset(o, op[1])
        elif k == "addr":
            o.append(0x42)
            o.extend(leb_s(self.ro_addr(op[2])))
            self.eset(o, op[1])
        elif k == "load":
            self.mem_addr(o, op[2], op[3])
            o.extend(bytes([0x29]) + leb_u(3) + leb_u(0))
            self.eset(o, op[1])
        elif k == "store":
            self.mem_addr(o, op[2], op[3])
            self.eget(o, op[1])
            o.extend(bytes([0x37]) + leb_u(3) + leb_u(0))
        elif k == "load8":
            self.mem_addr(o, op[2], op[3])
            o.extend(bytes([0x2D]) + leb_u(0) + leb_u(0))
            o.append(0xAD)
            self.eset(o, op[1])
        elif k == "store8":
            self.mem_addr(o, op[2], op[3])
            self.eget(o, op[1])
            o.append(0xA7)
            o.extend(bytes([0x3A]) + leb_u(0) + leb_u(0))
        elif k in I64_BIN:
            self.eget(o, op[2])
            if isinstance(op[3], int):
                o.append(0x42)
                o.extend(leb_s(i64imm(op[3])))
            else:
                self.eget(o, op[3])
            o.append(I64_BIN[k])
            self.eset(o, op[1])
        elif k in SHIFT_IMM:
            self.eget(o, op[2])
            o.append(0x42)
            o.extend(leb_s(op[3]))
            o.append(SHIFT_IMM[k])
            self.eset(o, op[1])
        elif k in SHIFT_VAR:
            self.eget(o, op[2])
            self.eget(o, op[3])
            o.append(SHIFT_VAR[k])
            self.eset(o, op[1])
        elif k == "neg":
            o.append(0x42)
            o.extend(leb_s(0))
            self.eget(o, op[2])
            o.append(0x7D)
            self.eset(o, op[1])
        elif k == "udivmod":
            self.eget(o, op[3])
            self.eget(o, op[4])
            o.append(0x80)
            self.eset(o, op[1])
            self.eget(o, op[3])
            self.eget(o, op[4])
            o.append(0x82)
            self.eset(o, op[2])
        elif k == "msb":
            o.append(0x42)
            o.extend(leb_s(63))
            self.eget(o, op[2])
            o.append(0x79)
            o.append(0x7D)
            self.eset(o, op[1])
        elif k == "mulu128":
            self.mulu128(op[1], op[2], op[3], op[4])
        elif k in ("cset", "cseti"):
            self.cond_int(o, op[2], op[3], op[4])
            o.append(0xAD)
            self.eset(o, op[1])
        elif k == "jmp":
            target = op[1]
            if target in self.own_labels:
                o.append(0x41)
                o.extend(leb_s(self.labels[target]))
                o.append(0x21)
                o.extend(leb_u(L_STATE))
                self.br_top(case_no)
            else:
                self.call_fn(target)
                o.append(0x00)
        elif k == "cj":
            cond = bytearray()
            self.cond_int(cond, op[1], op[2], op[3])
            self.cond_jump(bytes(cond), op[4], case_no)
        elif k == "cji":
            cond = bytearray()
            self.cond_int(cond, op[1], op[2], op[3])
            self.cond_jump(bytes(cond), op[4], case_no)
        elif k == "tj":
            cond = bytearray()
            self.eget(cond, op[1])
            cond.extend(bytes([0x50, 0x45]))
            self.cond_jump(bytes(cond), op[2], case_no)
        elif k == "call":
            self.call_fn(op[1])
            self.fset(o, "F0")
            self.eset(o, "RET2")
            self.eset(o, "RET")
        elif k == "callr":
            self.push_args()
            self.eget(o, op[1])
            o.append(0xA7)
            o.append(0x41)
            o.extend(leb_s(self.fn_base))
            o.append(0x6B)
            o.append(0x41)
            o.extend(leb_s(3))
            o.append(0x76)
            o.append(0x11)
            o.extend(leb_u(2))
            o.append(0x00)
            self.fset(o, "F0")
            self.eset(o, "RET2")
            self.eset(o, "RET")
        elif k == "faddr":
            self.eget(o, "FREG")
            o.append(0x42)
            o.extend(leb_s(op[2]))
            o.append(0x7C)
            self.eset(o, op[1])
        elif k == "ret":
            self.eget(o, "RET")
            self.eget(o, "RET2")
            self.fget(o, "F0")
            o.append(0x0F)
        elif k == "int3":
            o.append(0x00)
        elif k in ("push_rbp", "pop_rbp", "store_lr", "load_lr"):
            pass
        elif k in ("subsp", "addsp"):
            o.append(0x23)
            o.append(0x00)
            o.append(0x42)
            o.extend(leb_s(op[1]))
            o.append(0x7D if k == "subsp" else 0x7C)
            o.append(0x24)
            o.append(0x00)
        elif k == "spaddr":
            o.append(0x23)
            o.append(0x00)
            if op[2]:
                o.append(0x42)
                o.extend(leb_s(op[2]))
                o.append(0x7C)
            self.eset(o, op[1])
        elif k == "sysno":
            self.pending_syscall = op[1]
        elif k == "syscall":
            self.syscall_body(case_no)
        elif k == "fset":
            o.append(0x42)
            o.extend(leb_s(self.ro_addr(op[2])))
            o.append(0xA7)
            o.extend(bytes([0x2B]) + leb_u(3) + leb_u(0))
            self.fset(o, op[1])
        elif k == "fmov":
            self.fget(o, op[2])
            self.fset(o, op[1])
        elif k == "fload":
            self.mem_addr(o, op[2], op[3])
            o.extend(bytes([0x2B]) + leb_u(3) + leb_u(0))
            self.fset(o, op[1])
        elif k == "fstore":
            self.mem_addr(o, op[2], op[3])
            self.fget(o, op[1])
            o.extend(bytes([0x39]) + leb_u(3) + leb_u(0))
        elif k in F64_BIN:
            self.fget(o, op[2])
            self.fget(o, op[3])
            o.append(F64_BIN[k])
            self.fset(o, op[1])
        elif k in ("fneg", "fneg_f"):
            self.fget(o, op[2])
            o.append(0xBD)
            o.append(0x42)
            o.extend(leb_s(self.ro_addr("fcm_sign")))
            o.append(0xA7)
            o.extend(bytes([0x29]) + leb_u(3) + leb_u(0))
            o.append(0x85)
            o.append(0xBF)
            self.fset(o, op[1])
        elif k in ("fabs", "fabs_f"):
            self.fget(o, op[2])
            o.append(0xBD)
            o.append(0x42)
            o.extend(leb_s(self.ro_addr("fcm_abs")))
            o.append(0xA7)
            o.extend(bytes([0x29]) + leb_u(3) + leb_u(0))
            o.append(0x83)
            o.append(0xBF)
            self.fset(o, op[1])
        elif k in ROUND_OPS:
            self.fget(o, op[2])
            o.append(ROUND_OPS[k])
            self.fset(o, op[1])
        elif k == "fround":
            self.fround(op[1], op[2])
        elif k == "fsqrt":
            self.fget(o, op[2])
            o.append(0x9F)
            self.fset(o, op[1])
        elif k == "ftoi":
            self.fget(o, op[2])
            o.append(0xB0)
            self.eset(o, op[1])
        elif k == "itof":
            self.eget(o, op[2])
            o.append(0xB9)
            self.fset(o, op[1])
        elif k == "fgpr":
            self.fget(o, op[2])
            o.append(0xBD)
            self.eset(o, op[1])
        elif k == "gprf":
            self.eget(o, op[2])
            o.append(0xBF)
            self.fset(o, op[1])
        elif k == "fj":
            cond = bytearray()
            self.cond_flt(cond, op[1], op[2], op[3])
            self.cond_jump(bytes(cond), op[4], case_no)
        elif k == "fcset":
            self.cond_flt(o, op[2], op[3], op[4])
            o.append(0xAD)
            self.eset(o, op[1])
        elif k == "fjisnan":
            cond = bytearray()
            self.fget(cond, op[1])
            self.fget(cond, op[1])
            cond.append(0x62)
            self.cond_jump(bytes(cond), op[2], case_no)
        else:
            raise ValueError("unknown wasm op %r" % (op,))

    def fround(self, d, s):
        o = self.out
        self.fget(o, s)
        o.append(0x9D)
        self.fset(o, d)
        self.fget(o, s)
        self.fget(o, d)
        o.append(0xA1)
        o.append(0x99)
        o.append(0x44)
        o.extend(struct.pack("<d", 0.5))
        o.append(0x66)
        o.extend(bytes([0x04, 0x40]))
        self.extra += 1
        self.fget(o, s)
        o.append(0x44)
        o.extend(struct.pack("<d", 0.0))
        o.append(0x66)
        o.extend(bytes([0x04, 0x40]))
        self.extra += 1
        self.fget(o, d)
        o.append(0x44)
        o.extend(struct.pack("<d", 1.0))
        o.append(0xA0)
        self.fset(o, d)
        o.append(0x05)
        self.fget(o, d)
        o.append(0x44)
        o.extend(struct.pack("<d", -1.0))
        o.append(0xA0)
        self.fset(o, d)
        self.extra -= 1
        o.append(0x0B)
        self.extra -= 1
        o.append(0x0B)


def build_fn_body(fn, ro_addr, fn_index, fn_base):
    labels, cases = fn_cases(fn)
    n = len(labels)
    em = Emitter(ro_addr, fn_index, fn_base)
    em.case_depth = n
    em.own_labels = set(labels)
    em.labels = {lbl: i for i, lbl in enumerate(labels)}
    body = bytearray()
    body.extend(bytes([0x02, 0x40]))
    body.extend(bytes([0x03, 0x40]))
    for _ in range(n):
        body.extend(bytes([0x02, 0x40]))
    body.append(0x20)
    body.extend(leb_u(L_STATE))
    body.append(0x0E)
    body.extend(leb_u(n))
    for i in range(n):
        body.extend(leb_u(i))
    body.extend(leb_u(n))
    for i in range(n):
        body.append(0x0B)
        for op in cases[labels[i]]:
            em.out = bytearray()
            em.emit(op, i)
            body.extend(em.out)
    body.extend(bytes([0x0B, 0x0B, 0x00, 0x0B]))
    return bytes(body)


def encode_fn(body):
    loc = leb_u(len(LOCALS))
    for count, ty in LOCALS:
        loc += leb_u(count) + bytes([ty])
    payload = loc + body
    return leb_u(len(payload)) + payload


def layout(ro, gsize, nfp):
    off = RO_BASE
    ro_off = {}
    for lbl in sorted(ro):
        while off % 8:
            off += 1
        ro_off[lbl] = off
        off += len(ro[lbl])
    while off % 8:
        off += 1
    rt_data = off
    off += RT_DATA_SIZE + mc_rt.RT_SCRATCH
    mnd_g = off
    off += gsize
    mnd_fp = off
    off += 16 * nfp
    stack_top = ((off + 15) // 16) * 16 + STACK_BYTES
    return ro_off, rt_data, mnd_g, mnd_fp, stack_top


def addr_fn_of(ro_off, rt_data, mnd_g, mnd_fp, fn_base, fn_slot):
    def addr(label):
        if label in ro_off:
            return ro_off[label]
        if label == "rt_data":
            return rt_data
        if label == "mnd_g":
            return mnd_g
        if label == "mnd_fp":
            return mnd_fp
        if label in fn_slot:
            return fn_base + 8 * fn_slot[label]
        raise ValueError("addr of non-data label %r" % label)
    return addr


def build_wasm(ops, ro, gsize, nfp):
    ro_off, rt_data, mnd_g, mnd_fp, stack_top = layout(ro, gsize, nfp)
    fns = split_functions(ops)
    fn_slot = {f["name"]: i for i, f in enumerate(fns)}
    fn_base = stack_top
    a_of = addr_fn_of(ro_off, rt_data, mnd_g, mnd_fp, fn_base, fn_slot)
    fn_index = {f["name"]: i + 2 for i, f in enumerate(fns)}
    bodies = []
    for f in fns:
        bodies.append(encode_fn(build_fn_body(f, a_of, fn_index, fn_base)))

    types = bytearray()
    types += leb_u(4)
    types += b"\x60" + leb_u(4) + bytes([I_I32] * 4) + leb_u(1) + bytes([I_I32])
    types += b"\x60" + leb_u(1) + bytes([I_I32]) + leb_u(0)
    types += b"\x60" + leb_u(18) + bytes([I_I64] * 9 + [I_F64] * 8 + [I_I64]) + \
        leb_u(3) + bytes([I_I64, I_I64, I_F64])
    types += b"\x60" + leb_u(0) + leb_u(0)

    imports = bytearray()
    imports += leb_u(2)
    imports += wname("wasi_snapshot_preview1") + wname("fd_write") + \
        b"\x00" + leb_u(0)
    imports += wname("wasi_snapshot_preview1") + wname("proc_exit") + \
        b"\x00" + leb_u(1)

    funcs = bytearray()
    funcs += leb_u(len(fns) + 1)
    for _ in fns:
        funcs += leb_u(2)
    funcs += leb_u(3)

    table = bytearray()
    table += leb_u(1)
    table += b"\x70" + b"\x00" + leb_u(len(fns))

    elems = bytearray()
    elems += leb_u(1)
    elems += b"\x00" + b"\x41" + leb_s(0) + b"\x0B"
    elems += leb_u(len(fns))
    for i in range(len(fns)):
        elems += leb_u(i + 2)

    min_pages = (stack_top + PAGE - 1) // PAGE + 1
    max_pages = min_pages + 1024 + 16
    mem = bytearray()
    mem += leb_u(1)
    mem += bytes([0x01]) + leb_u(min_pages) + leb_u(max_pages)

    glob = bytearray()
    glob += leb_u(1)
    glob += bytes([I_I64, 0x01]) + b"\x42" + leb_s(stack_top) + b"\x0B"

    exports = bytearray()
    exports += leb_u(2)
    exports += wname("memory") + b"\x02" + leb_u(0)
    exports += wname("_start") + b"\x00" + leb_u(len(fns) + 2)

    code = bytearray()
    code += leb_u(len(fns) + 1)
    for b in bodies:
        code += b
    wrapper = bytearray()
    for _ in range(9):
        wrapper += bytes([0x42]) + leb_s(0)
    for _ in range(8):
        wrapper += bytes([0x44]) + struct.pack("<d", 0.0)
    wrapper += bytes([0x42]) + leb_s(0)
    wrapper += bytes([0x10]) + leb_u(fn_index["_start"])
    wrapper += bytes([0x1A, 0x1A, 0x1A])
    wrapper.append(0x0B)
    code += encode_fn(bytes(wrapper))

    data = bytearray()
    data += leb_u(1)
    data += b"\x00" + b"\x41" + leb_s(RO_BASE) + b"\x0B"
    blob = bytearray()
    for lbl in sorted(ro):
        blob += b"\x00" * (ro_off[lbl] - RO_BASE - len(blob))
        blob += ro[lbl]
    data += leb_u(len(blob)) + bytes(blob)

    out = bytearray(MAGIC)
    out += section(1, bytes(types))
    out += section(2, bytes(imports))
    out += section(3, bytes(funcs))
    out += section(4, bytes(table))
    out += section(5, bytes(mem))
    out += section(6, bytes(glob))
    out += section(7, bytes(exports))
    out += section(9, bytes(elems))
    out += section(10, bytes(code))
    out += section(11, bytes(data))
    return bytes(out)
