#!/usr/bin/env python3

import math
import os
import shutil
import subprocess
import sys
import tempfile

import mandela

class Unit:
    def __init__(self, dotted, path, items):
        self.dotted = dotted
        self.path = path
        self.items = items
        self.prefix = dotted.replace(".", "__") + "__" if dotted else ""
        self.submods = {}
        self.binds = {}
        self.pending = []
        self.import_seq = []
        self.fns = []
        self.fn_params = {}
        self.lets = []
        self.structs = []
        self.structmap = {}
        self.namemap = {}

    def export(self, name):
        if name in self.submods:
            return ("module", self.submods[name])
        for it in self.items:
            if it[0] == "enum" and it[1] == name:
                return ("enum", "mnd_def_" + self.prefix + name,
                        [v[1] for v in it[2]], [len(v[2]) for v in it[2]])
        for it in self.items:
            if it[0] == "extern" and it[1] == name:
                return ("extern", it[1], [p[1] for p in it[2]], it[3])
        if name in self.fns:
            return ("fn", "mnd_fn_" + self.prefix + name,
                    self.fn_params.get(name, 0))
        if name in self.lets:
            return ("global", "g_" + self.prefix + name)
        if name in self.structs:
            return ("struct", self.prefix + name)
        b = self.binds.get(name)
        if b is not None:
            return b
        return None

class ModLoader:
    def __init__(self, entry_path):
        self.entry_dir = os.path.dirname(os.path.abspath(entry_path))
        self.units = {}
        self.order = []
        self.loading = []

    def bases(self, importer_dir):
        out = []
        for b in (importer_dir, self.entry_dir):
            if b and b not in out:
                out.append(b)
        vd = os.path.join(self.entry_dir, "vendor")
        if os.path.isdir(vd) and vd not in out:
            out.append(vd)
        return out

    def load_path(self, dotted, importer_dir, line, col):
        rel = dotted.replace(".", "/")
        parts = dotted.split(".")
        for base in self.bases(importer_dir):
            leaf_file = os.path.join(base, rel + ".mnd")
            leaf_pkg = os.path.join(base, rel, "__init__.mnd")
            if os.path.isfile(leaf_file):
                lp = leaf_file
            elif os.path.isfile(leaf_pkg):
                lp = leaf_pkg
            else:
                continue
            leaf = self.load(dotted, lp, line, col)
            seq = [leaf]
            chain = [leaf]
            for i in range(len(parts) - 1, 0, -1):
                prefix = ".".join(parts[:i])
                pdir = os.path.join(base, "/".join(parts[:i]))
                pinit = os.path.join(pdir, "__init__.mnd")
                if os.path.isfile(pinit):
                    pkg = self.load(prefix, pinit, line, col)
                elif os.path.isdir(pdir):
                    key = os.path.realpath(pdir) + "/"
                    pkg = self.units.get(key)
                    if pkg is None:
                        pkg = Unit(prefix, None, [])
                        self.units[key] = pkg
                        self.order.append(pkg)
                else:
                    raise mandela.CompileError("cannot find package `%s`" % prefix,
                                               line, col)
                chain.append(pkg)
                seq.append(pkg)
            for k in range(len(chain) - 1):
                chain[k + 1].submods[parts[len(parts) - k - 1]] = chain[k]
            return chain[-1], leaf, seq
        tried = ", ".join("`%s`" % os.path.join(b, rel + ".mnd")
                          for b in self.bases(importer_dir))
        raise mandela.CompileError("cannot find module `%s` (tried %s)"
                                   % (dotted, tried), line, col)

    def load(self, dotted, path, line, col):
        key = os.path.realpath(path)
        if key in self.loading:
            names = [os.path.basename(p)
                     for p in self.loading[self.loading.index(key):]]
            names.append(os.path.basename(path))
            raise mandela.CompileError("circular import: %s" % " -> ".join(names),
                                       line, col)
        if key in self.units:
            return self.units[key]
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            raise mandela.CompileError("cannot read module file `%s`" % path,
                                       line, col)
        try:
            toks = mandela.tokenize(text)
            items = mandela.Parser(toks).parse()[1]
            mandela.expand_macros(items)
        except mandela.CompileError as e:
            fail("error: %s\n  --> %s:%d:%d" % (e.msg, path, e.line, e.col))
        prev = mandela.CUR_FILE
        mandela.CUR_FILE = path
        unit = Unit(dotted, path, items)
        self.units[key] = unit
        self.loading.append(key)
        try:
            mydir = os.path.dirname(os.path.abspath(path))
            for it in items:
                if it[0] == "import":
                    top, leaf, seq = self.load_path(it[1], mydir, it[3], it[4])
                    unit.import_seq.extend(seq)
                    if it[2]:
                        unit.binds[it[2]] = ("module", leaf)
                    else:
                        unit.binds[it[1].split(".")[0]] = ("module", top)
                elif it[0] == "from":
                    top, leaf, seq = self.load_path(it[1], mydir, it[3], it[4])
                    unit.import_seq.extend(seq)
                    mdir = os.path.dirname(os.path.abspath(leaf.path))
                    for pair in it[2]:
                        name, alias = pair[0], pair[1]
                        sf = os.path.join(mdir, name + ".mnd")
                        sp = os.path.join(mdir, name, "__init__.mnd")
                        sd = os.path.join(mdir, name)
                        if (os.path.isfile(sf) or os.path.isfile(sp)
                                or os.path.isdir(sd)):
                            sub = self.load_path(it[1] + "." + name, mydir,
                                                 it[3], it[4])[1]
                            unit.binds[alias or name] = ("module", sub)
                            continue
                        unit.pending.append((leaf, name, alias, it[3], it[4]))
        finally:
            self.loading.pop()
            mandela.CUR_FILE = prev
        self.order.append(unit)
        return unit

    def load_entry(self, path):
        u = self.load("", path, 1, 1)
        self.entry = u
        return self

def c_str(s):
    raw = s.encode("utf-8")
    out = []
    for byte in raw:
        c = chr(byte)
        if c == '"':
            out.append('\\"')
        elif c == "\\":
            out.append("\\\\")
        elif 0x20 <= byte <= 0x7E:
            out.append(c)
        else:
            out.append("\\%03o" % byte)
    return '"%s"' % "".join(out), len(raw)


def c_str_text(s):
    return c_str(s)[0][1:-1]

RUNTIME_C = r'''/* ---- Mandela runtime (v0.5) ---------------------------------- */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <ctype.h>
#include <math.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <sys/stat.h>
#include <dirent.h>
#include <unistd.h>
#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <malloc.h>
#else
#include <alloca.h>
#include <fcntl.h>
#include <sched.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <netinet/in.h>
#include <netdb.h>
#include <poll.h>
#include <signal.h>
#include <ucontext.h>
#endif

#ifdef _WIN32
typedef SOCKET mnd_sock;
#define MND_SOCK_BAD INVALID_SOCKET
#define MND_SOCK_INT(s) ((int64_t)(intptr_t)(s))
#define MND_INT_SOCK(i) ((mnd_sock)(intptr_t)(i))
#define mnd_sock_close(s) closesocket((s))
#define mnd_send(s, b, n) send((s), (const char *)(b), (int)(n), 0)
#define mnd_recv(s, b, n) recv((s), (char *)(b), (int)(n), 0)
#else
typedef int mnd_sock;
#define MND_SOCK_BAD (-1)
#define MND_SOCK_INT(s) ((int64_t)(s))
#define MND_INT_SOCK(i) ((mnd_sock)(i))
#define mnd_sock_close(s) close((s))
#define mnd_send(s, b, n) send((s), (b), (n), MSG_NOSIGNAL)
#define mnd_recv(s, b, n) recv((s), (b), (n), 0)
#endif

static void mnd_sock_init(void);

typedef struct MndStr MndStr;
typedef struct MndList MndList;
typedef struct MndStruct MndStruct;
typedef struct MndStructDef MndStructDef;
typedef struct MndDict MndDict;
typedef struct MndValue MndValue;
typedef struct MndArena MndArena;
typedef struct MndPtr MndPtr;
typedef struct MndOwn MndOwn;
typedef struct MndMutex MndMutex;
typedef struct MndAtomic MndAtomic;
typedef struct MndThreadRec MndThreadRec;
typedef struct MndFiber MndFiber;
typedef struct MndBytes MndBytes;
typedef struct MndUnion MndUnion;
typedef struct MndAlloc MndAlloc;

typedef MndValue (*MndCfn)(void *env, int64_t n, const MndValue *args);

typedef struct { MndCfn fn; void *env; int64_t nparams; } MndFnPair;

typedef enum { MND_NIL = 0, MND_INT, MND_U64, MND_FLOAT, MND_F32, MND_BOOL, MND_STR, MND_LIST, MND_ARR, MND_SLICE, MND_OWN, MND_STRUCT, MND_DICT, MND_PTR, MND_ARENA, MND_FN, MND_MUTEX, MND_ATOMIC, MND_THREAD, MND_BYTES, MND_UNION, MND_ALLOC } MndTag;

struct MndValue {
    MndTag tag;
    union {
        int64_t i;
        double f;
        int b;
        MndStr *s;
        MndList *l;
        MndStruct *st;
        MndDict *d;
        MndPtr *pt;
        MndArena *ar;
        MndFnPair *fnp;
        MndMutex *mx;
        MndAtomic *at;
        MndThreadRec *th;
        MndBytes *by;
        MndUnion *un;
        MndAlloc *al;
    } u;
};

struct MndStr { int64_t len; char *data; int64_t clen; int64_t hci; int64_t hoff; };
struct MndList { int64_t len; int64_t cap; MndValue *items; };

struct MndArena {
    int freed;
    int64_t total;
    char **chunks;
    int64_t nchunks;
    int64_t ccap;
    char *cur;
    int64_t left;
    int64_t since;
    int64_t gen;
};

struct MndPtr { MndValue *slots; int64_t len; int64_t off; MndArena *owner; int64_t gen; };
/* an owned buffer (v1.33): malloc-backed slots released deterministically
 * by free(); the struct itself stays reachable after the release so the
 * freed flag can trap every later use and every double free */
struct MndOwn { MndValue *slots; int64_t len; int freed; };
struct MndBytes { int64_t len; unsigned char *data; };
/* a user allocator (v1.34): a handle bound to an arena so ptr buffers
 * are carved from the arena the caller owns and released with it */
struct MndAlloc { MndArena *ar; };
/* a union value (v1.34): one member at a time, the active one recorded
 * on the value so reading any other member panics deterministically */
struct MndUnion { const MndStructDef *def; int64_t active; MndValue val; };

static MndValue mnd_ptr_off(MndPtr *p, int64_t d);
static void mnd_ptr_check(MndPtr *p);
static MndValue mnd_deep_copy(MndValue v);

typedef MndValue (*MndMethodFn)(MndValue recv, int64_t n, const MndValue *args);
static MndValue mnd_call_value(MndValue f, const char *name, int64_t n, const MndValue *args);
typedef struct MndMethodEntry { const char *name; MndMethodFn fn; } MndMethodEntry;

struct MndStructDef {
    const char *name;
    int64_t nfields;
    const char *const *field_names;
    int64_t nmethods;
    const MndMethodEntry *methods;
    int is_enum;
    const char *const *variants;
    const int64_t *varieties;
    int64_t nvariants;
    int is_union;
};

struct MndStruct { const MndStructDef *def; MndValue *fields; };

typedef struct { MndValue key; MndValue val; int used; } MndEntry;
struct MndDict {
    int64_t len;   /* live entries */
    int64_t nent;  /* slots used in entries[] (incl. tombstones) */
    int64_t ecap;  /* entries[] capacity */
    int64_t mask;  /* index table size - 1 */
    int32_t *index;
    MndEntry *entries;
};

/* v1.41: Mandela call trace. Generated functions push a frame on entry,
 * refresh the current line before each statement and pop on every return;
 * mnd_panic prints the stack so runtime failures point at Mandela code.
 * The state is thread-local like the arena chain. */
typedef struct { const char *fn; const char *file; long long line; } MndTraceFrame;
static void mnd_trace_enter(const char *fn, const char *file, long long line);
static void mnd_trace_exit(void);
static void mnd_trace_line(long long line);
static void mnd_trace_print(void);

static MndValue mnd_g_args;
static int mnd_coop_wanted(void);
static void mnd_coop_ensure(void);
static void mnd_coop_yield(void);
static void mnd_coop_kill(void);
static MndValue mnd_coop_mono(void);

static void mnd_panic(const char *msg) {
    fprintf(stderr, "panic: %s\n", msg);
    mnd_trace_print();
    mnd_coop_kill();
    exit(101);
}

static __thread MndTraceFrame mnd_trace_frames[256];
static __thread int mnd_trace_depth = 0;

static void mnd_trace_enter(const char *fn, const char *file, long long line) {
    if (mnd_trace_depth < 256) {
        mnd_trace_frames[mnd_trace_depth].fn = fn;
        mnd_trace_frames[mnd_trace_depth].file = file;
        mnd_trace_frames[mnd_trace_depth].line = line;
    }
    mnd_trace_depth++;
}

static void mnd_trace_exit(void) {
    if (mnd_trace_depth > 0) mnd_trace_depth--;
}

static void mnd_trace_line(long long line) {
    if (mnd_trace_depth > 0 && mnd_trace_depth <= 256)
        mnd_trace_frames[mnd_trace_depth - 1].line = line;
}

static void mnd_trace_print(void) {
    int i;
    int top = mnd_trace_depth < 256 ? mnd_trace_depth : 256;
    if (top <= 0) {
        return;
    }
    fprintf(stderr, "stack (most recent first):\n");
    if (mnd_trace_depth > 256) {
        fprintf(stderr, "  ... (%d earlier frames)\n", mnd_trace_depth - 256);
    }
    for (i = top - 1; i >= 0; i--) {
        fprintf(stderr, "  at %s (%s:%lld)\n", mnd_trace_frames[i].fn,
                mnd_trace_frames[i].file, mnd_trace_frames[i].line);
    }
}

/* v1.12: one bump arena for every VM allocation: strings, lists, dicts,
 * struct instances, fn pairs and AST nodes. They are immutable or never
 * freed, so a single malloc per chunk replaces per-object malloc calls;
 * the only exception is the user-facing arena, whose chunks are released
 * by arena_free() and stay on real malloc.
 * v1.25: the chain became thread-local, so every thread bumps its own
 * arena and allocation never races. A child thread's chain is released
 * by join() once its result has been copied out. Values that must
 * outlive any single thread (interned short literals, thread records)
 * allocate from a shared eternal chain guarded by a mutex. */
typedef struct MndChunk MndChunk;
struct MndChunk { MndChunk *next; int64_t used; int64_t cap; char data[]; };
static __thread MndChunk *mnd_chunks = NULL;
static MndChunk *mnd_eternal_chunks = NULL;
static pthread_mutex_t mnd_eternal_mx = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t mnd_litcache_mx = PTHREAD_MUTEX_INITIALIZER;

static void *mnd_alloc_eternal(size_t n) {
    int64_t k = ((int64_t)n + 15) & ~(int64_t)15;
    if (k == 0) k = 16;
    pthread_mutex_lock(&mnd_eternal_mx);
    if (mnd_eternal_chunks == NULL ||
        mnd_eternal_chunks->cap - mnd_eternal_chunks->used < k) {
        int64_t cap = k > 1048576 ? k : 1048576;
        MndChunk *c = (MndChunk *)malloc((size_t)(sizeof(MndChunk) + (size_t)cap));
        if (c == NULL) mnd_panic("out of memory");
        c->next = mnd_eternal_chunks;
        c->used = 0;
        c->cap = cap;
        mnd_eternal_chunks = c;
    }
    void *p = mnd_eternal_chunks->data + mnd_eternal_chunks->used;
    mnd_eternal_chunks->used += k;
    pthread_mutex_unlock(&mnd_eternal_mx);
    return p;
}

static void *mnd_alloc(size_t n) {
    int64_t k = ((int64_t)n + 15) & ~(int64_t)15;
    if (k == 0) k = 16;
    if (mnd_chunks == NULL || mnd_chunks->cap - mnd_chunks->used < k) {
        int64_t cap = k > 1048576 ? k : 1048576;
        MndChunk *c = (MndChunk *)malloc((size_t)(sizeof(MndChunk) + (size_t)cap));
        if (c == NULL) mnd_panic("out of memory");
        c->next = mnd_chunks;
        c->used = 0;
        c->cap = cap;
        mnd_chunks = c;
    }
    void *p = mnd_chunks->data + mnd_chunks->used;
    mnd_chunks->used += k;
    return p;
}

static const char *mnd_type_name(MndValue v) {
    switch (v.tag) {
    case MND_NIL: return "nil";
    case MND_BOOL: return "bool";
    case MND_INT: return "int";
    case MND_U64: return "u64";
    case MND_FLOAT: return "f64";
    case MND_F32: return "f32";
    case MND_STR: return "str";
    case MND_LIST: return "list";
    case MND_ARR: return "array";
    case MND_SLICE: return "slice";
    case MND_OWN: return "own";
    case MND_DICT: return "dict";
    case MND_PTR: return "ptr";
    case MND_ARENA: return "arena";
    case MND_FN: return "fn";
    case MND_MUTEX: return "Mutex";
    case MND_ATOMIC: return "Atomic";
    case MND_THREAD: return "thread";
    case MND_BYTES: return "bytes";
    case MND_STRUCT: return v.u.st->def->name;
    case MND_UNION: return v.u.un->def->name;
    case MND_ALLOC: return "Allocator";
    }
    return "?";
}

static MndValue mnd_nil_v(void) { MndValue v; v.tag = MND_NIL; v.u.i = 0; return v; }
static MndValue mnd_int_v(int64_t i) { MndValue v; v.tag = MND_INT; v.u.i = i; return v; }
static MndValue mnd_u64_v(uint64_t x) { MndValue v; v.tag = MND_U64; v.u.i = (int64_t)x; return v; }
/* fixed-width results are normalized right after the producing op; signed
 * widths keep an in-range signed payload, u64 keeps the raw bit pattern */
static MndValue mnd_w8v(MndValue v) { v.u.i = (int64_t)(int8_t)v.u.i; return v; }
static MndValue mnd_w16v(MndValue v) { v.u.i = (int64_t)(int16_t)v.u.i; return v; }
static MndValue mnd_w32v(MndValue v) { v.u.i = (int64_t)(int32_t)v.u.i; return v; }
static MndValue mnd_wu8v(MndValue v) { v.u.i = (int64_t)(uint8_t)(uint64_t)v.u.i; return v; }
static MndValue mnd_wu16v(MndValue v) { v.u.i = (int64_t)(uint16_t)(uint64_t)v.u.i; return v; }
static MndValue mnd_wu32v(MndValue v) { v.u.i = (int64_t)(uint32_t)(uint64_t)v.u.i; return v; }
static MndValue mnd_f64_v(double d) { MndValue v; v.tag = MND_FLOAT; v.u.f = d; return v; }
static MndValue mnd_bool_v(int b) { MndValue v; v.tag = MND_BOOL; v.u.b = b ? 1 : 0; return v; }
static MndValue mnd_ptr_v(int tag, void *p) { MndValue v; v.tag = (MndTag)tag; v.u.s = p; return v; }
static MndValue mnd_ptr_val(MndPtr *p) { MndValue v; v.tag = MND_PTR; v.u.pt = p; return v; }
static MndValue mnd_arena_v(MndArena *a) { MndValue v; v.tag = MND_ARENA; v.u.ar = a; return v; }
static MndValue mnd_mutex_val(MndMutex *m) { MndValue v; v.tag = MND_MUTEX; v.u.mx = m; return v; }
static MndValue mnd_atomic_val(MndAtomic *a) { MndValue v; v.tag = MND_ATOMIC; v.u.at = a; return v; }
static MndValue mnd_thread_val(MndThreadRec *t) { MndValue v; v.tag = MND_THREAD; v.u.th = t; return v; }
static MndValue mnd_bytes_val(MndBytes *b) { MndValue v; v.tag = MND_BYTES; v.u.by = b; return v; }

static MndValue mnd_fn_val(MndCfn fn, void *env, int64_t nparams) {
    MndFnPair *fp = mnd_alloc(sizeof(MndFnPair));
    fp->fn = fn;
    fp->env = env;
    fp->nparams = nparams;
    MndValue v;
    v.tag = MND_FN;
    v.u.fnp = fp;
    return v;
}

static MndValue *mnd_box(MndValue v) { MndValue *p = (MndValue *)mnd_alloc(sizeof(MndValue)); *p = v; return p; }

static MndValue mnd_enum_lit(const MndStructDef *def, int64_t tag,
                             int64_t n, const MndValue *vals) {
    MndStruct *st = mnd_alloc(sizeof(MndStruct));
    st->def = def;
    st->fields = mnd_alloc(sizeof(MndValue) * (size_t)(def->nfields > 0 ? def->nfields : 1));
    st->fields[0] = mnd_int_v(tag);
    for (int64_t i = 1; i < def->nfields; i++) st->fields[i] = mnd_nil_v();
    for (int64_t j = 0; j < n && j + 1 < def->nfields; j++) st->fields[1 + j] = vals[j];
    MndValue v;
    v.tag = MND_STRUCT;
    v.u.st = st;
    return v;
}

static MndValue mnd_call_value(MndValue f, const char *name, int64_t n,
                               const MndValue *args) {
    if (f.tag != MND_FN) mnd_panic("cannot call a non-function value");
    MndFnPair *fp = f.u.fnp;
    if (n != fp->nparams) {
        char msg[160];
        snprintf(msg, sizeof(msg), "function `%s` takes %lld argument(s) but %lld were given",
                 name, (long long)fp->nparams, (long long)n);
        mnd_panic(msg);
    }
    return fp->fn(fp->env, n, args);
}

static MndStr *mnd_str_new(const char *data, int64_t len) {
    if (len <= 4) {
        /* The cache is shared by every thread and its entries must outlive
         * any single thread's chain, so the whole path runs under a mutex
         * and allocates from the eternal chain. */
        static MndStr *litcache[1024];
        static int litcount = 0;
        uint64_t h = 5381;
        for (int64_t i = 0; i < len; i++) h = h * 33 + (unsigned char)data[i];
        h = h * 33 + (uint64_t)len;
        int64_t slot = (int64_t)(h % 1024);
        pthread_mutex_lock(&mnd_litcache_mx);
        int p;
        for (p = 0; p < 24; p++) {
            MndStr *e = litcache[slot];
            if (e == NULL) break;
            if (e->len == len && memcmp(e->data, data, (size_t)len) == 0) {
                pthread_mutex_unlock(&mnd_litcache_mx);
                return e;
            }
            slot = (slot + 1) % 1024;
        }
        if (litcache[slot] == NULL && litcount < 768) {
            MndStr *s = mnd_alloc_eternal(sizeof(MndStr));
            s->len = len;
            s->data = mnd_alloc_eternal((size_t)len + 1);
            if (len > 0) memcpy(s->data, data, (size_t)len);
            s->data[len] = 0;
            int64_t cl = 0;
            for (int64_t i2 = 0; i2 < len; i2++) {
                if (((unsigned char)data[i2] & 0xC0) != 0x80) cl++;
            }
            s->clen = cl;
            s->hci = 0;
            s->hoff = 0;
            litcache[slot] = s;
            litcount++;
            pthread_mutex_unlock(&mnd_litcache_mx);
            return s;
        }
        pthread_mutex_unlock(&mnd_litcache_mx);
    }
    MndStr *s = mnd_alloc(sizeof(MndStr));
    s->len = len;
    s->data = mnd_alloc((size_t)len + 1);
    if (len > 0) memcpy(s->data, data, (size_t)len);
    s->data[len] = 0;
    /* Char count is computed eagerly at creation: for interned literals it
     * runs once per distinct literal, and it lets ASCII-ness flow through
     * concatenation without any later walk. */
    int64_t cl = 0;
    for (int64_t i2 = 0; i2 < len; i2++) {
        if (((unsigned char)data[i2] & 0xC0) != 0x80) cl++;
    }
    s->clen = cl;
    s->hci = 0;
    s->hoff = 0;
    return s;
}

/* Wraps a NUL-terminated C string into a Mandela string value; NULL maps
 * to nil. The bytes are copied into the string arena because the C-side
 * buffer may be transient. */
static MndValue mnd_str_from_c(const char *z) {
    if (z == NULL) return mnd_nil_v();
    return mnd_ptr_v(MND_STR, mnd_str_new(z, (int64_t)strlen(z)));
}

/* Allocates a string of the given length without copying from a source;
 * the caller fills ->data. mnd_str_new("", n) would memcpy n bytes out of
 * the one-byte empty literal and read past it for large n. */
static MndStr *mnd_str_alloc(int64_t len) {
    MndStr *s = mnd_alloc(sizeof(MndStr));
    s->len = len;
    s->data = mnd_alloc((size_t)len + 1);
    s->data[len] = 0;
    s->clen = -1;
    s->hci = 0;
    s->hoff = 0;
    return s;
}

/* Compile-time literals are a bounded, program-defined set, so they are
 * interned by content: repeated evaluation of the same literal returns one
 * canonical MndStr instead of allocating, and comparisons against token
 * values canonicalized the same way collapse to pointer equality. Strings
 * up to four bytes delegate to mnd_str_new so literals, substr slices and
 * token fragments share the litcache canonical instance. */
static MndValue mnd_str_lit(const char *z, int64_t n) {
    if (n <= 4) return mnd_ptr_v(MND_STR, mnd_str_new(z, n));
    static MndStr *litab[4096];
    static int licount = 0;
    uint64_t h = 5381;
    for (int64_t i = 0; i < n; i++) h = h * 33 + (unsigned char)z[i];
    h = h * 33 + (uint64_t)n;
    int64_t slot = (int64_t)(h % 4096);
    int p;
    for (p = 0; p < 32; p++) {
        MndStr *e = litab[slot];
        if (e == NULL) break;
        if (e->len == n && memcmp(e->data, z, (size_t)n) == 0)
            return mnd_ptr_v(MND_STR, e);
        slot = (slot + 1) % 4096;
    }
    if (litab[slot] == NULL && licount < 3072) {
        MndStr *s = mnd_str_new(z, n);
        litab[slot] = s;
        licount++;
        return mnd_ptr_v(MND_STR, s);
    }
    return mnd_ptr_v(MND_STR, mnd_str_new(z, n));
}

static MndValue mnd_str_v(const char *z) {
    return mnd_ptr_v(MND_STR, mnd_str_new(z, (int64_t)strlen(z)));
}

typedef struct { char *data; int64_t len; int64_t cap; } MndBuf;

static void mnd_buf_need(MndBuf *b, int64_t extra) {
    if (b->len + extra + 1 > b->cap) {
        int64_t nc = b->cap ? b->cap * 2 : 64;
        while (b->len + extra + 1 > nc) nc *= 2;
        char *nd = mnd_alloc((size_t)nc);
        if (b->len > 0) memcpy(nd, b->data, (size_t)b->len);
        b->data = nd;
        b->cap = nc;
    }
}

static void mnd_buf_put(MndBuf *b, const char *s, int64_t n) {
    mnd_buf_need(b, n);
    memcpy(b->data + b->len, s, (size_t)n);
    b->len += n;
}

static void mnd_buf_cstr(MndBuf *b, const char *s) { mnd_buf_put(b, s, (int64_t)strlen(s)); }

static void mnd_buf_i64(MndBuf *b, int64_t x) {
    char tmp[32];
    int n = snprintf(tmp, sizeof(tmp), "%lld", (long long)x);
    mnd_buf_put(b, tmp, n);
}

static void mnd_buf_u64(MndBuf *b, uint64_t x) {
    char tmp[32];
    int n = snprintf(tmp, sizeof(tmp), "%llu", (unsigned long long)x);
    mnd_buf_put(b, tmp, n);
}

/* Formats a double exactly like Python's repr(): the shortest decimal string
 * that round-trips, fixed notation for |x| in [1e-4, 1e16), scientific
 * otherwise, always with a fraction or exponent so the value reads as a
 * float. The bootstrap interpreter prints str(float), so the two backends
 * stay byte-identical. */
static void mnd_buf_f64(MndBuf *b, double v) {
    if (v != v) { mnd_buf_cstr(b, "nan"); return; }
    if (isinf(v)) { mnd_buf_cstr(b, v < 0 ? "-inf" : "inf"); return; }
    char tmp[64];
    int neg = signbit(v) != 0;
    double a = neg ? -v : v;
    int prec;
    for (prec = 1; prec < 17; prec++) {
        snprintf(tmp, sizeof(tmp), "%.*e", prec - 1, a);
        if (strtod(tmp, NULL) == a) break;
    }
    if (prec >= 17) snprintf(tmp, sizeof(tmp), "%.16e", a);
    char digits[40];
    int nd = 0;
    int decpt = 0;
    const char *p;
    for (p = tmp; *p; p++) {
        if (*p == 'e') { decpt = atoi(p + 1) + 1; break; }
        if (*p >= '0' && *p <= '9') digits[nd++] = *p;
    }
    digits[nd] = 0;
    while (nd > 1 && digits[nd - 1] == '0') digits[--nd] = 0;
    char out[80];
    int k = 0;
    if (neg) out[k++] = '-';
    if (decpt <= -4 || decpt > 16) {
        int e = decpt - 1;
        out[k++] = digits[0];
        if (nd > 1) {
            out[k++] = '.';
            memcpy(out + k, digits + 1, (size_t)(nd - 1));
            k += nd - 1;
        }
        out[k++] = 'e';
        if (e < 0) { out[k++] = '-'; e = -e; }
        else out[k++] = '+';
        if (e >= 100) out[k++] = (char)('0' + e / 100);
        out[k++] = (char)('0' + (e / 10) % 10);
        out[k++] = (char)('0' + e % 10);
    } else if (decpt <= 0) {
        out[k++] = '0';
        out[k++] = '.';
        for (int i = 0; i < -decpt; i++) out[k++] = '0';
        memcpy(out + k, digits, (size_t)nd);
        k += nd;
    } else if (decpt >= nd) {
        memcpy(out + k, digits, (size_t)nd);
        k += nd;
        for (int i = 0; i < decpt - nd; i++) out[k++] = '0';
        out[k++] = '.';
        out[k++] = '0';
    } else {
        memcpy(out + k, digits, (size_t)decpt);
        k += decpt;
        out[k++] = '.';
        memcpy(out + k, digits + decpt, (size_t)(nd - decpt));
        k += nd - decpt;
    }
    mnd_buf_put(b, out, k);
}

static char *mnd_buf_z(MndBuf *b) {
    mnd_buf_need(b, 0);
    b->data[b->len] = 0;
    return b->data;
}

static void mnd_format_into(MndBuf *b, MndValue v, int nested);

static void mnd_buf_str_escaped(MndBuf *b, MndStr *s) {
    for (int64_t i = 0; i < s->len; i++) {
        char c = s->data[i];
        if (c == '\\') mnd_buf_put(b, "\\\\", 2);
        else if (c == '"') mnd_buf_put(b, "\\\"", 2);
        else if (c == '\n') mnd_buf_put(b, "\\n", 2);
        else if (c == '\t') mnd_buf_put(b, "\\t", 2);
        else mnd_buf_put(b, &c, 1);
    }
}

static void mnd_format_into(MndBuf *b, MndValue v, int nested) {
    switch (v.tag) {
    case MND_NIL:
        mnd_buf_cstr(b, "nil");
        break;
    case MND_BOOL:
        mnd_buf_cstr(b, v.u.b ? "true" : "false");
        break;
    case MND_INT:
        mnd_buf_i64(b, v.u.i);
        break;
    case MND_U64:
        mnd_buf_u64(b, (uint64_t)v.u.i);
        break;
    case MND_FLOAT:
    case MND_F32:
        mnd_buf_f64(b, v.u.f);
        break;
    case MND_STR:
        if (nested) {
            mnd_buf_put(b, "\"", 1);
            mnd_buf_str_escaped(b, v.u.s);
            mnd_buf_put(b, "\"", 1);
        } else {
            mnd_buf_put(b, v.u.s->data, v.u.s->len);
        }
        break;
    case MND_OWN: {
        MndOwn *o = (MndOwn *)v.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        mnd_buf_put(b, "[", 1);
        for (int64_t i = 0; i < o->len; i++) {
            if (i > 0) mnd_buf_cstr(b, ", ");
            mnd_format_into(b, o->slots[i], 1);
        }
        mnd_buf_put(b, "]", 1);
        break;
    }
    case MND_LIST:
    case MND_ARR:
    case MND_SLICE:
        mnd_buf_put(b, "[", 1);
        for (int64_t i = 0; i < v.u.l->len; i++) {
            if (i > 0) mnd_buf_cstr(b, ", ");
            mnd_format_into(b, v.u.l->items[i], 1);
        }
        mnd_buf_put(b, "]", 1);
        break;
    case MND_STRUCT: {
        if (v.u.st->def->is_enum) {
            int64_t tag = v.u.st->fields[0].u.i;
            mnd_buf_cstr(b, v.u.st->def->name);
            mnd_buf_put(b, ".", 1);
            mnd_buf_cstr(b, v.u.st->def->variants[tag]);
            int64_t ar = v.u.st->def->varieties[tag];
            if (ar > 0) {
                mnd_buf_put(b, "(", 1);
                for (int64_t i = 0; i < ar; i++) {
                    if (i > 0) mnd_buf_cstr(b, ", ");
                    mnd_format_into(b, v.u.st->fields[1 + i], 1);
                }
                mnd_buf_put(b, ")", 1);
            }
            break;
        }
        const MndStructDef *def = v.u.st->def;
        mnd_buf_cstr(b, def->name);
        mnd_buf_cstr(b, " { ");
        for (int64_t i = 0; i < def->nfields; i++) {
            if (i > 0) mnd_buf_cstr(b, ", ");
            mnd_buf_cstr(b, def->field_names[i]);
            mnd_buf_cstr(b, ": ");
            mnd_format_into(b, v.u.st->fields[i], 1);
        }
        mnd_buf_cstr(b, " }");
        break;
    }
    case MND_DICT: {
        mnd_buf_put(b, "{", 1);
        int first = 1;
        for (int64_t i = 0; i < v.u.d->nent; i++) {
            MndEntry *e = &v.u.d->entries[i];
            if (!e->used) continue;
            if (!first) mnd_buf_cstr(b, ", ");
            first = 0;
            mnd_format_into(b, e->key, 1);
            mnd_buf_cstr(b, ": ");
            mnd_format_into(b, e->val, 1);
        }
        mnd_buf_put(b, "}", 1);
        break;
    }
    case MND_PTR:
        mnd_buf_cstr(b, "<ptr>");
        break;
    case MND_UNION: {
        const MndStructDef *udef = v.u.un->def;
        mnd_buf_cstr(b, udef->name);
        mnd_buf_cstr(b, " { ");
        mnd_buf_cstr(b, udef->field_names[v.u.un->active]);
        mnd_buf_cstr(b, ": ");
        mnd_format_into(b, v.u.un->val, 1);
        mnd_buf_cstr(b, " }");
        break;
    }
    case MND_ALLOC:
        mnd_buf_cstr(b, "<allocator>");
        break;
    case MND_ARENA:
        mnd_buf_cstr(b, "<arena>");
        break;
    case MND_FN:
        mnd_buf_cstr(b, "<fn>");
        break;
    case MND_MUTEX:
        mnd_buf_cstr(b, "<mutex>");
        break;
    case MND_ATOMIC:
        mnd_buf_cstr(b, "<atomic>");
        break;
    case MND_THREAD:
        mnd_buf_cstr(b, "<thread>");
        break;
    case MND_BYTES: {
        char tmp[32];
        mnd_buf_cstr(b, "bytes[");
        for (int64_t i = 0; i < v.u.by->len; i++) {
            if (i > 0) mnd_buf_cstr(b, ", ");
            snprintf(tmp, sizeof(tmp), "%d", (int)v.u.by->data[i]);
            mnd_buf_cstr(b, tmp);
        }
        mnd_buf_cstr(b, "]");
        break;
    }
    }
}

static MndStr *mnd_format(MndValue v, int nested) {
    MndBuf b = {NULL, 0, 0};
    mnd_format_into(&b, v, nested);
    return mnd_str_new(b.data ? b.data : "", b.len);
}

/* ---- dict ------------------------------------------------------ */

static uint64_t mnd_hash_mix(uint64_t x) {
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}

static uint64_t mnd_hash(MndValue v) {
    switch (v.tag) {
    case MND_NIL: return 0;
    case MND_BOOL: return mnd_hash_mix((uint64_t)v.u.b);
    case MND_INT: return mnd_hash_mix((uint64_t)v.u.i);
    case MND_U64: return mnd_hash_mix((uint64_t)v.u.i);
    case MND_FLOAT: return 0;   /* float keys are rejected before hashing */
    case MND_STR: {
        uint64_t h = 1469598103934665603ULL;
        for (int64_t i = 0; i < v.u.s->len; i++) {
            h ^= (unsigned char)v.u.s->data[i];
            h *= 1099511628211ULL;
        }
        return h;
    }
    case MND_BYTES: {
        uint64_t h = 1469598103934665603ULL;
        for (int64_t i = 0; i < v.u.by->len; i++) {
            h ^= v.u.by->data[i];
            h *= 1099511628211ULL;
        }
        return h;
    }
    default: return mnd_hash_mix((uint64_t)(uintptr_t)v.u.s);
    }
}

static MndDict *mnd_dict_new(void) {
    MndDict *d = mnd_alloc(sizeof(MndDict));
    d->len = 0;
    d->nent = 0;
    d->ecap = 0;
    d->mask = 7;
    d->index = mnd_alloc(sizeof(int32_t) * 8);
    for (int i = 0; i < 8; i++) d->index[i] = -1;
    d->entries = NULL;
    return d;
}

static int mnd_eq(MndValue a, MndValue b);

static int64_t mnd_dict_find(MndDict *d, MndValue key) {
    uint64_t h = mnd_hash(key);
    int64_t i = (int64_t)(h & (uint64_t)d->mask);
    while (1) {
        int32_t slot = d->index[i];
        if (slot < 0) return -1;
        MndEntry *e = &d->entries[slot];
        if (e->used && mnd_eq(e->key, key)) return slot;
        i = (i + 1) & (int64_t)d->mask;
    }
}

static void mnd_dict_rebuild(MndDict *d) {
    int64_t nsize = (d->mask + 1) * 2;
    int32_t *ni = mnd_alloc(sizeof(int32_t) * (size_t)nsize);
    for (int64_t i = 0; i < nsize; i++) ni[i] = -1;
    d->mask = nsize - 1;
    for (int64_t i = 0; i < d->nent; i++) {
        MndEntry *e = &d->entries[i];
        if (!e->used) continue;
        uint64_t h = mnd_hash(e->key);
        int64_t j = (int64_t)(h & (uint64_t)d->mask);
        while (ni[j] >= 0) j = (j + 1) & (int64_t)d->mask;
        ni[j] = (int32_t)i;
    }
    d->index = ni;
}

static void mnd_dict_set(MndDict *d, MndValue key, MndValue val) {
    if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
        char msg[160];
        snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                 mnd_type_name(key));
        mnd_panic(msg);
    }
    int64_t slot = mnd_dict_find(d, key);
    if (slot >= 0) {
        d->entries[slot].val = val;
        return;
    }
    if (d->nent >= d->ecap) {
        int64_t nc = d->ecap ? d->ecap * 2 : 8;
        MndEntry *ne = mnd_alloc(sizeof(MndEntry) * (size_t)nc);
        for (int64_t i = 0; i < d->nent; i++) ne[i] = d->entries[i];
        d->entries = ne;
        d->ecap = nc;
    }
    d->entries[d->nent].key = key;
    d->entries[d->nent].val = val;
    d->entries[d->nent].used = 1;
    int64_t idx = d->nent;
    d->nent += 1;
    d->len += 1;
    if ((d->nent + 1) * 10 > (d->mask + 1) * 7) mnd_dict_rebuild(d);
    uint64_t h = mnd_hash(key);
    int64_t i = (int64_t)(h & (uint64_t)d->mask);
    while (d->index[i] >= 0 && d->entries[d->index[i]].used)
        i = (i + 1) & (int64_t)d->mask;
    d->index[i] = (int32_t)idx;
}

static MndValue mnd_dict_get(MndDict *d, MndValue key) {
    if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
        char msg[160];
        snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                 mnd_type_name(key));
        mnd_panic(msg);
    }
    int64_t slot = mnd_dict_find(d, key);
    if (slot < 0) {
        MndStr *ks = mnd_format(key, 0);
        MndBuf b = {NULL, 0, 0};
        mnd_buf_cstr(&b, "no key `");
        mnd_buf_put(&b, ks->data, ks->len);
        mnd_buf_cstr(&b, "` in dict");
        mnd_panic(mnd_buf_z(&b));
    }
    return d->entries[slot].val;
}

static int mnd_dict_has(MndDict *d, MndValue key) {
    if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
        char msg[160];
        snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                 mnd_type_name(key));
        mnd_panic(msg);
    }
    return mnd_dict_find(d, key) >= 0;
}

static int mnd_dict_remove(MndDict *d, MndValue key) {
    if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
        char msg[160];
        snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                 mnd_type_name(key));
        mnd_panic(msg);
    }
    int64_t slot = mnd_dict_find(d, key);
    if (slot < 0) return 0;
    d->entries[slot].used = 0;
    d->len -= 1;
    return 1;
}

static MndValue mnd_dict_keys(MndDict *d) {
    MndValue out = mnd_ptr_v(MND_LIST, mnd_alloc(sizeof(MndList)));
    MndList *l = out.u.l;
    l->len = 0;
    l->cap = d->len > 0 ? d->len : 0;
    l->items = d->len > 0 ? mnd_alloc(sizeof(MndValue) * (size_t)d->len) : NULL;
    for (int64_t i = 0; i < d->nent; i++) {
        if (d->entries[i].used) l->items[l->len++] = d->entries[i].key;
    }
    return out;
}

static MndValue mnd_dict_values(MndDict *d) {
    MndValue out = mnd_ptr_v(MND_LIST, mnd_alloc(sizeof(MndList)));
    MndList *l = out.u.l;
    l->len = 0;
    l->cap = d->len > 0 ? d->len : 0;
    l->items = d->len > 0 ? mnd_alloc(sizeof(MndValue) * (size_t)d->len) : NULL;
    for (int64_t i = 0; i < d->nent; i++) {
        if (d->entries[i].used) l->items[l->len++] = d->entries[i].val;
    }
    return out;
}

/* ---- equality --------------------------------------------------- */

static int mnd_eq(MndValue a, MndValue b) {
    if (a.tag == MND_FLOAT && b.tag == MND_INT) return a.u.f == (double)b.u.i;
    if (a.tag == MND_INT && b.tag == MND_FLOAT) return (double)a.u.i == b.u.f;
    if (a.tag != b.tag) return 0;
    switch (a.tag) {
    case MND_NIL: return 1;
    case MND_BOOL: return a.u.b == b.u.b;
    case MND_INT: return a.u.i == b.u.i;
    case MND_U64: return a.u.i == b.u.i;
    case MND_FLOAT: return a.u.f == b.u.f;
    case MND_F32: return a.u.f == b.u.f;
    case MND_STR:
        if (a.u.s == b.u.s) return 1;
        return a.u.s->len == b.u.s->len &&
               memcmp(a.u.s->data, b.u.s->data, (size_t)a.u.s->len) == 0;
    case MND_LIST:
    case MND_ARR:
    case MND_SLICE:
        if (a.u.l->len != b.u.l->len) return 0;
        for (int64_t i = 0; i < a.u.l->len; i++)
            if (!mnd_eq(a.u.l->items[i], b.u.l->items[i])) return 0;
        return 1;
    case MND_OWN: {
        MndOwn *oa = (MndOwn *)a.u.pt;
        MndOwn *ob = (MndOwn *)b.u.pt;
        if (oa->freed || ob->freed) mnd_panic("use after free of an owned buffer");
        if (oa->len != ob->len) return 0;
        for (int64_t i = 0; i < oa->len; i++)
            if (!mnd_eq(oa->slots[i], ob->slots[i])) return 0;
        return 1;
    }
    case MND_STRUCT:
        if (a.u.st->def != b.u.st->def) return 0;
        for (int64_t i = 0; i < a.u.st->def->nfields; i++)
            if (!mnd_eq(a.u.st->fields[i], b.u.st->fields[i])) return 0;
        return 1;
    case MND_DICT:
        if (a.u.d->len != b.u.d->len) return 0;
        for (int64_t i = 0; i < a.u.d->nent; i++) {
            MndEntry *e = &a.u.d->entries[i];
            if (!e->used) continue;
            if (!mnd_dict_has(b.u.d, e->key)) return 0;
            if (!mnd_eq(e->val, mnd_dict_get(b.u.d, e->key))) return 0;
        }
        return 1;
    case MND_PTR:
        return a.u.pt->slots == b.u.pt->slots && a.u.pt->off == b.u.pt->off;
    case MND_UNION:
        if (a.u.un->def != b.u.un->def) return 0;
        if (a.u.un->active != b.u.un->active) return 0;
        return mnd_eq(a.u.un->val, b.u.un->val);
    case MND_ALLOC:
        return a.u.al == b.u.al;
    case MND_ARENA:
        return a.u.ar == b.u.ar;
    case MND_MUTEX:
        return a.u.mx == b.u.mx;
    case MND_ATOMIC:
        return a.u.at == b.u.at;
    case MND_THREAD:
        return a.u.th == b.u.th;
    case MND_BYTES:
        if (a.u.by == b.u.by) return 1;
        return a.u.by->len == b.u.by->len &&
               memcmp(a.u.by->data, b.u.by->data, (size_t)a.u.by->len) == 0;
    }
    return 0;
}

static int mnd_truthy(MndValue v) {
    if (v.tag != MND_BOOL) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected `bool`, found `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.b;
}

static MndValue mnd_not(MndValue v) { return mnd_bool_v(!mnd_truthy(v)); }

/* ---- owned buffers ----------------------------------------------- */

static MndValue mnd_bi_own_new(MndValue n_v, MndValue fill) {
    if (n_v.tag != MND_INT) mnd_panic("owned buffer length must be `int`");
    int64_t n = n_v.u.i;
    if (n < 0) mnd_panic("owned buffer length must not be negative");
    MndOwn *o = (MndOwn *)mnd_alloc(sizeof(MndOwn));
    o->len = n;
    o->freed = 0;
    o->slots = (MndValue *)malloc(sizeof(MndValue) * (size_t)(n > 0 ? n : 1));
    for (int64_t i = 0; i < n; i++)
        o->slots[i] = mnd_deep_copy(fill);
    MndValue v;
    v.tag = MND_OWN;
    v.u.pt = (MndPtr *)o; /* the union is unused for OWN; keep the handle */
    return v;
}

static MndOwn *mnd_own_of(MndValue v, const char *who) {
    if (v.tag != MND_OWN) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected an owned buffer in %s, found `%s`",
                 who, mnd_type_name(v));
        mnd_panic(msg);
    }
    MndOwn *o = (MndOwn *)v.u.pt;
    if (o->freed) mnd_panic("use after free of an owned buffer");
    return o;
}

static MndValue mnd_bi_free(MndValue v) {
    if (v.tag != MND_OWN) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected an owned buffer in own_free(), found `%s`",
                 mnd_type_name(v));
        mnd_panic(msg);
    }
    MndOwn *o = (MndOwn *)v.u.pt;
    if (o->freed) mnd_panic("double free of an owned buffer");
    free(o->slots);
    o->slots = NULL;
    o->freed = 1;
    return mnd_nil_v();
}

/* ---- f32 --------------------------------------------------------- */

/* a single-precision float rides in u.f as the exact f64 widening of the
 * f32 value; every operation computes on exact f32 inputs and rounds once
 * through float precision, so all engines agree on IEEE semantics */
static MndValue mnd_f32_val(double d) {
    float f = (float)d;
    MndValue v;
    v.tag = MND_F32;
    v.u.f = (double)f;
    return v;
}

static MndValue mnd_f32_c(double d) {
    /* a literal: the decimal text was already emitted as a C float
     * literal, so this rounds once into the f32 payload */
    return mnd_f32_val(d);
}

static MndValue mnd_bi_f32(MndValue v) {
    if (v.tag == MND_F32) return v;
    if (v.tag == MND_FLOAT) return mnd_f32_val(v.u.f);
    if (v.tag == MND_INT) return mnd_f32_val((double)v.u.i);
    if (v.tag == MND_U64) return mnd_f32_val((double)(uint64_t)v.u.i);
    char msg[192];
    snprintf(msg, sizeof(msg), "expected `int`, `f64` or `f32` in f32(), found `%s`",
             mnd_type_name(v));
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_f32v(MndValue v) {
    if (v.tag == MND_F32) return v;
    return mnd_f32_val(v.u.f);
}

static float mnd_f32_lo(MndValue v) { return (float)v.u.f; }

/* ---- slices ------------------------------------------------------ */

/* a slice is a borrowed MndList view: items points into the slots of an
 * array (or another slice's base), the array never grows, so the view
 * stays valid; assignment copies the view, mutations reach the array */
static MndValue mnd_slice_view(MndValue base, MndValue lo_v, MndValue hi_v) {
    if (base.tag != MND_LIST && base.tag != MND_ARR && base.tag != MND_SLICE) {
        char msg[192];
        snprintf(msg, sizeof(msg), "cannot slice into a value of type `%s`",
                 mnd_type_name(base));
        mnd_panic(msg);
    }
    if (lo_v.tag != MND_INT || hi_v.tag != MND_INT)
        mnd_panic("slice bounds must be `int`");
    int64_t lo = lo_v.u.i;
    int64_t hi = hi_v.u.i;
    int64_t n = base.u.l->len;
    if (lo > hi) {
        char msg[96];
        snprintf(msg, sizeof(msg), "slice start %lld is greater than end %lld",
                 (long long)lo, (long long)hi);
        mnd_panic(msg);
    }
    if (lo < 0 || hi > n) {
        char msg[128];
        snprintf(msg, sizeof(msg), "slice bounds: the len is %lld but the range is %lld..%lld",
                 (long long)n, (long long)lo, (long long)hi);
        mnd_panic(msg);
    }
    MndList *l = (MndList *)mnd_alloc(sizeof(MndList));
    l->len = hi - lo;
    l->cap = 0;
    l->items = n > 0 ? base.u.l->items + lo : NULL;
    return mnd_ptr_v(MND_SLICE, l);
}

/* ---- arithmetic -------------------------------------------------- */

static MndValue mnd_arith_fail(const char *op, MndValue l, MndValue r) {
    char msg[224];
    snprintf(msg, sizeof(msg), "cannot apply operator `%s` to types `%s` and `%s`",
             op, mnd_type_name(l), mnd_type_name(r));
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_add(MndValue l, MndValue r) {
    if (l.tag == MND_STR && r.tag == MND_STR) {
        MndStr *s = mnd_str_alloc(l.u.s->len + r.u.s->len);
        if (l.u.s->len > 0) memcpy(s->data, l.u.s->data, (size_t)l.u.s->len);
        if (r.u.s->len > 0) memcpy(s->data + l.u.s->len, r.u.s->data, (size_t)r.u.s->len);
        /* ASCII flows through concatenation: two ASCII inputs make the
         * result ASCII with no walk at all. Non-ASCII results keep the
         * lazy count, so huge accumulated strings never get rescanned. */
        if (l.u.s->clen == l.u.s->len && r.u.s->clen == r.u.s->len) s->clen = s->len;
        return mnd_ptr_v(MND_STR, s);
    }
    if (l.tag == MND_PTR && r.tag == MND_INT) return mnd_ptr_off(l.u.pt, r.u.i);
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_f64_v(l.u.f + r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_f32_val((double)(mnd_f32_lo(l) + mnd_f32_lo(r)));
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_u64_v((uint64_t)l.u.i + (uint64_t)r.u.i);
    if (l.tag != MND_INT || r.tag != MND_INT) return mnd_arith_fail("+", l, r);
    return mnd_int_v((int64_t)((uint64_t)l.u.i + (uint64_t)r.u.i));
}

static MndValue mnd_sub(MndValue l, MndValue r) {
    if (l.tag == MND_PTR && r.tag == MND_INT) return mnd_ptr_off(l.u.pt, (int64_t)(0 - (uint64_t)r.u.i));
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_f64_v(l.u.f - r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_f32_val((double)(mnd_f32_lo(l) - mnd_f32_lo(r)));
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_u64_v((uint64_t)l.u.i - (uint64_t)r.u.i);
    if (l.tag != MND_INT || r.tag != MND_INT) return mnd_arith_fail("-", l, r);
    return mnd_int_v((int64_t)((uint64_t)l.u.i - (uint64_t)r.u.i));
}

static MndValue mnd_mul(MndValue l, MndValue r) {
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_f64_v(l.u.f * r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_f32_val((double)(mnd_f32_lo(l) * mnd_f32_lo(r)));
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_u64_v((uint64_t)l.u.i * (uint64_t)r.u.i);
    if (l.tag != MND_INT || r.tag != MND_INT) return mnd_arith_fail("*", l, r);
    return mnd_int_v((int64_t)((uint64_t)l.u.i * (uint64_t)r.u.i));
}

static MndValue mnd_div(MndValue l, MndValue r) {
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_f64_v(l.u.f / r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_f32_val((double)(mnd_f32_lo(l) / mnd_f32_lo(r)));
    if (l.tag == MND_U64 && r.tag == MND_U64) {
        if ((uint64_t)r.u.i == 0) mnd_panic("attempt to divide by zero");
        return mnd_u64_v((uint64_t)l.u.i / (uint64_t)r.u.i);
    }
    if (l.tag != MND_INT || r.tag != MND_INT) return mnd_arith_fail("/", l, r);
    if (r.u.i == 0) mnd_panic("attempt to divide by zero");
    if (r.u.i == -1) return mnd_int_v((int64_t)(0 - (uint64_t)l.u.i));
    return mnd_int_v(l.u.i / r.u.i);
}

static MndValue mnd_rem(MndValue l, MndValue r) {
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_f64_v(fmod(l.u.f, r.u.f));
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_f32_val((double)fmodf(mnd_f32_lo(l), mnd_f32_lo(r)));
    if (l.tag == MND_U64 && r.tag == MND_U64) {
        if ((uint64_t)r.u.i == 0) mnd_panic("attempt to calculate the remainder with a divisor of zero");
        return mnd_u64_v((uint64_t)l.u.i % (uint64_t)r.u.i);
    }
    if (l.tag != MND_INT || r.tag != MND_INT) return mnd_arith_fail("%", l, r);
    if (r.u.i == 0) mnd_panic("attempt to calculate the remainder with a divisor of zero");
    if (r.u.i == -1) return mnd_int_v(0);
    return mnd_int_v(l.u.i % r.u.i);
}

static MndValue mnd_neg(MndValue v) {
    if (v.tag == MND_FLOAT) return mnd_f64_v(-v.u.f);
    if (v.tag == MND_F32) return mnd_f32_val(-v.u.f);
    if (v.tag == MND_U64) return mnd_u64_v(0 - (uint64_t)v.u.i);
    if (v.tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "cannot apply unary `-` to type `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    return mnd_int_v((int64_t)(0 - (uint64_t)v.u.i));
}

/* ---- comparison -------------------------------------------------- */

static MndValue mnd_cmp_fail(MndValue l, MndValue r) {
    char msg[224];
    snprintf(msg, sizeof(msg), "cannot compare `%s` with `%s`",
             mnd_type_name(l), mnd_type_name(r));
    mnd_panic(msg);
    return mnd_nil_v();
}

static int mnd_str_cmp(MndStr *a, MndStr *b) {
    int64_t n = a->len < b->len ? a->len : b->len;
    int c = n > 0 ? memcmp(a->data, b->data, (size_t)n) : 0;
    if (c != 0) return c < 0;
    return a->len < b->len;
}

static MndValue mnd_lt(MndValue l, MndValue r) {
    if (l.tag == MND_INT && r.tag == MND_INT) return mnd_bool_v(l.u.i < r.u.i);
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_bool_v((uint64_t)l.u.i < (uint64_t)r.u.i);
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_bool_v(l.u.f < r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_bool_v(l.u.f < r.u.f);
    if (l.tag == MND_STR && r.tag == MND_STR) return mnd_bool_v(mnd_str_cmp(l.u.s, r.u.s));
    return mnd_cmp_fail(l, r);
}

static MndValue mnd_le(MndValue l, MndValue r) {
    if (l.tag == MND_INT && r.tag == MND_INT) return mnd_bool_v(l.u.i <= r.u.i);
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_bool_v((uint64_t)l.u.i <= (uint64_t)r.u.i);
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_bool_v(l.u.f <= r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_bool_v(l.u.f <= r.u.f);
    if (l.tag == MND_STR && r.tag == MND_STR)
        return mnd_bool_v(!mnd_str_cmp(r.u.s, l.u.s));
    return mnd_cmp_fail(l, r);
}

static MndValue mnd_gt(MndValue l, MndValue r) {
    if (l.tag == MND_INT && r.tag == MND_INT) return mnd_bool_v(l.u.i > r.u.i);
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_bool_v((uint64_t)l.u.i > (uint64_t)r.u.i);
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_bool_v(l.u.f > r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_bool_v(l.u.f > r.u.f);
    if (l.tag == MND_STR && r.tag == MND_STR) return mnd_bool_v(mnd_str_cmp(r.u.s, l.u.s));
    return mnd_cmp_fail(l, r);
}

static MndValue mnd_ge(MndValue l, MndValue r) {
    if (l.tag == MND_INT && r.tag == MND_INT) return mnd_bool_v(l.u.i >= r.u.i);
    if (l.tag == MND_U64 && r.tag == MND_U64)
        return mnd_bool_v((uint64_t)l.u.i >= (uint64_t)r.u.i);
    if (l.tag == MND_FLOAT && r.tag == MND_FLOAT) return mnd_bool_v(l.u.f >= r.u.f);
    if (l.tag == MND_F32 && r.tag == MND_F32) return mnd_bool_v(l.u.f >= r.u.f);
    if (l.tag == MND_STR && r.tag == MND_STR)
        return mnd_bool_v(!mnd_str_cmp(l.u.s, r.u.s));
    return mnd_cmp_fail(l, r);
}

/* ---- structures --------------------------------------------------- */

static int64_t mnd_field_index(const MndStructDef *def, const char *name) {
    for (int64_t i = 0; i < def->nfields; i++)
        if (strcmp(def->field_names[i], name) == 0) return i;
    return -1;
}

static MndValue mnd_struct_lit(const MndStructDef *def, int64_t n,
                               const char *const *names, const MndValue *vals) {
    if (def->is_union) {
        if (n != 1) mnd_panic("a union literal must set exactly one field");
        int64_t ui = mnd_field_index(def, names[0]);
        if (ui < 0) {
            char msg[192];
            snprintf(msg, sizeof(msg), "union `%s` has no field named `%s`", def->name, names[0]);
            mnd_panic(msg);
        }
        MndUnion *un = (MndUnion *)mnd_alloc(sizeof(MndUnion));
        un->def = def;
        un->active = ui;
        un->val = vals[0];
        MndValue r;
        r.tag = MND_UNION;
        r.u.un = un;
        return r;
    }
    MndStruct *st = mnd_alloc(sizeof(MndStruct));
    st->def = def;
    st->fields = mnd_alloc(sizeof(MndValue) * (size_t)(def->nfields > 0 ? def->nfields : 1));
    for (int64_t i = 0; i < def->nfields; i++) st->fields[i] = mnd_nil_v();
    for (int64_t j = 0; j < n; j++) {
        int64_t i = mnd_field_index(def, names[j]);
        if (i < 0) {
            char msg[192];
            snprintf(msg, sizeof(msg), "struct `%s` has no field named `%s`", def->name, names[j]);
            mnd_panic(msg);
        }
        st->fields[i] = vals[j];
    }
    return mnd_ptr_v(MND_STRUCT, st);
}

static MndValue mnd_struct_get(MndValue v, const char *name) {
    if (v.tag == MND_UNION) {
        int64_t ui = mnd_field_index(v.u.un->def, name);
        if (ui < 0) {
            char msg[192];
            snprintf(msg, sizeof(msg), "no field `%s` on union `%s`", name, v.u.un->def->name);
            mnd_panic(msg);
        }
        if (ui != v.u.un->active) {
            char msg[192];
            snprintf(msg, sizeof(msg), "reading inactive field `%s` of union `%s`", name, v.u.un->def->name);
            mnd_panic(msg);
        }
        return v.u.un->val;
    }
    if (v.tag != MND_STRUCT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "no field `%s` on type `%s`", name, mnd_type_name(v));
        mnd_panic(msg);
    }
    int64_t i = mnd_field_index(v.u.st->def, name);
    if (i < 0) {
        char msg[192];
        snprintf(msg, sizeof(msg), "no field `%s` on type `%s`", name, v.u.st->def->name);
        mnd_panic(msg);
    }
    return v.u.st->fields[i];
}

static void mnd_struct_set(MndValue v, const char *name, MndValue val) {
    if (v.tag == MND_UNION) {
        int64_t ui = mnd_field_index(v.u.un->def, name);
        if (ui < 0) {
            char msg[192];
            snprintf(msg, sizeof(msg), "no field `%s` on union `%s`", name, v.u.un->def->name);
            mnd_panic(msg);
        }
        v.u.un->active = ui;
        v.u.un->val = val;
        return;
    }
    if (v.tag != MND_STRUCT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "no field `%s` on type `%s`", name, mnd_type_name(v));
        mnd_panic(msg);
    }
    int64_t i = mnd_field_index(v.u.st->def, name);
    if (i < 0) {
        char msg[192];
        snprintf(msg, sizeof(msg), "no field `%s` on type `%s`", name, v.u.st->def->name);
        mnd_panic(msg);
    }
    v.u.st->fields[i] = val;
}

/* ---- lists and indexing ------------------------------------------- */

static MndValue mnd_list_lit(int64_t n, const MndValue *items) {
    MndList *l = mnd_alloc(sizeof(MndList));
    l->len = n;
    l->cap = n > 0 ? n : 0;
    l->items = n > 0 ? mnd_alloc(sizeof(MndValue) * (size_t)n) : NULL;
    for (int64_t i = 0; items != NULL && i < n; i++) l->items[i] = items[i];
    return mnd_ptr_v(MND_LIST, l);
}

static MndValue mnd_arr_lit(int64_t n, const MndValue *items) {
    MndList *l = mnd_alloc(sizeof(MndList));
    l->len = n;
    l->cap = n;
    l->items = n > 0 ? mnd_alloc(sizeof(MndValue) * (size_t)n) : NULL;
    for (int64_t i = 0; items != NULL && i < n; i++) l->items[i] = items[i];
    return mnd_ptr_v(MND_ARR, l);
}

static MndValue mnd_dict_lit(int64_t n, const MndValue *items) {
    MndDict *d = mnd_dict_new();
    for (int64_t i = 0; i + 1 < n; i += 2) mnd_dict_set(d, items[i], items[i + 1]);
    return mnd_ptr_v(MND_DICT, d);
}

static int64_t mnd_as_i64(MndValue v) {
    if (v.tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected `int`, found `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.i;
}

static void mnd_panic_index(int64_t n, int64_t i) {
    char msg[96];
    snprintf(msg, sizeof(msg), "index out of bounds: the len is %lld but the index is %lld",
             (long long)n, (long long)i);
    mnd_panic(msg);
}

static int64_t mnd_require_index(MndValue v) {
    if (v.tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "index must be `int`, found `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.i;
}

static int64_t mnd_utf8_seq(unsigned char c) {
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0) return 2;
    if ((c & 0xF0) == 0xE0) return 3;
    if ((c & 0xF8) == 0xF0) return 4;
    return 1;   /* stray continuation or invalid byte: its own char */
}

static int64_t mnd_str_clen(MndStr *s) {
    if (s->clen < 0) {
        int64_t n = s->hci;
        int64_t i = s->hoff;
        while (i < s->len) {
            unsigned char c = (unsigned char)s->data[i];
            if (c < 0x80) {
                i++;
            } else {
                i += mnd_utf8_seq(c);
            }
            n++;
        }
        s->clen = n;
    }
    return s->clen;
}

static int64_t mnd_str_coff(MndStr *s, int64_t k) {
    int64_t i;
    int64_t ci;
    /* clen equal to the byte length means pure ASCII: char index and byte
     * offset coincide, no walk and no hint update. Clamps mirror the walk
     * behavior for out-of-range k. */
    if (s->clen == s->len) return k < 0 ? 0 : (k <= s->len ? k : s->len);
    if (k == s->clen && s->clen >= 0) return s->len;
    if (k >= s->hci) {
        i = s->hoff;
        ci = s->hci;
    } else {
        i = 0;
        ci = 0;
    }
    while (i < s->len && ci < k) {
        i += mnd_utf8_seq((unsigned char)s->data[i]);
        ci++;
    }
    if (ci == k && k >= s->hci) {
        s->hci = k;
        s->hoff = i;
    }
    return i;
}

static MndValue mnd_str_char(MndStr *s, int64_t k) {
    if (s->clen == s->len && k >= 0 && k < s->len) {
        /* Pure ASCII, so char index k is the byte offset. The per-byte
         * table returns the canonical one-byte instance, created through
         * mnd_str_new so it matches the litcache canonical. */
        static MndStr *chartab[256];
        unsigned char b = (unsigned char)s->data[k];
        MndStr *e = chartab[b];
        if (e == NULL) {
            e = mnd_str_new((const char *)s->data + k, 1);
            chartab[b] = e;
        }
        return mnd_ptr_v(MND_STR, e);
    }
    int64_t off = mnd_str_coff(s, k);
    if (off >= s->len) mnd_panic_index(mnd_str_clen(s), k);
    int64_t n = mnd_utf8_seq((unsigned char)s->data[off]);
    if (off + n > s->len) n = s->len - off;
    return mnd_ptr_v(MND_STR, mnd_str_new(s->data + off, n));
}

static MndValue mnd_index_get(MndValue base, MndValue key) {
    if (base.tag == MND_DICT) {
        if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
            char msg[160];
            snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                     mnd_type_name(key));
            mnd_panic(msg);
        }
        return mnd_dict_get(base.u.d, key);
    }
    int64_t i = mnd_require_index(key);
    if (base.tag == MND_PTR) {
        MndPtr *p = base.u.pt;
        mnd_ptr_check(p);
        int64_t pos = p->off + i;
        if (pos < 0 || pos >= p->len) mnd_panic_index(p->len, pos);
        return p->slots[pos];
    }
    if (base.tag == MND_NIL) mnd_panic("null pointer access");
    if (base.tag == MND_STR) {
        MndStr *s = base.u.s;
        if (s->clen < 0) {
            int64_t cl = mnd_str_clen(s);
            if (i < 0 || i >= cl) mnd_panic_index(cl, i);
        } else if (i < 0 || i >= s->clen) {
            mnd_panic_index(s->clen, i);
        }
        return mnd_str_char(s, i);
    }
    if (base.tag == MND_OWN) {
        MndOwn *o = (MndOwn *)base.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        if (i < 0 || i >= o->len) mnd_panic_index(o->len, i);
        return o->slots[i];
    }
    if (base.tag == MND_LIST || base.tag == MND_ARR || base.tag == MND_SLICE) {
        if (i < 0 || i >= base.u.l->len) mnd_panic_index(base.u.l->len, i);
        return base.u.l->items[i];
    }
    char msg[192];
    snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(base));
    mnd_panic(msg);
    return mnd_nil_v();
}

static void mnd_index_set(MndValue base, MndValue key, MndValue val) {
    if (base.tag == MND_DICT) {
        if (key.tag != MND_INT && key.tag != MND_U64 && key.tag != MND_STR && key.tag != MND_BOOL) {
            char msg[160];
            snprintf(msg, sizeof(msg), "dict key must be `str` or `int`, found `%s`",
                     mnd_type_name(key));
            mnd_panic(msg);
        }
        mnd_dict_set(base.u.d, key, val);
        return;
    }
    int64_t i = mnd_require_index(key);
    if (base.tag == MND_PTR) {
        MndPtr *p = base.u.pt;
        mnd_ptr_check(p);
        int64_t pos = p->off + i;
        if (pos < 0 || pos >= p->len) mnd_panic_index(p->len, pos);
        p->slots[pos] = val;
        return;
    }
    if (base.tag == MND_STR)
        mnd_panic("strings are immutable: cannot assign to a string index");
    if (base.tag == MND_OWN) {
        MndOwn *o = (MndOwn *)base.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        if (i < 0 || i >= o->len) mnd_panic_index(o->len, i);
        o->slots[i] = val;
        return;
    }
    if (base.tag == MND_LIST || base.tag == MND_ARR || base.tag == MND_SLICE) {
        if (i < 0 || i >= base.u.l->len) mnd_panic_index(base.u.l->len, i);
        base.u.l->items[i] = val;
        return;
    }
    char msg[192];
    snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(base));
    mnd_panic(msg);
}

/* unchecked pointer access (v1.33): inside an unsafe block the bounds
 * branch is gone; null and freed-arena traps stay, out-of-bounds slots
 * address real memory and are undefined behaviour on native builds */
static MndValue mnd_index_get_raw(MndValue base, MndValue key) {
    int64_t i = mnd_require_index(key);
    if (base.tag == MND_PTR) {
        MndPtr *p = base.u.pt;
        mnd_ptr_check(p);
        return p->slots[p->off + i];
    }
    if (base.tag == MND_NIL) mnd_panic("null pointer access");
    char msg[192];
    snprintf(msg, sizeof(msg), "cannot index unchecked into a value of type `%s`",
             mnd_type_name(base));
    mnd_panic(msg);
    return mnd_nil_v();
}

static void mnd_index_set_raw(MndValue base, MndValue key, MndValue val) {
    int64_t i = mnd_require_index(key);
    if (base.tag == MND_PTR) {
        MndPtr *p = base.u.pt;
        mnd_ptr_check(p);
        p->slots[p->off + i] = val;
        return;
    }
    if (base.tag == MND_NIL) mnd_panic("null pointer access");
    char msg[192];
    snprintf(msg, sizeof(msg), "cannot index unchecked into a value of type `%s`",
             mnd_type_name(base));
    mnd_panic(msg);
}

static MndValue mnd_iter_view(MndValue v) {
    if (v.tag == MND_STR || v.tag == MND_LIST || v.tag == MND_ARR || v.tag == MND_SLICE) return v;
    if (v.tag == MND_OWN) {
        MndOwn *o = (MndOwn *)v.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        MndList *l = (MndList *)mnd_alloc(sizeof(MndList));
        l->len = o->len;
        l->cap = o->len;
        l->items = o->slots;
        return mnd_ptr_v(MND_LIST, l);
    }
    if (v.tag == MND_DICT) return mnd_dict_keys(v.u.d);
    char msg[192];
    snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(v));
    mnd_panic(msg);
    return mnd_nil_v();
}

static int64_t mnd_iter_len(MndValue v) {
    if (v.tag == MND_STR) return mnd_str_clen(v.u.s);
    if (v.tag == MND_LIST || v.tag == MND_ARR || v.tag == MND_SLICE) return v.u.l->len;
    if (v.tag == MND_OWN) {
        MndOwn *o = (MndOwn *)v.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        return o->len;
    }
    char msg[192];
    snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(v));
    mnd_panic(msg);
    return 0;
}

static MndValue mnd_iter_get(MndValue v, int64_t i) {
    if (v.tag == MND_STR) return mnd_str_char(v.u.s, i);
    return v.u.l->items[i];
}

/* ---- string methods ------------------------------------------------ */

static void mnd_m_arity(const char *name, int64_t want, int64_t got) {
    if (want == got) return;
    char msg[160];
    snprintf(msg, sizeof(msg),
             "%s() takes exactly %lld argument%s but %lld were given",
             name, (long long)want, want == 1 ? "" : "s", (long long)got);
    mnd_panic(msg);
}

static MndValue mnd_sm_upper(MndValue recv, int64_t n, const MndValue *args) {
    (void)n; (void)args;
    MndStr *s = recv.u.s;
    MndStr *r = mnd_str_alloc(s->len);
    for (int64_t i = 0; i < s->len; i++) r->data[i] = (char)toupper((unsigned char)s->data[i]);
    /* The byte-wise transform keeps every non-ASCII byte unchanged, so the
     * char count carries over exactly. */
    if (s->clen >= 0) r->clen = s->clen;
    return mnd_ptr_v(MND_STR, r);
}

static MndValue mnd_sm_lower(MndValue recv, int64_t n, const MndValue *args) {
    (void)n; (void)args;
    MndStr *s = recv.u.s;
    MndStr *r = mnd_str_alloc(s->len);
    for (int64_t i = 0; i < s->len; i++) r->data[i] = (char)tolower((unsigned char)s->data[i]);
    if (s->clen >= 0) r->clen = s->clen;
    return mnd_ptr_v(MND_STR, r);
}

static MndValue mnd_sm_trim(MndValue recv, int64_t n, const MndValue *args) {
    (void)n; (void)args;
    MndStr *s = recv.u.s;
    int64_t a = 0;
    int64_t b = s->len;
    while (a < b && isspace((unsigned char)s->data[a])) a++;
    while (b > a && isspace((unsigned char)s->data[b - 1])) b--;
    return mnd_ptr_v(MND_STR, mnd_str_new(s->data + a, b - a));
}

static int64_t mnd_str_find(MndStr *s, MndStr *sub) {
    if (sub->len > s->len) return -1;
    for (int64_t i = 0; i + sub->len <= s->len; i++) {
        if (memcmp(s->data + i, sub->data, (size_t)sub->len) == 0) {
            if (s->clen == s->len) return i;
            return mnd_str_clen(&(MndStr){i, s->data, -1, 0, 0});
        }
    }
    return -1;
}

static MndValue mnd_sm_split(MndValue recv, int64_t n, const MndValue *args) {
    MndStr *s = recv.u.s;
    if (n != 1) {
        char msg[160];
        snprintf(msg, sizeof(msg), "split() takes exactly 2 arguments but %lld were given",
                 (long long)(n + 1));
        mnd_panic(msg);
    }
    if (args[0].tag != MND_STR) mnd_panic("split() expects two `str` arguments");
    MndStr *sep = args[0].u.s;
    if (sep->len == 0) mnd_panic("split() separator must not be empty");
    MndValue out = mnd_list_lit(0, NULL);
    MndList *l = out.u.l;
    int64_t start = 0;
    for (int64_t i = 0; i + sep->len <= s->len; ) {
        if (memcmp(s->data + i, sep->data, (size_t)sep->len) == 0) {
            MndValue part = mnd_ptr_v(MND_STR, mnd_str_new(s->data + start, i - start));
            if (l->len >= l->cap) {
                int64_t nc = l->cap ? l->cap * 2 : 8;
                MndValue *ni = mnd_alloc(sizeof(MndValue) * (size_t)nc);
                for (int64_t k = 0; k < l->len; k++) ni[k] = l->items[k];
                l->items = ni;
                l->cap = nc;
            }
            l->items[l->len++] = part;
            i += sep->len;
            start = i;
        } else {
            i += 1;
        }
    }
    MndValue tail = mnd_ptr_v(MND_STR, mnd_str_new(s->data + start, s->len - start));
    if (l->len >= l->cap) {
        int64_t nc = l->cap ? l->cap * 2 : 8;
        MndValue *ni = mnd_alloc(sizeof(MndValue) * (size_t)nc);
        for (int64_t k = 0; k < l->len; k++) ni[k] = l->items[k];
        l->items = ni;
        l->cap = nc;
    }
    l->items[l->len++] = tail;
    return out;
}

static MndValue mnd_sm_contains(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("contains", 1, n);
    if (args[0].tag != MND_STR) mnd_panic("contains() expects a `str` argument");
    return mnd_bool_v(mnd_str_find(recv.u.s, args[0].u.s) >= 0);
}

static MndValue mnd_sm_starts_with(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("starts_with", 1, n);
    if (args[0].tag != MND_STR) mnd_panic("starts_with() expects a `str` argument");
    MndStr *s = recv.u.s;
    MndStr *p = args[0].u.s;
    if (p->len > s->len) return mnd_bool_v(0);
    return mnd_bool_v(memcmp(s->data, p->data, (size_t)p->len) == 0);
}

static MndValue mnd_sm_ends_with(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("ends_with", 1, n);
    if (args[0].tag != MND_STR) mnd_panic("ends_with() expects a `str` argument");
    MndStr *s = recv.u.s;
    MndStr *p = args[0].u.s;
    if (p->len > s->len) return mnd_bool_v(0);
    return mnd_bool_v(memcmp(s->data + s->len - p->len, p->data, (size_t)p->len) == 0);
}

static MndValue mnd_sm_replace(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("replace", 2, n);
    if (args[0].tag != MND_STR || args[1].tag != MND_STR)
        mnd_panic("replace() expects two `str` arguments");
    MndStr *s = recv.u.s;
    MndStr *old = args[0].u.s;
    MndStr *nw = args[1].u.s;
    if (old->len == 0) mnd_panic("replace() old must not be empty");
    MndBuf b = {NULL, 0, 0};
    int64_t i = 0;
    while (i < s->len) {
        if (i + old->len <= s->len && memcmp(s->data + i, old->data, (size_t)old->len) == 0) {
            mnd_buf_put(&b, nw->data, nw->len);
            i += old->len;
        } else {
            mnd_buf_put(&b, s->data + i, 1);
            i += 1;
        }
    }
    return mnd_ptr_v(MND_STR, mnd_str_new(b.data ? b.data : "", b.len));
}

static MndValue mnd_sm_find(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("find", 1, n);
    if (args[0].tag != MND_STR) mnd_panic("find() expects a `str` argument");
    return mnd_int_v(mnd_str_find(recv.u.s, args[0].u.s));
}

static MndValue mnd_sm_find_from(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("find_from", 2, n);
    if (args[0].tag != MND_STR || args[1].tag != MND_INT)
        mnd_panic("find_from() expects a `str` and an `int` argument");
    MndStr *s = recv.u.s;
    MndStr *sub = args[0].u.s;
    int64_t start = args[1].u.i;
    if (start < 0) start = 0;
    if (start > mnd_str_clen(s)) return mnd_int_v(-1);
    int64_t boff = mnd_str_coff(s, start);
    if (sub->len == 0) return mnd_int_v(start);
    if (boff + sub->len > s->len) return mnd_int_v(-1);
    for (int64_t i = boff; i + sub->len <= s->len; i++) {
        if (memcmp(s->data + i, sub->data, (size_t)sub->len) == 0) {
            if (i == boff) return mnd_int_v(start);
            return mnd_int_v(start + mnd_str_clen(&(MndStr){i - boff, s->data + boff, -1, 0, 0}));
        }
    }
    return mnd_int_v(-1);
}

static MndValue mnd_sm_substr(MndValue recv, int64_t n, const MndValue *args) {
    if (n != 2) {
        char msg[160];
        snprintf(msg, sizeof(msg), "substr() takes exactly 3 arguments but %lld were given",
                 (long long)(n + 1));
        mnd_panic(msg);
    }
    MndStr *s = recv.u.s;
    if (args[0].tag != MND_INT || args[1].tag != MND_INT)
        mnd_panic("substr() expects `int` offsets");
    int64_t start = args[0].u.i;
    int64_t ln = args[1].u.i;
    if (start < 0) start = 0;
    if (ln < 0) ln = 0;
    int64_t cl = mnd_str_clen(s);
    if (start > cl) return mnd_str_lit("", 0);
    if (ln > cl - start) ln = cl - start;
    if (s->clen == s->len) {
        /* ASCII: char offsets are byte offsets, and a slice of an ASCII
         * string is ASCII, so its clen is known without a walk. */
        MndStr *r = mnd_str_new(s->data + start, ln);
        if (r->clen < 0) r->clen = ln;
        return mnd_ptr_v(MND_STR, r);
    }
    int64_t boff = mnd_str_coff(s, start);
    int64_t bend = mnd_str_coff(s, start + ln);
    return mnd_ptr_v(MND_STR, mnd_str_new(s->data + boff, bend - boff));
}

static MndValue mnd_sm_repeat(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("repeat", 1, n);
    if (args[0].tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "repeat() expects an `int` argument, found `%s`",
                 mnd_type_name(args[0]));
        mnd_panic(msg);
    }
    MndStr *s = recv.u.s;
    int64_t k = args[0].u.i;
    if (k <= 0) return mnd_str_lit("", 0);
    MndStr *r = mnd_str_alloc(s->len * k);
    for (int64_t i = 0; i < k; i++) memcpy(r->data + i * s->len, s->data, (size_t)s->len);
    if (s->clen == s->len) r->clen = r->len;
    return mnd_ptr_v(MND_STR, r);
}

static MndValue mnd_sm_chars(MndValue recv, int64_t n, const MndValue *args) {
    (void)n; (void)args;
    MndStr *s = recv.u.s;
    int64_t cl = mnd_str_clen(s);
    MndValue out = mnd_list_lit(cl, NULL);
    for (int64_t i = 0; i < cl; i++) out.u.l->items[i] = mnd_str_char(s, i);
    return out;
}

/* ---- dict methods --------------------------------------------------- */

static MndValue mnd_dm_keys(MndValue recv, int64_t n, const MndValue *args) {
    (void)args;
    mnd_m_arity("keys", 0, n);
    return mnd_dict_keys(recv.u.d);
}

static MndValue mnd_dm_values(MndValue recv, int64_t n, const MndValue *args) {
    (void)args;
    mnd_m_arity("values", 0, n);
    return mnd_dict_values(recv.u.d);
}

static MndValue mnd_dm_has(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("has", 1, n);
    return mnd_bool_v(mnd_dict_has(recv.u.d, args[0]));
}

static MndValue mnd_dm_remove(MndValue recv, int64_t n, const MndValue *args) {
    mnd_m_arity("remove", 1, n);
    return mnd_bool_v(mnd_dict_remove(recv.u.d, args[0]));
}

static const MndMethodEntry mnd_str_methods[] = {
    {"upper", mnd_sm_upper}, {"lower", mnd_sm_lower}, {"trim", mnd_sm_trim},
    {"split", mnd_sm_split}, {"contains", mnd_sm_contains},
    {"starts_with", mnd_sm_starts_with}, {"ends_with", mnd_sm_ends_with},
    {"replace", mnd_sm_replace}, {"find", mnd_sm_find}, {"find_from", mnd_sm_find_from},
    {"substr", mnd_sm_substr}, {"repeat", mnd_sm_repeat}, {"chars", mnd_sm_chars},
};

static const MndMethodEntry mnd_dict_methods[] = {
    {"keys", mnd_dm_keys}, {"values", mnd_dm_values},
    {"has", mnd_dm_has}, {"remove", mnd_dm_remove},
};

/* ---- method dispatch ------------------------------------------------- */

static MndValue mnd_call_method(MndValue recv, const char *name, int64_t n,
                                const MndValue *args) {
    const MndMethodEntry *tab = NULL;
    int64_t ntab = 0;
    int is_struct = 0;
    if (recv.tag == MND_STR) {
        tab = mnd_str_methods;
        ntab = (int64_t)(sizeof(mnd_str_methods) / sizeof(mnd_str_methods[0]));
    } else if (recv.tag == MND_DICT) {
        tab = mnd_dict_methods;
        ntab = (int64_t)(sizeof(mnd_dict_methods) / sizeof(mnd_dict_methods[0]));
    } else if (recv.tag == MND_STRUCT) {
        tab = recv.u.st->def->methods;
        ntab = recv.u.st->def->nmethods;
        is_struct = 1;
    }
    if (tab != NULL) {
        for (int64_t i = 0; i < ntab; i++)
            if (strcmp(tab[i].name, name) == 0) return tab[i].fn(recv, n, args);
    }
    if (is_struct) {
        for (int64_t fi = 0; fi < recv.u.st->def->nfields; fi++)
            if (strcmp(recv.u.st->def->field_names[fi], name) == 0 && recv.u.st->fields[fi].tag == MND_FN)
                return mnd_call_value(recv.u.st->fields[fi], name, n, args);
    }
    char msg[224];
    if (is_struct)
        snprintf(msg, sizeof(msg), "no method `%s` on struct `%s`", name, recv.u.st->def->name);
    else
        snprintf(msg, sizeof(msg), "no method `%s` on type `%s`", name, mnd_type_name(recv));
    mnd_panic(msg);
    return mnd_nil_v();
}

static void mnd_panic_arity(const char *name, int64_t want, int64_t got) {
    char msg[160];
    snprintf(msg, sizeof(msg), "method `%s` takes %lld argument(s) but %lld were given",
             name, (long long)want, (long long)got);
    mnd_panic(msg);
}

/* ---- pointers and arenas ----------------------------------------------- */

static MndArena mnd_g_arena;

static void mnd_ptr_check(MndPtr *p) {
    if (p->owner != NULL && p->owner->freed) mnd_panic("use after arena_free");
    if (p->owner != NULL && p->gen != p->owner->gen) mnd_panic("use of a pointer from a reset arena");
}

static void *mnd_arena_alloc(MndArena *ar, size_t n) {
    n = (n + 15) & ~(size_t)15;
    if (n == 0) n = 16;
    if (ar->left < (int64_t)n) {
        size_t csz = (size_t)1 << 20;
        if (n > csz) csz = n;
        char *chunk = (char *)malloc(csz);
        if (chunk == NULL) mnd_panic("out of memory");
        if (ar->nchunks == ar->ccap) {
            ar->ccap = ar->ccap ? ar->ccap * 2 : 8;
            char **nc = mnd_alloc(sizeof(char *) * (size_t)ar->ccap);
            if (ar->nchunks > 0)
                memcpy(nc, ar->chunks, sizeof(char *) * (size_t)ar->nchunks);
            ar->chunks = nc;
        }
        ar->chunks[ar->nchunks++] = chunk;
        ar->cur = chunk;
        ar->left = (int64_t)csz;
    }
    void *p = ar->cur;
    ar->cur += n;
    ar->left -= (int64_t)n;
    return p;
}

static MndValue mnd_ptr_new(MndArena *ar, int64_t n, MndValue fill) {
    MndValue *slots = (MndValue *)mnd_arena_alloc(
        ar, sizeof(MndValue) * (size_t)(n > 0 ? n : 1));
    for (int64_t i = 0; i < n; i++) slots[i] = fill;
    MndPtr *p = mnd_alloc(sizeof(MndPtr));
    p->slots = slots;
    p->len = n;
    p->off = 0;
    p->owner = ar == &mnd_g_arena ? NULL : ar;
    p->gen = ar == &mnd_g_arena ? 0 : ar->gen;
    return mnd_ptr_val(p);
}

static MndValue mnd_ptr_off(MndPtr *p, int64_t d) {
    MndPtr *q = mnd_alloc(sizeof(MndPtr));
    q->slots = p->slots;
    q->len = p->len;
    q->off = p->off + d;
    q->owner = p->owner;
    q->gen = p->gen;
    return mnd_ptr_val(q);
}

static int64_t mnd_len_arg(MndValue v, const char *fn) {
    if (v.tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "%s expects an `int` length, found `%s`",
                 fn, mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.i;
}

static MndArena *mnd_arena_arg(MndValue v, const char *fn) {
    if (v.tag != MND_ARENA) {
        char msg[192];
        snprintf(msg, sizeof(msg), "%s expects an `Arena`, found `%s`",
                 fn, mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.ar;
}

static MndPtr *mnd_ptr_arg(MndValue v, const char *fn) {
    if (v.tag == MND_NIL) mnd_panic("null pointer access");
    if (v.tag != MND_PTR) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected a `ptr` in `%s`, found `%s`",
                 fn, mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.pt;
}

static MndValue mnd_bi_alloc(MndValue n, MndValue fill) {
    int64_t k = mnd_len_arg(n, "alloc()");
    if (k < 0) mnd_panic("ptr length must not be negative");
    /* v1.25: the slots live in the calling thread's chain, so alloc() from
     * a thread no longer bumps the shared global arena. */
    MndValue *slots = (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)(k > 0 ? k : 1));
    for (int64_t i = 0; i < k; i++) slots[i] = fill;
    MndPtr *p = (MndPtr *)mnd_alloc(sizeof(MndPtr));
    p->slots = slots;
    p->gen = 0;
    p->len = k;
    p->off = 0;
    p->owner = NULL;
    return mnd_ptr_val(p);
}

static MndValue mnd_bi_arena_new(void) {
    MndArena *a = mnd_alloc(sizeof(MndArena));
    a->freed = 0;
    a->total = 0;
    a->chunks = NULL;
    a->nchunks = 0;
    a->ccap = 0;
    a->cur = NULL;
    a->left = 0;
    a->since = 0;
    a->gen = 0;
    return mnd_arena_v(a);
}

static MndValue mnd_bi_arena_alloc(MndValue a, MndValue n, MndValue fill) {
    MndArena *ar = mnd_arena_arg(a, "arena_alloc()");
    int64_t k = mnd_len_arg(n, "arena_alloc()");
    if (ar->freed) mnd_panic("use of a freed arena");
    if (k < 0) mnd_panic("ptr length must not be negative");
    ar->total += k * 16;
    return mnd_ptr_new(ar, k, fill);
}

static MndValue mnd_bi_arena_free(MndValue a) {
    MndArena *ar = mnd_arena_arg(a, "arena_free()");
    if (ar->freed) mnd_panic("double free of an arena");
    ar->freed = 1;
    for (int64_t i = 0; i < ar->nchunks; i++) free(ar->chunks[i]);
    ar->nchunks = 0;
    ar->chunks = NULL;
    ar->cur = NULL;
    ar->left = 0;
    return mnd_int_v(ar->total);
}

static MndValue mnd_bi_alloc_new(MndValue a) {
    if (a.tag != MND_ARENA) mnd_panic("alloc_new() expects an `Arena`");
    MndArena *ar = a.u.ar;
    if (ar->freed) mnd_panic("use of a freed arena");
    MndAlloc *al = (MndAlloc *)mnd_alloc(sizeof(MndAlloc));
    al->ar = ar;
    MndValue r;
    r.tag = MND_ALLOC;
    r.u.al = al;
    return r;
}

static MndArena *mnd_alloc_arg(MndValue v, const char *who) {
    if (v.tag != MND_ALLOC) {
        char msg[192];
        snprintf(msg, sizeof(msg), "%s expects an `Allocator`, found `%s`", who, mnd_type_name(v));
        mnd_panic(msg);
    }
    return v.u.al->ar;
}

static MndValue mnd_bi_alloc_alloc(MndValue alv, MndValue n, MndValue fill) {
    MndArena *ar = mnd_alloc_arg(alv, "alloc_alloc()");
    int64_t k = mnd_len_arg(n, "alloc_alloc()");
    if (ar->freed) mnd_panic("use of a freed arena");
    if (k < 0) mnd_panic("ptr length must not be negative");
    ar->total += k * 16;
    return mnd_ptr_new(ar, k, fill);
}

static MndValue mnd_bi_alloc_reset(MndValue alv) {
    MndArena *ar = mnd_alloc_arg(alv, "alloc_reset()");
    if (ar->freed) mnd_panic("use of a freed arena");
    int64_t released = ar->total - ar->since;
    ar->since = ar->total;
    ar->gen = ar->gen + 1;
    for (int64_t i = 0; i < ar->nchunks; i++) free(ar->chunks[i]);
    ar->nchunks = 0;
    ar->chunks = NULL;
    ar->ccap = 0;
    ar->cur = NULL;
    ar->left = 0;
    return mnd_int_v(released);
}

static MndValue mnd_bi_alloc_free(MndValue alv) {
    MndArena *ar = mnd_alloc_arg(alv, "alloc_free()");
    if (ar->freed) mnd_panic("double free of an arena");
    ar->freed = 1;
    for (int64_t i = 0; i < ar->nchunks; i++) free(ar->chunks[i]);
    ar->nchunks = 0;
    ar->chunks = NULL;
    ar->cur = NULL;
    ar->left = 0;
    return mnd_int_v(ar->total);
}

static MndValue mnd_bi_alloc_total(MndValue alv) {
    MndArena *ar = mnd_alloc_arg(alv, "alloc_total()");
    return mnd_int_v(ar->total);
}

static MndValue mnd_bi_union_active(MndValue v) {
    if (v.tag != MND_UNION) mnd_panic("union_active() expects a union");
    return mnd_str_from_c(v.u.un->def->field_names[v.u.un->active]);
}
static MndValue mnd_bi_ptr_len(MndValue v) {
    MndPtr *p = mnd_ptr_arg(v, "ptr_len");
    mnd_ptr_check(p);
    return mnd_int_v(p->len);
}

static MndValue mnd_bi_is_null(MndValue v) {
    if (v.tag == MND_NIL) return mnd_bool_v(1);
    if (v.tag != MND_PTR) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected a `ptr` in `is_null`, found `%s`",
                 mnd_type_name(v));
        mnd_panic(msg);
    }
    return mnd_bool_v(0);
}

/* ---- builtins ---------------------------------------------------------- */

static MndValue mnd_bi_print(MndValue v) {
    MndStr *s = mnd_format(v, 0);
    fwrite(s->data, 1, (size_t)s->len, stdout);
    fputc('\n', stdout);
    return mnd_nil_v();
}

static MndValue mnd_bi_eprint(MndValue v) {
    MndStr *s = mnd_format(v, 0);
    fwrite(s->data, 1, (size_t)s->len, stderr);
    fputc('\n', stderr);
    return mnd_nil_v();
}

/* ---- system library (v1.26) ---------------------------------------- */

static char **mnd_argv_c(MndValue argv, const char *who) {
    if (argv.tag != MND_LIST || argv.u.l->len < 1)
        mnd_panic(who);
    char **av = (char **)mnd_alloc(sizeof(char *) * (size_t)(argv.u.l->len + 1));
    for (int64_t i = 0; i < argv.u.l->len; i++) {
        if (argv.u.l->items[i].tag != MND_STR)
            mnd_panic(who);
        av[i] = argv.u.l->items[i].u.s->data;
    }
    av[argv.u.l->len] = NULL;
    return av;
}

static int64_t mnd_vtime_clock = 0;
static int mnd_vtime_mode = 0;
static int64_t mnd_vtime_slot_ns = 0;

static int64_t mnd_real_mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int64_t mnd_real_mono_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static MndValue mnd_bi_now_millis(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return mnd_int_v((int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
}

static MndValue mnd_bi_mono_millis(void) {
    if (mnd_coop_wanted()) return mnd_coop_mono();
    int mode = __atomic_load_n(&mnd_vtime_mode, __ATOMIC_ACQUIRE);
    if (mode == 0) {
        const char *env = getenv("MANDELA_VTIME");
        mode = (env != NULL && env[0] != '\0' && strcmp(env, "0") != 0) ? 1 : 2;
        if (mode == 1) {
            __atomic_store_n(&mnd_vtime_clock, mnd_real_mono_ms(), __ATOMIC_RELAXED);
            __atomic_store_n(&mnd_vtime_slot_ns, mnd_real_mono_ns(), __ATOMIC_RELAXED);
        }
        __atomic_store_n(&mnd_vtime_mode, mode, __ATOMIC_RELEASE);
    }
    if (mode == 1) {
        int64_t slot = __atomic_add_fetch(&mnd_vtime_slot_ns, 50000, __ATOMIC_RELAXED);
        while (mnd_real_mono_ns() < slot) {
        }
        return mnd_int_v(__atomic_add_fetch(&mnd_vtime_clock, 1, __ATOMIC_RELAXED));
    }
    return mnd_int_v(mnd_real_mono_ms());
}


/* ---- v1.43: sockets, signals, shared memory, poll --------------- */

static int64_t mnd_fd_arg(MndValue v, const char *who) {
    if (v.tag != MND_INT)
        mnd_panic(who);
    return v.u.i;
}

static MndBytes *mnd_bytes_arg(MndValue v, const char *who) {
    if (v.tag != MND_BYTES)
        mnd_panic(who);
    return v.u.by;
}

#ifdef _WIN32
static void mnd_sock_init(void) {
    static int done = 0;
    if (!done) {
        WSADATA wd;
        WSAStartup(MAKEWORD(2, 2), &wd);
        done = 1;
    }
}
#else
static void mnd_sock_init(void) {
}
#endif

static MndValue mnd_bi_tcp_listen(MndValue port) {
    int64_t p = mnd_as_i64(port);
    if (p < 0 || p > 65535)
        mnd_panic("tcp_listen: port must be in 0..65535");
    mnd_sock_init();
    mnd_sock fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == MND_SOCK_BAD)
        mnd_panic("tcp_listen: socket failed");
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, (char *)&one, sizeof(one));
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    sa.sin_port = htons((uint16_t)p);
    if (bind(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        mnd_sock_close(fd);
        mnd_panic("tcp_listen: bind failed");
    }
    if (listen(fd, 64) != 0) {
        mnd_sock_close(fd);
        mnd_panic("tcp_listen: listen failed");
    }
    return mnd_int_v(MND_SOCK_INT(fd));
}

static MndValue mnd_bi_tcp_accept(MndValue fdv) {
    mnd_sock_init();
    mnd_sock fd = MND_INT_SOCK(mnd_fd_arg(fdv, "tcp_accept expects an int fd"));
    for (;;) {
        mnd_sock c = accept(fd, NULL, NULL);
        if (c != MND_SOCK_BAD)
            return mnd_int_v(MND_SOCK_INT(c));
#ifdef _WIN32
        if (WSAGetLastError() != WSAEINTR)
            mnd_panic("tcp_accept: failed");
#else
        if (errno != EINTR)
            mnd_panic("tcp_accept: failed");
#endif
    }
}

static MndValue mnd_bi_tcp_connect(MndValue host, MndValue port) {
    if (host.tag != MND_STR)
        mnd_panic("tcp_connect expects a str host");
    int64_t p = mnd_as_i64(port);
    if (p <= 0 || p > 65535)
        mnd_panic("tcp_connect: port must be in 1..65535");
    char pstr[16];
    snprintf(pstr, sizeof(pstr), "%d", (int)p);
    struct addrinfo hints;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    struct addrinfo *res = NULL;
    mnd_sock_init();
    if (getaddrinfo(host.u.s->data, pstr, &hints, &res) != 0 || res == NULL)
        mnd_panic("tcp_connect: cannot resolve host");
    mnd_sock fd = MND_SOCK_BAD;
    for (struct addrinfo *ai = res; ai != NULL; ai = ai->ai_next) {
        fd = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (fd == MND_SOCK_BAD)
            continue;
        if (connect(fd, ai->ai_addr, ai->ai_addrlen) == 0)
            break;
        mnd_sock_close(fd);
        fd = MND_SOCK_BAD;
    }
    freeaddrinfo(res);
    if (fd == MND_SOCK_BAD)
        mnd_panic("tcp_connect: cannot connect");
    return mnd_int_v(MND_SOCK_INT(fd));
}

static MndValue mnd_bi_unix_listen(MndValue pathv) {
#ifdef _WIN32
    (void)pathv;
    mnd_panic("unix_listen is not supported on windows");
    return mnd_nil_v();
#else
    if (pathv.tag != MND_STR)
        mnd_panic("unix_listen expects a str path");
    const char *p = pathv.u.s->data;
    if (strlen(p) == 0 || strlen(p) >= 108)
        mnd_panic("unix_listen: path is empty or too long");
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0)
        mnd_panic("unix_listen: socket failed");
    unlink(p);
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    strncpy(sa.sun_path, p, sizeof(sa.sun_path) - 1);
    if (bind(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        mnd_panic("unix_listen: bind failed");
    }
    if (listen(fd, 64) != 0) {
        close(fd);
        mnd_panic("unix_listen: listen failed");
    }
    return mnd_int_v(fd);
#endif
}

static MndValue mnd_bi_unix_connect(MndValue pathv) {
#ifdef _WIN32
    (void)pathv;
    mnd_panic("unix_connect is not supported on windows");
    return mnd_nil_v();
#else
    if (pathv.tag != MND_STR)
        mnd_panic("unix_connect expects a str path");
    const char *p = pathv.u.s->data;
    if (strlen(p) == 0 || strlen(p) >= 108)
        mnd_panic("unix_connect: path is empty or too long");
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0)
        mnd_panic("unix_connect: socket failed");
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    strncpy(sa.sun_path, p, sizeof(sa.sun_path) - 1);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        mnd_panic("unix_connect: cannot connect");
    }
    return mnd_int_v(fd);
#endif
}

static MndValue mnd_bi_sock_send(MndValue fdv, MndValue data) {
    mnd_sock fd = MND_INT_SOCK(mnd_fd_arg(fdv, "sock_send expects an int fd"));
    MndBytes *b = mnd_bytes_arg(data, "sock_send expects bytes");
    mnd_sock_init();
    size_t off = 0;
    while (off < (size_t)b->len) {
        ssize_t r = mnd_send(fd, b->data + off, (size_t)b->len - off);
        if (r < 0) {
            if (errno == EINTR)
                continue;
            mnd_panic("sock_send: failed");
        }
        off += (size_t)r;
    }
    return mnd_int_v((int64_t)off);
}

static MndValue mnd_bi_sock_recv(MndValue fdv, MndValue maxv) {
    mnd_sock fd = MND_INT_SOCK(mnd_fd_arg(fdv, "sock_recv expects an int fd"));
    int64_t mx = mnd_as_i64(maxv);
    if (mx <= 0)
        mnd_panic("sock_recv: length must be positive");
    MndBytes *b = (MndBytes *)mnd_alloc(sizeof(MndBytes));
    b->len = 0;
    b->data = (unsigned char *)mnd_alloc((size_t)mx);
    mnd_sock_init();
    for (;;) {
        ssize_t r = mnd_recv(fd, b->data, (size_t)mx);
        if (r >= 0) {
            b->len = (int64_t)r;
            break;
        }
        if (errno != EINTR)
            mnd_panic("sock_recv: failed");
    }
    return mnd_bytes_val(b);
}

static MndValue mnd_bi_sock_port(MndValue fdv) {
    mnd_sock fd = MND_INT_SOCK(mnd_fd_arg(fdv, "sock_port expects an int fd"));
    struct sockaddr_storage ss;
    socklen_t sl = (socklen_t)sizeof(ss);
    mnd_sock_init();
    if (getsockname(fd, (struct sockaddr *)&ss, &sl) != 0)
        mnd_panic("sock_port: getsockname failed");
    if (ss.ss_family == AF_INET)
        return mnd_int_v(ntohs(((struct sockaddr_in *)&ss)->sin_port));
    if (ss.ss_family == AF_INET6)
        return mnd_int_v(ntohs(((struct sockaddr_in6 *)&ss)->sin6_port));
    return mnd_int_v(0);
}

static MndValue mnd_bi_fd_read(MndValue fdv, MndValue maxv) {
    int fd = (int)mnd_fd_arg(fdv, "fd_read expects an int fd");
    int64_t mx = mnd_as_i64(maxv);
    if (mx <= 0)
        mnd_panic("fd_read: length must be positive");
    MndBytes *b = (MndBytes *)mnd_alloc(sizeof(MndBytes));
    b->len = 0;
    b->data = (unsigned char *)mnd_alloc((size_t)mx);
    for (;;) {
        ssize_t r = read(fd, b->data, (size_t)mx);
        if (r >= 0) {
            b->len = (int64_t)r;
            break;
        }
        if (errno != EINTR)
            mnd_panic("fd_read: failed");
    }
    return mnd_bytes_val(b);
}

static MndValue mnd_bi_fd_write(MndValue fdv, MndValue data) {
    int fd = (int)mnd_fd_arg(fdv, "fd_write expects an int fd");
    MndBytes *b = mnd_bytes_arg(data, "fd_write expects bytes");
    size_t off = 0;
    while (off < (size_t)b->len) {
        ssize_t r = write(fd, b->data + off, (size_t)b->len - off);
        if (r < 0) {
            if (errno == EINTR)
                continue;
            mnd_panic("fd_write: failed");
        }
        off += (size_t)r;
    }
    return mnd_int_v((int64_t)off);
}

static MndValue mnd_bi_fd_close(MndValue fdv) {
    int fd = (int)mnd_fd_arg(fdv, "fd_close expects an int fd");
    close(fd);
    return mnd_nil_v();
}

#ifdef _WIN32
static MndValue mnd_bi_sig_watch(MndValue sig) {
    (void)sig;
    mnd_panic("sig_watch is not supported on windows");
    return mnd_nil_v();
}

static MndValue mnd_bi_sig_last(void) {
    return mnd_int_v(0);
}

static MndValue mnd_bi_sig_default(MndValue sig) {
    (void)sig;
    mnd_panic("sig_default is not supported on windows");
    return mnd_nil_v();
}

static MndValue mnd_bi_raise_sig(MndValue sig) {
    (void)sig;
    mnd_panic("raise_sig is not supported on windows");
    return mnd_int_v(-1);
}

static MndValue mnd_bi_pid_kill(MndValue pid, MndValue sig) {
    (void)pid;
    (void)sig;
    mnd_panic("pid_kill is not supported on windows");
    return mnd_int_v(-1);
}
#else
static volatile sig_atomic_t mnd_sig_last = 0;

static void mnd_sig_catcher(int sig) {
    mnd_sig_last = sig;
}

static int mnd_sig_ok(int64_t s) {
    return s == SIGHUP || s == SIGINT || s == SIGTERM ||
           s == SIGUSR1 || s == SIGUSR2;
}

static MndValue mnd_bi_sig_watch(MndValue sig) {
    int64_t s = mnd_as_i64(sig);
    if (!mnd_sig_ok(s))
        mnd_panic("sig_watch: unsupported signal (use 1, 2, 10, 12, 15)");
    signal((int)s, mnd_sig_catcher);
    return mnd_nil_v();
}

static MndValue mnd_bi_sig_last(void) {
    return mnd_int_v((int64_t)mnd_sig_last);
}

static MndValue mnd_bi_sig_default(MndValue sig) {
    int64_t s = mnd_as_i64(sig);
    if (!mnd_sig_ok(s))
        mnd_panic("sig_default: unsupported signal (use 1, 2, 10, 12, 15)");
    signal((int)s, SIG_DFL);
    return mnd_nil_v();
}

static MndValue mnd_bi_raise_sig(MndValue sig) {
    int64_t s = mnd_as_i64(sig);
    if (s < 1 || s > 31)
        mnd_panic("raise_sig: signal must be in 1..31");
    return mnd_int_v(raise((int)s));
}

static MndValue mnd_bi_pid_kill(MndValue pid, MndValue sig) {
    int64_t p = mnd_as_i64(pid);
    int64_t s = mnd_as_i64(sig);
    if (s < 1 || s > 31)
        mnd_panic("pid_kill: signal must be in 1..31");
    return mnd_int_v(kill((pid_t)p, (int)s));
}
#endif

static void mnd_shm_name_ok(MndValue v, const char *who) {
    if (v.tag != MND_STR)
        mnd_panic(who);
    const char *p = v.u.s->data;
    if (strlen(p) == 0 || strlen(p) >= 200)
        mnd_panic("shared memory name must be 1..199 chars");
    if (strchr(p, '/'))
        mnd_panic("shared memory name must not contain '/'");
}


#define MND_SHM_CAP 256
static struct { int64_t addr; int64_t size; } mnd_shm_reg[MND_SHM_CAP];
static int64_t mnd_shm_n = 0;

static int64_t mnd_shm_find(int64_t a) {
    for (int64_t i = 0; i < mnd_shm_n; i++)
        if (mnd_shm_reg[i].addr == a)
            return i;
    mnd_panic("unknown shared memory handle");
    return -1;
}

static MndValue mnd_bi_shm_create(MndValue name, MndValue size) {
    mnd_shm_name_ok(name, "shm_create expects a str name");
    int64_t sz = mnd_as_i64(size);
    if (sz <= 0)
        mnd_panic("shm_create: size must be positive");
#ifdef _WIN32
    HANDLE h = CreateFileMappingA(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE,
                                  (DWORD)(((uint64_t)sz) >> 32),
                                  (DWORD)(sz & 0xffffffff), name.u.s->data);
    if (h == NULL)
        mnd_panic("shm_create: CreateFileMapping failed");
    return mnd_int_v((int64_t)(intptr_t)h);
#else
    int fd = shm_open(name.u.s->data, O_CREAT | O_RDWR, 0600);
    if (fd < 0)
        mnd_panic("shm_create: shm_open failed");
    if (ftruncate(fd, (off_t)sz) != 0) {
        close(fd);
        mnd_panic("shm_create: ftruncate failed");
    }
    return mnd_int_v(fd);
#endif
}

static MndValue mnd_bi_shm_map(MndValue fdv, MndValue size, MndValue writable) {
    int64_t sz = mnd_as_i64(size);
    if (sz <= 0)
        mnd_panic("shm_map: size must be positive");
    if (writable.tag != MND_BOOL)
        mnd_panic("shm_map expects a bool writable flag");
#ifdef _WIN32
    HANDLE h = (HANDLE)(intptr_t)mnd_fd_arg(fdv, "shm_map expects an int fd");
    DWORD acc = writable.u.b ? FILE_MAP_ALL_ACCESS : FILE_MAP_READ;
    void *map = MapViewOfFile(h, acc, 0, 0, (SIZE_T)sz);
    if (map == NULL)
        mnd_panic("shm_map: MapViewOfFile failed");
#else
    int fd = (int)mnd_fd_arg(fdv, "shm_map expects an int fd");
    int prot = PROT_READ | (writable.u.b ? PROT_WRITE : 0);
    void *map = mmap(NULL, (size_t)sz, prot, MAP_SHARED, fd, 0);
    if (map == MAP_FAILED)
        mnd_panic("shm_map: mmap failed");
#endif
    if (mnd_shm_n >= MND_SHM_CAP)
        mnd_panic("too many shared memory mappings");
    mnd_shm_reg[mnd_shm_n].addr = (int64_t)(intptr_t)map;
    mnd_shm_reg[mnd_shm_n].size = sz;
    mnd_shm_n++;
    return mnd_int_v((int64_t)(intptr_t)map);
}

static MndValue mnd_bi_shm_unmap(MndValue addr) {
    int64_t a = mnd_fd_arg(addr, "shm_unmap expects an int handle");
    int64_t i = mnd_shm_find(a);
#ifdef _WIN32
    if (!UnmapViewOfFile((void *)(intptr_t)a))
        mnd_panic("shm_unmap: UnmapViewOfFile failed");
#else
    if (munmap((void *)(intptr_t)a, (size_t)mnd_shm_reg[i].size) != 0)
        mnd_panic("shm_unmap: munmap failed");
#endif
    mnd_shm_reg[i] = mnd_shm_reg[mnd_shm_n - 1];
    mnd_shm_n--;
    return mnd_nil_v();
}

static MndValue mnd_bi_shm_get_i64(MndValue addr, MndValue idx) {
    int64_t a = mnd_fd_arg(addr, "shm_get_i64 expects an int handle");
    int64_t i = mnd_as_i64(idx);
    int64_t r = mnd_shm_find(a);
    if (i < 0 || i * 8 + 8 > mnd_shm_reg[r].size)
        mnd_panic("shm_get_i64: index out of range");
    int64_t out;
    memcpy(&out, (char *)(intptr_t)a + i * 8, 8);
    return mnd_int_v(out);
}

static MndValue mnd_bi_shm_set_i64(MndValue addr, MndValue idx, MndValue val) {
    int64_t a = mnd_fd_arg(addr, "shm_set_i64 expects an int handle");
    int64_t i = mnd_as_i64(idx);
    int64_t v = mnd_as_i64(val);
    int64_t r = mnd_shm_find(a);
    if (i < 0 || i * 8 + 8 > mnd_shm_reg[r].size)
        mnd_panic("shm_set_i64: index out of range");
    memcpy((char *)(intptr_t)a + i * 8, &v, 8);
    return mnd_nil_v();
}

static MndValue mnd_bi_shm_unlink(MndValue name) {
    mnd_shm_name_ok(name, "shm_unlink expects a str name");
#ifndef _WIN32
    shm_unlink(name.u.s->data);
#endif
    return mnd_nil_v();
}

static MndValue mnd_bi_poll_read(MndValue fdv, MndValue to) {
#ifdef _WIN32
    (void)fdv;
    (void)to;
    mnd_panic("poll_read is not supported on windows");
    return mnd_int_v(0);
#else
    int fd = (int)mnd_fd_arg(fdv, "poll_read expects an int fd");
    int64_t t = mnd_as_i64(to);
    struct pollfd p;
    p.fd = fd;
    p.events = POLLIN;
    p.revents = 0;
    for (;;) {
        int r = poll(&p, 1, t < 0 ? -1 : (int)t);
        if (r > 0)
            return mnd_int_v((p.revents & (POLLIN | POLLERR | POLLHUP)) ? 1 : 0);
        if (r == 0)
            return mnd_int_v(0);
        if (errno != EINTR)
            mnd_panic("poll_read: failed");
    }
#endif
}

static MndValue mnd_bi_poll_write(MndValue fdv, MndValue to) {
#ifdef _WIN32
    (void)fdv;
    (void)to;
    mnd_panic("poll_write is not supported on windows");
    return mnd_int_v(0);
#else
    int fd = (int)mnd_fd_arg(fdv, "poll_write expects an int fd");
    int64_t t = mnd_as_i64(to);
    struct pollfd p;
    p.fd = fd;
    p.events = POLLOUT;
    p.revents = 0;
    for (;;) {
        int r = poll(&p, 1, t < 0 ? -1 : (int)t);
        if (r > 0)
            return mnd_int_v((p.revents & (POLLOUT | POLLERR | POLLHUP)) ? 1 : 0);
        if (r == 0)
            return mnd_int_v(0);
        if (errno != EINTR)
            mnd_panic("poll_write: failed");
    }
#endif
}

static MndValue mnd_bi_poll_many(MndValue reads, MndValue writes, MndValue to) {
#ifdef _WIN32
    (void)reads;
    (void)writes;
    (void)to;
    mnd_panic("poll_many is not supported on windows");
    return mnd_int_v(0);
#else
    if (reads.tag != MND_LIST || writes.tag != MND_LIST)
        mnd_panic("poll_many expects two lists of int fds");
    int64_t t = mnd_as_i64(to);
    int64_t n1 = reads.u.l->len;
    int64_t n2 = writes.u.l->len;
    int64_t total = n1 + n2;
    struct pollfd *pf = (struct pollfd *)mnd_alloc(
        sizeof(struct pollfd) * (size_t)(total > 0 ? total : 1));
    for (int64_t i = 0; i < n1; i++) {
        if (reads.u.l->items[i].tag != MND_INT)
            mnd_panic("poll_many expects two lists of int fds");
        pf[i].fd = (int)reads.u.l->items[i].u.i;
        pf[i].events = POLLIN;
        pf[i].revents = 0;
    }
    for (int64_t j = 0; j < n2; j++) {
        if (writes.u.l->items[j].tag != MND_INT)
            mnd_panic("poll_many expects two lists of int fds");
        pf[n1 + j].fd = (int)writes.u.l->items[j].u.i;
        pf[n1 + j].events = POLLOUT;
        pf[n1 + j].revents = 0;
    }
    for (;;) {
        int r = poll(pf, (nfds_t)total, t < 0 ? -1 : (int)t);
        if (r >= 0)
            break;
        if (errno != EINTR)
            mnd_panic("poll_many: failed");
    }
    MndValue *out = (MndValue *)mnd_alloc(
        sizeof(MndValue) * (size_t)(total > 0 ? total : 1));
    for (int64_t i = 0; i < n1; i++)
        out[i] = mnd_int_v((pf[i].revents & (POLLIN | POLLERR | POLLHUP)) ? 1 : 0);
    for (int64_t j = 0; j < n2; j++)
        out[n1 + j] = mnd_int_v((pf[n1 + j].revents & (POLLOUT | POLLERR | POLLHUP)) ? 2 : 0);
    return mnd_list_lit(total, out);
#endif
}

static MndValue mnd_bi_pipe_pair(void) {
#ifdef _WIN32
    mnd_panic("pipe_pair is not supported on windows");
    return mnd_int_v(0);
#else
    int fds[2];
    if (pipe(fds) != 0)
        mnd_panic("pipe_pair: pipe failed");
    MndValue items[2];
    items[0] = mnd_int_v(fds[0]);
    items[1] = mnd_int_v(fds[1]);
    return mnd_list_lit(2, items);
#endif
}

static MndValue mnd_bi_env_get(MndValue name) {
    if (name.tag != MND_STR)
        mnd_panic("env_get expects a str");
    const char *v = getenv(name.u.s->data);
    return mnd_str_from_c(v == NULL ? "" : v);
}

static MndValue mnd_bi_env_set(MndValue name, MndValue value) {
    if (name.tag != MND_STR)
        mnd_panic("env_set expects a str name");
    if (value.tag != MND_STR)
        mnd_panic("env_set expects a str value");
#ifdef _WIN32
    size_t need = strlen(name.u.s->data) + strlen(value.u.s->data) + 2;
    char *kv = (char *)mnd_alloc(need);
    snprintf(kv, need, "%s=%s", name.u.s->data, value.u.s->data);
    _putenv(kv);
#else
    setenv(name.u.s->data, value.u.s->data, 1);
#endif
    return mnd_nil_v();
}

#ifdef _WIN32
static char *mnd_win_cmdline(char **av) {
    size_t cap = 8;
    for (int i = 0; av[i] != NULL; i++)
        cap += strlen(av[i]) + 4;
    char *cmd = (char *)mnd_alloc(cap);
    size_t o = 0;
    for (int i = 0; av[i] != NULL; i++) {
        if (i > 0)
            cmd[o++] = ' ';
        cmd[o++] = '"';
        for (const char *p = av[i]; *p; p++) {
            if (*p == '"')
                cmd[o++] = '\\';
            cmd[o++] = *p;
        }
        cmd[o++] = '"';
    }
    cmd[o] = 0;
    return cmd;
}

static int mnd_win_run(char **av, void *out_read_v, void *out_write_v) {
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    HANDLE out_read = (HANDLE)out_read_v;
    HANDLE out_write = (HANDLE)out_write_v;
    if (out_write != NULL) {
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdOutput = out_write;
        si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
        si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    }
    char *cmd = mnd_win_cmdline(av);
    if (!CreateProcessA(NULL, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) {
        mnd_panic("exec: CreateProcess failed");
        return -1;
    }
    if (out_write != NULL)
        CloseHandle(out_write);
    if (out_read != NULL) {
        DWORD n = 0;
        char chunk[4096];
        while (ReadFile(out_read, chunk, sizeof(chunk), &n, NULL) && n > 0) {
            fwrite(chunk, 1, (size_t)n, stdout);
        }
        CloseHandle(out_read);
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int)code;
}
#endif

static MndValue mnd_bi_exec(MndValue argv) {
    char **av = mnd_argv_c(argv, "exec expects a non-empty list of strings");
#ifdef _WIN32
    return mnd_int_v(mnd_win_run(av, NULL, NULL));
#else
    pid_t pid = fork();
    if (pid < 0)
        mnd_panic("exec: fork failed");
    if (pid == 0) {
        execvp(av[0], av);
        _exit(127);
    }
    int st = 0;
    waitpid(pid, &st, 0);
    return mnd_int_v(WIFEXITED(st) ? WEXITSTATUS(st) : -1);
#endif
}

static MndValue mnd_bi_exec_capture(MndValue argv) {
    char **av = mnd_argv_c(argv, "exec_capture expects a non-empty list of strings");
#ifdef _WIN32
    SECURITY_ATTRIBUTES sa;
    memset(&sa, 0, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE rd = NULL, wr = NULL;
    if (!CreatePipe(&rd, &wr, &sa, 0))
        mnd_panic("exec_capture: CreatePipe failed");
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOA si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdOutput = wr;
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    char *cmd = mnd_win_cmdline(av);
    if (!CreateProcessA(NULL, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) {
        mnd_panic("exec_capture: CreateProcess failed");
    }
    CloseHandle(wr);
    MndBuf buf = {NULL, 0, 0};
    char chunk[4096];
    DWORD n = 0;
    while (ReadFile(rd, chunk, sizeof(chunk), &n, NULL) && n > 0) {
        mnd_buf_need(&buf, (int64_t)n);
        memcpy(buf.data + buf.len, chunk, (size_t)n);
        buf.len += (int64_t)n;
    }
    CloseHandle(rd);
    WaitForSingleObject(pi.hProcess, INFINITE);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    mnd_buf_need(&buf, 1);
    buf.data[buf.len] = 0;
    return mnd_ptr_v(MND_STR, mnd_str_new(buf.data, buf.len));
#else
    int fds[2];
    if (pipe(fds) != 0)
        mnd_panic("exec_capture: pipe failed");
    pid_t pid = fork();
    if (pid < 0)
        mnd_panic("exec_capture: fork failed");
    if (pid == 0) {
        close(fds[0]);
        dup2(fds[1], 1);
        close(fds[1]);
        execvp(av[0], av);
        _exit(127);
    }
    close(fds[1]);
    MndBuf buf = {NULL, 0, 0};
    char chunk[4096];
    ssize_t r;
    while ((r = read(fds[0], chunk, sizeof(chunk))) > 0) {
        mnd_buf_need(&buf, r);
        memcpy(buf.data + buf.len, chunk, (size_t)r);
        buf.len += r;
    }
    close(fds[0]);
    int st = 0;
    waitpid(pid, &st, 0);
    (void)st;
    mnd_buf_need(&buf, 1);
    buf.data[buf.len] = 0;
    return mnd_ptr_v(MND_STR, mnd_str_new(buf.data, buf.len));
#endif
}

static int mnd_entry_cmp(const void *a, const void *b) {
    MndStr *x = *(MndStr *const *)a;
    MndStr *y = *(MndStr *const *)b;
    if (x->len == y->len && memcmp(x->data, y->data, (size_t)x->len) == 0)
        return 0;
    return mnd_str_cmp(x, y) ? -1 : 1;
}

static MndValue mnd_bi_list_dir(MndValue path) {
    if (path.tag != MND_STR)
        mnd_panic("list_dir expects a str");
    DIR *d = opendir(path.u.s->data);
    if (d == NULL) {
        char msg[320];
        snprintf(msg, sizeof(msg), "list_dir: cannot open directory `%s`",
                 path.u.s->data);
        mnd_panic(msg);
    }
    int64_t cap = 16;
    int64_t n = 0;
    MndStr **names = (MndStr **)malloc(sizeof(MndStr *) * (size_t)cap);
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        int64_t l = (int64_t)strlen(de->d_name);
        if (l == 1 && de->d_name[0] == '.') continue;
        if (l == 2 && de->d_name[0] == '.' && de->d_name[1] == '.') continue;
        if (n == cap) {
            cap *= 2;
            names = (MndStr **)realloc(names, sizeof(MndStr *) * (size_t)cap);
        }
        names[n] = mnd_str_new(de->d_name, l);
        n++;
    }
    closedir(d);
    qsort(names, (size_t)n, sizeof(MndStr *), mnd_entry_cmp);
    MndValue *items = n > 0 ? (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)n) : NULL;
    for (int64_t i = 0; i < n; i++) items[i] = mnd_ptr_v(MND_STR, names[i]);
    free(names);
    return mnd_list_lit(n, items);
}

static MndValue mnd_bi_file_size(MndValue path) {
    if (path.tag != MND_STR)
        mnd_panic("file_size expects a str");
    struct stat st;
    if (stat(path.u.s->data, &st) != 0)
        return mnd_int_v(-1);
    return mnd_int_v((int64_t)st.st_size);
}

static MndValue mnd_bi_rename_file(MndValue a, MndValue b) {
    if (a.tag != MND_STR || b.tag != MND_STR)
        mnd_panic("rename_file expects two str paths");
    return mnd_bool_v(rename(a.u.s->data, b.u.s->data) == 0);
}

static MndValue mnd_bi_remove_file(MndValue p) {
    if (p.tag != MND_STR)
        mnd_panic("remove_file expects a str path");
    return mnd_bool_v(remove(p.u.s->data) == 0);
}

static MndValue mnd_bi_bytes_new(MndValue n, MndValue fill) {
    int64_t k = mnd_len_arg(n, "bytes_new()");
    if (k < 0)
        mnd_panic("bytes length must not be negative");
    int64_t f = mnd_as_i64(fill);
    if (f < 0 || f > 255)
        mnd_panic("byte value must be in 0..255");
    MndBytes *b = (MndBytes *)mnd_alloc(sizeof(MndBytes));
    b->len = k;
    b->data = k > 0 ? (unsigned char *)mnd_alloc((size_t)k) : NULL;
    if (k > 0)
        memset(b->data, (int)f, (size_t)k);
    return mnd_bytes_val(b);
}

static MndValue mnd_bi_bytes_len(MndValue b) {
    if (b.tag != MND_BYTES)
        mnd_panic("bytes_len expects bytes");
    return mnd_int_v(b.u.by->len);
}

static MndValue mnd_bi_bytes_get(MndValue b, MndValue i) {
    if (b.tag != MND_BYTES)
        mnd_panic("bytes_get expects bytes");
    int64_t k = mnd_as_i64(i);
    if (k < 0 || k >= b.u.by->len)
        mnd_panic_index(b.u.by->len, k);
    return mnd_int_v((int64_t)b.u.by->data[k]);
}

static MndValue mnd_bi_bytes_set(MndValue b, MndValue i, MndValue val) {
    if (b.tag != MND_BYTES)
        mnd_panic("bytes_set expects bytes");
    int64_t k = mnd_as_i64(i);
    if (k < 0 || k >= b.u.by->len)
        mnd_panic_index(b.u.by->len, k);
    int64_t f = mnd_as_i64(val);
    if (f < 0 || f > 255)
        mnd_panic("byte value must be in 0..255");
    b.u.by->data[k] = (unsigned char)f;
    return mnd_nil_v();
}

static MndValue mnd_bi_str_to_bytes(MndValue s) {
    if (s.tag != MND_STR)
        mnd_panic("str_to_bytes expects a str");
    MndBytes *b = (MndBytes *)mnd_alloc(sizeof(MndBytes));
    b->len = s.u.s->len;
    b->data = s.u.s->len > 0 ? (unsigned char *)mnd_alloc((size_t)s.u.s->len) : NULL;
    if (s.u.s->len > 0)
        memcpy(b->data, s.u.s->data, (size_t)s.u.s->len);
    return mnd_bytes_val(b);
}

static MndValue mnd_bi_bytes_to_str(MndValue b) {
    if (b.tag != MND_BYTES)
        mnd_panic("bytes_to_str expects bytes");
    return mnd_ptr_v(MND_STR, mnd_str_new((const char *)b.u.by->data, b.u.by->len));
}

static MndValue mnd_bi_read_chunk(MndValue n) {
    int64_t k = mnd_as_i64(n);
    if (k < 0)
        mnd_panic("read_chunk() expects a non-negative length");
    if (k == 0)
        return mnd_ptr_v(MND_STR, mnd_str_new("", 0));
    char *buf = (char *)malloc((size_t)k);
    if (buf == NULL)
        mnd_panic("read_chunk: out of memory");
    int64_t got = 0;
    while (got < k) {
        size_t r = fread(buf + got, 1, (size_t)(k - got), stdin);
        if (r == 0)
            break;
        got += (int64_t)r;
    }
    MndValue v = mnd_ptr_v(MND_STR, mnd_str_new(buf, got));
    free(buf);
    return v;
}

static MndValue mnd_bi_write_stdout(MndValue s) {
    if (s.tag != MND_STR)
        mnd_panic("write_stdout() expects a str");
    if (s.u.s->len > 0)
        fwrite(s.u.s->data, 1, (size_t)s.u.s->len, stdout);
    fflush(stdout);
    return mnd_nil_v();
}

/* ---- threads (v1.25) ---------------------------------------------- */

typedef struct MndMutex { pthread_mutex_t mx; } MndMutex;
typedef struct MndAtomic { int64_t v; } MndAtomic;

struct MndThreadRec {
    pthread_t pt;
    MndFiber *fib;
    int started;
    int done;
    int joined;
    MndChunk *chain;
    MndValue result;
    MndFnPair fp;
    MndValue *args;
    int64_t nargs;
};

static MndValue mnd_deep_copy(MndValue v);

static void *mnd_thread_body(void *arg) {
    MndThreadRec *rec = (MndThreadRec *)arg;
    mnd_chunks = rec->chain;
    MndValue f;
    f.tag = MND_FN;
    f.u.fnp = &rec->fp;
    rec->result = mnd_call_value(f, "spawn", rec->nargs, rec->args);
    rec->done = 1;
    rec->chain = mnd_chunks;
    return NULL;
}

/* Copies a value into the calling thread's chain. Arguments cross the
 * spawn boundary by deep copy, and so does the result at join(), which
 * makes every thread own its memory. Function pairs are copied but the
 * captured environment of a closure stays shared: captures must not be
 * mutated by threads. Mutexes and atomics are shared by design. */
static MndValue mnd_deep_copy(MndValue v) {
    switch (v.tag) {
    case MND_NIL:
    case MND_INT:
    case MND_FLOAT:
    case MND_BOOL:
    case MND_MUTEX:
    case MND_ATOMIC:
        return v;
    case MND_STR:
        return mnd_ptr_v(MND_STR, mnd_str_new(v.u.s->data, v.u.s->len));
    case MND_LIST: {
        MndValue *items = v.u.l->len > 0
            ? (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)v.u.l->len)
            : NULL;
        for (int64_t i = 0; i < v.u.l->len; i++)
            items[i] = mnd_deep_copy(v.u.l->items[i]);
        return mnd_list_lit(v.u.l->len, items);
    }
    case MND_ARR: {
        MndValue *items = v.u.l->len > 0
            ? (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)v.u.l->len)
            : NULL;
        for (int64_t i = 0; i < v.u.l->len; i++)
            items[i] = mnd_deep_copy(v.u.l->items[i]);
        return mnd_arr_lit(v.u.l->len, items);
    }
    case MND_SLICE:
        /* a slice is a view, not an owner: a copy of the handle still
         * watches the same slots */
        return v;
    case MND_OWN: {
        MndOwn *o = (MndOwn *)v.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        MndOwn *no = (MndOwn *)mnd_alloc(sizeof(MndOwn));
        no->len = o->len;
        no->freed = 0;
        no->slots = (MndValue *)malloc(sizeof(MndValue) * (size_t)(o->len > 0 ? o->len : 1));
        for (int64_t i = 0; i < o->len; i++)
            no->slots[i] = mnd_deep_copy(o->slots[i]);
        MndValue r;
        r.tag = MND_OWN;
        r.u.pt = (MndPtr *)no;
        return r;
    }
    case MND_STRUCT: {
        MndStruct *st = (MndStruct *)mnd_alloc(sizeof(MndStruct));
        st->def = v.u.st->def;
        st->fields = (MndValue *)mnd_alloc(sizeof(MndValue) *
            (size_t)(v.u.st->def->nfields > 0 ? v.u.st->def->nfields : 1));
        for (int64_t i = 0; i < v.u.st->def->nfields; i++)
            st->fields[i] = mnd_deep_copy(v.u.st->fields[i]);
        MndValue r;
        r.tag = MND_STRUCT;
        r.u.st = st;
        return r;
    }
    case MND_DICT: {
        MndValue *pairs = (MndValue *)mnd_alloc(sizeof(MndValue) *
            (size_t)(v.u.d->len * 2 > 0 ? v.u.d->len * 2 : 1));
        int64_t w = 0;
        for (int64_t i = 0; i < v.u.d->nent; i++) {
            MndEntry *e = &v.u.d->entries[i];
            if (!e->used) continue;
            pairs[w] = mnd_deep_copy(e->key);
            pairs[w + 1] = mnd_deep_copy(e->val);
            w += 2;
        }
        return mnd_dict_lit(w, pairs);
    }
    case MND_PTR: {
        MndPtr *p = (MndPtr *)mnd_alloc(sizeof(MndPtr));
        p->len = v.u.pt->len;
        p->off = 0;
        p->owner = NULL;
        p->gen = 0;
        p->slots = v.u.pt->len > 0
            ? (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)v.u.pt->len)
            : NULL;
        for (int64_t i = 0; i < v.u.pt->len; i++)
            p->slots[i] = mnd_deep_copy(v.u.pt->slots[v.u.pt->off + i]);
        return mnd_ptr_val(p);
    }
    case MND_BYTES: {
        MndBytes *nb = (MndBytes *)mnd_alloc(sizeof(MndBytes));
        nb->len = v.u.by->len;
        nb->data = v.u.by->len > 0
            ? (unsigned char *)mnd_alloc((size_t)v.u.by->len)
            : NULL;
        if (v.u.by->len > 0)
            memcpy(nb->data, v.u.by->data, (size_t)v.u.by->len);
        return mnd_bytes_val(nb);
    }
    case MND_UNION: {
        MndUnion *un = (MndUnion *)mnd_alloc(sizeof(MndUnion));
        un->def = v.u.un->def;
        un->active = v.u.un->active;
        un->val = mnd_deep_copy(v.u.un->val);
        MndValue r;
        r.tag = MND_UNION;
        r.u.un = un;
        return r;
    }
    case MND_ALLOC:
        mnd_panic("an allocator cannot cross a spawn boundary");
        return mnd_nil_v();
    case MND_ARENA:
        mnd_panic("an arena value cannot cross a spawn boundary");
        return mnd_nil_v();
    case MND_FN: {
        MndFnPair *fp = (MndFnPair *)mnd_alloc(sizeof(MndFnPair));
        *fp = *v.u.fnp;
        MndValue r;
        r.tag = MND_FN;
        r.u.fnp = fp;
        return r;
    }
    case MND_THREAD:
        mnd_panic("a thread handle cannot cross a spawn boundary");
        return mnd_nil_v();
    }
    return v;
}

/* v1.29: values cross a spawn boundary by reference; strings are
 * immutable and lists/dicts/structs are shared, so both threads see the
 * same objects (guard mutations with a Mutex). The walk rejects the two
 * values that can never be shared. */
static void mnd_share_check(MndValue v) {
    switch (v.tag) {
    case MND_LIST:
    case MND_ARR:
    case MND_SLICE:
        for (int64_t i = 0; i < v.u.l->len; i++)
            mnd_share_check(v.u.l->items[i]);
        return;
    case MND_OWN:
        mnd_panic("an owned buffer cannot cross a spawn boundary");
        return;
    case MND_STRUCT:
        for (int64_t i = 0; i < v.u.st->def->nfields; i++)
            mnd_share_check(v.u.st->fields[i]);
        return;
    case MND_DICT:
        for (int64_t i = 0; i < v.u.d->nent; i++) {
            if (!v.u.d->entries[i].used) continue;
            mnd_share_check(v.u.d->entries[i].key);
            mnd_share_check(v.u.d->entries[i].val);
        }
        return;
    case MND_PTR:
        for (int64_t i = 0; i < v.u.pt->len; i++)
            mnd_share_check(v.u.pt->slots[v.u.pt->off + i]);
        return;
    case MND_UNION:
        mnd_share_check(v.u.un->val);
        return;
    case MND_ALLOC:
        mnd_panic("an allocator cannot cross a spawn boundary");
        return;
    case MND_ARENA:
        mnd_panic("an arena value cannot cross a spawn boundary");
        return;
    case MND_THREAD:
        mnd_panic("a thread handle cannot cross a spawn boundary");
        return;
    default:
        return;
    }
}

/* v1.29: ptr[T] crosses the FFI boundary as an opaque C address. Only
 * address-backed pointers travel (extern returns, with NULL mapping to
 * nil); slot-backed views from alloc() point at Mandela values and are
 * rejected. */
static void *mnd_ffi_ptr_arg(MndValue v) {
    if (v.tag == MND_PTR) {
        if (v.u.pt->slots != NULL)
            mnd_panic("only opaque pointers cross the FFI boundary");
        return (void *)(intptr_t)v.u.pt->off;
    }
    if (v.tag == MND_NIL)
        return NULL;
    mnd_panic("FFI: a ptr argument must be a ptr or nil");
    return NULL;
}

static MndValue mnd_ffi_ptr_ret(void *p) {
    if (p == NULL)
        return mnd_nil_v();
    MndPtr *pt = (MndPtr *)mnd_alloc(sizeof(MndPtr));
    pt->len = 0;
    pt->off = (int64_t)(intptr_t)p;
    pt->owner = NULL;
    pt->gen = 0;
    pt->slots = NULL;
    return mnd_ptr_val(pt);
}

/* ---- coop fibers (v4.7) ------------------------------------------ */

#ifdef _WIN32
static int mnd_coop_wanted(void) { return 0; }
static void mnd_coop_ensure(void) { }
static void mnd_coop_yield(void) { }
static void mnd_coop_kill(void) { }
static MndValue mnd_coop_mono(void) { return mnd_int_v(mnd_real_mono_ms()); }
static MndValue mnd_coop_join(MndThreadRec *h) { (void)h; return mnd_nil_v(); }
#else
static MndFiber **mnd_coop_rot = NULL;
static int mnd_coop_nrot = 0;
static int mnd_coop_cap = 0;
static MndFiber *mnd_coop_cur = NULL;
static int mnd_coop_on = 0;
static int mnd_coop_done = 0;
static int64_t mnd_coop_clock = 0;
static void *mnd_coop_dead_stack = NULL;
static int64_t mnd_coop_dead_size = 0;

static void mnd_coop_drain(void);

static int mnd_coop_wanted(void) {
    static int cached = -1;
    if (cached < 0) {
        const char *e = getenv("MANDELA_SCHED");
        cached = (e != NULL && strcmp(e, "coop") == 0) ? 1 : 0;
    }
    return cached;
}

static void *mnd_fiber_stack_new(int64_t *size_out) {
    int64_t kb = 256;
    const char *e = getenv("MANDELA_FIBER_STACK");
    if (e != NULL && *e != '\0') {
        char *end = NULL;
        long v = strtol(e, &end, 10);
        if (end != e && v > 0) kb = (int64_t)v;
    }
    if (kb < 64) kb = 64;
    if (kb > 1048576) kb = 1048576;
    int64_t bytes = kb * 1024;
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) page = 4096;
    int64_t total = ((bytes + page - 1) / page) * page + page;
    void *base = mmap(NULL, (size_t)total, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base == MAP_FAILED)
        mnd_panic("out of memory for a fiber stack");
    mprotect(base, (size_t)page, PROT_NONE);
    *size_out = total - page;
    return (char *)base + page;
}

static void mnd_fiber_stack_reap(void) {
    if (mnd_coop_dead_stack == NULL) return;
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) page = 4096;
    munmap((char *)mnd_coop_dead_stack - page,
           (size_t)(mnd_coop_dead_size + page));
    mnd_coop_dead_stack = NULL;
}

struct MndFiber {
    ucontext_t ctx;
    MndThreadRec *rec;
    MndChunk *chain;
    void *stack;
    int64_t stack_size;
    int trace_depth;
    MndTraceFrame trace_frames[256];
    int alive;
    int waiting;
    int idx;
    MndFiber *join_target;
};

static void mnd_fiber_boot(int lo, int hi);

static MndFiber *mnd_fiber_new(MndThreadRec *rec) {
    MndFiber *f = (MndFiber *)mnd_alloc_eternal(sizeof(MndFiber));
    memset(f, 0, sizeof(MndFiber));
    f->rec = rec;
    f->alive = 1;
    f->idx = mnd_coop_nrot;
    f->stack = mnd_fiber_stack_new(&f->stack_size);
    getcontext(&f->ctx);
    f->ctx.uc_stack.ss_sp = f->stack;
    f->ctx.uc_stack.ss_size = (size_t)f->stack_size;
    f->ctx.uc_link = NULL;
    uintptr_t ip = (uintptr_t)f;
    makecontext(&f->ctx, (void (*)(void))mnd_fiber_boot, 2,
                (int)(uint32_t)(ip & 0xffffffffu),
                (int)(uint32_t)((uint64_t)ip >> 32));
    if (mnd_coop_nrot == mnd_coop_cap) {
        int ncap = mnd_coop_cap > 0 ? mnd_coop_cap * 2 : 8;
        MndFiber **nr = (MndFiber **)realloc(mnd_coop_rot,
            sizeof(MndFiber *) * (size_t)ncap);
        if (nr == NULL) mnd_panic("out of memory");
        mnd_coop_rot = nr;
        mnd_coop_cap = ncap;
    }
    mnd_coop_rot[mnd_coop_nrot] = f;
    mnd_coop_nrot += 1;
    return f;
}

static MndFiber *mnd_coop_next(int i) {
    int n = mnd_coop_nrot;
    for (int k = 1; k <= n; k++) {
        MndFiber *r = mnd_coop_rot[(i + k) % n];
        if (r->alive && !r->waiting) return r;
    }
    return NULL;
}

static MndFiber *mnd_coop_joiner_of(MndFiber *f) {
    for (int i = 0; i < mnd_coop_nrot; i++) {
        MndFiber *r = mnd_coop_rot[i];
        if (r->waiting && r->join_target == f) return r;
    }
    return NULL;
}

static void mnd_coop_switch(MndFiber *from, MndFiber *to) {
    if (mnd_coop_dead_stack != NULL && from->stack != mnd_coop_dead_stack)
        mnd_fiber_stack_reap();
    from->chain = mnd_chunks;
    from->trace_depth = mnd_trace_depth;
    if (mnd_trace_depth > 0) {
        int ns = mnd_trace_depth < 256 ? mnd_trace_depth : 256;
        memcpy(from->trace_frames, mnd_trace_frames,
               sizeof(MndTraceFrame) * (size_t)ns);
    }
    mnd_chunks = to->chain;
    mnd_trace_depth = to->trace_depth;
    if (mnd_trace_depth > 0) {
        int nr = mnd_trace_depth < 256 ? mnd_trace_depth : 256;
        memcpy(mnd_trace_frames, to->trace_frames,
               sizeof(MndTraceFrame) * (size_t)nr);
    }
    mnd_coop_cur = to;
    swapcontext(&from->ctx, &to->ctx);
}

static void mnd_coop_yield(void) {
    if (!mnd_coop_on || mnd_coop_nrot < 2) return;
    MndFiber *me = mnd_coop_cur;
    MndFiber *next = mnd_coop_next(me->idx);
    if (next == NULL) return;
    mnd_coop_switch(me, next);
}

static void mnd_fiber_finish(MndFiber *f) {
    f->alive = 0;
    if (mnd_coop_dead_stack != NULL && mnd_coop_dead_stack != f->stack)
        mnd_fiber_stack_reap();
    mnd_coop_dead_stack = f->stack;
    mnd_coop_dead_size = f->stack_size;
    MndFiber *j = mnd_coop_joiner_of(f);
    if (j != NULL) j->waiting = 0;
    MndFiber *next = mnd_coop_next(f->idx);
    if (next == NULL) next = j;
    if (next == NULL) {
        for (;;) pause();
    }
    mnd_coop_switch(f, next);
    for (;;) pause();
}

static void mnd_fiber_boot(int lo, int hi) {
    uintptr_t ip = (uint32_t)(unsigned int)lo
        | ((uintptr_t)(uint32_t)(unsigned int)hi << 32);
    MndFiber *f = (MndFiber *)ip;
    MndThreadRec *rec = f->rec;
    MndValue fv;
    fv.tag = MND_FN;
    fv.u.fnp = &rec->fp;
    rec->result = mnd_call_value(fv, "spawn", rec->nargs, rec->args);
    f->chain = mnd_chunks;
    rec->done = 1;
    mnd_fiber_finish(f);
    for (;;) pause();
}

static void mnd_coop_ensure(void) {
    if (mnd_coop_on) return;
    mnd_coop_on = 1;
    mnd_coop_clock = mnd_real_mono_ms();
    MndFiber *mf = (MndFiber *)mnd_alloc_eternal(sizeof(MndFiber));
    memset(mf, 0, sizeof(MndFiber));
    mf->alive = 1;
    mf->idx = 0;
    mnd_coop_cap = 8;
    mnd_coop_rot = (MndFiber **)malloc(sizeof(MndFiber *) * (size_t)mnd_coop_cap);
    if (mnd_coop_rot == NULL) mnd_panic("out of memory");
    mnd_coop_rot[0] = mf;
    mnd_coop_nrot = 1;
    mnd_coop_cur = mf;
    atexit(mnd_coop_drain);
}

static MndValue mnd_coop_join(MndThreadRec *h) {
    MndFiber *t = h->fib;
    MndValue r;
    if (t->alive) {
        MndFiber *me = mnd_coop_cur;
        me->waiting = 1;
        me->join_target = t;
        MndFiber *next = mnd_coop_next(me->idx);
        if (next == NULL) next = t;
        mnd_coop_switch(me, next);
        me->waiting = 0;
        me->join_target = NULL;
        r = h->result;
        h->result = mnd_nil_v();
        h->args = NULL;
        mnd_coop_yield();
        return r;
    }
    r = h->result;
    h->result = mnd_nil_v();
    h->args = NULL;
    return r;
}

static void mnd_coop_drain(void) {
    if (!mnd_coop_on || mnd_coop_done) return;
    for (;;) {
        MndThreadRec *t = NULL;
        for (int i = 0; i < mnd_coop_nrot; i++) {
            MndFiber *r = mnd_coop_rot[i];
            if (r != mnd_coop_cur && r->alive && r->rec != NULL) {
                t = r->rec;
                break;
            }
        }
        if (t == NULL) break;
        mnd_coop_join(t);
    }
}

static void mnd_coop_kill(void) {
    mnd_coop_done = 1;
}

static MndValue mnd_coop_mono(void) {
    mnd_coop_ensure();
    mnd_coop_clock += 1;
    mnd_coop_yield();
    return mnd_int_v(mnd_coop_clock);
}
#endif

static MndValue mnd_bi_spawn(int64_t n, const MndValue *args) {
    if (n < 1 || args[0].tag != MND_FN)
        mnd_panic("spawn expects a function as its first argument");
    MndFnPair *fp = args[0].u.fnp;
    if (n - 1 != fp->nparams) {
        char msg[160];
        snprintf(msg, sizeof(msg),
                 "function passed to spawn takes %lld argument(s) but %lld were given",
                 (long long)fp->nparams, (long long)(n - 1));
        mnd_panic(msg);
    }
    MndThreadRec *rec = (MndThreadRec *)mnd_alloc_eternal(sizeof(MndThreadRec));
    rec->started = 0;
    rec->done = 0;
    rec->joined = 0;
    rec->result = mnd_nil_v();
    rec->fp = *fp;
    rec->nargs = n - 1;
    /* Arguments cross by reference (v1.29): only ptr views still copy
     * their slots. The child starts with a fresh chunk chain; nothing
     * crosses into it during spawn and nothing is released at join. */
    rec->args = n > 1 ? (MndValue *)mnd_alloc(sizeof(MndValue) * (size_t)(n - 1)) : NULL;
    for (int64_t i = 1; i < n; i++) {
        mnd_share_check(args[i]);
        rec->args[i - 1] = args[i].tag == MND_PTR ? mnd_deep_copy(args[i]) : args[i];
    }
    rec->chain = NULL;
    rec->fib = NULL;
    if (mnd_coop_wanted()) {
        mnd_coop_ensure();
        rec->fib = mnd_fiber_new(rec);
        rec->started = 1;
        return mnd_thread_val(rec);
    }
    if (pthread_create(&rec->pt, NULL, mnd_thread_body, rec) != 0)
        mnd_panic("failed to start a thread");
    rec->started = 1;
    return mnd_thread_val(rec);
}

static MndValue mnd_bi_join(MndValue h) {
    if (h.tag != MND_THREAD)
        mnd_panic("join expects a thread handle");
    MndThreadRec *rec = h.u.th;
    if (!rec->started)
        mnd_panic("join on a thread that never started");
    if (rec->joined)
        mnd_panic("the thread has already been joined");
    if (rec->fib != NULL) {
        MndValue r = mnd_coop_join(rec);
        rec->joined = 1;
        return r;
    }
    pthread_join(rec->pt, NULL);
    rec->joined = 1;
    /* the result crosses by reference; the child's chunk chain stays
     * alive because shared objects live in it */
    MndValue r = rec->result;
    rec->result = mnd_nil_v();
    rec->args = NULL;
    return r;
}

static MndValue mnd_bi_mutex_new(void) {
    MndMutex *m = (MndMutex *)mnd_alloc(sizeof(MndMutex));
    pthread_mutex_init(&m->mx, NULL);
    return mnd_mutex_val(m);
}

static MndValue mnd_bi_mutex_lock(MndValue m) {
    if (m.tag != MND_MUTEX)
        mnd_panic("mutex_lock expects a Mutex");
    if (mnd_coop_wanted()) {
        mnd_coop_ensure();
        for (;;) {
            mnd_coop_yield();
            if (pthread_mutex_trylock(&m.u.mx->mx) == 0) return mnd_nil_v();
        }
    }
    pthread_mutex_lock(&m.u.mx->mx);
    return mnd_nil_v();
}

static MndValue mnd_bi_mutex_unlock(MndValue m) {
    if (m.tag != MND_MUTEX)
        mnd_panic("mutex_unlock expects a Mutex");
    pthread_mutex_unlock(&m.u.mx->mx);
    return mnd_nil_v();
}

static MndValue mnd_bi_atomic_new(MndValue n) {
    MndAtomic *a = (MndAtomic *)mnd_alloc(sizeof(MndAtomic));
    a->v = mnd_as_i64(n);
    return mnd_atomic_val(a);
}

static MndValue mnd_bi_atomic_add(MndValue a, MndValue n) {
    if (a.tag != MND_ATOMIC)
        mnd_panic("atomic_add expects an Atomic");
    if (mnd_coop_wanted()) {
        mnd_coop_ensure();
        mnd_coop_yield();
    }
    return mnd_int_v(__atomic_add_fetch(&a.u.at->v, mnd_as_i64(n), __ATOMIC_SEQ_CST));
}

static MndValue mnd_bi_atomic_get(MndValue a) {
    if (a.tag != MND_ATOMIC)
        mnd_panic("atomic_get expects an Atomic");
    if (mnd_coop_wanted()) {
        mnd_coop_ensure();
        mnd_coop_yield();
    }
    return mnd_int_v(__atomic_load_n(&a.u.at->v, __ATOMIC_SEQ_CST));
}

static MndValue mnd_bi_atomic_set(MndValue a, MndValue n) {
    if (a.tag != MND_ATOMIC)
        mnd_panic("atomic_set expects an Atomic");
    if (mnd_coop_wanted()) {
        mnd_coop_ensure();
        mnd_coop_yield();
    }
    __atomic_store_n(&a.u.at->v, mnd_as_i64(n), __ATOMIC_SEQ_CST);
    return mnd_nil_v();
}

static MndValue mnd_bi_len(MndValue v) {
    if (v.tag == MND_STR) return mnd_int_v(mnd_str_clen(v.u.s));
    if (v.tag == MND_LIST || v.tag == MND_ARR || v.tag == MND_SLICE) return mnd_int_v(v.u.l->len);
    if (v.tag == MND_OWN) {
        MndOwn *o = (MndOwn *)v.u.pt;
        if (o->freed) mnd_panic("use after free of an owned buffer");
        return mnd_int_v(o->len);
    }
    if (v.tag == MND_DICT) return mnd_int_v(v.u.d->len);
    char msg[192];
    snprintf(msg, sizeof(msg), "expected `str`, a list or a dict in len(), found `%s`",
             mnd_type_name(v));
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_bi_str(MndValue v) {
    return mnd_ptr_v(MND_STR, mnd_format(v, 0));
}

static MndValue mnd_bi_int(MndValue v) {
    if (v.tag == MND_INT) return v;
    if (v.tag == MND_F32) return mnd_bi_int(mnd_f64_v(v.u.f));
    if (v.tag == MND_FLOAT) {
        double d = v.u.f;
        if (d != d) mnd_panic("cannot convert `nan` to `int`");
        if (d >= 9223372036854775808.0 || d < -9223372036854775808.0)
            mnd_panic("number too large to fit in target type");
        return mnd_int_v((int64_t)d);
    }
    if (v.tag != MND_STR) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected `str`, `int` or `f64` in int(), found `%s`",
                 mnd_type_name(v));
        mnd_panic(msg);
    }
    MndStr *s = v.u.s;
    int64_t i = 0;
    int neg = 0;
    if (s->len > 0 && (s->data[0] == '+' || s->data[0] == '-')) {
        neg = s->data[0] == '-';
        i = 1;
    }
    if (i >= s->len) mnd_panic("cannot parse integer from empty string");
    uint64_t acc = 0;
    uint64_t limit = neg ? ((uint64_t)1 << 63) : (uint64_t)INT64_MAX;
    for (; i < s->len; i++) {
        char c = s->data[i];
        if (c < '0' || c > '9') mnd_panic("invalid digit found in string");
        acc = acc * 10 + (uint64_t)(c - '0');
        if (acc > limit) mnd_panic("number too large to fit in target type");
    }
    return mnd_int_v(neg ? (int64_t)(0 - acc) : (int64_t)acc);
}

/* explicit width conversions: any integer payload or a float that passes
 * int() truncates and then wraps into the target range; u64 keeps bits */
static int64_t mnd_cv_int_bits(MndValue v, const char *who) {
    if (v.tag == MND_INT) return v.u.i;
    if (v.tag == MND_U64) return (int64_t)(uint64_t)v.u.i;
    if (v.tag == MND_FLOAT) return mnd_bi_int(v).u.i;
    if (v.tag == MND_F32) return mnd_bi_int(v).u.i;
    char msg[192];
    snprintf(msg, sizeof(msg), "expected a number in %s(), found `%s`", who,
             mnd_type_name(v));
    mnd_panic(msg);
    return 0;
}

static MndValue mnd_cv_i8(MndValue v) { return mnd_int_v((int64_t)(int8_t)mnd_cv_int_bits(v, "i8")); }
static MndValue mnd_cv_i16(MndValue v) { return mnd_int_v((int64_t)(int16_t)mnd_cv_int_bits(v, "i16")); }
static MndValue mnd_cv_i32(MndValue v) { return mnd_int_v((int64_t)(int32_t)mnd_cv_int_bits(v, "i32")); }
static MndValue mnd_cv_i64(MndValue v) { return mnd_int_v(mnd_cv_int_bits(v, "i64")); }
static MndValue mnd_cv_u8(MndValue v) { return mnd_int_v((int64_t)(uint8_t)(uint64_t)mnd_cv_int_bits(v, "u8")); }
static MndValue mnd_cv_u16(MndValue v) { return mnd_int_v((int64_t)(uint16_t)(uint64_t)mnd_cv_int_bits(v, "u16")); }
static MndValue mnd_cv_u32(MndValue v) { return mnd_int_v((int64_t)(uint32_t)(uint64_t)mnd_cv_int_bits(v, "u32")); }
static MndValue mnd_cv_u64(MndValue v) { return mnd_u64_v((uint64_t)mnd_cv_int_bits(v, "u64")); }

static MndValue mnd_bi_chr(MndValue v) {
    if (v.tag != MND_INT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected `int` in chr(), found `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    int64_t cp = v.u.i;
    if (cp < 0 || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) {
        char msg[96];
        snprintf(msg, sizeof(msg), "invalid code point in chr(): %lld", (long long)cp);
        mnd_panic(msg);
    }
    char buf[4];
    int n;
    if (cp < 0x80) {
        buf[0] = (char)cp;
        n = 1;
    } else if (cp < 0x800) {
        buf[0] = (char)(0xC0 | (cp >> 6));
        buf[1] = (char)(0x80 | (cp & 0x3F));
        n = 2;
    } else if (cp < 0x10000) {
        buf[0] = (char)(0xE0 | (cp >> 12));
        buf[1] = (char)(0x80 | ((cp >> 6) & 0x3F));
        buf[2] = (char)(0x80 | (cp & 0x3F));
        n = 3;
    } else {
        buf[0] = (char)(0xF0 | (cp >> 18));
        buf[1] = (char)(0x80 | ((cp >> 12) & 0x3F));
        buf[2] = (char)(0x80 | ((cp >> 6) & 0x3F));
        buf[3] = (char)(0x80 | (cp & 0x3F));
        n = 4;
    }
    return mnd_ptr_v(MND_STR, mnd_str_new(buf, n));
}

static MndValue mnd_bi_ord(MndValue v) {
    if (v.tag != MND_STR) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected `str` in ord(), found `%s`", mnd_type_name(v));
        mnd_panic(msg);
    }
    MndStr *s = v.u.s;
    if (s->len == 0 || s->len > 4)
        mnd_panic("expected a single-character string in ord()");
    unsigned char c0 = (unsigned char)s->data[0];
    if (s->len == 1) return mnd_int_v(c0);
    int64_t cp = -1;
    if ((c0 & 0xE0) == 0xC0 && s->len == 2)
        cp = ((int64_t)(c0 & 0x1F) << 6) | ((unsigned char)s->data[1] & 0x3F);
    else if ((c0 & 0xF0) == 0xE0 && s->len == 3)
        cp = ((int64_t)(c0 & 0x0F) << 12) | (((unsigned char)s->data[1] & 0x3F) << 6) |
             ((unsigned char)s->data[2] & 0x3F);
    else if ((c0 & 0xF8) == 0xF0 && s->len == 4)
        cp = ((int64_t)(c0 & 0x07) << 18) | (((unsigned char)s->data[1] & 0x3F) << 12) |
             (((unsigned char)s->data[2] & 0x3F) << 6) | ((unsigned char)s->data[3] & 0x3F);
    if (cp < 0) mnd_panic("expected a single-character string in ord()");
    return mnd_int_v(cp);
}

static double mnd_f64_arg(MndValue v, const char *fn) {
    if (v.tag == MND_FLOAT) return v.u.f;
    char msg[192];
    snprintf(msg, sizeof(msg), "expected `f64` in %s, found `%s`", fn,
             mnd_type_name(v));
    mnd_panic(msg);
    return 0.0;
}

static MndValue mnd_bi_f64(MndValue v) {
    if (v.tag == MND_FLOAT) return v;
    if (v.tag == MND_F32) return mnd_f64_v(v.u.f);
    if (v.tag == MND_INT) return mnd_f64_v((double)v.u.i);
    if (v.tag == MND_STR) {
        MndStr *s = v.u.s;
        int64_t i = 0;
        int dig = 0;
        if (i < s->len && (s->data[i] == '+' || s->data[i] == '-')) i++;
        while (i < s->len && s->data[i] >= '0' && s->data[i] <= '9') { i++; dig++; }
        if (i < s->len && s->data[i] == '.') {
            i++;
            while (i < s->len && s->data[i] >= '0' && s->data[i] <= '9') { i++; dig++; }
        }
        if (dig == 0) {
            if (s->len == 0) mnd_panic("cannot parse float from empty string");
            mnd_panic("invalid float literal");
        }
        if (i < s->len && (s->data[i] == 'e' || s->data[i] == 'E')) {
            int edig = 0;
            i++;
            if (i < s->len && (s->data[i] == '+' || s->data[i] == '-')) i++;
            while (i < s->len && s->data[i] >= '0' && s->data[i] <= '9') { i++; edig++; }
            if (edig == 0) mnd_panic("invalid float literal");
        }
        if (i != s->len) mnd_panic("invalid float literal");
        char *z = mnd_alloc((size_t)s->len + 1);
        memcpy(z, s->data, (size_t)s->len);
        z[s->len] = 0;
        return mnd_f64_v(strtod(z, NULL));
    }
    char msg[192];
    snprintf(msg, sizeof(msg), "expected `str`, `int` or `f64` in f64(), found `%s`",
             mnd_type_name(v));
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_bi_abs(MndValue v) {
    if (v.tag == MND_INT)
        return v.u.i == INT64_MIN ? v : mnd_int_v(v.u.i < 0 ? -v.u.i : v.u.i);
    if (v.tag == MND_FLOAT) return mnd_f64_v(fabs(v.u.f));
    if (v.tag == MND_F32) return mnd_f32_val(fabs(v.u.f));
    char msg[192];
    snprintf(msg, sizeof(msg), "expected `int` or `f64` in abs(), found `%s`",
             mnd_type_name(v));
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_bi_min(MndValue a, MndValue b) {
    if (a.tag == MND_INT || a.tag == MND_U64) return a.u.i <= b.u.i ? a : b;
    if (a.tag == MND_FLOAT || a.tag == MND_F32) return a.u.f <= b.u.f ? a : b;
    char msg[192];
    snprintf(msg, sizeof(msg), "min() expects two numbers of the same type");
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_bi_max(MndValue a, MndValue b) {
    if (a.tag == MND_INT || a.tag == MND_U64) return a.u.i >= b.u.i ? a : b;
    if (a.tag == MND_FLOAT || a.tag == MND_F32) return a.u.f >= b.u.f ? a : b;
    char msg[192];
    snprintf(msg, sizeof(msg), "max() expects two numbers of the same type");
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_bi_sqrt(MndValue v) {
    double d = mnd_f64_arg(v, "sqrt()");
    return mnd_f64_v(d < 0.0 ? (double)NAN : sqrt(d));
}

static MndValue mnd_bi_floor(MndValue v) {
    double d = mnd_f64_arg(v, "floor()");
    return mnd_f64_v(floor(d));
}

static MndValue mnd_bi_ceil(MndValue v) {
    double d = mnd_f64_arg(v, "ceil()");
    return mnd_f64_v(ceil(d));
}

static MndValue mnd_bi_round(MndValue v) {
    double d = mnd_f64_arg(v, "round()");
    return mnd_f64_v(round(d));
}

static void mnd_list_add(MndValue *out, MndValue v) {
    MndList *l = out->u.l;
    if (l->len >= l->cap) {
        int64_t nc = l->cap ? l->cap * 2 : 8;
        MndValue *ni = mnd_alloc(sizeof(MndValue) * (size_t)nc);
        for (int64_t k = 0; k < l->len; k++) ni[k] = l->items[k];
        l->items = ni;
        l->cap = nc;
    }
    l->items[l->len++] = v;
}

static MndValue mnd_bi_map(MndValue lst, MndValue f) {
    if (lst.tag != MND_LIST)
        mnd_panic("map() expects a `list` as its first argument");
    MndValue out = mnd_list_lit(0, NULL);
    for (int64_t i = 0; i < lst.u.l->len; i++) {
        MndValue r = mnd_call_value(f, "map", 1, &lst.u.l->items[i]);
        mnd_list_add(&out, r);
    }
    return out;
}

static MndValue mnd_bi_filter(MndValue lst, MndValue f) {
    if (lst.tag != MND_LIST)
        mnd_panic("filter() expects a `list` as its first argument");
    MndValue out = mnd_list_lit(0, NULL);
    for (int64_t i = 0; i < lst.u.l->len; i++) {
        MndValue r = mnd_call_value(f, "filter", 1, &lst.u.l->items[i]);
        if (r.tag != MND_BOOL) mnd_panic("filter() predicate must return `bool`");
        if (r.u.b) mnd_list_add(&out, lst.u.l->items[i]);
    }
    return out;
}

static int mnd_sort_lt(MndValue a, MndValue b) {
    if (a.tag == MND_INT && b.tag == MND_INT) return a.u.i < b.u.i;
    if ((a.tag == MND_INT || a.tag == MND_FLOAT) &&
        (b.tag == MND_INT || b.tag == MND_FLOAT)) {
        double x = a.tag == MND_FLOAT ? a.u.f : (double)a.u.i;
        double y = b.tag == MND_FLOAT ? b.u.f : (double)b.u.i;
        return x < y;
    }
    if (a.tag == MND_STR && b.tag == MND_STR)
        return mnd_str_cmp(a.u.s, b.u.s);
    mnd_panic("sort() cannot order these values");
    return 0;
}

static void mnd_msort(MndValue *a, MndValue *tmp, int64_t lo, int64_t hi) {
    if (hi - lo <= 1) return;
    int64_t mid = lo + (hi - lo) / 2;
    mnd_msort(a, tmp, lo, mid);
    mnd_msort(a, tmp, mid, hi);
    int64_t i = lo;
    int64_t j = mid;
    int64_t k = lo;
    while (i < mid && j < hi) {
        if (mnd_sort_lt(a[j], a[i])) tmp[k++] = a[j++];
        else tmp[k++] = a[i++];
    }
    while (i < mid) tmp[k++] = a[i++];
    while (j < hi) tmp[k++] = a[j++];
    for (k = lo; k < hi; k++) a[k] = tmp[k];
}

static MndValue mnd_bi_sort(MndValue lst) {
    if (lst.tag != MND_LIST) mnd_panic("sort() expects a `list`");
    int64_t n = lst.u.l->len;
    MndValue out = mnd_list_lit(n, NULL);
    for (int64_t i = 0; i < n; i++) out.u.l->items[i] = lst.u.l->items[i];
    if (n > 1) {
        MndValue *tmp = mnd_alloc(sizeof(MndValue) * (size_t)n);
        mnd_msort(out.u.l->items, tmp, 0, n);
    }
    return out;
}

static MndValue mnd_bi_pow(MndValue a, MndValue b) {
    if (a.tag != MND_FLOAT || b.tag != MND_FLOAT) {
        char msg[192];
        snprintf(msg, sizeof(msg), "pow() expects two `f64` arguments, found `%s` and `%s`",
                 mnd_type_name(a), mnd_type_name(b));
        mnd_panic(msg);
    }
    return mnd_f64_v(pow(a.u.f, b.u.f));
}

static void mnd_list_push(MndList *l, MndValue v) {
    if (l->len >= l->cap) {
        int64_t nc = l->cap ? l->cap * 2 : 8;
        MndValue *ni = mnd_alloc(sizeof(MndValue) * (size_t)nc);
        for (int64_t i = 0; i < l->len; i++) ni[i] = l->items[i];
        l->items = ni;
        l->cap = nc;
    }
    l->items[l->len++] = v;
}

static MndValue mnd_bi_push(MndValue l, MndValue v) {
    if (l.tag != MND_LIST) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(l));
        mnd_panic(msg);
    }
    mnd_list_push(l.u.l, v);
    return l;
}

static MndValue mnd_bi_pop(MndValue l) {
    if (l.tag != MND_LIST) {
        char msg[192];
        snprintf(msg, sizeof(msg), "expected a `list`, found `%s`", mnd_type_name(l));
        mnd_panic(msg);
    }
    if (l.u.l->len == 0) mnd_panic("pop from an empty list");
    return l.u.l->items[--l.u.l->len];
}

static MndValue mnd_bi_split(MndValue s, MndValue sep) {
    MndValue args[1];
    args[0] = sep;
    return mnd_sm_split(s, 1, args);
}

static MndValue mnd_bi_substr(MndValue s, MndValue start, MndValue ln) {
    if (s.tag != MND_STR) {
        char msg[192];
        snprintf(msg, sizeof(msg), "substr() expects a `str`, found `%s`", mnd_type_name(s));
        mnd_panic(msg);
    }
    MndValue args[2];
    args[0] = start;
    args[1] = ln;
    return mnd_sm_substr(s, 2, args);
}

static MndValue mnd_bi_read_file(MndValue p) {
    if (p.tag != MND_STR) mnd_panic("read_file() expects a `str` path");
    FILE *f = fopen(p.u.s->data, "rb");
    if (f == NULL) {
        fprintf(stderr, "error: cannot read file '%s'\n", p.u.s->data);
        exit(1);
    }
    MndBuf b = {NULL, 0, 0};
    char chunk[65536];
    size_t n;
    while ((n = fread(chunk, 1, sizeof(chunk), f)) > 0) mnd_buf_put(&b, chunk, (int64_t)n);
    fclose(f);
    return mnd_ptr_v(MND_STR, mnd_str_new(b.data ? b.data : "", b.len));
}

static MndValue mnd_bi_write_file(MndValue p, MndValue data) {
    if (p.tag != MND_STR || data.tag != MND_STR)
        mnd_panic("write_file() expects two `str` arguments");
    FILE *f = fopen(p.u.s->data, "wb");
    if (f == NULL) {
        fprintf(stderr, "error: cannot write file '%s'\n", p.u.s->data);
        exit(1);
    }
    if (data.u.s->len > 0) fwrite(data.u.s->data, 1, (size_t)data.u.s->len, f);
    fclose(f);
    return mnd_nil_v();
}

static MndValue mnd_bi_file_exists(MndValue p) {
    if (p.tag != MND_STR) mnd_panic("file_exists() expects a `str` path");
    struct stat st;
    return mnd_bool_v(stat(p.u.s->data, &st) == 0 && S_ISREG(st.st_mode));
}

static MndValue mnd_bi_dir_exists(MndValue p) {
    if (p.tag != MND_STR) mnd_panic("dir_exists() expects a `str` path");
    struct stat st;
    return mnd_bool_v(stat(p.u.s->data, &st) == 0 && S_ISDIR(st.st_mode));
}

static MndValue mnd_bi_args(void) {
    MndList *src = mnd_g_args.u.l;
    MndValue out = mnd_list_lit(0, NULL);
    for (int64_t i = 0; i < src->len; i++) mnd_list_push(out.u.l, src->items[i]);
    return out;
}

static MndValue mnd_bi_fatal(MndValue msg) {
    if (msg.tag != MND_STR) mnd_panic("fatal() expects a `str` message");
    fprintf(stderr, "%s\n", msg.u.s->data);
    mnd_coop_kill();
    exit(1);
    return mnd_nil_v();
}

static MndValue mnd_bi_exit(MndValue code) {
    if (code.tag != MND_INT) mnd_panic("exit() expects an `int` code");
    mnd_coop_kill();
    exit((int)code.u.i);
    return mnd_nil_v();
}

static MndValue mnd_undef_var(const char *name) {
    char msg[192];
    snprintf(msg, sizeof(msg), "undefined variable '%s'", name);
    mnd_panic(msg);
    return mnd_nil_v();
}

static MndValue mnd_range_err(void) {
    mnd_panic("`range` is only allowed in `for` loops");
    return mnd_nil_v();
}

static MndValue mnd_call_err(void) {
    mnd_panic("cannot call a non-function expression");
    return mnd_nil_v();
}

static MndValue mnd_rt_args(int argc, char **argv) {
    MndValue out = mnd_list_lit(0, NULL);
    for (int i = 1; i < argc; i++) mnd_list_push(out.u.l, mnd_str_v(argv[i]));
    return out;
}
'''

def _cg_arr_split(ty):
    depth = 0
    semi = -1
    for i, c in enumerate(ty):
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == ";" and depth == 1:
            semi = i
    if semi <= 0:
        return None
    return ty[1:semi], ty[semi + 1:-1]

def export_c_ret(t):
    if t == "int":
        return "int64_t"
    if t == "f64":
        return "double"
    if t == "bool":
        return "int"
    if t == "str":
        return "const char *"
    return "void"


def export_conv_in(t, v):
    if t == "int":
        return "mnd_int_v(%s)" % v
    if t == "f64":
        return "mnd_f64_v(%s)" % v
    if t == "bool":
        return "mnd_bool_v(%s != 0)" % v
    return "mnd_str_from_c(%s)" % v


def export_conv_out(t, v):
    if t == "int":
        return v + ".u.i"
    if t == "f64":
        return v + ".u.f"
    if t == "bool":
        return v + ".u.b"
    return v + ".u.s->data"


class CodeGen:
    def __init__(self):
        self.head = []
        self.protos = []
        self.tables = []
        self.bodies = []
        self.gdecls = []
        self.main = []
        self.tmpn = 0
        self.scopes = [{}]
        self.tys = [{}]
        self.global_ty = {}
        self.fn_sig = {}
        self.struct_fty = {}
        self.struct_tps = {}
        self._fty_by_sym = {}
        self.struct_lay = {}
        self.union_syms = set()
        self.cur_ret = [None]
        self.unsafe_depth = 0
        self.fndefers = [[]]
        self.need_skip = set()
        self.globals = {}
        self.structmap = {}
        self.struct_order = []
        self.lam_n = 0
        self.lam_queue = []
        self.lit_n = 0
        self.lit_decls = []
        self.extmap = {}
        self.ext_protos = []
        self.exports = []
        self.lib_mode = False
        self.trace = False
        self.entry_path = ""
        self.fn_arity = {}
        self.enums = []
        self.enummap = {}
        self.enummap["Result"] = ("mnd_def_Result", ["Ok", "Err"], [1, 1])
        self.struct_fields = {}
        self.struct_methods = {}
        self.struct_display = {}
        self.fns = []
        self.methods = []

    def newtmp(self):
        self.tmpn += 1
        return "t%d" % self.tmpn

    def newname(self, base):
        self.tmpn += 1
        return "%s_%d" % (base, self.tmpn)

    def push_scope(self):
        self.scopes.append({})
        self.tys.append({})

    def pop_scope(self):
        self.scopes.pop()
        self.tys.pop()

    def ty_of_name(self, name):
        for sc in reversed(self.tys):
            if name in sc:
                return sc[name]
        return self.global_ty.get(name)

    def ty_of(self, node):
        tag = node[0]
        if tag == "num":
            return "int"
        if tag == "fnum":
            return "f32" if len(node) > 4 and node[4] == "f32" else "f64"
        if tag == "str":
            return "str"
        if tag == "bool":
            return "bool"
        if tag == "nil":
            return "nil"
        if tag == "var":
            return self.ty_of_name(node[1])
        if tag == "field":
            bt = self.ty_of(node[1])
            if bt:
                base = bt
                bi = bt.find("[")
                if bi > 0:
                    base = bt[:bi]
                for f in self.struct_fty.get(base, ()):
                    if f[0] == node[2]:
                        return f[1]
        if tag == "index":
            bt = self.ty_of(node[1])
            if bt:
                parts = _cg_arr_split(bt)
                if parts:
                    return parts[0]
                if bt.startswith("[") and bt.endswith("]") and len(bt) > 2 \
                        and ";" not in bt:
                    return bt[1:-1]
                if bt.startswith("list[") and bt.endswith("]"):
                    return bt[5:-1]
        if tag == "call" and node[1][0] == "var":
            sig = self.fn_sig.get(node[1][1])
            if sig:
                return sig[1]
        return None

    def is_arr_ty(self, ty):
        if not ty or ty[0] != "[" or ty[-1] != "]":
            return False
        return _cg_arr_split(ty) is not None

    def declare(self, name):
        cname = self.newname("v_" + name)
        self.scopes[-1][name] = cname
        return cname

    def declare_expr(self, name, cexpr):
        self.scopes[-1][name] = cexpr

    def lookup_scope(self, name):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        return None

    def fn_value(self, cname):
        tr = "mnd_tr_" + cname[len("mnd_fn_"):]
        k = self.fn_arity.get(cname, 0)
        return "mnd_fn_val(%s, NULL, %d)" % (tr, k)

    def value_call(self, cv, name, es):
        if es:
            pre, na = self.temps(es)
            arr = "(const MndValue[]){%s}" % ", ".join(na)
        else:
            pre = ""
            arr = "NULL"
        name_lit, _ = c_str(name)
        return "({ %s mnd_call_value(%s, %s, %d, %s); })" % (
            pre, cv, name_lit, len(es), arr)

    def lookup(self, name):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        if name in self.globals:
            return self.globals[name]
        return None

    def temps(self, exprs):
        pre = []
        names = []
        for e in exprs:
            t = self.newtmp()
            pre.append("MndValue %s = %s;" % (t, e))
            names.append(t)
        return "".join(pre), names

    def calln(self, fn, exprs):
        if not exprs:
            return "%s()" % fn
        if len(exprs) == 1:
            return "%s(%s)" % (fn, exprs[0])
        pre, ns = self.temps(exprs)
        return "({ %s %s(%s); })" % (pre, fn, ", ".join(ns))

    def call_arr(self, fn, exprs):
        if not exprs:
            return "%s(0, NULL)" % fn
        pre, ns = self.temps(exprs)
        return "({ %s %s(%d, (const MndValue[]){%s}); })" % (
            pre, fn, len(exprs), ", ".join(ns))

    def collect(self, unit):
        for it in unit.items:
            if it[0] == "struct":
                name = unit.prefix + it[1]
                unit.structmap[it[1]] = name
                unit.structs.append(it[1])
                self.struct_order.append(name)
                self.struct_fields[name] = [f[0] for f in it[2]]
                self.struct_fty[it[1]] = it[2]
                self._fty_by_sym[it[1]] = name
                self.struct_methods[name] = [(m[1], name) for m in it[3]]
                self.struct_display[name] = it[1]
                self.struct_tps[name] = ",".join(it[6]) if len(it) > 6 else ""
                packed = it[7] if len(it) > 7 else 0
                align = it[8] if len(it) > 8 else 0
                self.struct_lay[name] = "%s|%d" % ("p" if packed else "0", align)
                for m in it[3]:
                    self.methods.append((unit, name, m))
            elif it[0] == "union":
                name = unit.prefix + it[1]
                unit.structmap[it[1]] = name
                unit.structs.append(it[1])
                self.struct_order.append(name)
                self.struct_fields[name] = [f[0] for f in it[2]]
                self.struct_fty[it[1]] = it[2]
                self._fty_by_sym[it[1]] = name
                self.struct_methods[name] = []
                self.struct_display[name] = it[1]
                self.struct_tps[name] = ""
                self.struct_lay[name] = "0|0"
                self.union_syms.add(name)
            elif it[0] == "enum":
                vnames = [v[1] for v in it[2]]
                arities = [len(v[2]) for v in it[2]]
                maxar = max(arities) if arities else 0
                fnames = ["tag"]
                if arities:
                    longest = max(it[2], key=lambda v: len(v[2]))
                    fnames += [p[0] for p in longest[2]]
                    fnames += ["p%d" % i for i in range(maxar - len(longest[2]))]
                self.enums.append((unit, it, "mnd_def_" + unit.prefix + it[1],
                                   vnames, arities, maxar, fnames))
                self.enummap[it[1]] = ("mnd_def_" + unit.prefix + it[1],
                                       vnames, arities)
            elif it[0] == "def":
                self.fns.append((unit, it))
                unit.fns.append(it[1])
                unit.fn_params[it[1]] = len(it[2])
                self.fn_sig[it[1]] = ([p[1] for p in it[2]], it[3])
                self.fn_arity["mnd_fn_%s%s" % (unit.prefix, it[1])] = len(it[2])
            elif it[0] == "extern":
                pts = [p[1] for p in it[2]]
                if it[1] not in self.extmap:
                    self.extmap[it[1]] = (it[1], pts, it[3])
                    ctys = ", ".join(self.c_ffi_type(t) for t in pts)
                    self.ext_protos.append(
                        "extern %s mnd_ext_%s(%s) __asm__(\"%s\");"
                        % (self.c_ffi_ret(it[3]), it[1], ctys, it[1]))
            elif it[0] in ("let", "const") and it[1] not in unit.lets:
                unit.lets.append(it[1])
                self.gdecls.append("static MndValue g_%s;" % (unit.prefix + it[1]))

    def emit_main(self, s):
        self.main.append(s)

    def stmt(self, node, out=None):
        out = self.main if out is None else out
        if self.trace:
            out.append("mnd_trace_line(%d);" % mandela.stmt_line(node))
        tag = node[0]
        if tag == "defer":
            self.fndefers[-1].append(node[1])
            return
        if tag == "let" or tag == "const":
            val = self.expr(node[3], want=node[2] or None)
            if len(self.scopes) == 1 and node[1] in self.globals:
                self.global_ty[node[1]] = node[2] or None
                out.append("%s = %s;" % (self.globals[node[1]], val))
            else:
                cname = self.declare(node[1])
                self.tys[-1][node[1]] = node[2] or None
                out.append("MndValue %s = %s;" % (cname, val))
        elif tag == "assign":
            self.assign(node, out)
        elif tag == "expr":
            out.append("(void)(%s);" % self.expr(node[1]))
        elif tag == "return":
            if node[1] is not None:
                rv = self.newtmp()
                out.append("MndValue %s = %s;" % (
                    rv, self.expr(node[1], want=self.cur_ret[-1])))
                self.emit_defers(out)
                if self.trace:
                    out.append("mnd_trace_exit();")
                out.append("return %s;" % rv)
            else:
                self.emit_defers(out)
                if self.trace:
                    out.append("mnd_trace_exit();")
                out.append("return mnd_nil_v();")
        elif tag == "if":
            self.gen_if(node, out)
        elif tag == "match":
            self.gen_match(node, out)
        elif tag == "while":
            out.append("while (mnd_truthy(%s)) {" % self.expr(node[1]))
            self.push_scope()
            for s in node[2]:
                self.stmt(s, out)
            self.pop_scope()
            out.append("}")
        elif tag == "for":
            self.gen_for(node, out)
        elif tag == "forpair":
            self.gen_forpair(node, out)
        elif tag == "unsafe":
            out.append("{")
            self.push_scope()
            self.unsafe_depth += 1
            try:
                for s in node[1]:
                    self.stmt(s, out)
            finally:
                self.unsafe_depth -= 1
            self.pop_scope()
            out.append("}")
        elif tag == "break":
            out.append("break;")
        elif tag == "continue":
            out.append("continue;")
        else:
            raise mandela.Panic("codegen: unknown statement '%s'" % tag)

    def assign(self, node, out):
        target = node[1]
        if target[0] == "var":
            cname = self.lookup(target[1])
            if cname is None:
                out.append('(void)mnd_undef_var("%s");' % target[1])
                return
            if isinstance(cname, tuple):
                fail("error: cannot assign to `%s` here" % target[1])
            out.append("%s = %s;" % (cname, self.expr(node[2], want=self.ty_of_name(target[1]))))
        elif target[0] == "field":
            base = self.expr(target[1])
            want = None
            bt = self.ty_of(target[1])
            if bt:
                bname = bt
                bi = bt.find("[")
                if bi > 0:
                    bname = bt[:bi]
                for f in self.struct_fty.get(bname, ()):
                    if f[0] == target[2]:
                        want = f[1]
            val = self.expr(node[2], want=want)
            pre, ns = self.temps([base, val])
            name_lit, _ = c_str(target[2])
            out.append("%s mnd_struct_set(%s, %s, %s);" % (pre, ns[0], name_lit, ns[1]))
        else:
            base = self.expr(target[1])
            key = self.expr(target[2])
            want = None
            bt = self.ty_of(target[1])
            if bt:
                parts = _cg_arr_split(bt)
                if parts:
                    want = parts[0]
                elif bt.startswith("list[") and bt.endswith("]"):
                    want = bt[5:-1]
            val = self.expr(node[2], want=want)
            pre, ns = self.temps([base, key, val])
            if self.unsafe_depth > 0 and bt and bt.startswith("ptr["):
                out.append("%s mnd_index_set_raw(%s, %s, %s);" % (pre, ns[0], ns[1], ns[2]))
            else:
                out.append("%s mnd_index_set(%s, %s, %s);" % (pre, ns[0], ns[1], ns[2]))

    def emit_defers(self, out):
        for d in reversed(self.fndefers[-1]):
            out.append("(void)(%s);" % self.expr(d))

    def gen_if(self, node, out):
        first = True
        for cond, body in node[1]:
            out.append("%s (mnd_truthy(%s)) {" %
                       ("if" if first else "else if", self.expr(cond)))
            first = False
            self.push_scope()
            for s in body:
                self.stmt(s, out)
            self.pop_scope()
            out.append("}")
        if node[2] is not None:
            out.append("else {")
            self.push_scope()
            for s in node[2]:
                self.stmt(s, out)
            self.pop_scope()
            out.append("}")

    def gen_for(self, node, out):
        name, it, body = node[1], node[2], node[3]
        if it[0] == "call" and it[1][0] == "var" and it[1][1] == "range":
            args = it[2]
            if len(args) == 1:
                fb = self.newtmp()
                out.append("{")
                out.append("int64_t %s = mnd_as_i64(%s);" % (fb, self.expr(args[0])))
                out.append("for (int64_t fi = 0; fi < %s; fi += 1) {" % fb)
            elif len(args) == 2:
                fa, fb = self.newtmp(), self.newtmp()
                out.append("{")
                out.append("int64_t %s = mnd_as_i64(%s);" % (fa, self.expr(args[0])))
                out.append("int64_t %s = mnd_as_i64(%s);" % (fb, self.expr(args[1])))
                out.append("for (int64_t fi = %s; fi < %s; fi += 1) {" % (fa, fb))
            else:
                fa, fb, fs = self.newtmp(), self.newtmp(), self.newtmp()
                out.append("{")
                out.append("int64_t %s = mnd_as_i64(%s);" % (fa, self.expr(args[0])))
                out.append("int64_t %s = mnd_as_i64(%s);" % (fb, self.expr(args[1])))
                out.append("int64_t %s = mnd_as_i64(%s);" % (fs, self.expr(args[2])))
                out.append('if (%s == 0) mnd_panic("range() arg 3 must not be zero");' % fs)
                out.append("for (int64_t fi = %s; (%s > 0 ? fi < %s : fi > %s); fi += %s) {"
                           % (fa, fs, fb, fb, fs))
            self.push_scope()
            vc = self.declare(name)
            out.append("MndValue %s = mnd_int_v(fi);" % vc)
            for s in body:
                self.stmt(s, out)
            self.pop_scope()
            out.append("}")
            out.append("}")
            return
        fv = self.newtmp()
        out.append("{")
        out.append("MndValue %s = mnd_iter_view(%s);" % (fv, self.expr(it)))
        out.append("int64_t fn = mnd_iter_len(%s);" % fv)
        out.append("for (int64_t fi = 0; fi < fn; fi += 1) {")
        self.push_scope()
        vc = self.declare(name)
        out.append("MndValue %s = mnd_iter_get(%s, fi);" % (vc, fv))
        for s in body:
            self.stmt(s, out)
        self.pop_scope()
        out.append("}")
        out.append("}")

    def module_ref(self, node):
        if node[0] == "var":
            for sc in self.scopes:
                if node[1] in sc:
                    return None
            b = self.globals.get(node[1])
            if isinstance(b, tuple) and b[0] == "module":
                return b[1]
            return None
        if node[0] == "field":
            base = self.module_ref(node[1])
            if base is None:
                return None
            r = base.export(node[2])
            if r is not None and r[0] == "module":
                return r[1]
        return None

    def module_value(self, node):
        m = self.module_ref(node[1])
        if m is None:
            return None
        r = m.export(node[2])
        if r is None:
            fail("error: module `%s` has no member `%s`" % (m.dotted, node[2]))
        if r[0] == "global":
            return r[1]
        if r[0] == "fn":
            return self.fn_value(r[1])
        if r[0] == "struct":
            fail("error: `%s.%s` is a struct; import it with `from` and use "
                 "`%s{...}`" % (m.dotted, node[2], node[2]))
        fail("error: cannot use module `%s` as a value" % m.dotted)

    def _lay_semi(self, s):
        depth = 0
        semi = -1
        for i, c in enumerate(s):
            if c in "([":
                depth += 1
            elif c in ")]":
                depth -= 1
            elif c == ";" and depth == 1:
                semi = i
        return semi

    def _lay_num(self, n):
        v = 0
        for c in n:
            if not ("0" <= c <= "9"):
                break
            v = v * 10 + ord(c) - 48
        return v

    def _lay_align_up(self, v, a):
        if a <= 1:
            return v
        r = v % a
        return v if r == 0 else v + a - r

    def _lay_is_handle(self, t):
        if t in ("str", "nil", "bytes", "Arena", "Allocator", "Mutex", "Atomic"):
            return True
        for pre in ("ptr[", "own[", "thread["):
            if t.startswith(pre) and t.endswith("]"):
                return True
        if t.startswith("[") and t.endswith("]"):
            if self._lay_semi(t) < 0:
                return True
        if t.startswith("fn("):
            return True
        return False

    def _lay_sym(self, t):
        bi = t.find("[")
        base = t[:bi] if bi >= 0 else t
        return self.structmap.get(base, base)

    def _lay_enc(self, sym):
        enc = self.struct_lay.get(sym, "0|0")
        parts = enc.split("|")
        packed = 1 if parts[0] == "p" else 0
        return packed, self._lay_num(parts[1])

    def lay_size(self, t, seen):
        if t in ("i8", "u8", "bool"):
            return 1
        if t in ("i16", "u16"):
            return 2
        if t in ("i32", "u32", "f32"):
            return 4
        if t in ("int", "i64", "u64", "f64", "nil"):
            return 8
        if t in self.enummap:
            return 8
        if self._lay_is_handle(t):
            return 8
        if t.startswith("[") and t.endswith("]"):
            ci = self._lay_semi(t)
            if ci >= 0:
                es = self.lay_size(t[1:ci], seen)
                if es < 0:
                    return es
                return es * self._lay_num(t[ci + 1:-1])
            return 16
        sym = self._lay_sym(t)
        if sym not in self.struct_fields or self.struct_tps.get(sym):
            return -1
        if sym in seen:
            return -2
        seen.append(sym)
        packed, align = self._lay_enc(sym)
        isu = sym in self.union_syms
        total = 0
        mal = 1
        bad = 0
        fraw = self.struct_lay.get(sym) and self.struct_ftys_raw(sym) or ""
        for ft in ([x for x in fraw.split(",")] if fraw else []):
            fa = self.lay_align(ft, seen)
            if fa < 0:
                bad = fa
                break
            fs = self.lay_size(ft, seen)
            if fs < 0:
                bad = fs
                break
            if isu:
                if fs > total:
                    total = fs
            elif packed:
                total += fs
            else:
                total = self._lay_align_up(total, fa) + fs
            if fa > mal:
                mal = fa
        seen.pop()
        if bad:
            return bad
        if isu:
            return self._lay_align_up(total, mal)
        if packed:
            return total
        al = mal if mal > align else align
        return self._lay_align_up(total, al)

    def struct_ftys_raw(self, sym):
        plain = None
        for k, v in self._fty_by_sym.items():
            if v == sym:
                plain = k
                break
        if plain is None:
            return ""
        return ",".join(f[1] for f in self.struct_fty.get(plain, ()))

    def lay_align(self, t, seen):
        if t in ("i8", "u8", "bool"):
            return 1
        if t in ("i16", "u16"):
            return 2
        if t in ("i32", "u32", "f32"):
            return 4
        if t in ("int", "i64", "u64", "f64", "nil"):
            return 8
        if t in self.enummap:
            return 8
        if self._lay_is_handle(t):
            return 8
        if t.startswith("[") and t.endswith("]"):
            ci = self._lay_semi(t)
            if ci >= 0:
                return self.lay_align(t[1:ci], seen)
            return 8
        sym = self._lay_sym(t)
        if sym not in self.struct_fields or self.struct_tps.get(sym):
            return -1
        if sym in seen:
            return -2
        seen.append(sym)
        packed, align = self._lay_enc(sym)
        mal = 1
        bad = 0
        fraw = self.struct_ftys_raw(sym)
        for ft in ([x for x in fraw.split(",")] if fraw else []):
            fa = self.lay_align(ft, seen)
            if fa < 0:
                bad = fa
                break
            if fa > mal:
                mal = fa
        seen.pop()
        if bad:
            return bad
        if sym in self.union_syms:
            return mal
        if packed:
            return 1
        return align if align > mal else mal

    def lay_field_offset(self, t, fname, seen):
        sym = self._lay_sym(t)
        if sym not in self.struct_fields or self.struct_tps.get(sym):
            return -1
        if sym in self.union_syms:
            for f in self.struct_fields[sym]:
                if f == fname:
                    return 0
            return -3
        if sym in seen:
            return -2
        seen.append(sym)
        packed, _align = self._lay_enc(sym)
        fraw = self.struct_ftys_raw(sym)
        tys = fraw.split(",") if fraw else []
        names = self.struct_fields[sym]
        off = 0
        res = -3
        fi = 0
        while fi < len(names):
            fa = self.lay_align(tys[fi], seen)
            if fa < 0:
                res = fa
                break
            if not packed:
                off = self._lay_align_up(off, fa)
            if names[fi] == fname:
                res = off
                break
            fs = self.lay_size(tys[fi], seen)
            if fs < 0:
                res = fs
                break
            off += fs
            fi += 1
        seen.pop()
        return res

    def expr(self, node, want=None):
        tag = node[0]
        if tag == "num":
            n = node[1]
            if n > (1 << 63) - 1:
                n = mandela.wrap64(n)
            if n == -(1 << 63):
                return "mnd_int_v((-9223372036854775807LL) - 1)"
            return "mnd_int_v(%dLL)" % n
        if tag == "fnum":
            v = node[1]
            if len(node) > 4 and node[4] == "f32":
                if math.isinf(v):
                    return "mnd_f32_c(-(double)INFINITY)" if v < 0 else "mnd_f32_c((double)INFINITY)"
                return "mnd_f32_c(%sf)" % repr(v)
            if math.isinf(v):
                return "mnd_f64_v(-(double)INFINITY)" if v < 0 else "mnd_f64_v((double)INFINITY)"
            return "mnd_f64_v(%s)" % repr(v)
        if tag == "str":
            lit, n = c_str(node[1])
            self.lit_n += 1
            slot = "mnd_lit_%d" % self.lit_n
            self.lit_decls.append("MndStr *%s;" % slot)
            return "mnd_ptr_v(MND_STR, (%s = %s ? %s : mnd_str_new(%s, %d)))" % (
                slot, slot, slot, lit, n)
        if tag == "bool":
            return "mnd_bool_v(%d)" % (1 if node[1] else 0)
        if tag == "nil":
            return "mnd_nil_v()"
        if tag == "var":
            if len(node) > 4 and node[4] == "m":
                cname = self.globals.get(node[1])
            else:
                cname = self.lookup(node[1])
            if cname is None:
                return 'mnd_undef_var("%s")' % node[1]
            if isinstance(cname, tuple):
                if cname[0] == "global":
                    return cname[1]
                if cname[0] == "fn":
                    return self.fn_value(cname[1])
                fail("error: `%s` cannot be used as a value here" % node[1])
            if cname.startswith("mnd_fn_"):
                return self.fn_value(cname)
            return cname
        if tag == "list":
            ewant = None
            if want and self.is_arr_ty(want):
                ewant = _cg_arr_split(want)[0]
                return self.call_arr("mnd_arr_lit",
                                     [self.expr(x, want=ewant) for x in node[1]])
            return self.call_arr("mnd_list_lit", [self.expr(x) for x in node[1]])
        if tag == "dict":
            es = []
            for p in node[1]:
                es.append(self.expr(p[0]))
                es.append(self.expr(p[1]))
            return self.call_arr("mnd_dict_lit", es)
        if tag == "slit":
            fty = dict((f[0], f[1]) for f in self.struct_fty.get(node[1], ()))
            es = [self.expr(p[1], want=fty.get(p[0])) for p in node[2]]
            names = ", ".join(c_str(p[0])[0] for p in node[2])
            if es:
                pre, ns = self.temps(es)
                arr = "(const MndValue[]){%s}" % ", ".join(ns)
                narr = "(const char *const[]){%s}" % names
            else:
                pre = ""
                arr = "NULL"
                narr = "NULL"
            return "({ %s mnd_struct_lit(&mnd_def_%s, %d, %s, %s); })" % (
                pre, self.structmap.get(node[1], node[1]), len(es), narr, arr)
        if tag == "question":
            dfr = []
            self.emit_defers(dfr)
            dtext = "".join(dfr)
            tmp = self.newtmp()
            return ("({ MndValue %s = %s; if (%s.u.st->fields[0].u.i == 1) "
                    "{ %s return %s; } %s.u.st->fields[1]; })"
                    % (tmp, self.expr(node[1]), tmp, dtext, tmp, tmp))
        if tag == "fnexpr":
            return self.gen_fnexpr(node)
        if tag == "sizeof" or tag == "alignof":
            seen = []
            v = self.lay_size(node[1], seen) if tag == "sizeof" \
                else self.lay_align(node[1], seen)
            if v < 0:
                fail("error: type `%s` has no compile-time layout" % node[1])
            return "mnd_int_v(%d)" % v
        if tag == "offsetof":
            v = self.lay_field_offset(node[1], node[2], [])
            if v < 0:
                fail("error: no layout offset for `%s` on `%s`" % (node[2], node[1]))
            return "mnd_int_v(%d)" % v
        if tag == "field":
            mv = self.module_value(node)
            if mv is not None:
                return mv
            if node[1][0] == "var":
                ed = self.enummap.get(node[1][1])
                if ed is not None:
                    defname, vnames, arities = ed
                    if node[2] not in vnames:
                        fail("error: enum `%s` has no variant `%s`"
                             % (node[1][1], node[2]))
                    tag_i = vnames.index(node[2])
                    if arities[tag_i] > 0:
                        fail("error: constructor `%s.%s` takes %d argument(s)"
                             % (node[1][1], node[2], arities[tag_i]))
                    return "mnd_enum_lit(&%s, %d, 0, NULL)" % (defname, tag_i)
            name_lit, _ = c_str(node[2])
            return "mnd_struct_get(%s, %s)" % (self.expr(node[1]), name_lit)
        if tag == "index":
            base = self.expr(node[1])
            if node[2][0] == "rng":
                lo = self.expr(node[2][1])
                hi = self.expr(node[2][2])
                pre, ns = self.temps([base, lo, hi])
                return "({ %s mnd_slice_view(%s, %s, %s); })" % (pre, ns[0], ns[1], ns[2])
            key = self.expr(node[2])
            pre, ns = self.temps([base, key])
            if self.unsafe_depth > 0:
                bt = self.ty_of(node[1])
                if bt and bt.startswith("ptr["):
                    return "({ %s mnd_index_get_raw(%s, %s); })" % (pre, ns[0], ns[1])
            return "({ %s mnd_index_get(%s, %s); })" % (pre, ns[0], ns[1])
        if tag == "bin":
            return self.gen_bin(node)
        if tag == "un":
            if node[1] == "-":
                return "mnd_neg(%s)" % self.expr(node[2])
            return "mnd_not(%s)" % self.expr(node[2])
        if tag == "call":
            return self.gen_call(node)
        raise mandela.Panic("codegen: unknown expression '%s'" % tag)

    def gen_bin(self, node):
        op = node[1]
        l = self.expr(node[2])
        r = self.expr(node[3])
        if op == "and":
            t = self.newtmp()
            return ("({ MndValue %s = %s; mnd_bool_v(mnd_truthy(%s) && mnd_truthy(%s)); })"
                    % (t, l, t, r))
        if op == "or":
            t = self.newtmp()
            return ("({ MndValue %s = %s; mnd_bool_v(mnd_truthy(%s) || mnd_truthy(%s)); })"
                    % (t, l, t, r))
        pre, ns = self.temps([l, r])
        a, b = ns
        if op == "==":
            return "({ %s mnd_bool_v(mnd_eq(%s, %s)); })" % (pre, a, b)
        if op == "!=":
            return "({ %s mnd_bool_v(!mnd_eq(%s, %s)); })" % (pre, a, b)
        fn = {"<": "mnd_lt", "<=": "mnd_le", ">": "mnd_gt", ">=": "mnd_ge",
              "+": "mnd_add", "-": "mnd_sub", "*": "mnd_mul", "/": "mnd_div",
              "%": "mnd_rem"}[op]
        return "({ %s %s(%s, %s); })" % (pre, fn, a, b)

    def c_ffi_type(self, t):
        if t == "int":
            return "long long"
        if t == "f64":
            return "double"
        if t == "bool":
            return "int"
        if t.startswith("ptr["):
            return "void *"
        return "char *"

    def c_ffi_ret(self, t):
        if t == "nil":
            return "void"
        return self.c_ffi_type(t)

    def c_ffi_arg(self, t, v):
        if t == "int":
            return v + ".u.i"
        if t == "f64":
            return v + ".u.f"
        if t == "bool":
            return v + ".u.b"
        if t.startswith("ptr["):
            return "mnd_ffi_ptr_arg(%s)" % v
        if t == "bytes":
            return "((char *)" + v + ".u.by->data)"
        return v + ".u.s->data"

    def c_ffi_retv(self, t, v):
        if t == "int":
            return "mnd_int_v(%s)" % v
        if t == "f64":
            return "mnd_f64_v(%s)" % v
        if t == "bool":
            return "mnd_bool_v(%s != 0)" % v
        if t.startswith("ptr["):
            return "mnd_ffi_ptr_ret(%s)" % v
        return "mnd_str_from_c(%s)" % v

    def gen_ext_call(self, cname, pts, ret, es):
        pre, na = self.temps(es)
        args = ", ".join(self.c_ffi_arg(pts[i], na[i]) for i in range(len(na)))
        cname = "mnd_ext_" + cname
        if ret == "nil":
            return "({ %s %s(%s); mnd_nil_v(); })" % (pre, cname, args)
        t = self.newtmp()
        return "({ %s %s %s = %s(%s); %s; })" % (
            pre, self.c_ffi_ret(ret), t, cname, args, self.c_ffi_retv(ret, t))

    def gen_call(self, node):
        fnode = node[1]
        if fnode[0] == "field":
            m = self.module_ref(fnode[1])
            if m is not None:
                r = m.export(fnode[2])
                if r is None:
                    fail("error: module `%s` has no member `%s`"
                         % (m.dotted, fnode[2]))
                if r[0] == "extern":
                    es = [self.expr(a) for a in node[2]]
                    return self.gen_ext_call(r[1], r[2], r[3], es)
                if r[0] != "fn":
                    fail("error: `%s.%s` is not callable"
                         % (m.dotted, fnode[2]))
                es = [self.expr(a) for a in node[2]]
                return self.calln(r[1], es)
            if fnode[1][0] == "var":
                ed = self.enummap.get(fnode[1][1])
                if ed is not None:
                    defname, vnames, arities = ed
                    if fnode[2] not in vnames:
                        fail("error: enum `%s` has no variant `%s`"
                             % (fnode[1][1], fnode[2]))
                    tag_i = vnames.index(fnode[2])
                    es = [self.expr(a) for a in node[2]]
                    if len(es) != arities[tag_i]:
                        fail("error: constructor `%s.%s` takes %d argument(s) "
                             "but %d were supplied"
                             % (fnode[1][1], fnode[2], arities[tag_i], len(es)))
                    if es:
                        pre, na = self.temps(es)
                        arr = "(const MndValue[]){%s}" % ", ".join(na)
                    else:
                        pre = ""
                        arr = "NULL"
                    return "({ %s mnd_enum_lit(&%s, %d, %d, %s); })" % (
                        pre, defname, tag_i, len(es), arr)
            recv = self.expr(fnode[1])
            mname = fnode[2]
            pre_r, nr = self.temps([recv])
            es = [self.expr(a) for a in node[2]]
            if es:
                pre_a, na = self.temps(es)
                arr = "(const MndValue[]){%s}" % ", ".join(na)
            else:
                pre_a = ""
                arr = "NULL"
            name_lit, _ = c_str(mname)
            return "({ %s %s mnd_call_method(%s, %s, %d, %s); })" % (
                pre_r, pre_a, nr[0], name_lit, len(es), arr)
        if fnode[0] != "var":
            ct = self.expr(fnode)
            es = [self.expr(a) for a in node[2]]
            return self.value_call(ct, "<expr>", es)
        name = fnode[1]
        if name in ("Ok", "Err"):
            if len(node[2]) != 1:
                fail("error: constructor `Result.%s` takes 1 argument but %d "
                     "were given" % (name, len(node[2])))
            es = [self.expr(a) for a in node[2]]
            pre, na = self.temps(es)
            tag = 0 if name == "Ok" else 1
            return ("({ %s mnd_enum_lit(&mnd_def_Result, %d, 1, "
                    "(const MndValue[]){%s}); })" % (pre, tag, na[0]))
        sig = self.fn_sig.get(name)
        if sig:
            es = [self.expr(a, want=sig[0][i] if i < len(sig[0]) else None)
                  for i, a in enumerate(node[2])]
        else:
            es = [self.expr(a) for a in node[2]]
        builtins = {
            "print": "mnd_bi_print", "eprint": "mnd_bi_eprint", "len": "mnd_bi_len",
            "str": "mnd_bi_str", "int": "mnd_bi_int", "f64": "mnd_bi_f64",
            "f32": "mnd_bi_f32",
            "chr": "mnd_bi_chr", "ord": "mnd_bi_ord", "push": "mnd_bi_push",
            "pop": "mnd_bi_pop",
            "split": "mnd_bi_split", "substr": "mnd_bi_substr",
            "read_file": "mnd_bi_read_file", "write_file": "mnd_bi_write_file",
            "file_exists": "mnd_bi_file_exists",
            "dir_exists": "mnd_bi_dir_exists",
            "args": "mnd_bi_args", "fatal": "mnd_bi_fatal", "exit": "mnd_bi_exit",
            "range": "mnd_range_err",
            "alloc": "mnd_bi_alloc", "own_new": "mnd_bi_own_new", "own_free": "mnd_bi_free",
            "arena_new": "mnd_bi_arena_new",
            "arena_alloc": "mnd_bi_arena_alloc", "arena_free": "mnd_bi_arena_free",
            "alloc_new": "mnd_bi_alloc_new", "alloc_alloc": "mnd_bi_alloc_alloc",
            "alloc_reset": "mnd_bi_alloc_reset", "alloc_free": "mnd_bi_alloc_free",
            "alloc_total": "mnd_bi_alloc_total", "union_active": "mnd_bi_union_active",
            "ptr_len": "mnd_bi_ptr_len", "is_null": "mnd_bi_is_null",
            "map": "mnd_bi_map", "filter": "mnd_bi_filter", "sort": "mnd_bi_sort",
            "join": "mnd_bi_join",
            "mutex_new": "mnd_bi_mutex_new", "mutex_lock": "mnd_bi_mutex_lock",
            "mutex_unlock": "mnd_bi_mutex_unlock",
            "atomic_new": "mnd_bi_atomic_new", "atomic_add": "mnd_bi_atomic_add",
            "atomic_get": "mnd_bi_atomic_get", "atomic_set": "mnd_bi_atomic_set",
            "now_millis": "mnd_bi_now_millis", "mono_millis": "mnd_bi_mono_millis",
            "env_get": "mnd_bi_env_get", "env_set": "mnd_bi_env_set",
            "exec": "mnd_bi_exec", "exec_capture": "mnd_bi_exec_capture",
            "list_dir": "mnd_bi_list_dir", "file_size": "mnd_bi_file_size",
            "rename_file": "mnd_bi_rename_file", "remove_file": "mnd_bi_remove_file",
            "bytes_new": "mnd_bi_bytes_new", "bytes_len": "mnd_bi_bytes_len",
            "bytes_get": "mnd_bi_bytes_get", "bytes_set": "mnd_bi_bytes_set",
            "str_to_bytes": "mnd_bi_str_to_bytes", "bytes_to_str": "mnd_bi_bytes_to_str",
            "read_chunk": "mnd_bi_read_chunk", "write_stdout": "mnd_bi_write_stdout",
            "abs": "mnd_bi_abs", "min": "mnd_bi_min", "max": "mnd_bi_max", "sqrt": "mnd_bi_sqrt", "floor": "mnd_bi_floor",
            "ceil": "mnd_bi_ceil", "round": "mnd_bi_round", "pow": "mnd_bi_pow",
        }
        if name == "spawn":
            pre, na = self.temps(es)
            return "({ %s mnd_bi_spawn(%d, (const MndValue[]){%s}); })" % (
                pre, len(es), ", ".join(na))
        if name == "stack_alloc":
            if len(es) == 2:
                return ("({ int64_t sn = mnd_require_index(%s); if (sn < 0) mnd_panic(\"stack buffer length must not be negative\"); MndValue *ss = (MndValue *)alloca("
                        "sizeof(MndValue) * (size_t)(sn > 0 ? sn : 1)); "
                        "for (int64_t si = 0; si < sn; si++) { ss[si] = %s; } "
                        "MndPtr *sp = (MndPtr *)mnd_alloc(sizeof(MndPtr)); "
                        "sp->slots = ss; sp->len = sn; sp->off = 0; sp->owner = NULL; sp->gen = 0; "
                        "mnd_ptr_v(MND_PTR, sp); })" % (es[0], es[1]))
        if name in builtins:
            return self.calln(builtins[name], es)
        if name in self.extmap:
            cn, pts, ret = self.extmap[name]
            return self.gen_ext_call(cn, pts, ret, es)
        cv = self.lookup_scope(name)
        if cv is not None:
            return self.value_call(cv, name, es)
        b = self.globals.get(name)
        if isinstance(b, tuple):
            if b[0] == "extern":
                return self.gen_ext_call(b[1], b[2], b[3], es)
            if b[0] == "fn":
                return self.calln(b[1], es)
            fail("error: `%s` is not callable here" % name)
        if isinstance(b, str) and b.startswith("g_"):
            return self.value_call(b, name, es)
        if isinstance(b, str):
            return self.calln(b, es)
        return self.calln("mnd_fn_" + name, es)

    def fn_head(self, f):
        attrs = f[8] if len(f) > 8 else []
        pre = ""
        if "noinline" in attrs:
            pre = "__attribute__((noinline)) "
        if "inline" in attrs:
            return pre + "static inline "
        return pre + "static "

    def gen_fn(self, unit, f, sname=None):
        self.cur_ret.append(f[3] or None)
        name, params, body = f[1], f[2], f[4]
        self.globals = unit.namemap
        self.structmap = unit.structmap
        self.push_scope()
        decls = []
        arith = ""
        if sname is not None:
            want = len(params) - 1
            arith = 'if (n != %d) mnd_panic_arity("%s", %d, n);' % (want, name, want)
            self.declare("self")
            decls.append("MndValue %s = recv;" % self.lookup("self"))
            for i, p in enumerate(params[1:]):
                pc = self.declare(p[0])
                self.tys[-1][p[0]] = p[1] or None
                decls.append("MndValue %s = args[%d];" % (pc, i))
            sig = ("%sMndValue mnd_m_%s_%s(MndValue recv, int64_t n, "
                   "const MndValue *args)") % (self.fn_head(f), sname, name)
        else:
            psigs = []
            for p in params:
                pc = self.declare(p[0])
                self.tys[-1][p[0]] = p[1] or None
                psigs.append("MndValue %s" % pc)
            sig = "%sMndValue mnd_fn_%s%s(%s)" % (
                self.fn_head(f), unit.prefix, name,
                ", ".join(psigs) or "void")
        self.bodies.append(sig + " {")
        tname = name if sname is None else sname + "." + name
        tfile = unit.path or self.entry_path
        self.trace = True
        self.bodies.append('mnd_trace_enter("%s", "%s", %d);' % (
            c_str_text(tname), c_str_text(tfile), f[5]))
        if arith:
            self.bodies.append("    " + arith)
        for d in decls:
            self.bodies.append("    " + d)
        self.fndefers.append([])
        for s in body:
            self.stmt(s, self.bodies)
        self.emit_defers(self.bodies)
        self.bodies.append("mnd_trace_exit();")
        self.bodies.append("    return mnd_nil_v();")
        self.bodies.append("}")
        self.trace = False
        self.fndefers.pop()
        self.pop_scope()
        self.cur_ret.pop()
        if len(f) > 9 and f[9] and sname is None:
            self.exports.append(self.export_wrapper(
                f, "mnd_fn_%s%s" % (unit.prefix, name)))

    def export_wrapper(self, f, cname):
        name, params, ret = f[1], f[2], f[3]
        ps = ["%s %s" % (export_c_ret(p[1]), p[0]) for p in params]
        pl = ", ".join(ps) or "void"
        lines = ['__attribute__((visibility("default"))) %s %s(%s) {'
                 % (export_c_ret(ret), name, pl)]
        args = [export_conv_in(p[1], p[0]) for p in params]
        call = "%s(%s)" % (cname, ", ".join(args))
        if ret == "":
            lines.append("    (void)%s;" % call)
        else:
            lines.append("    return %s;" % export_conv_out(ret, call))
        lines.append("}")
        return lines

    def scan_instantiations(self, prog):
        for u in prog.order:
            for it in u.items:
                if it[0] == "def":
                    self.scan_stmts(u, it[4])
                elif it[0] == "struct":
                    for m in it[3]:
                        self.scan_stmts(u, m[4])
                elif it[0] in ("let", "const"):
                    self.scan_expr(u, it[3])

    def scan_stmts(self, u, stmts):
        for s in stmts:
            t = s[0]
            if t == "let" or t == "const":
                self.scan_expr(u, s[3])
            elif t == "assign":
                self.scan_expr(u, s[2])
            elif t == "expr":
                self.scan_expr(u, s[1])
            elif t == "return":
                if s[1] is not None:
                    self.scan_expr(u, s[1])
            elif t == "if":
                for cond, body in s[1]:
                    self.scan_expr(u, cond)
                    self.scan_stmts(u, body)
                if s[2] is not None:
                    self.scan_stmts(u, s[2])
            elif t == "while":
                self.scan_expr(u, s[1])
                self.scan_stmts(u, s[2])
            elif t == "for":
                self.scan_expr(u, s[2])
                self.scan_stmts(u, s[3])
            elif t == "unsafe":
                self.scan_stmts(u, s[1])

    def scan_expr(self, u, e):
        if e is None or not isinstance(e, list):
            return
        t = e[0]
        if t == "slit":
            nm = e[1]
            if "[" in nm:
                self.add_instantiation(u, nm)
            for f in e[2]:
                self.scan_expr(u, f[1])
        elif t == "bin":
            self.scan_expr(u, e[2])
            self.scan_expr(u, e[3])
        elif t == "un":
            self.scan_expr(u, e[2])
        elif t == "call":
            self.scan_expr(u, e[1])
            for a in e[2]:
                self.scan_expr(u, a)
        elif t == "index":
            self.scan_expr(u, e[1])
            self.scan_expr(u, e[2])
        elif t == "field":
            self.scan_expr(u, e[1])
        elif t == "list":
            for x in e[1]:
                self.scan_expr(u, x)
        elif t == "dict":
            for kv in e[1]:
                self.scan_expr(u, kv[0])
                self.scan_expr(u, kv[1])

    def add_instantiation(self, u, nm):
        if nm in u.structmap:
            return
        bi = nm.index("[")
        base = nm[:bi]
        bsym = u.structmap.get(base)
        if bsym is None:
            return
        sym = bsym + "_" + nm[bi + 1:-1].replace("[", "_").replace("]", "_").replace(",", "__")
        if sym not in self.struct_fields:
            self.struct_order.append(sym)
            self.struct_fields[sym] = self.struct_fields[bsym]
            self.struct_methods[sym] = [(mn, bsym)
                                        for mn, own in self.struct_methods[bsym]]
            self.struct_display[sym] = self.struct_display[bsym] + nm[bi:]
            self.struct_tps[sym] = self.struct_tps[bsym]
            self.struct_lay[sym] = self.struct_lay[bsym]
        u.structmap[nm] = sym

    def pat_cond(self, pat, acc):
        kind = pat[1]
        if kind == "lit":
            return "mnd_eq(%s, %s)" % (acc, self.expr(pat[2]))
        if kind == "variant":
            em = pat[2]
            if em == "":
                cands = [k for k, v in self.enummap.items()
                         if pat[3] in v[1]]
                em = cands[0] if len(cands) == 1 else "Result"
            defname, vnames, arities = self.enummap[em]
            tag = vnames.index(pat[3])
            cond = ("(%s.tag == MND_STRUCT && %s.u.st->def == &%s && "
                    "%s.u.st->fields[0].u.i == %d)") % (acc, acc, defname, acc, tag)
            for i, sp in enumerate(pat[4]):
                if sp[1] == "lit":
                    cond += " && mnd_eq(%s.u.st->fields[%d], %s)" % (
                        acc, 1 + i, self.expr(sp[2]))
                elif sp[1] == "variant":
                    cond += " && " + self.pat_cond(
                        sp, "%s.u.st->fields[%d]" % (acc, 1 + i))
            return cond
        return "1"

    def pat_binds(self, pat, acc, out):
        kind = pat[1]
        if kind == "bind":
            pc = self.declare(pat[2])
            out.append("            MndValue %s = %s;" % (pc, acc))
        elif kind == "variant":
            for i, sp in enumerate(pat[4]):
                self.pat_binds(sp, "%s.u.st->fields[%d]" % (acc, 1 + i), out)

    def gen_match(self, node, out):
        subject, cases = node[1], node[2]
        tmp = self.newtmp()
        mt = self.newtmp()
        out.append("({ MndValue %s = %s; int64_t %s = 0;"
                   % (tmp, self.expr(subject), mt))
        for c in cases:
            pat, body, guard = c[1], c[2], c[3]
            out.append("    if (!%s && (%s)) {" % (mt, self.pat_cond(pat, tmp)))
            self.push_scope()
            self.pat_binds(pat, tmp, out)
            if guard is None:
                for s in body:
                    self.stmt(s, out)
                out.append("        %s = 1;" % mt)
            else:
                out.append("        if (mnd_truthy(%s)) {" % self.expr(guard))
                for s in body:
                    self.stmt(s, out)
                out.append("            %s = 1;" % mt)
                out.append("        }")
            self.pop_scope()
            out.append("    }")
        out.append("    if (!%s) {" % mt)
        out.append('        mnd_panic("match: no arm matched the value");')
        out.append("    } });")

    def gen_forpair(self, node, out):
        k, v, it, body = node[1], node[2], node[3], node[4]
        dv = self.newtmp()
        out.append("{")
        out.append("MndValue %s = %s;" % (dv, self.expr(it)))
        out.append("MndDict *dd%s = %s.u.d;" % (dv, dv))
        out.append("for (int64_t fi = 0; fi < dd%s->nent; fi += 1) {" % dv)
        out.append("    MndEntry *fe = &dd%s->entries[fi];" % dv)
        out.append("    if (!fe->used) continue;")
        self.push_scope()
        kc = self.declare(k)
        vc = self.declare(v)
        out.append("MndValue %s = fe->key;" % kc)
        out.append("MndValue %s = fe->val;" % vc)
        for s in body:
            self.stmt(s, out)
        self.pop_scope()
        out.append("}")
        out.append("}")

    def need_stmts(self, stmts, bound, out):
        for s in stmts:
            self.need_stmt(s, bound, out)

    def need_stmt(self, s, bound, out):
        t = s[0]
        if t == "let" or t == "const":
            self.need_expr(s[3], bound, out)
            bound.add(s[1])
        elif t == "assign":
            if s[1][0] != "var":
                self.need_expr(s[1], bound, out)
            self.need_expr(s[2], bound, out)
        elif t == "expr":
            self.need_expr(s[1], bound, out)
        elif t == "return":
            if s[1] is not None:
                self.need_expr(s[1], bound, out)
        elif t == "if":
            for cond, body in s[1]:
                self.need_expr(cond, bound, out)
                self.need_stmts(body, set(bound), out)
            if s[2] is not None:
                self.need_stmts(s[2], set(bound), out)
        elif t == "while":
            self.need_expr(s[1], bound, out)
            self.need_stmts(s[2], set(bound), out)
        elif t == "for":
            self.need_expr(s[2], bound, out)
            self.need_stmts(s[3], bound | {s[1]}, out)
        elif t == "forpair":
            self.need_expr(s[3], bound, out)
            self.need_stmts(s[4], bound | {s[1], s[2]}, out)
        elif t == "unsafe":
            self.need_stmts(s[1], bound, out)

    def need_expr(self, e, bound, out):
        if e is None or not isinstance(e, list):
            return
        t = e[0]
        if t == "var":
            if e[1] not in bound and e[1] not in self.need_skip:
                out.add(e[1])
        elif t == "bin":
            self.need_expr(e[2], bound, out)
            self.need_expr(e[3], bound, out)
        elif t == "un":
            self.need_expr(e[2], bound, out)
        elif t == "question":
            self.need_expr(e[1], bound, out)
        elif t == "call":
            self.need_expr(e[1], bound, out)
            for a in e[2]:
                self.need_expr(a, bound, out)
        elif t == "index":
            self.need_expr(e[1], bound, out)
            self.need_expr(e[2], bound, out)
        elif t == "field":
            self.need_expr(e[1], bound, out)
        elif t == "list":
            for x in e[1]:
                self.need_expr(x, bound, out)
        elif t == "dict":
            for kv in e[1]:
                self.need_expr(kv[0], bound, out)
                self.need_expr(kv[1], bound, out)
        elif t == "slit":
            for f in e[2]:
                self.need_expr(f[1], bound, out)
        elif t == "fnexpr":
            inner_bound = bound | set(p[0] for p in e[1])
            self.need_stmts(e[3], inner_bound, out)

    def gen_fnexpr(self, node):
        self.cur_ret.append(node[2] or None)
        params, body = node[1], node[3]
        self.lam_n += 1
        cname = "mnd_fn_lam_%d" % self.lam_n
        need = set()
        mutcaps = []
        caps_arg = node[6] if len(node) > 6 else []
        if caps_arg:
            self.need_skip = set(caps_arg)
            for cn in caps_arg:
                cv = self.lookup_scope(cn)
                if cv is None:
                    raise mandela.Panic("mutable capture `%s` has no enclosing binding" % cn)
                mutcaps.append((cn, cv))
        self.need_stmts(body, set(p[0] for p in params), need)
        if caps_arg:
            self.need_skip = set()
        caps = []
        for nm in sorted(need):
            cv = self.lookup_scope(nm)
            if cv is not None:
                caps.append((nm, cv))
        ncaps = len(caps) + len(mutcaps)
        self.protos.append("static MndValue %s(void *, int64_t, const MndValue *);" % cname)
        lam_body = []
        self.lam_queue.append(lam_body)
        self.push_scope()
        decls = []
        for i, p in enumerate(params):
            pc = self.declare(p[0])
            self.tys[-1][p[0]] = p[1] or None
            decls.append("MndValue %s = args[%d];" % (pc, i))
        lam_body.append("static MndValue %s(void *mnd_cl, int64_t n, const MndValue *args) {" % cname)
        lam_body.append("    (void)n;")
        if ncaps:
            lam_body.append("    MndValue **cl_r = (MndValue **)mnd_cl;")
            ci = 0
            for nm, cv in caps:
                self.declare_expr(nm, "(*cl_r[%d])" % ci)
                ci += 1
            for nm, cv in mutcaps:
                self.declare_expr(nm, "(*cl_r[%d])" % ci)
                ci += 1
        else:
            lam_body.append("    (void)mnd_cl;")
        for d in decls:
            lam_body.append("    " + d)
        self.fndefers.append([])
        saved_trace = self.trace
        self.trace = False
        for s in body:
            self.stmt(s, lam_body)
        self.emit_defers(lam_body)
        lam_body.append("    return mnd_nil_v();")
        lam_body.append("}")
        self.trace = saved_trace
        self.fndefers.pop()
        self.pop_scope()
        self.cur_ret.pop()
        k = len(params)
        if not ncaps:
            return "mnd_fn_val(%s, NULL, %d)" % (cname, k)
        parts = ["({ MndValue **cl_e = mnd_alloc(sizeof(MndValue *) * %d);" % ncaps]
        ci = 0
        for nm, cv in caps:
            parts.append(" cl_e[%d] = mnd_box(%s);" % (ci, cv))
            ci += 1
        for nm, cv in mutcaps:
            parts.append(" cl_e[%d] = &%s;" % (ci, cv))
            ci += 1
        parts.append(" mnd_fn_val(%s, cl_e, %d); })" % (cname, k))
        return "".join(parts)

    def gen_trampoline(self, unit, f):
        name, params = f[1], f[2]
        cname = "mnd_fn_%s%s" % (unit.prefix, name)
        tr = "mnd_tr_%s%s" % (unit.prefix, name)
        k = len(params)
        self.protos.append("static MndValue %s(void *, int64_t, const MndValue *);" % tr)
        self.bodies.append("static MndValue %s(void *mnd_env, int64_t n, const MndValue *args) {" % tr)
        self.bodies.append("    (void)mnd_env;")
        if k == 0:
            self.bodies.append("    (void)n; (void)args;")
            self.bodies.append("    return %s();" % cname)
        else:
            self.bodies.append('    if (n != %d) mnd_panic_arity("%s", %d, n);' % (k, name, k))
            self.bodies.append("    return %s(%s);" % (
                cname, ", ".join("args[%d]" % i for i in range(k))))
        self.bodies.append("}")

    def generate(self, prog):
        self.entry_path = prog.entry.path
        for u in prog.order:
            self.collect(u)
        for u in prog.order:
            self.resolve_binds(u)
        self.scan_instantiations(prog)
        for unit, sname, m in self.methods:
            self.protos.append(
                "%sMndValue mnd_m_%s_%s(MndValue, int64_t, const MndValue *);"
                % (self.fn_head(m), sname, m[1]))
        for unit, f in self.fns:
            self.protos.append("%sMndValue mnd_fn_%s%s(%s);" % (
                self.fn_head(f), unit.prefix, f[1],
                ", ".join(["MndValue"] * len(f[2])) or "void"))
        for u in prog.order:
            if u.path is not None and u.dotted != "":
                self.protos.append("static void mnd_init_%s(void);" % u.prefix)
                self.gdecls.append("static int mnd_inited_%s = 0;" % u.prefix)
        for sname in self.struct_order:
            fields = self.struct_fields[sname]
            methods = self.struct_methods[sname]
            farr = ", ".join(c_str(f)[0] for f in fields) or '""'
            marr = ", ".join('{"%s", mnd_m_%s_%s}' % (mn, own, mn)
                             for mn, own in methods) or '{0, 0}'
            self.tables.append("static const char *mnd_fld_%s[] = {%s};"
                               % (sname, farr))
            self.tables.append("static const MndMethodEntry mnd_mtab_%s[] = {%s};"
                               % (sname, marr))
            utail = "0, 1" if sname in self.union_syms else "0"
            self.tables.append(
                'static const MndStructDef mnd_def_%s = {"%s", %d, mnd_fld_%s, %d, mnd_mtab_%s, 0, NULL, NULL, %s};'
                % (sname, self.struct_display[sname], len(fields), sname,
                   len(methods), sname, utail))
        self.enums.append((None, ["enum", "Result", []], "mnd_def_Result",
                           ["Ok", "Err"], [1, 1], 1, ["tag", "p0"]))
        for unit, it, defname, vnames, arities, maxar, fnames in self.enums:
            farr = ", ".join(c_str(f)[0] for f in fnames) or '""'
            varr = ", ".join(c_str(v)[0] for v in vnames) or '""'
            iarr = ", ".join(str(a) for a in arities) or "0"
            self.tables.append("static const char *mnd_fld_%s[] = {%s};"
                               % (defname, farr))
            self.tables.append("static const char *mnd_vars_%s[] = {%s};"
                               % (defname, varr))
            self.tables.append("static const int64_t mnd_vari_%s[] = {%s};"
                               % (defname, iarr))
            self.tables.append("static const MndMethodEntry mnd_mtab_%s[] = {{0, 0}};"
                               % defname)
            self.tables.append(
                'static const MndStructDef %s = {"%s", %d, mnd_fld_%s, 0, mnd_mtab_%s, 1, mnd_vars_%s, mnd_vari_%s, %d};'
                % (defname, it[1], 1 + maxar, defname, defname, defname,
                   defname, len(vnames)))
        for unit, sname, m in self.methods:
            self.gen_fn(unit, m, sname=sname)
        for unit, f in self.fns:
            self.gen_fn(unit, f)
        for unit, f in self.fns:
            self.gen_trampoline(unit, f)
        for u in prog.order:
            self.gen_init(u)
        parts = [RUNTIME_C, ""]
        if self.lit_decls:
            parts.append("/* ---- string literal cache slots ---- */")
            parts.extend(self.lit_decls)
            parts.append("")
        if self.ext_protos:
            parts.append("/* ---- extern declarations ---- */")
            parts.extend(self.ext_protos)
            parts.append("")
        parts.append("/* ---- generated program ---- */")
        parts.extend(self.protos)
        parts.extend(self.tables)
        parts.append("")
        parts.extend(self.gdecls)
        parts.extend(self.bodies)
        for lam_lines in self.lam_queue:
            parts.extend(lam_lines)
        parts.append("")
        if self.exports:
            parts.append("/* ---- exported ABI ---- */")
            for w in self.exports:
                parts.extend(w)
            parts.append("")
        if self.lib_mode:
            parts.append("__attribute__((constructor)) static void mnd_lib_init(void) {")
            parts.append("    mnd_g_args = mnd_rt_args(0, NULL);")
            for line in self.main:
                parts.append("    " + line)
            parts.append("}")
        else:
            parts.append("int main(int argc, char **argv) {")
            parts.append("    mnd_g_args = mnd_rt_args(argc, argv);")
            for line in self.main:
                parts.append("    " + line)
            parts.append("    return 0;")
            parts.append("}")
        return "\n".join(parts) + "\n"

    def resolve_binds(self, unit):
        for src, name, alias, line, col in unit.pending:
            r = src.export(name)
            if r is None:
                raise mandela.CompileError(
                    "cannot import name `%s` from module `%s`"
                    % (name, src.dotted), line, col)
            unit.binds[alias or name] = r
            if r[0] == "struct":
                unit.structmap[alias or name] = r[1]
        nm = {}
        for n in unit.fns:
            nm[n] = "mnd_fn_" + unit.prefix + n
        for n in unit.lets:
            nm[n] = "g_" + unit.prefix + n
        for bname, b in unit.binds.items():
            nm[bname] = b
            if isinstance(b, tuple) and b[0] == "fn":
                self.fn_arity[b[1]] = b[2]
            if isinstance(b, tuple) and b[0] == "enum":
                self.enummap[bname] = (b[1], b[2], b[3])
        unit.namemap = nm

    def gen_init(self, unit):
        if unit.path is None:
            return
        self.globals = unit.namemap
        self.structmap = unit.structmap
        stmts = [it for it in unit.items
                 if it[0] not in ("import", "from", "def", "struct", "union",
                                  "enum", "macrodef")]
        deps = [d for d in unit.import_seq if d.path is not None]
        if unit.dotted == "":
            for d in deps:
                self.main.append("mnd_init_%s();" % d.prefix)
            for it in stmts:
                self.stmt(it)
            return
        self.bodies.append("static void mnd_init_%s(void) {" % unit.prefix)
        self.bodies.append("    if (mnd_inited_%s) { return; }" % unit.prefix)
        self.bodies.append("    mnd_inited_%s = 1;" % unit.prefix)
        for d in deps:
            self.bodies.append("    mnd_init_%s();" % d.prefix)
        for it in stmts:
            self.stmt(it, self.bodies)
        self.bodies.append("}")

OPT_STATE = {
    "names": [], "nodes": [], "impure": [], "pure": [], "loopfree": [],
    "bad": [], "callees": [], "fold": [],
    "pos": 0, "blk": 0, "special": False, "locals": {}, "reads": {},
    "stores": [], "decide": {},
}

class _OStore:
    __slots__ = ("name", "pos", "blk", "loop", "islet", "isexpr", "node")

    def __init__(self, name, pos, blk, loop, islet, isexpr, node):
        self.name = name
        self.pos = pos
        self.blk = blk
        self.loop = loop
        self.islet = islet
        self.isexpr = isexpr
        self.node = node

def _wrap64(v):
    v &= (1 << 64) - 1
    if v >= (1 << 63):
        v -= 1 << 64
    return v

def _ovi(i):
    return {"done": False, "ok": True, "isb": False, "i": i, "b": False}

def _ovb(b):
    return {"done": False, "ok": True, "isb": True, "i": 0, "b": b}

def _ofail():
    return {"done": False, "ok": False, "isb": False, "i": 0, "b": False}

def _olidx(name):
    try:
        return OPT_STATE["names"].index(name)
    except ValueError:
        return -1

def opt_run(loader):
    for u in loader.order:
        _opt_unit(u.dotted, u.items)

def _opt_unit(dotted, items):
    S = OPT_STATE
    S["names"] = []
    S["nodes"] = []
    S["impure"] = []
    S["pure"] = []
    S["loopfree"] = []
    S["bad"] = []
    S["callees"] = []
    S["fold"] = []
    for it in items:
        if it[0] == "def":
            S["names"].append(it[1])
            S["nodes"].append(it)
        elif it[0] == "struct":
            for m in it[3]:
                if m[0] == "def":
                    S["names"].append(m[1])
                    S["nodes"].append(m)
    n = len(S["names"])
    for _ in range(n):
        S["impure"].append(False)
        S["pure"].append(False)
        S["loopfree"].append(True)
        S["bad"].append(False)
        S["fold"].append(False)
        S["callees"].append([])
    for i in range(n):
        _scan_def(S["nodes"][i], i)
    _fixpoint(n)
    for i in range(n):
        d = S["nodes"][i]
        pok = True
        for p in d[2]:
            if p[1] != "int" and p[1] != "bool":
                pok = False
        if len(d[7]) > 0:
            pok = False
        if d[3] != "int" and d[3] != "bool" and d[3] != "":
            pok = False
        S["fold"][i] = S["pure"][i] and S["loopfree"][i] and not S["bad"][i] and pok
    _fold_items(items)
    for i in range(n):
        S["nodes"][i][4] = _strip(S["nodes"][i][4])
    for i in range(n):
        d = S["nodes"][i]
        S["pos"] = 0
        S["special"] = False
        S["locals"] = {}
        for pp in d[2]:
            S["locals"][pp[0]] = -1
        S["reads"] = {}
        S["stores"] = []
        S["decide"] = {}
        _walk(d[4], False, 0)
        _decide_stores()
        S["pos"] = 0
        d[4] = _walk(d[4], False, 1)

def _fixpoint(n):
    S = OPT_STATE
    for i in range(n):
        S["pure"][i] = not S["impure"][i]
    changed = True
    guard = 0
    while changed and guard <= n + 1:
        changed = False
        guard += 1
        for i in range(n):
            if S["pure"][i]:
                for cn in S["callees"][i]:
                    ci = _olidx(cn)
                    if ci >= 0 and not S["pure"][ci]:
                        S["pure"][i] = False
                        changed = True

def _scan_def(d, idx):
    S = OPT_STATE
    scanlocals = {}
    for p in d[2]:
        if p[1] != "int" and p[1] != "bool" and p[1] != "":
            S["impure"][idx] = True
        scanlocals[p[0]] = True
    _scan_stmts(d[4], idx, False, scanlocals)

def _scan_stmts(stmts, idx, inloop, scanlocals):
    for st in stmts:
        _scan_stmt(st, idx, inloop, scanlocals)

def _scan_stmt(st, idx, inloop, scanlocals):
    S = OPT_STATE
    tag = st[0]
    if tag in ("let", "const"):
        _expr_scan(st[3], idx)
        if st[1] not in scanlocals:
            scanlocals[st[1]] = True
        return
    if tag == "for":
        if st[1] not in scanlocals:
            scanlocals[st[1]] = True
        _expr_scan(st[2], idx)
        _scan_stmts(st[3], idx, True, scanlocals)
        return
    if tag == "assign":
        if st[1][0] != "var":
            S["impure"][idx] = True
        elif st[1][1] not in scanlocals:
            S["impure"][idx] = True
        _expr_scan(st[2], idx)
        return
    if tag == "expr":
        _expr_scan(st[1], idx)
        return
    if tag == "return":
        if st[1] is not None:
            _expr_scan(st[1], idx)
        return
    if tag == "if":
        for br in st[1]:
            _expr_scan(br[0], idx)
            _scan_stmts(br[1], idx, inloop, scanlocals)
        if st[2] is not None:
            _scan_stmts(st[2], idx, inloop, scanlocals)
        return
    if tag == "while":
        S["loopfree"][idx] = False
        _expr_scan(st[1], idx)
        _scan_stmts(st[2], idx, True, scanlocals)
        return
    if tag == "for":
        S["loopfree"][idx] = False
        _expr_scan(st[2], idx)
        _scan_stmts(st[3], idx, True, scanlocals)
        return
    if tag == "unsafe":
        S["impure"][idx] = True
        S["bad"][idx] = True
        return
    if tag in ("match", "defer", "mac"):
        S["impure"][idx] = True
        S["bad"][idx] = True
        return
    if tag in ("break", "continue"):
        return
    S["impure"][idx] = True

def _expr_scan(e, idx):
    S = OPT_STATE
    tag = e[0]
    if tag in ("num", "bool", "str", "fnum", "nil", "var"):
        return
    if tag == "bin":
        _expr_scan(e[2], idx)
        _expr_scan(e[3], idx)
        return
    if tag == "un":
        _expr_scan(e[2], idx)
        return
    if tag == "field":
        _expr_scan(e[1], idx)
        return
    if tag == "slit":
        for p in e[2]:
            _expr_scan(p[1], idx)
        return
    if tag == "list":
        for it in e[1]:
            _expr_scan(it, idx)
        return
    if tag == "dict":
        for p in e[1]:
            _expr_scan(p[0], idx)
            _expr_scan(p[1], idx)
        return
    if tag == "call":
        if e[1][0] == "var":
            ci = _olidx(e[1][1])
            if ci >= 0:
                S["callees"][idx].append(e[1][1])
            else:
                S["impure"][idx] = True
        else:
            S["impure"][idx] = True
        for a in e[2]:
            _expr_scan(a, idx)
        return
    S["impure"][idx] = True

def _fold_items(items):
    for it in items:
        if it[0] == "def":
            _fold_stmts(it[4])
        elif it[0] == "struct":
            for m in it[3]:
                if m[0] == "def":
                    _fold_stmts(m[4])
        elif it[0] == "let":
            if it[3] is not None:
                _fold_expr(it[3])

def _fold_stmts(stmts):
    for st in stmts:
        _fold_stmt(st)

def _fold_stmt(st):
    tag = st[0]
    if tag in ("let", "const"):
        if st[3] is not None:
            _fold_expr(st[3])
        return
    if tag == "assign":
        _fold_expr(st[1])
        _fold_expr(st[2])
        return
    if tag in ("expr", "return"):
        if st[1] is not None:
            _fold_expr(st[1])
        return
    if tag == "if":
        for br in st[1]:
            _fold_expr(br[0])
            _fold_stmts(br[1])
        if st[2] is not None:
            _fold_stmts(st[2])
        return
    if tag == "while":
        _fold_expr(st[1])
        _fold_stmts(st[2])
        return
    if tag == "for":
        _fold_expr(st[2])
        _fold_stmts(st[3])
        return
    if tag == "unsafe":
        _fold_stmts(st[1])
        return

def _fold_expr(e):
    tag = e[0]
    if tag == "call":
        for a in e[2]:
            _fold_expr(a)
        _try_fold(e)
        return
    if tag == "bin":
        _fold_expr(e[2])
        _fold_expr(e[3])
        return
    if tag == "un":
        _fold_expr(e[2])
        return
    if tag == "field":
        _fold_expr(e[1])
        return
    if tag == "index":
        _fold_expr(e[1])
        _fold_expr(e[2])
        return
    if tag == "slit":
        for p in e[2]:
            _fold_expr(p[1])
        return
    if tag == "list":
        for it in e[1]:
            _fold_expr(it)
        return
    if tag == "dict":
        for p in e[1]:
            _fold_expr(p[0])
            _fold_expr(p[1])
        return

def _try_fold(c):
    if c[1][0] != "var":
        return False
    idx = _olidx(c[1][1])
    if idx < 0 or not OPT_STATE["fold"][idx]:
        return False
    d = OPT_STATE["nodes"][idx]
    if len(c[2]) != len(d[2]):
        return False
    env = {}
    for k in range(len(d[2])):
        p = d[2][k]
        a = c[2][k]
        v = _arg_val(a)
        if not v["ok"]:
            return False
        if p[1] == "int" and v["isb"]:
            return False
        if p[1] == "bool" and not v["isb"]:
            return False
        env[p[0]] = v
    r = _eval_block(d[4], env, 1)
    if not r["done"]:
        return False
    if r["isb"]:
        c[:] = ["bool", r["b"], c[2], c[3]]
    else:
        c[:] = ["num", r["i"], c[2], c[3], ""]
    return True

def _arg_val(a):
    if a[0] == "num" and a[4] == "":
        return _ovi(a[1])
    if a[0] == "bool":
        return _ovb(a[1])
    if a[0] == "un" and a[1] == "-" and a[2][0] == "num" and a[2][4] == "":
        return _ovi(_wrap64(-a[2][1]))
    return _ofail()

def _eval_block(stmts, env, depth):
    if depth > 48:
        return _ofail()
    for st in stmts:
        r = _eval_stmt(st, env, depth)
        if not r["ok"]:
            return r
        if r["done"]:
            return r
    return _ovi(0)

def _eval_stmt(st, env, depth):
    tag = st[0]
    if tag in ("let", "const"):
        v = _eval_expr(st[3], env, depth)
        if not v["ok"]:
            return v
        env[st[1]] = v
        return _ovi(0)
    if tag == "assign":
        if st[1][0] != "var":
            return _ofail()
        v = _eval_expr(st[2], env, depth)
        if not v["ok"]:
            return v
        if st[1][1] not in env:
            return _ofail()
        env[st[1][1]] = v
        return _ovi(0)
    if tag == "expr":
        return _eval_expr(st[1], env, depth)
    if tag == "return":
        if st[1] is None:
            return _ofail()
        v = _eval_expr(st[1], env, depth)
        if not v["ok"]:
            return v
        r = dict(v)
        r["done"] = True
        return r
    if tag == "if":
        for br in st[1]:
            cv = _eval_expr(br[0], env, depth)
            if not cv["ok"]:
                return cv
            if cv["isb"] and cv["b"]:
                return _eval_block(br[1], env, depth)
        if st[2] is not None:
            return _eval_block(st[2], env, depth)
        return _ovi(0)
    return _ofail()

def _eval_expr(e, env, depth):
    tag = e[0]
    if tag == "num":
        if e[4] != "":
            return _ofail()
        return _ovi(e[1])
    if tag == "bool":
        return _ovb(e[1])
    if tag == "un":
        v = _eval_expr(e[2], env, depth)
        if not v["ok"]:
            return v
        if e[1] == "-" and not v["isb"]:
            return _ovi(_wrap64(-v["i"]))
        if e[1] == "not" and v["isb"]:
            return _ovb(not v["b"])
        return _ofail()
    if tag == "bin":
        op = e[1]
        if op in ("and", "or"):
            a = _eval_expr(e[2], env, depth)
            b = _eval_expr(e[3], env, depth)
            if not a["ok"] or not b["ok"] or not a["isb"] or not b["isb"]:
                return _ofail()
            if op == "and":
                return _ovb(a["b"] and b["b"])
            return _ovb(a["b"] or b["b"])
        a = _eval_expr(e[2], env, depth)
        b = _eval_expr(e[3], env, depth)
        if not a["ok"] or not b["ok"]:
            return _ofail()
        if op in ("==", "!="):
            if a["isb"] != b["isb"]:
                return _ofail()
            if a["isb"]:
                eq = a["b"] == b["b"]
            else:
                eq = a["i"] == b["i"]
            if op == "==":
                return _ovb(eq)
            return _ovb(not eq)
        if a["isb"] or b["isb"]:
            return _ofail()
        if op == "+":
            return _ovi(_wrap64(a["i"] + b["i"]))
        if op == "-":
            return _ovi(_wrap64(a["i"] - b["i"]))
        if op == "*":
            return _ovi(_wrap64(a["i"] * b["i"]))
        if op == "/":
            if b["i"] == 0:
                return _ofail()
            q = abs(a["i"]) // abs(b["i"])
            if (a["i"] < 0) != (b["i"] < 0):
                q = -q
            return _ovi(_wrap64(q))
        if op == "%":
            if b["i"] == 0:
                return _ofail()
            q = abs(a["i"]) // abs(b["i"])
            if (a["i"] < 0) != (b["i"] < 0):
                q = -q
            return _ovi(a["i"] - q * b["i"])
        if op == "<":
            return _ovb(a["i"] < b["i"])
        if op == "<=":
            return _ovb(a["i"] <= b["i"])
        if op == ">":
            return _ovb(a["i"] > b["i"])
        if op == ">=":
            return _ovb(a["i"] >= b["i"])
        return _ofail()
    if tag == "var":
        if e[1] not in env:
            return _ofail()
        return env[e[1]]
    if tag == "call":
        if e[1][0] != "var":
            return _ofail()
        idx = _olidx(e[1][1])
        if idx < 0 or not OPT_STATE["fold"][idx]:
            return _ofail()
        d = OPT_STATE["nodes"][idx]
        if len(e[2]) != len(d[2]):
            return _ofail()
        env2 = {}
        for k in range(len(d[2])):
            av = _eval_expr(e[2][k], env, depth)
            if not av["ok"]:
                return av
            if d[2][k][1] == "int" and av["isb"]:
                return _ofail()
            if d[2][k][1] == "bool" and not av["isb"]:
                return _ofail()
            env2[d[2][k][0]] = av
        return _eval_block(d[4], env2, depth + 1)
    return _ofail()

def _strip(stmts):
    out = []
    stopped = False
    for st in stmts:
        if not stopped:
            out.append(st)
        if st[0] in ("return", "break", "continue"):
            stopped = True
    for st in out:
        _strip_children(st)
    return out

def _strip_children(st):
    tag = st[0]
    if tag == "if":
        for i in range(len(st[1])):
            st[1][i][1] = _strip(st[1][i][1])
        if st[2] is not None:
            st[2] = _strip(st[2])
        return
    if tag == "while":
        st[2] = _strip(st[2])
        return
    if tag == "for":
        st[3] = _strip(st[3])
        return
    if tag == "unsafe":
        st[1] = _strip(st[1])
        return

def _walk(stmts, inloop, phase):
    S = OPT_STATE
    S["blk"] += 1
    myblk = S["blk"]
    out = []
    for st in stmts:
        p = S["pos"]
        S["pos"] += 1
        keep = True
        if phase == 1 and p in S["decide"]:
            keep = not S["decide"][p]
        if phase == 0:
            _record(st, p, myblk, inloop)
        if keep:
            _children(st, inloop, phase)
            out.append(st)
        elif phase == 1:
            _children(st, inloop, 2)
    return out

def _children(st, inloop, phase):
    tag = st[0]
    if tag == "if":
        for i in range(len(st[1])):
            st[1][i][1] = _walk(st[1][i][1], inloop, phase)
        if st[2] is not None:
            st[2] = _walk(st[2], inloop, phase)
        return
    if tag == "while":
        st[2] = _walk(st[2], True, phase)
        return
    if tag == "for":
        st[3] = _walk(st[3], True, phase)
        return
    if tag == "unsafe":
        st[1] = _walk(st[1], inloop, phase)
        return

def _record(st, p, blk, inloop):
    S = OPT_STATE
    tag = st[0]
    if tag in ("match", "defer", "mac"):
        S["special"] = True
        return
    if tag in ("let", "const"):
        _reads_expr(st[3], p)
        if st[1] not in S["locals"]:
            S["locals"][st[1]] = p
        S["stores"].append(_OStore(st[1], p, blk, inloop, True, False, st))
        return
    if tag == "for":
        if st[1] not in S["locals"]:
            S["locals"][st[1]] = p
        _reads_expr(st[2], p)
        return
    if tag == "assign":
        if st[1][0] == "var" and st[1][1] in S["locals"] \
                and S["locals"][st[1][1]] < p:
            _reads_expr(st[2], p)
            S["stores"].append(_OStore(st[1][1], p, blk, inloop, False, False, st))
        else:
            _reads_target(st[1], p)
            _reads_expr(st[2], p)
        return
    if tag == "expr":
        _reads_expr(st[1], p)
        S["stores"].append(_OStore("", p, blk, inloop, False, True, st))
        return
    if tag == "return":
        if st[1] is not None:
            _reads_expr(st[1], p)
        return
    if tag == "if":
        for br in st[1]:
            _reads_expr(br[0], p)
        return
    if tag == "while":
        _reads_expr(st[1], p)
        return
    if tag == "for":
        _reads_expr(st[2], p)
        return

def _reads_target(t, p):
    S = OPT_STATE
    if t[0] == "var":
        S["reads"].setdefault(t[1], []).append(p)
        return
    if t[0] == "index":
        _reads_expr(t[1], p)
        _reads_expr(t[2], p)
        return
    if t[0] == "field":
        _reads_expr(t[1], p)
        return

def _reads_expr(e, p):
    S = OPT_STATE
    tag = e[0]
    if tag in ("fnexpr", "mac"):
        S["special"] = True
        return
    if tag in ("num", "bool", "str", "fnum", "nil"):
        return
    if tag == "var":
        S["reads"].setdefault(e[1], []).append(p)
        return
    if tag == "bin":
        _reads_expr(e[2], p)
        _reads_expr(e[3], p)
        return
    if tag == "index":
        _reads_expr(e[1], p)
        _reads_expr(e[2], p)
        return
    if tag == "un":
        _reads_expr(e[2], p)
        return
    if tag == "field":
        _reads_expr(e[1], p)
        return
    if tag == "call":
        if e[1][0] == "var":
            if _olidx(e[1][1]) < 0:
                S["reads"].setdefault(e[1][1], []).append(p)
        else:
            _reads_expr(e[1], p)
        for a in e[2]:
            _reads_expr(a, p)
        return
    if tag == "slit":
        for pr in e[2]:
            _reads_expr(pr[1], p)
        return
    if tag == "list":
        for it in e[1]:
            _reads_expr(it, p)
        return
    if tag == "dict":
        for pr in e[1]:
            _reads_expr(pr[0], p)
            _reads_expr(pr[1], p)
        return

def _decide_stores():
    S = OPT_STATE
    if S["special"]:
        return
    counts = {}
    lets = {}
    for s in S["stores"]:
        if s.isexpr:
            if _is_pure_expr(s.node[1]):
                S["decide"][s.pos] = True
            continue
        if not s.islet:
            counts[s.name] = counts.get(s.name, 0) + 1
    for s in S["stores"]:
        if s.islet:
            lets[s.name] = lets.get(s.name, 0) + 1
    for s in S["stores"]:
        if s.isexpr:
            continue
        if s.islet:
            if s.name not in S["reads"] and s.name not in counts \
                    and lets[s.name] == 1 and _is_pure_expr(s.node[3]):
                S["decide"][s.pos] = True
            continue
        if s.loop:
            continue
        if _read_between(s.name, s.pos, _next_store(s.name, s.pos, s.blk)):
            continue
        if not _is_pure_expr(s.node[2]):
            continue
        S["decide"][s.pos] = True

def _next_store(name, p, blk):
    S = OPT_STATE
    best = S["pos"]
    for s in S["stores"]:
        if not s.islet and not s.isexpr and s.name == name and s.blk == blk \
                and s.pos > p and s.pos < best:
            best = s.pos
    return best

def _read_between(name, p, q):
    S = OPT_STATE
    if name not in S["reads"]:
        return False
    for r in S["reads"][name]:
        if p < r <= q:
            return True
    return False

def _is_pure_expr(e):
    tag = e[0]
    if tag in ("num", "bool", "str", "fnum", "nil", "var"):
        return True
    if tag == "bin":
        return _is_pure_expr(e[2]) and _is_pure_expr(e[3])
    if tag == "un":
        return _is_pure_expr(e[2])
    if tag == "field":
        return False
    if tag == "slit":
        for p in e[2]:
            if not _is_pure_expr(p[1]):
                return False
        return True
    if tag == "list":
        for it in e[1]:
            if not _is_pure_expr(it):
                return False
        return True
    if tag == "dict":
        for p in e[1]:
            if not _is_pure_expr(p[0]) or not _is_pure_expr(p[1]):
                return False
        return True
    if tag == "call":
        if e[1][0] != "var":
            return False
        idx = _olidx(e[1][1])
        if idx < 0 or not OPT_STATE["pure"][idx]:
            return False
        for a in e[2]:
            if not _is_pure_expr(a):
                return False
        return True
    return False

def fail(msg, code=1):
    sys.stderr.write(msg.rstrip("\n") + "\n")
    sys.exit(code)

def usage():
    sys.stderr.write(
        "usage: mandela build <file.mnd> [-o out] [--emit c|asm|bin|lib]\n"
        "  -o out      output base name (default: file name without .mnd)\n"
        "  --emit c    write the generated C source (out.c)\n"
        "  --emit asm  write assembly produced by the C toolchain (out.s)\n"
        "  --emit bin  build a native executable (default)\n"
        "  --emit lib  build a shared library from exported functions\n")
    sys.exit(2)

def main():
    argv = sys.argv[1:]
    src = None
    out = None
    emit = "bin"
    link = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-o" and i + 1 < len(argv):
            out = argv[i + 1]
            i += 2
        elif a == "--emit" and i + 1 < len(argv):
            emit = argv[i + 1]
            i += 2
        elif a.startswith("--emit="):
            emit = a[len("--emit="):]
            i += 1
        elif a.startswith("-o") and len(a) > 2:
            out = a[2:]
            i += 1
        elif a == "-l" and i + 1 < len(argv):
            link.append("-l" + argv[i + 1])
            i += 2
        elif a == "-L" and i + 1 < len(argv):
            link.append("-L" + argv[i + 1])
            i += 2
        elif (a.startswith("-l") or a.startswith("-L")) and len(a) > 2:
            link.append(a)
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
    if emit not in ("c", "asm", "bin", "lib"):
        fail("error: unknown --emit value '%s' (expected c, asm, bin or lib)" % emit)
    base = out
    if base is None:
        base = src[:-4] if src.endswith(".mnd") else src
    try:
        with open(src, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        fail("error: cannot open file '%s'" % src)
    try:
        toks = mandela.tokenize(text)
        ast = mandela.Parser(toks).parse()
    except mandela.CompileError as e:
        fail("error: %s\n  --> %s:%d:%d" % (e.msg, src, e.line, e.col))
    cg = CodeGen()
    cg.lib_mode = (emit == "lib")
    try:
        prog = ModLoader(src).load_entry(src)
        opt_run(prog)
        csource = cg.generate(prog)
    except mandela.CompileError as e:
        fail("error: %s\n  --> %s:%d:%d" % (e.msg, e.file, e.line, e.col))
    except mandela.Panic as e:
        fail("error: %s" % e.msg)

    if emit == "c":
        path = base if base.endswith(".c") else base + ".c"
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(csource)
        return

    cc = os.environ.get("CC", "cc")
    if shutil.which(cc) is None:
        fail("error: cannot find a C compiler (`%s`); set $CC" % cc)
    fd, tmppath = tempfile.mkstemp(suffix=".c", prefix=".mandela")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(csource)
    try:
        if emit == "asm":
            path = base if base.endswith(".s") else base + ".s"
            cmd = [cc, "-O2", "-S", "-o", path, tmppath, "-lm"] + link
        elif emit == "lib":
            path = base
            cmd = [cc, "-O2", "-fPIC", "-shared", "-o", path, tmppath, "-lm"] + link
        else:
            path = base
            cmd = [cc, "-O2", "-o", path, tmppath, "-lm"] + link
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
            fail("error: C compiler failed while building '%s'" % path)
    finally:
        try:
            os.remove(tmppath)
        except OSError:
            pass

if __name__ == "__main__":
    main()
