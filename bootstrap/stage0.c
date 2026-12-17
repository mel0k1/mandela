/* stage0 — the C seed of the Mandela toolchain (v1.28).
 *
 * Up to v1.27 the first stage of `make bootstrap` ran the self-hosted
 * compiler (the src/ tree) under the Python bootstrap interpreter
 * (bootstrap/mandela.py); stage0 is that interpreter rewritten in C, so a
 * fresh checkout needs only a C compiler to produce the first native
 * mandela-bin:
 *
 *     cc -O2 -o build/stage0 bootstrap/stage0.c -lm
 *     ./build/stage0 src/main.mnd -- build src/main.mnd > build/mandela.c
 *     cc -O2 -o build/mandela-bin build/mandela.c -lm
 *
 * stage0 runs the same compiler source the Python reference interpreter
 * runs, so the emitted C is byte-identical and the stage 2 fixed-point
 * check in the Makefile still holds. Python stays in the tree as the
 * reference interpreter (tests, MANDALA_BOOTSTRAP=1); stage0 is the seed
 * that removes it from the build path.
 *
 * stage0 covers the core language and its runtime: UTF-32 strings indexed
 * by code point exactly like the reference's Python `str`, insertion-ordered
 * dicts matching Python dict iteration, i64 wrap-around arithmetic, Python
 * repr float formatting (codegen emits float literals through the str()
 * builtin, so this must be exact), closures with the same free-variable
 * capture analysis, structs/enums/match/modules. What it deliberately does
 * not carry is the concurrency and FFI layer (spawn/join, Mutex/Atomic,
 * extern) and the bytes family — those need the native toolchain or the
 * Python reference and get a clear stage0 error if reached.
 *
 * Memory is reference-counted like the reference interpreter's object
 * model (every slot owns exactly one reference); errors unwind through
 * setjmp: Panic/CompileError/Fatal go to the top-level handler, the `?`
 * operator unwinds to the nearest mandela call frame like ErrEx.
 */

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <float.h>
#include <limits.h>
#include <math.h>
#include <pthread.h>
#include <setjmp.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define I64_MIN ((int64_t)0x8000000000000000ULL)
#define I64_MAX ((int64_t)0x7fffffffffffffffLL)

/* ------------------------------------------------------------------ */
/* values                                                              */
/* ------------------------------------------------------------------ */

enum {
    T_NIL = 0, T_INT, T_FLOAT, T_BOOL, T_STR, T_LIST, T_DICT, T_STRUCT,
    T_PTR, T_ARENA, T_FN, T_EXTERN, T_EDEF, T_MODULE, T_RANGE, T_BYTES
};

typedef struct Val Val;
typedef struct Str Str;
typedef struct List List;
typedef struct Dict Dict;
typedef struct MStruct MStruct;
typedef struct MPtr MPtr;
typedef struct Arena Arena;
typedef struct Fn Fn;
typedef struct EDef EDef;
typedef struct Module Module;
typedef struct Range Range;
typedef struct Bytes Bytes;
typedef struct Env Env;
typedef struct SDef SDef;
typedef struct NNode NNode;

struct Val {
    int tag;
    union {
        int64_t i;
        double f;
        int b;
        void *p;
    } u;
};

static const Val VNIL = { T_NIL, { 0 } };

static Val v_int(int64_t i) { Val v = { T_INT, { i } }; return v; }
static Val v_float(double f) { Val v = { T_FLOAT, { 0 } }; v.u.f = f; return v; }
static Val v_bool(int b) { Val v = { T_BOOL, { 0 } }; v.u.b = b ? 1 : 0; return v; }
static Val v_ptr_val(void *p, int tag) { Val v = { tag, { 0 } }; v.u.p = p; return v; }

struct Str {          /* immutable code-point string */
    int64_t rc;
    int64_t len;
    uint32_t *data;
    uint64_t hash;    /* 0 = not computed */
};

struct List {
    int64_t rc;
    int64_t len, cap;
    Val *items;
};

typedef struct DEnt {
    Val k, v;
    uint64_t h;
} DEnt;

struct Dict {         /* insertion-ordered, like the reference's Python dict */
    int64_t rc;
    int64_t len;      /* physical entries, including tombstones (k.tag == -1) */
    int64_t nval;     /* live entries; what len() reports */
    int64_t cap;
    DEnt *ents;       /* order vector; tombstones keep positions until compaction */
    int32_t *idx;     /* open addressing -> entry index + 1; 0 = empty */
    int64_t icap;
    int dirty;
};

struct MStruct {
    int64_t rc;
    SDef *sd;
    Val *slots;
    int64_t nslots;
};

typedef struct SlotArr {          /* shared ptr storage, like the reference's
                                     MndPtr.slots list object */
    int64_t rc;
    int64_t n;
    Val *v;
} SlotArr;

struct MPtr {
    int64_t rc;
    SlotArr *slots;
    int64_t len, off;
    Arena *owner;                 /* borrowed; arenas are immortal in stage0 */
};

struct Arena {
    int64_t rc;
    int freed;
    int64_t total;
};

struct Fn {           /* (params, body, captured env) — the def node carries both */
    int64_t rc;
    NNode *def;
    Env *env;
};

struct EDef {         /* immortal: enum declaration */
    const char *name;
    const char **vnames;
    int *varities;
    int nvariants;
    SDef *sd;
};

struct Module {       /* immortal: one loaded unit */
    const char *name;
    char *path;
    Env *env;
    struct NameMap *members;
};

struct Range {
    int64_t rc;
    int64_t start, stop, step;
};

struct Bytes {
    int64_t rc;
    int64_t len;
    unsigned char *data;
};

/* ------------------------------------------------------------------ */
/* name maps (env vars, struct methods, module members)                 */
/* ------------------------------------------------------------------ */

typedef struct NEnt {
    const char *k;
    Val v;
    uint64_t h;
    struct NEnt *next;
} NEnt;

typedef struct NameMap {
    NEnt **tab;
    int cap, n;
} NameMap;

static uint64_t fnv_bytes(const char *s, size_t n) {
    uint64_t h = 1469598103934665603ULL;
    for (size_t i = 0; i < n; i++) {
        h ^= (unsigned char)s[i];
        h *= 1099511628211ULL;
    }
    return h ? h : 1;
}

static void nm_init(NameMap *m) { m->tab = NULL; m->cap = 0; m->n = 0; }

static Val *nm_get(NameMap *m, const char *k) {
    if (!m->cap) return NULL;
    uint64_t h = fnv_bytes(k, strlen(k));
    for (NEnt *e = m->tab[h & (uint64_t)(m->cap - 1)]; e; e = e->next)
        if (e->h == h && strcmp(e->k, k) == 0) return &e->v;
    return NULL;
}

static void nm_grow(NameMap *m) {
    int ncap = m->cap ? m->cap * 2 : 16;
    NEnt **nt = calloc((size_t)ncap, sizeof(NEnt *));
    if (!nt) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    for (int i = 0; i < m->cap; i++) {
        NEnt *e = m->tab[i];
        while (e) {
            NEnt *nx = e->next;
            int b = (int)(e->h & (uint64_t)(ncap - 1));
            e->next = nt[b];
            nt[b] = e;
            e = nx;
        }
    }
    free(m->tab);
    m->tab = nt;
    m->cap = ncap;
}

/* refcount core — prototype here, body after the type-specific freeers */
static void v_drop(Val v);
static void v_keep(Val v);

/* writes nv into the slot, dropping the value it replaces */
static void slot_set(Val *slot, Val nv) {
    /* transfer semantics: the caller's reference moves into the slot */
    v_drop(*slot);
    *slot = nv;
}

static void nm_put(NameMap *m, const char *k, Val v) {
    Val *old = nm_get(m, k);
    if (old) { slot_set(old, v); return; }
    if (m->n * 2 >= m->cap) nm_grow(m);
    uint64_t h = fnv_bytes(k, strlen(k));
    NEnt *e = malloc(sizeof(NEnt));
    if (!e) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    e->k = k;
    e->v = v;
    e->h = h;
    int b = (int)(h & (uint64_t)(m->cap - 1));
    e->next = m->tab[b];
    m->tab[b] = e;
    m->n++;
}

typedef struct NIter { NameMap *m; int bucket; NEnt *e; } NIter;

static NIter nm_iter(NameMap *m) { NIter it = { m, 0, m->cap ? m->tab[0] : NULL }; return it; }
static int nm_next(NIter *it, const char **k, Val *v) {
    while (!it->e) {
        it->bucket++;
        if (it->bucket >= it->m->cap) return 0;
        it->e = it->m->tab[it->bucket];
    }
    *k = it->e->k;
    *v = it->e->v;
    it->e = it->e->next;
    return 1;
}

/* frees the entry nodes themselves (values must already be handled) */
static void nm_free_entries(NameMap *m) {
    for (int i = 0; i < m->cap; i++) {
        NEnt *e = m->tab[i];
        while (e) {
            NEnt *nx = e->next;
            free(e);
            e = nx;
        }
    }
}

/* ------------------------------------------------------------------ */
/* environments                                                         */
/* ------------------------------------------------------------------ */

struct Env {
    NameMap vars;
    Env *parent;
    int rc;           /* closure envs are shared and counted; frame envs are
                         owned by the C stack and freed with env_free */
};

static Env *env_new(Env *parent) {
    Env *e = malloc(sizeof(Env));
    if (!e) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    nm_init(&e->vars);
    e->parent = parent;
    e->rc = 1;
    return e;
}

static void env_bind(Env *e, const char *name, Val v) {
    nm_put(&e->vars, name, v);   /* slot_set drops the previous binding */
}

/* drops an environment owned by a stack frame: frees every binding it
 * holds. Parents always outlive their children, so `parent` is untouched. */
static void env_free(Env *e) {
    NIter it = nm_iter(&e->vars);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) v_drop(v);
    nm_free_entries(&e->vars);
    free(e->vars.tab);
    free(e);
}

/* ------------------------------------------------------------------ */
/* interned names (identifiers, keywords, operators, field names)       */
/* ------------------------------------------------------------------ */

static struct IEnt { const char *s; struct IEnt *next; } **g_intern;
static int g_intern_cap;

static const char *intern_n(const char *s, size_t n) {
    if (!g_intern) {
        g_intern_cap = 65536;
        g_intern = calloc((size_t)g_intern_cap, sizeof(void *));
        if (!g_intern) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    }
    uint64_t h = fnv_bytes(s, n);
    int b = (int)(h & (uint64_t)(g_intern_cap - 1));
    for (struct IEnt *e = g_intern[b]; e; e = e->next)
        if (strlen(e->s) == n && memcmp(e->s, s, n) == 0) return e->s;
    struct IEnt *e = malloc(sizeof(struct IEnt));
    char *cp = malloc(n + 1);
    if (!e || !cp) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    memcpy(cp, s, n);
    cp[n] = 0;
    e->s = cp;
    e->next = g_intern[b];
    g_intern[b] = e;
    return cp;
}

static const char *intern(const char *s) { return intern_n(s, strlen(s)); }

/* ------------------------------------------------------------------ */
/* strings                                                              */
/* ------------------------------------------------------------------ */

static void *xmalloc(size_t n) {
    void *p = malloc(n ? n : 1);
    if (!p) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    return p;
}

static void *xrealloc(void *p, size_t n) {
    void *q = realloc(p, n ? n : 1);
    if (!q) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    return q;
}

static Str *str_new(int64_t len) {
    Str *s = xmalloc(sizeof(Str));
    s->rc = 1;
    s->len = len;
    s->data = len ? xmalloc((size_t)len * sizeof(uint32_t)) : NULL;
    s->hash = 0;
    return s;
}

static Str *str_from_utf8(const char *u8, int64_t nbytes) {
    int64_t n = 0;
    for (int64_t i = 0; i < nbytes; ) {
        unsigned char c = (unsigned char)u8[i];
        int64_t step = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3
                     : (c >> 3) == 30 ? 4 : -1;
        if (step < 0 || i + step > nbytes) return NULL;
        if (step >= 2) {
            for (int64_t j = 1; j < step; j++)
                if (((unsigned char)u8[i + j] & 0xC0) != 0x80) return NULL;
        }
        n++;
        i += step;
    }
    Str *s = str_new(n);
    int64_t w = 0;
    for (int64_t i = 0; i < nbytes; ) {
        unsigned char c = (unsigned char)u8[i];
        uint32_t cp;
        int64_t step;
        if (c < 0x80) { cp = c; step = 1; }
        else if ((c >> 5) == 6) { cp = c & 0x1F; step = 2; }
        else if ((c >> 4) == 14) { cp = c & 0x0F; step = 3; }
        else { cp = c & 0x07; step = 4; }
        for (int64_t j = 1; j < step; j++)
            cp = (cp << 6) | ((unsigned char)u8[i + j] & 0x3F);
        s->data[w++] = cp;
        i += step;
    }
    return s;
}

static int64_t utf8_encode(uint32_t cp, char *out) {
    if (cp < 0x80) { out[0] = (char)cp; return 1; }
    if (cp < 0x800) {
        out[0] = (char)(0xC0 | (cp >> 6));
        out[1] = (char)(0x80 | (cp & 0x3F));
        return 2;
    }
    if (cp < 0x10000) {
        out[0] = (char)(0xE0 | (cp >> 12));
        out[1] = (char)(0x80 | ((cp >> 6) & 0x3F));
        out[2] = (char)(0x80 | (cp & 0x3F));
        return 3;
    }
    out[0] = (char)(0xF0 | (cp >> 18));
    out[1] = (char)(0x80 | ((cp >> 12) & 0x3F));
    out[2] = (char)(0x80 | ((cp >> 6) & 0x3F));
    out[3] = (char)(0x80 | (cp & 0x3F));
    return 4;
}

/* encodes to freshly malloc'd NUL-terminated UTF-8; caller frees */
static char *str_to_utf8(const Str *s, int64_t *out_n) {
    char *b = xmalloc((size_t)s->len * 4 + 1);
    int64_t w = 0;
    for (int64_t i = 0; i < s->len; i++)
        w += utf8_encode(s->data[i], b + w);
    b[w] = 0;
    if (out_n) *out_n = w;
    return b;
}

static Str *str_from_c(const char *c) {
    return str_from_utf8(c, (int64_t)strlen(c));
}

static Str *str_slice(const Str *s, int64_t start, int64_t len) {
    if (start < 0) { start = 0; len = 0; }
    if (start > s->len) { start = s->len; len = 0; }
    if (len < 0 || start + len > s->len) len = s->len - start;
    if (len < 0) len = 0;
    Str *r = str_new(len);
    if (len) memcpy(r->data, s->data + start, (size_t)len * sizeof(uint32_t));
    return r;
}

static Str *str_concat(const Str *a, const Str *b) {
    Str *r = str_new(a->len + b->len);
    if (a->len) memcpy(r->data, a->data, (size_t)a->len * sizeof(uint32_t));
    if (b->len) memcpy(r->data + a->len, b->data, (size_t)b->len * sizeof(uint32_t));
    return r;
}

static int str_eq(const Str *a, const Str *b) {
    if (a == b) return 1;
    if (a->len != b->len) return 0;
    return a->len == 0 || memcmp(a->data, b->data, (size_t)a->len * sizeof(uint32_t)) == 0;
}

/* code-point order, identical to Python str comparison */
static int str_cmp(const Str *a, const Str *b) {
    int64_t n = a->len < b->len ? a->len : b->len;
    for (int64_t i = 0; i < n; i++) {
        if (a->data[i] != b->data[i]) return a->data[i] < b->data[i] ? -1 : 1;
    }
    if (a->len == b->len) return 0;
    return a->len < b->len ? -1 : 1;
}

static uint64_t str_hash(Str *s) {
    if (s->hash) return s->hash;
    uint64_t h = 1469598103934665603ULL;
    for (int64_t i = 0; i < s->len; i++) {
        h ^= s->data[i];
        h *= 1099511628211ULL;
    }
    s->hash = h ? h : 1;
    return s->hash;
}

/* index of the first occurrence of `sep` at or after `from`, or -1 */
static int64_t str_find_from(const Str *s, const Str *sep, int64_t from) {
    if (from < 0) from = 0;
    if (sep->len == 0) return from <= s->len ? from : -1;
    if (sep->len > s->len) return -1;
    for (int64_t i = from; i + sep->len <= s->len; i++) {
        if (memcmp(s->data + i, sep->data, (size_t)sep->len * sizeof(uint32_t)) == 0)
            return i;
    }
    return -1;
}

/* ------------------------------------------------------------------ */
/* errors: Panic / CompileError / Fatal unwind to the top-level handler */
/* ------------------------------------------------------------------ */

enum { EK_NONE = 0, EK_PANIC, EK_COMPILE, EK_FATAL, EK_BREAK, EK_CONTINUE };

static struct {
    int kind;
    int code;          /* Fatal exit code */
    char *msg;         /* Panic / Fatal message */
    char *cmsg;        /* CompileError message */
    char *cfile;       /* CompileError file */
    int64_t cline, ccol;
} g_err;

static jmp_buf g_top;  /* Panic / CompileError / Fatal land here */

static const char *g_cur_file = "<unknown>";

static char *xvfmt(const char *fmt, va_list ap) {
    va_list ap2;
    va_copy(ap2, ap);
    int n = vsnprintf(NULL, 0, fmt, ap);
    char *buf = xmalloc((size_t)n + 1);
    vsnprintf(buf, (size_t)n + 1, fmt, ap2);
    va_end(ap2);
    return buf;
}

static void raise_kind(int kind, char *msg) {
    g_err.kind = kind;
    g_err.msg = msg;
    fflush(stdout);
    longjmp(g_top, 1);
}

static void panic(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    char *m = xvfmt(fmt, ap);
    va_end(ap);
    raise_kind(EK_PANIC, m);
}

static void fatal_code(int code, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    char *m = xvfmt(fmt, ap);
    va_end(ap);
    g_err.code = code;
    raise_kind(EK_FATAL, m);
}

static void compile_error_at(const char *file, int64_t line, int64_t col,
                             const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    char *m = xvfmt(fmt, ap);
    va_end(ap);
    g_err.cmsg = m;
    g_err.cfile = strdup(file ? file : "<unknown>");
    g_err.cline = line;
    g_err.ccol = col;
    raise_kind(EK_COMPILE, NULL);
}

/* ErrEx: the `?` operator unwinds to the nearest mandela call frame */
typedef struct Frame {
    jmp_buf jb;
    struct Frame *down;
} Frame;
static Frame *g_frames = NULL;
static Val g_err_val;   /* the Err payload; owns one reference while unwinding */

/* ------------------------------------------------------------------ */
/* refcount core                                                        */
/* ------------------------------------------------------------------ */

static void env_free(Env *e);
static void dict_free(Dict *d);

static void fn_free(Fn *fn) {
    /* the captured env is shared: release one reference */
    if (--fn->env->rc == 0) env_free(fn->env);
    free(fn);
}

static void list_free(List *l) {
    for (int64_t i = 0; i < l->len; i++) v_drop(l->items[i]);
    free(l->items);
    free(l);
}

static void dict_free(Dict *d) {
    for (int64_t i = 0; i < d->len; i++) {
        if (d->ents[i].k.tag != -1) {
            v_drop(d->ents[i].k);
            v_drop(d->ents[i].v);
        }
    }
    free(d->ents);
    free(d->idx);
    free(d);
}

static void v_drop(Val v) {
    switch (v.tag) {
    case T_STR:
        if (--((Str *)v.u.p)->rc == 0) { free(((Str *)v.u.p)->data); free(v.u.p); }
        break;
    case T_LIST:
        if (--((List *)v.u.p)->rc == 0) list_free((List *)v.u.p);
        break;
    case T_DICT:
        if (--((Dict *)v.u.p)->rc == 0) dict_free((Dict *)v.u.p);
        break;
    case T_STRUCT:
        if (--((MStruct *)v.u.p)->rc == 0) {
            MStruct *st = (MStruct *)v.u.p;
            for (int64_t i = 0; i < st->nslots; i++) v_drop(st->slots[i]);
            free(st->slots);
            free(st);
        }
        break;
    case T_PTR:
        if (--((MPtr *)v.u.p)->rc == 0) free(v.u.p);
        break;
    case T_ARENA:
        /* arenas are immortal: ptr owners must stay valid */
        break;
    case T_FN:
        if (--((Fn *)v.u.p)->rc == 0) fn_free((Fn *)v.u.p);
        break;
    case T_BYTES:
        if (--((Bytes *)v.u.p)->rc == 0) { free(((Bytes *)v.u.p)->data); free(v.u.p); }
        break;
    case T_RANGE:
        if (--((Range *)v.u.p)->rc == 0) free(v.u.p);
        break;
    default:
        /* T_NIL, T_INT, T_FLOAT, T_BOOL: inline values, nothing to free.
         * T_EXTERN, T_EDEF, T_MODULE: immortal declarations. */
        break;
    }
}

static void v_keep(Val v) {
    switch (v.tag) {
    case T_STR: ((Str *)v.u.p)->rc++; break;
    case T_LIST: ((List *)v.u.p)->rc++; break;
    case T_DICT: ((Dict *)v.u.p)->rc++; break;
    case T_STRUCT: ((MStruct *)v.u.p)->rc++; break;
    case T_PTR: ((MPtr *)v.u.p)->rc++; break;
    case T_ARENA: break;
    case T_FN: ((Fn *)v.u.p)->rc++; break;
    case T_BYTES: ((Bytes *)v.u.p)->rc++; break;
    case T_RANGE: ((Range *)v.u.p)->rc++; break;
    default: break;
    }
}

static Val v_keep_r(Val v) { v_keep(v); return v; }

/* ------------------------------------------------------------------ */
/* list / dict / container constructors                                 */
/* ------------------------------------------------------------------ */

static List *list_new(int64_t cap) {
    List *l = xmalloc(sizeof(List));
    l->rc = 1;
    l->len = 0;
    l->cap = cap > 4 ? cap : 4;
    l->items = xmalloc((size_t)l->cap * sizeof(Val));
    return l;
}

static void list_push(List *l, Val v) {
    if (l->len == l->cap) {
        l->cap = l->cap * 2;
        l->items = xrealloc(l->items, (size_t)l->cap * sizeof(Val));
    }
    l->items[l->len++] = v;   /* takes ownership of the caller's reference */
}

/* appends a kept copy; borrows the argument */
static void list_push_keep(List *l, Val v) { list_push(l, v_keep_r(v)); }

static Dict *dict_new(int64_t cap) {
    Dict *d = xmalloc(sizeof(Dict));
    d->rc = 1;
    d->len = 0;
    d->nval = 0;
    d->cap = cap > 8 ? cap : 8;
    d->ents = xmalloc((size_t)d->cap * sizeof(DEnt));
    d->icap = 0;
    d->idx = NULL;
    d->dirty = 1;
    return d;
}

/* open addressing over entry indices; tombstoned entries (k.tag == -1)
 * keep their slot in the vector but never enter the index */
static int64_t dict_probe(Dict *d, uint64_t h, Val *k) {
    if (!d->icap) return -1;
    int64_t mask = d->icap - 1;
    int64_t b = (int64_t)(h & (uint64_t)mask);
    for (;;) {
        int32_t e = d->idx[b];
        if (e == 0) return -1;
        DEnt *ent = &d->ents[e - 1];
        if (ent->h == h) {
            int eq = 0;
            if (ent->k.tag == T_STR && k->tag == T_STR)
                eq = str_eq((Str *)ent->k.u.p, (Str *)k->u.p);
            else if (ent->k.tag == k->tag)
                eq = ent->k.tag == T_INT ? ent->k.u.i == k->u.i
                   : ent->k.tag == T_BOOL ? ent->k.u.b == k->u.b
                   : ent->k.u.p == k->u.p;
            if (eq) return e - 1;
        }
        b = (b + 1) & mask;
    }
}

static void dict_reindex(Dict *d) {
    int64_t nicap = 16;
    while ((double)d->nval >= (double)nicap * 0.7) nicap *= 2;
    if (nicap <= d->icap && !d->dirty && d->icap) return;
    free(d->idx);
    d->idx = calloc((size_t)nicap, sizeof(int32_t));
    if (!d->idx) { fprintf(stderr, "stage0: out of memory\n"); abort(); }
    d->icap = nicap;
    for (int64_t i = 0; i < d->len; i++) {
        if (d->ents[i].k.tag == -1) continue;
        int64_t b = (int64_t)(d->ents[i].h & (uint64_t)(nicap - 1));
        while (d->idx[b]) b = (b + 1) & (nicap - 1);
        d->idx[b] = (int32_t)(i + 1);
    }
    d->dirty = 0;
}

static uint64_t val_hash(Val v) {
    if (v.tag == T_STR) return str_hash((Str *)v.u.p);
    if (v.tag == T_INT) {
        uint64_t h = (uint64_t)v.u.i;
        h ^= h >> 33; h *= 0xff51afd7ed558ccdULL;
        h ^= h >> 33;
        return h ? h : 1;
    }
    uint64_t h = (uint64_t)(uintptr_t)v.u.p * 0x9e3779b97f4a7c15ULL;
    h ^= (uint64_t)v.tag << 48;
    return h ? h : 1;
}

/* looks a key up; returns entry index into ents or -1 (borrows the key) */
static int64_t dict_find(Dict *d, Val k) {
    if (d->dirty || !d->icap) dict_reindex(d);
    return dict_probe(d, val_hash(k), &k);
}

/* inserts or updates; takes ownership of kref/vref (drops on replace) */
static void dict_put(Dict *d, Val kref, Val vref) {
    if (d->dirty || !d->icap) dict_reindex(d);
    uint64_t h = val_hash(kref);
    int64_t i = dict_probe(d, h, &kref);
    if (i >= 0) {
        v_drop(kref);
        slot_set(&d->ents[i].v, vref);
        return;
    }
    if (d->len == d->cap) {
        /* compact tombstones, then grow; live order is preserved */
        int64_t w = 0;
        for (int64_t r = 0; r < d->len; r++) {
            if (d->ents[r].k.tag == -1) continue;
            d->ents[w++] = d->ents[r];
        }
        d->len = w;
        d->cap = d->cap * 2;
        d->ents = xrealloc(d->ents, (size_t)d->cap * sizeof(DEnt));
        d->dirty = 1;
        dict_reindex(d);
    }
    d->ents[d->len].k = kref;
    d->ents[d->len].v = vref;
    d->ents[d->len].h = h;
    d->len++;
    d->nval++;
    if (d->len * 10 >= d->icap * 7) {
        d->dirty = 1;
        dict_reindex(d);
    } else {
        int64_t b = (int64_t)(h & (uint64_t)(d->icap - 1));
        while (d->idx[b]) b = (b + 1) & (d->icap - 1);
        d->idx[b] = (int32_t)d->len;
    }
}

/* removes the entry; returns 1 if it existed (drops key+value) */
static int dict_remove(Dict *d, Val k) {
    int64_t i = dict_find(d, k);
    if (i < 0) return 0;
    v_drop(d->ents[i].k);
    v_drop(d->ents[i].v);
    d->ents[i].k.tag = -1;
    d->nval--;
    d->dirty = 1;
    /* tombstones stay in place until the next compaction so probe
     * chains and insertion order of the survivors both survive */
    return 1;
}

/* iteration order = insertion order: walks the ents vector, live only */
static int64_t dict_live_len(Dict *d) { return d->nval; }

/* ------------------------------------------------------------------ */
/* struct / enum definitions                                            */
/* ------------------------------------------------------------------ */

typedef struct SField {
    const char *name;
    const char *type;
} SField;

struct SDef {
    int is_enum;
    const char *name;
    SField *fields;
    int64_t nfields;
    NameMap methods;        /* name -> fn value (params, body, module env) */
    /* enums only: */
    const char **vnames;
    int *varities;
    int64_t nvariants;
};

static int64_t sdef_field_index(SDef *sd, const char *name) {
    for (int64_t i = 0; i < sd->nfields; i++)
        if (strcmp(sd->fields[i].name, name) == 0) return i;
    return -1;
}

/* ------------------------------------------------------------------ */
/* runtime helpers shared with the reference semantics                  */
/* ------------------------------------------------------------------ */

static int64_t wrap64(uint64_t x) {
    return (int64_t)x;
}

static const char *type_name(Val v) {
    switch (v.tag) {
    case T_NIL: return "nil";
    case T_BOOL: return "bool";
    case T_INT: return "int";
    case T_FLOAT: return "f64";
    case T_STR: return "str";
    case T_LIST: return "list";
    case T_DICT: return "dict";
    case T_STRUCT: return ((MStruct *)v.u.p)->sd->name;
    case T_PTR: return "ptr";
    case T_ARENA: return "arena";
    case T_FN: return "function";
    case T_EXTERN: return "extern";
    case T_EDEF: return ((EDef *)v.u.p)->name;
    case T_MODULE: return ((Module *)v.u.p)->name;
    case T_RANGE: return "range";
    case T_BYTES: return "bytes";
    }
    return "?";
}

static int truthy(Val v) {
    if (v.tag != T_BOOL)
        panic("expected `bool`, found `%s`", type_name(v));
    return v.u.b;
}

static void require_list(Val v) {
    if (v.tag != T_LIST)
        panic("expected a `list`, found `%s`", type_name(v));
}

static int64_t require_index(Val v) {
    if (v.tag != T_INT)
        panic("index must be `int`, found `%s`", type_name(v));
    return v.u.i;
}

static void panic_index(int64_t n, int64_t i) {
    panic("index out of bounds: the len is %lld but the index is %lld",
          (long long)n, (long long)i);
}

/* deep structural equality, mirroring the reference's ml_eq */
static int ml_eq(Val a, Val b);

static int ml_eq(Val a, Val b) {
    if (a.tag == T_BOOL || b.tag == T_BOOL)
        return a.tag == T_BOOL && b.tag == T_BOOL && a.u.b == b.u.b;
    if (a.tag == T_NIL || b.tag == T_NIL)
        return a.tag == T_NIL && b.tag == T_NIL;
    if (a.tag == T_STR || b.tag == T_STR)
        return a.tag == T_STR && b.tag == T_STR &&
               str_eq((Str *)a.u.p, (Str *)b.u.p);
    if (a.tag == T_LIST || b.tag == T_LIST) {
        if (a.tag != T_LIST || b.tag != T_LIST) return 0;
        List *la = (List *)a.u.p, *lb = (List *)b.u.p;
        if (la->len != lb->len) return 0;
        for (int64_t i = 0; i < la->len; i++)
            if (!ml_eq(la->items[i], lb->items[i])) return 0;
        return 1;
    }
    if (a.tag == T_STRUCT || b.tag == T_STRUCT) {
        if (a.tag != T_STRUCT || b.tag != T_STRUCT) return 0;
        MStruct *sa = (MStruct *)a.u.p, *sb = (MStruct *)b.u.p;
        if (strcmp(sa->sd->name, sb->sd->name) != 0) return 0;
        for (int64_t i = 0; i < sa->nslots; i++)
            if (!ml_eq(sa->slots[i], sb->slots[i])) return 0;
        return 1;
    }
    if (a.tag == T_DICT || b.tag == T_DICT) {
        if (a.tag != T_DICT || b.tag != T_DICT) return 0;
        Dict *da = (Dict *)a.u.p, *db = (Dict *)b.u.p;
        if (dict_live_len(da) != dict_live_len(db)) return 0;
        for (int64_t i = 0; i < da->len; i++) {
            if (da->ents[i].k.tag == -1) continue;
            int64_t j = dict_find(db, da->ents[i].k);
            if (j < 0) return 0;
            if (!ml_eq(da->ents[i].v, db->ents[j].v)) return 0;
        }
        return 1;
    }
    if (a.tag == T_PTR || b.tag == T_PTR) {
        if (a.tag != T_PTR || b.tag != T_PTR) return 0;
        MPtr *pa = (MPtr *)a.u.p, *pb = (MPtr *)b.u.p;
        return pa->slots == pb->slots && pa->off == pb->off;
    }
    if (a.tag == T_FLOAT || b.tag == T_FLOAT)
        return a.tag == T_FLOAT && b.tag == T_FLOAT && a.u.f == b.u.f;
    if (a.tag == T_INT && b.tag == T_INT) return a.u.i == b.u.i;
    if (a.tag != b.tag) return 0;
    /* function values and modules compare by identity, like the reference */
    return a.u.p == b.u.p;
}

/* ------------------------------------------------------------------ */
/* value formatting — byte-exact with the reference (Python str/repr)   */
/* ------------------------------------------------------------------ */

static void fmt_into(char **buf, size_t *n, size_t *cap, const char *s, size_t sn) {
    if (*n + sn + 1 > *cap) {
        while (*n + sn + 1 > *cap) *cap = *cap ? *cap * 2 : 64;
        *buf = xrealloc(*buf, *cap);
    }
    memcpy(*buf + *n, s, sn);
    *n += sn;
    (*buf)[*n] = 0;
}

/* Formats a double exactly like Python's repr(): the shortest decimal
 * string that round-trips, fixed notation for |x| in [1e-4, 1e16),
 * scientific otherwise, always with a fraction or exponent so the value
 * reads as a float. Mirrors mnd_buf_f64 in the emitted C runtime. */
static void repr_f64(char *out, double v) {
    if (v != v) { strcpy(out, "nan"); return; }
    if (isinf(v)) { strcpy(out, v < 0 ? "-inf" : "inf"); return; }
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
    out[k] = 0;
}

static void format_value_buf(char **buf, size_t *n, size_t *cap, Val v, int nested);

static void format_value_buf(char **buf, size_t *n, size_t *cap, Val v, int nested) {
    char tmp[400];
    switch (v.tag) {
    case T_NIL:
        fmt_into(buf, n, cap, "nil", 3);
        return;
    case T_BOOL:
        fmt_into(buf, n, cap, v.u.b ? "true" : "false", v.u.b ? 4 : 5);
        return;
    case T_INT:
        snprintf(tmp, sizeof(tmp), "%lld", (long long)v.u.i);
        fmt_into(buf, n, cap, tmp, strlen(tmp));
        return;
    case T_FLOAT:
        repr_f64(tmp, v.u.f);
        fmt_into(buf, n, cap, tmp, strlen(tmp));
        return;
    case T_STR: {
        Str *s = (Str *)v.u.p;
        if (!nested) {
            for (int64_t i = 0; i < s->len; i++) {
                int64_t w = utf8_encode(s->data[i], tmp);
                fmt_into(buf, n, cap, tmp, (size_t)w);
            }
            return;
        }
        fmt_into(buf, n, cap, "\"", 1);
        for (int64_t i = 0; i < s->len; i++) {
            uint32_t c = s->data[i];
            if (c == '\\') fmt_into(buf, n, cap, "\\\\", 2);
            else if (c == '"') fmt_into(buf, n, cap, "\\\"", 2);
            else if (c == '\n') fmt_into(buf, n, cap, "\\n", 2);
            else if (c == '\t') fmt_into(buf, n, cap, "\\t", 2);
            else {
                int64_t w = utf8_encode(c, tmp);
                fmt_into(buf, n, cap, tmp, (size_t)w);
            }
        }
        fmt_into(buf, n, cap, "\"", 1);
        return;
    }
    case T_LIST: {
        List *l = (List *)v.u.p;
        fmt_into(buf, n, cap, "[", 1);
        for (int64_t i = 0; i < l->len; i++) {
            if (i) fmt_into(buf, n, cap, ", ", 2);
            format_value_buf(buf, n, cap, l->items[i], 1);
        }
        fmt_into(buf, n, cap, "]", 1);
        return;
    }
    case T_BYTES: {
        Bytes *b = (Bytes *)v.u.p;
        fmt_into(buf, n, cap, "bytes[", 6);
        for (int64_t i = 0; i < b->len; i++) {
            if (i) fmt_into(buf, n, cap, ", ", 2);
            snprintf(tmp, sizeof(tmp), "%d", b->data[i]);
            fmt_into(buf, n, cap, tmp, strlen(tmp));
        }
        fmt_into(buf, n, cap, "]", 1);
        return;
    }
    case T_FN:
        fmt_into(buf, n, cap, "<fn>", 4);
        return;
    case T_EXTERN:
        fmt_into(buf, n, cap, "<extern>", 8);
        return;
    case T_STRUCT: {
        MStruct *st = (MStruct *)v.u.p;
        if (st->sd->is_enum) {
            int64_t tag = st->slots[0].u.i;
            const char *vn = st->sd->vnames[tag];
            int ar = st->sd->varities[tag];
            snprintf(tmp, sizeof(tmp), "%s.%s", st->sd->name, vn);
            fmt_into(buf, n, cap, tmp, strlen(tmp));
            if (ar > 0) {
                fmt_into(buf, n, cap, "(", 1);
                for (int i = 0; i < ar; i++) {
                    if (i) fmt_into(buf, n, cap, ", ", 2);
                    format_value_buf(buf, n, cap, st->slots[1 + i], 1);
                }
                fmt_into(buf, n, cap, ")", 1);
            }
            return;
        }
        snprintf(tmp, sizeof(tmp), "%s { ", st->sd->name);
        fmt_into(buf, n, cap, tmp, strlen(tmp));
        for (int64_t i = 0; i < st->nslots; i++) {
            if (i) fmt_into(buf, n, cap, ", ", 2);
            snprintf(tmp, sizeof(tmp), "%s: ", st->sd->fields[i].name);
            fmt_into(buf, n, cap, tmp, strlen(tmp));
            format_value_buf(buf, n, cap, st->slots[i], 1);
        }
        fmt_into(buf, n, cap, " }", 2);
        return;
    }
    case T_DICT: {
        Dict *d = (Dict *)v.u.p;
        fmt_into(buf, n, cap, "{", 1);
        int first = 1;
        for (int64_t i = 0; i < d->len; i++) {
            if (d->ents[i].k.tag == -1) continue;
            if (!first) fmt_into(buf, n, cap, ", ", 2);
            first = 0;
            format_value_buf(buf, n, cap, d->ents[i].k, 1);
            fmt_into(buf, n, cap, ": ", 2);
            format_value_buf(buf, n, cap, d->ents[i].v, 1);
        }
        fmt_into(buf, n, cap, "}", 1);
        return;
    }
    case T_PTR:
        fmt_into(buf, n, cap, "<ptr>", 5);
        return;
    case T_ARENA:
        fmt_into(buf, n, cap, "<arena>", 7);
        return;
    case T_MODULE:
        snprintf(tmp, sizeof(tmp), "<module %s>", ((Module *)v.u.p)->name);
        fmt_into(buf, n, cap, tmp, strlen(tmp));
        return;
    case T_RANGE:
        fmt_into(buf, n, cap, "<range>", 7);
        return;
    case T_EDEF:
        snprintf(tmp, sizeof(tmp), "<enum %s>", ((EDef *)v.u.p)->name);
        fmt_into(buf, n, cap, tmp, strlen(tmp));
        return;
    }
    fmt_into(buf, n, cap, "?", 1);
}

static Str *format_value(Val v, int nested) {
    size_t n = 0, cap = 0;
    char *b = NULL;
    format_value_buf(&b, &n, &cap, v, nested);
    Str *s = str_from_utf8(b, (int64_t)n);
    free(b);
    return s;
}

/* strict decimal grammar: [+-]?(digits[.digits]?|.digits)([eE][+-]digits)? */
static double parse_f64_str(const Str *s) {
    char *u8 = str_to_utf8(s, NULL);
    const char *p = u8;
    if (*p == 0)
        panic("cannot parse float from empty string");
    const char *q = p;
    if (*q == '+' || *q == '-') q++;
    int dig = 0;
    while (*q >= '0' && *q <= '9') { q++; dig++; }
    if (*q == '.') {
        q++;
        while (*q >= '0' && *q <= '9') { q++; dig++; }
    }
    if (dig == 0)
        panic("invalid float literal");
    if (*q == 'e' || *q == 'E') {
        q++;
        if (*q == '+' || *q == '-') q++;
        int edig = 0;
        while (*q >= '0' && *q <= '9') { q++; edig++; }
        if (edig == 0)
            panic("invalid float literal");
    }
    if (*q != 0)
        panic("invalid float literal");
    double r = strtod(p, NULL);
    free(u8);
    return r;
}

/* ------------------------------------------------------------------ */
/* AST — the same tagged-list shapes the reference parser produces      */
/* ------------------------------------------------------------------ */

enum {
    NT_PROGRAM = 0, NT_DEF, NT_EXTERN, NT_STRUCT, NT_ENUM, NT_EVAR,
    NT_IMPORT, NT_FROM, NT_LET, NT_RETURN, NT_BREAK, NT_CONTINUE,
    NT_ASSIGN, NT_EXPR, NT_IF, NT_BRANCH, NT_WHILE, NT_FOR, NT_UNSAFE,
    NT_MATCH, NT_CASE, NT_PAT, NT_NUM, NT_FNUM, NT_STR, NT_BOOL, NT_NIL,
    NT_VAR, NT_LIST, NT_DICT, NT_PAIR, NT_SLIT, NT_FIELD, NT_CALL,
    NT_INDEX, NT_QUESTION, NT_BIN, NT_UN, NT_FNEXPR
};

struct NNode {
    int tag;
    int64_t line, col;
    const char *s1, *s2, *s3;   /* interned names / operators / types */
    int64_t i1;
    double f1;
    int b1;                     /* bool value / mut flag / has-alias */
    NNode *x, *y;
    NNode **xs; int64_t nx;
    NNode **ys; int64_t nys;    /* NT_IF: the else block */
    NNode **ps; int64_t nps;
    char **tps; int64_t ntps;
};

static NNode *nn_new(int tag, int64_t line, int64_t col) {
    NNode *n = xmalloc(sizeof(NNode));
    memset(n, 0, sizeof(NNode));
    n->tag = tag;
    n->line = line;
    n->col = col;
    return n;
}

static void nn_push(NNode ***arr, int64_t *n, NNode *child) {
    *arr = xrealloc(*arr, (size_t)(*n + 1) * sizeof(NNode *));
    (*arr)[(*n)++] = child;
}

/* ------------------------------------------------------------------ */
/* tokenizer                                                            */
/* ------------------------------------------------------------------ */

enum {
    TK_NL = 0, TK_INDENT, TK_DEDENT, TK_EOF, TK_INT, TK_FNUM, TK_STR,
    TK_ID, TK_KW, TK_OP
};

typedef struct Tok {
    int kind;
    int64_t i;
    double f;
    const char *s;   /* interned text for ID / KW / OP */
    Str *sv;         /* owned string value for TK_STR (immortal) */
    int64_t line, col;
} Tok;

static int is_keyword(const char *s) {
    static const char *kws[] = {
        "def", "return", "if", "elif", "else", "while", "for", "in", "let",
        "mut", "true", "false", "nil", "and", "or", "not", "break", "continue",
        "struct", "unsafe", "import", "from", "as", "match", "case", "enum",
    };
    for (size_t i = 0; i < sizeof(kws) / sizeof(kws[0]); i++)
        if (strcmp(kws[i], s) == 0) return 1;
    return 0;
}

static int cp_is_alpha(uint32_t c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c >= 128;
}

static int cp_is_alnum(uint32_t c) {
    return cp_is_alpha(c) || (c >= '0' && c <= '9');
}

static int tok_is_op2(const uint32_t *s, int64_t n, int64_t j) {
    if (j + 1 >= n) return 0;
    uint32_t a = s[j], b = s[j + 1];
    if (a == '-' && b == '>') return 1;
    if (a == '=' && b == '=') return 2;
    if (a == '!' && b == '=') return 3;
    if (a == '<' && b == '=') return 4;
    if (a == '>' && b == '=') return 5;
    return 0;
}

static int tok_is_op1(uint32_t c) {
    return strchr("+-*/%=<>()[],:.{}?", (char)c) != NULL;
}

/* strips leading whitespace; width counts a tab as four columns */
static void strip_indent(const uint32_t *raw, int64_t n,
                         int64_t *off, int64_t *wchars, int64_t *width) {
    int64_t i = 0, w = 0, wd = 0;
    while (i < n) {
        uint32_t c = raw[i];
        if (c == ' ') { w++; wd++; i++; }
        else if (c == '\t') { w++; wd += 4; i++; }
        else break;
    }
    *off = i;
    *wchars = w;
    *width = wd;
}

static void toks_push(Tok **arr, int64_t *n, int64_t *cap, Tok t) {
    if (*n == *cap) {
        *cap = *cap ? *cap * 2 : 256;
        *arr = xrealloc(*arr, (size_t)*cap * sizeof(Tok));
    }
    (*arr)[(*n)++] = t;
}

/* splits `src` into tokens with the reference's indent/comment rules */
static Tok *tokenize(Str *src, const char *file, int64_t *out_n) {
    Tok *toks = NULL;
    int64_t n = 0, cap = 0;
    int64_t indents[256];
    int nind = 1;
    indents[0] = 0;
    int depth = 0;
    int64_t nlines = 0;
    for (int64_t i = 0; i <= src->len; i++)
        if (i == src->len || src->data[i] == '\n') nlines++;

    int64_t li = 0;   /* code-point cursor */
    for (int64_t idx = 0; idx < nlines; idx++) {
        int64_t ln = idx + 1;
        /* slice the line (without its newline) */
        int64_t lend = li;
        while (lend < src->len && src->data[lend] != '\n') lend++;
        const uint32_t *raw = src->data + li;
        int64_t rawn = lend - li;
        li = lend + 1 <= src->len ? lend + 1 : src->len;

        int64_t off, wchars, width;
        strip_indent(raw, rawn, &off, &wchars, &width);
        const uint32_t *content = raw + off;
        int64_t cn = rawn - off;
        int is_blank = cn == 0 || content[0] == '#';
        if (is_blank) {
            if (depth == 0) {
                Tok t = { TK_NL, 0, 0, NULL, NULL, ln, 1 };
                toks_push(&toks, &n, &cap, t);
            }
            continue;
        }
        if (depth == 0) {
            if (width > indents[nind - 1]) {
                indents[nind++] = width;
                Tok t = { TK_INDENT, 0, 0, NULL, NULL, ln, 1 };
                toks_push(&toks, &n, &cap, t);
            } else {
                while (nind > 1 && indents[nind - 1] > width) {
                    nind--;
                    Tok t = { TK_DEDENT, 0, 0, NULL, NULL, ln, 1 };
                    toks_push(&toks, &n, &cap, t);
                }
                if (indents[nind - 1] != width)
                    compile_error_at(file, ln, 1,
                                     "unindent does not match any outer indentation level");
            }
        }
        int64_t j = 0;
        while (j < cn) {
            uint32_t c = content[j];
            if (c == ' ' || c == '\t') { j++; continue; }
            if (c == '#') break;
            int64_t col = wchars + j + 1;
            if (c >= '0' && c <= '9') {
                int64_t k = j;
                while (k < cn && content[k] >= '0' && content[k] <= '9') k++;
                if (k + 1 < cn && content[k] == '.' &&
                        content[k + 1] >= '0' && content[k + 1] <= '9') {
                    k++;
                    while (k < cn && content[k] >= '0' && content[k] <= '9') k++;
                    if (k < cn && (content[k] == 'e' || content[k] == 'E')) {
                        int64_t m = k + 1;
                        if (m < cn && (content[m] == '+' || content[m] == '-')) m++;
                        if (m < cn && content[m] >= '0' && content[m] <= '9') {
                            k = m;
                            while (k < cn && content[k] >= '0' && content[k] <= '9') k++;
                        }
                    }
                    char buf[128];
                    int64_t dl = k - j;
                    if (dl > 120) dl = 120;
                    for (int64_t q = 0; q < dl; q++) buf[q] = (char)content[j + q];
                    buf[dl] = 0;
                    Tok t = { TK_FNUM, 0, strtod(buf, NULL), NULL, NULL, ln, col };
                    toks_push(&toks, &n, &cap, t);
                    j = k;
                    continue;
                }
                uint64_t v = 0;
                while (j < k) {
                    v = v * 10 + (uint64_t)(content[j] - '0');
                    j++;
                }
                Tok t = { TK_INT, 0, 0, NULL, NULL, ln, col };
                t.i = (int64_t)v;
                toks_push(&toks, &n, &cap, t);
                continue;
            }
            if (cp_is_alpha(c) || c == '_') {
                int64_t k = j;
                while (k < cn && (cp_is_alnum(content[k]) || content[k] == '_')) k++;
                char buf[256];
                size_t dl = (size_t)(k - j);
                if (dl > 250) dl = 250;
                for (int64_t q = 0; q < (int64_t)dl; q++)
                    buf[q] = (char)content[j + q];
                buf[dl] = 0;
                const char *w = intern_n(buf, dl);
                Tok t = { is_keyword(w) ? TK_KW : TK_ID, 0, 0, w, NULL, ln, col };
                toks_push(&toks, &n, &cap, t);
                j = k;
                continue;
            }
            if (c == '"') {
                int64_t k = j + 1;
                uint32_t *acc = NULL;
                int64_t alen = 0, acap = 0;
                int failed = 0;
                while (1) {
                    if (k >= cn) {
                        compile_error_at(file, ln, col, "unterminated string literal");
                    }
                    uint32_t ch = content[k];
                    if (ch == '"') { k++; break; }
                    if (ch == '\\') {
                        if (k + 1 >= cn)
                            compile_error_at(file, ln, col, "unterminated string literal");
                        uint32_t esc = content[k + 1];
                        uint32_t out;
                        if (esc == 'n') out = '\n';
                        else if (esc == 't') out = '\t';
                        else if (esc == 'r') out = '\r';
                        else if (esc == '0') out = 0;
                        else if (esc == '"') out = '"';
                        else if (esc == '\\') out = '\\';
                        else {
                            char eb[8];
                            int64_t ew = utf8_encode(esc, eb);
                            eb[ew] = 0;
                            compile_error_at(file, ln, wchars + k + 1,
                                             "invalid escape sequence '\\%s' in string literal",
                                             eb);
                        }
                        if (alen == acap) {
                            acap = acap ? acap * 2 : 8;
                            acc = xrealloc(acc, (size_t)acap * sizeof(uint32_t));
                        }
                        acc[alen++] = out;
                        k += 2;
                        continue;
                    }
                    if (alen == acap) {
                        acap = acap ? acap * 2 : 8;
                        acc = xrealloc(acc, (size_t)acap * sizeof(uint32_t));
                    }
                    acc[alen++] = ch;
                    k++;
                }
                Str *sv;
                if (failed) sv = str_from_c("");
                else {
                    sv = str_new(alen);
                    if (alen) memcpy(sv->data, acc, (size_t)alen * sizeof(uint32_t));
                }
                free(acc);
                Tok t = { TK_STR, 0, 0, NULL, sv, ln, col };
                toks_push(&toks, &n, &cap, t);
                j = k;
                continue;
            }
            int op2 = tok_is_op2(content, cn, j);
            if (op2) {
                const char *ops2n[] = { "->", "==", "!=", "<=", ">=" };
                Tok t = { TK_OP, 0, 0, intern(ops2n[op2 - 1]), NULL, ln, col };
                toks_push(&toks, &n, &cap, t);
                j += 2;
                continue;
            }
            if (tok_is_op1(c)) {
                char b[2] = { (char)c, 0 };
                Tok t = { TK_OP, 0, 0, intern(b), NULL, ln, col };
                toks_push(&toks, &n, &cap, t);
                if (c == '(' || c == '[' || c == '{') depth++;
                else if (c == ')' || c == ']' || c == '}') {
                    if (depth > 0) depth--;
                }
                j++;
                continue;
            }
            char eb[8];
            int64_t ew = utf8_encode(c, eb);
            eb[ew] = 0;
            compile_error_at(file, ln, col, "unexpected character '%s'", eb);
        }
        if (depth == 0 && n > 0 &&
                toks[n - 1].kind != TK_NL && toks[n - 1].kind != TK_INDENT &&
                toks[n - 1].kind != TK_DEDENT) {
            Tok t = { TK_NL, 0, 0, NULL, NULL, ln, wchars + j + 1 };
            toks_push(&toks, &n, &cap, t);
        }
    }
    if (depth > 0)
        compile_error_at(file, nlines, 1, "unclosed '(' or '[' at end of file");
    if (n > 0 && toks[n - 1].kind != TK_NL) {
        Tok t = { TK_NL, 0, 0, NULL, NULL, nlines, 1 };
        toks_push(&toks, &n, &cap, t);
    }
    while (nind > 1) {
        nind--;
        Tok t = { TK_DEDENT, 0, 0, NULL, NULL, nlines, 1 };
        toks_push(&toks, &n, &cap, t);
    }
    Tok t = { TK_EOF, 0, 0, NULL, NULL, nlines + 1, 1 };
    toks_push(&toks, &n, &cap, t);
    *out_n = n;
    return toks;
}

static const char *tok_describe(Tok *t) {
    static char buf[128];
    switch (t->kind) {
    case TK_OP:
    case TK_KW:
        snprintf(buf, sizeof(buf), "`%s`", t->s);
        return buf;
    case TK_ID:
        snprintf(buf, sizeof(buf), "identifier `%s`", t->s);
        return buf;
    case TK_INT:
        snprintf(buf, sizeof(buf), "integer `%lld`", (long long)t->i);
        return buf;
    case TK_FNUM:
        repr_f64(buf, t->f);
        return buf;
    case TK_STR:
        return "string literal";
    case TK_NL:
        return "end of line";
    case TK_INDENT:
        return "an indented block";
    case TK_DEDENT:
        return "end of block";
    case TK_EOF:
        return "end of file";
    }
    return "?";
}

/* ------------------------------------------------------------------ */
/* parser — direct port of the reference grammar                        */
/* ------------------------------------------------------------------ */

typedef struct Parser {
    Tok *toks;
    int64_t n;
    int64_t i;
    int justblock;
    const char *file;
} Parser;

static Tok *p_peek(Parser *p) { return &p->toks[p->i]; }
static Tok *p_next(Parser *p) { return &p->toks[p->i++]; }

static int p_at(Parser *p, int kind, const char *val) {
    Tok *t = p_peek(p);
    if (t->kind != kind) return 0;
    if (val && strcmp(t->s, val) != 0) return 0;
    return 1;
}

static Tok *p_eat(Parser *p, int kind, const char *val) {
    if (p_at(p, kind, val)) return p_next(p);
    return NULL;
}

static Tok *p_expect(Parser *p, int kind, const char *val, const char *what) {
    if (p_at(p, kind, val)) return p_next(p);
    Tok *t = p_peek(p);
    compile_error_at(p->file, t->line, t->col, "expected %s, found %s",
                     what, tok_describe(t));
    return NULL;
}

/* builds an owned, immutable composed string like "%s[%s]" */
static const char *scompose(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    char *m = xvfmt(fmt, ap);
    va_end(ap);
    return m;   /* intentionally immortal */
}

static char *p_parse_dotted_s(Parser *p);
static const char *p_parse_type(Parser *p);
static NNode *p_parse(Parser *p);

static char *p_parse_dotted_s(Parser *p) {
    Tok *t = p_expect(p, TK_ID, NULL, "a module path");
    char *acc = strdup(t->s);
    while (p_eat(p, TK_OP, ".")) {
        Tok *c = p_expect(p, TK_ID, NULL, "a module path component");
        acc = xrealloc(acc, strlen(acc) + strlen(c->s) + 2);
        strcat(strcat(acc, "."), c->s);
    }
    return acc;
}

static NNode *p_parse_import(Parser *p) {
    Tok *t = p_next(p);
    char *dotted = p_parse_dotted_s(p);
    const char *alias = NULL;
    if (p_eat(p, TK_KW, "as"))
        alias = p_expect(p, TK_ID, NULL, "an alias")->s;
    NNode *n = nn_new(NT_IMPORT, t->line, t->col);
    n->s1 = intern(dotted);
    n->s2 = alias;
    n->b1 = alias != NULL;
    return n;
}

static NNode *p_parse_from(Parser *p) {
    Tok *t = p_next(p);
    char *dotted = p_parse_dotted_s(p);
    p_expect(p, TK_KW, "import", "`import`");
    NNode *n = nn_new(NT_FROM, t->line, t->col);
    n->s1 = intern(dotted);
    while (1) {
        Tok *nm = p_expect(p, TK_ID, NULL, "an imported name");
        const char *alias = NULL;
        if (p_eat(p, TK_KW, "as"))
            alias = p_expect(p, TK_ID, NULL, "an alias")->s;
        NNode *pair = nn_new(NT_PAIR, nm->line, nm->col);
        pair->s1 = nm->s;
        pair->s2 = alias;
        nn_push(&n->ps, &n->nps, pair);
        if (!p_eat(p, TK_OP, ",")) break;
    }
    return n;
}

static NNode *p_parse_def(Parser *p, int in_struct);

static NNode *p_parse_struct(Parser *p) {
    Tok *t = p_next(p);
    Tok *name = p_expect(p, TK_ID, NULL, "struct name");
    /* type parameters */
    char **tps = NULL;
    int64_t ntps = 0;
    if (p_eat(p, TK_OP, "[")) {
        do {
            Tok *tp = p_expect(p, TK_ID, NULL, "a type parameter name");
            tps = xrealloc(tps, (size_t)(ntps + 1) * sizeof(char *));
            tps[ntps++] = strdup(tp->s);
        } while (p_eat(p, TK_OP, ","));
        p_expect(p, TK_OP, "]", "`]`");
    }
    p_expect(p, TK_OP, ":", "`:`");
    p_expect(p, TK_NL, NULL, "end of line");
    if (!p_at(p, TK_INDENT, NULL)) {
        Tok *tok = p_peek(p);
        compile_error_at(p->file, tok->line, tok->col,
                         "expected an indented struct body, found %s",
                         tok_describe(tok));
    }
    p_next(p);
    NNode *n = nn_new(NT_STRUCT, t->line, t->col);
    n->s1 = name->s;
    n->tps = tps;
    n->ntps = ntps;
    while (!p_at(p, TK_DEDENT, NULL) && !p_at(p, TK_EOF, NULL)) {
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_DEDENT, NULL) || p_at(p, TK_EOF, NULL)) break;
        if (p_at(p, TK_KW, "def")) {
            nn_push(&n->xs, &n->nx, p_parse_def(p, 1));
        } else {
            Tok *fn = p_expect(p, TK_ID, NULL, "a field name");
            p_expect(p, TK_OP, ":", "`:`");
            const char *ft = p_parse_type(p);
            NNode *pair = nn_new(NT_PAIR, fn->line, fn->col);
            pair->s1 = fn->s;
            pair->s2 = ft;
            nn_push(&n->ps, &n->nps, pair);
            if (!(p_at(p, TK_NL, NULL) || p_at(p, TK_DEDENT, NULL) ||
                  p_at(p, TK_EOF, NULL))) {
                Tok *tok = p_peek(p);
                compile_error_at(p->file, tok->line, tok->col,
                                 "expected end of line, found %s", tok_describe(tok));
            }
        }
    }
    if (!p_at(p, TK_DEDENT, NULL)) {
        Tok *tok = p_peek(p);
        compile_error_at(p->file, tok->line, tok->col,
                         "unexpected end of file: unclosed struct body");
    }
    p_next(p);
    return n;
}

static char **p_parse_tparams(Parser *p, int64_t *out_n) {
    char **tps = NULL;
    *out_n = 0;
    if (p_eat(p, TK_OP, "[")) {
        do {
            Tok *t = p_expect(p, TK_ID, NULL, "a type parameter name");
            tps = xrealloc(tps, (size_t)(*out_n + 1) * sizeof(char *));
            tps[(*out_n)++] = strdup(t->s);
        } while (p_eat(p, TK_OP, ","));
        p_expect(p, TK_OP, "]", "`]`");
    }
    return tps;
}

static int p_scan_targs(Parser *p, int64_t off, const char *closer) {
    if (p->i + off >= p->n) return 0;
    Tok *t0 = &p->toks[p->i + off];
    if (t0->kind != TK_OP || strcmp(t0->s, "[") != 0) return 0;
    int depth = 0;
    int any = 0;
    int64_t i = p->i + off + 1;
    while (i < p->n) {
        Tok *t = &p->toks[i];
        if (t->kind == TK_OP && strcmp(t->s, "[") == 0) {
            depth++;
        } else if (t->kind == TK_OP && strcmp(t->s, "]") == 0) {
            if (depth == 0) {
                if (i + 1 >= p->n) return 0;
                Tok *nt = &p->toks[i + 1];
                return any && nt->kind == TK_OP && strcmp(nt->s, closer) == 0;
            }
            depth--;
        } else if (t->kind == TK_ID) {
            any = 1;
        } else if (!(t->kind == TK_OP && (strcmp(t->s, ",") == 0 ||
                                          strcmp(t->s, "[") == 0 ||
                                          strcmp(t->s, "]") == 0))) {
            return 0;
        }
        i++;
    }
    return 0;
}

static const char *p_parse_type(Parser *p);

/* parses a comma-separated type argument list inside [...] */
static char *p_parse_targs_str(Parser *p) {
    p_expect(p, TK_OP, "[", "`[`");
    char *acc = strdup(p_parse_type(p));
    while (p_eat(p, TK_OP, ",")) {
        const char *t = p_parse_type(p);
        acc = xrealloc(acc, strlen(acc) + strlen(t) + 2);
        strcat(strcat(acc, ","), t);
    }
    p_expect(p, TK_OP, "]", "`]`");
    return acc;
}

static NNode *p_parse_def(Parser *p, int in_struct) {
    p_next(p);   /* `def` */
    Tok *name = p_expect(p, TK_ID, NULL, "function name");
    int64_t ntps = 0;
    char **tps = p_parse_tparams(p, &ntps);
    p_expect(p, TK_OP, "(", "`(`");
    NNode *n = nn_new(NT_DEF, name->line, name->col);
    n->s1 = name->s;
    n->tps = tps;
    n->ntps = ntps;
    if (!p_at(p, TK_OP, ")")) {
        while (1) {
            if (p_at(p, TK_KW, "mut")) p_next(p);
            Tok *pn = p_expect(p, TK_ID, NULL, "parameter name");
            const char *pt = NULL;
            if (strcmp(pn->s, "self") != 0 || p_at(p, TK_OP, ":")) {
                p_expect(p, TK_OP, ":", "`:`");
                pt = p_parse_type(p);
            }
            NNode *pair = nn_new(NT_PAIR, pn->line, pn->col);
            pair->s1 = pn->s;
            pair->s2 = pt;
            nn_push(&n->ps, &n->nps, pair);
            if (!p_eat(p, TK_OP, ",")) break;
        }
    }
    p_expect(p, TK_OP, ")", "`)`");
    if (p_eat(p, TK_OP, "->"))
        n->s2 = p_parse_type(p);
    /* body */
    NNode **body = NULL;
    int64_t nbody = 0;
    p_expect(p, TK_OP, ":", "`:`");
    p->justblock = 0;
    while (p_at(p, TK_NL, NULL)) p_next(p);
    if (p_at(p, TK_INDENT, NULL)) {
        p_next(p);
        while (!p_at(p, TK_DEDENT, NULL) && !p_at(p, TK_EOF, NULL)) {
            while (p_at(p, TK_NL, NULL)) p_next(p);
            if (p_at(p, TK_DEDENT, NULL) || p_at(p, TK_EOF, NULL)) break;
            nn_push(&body, &nbody, p_parse(p));
        }
        if (!p_at(p, TK_DEDENT, NULL)) {
            Tok *t = p_peek(p);
            compile_error_at(p->file, t->line, t->col,
                             "unexpected end of file: unclosed block");
        }
        p_next(p);
        p->justblock = 1;
    } else {
        nn_push(&body, &nbody, p_parse(p));
        p->justblock = 1;
    }
    n->xs = body;
    n->nx = nbody;
    return n;
}

static int p_extern_ahead(Parser *p) {
    if (p->i + 1 >= p->n) return 0;
    Tok *nt = &p->toks[p->i + 1];
    return nt->kind == TK_KW && strcmp(nt->s, "def") == 0;
}

static NNode *p_parse_extern(Parser *p) {
    p_next(p);   /* `extern` */
    p_expect(p, TK_KW, "def", "`def`");
    Tok *name = p_expect(p, TK_ID, NULL, "function name");
    p_expect(p, TK_OP, "(", "`(`");
    NNode *n = nn_new(NT_EXTERN, name->line, name->col);
    n->s1 = name->s;
    if (!p_at(p, TK_OP, ")")) {
        while (1) {
            Tok *pn = p_expect(p, TK_ID, NULL, "parameter name");
            p_expect(p, TK_OP, ":", "`:`");
            const char *pt = p_parse_type(p);
            NNode *pair = nn_new(NT_PAIR, pn->line, pn->col);
            pair->s1 = pn->s;
            pair->s2 = pt;
            nn_push(&n->ps, &n->nps, pair);
            if (!p_eat(p, TK_OP, ",")) break;
        }
    }
    p_expect(p, TK_OP, ")", "`)`");
    p_expect(p, TK_OP, "->", "`->`");
    n->s2 = p_parse_type(p);
    if (p_at(p, TK_OP, ":")) {
        NNode **body = NULL;
        int64_t nbody = 0;
        p_expect(p, TK_OP, ":", "`:`");
        p->justblock = 0;
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_INDENT, NULL)) {
            p_next(p);
            while (!p_at(p, TK_DEDENT, NULL) && !p_at(p, TK_EOF, NULL)) {
                while (p_at(p, TK_NL, NULL)) p_next(p);
                if (p_at(p, TK_DEDENT, NULL) || p_at(p, TK_EOF, NULL)) break;
                nn_push(&body, &nbody, p_parse(p));
            }
            if (!p_at(p, TK_DEDENT, NULL)) {
                Tok *t = p_peek(p);
                compile_error_at(p->file, t->line, t->col,
                                 "unexpected end of file: unclosed block");
            }
            p_next(p);
            p->justblock = 1;
        } else {
            nn_push(&body, &nbody, p_parse(p));
            p->justblock = 1;
        }
        n->xs = body;
        n->nx = nbody;
    }
    return n;
}

static const char *p_parse_type(Parser *p) {
    if (p_at(p, TK_KW, "nil")) {
        p_next(p);
        return intern("nil");
    }
    Tok *t = p_expect(p, TK_ID, NULL, "a type name");
    if (strcmp(t->s, "list") == 0) {
        p_expect(p, TK_OP, "[", "`[` after `list`");
        const char *inner = p_parse_type(p);
        p_expect(p, TK_OP, "]", "`]`");
        return scompose("list[%s]", inner);
    }
    if (strcmp(t->s, "dict") == 0) {
        p_expect(p, TK_OP, "[", "`[` after `dict`");
        const char *k = p_parse_type(p);
        p_expect(p, TK_OP, ",", "`,`");
        const char *v = p_parse_type(p);
        p_expect(p, TK_OP, "]", "`]`");
        return scompose("dict[%s,%s]", k, v);
    }
    if (strcmp(t->s, "ptr") == 0) {
        p_expect(p, TK_OP, "[", "`[` after `ptr`");
        const char *inner = p_parse_type(p);
        p_expect(p, TK_OP, "]", "`]`");
        return scompose("ptr[%s]", inner);
    }
    if (strcmp(t->s, "fn") == 0 && p_at(p, TK_OP, "(")) {
        p_next(p);
        char *sig = strdup("fn(");
        if (!p_at(p, TK_OP, ")")) {
            const char *pt = p_parse_type(p);
            sig = xrealloc(sig, strlen(sig) + strlen(pt) + 1);
            strcat(sig, pt);
            while (p_eat(p, TK_OP, ",")) {
                pt = p_parse_type(p);
                sig = xrealloc(sig, strlen(sig) + strlen(pt) + 2);
                strcat(strcat(sig, ","), pt);
            }
        }
        p_expect(p, TK_OP, ")", "`)`");
        if (p_eat(p, TK_OP, "->")) {
            const char *rt = p_parse_type(p);
            sig = xrealloc(sig, strlen(sig) + strlen(rt) + 4);
            strcat(strcat(sig, ")->"), rt);
            return sig;
        }
        sig = xrealloc(sig, strlen(sig) + 7);
        strcat(sig, ")->nil");
        return sig;
    }
    if (p_at(p, TK_OP, "[")) {
        p_next(p);
        char *nm = strdup(t->s);
        nm = xrealloc(nm, strlen(nm) + 2);
        strcat(nm, "[");
        const char *pt = p_parse_type(p);
        nm = xrealloc(nm, strlen(nm) + strlen(pt) + 1);
        strcat(nm, pt);
        while (p_eat(p, TK_OP, ",")) {
            pt = p_parse_type(p);
            nm = xrealloc(nm, strlen(nm) + strlen(pt) + 2);
            strcat(strcat(nm, ","), pt);
        }
        p_expect(p, TK_OP, "]", "`]`");
        nm = xrealloc(nm, strlen(nm) + 2);
        strcat(nm, "]");
        return nm;
    }
    return t->s;
}

/* block: either an indented suite or a single simple statement */
static NNode **p_parse_block(Parser *p, int64_t *out_n) {
    NNode **body = NULL;
    *out_n = 0;
    p_expect(p, TK_OP, ":", "`:`");
    p->justblock = 0;
    while (p_at(p, TK_NL, NULL)) p_next(p);
    if (p_at(p, TK_INDENT, NULL)) {
        p_next(p);
        while (!p_at(p, TK_DEDENT, NULL) && !p_at(p, TK_EOF, NULL)) {
            while (p_at(p, TK_NL, NULL)) p_next(p);
            if (p_at(p, TK_DEDENT, NULL) || p_at(p, TK_EOF, NULL)) break;
            nn_push(&body, out_n, p_parse(p));
        }
        if (!p_at(p, TK_DEDENT, NULL)) {
            Tok *t = p_peek(p);
            compile_error_at(p->file, t->line, t->col,
                             "unexpected end of file: unclosed block");
        }
        p_next(p);
        p->justblock = 1;
        return body;
    }
    nn_push(&body, out_n, p_parse(p));
    p->justblock = 1;
    return body;
}

static NNode *p_parse_pattern(Parser *p) {
    Tok *t = p_peek(p);
    if (t->kind == TK_INT || t->kind == TK_FNUM || t->kind == TK_STR) {
        p_next(p);
        NNode *e;
        if (t->kind == TK_INT) {
            e = nn_new(NT_NUM, t->line, t->col);
            e->i1 = t->i;
        } else if (t->kind == TK_FNUM) {
            e = nn_new(NT_FNUM, t->line, t->col);
            e->f1 = t->f;
        } else {
            e = nn_new(NT_STR, t->line, t->col);
            e->i1 = (int64_t)(intptr_t)t->sv;   /* tokens are immortal */
        }
        NNode *pat = nn_new(NT_PAT, t->line, t->col);
        pat->s1 = intern("lit");
        pat->x = e;
        return pat;
    }
    if (t->kind == TK_OP && strcmp(t->s, "-") == 0) {
        if (p->i + 1 < p->n) {
            Tok *nt = &p->toks[p->i + 1];
            if (nt->kind == TK_INT || nt->kind == TK_FNUM) {
                p_next(p);
                p_next(p);
                NNode *e;
                if (nt->kind == TK_INT) e = nn_new(NT_NUM, nt->line, nt->col), e->i1 = nt->i;
                else e = nn_new(NT_FNUM, nt->line, nt->col), e->f1 = nt->f;
                NNode *un = nn_new(NT_UN, t->line, t->col);
                un->s1 = intern("-");
                un->x = e;
                NNode *pat = nn_new(NT_PAT, t->line, t->col);
                pat->s1 = intern("lit");
                pat->x = un;
                return pat;
            }
        }
    }
    if (t->kind == TK_KW &&
            (strcmp(t->s, "true") == 0 || strcmp(t->s, "false") == 0 ||
             strcmp(t->s, "nil") == 0)) {
        p_next(p);
        NNode *e;
        if (strcmp(t->s, "true") == 0) { e = nn_new(NT_BOOL, t->line, t->col); e->b1 = 1; }
        else if (strcmp(t->s, "false") == 0) { e = nn_new(NT_BOOL, t->line, t->col); e->b1 = 0; }
        else e = nn_new(NT_NIL, t->line, t->col);
        NNode *pat = nn_new(NT_PAT, t->line, t->col);
        pat->s1 = intern("lit");
        pat->x = e;
        return pat;
    }
    if (t->kind == TK_ID) {
        if (strcmp(t->s, "_") == 0) {
            p_next(p);
            NNode *pat = nn_new(NT_PAT, t->line, t->col);
            pat->s1 = intern("wild");
            return pat;
        }
        p_next(p);
        if (p_at(p, TK_OP, ".")) {
            p_next(p);
            Tok *vt = p_expect(p, TK_ID, NULL, "a variant name");
            NNode **subs = NULL;
            int64_t nsubs = 0;
            if (p_eat(p, TK_OP, "(")) {
                if (!p_at(p, TK_OP, ")")) {
                    while (1) {
                        nn_push(&subs, &nsubs, p_parse_pattern(p));
                        if (!p_eat(p, TK_OP, ",")) break;
                        if (p_at(p, TK_OP, ")")) break;
                    }
                }
                p_expect(p, TK_OP, ")", "`)`");
            }
            NNode *pat = nn_new(NT_PAT, t->line, t->col);
            pat->s1 = intern("variant");
            pat->s2 = t->s;
            pat->s3 = vt->s;
            pat->xs = subs;
            pat->nx = nsubs;
            return pat;
        }
        if (p_eat(p, TK_OP, "(")) {
            NNode **subs = NULL;
            int64_t nsubs = 0;
            if (!p_at(p, TK_OP, ")")) {
                while (1) {
                    nn_push(&subs, &nsubs, p_parse_pattern(p));
                    if (!p_eat(p, TK_OP, ",")) break;
                    if (p_at(p, TK_OP, ")")) break;
                }
            }
            p_expect(p, TK_OP, ")", "`)`");
            NNode *pat = nn_new(NT_PAT, t->line, t->col);
            pat->s1 = intern("variant");
            pat->s2 = "";
            pat->s3 = t->s;
            pat->xs = subs;
            pat->nx = nsubs;
            return pat;
        }
        NNode *pat = nn_new(NT_PAT, t->line, t->col);
        pat->s1 = intern("bind");
        pat->s2 = t->s;
        return pat;
    }
    compile_error_at(p->file, t->line, t->col, "expected a pattern, found %s",
                     tok_describe(t));
    return NULL;
}

static NNode *p_parse_expr(Parser *p);

static NNode *p_parse_match(Parser *p) {
    Tok *t = p_next(p);
    NNode *subj = p_parse_expr(p);
    p_expect(p, TK_OP, ":", "`:`");
    if (!p_eat(p, TK_NL, NULL)) {
        Tok *nt = p_peek(p);
        compile_error_at(p->file, nt->line, nt->col,
                         "expected a newline after the `match` subject");
    }
    if (!p_at(p, TK_INDENT, NULL)) {
        Tok *nt = p_peek(p);
        compile_error_at(p->file, nt->line, nt->col,
                         "expected an indented `match` body, found %s",
                         tok_describe(nt));
    }
    p_next(p);
    NNode *n = nn_new(NT_MATCH, t->line, t->col);
    n->x = subj;
    while (1) {
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_DEDENT, NULL)) {
            p_next(p);
            break;
        }
        if (p_at(p, TK_EOF, NULL)) {
            Tok *nt = p_peek(p);
            compile_error_at(p->file, nt->line, nt->col,
                             "unexpected end of file: unclosed `match`");
        }
        Tok *ct = p_expect(p, TK_KW, "case", "`case`");
        NNode *pat = p_parse_pattern(p);
        int64_t nbody = 0;
        NNode **body = p_parse_block(p, &nbody);
        NNode *c = nn_new(NT_CASE, ct->line, ct->col);
        c->x = pat;
        c->xs = body;
        c->nx = nbody;
        nn_push(&n->xs, &n->nx, c);
    }
    return n;
}

static NNode *p_parse_enum(Parser *p) {
    Tok *t = p_next(p);
    Tok *name = p_expect(p, TK_ID, NULL, "an enum name");
    p_expect(p, TK_OP, ":", "`:`");
    if (!p_eat(p, TK_NL, NULL)) {
        Tok *nt = p_peek(p);
        compile_error_at(p->file, nt->line, nt->col,
                         "expected a newline after the `enum` header");
    }
    if (!p_at(p, TK_INDENT, NULL)) {
        Tok *nt = p_peek(p);
        compile_error_at(p->file, nt->line, nt->col,
                         "expected an indented `enum` body, found %s",
                         tok_describe(nt));
    }
    p_next(p);
    NNode *n = nn_new(NT_ENUM, t->line, t->col);
    n->s1 = name->s;
    while (1) {
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_DEDENT, NULL)) {
            p_next(p);
            break;
        }
        if (p_at(p, TK_EOF, NULL)) {
            Tok *nt = p_peek(p);
            compile_error_at(p->file, nt->line, nt->col,
                             "unexpected end of file: unclosed `enum`");
        }
        Tok *vt = p_expect(p, TK_ID, NULL, "a variant name");
        NNode *ev = nn_new(NT_EVAR, vt->line, vt->col);
        ev->s1 = vt->s;
        if (p_eat(p, TK_OP, "(")) {
            if (!p_at(p, TK_OP, ")")) {
                while (1) {
                    Tok *pn = p_expect(p, TK_ID, NULL, "a payload name");
                    p_expect(p, TK_OP, ":", "`:`");
                    const char *pt = p_parse_type(p);
                    NNode *pair = nn_new(NT_PAIR, pn->line, pn->col);
                    pair->s1 = pn->s;
                    pair->s2 = pt;
                    nn_push(&ev->ps, &ev->nps, pair);
                    if (!p_eat(p, TK_OP, ",")) break;
                    if (p_at(p, TK_OP, ")")) break;
                }
            }
            p_expect(p, TK_OP, ")", "`)`");
        }
        nn_push(&n->ps, &n->nps, ev);
    }
    return n;
}

static NNode *p_parse_stmt(Parser *p);

static NNode *p_parse_if(Parser *p) {
    Tok *t = p_next(p);
    NNode *n = nn_new(NT_IF, t->line, t->col);
    NNode *cond = p_parse_expr(p);
    int64_t nbody = 0;
    NNode **body = p_parse_block(p, &nbody);
    NNode *br = nn_new(NT_BRANCH, t->line, t->col);
    br->x = cond;
    br->xs = body;
    br->nx = nbody;
    nn_push(&n->xs, &n->nx, br);
    while (1) {
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_KW, "elif")) {
            p_next(p);
            NNode *c2 = p_parse_expr(p);
            int64_t nb2 = 0;
            NNode **b2 = p_parse_block(p, &nb2);
            NNode *br2 = nn_new(NT_BRANCH, t->line, t->col);
            br2->x = c2;
            br2->xs = b2;
            br2->nx = nb2;
            nn_push(&n->xs, &n->nx, br2);
        } else if (p_at(p, TK_KW, "else")) {
            p_next(p);
            n->ys = p_parse_block(p, &n->nys);
            break;
        } else {
            break;
        }
    }
    return n;
}

static NNode *p_parse_while(Parser *p) {
    Tok *t = p_next(p);
    NNode *n = nn_new(NT_WHILE, t->line, t->col);
    n->x = p_parse_expr(p);
    int64_t nbody = 0;
    n->xs = p_parse_block(p, &nbody);
    n->nx = nbody;
    return n;
}

static NNode *p_parse_for(Parser *p) {
    Tok *t = p_next(p);
    Tok *name = p_expect(p, TK_ID, NULL, "a loop variable name");
    p_expect(p, TK_KW, "in", "`in`");
    NNode *n = nn_new(NT_FOR, t->line, t->col);
    n->s1 = name->s;
    n->x = p_parse_expr(p);
    int64_t nbody = 0;
    n->xs = p_parse_block(p, &nbody);
    n->nx = nbody;
    return n;
}

static NNode *p_parse_or(Parser *p);
static NNode *p_parse_simple(Parser *p);

static NNode *p_parse_stmt(Parser *p) {
    NNode *node;
    if (p_at(p, TK_KW, "if")) node = p_parse_if(p);
    else if (p_at(p, TK_KW, "while")) node = p_parse_while(p);
    else if (p_at(p, TK_KW, "for")) node = p_parse_for(p);
    else if (p_at(p, TK_KW, "unsafe")) {
        Tok *t = p_next(p);
        int64_t nbody = 0;
        node = nn_new(NT_UNSAFE, t->line, t->col);
        node->xs = p_parse_block(p, &nbody);
        node->nx = nbody;
    }
    else if (p_at(p, TK_KW, "match")) node = p_parse_match(p);
    else if (p_at(p, TK_KW, "enum")) {
        Tok *t = p_peek(p);
        compile_error_at(p->file, t->line, t->col,
                         "`enum` is only allowed at the top level of a module");
        return NULL;
    } else {
        if (p_at(p, TK_KW, "import") || p_at(p, TK_KW, "from")) {
            Tok *t = p_peek(p);
            compile_error_at(p->file, t->line, t->col,
                             "`import` is only allowed at the top level of a module");
            return NULL;
        }
        return p_parse_simple(p);
    }
    p->justblock = 0;
    return node;
}

static NNode *p_parse_let(Parser *p) {
    p_next(p);
    int mut = 0;
    if (p_at(p, TK_KW, "mut")) {
        p_next(p);
        mut = 1;
    }
    Tok *name = p_expect(p, TK_ID, NULL, "a variable name");
    const char *ty = NULL;
    if (p_eat(p, TK_OP, ":")) ty = p_parse_type(p);
    p_expect(p, TK_OP, "=", "`=`");
    NNode *n = nn_new(NT_LET, name->line, name->col);
    n->s1 = name->s;
    n->s2 = ty;
    n->b1 = mut;
    n->x = p_parse_expr(p);
    return n;
}

static NNode *p_parse_return(Parser *p) {
    Tok *t = p_next(p);
    NNode *n = nn_new(NT_RETURN, t->line, t->col);
    if (!(p_at(p, TK_NL, NULL) || p_at(p, TK_EOF, NULL) || p_at(p, TK_DEDENT, NULL)))
        n->x = p_parse_expr(p);
    return n;
}

static NNode *p_parse_assign_or_expr(Parser *p) {
    NNode *e = p_parse_expr(p);
    if (p_at(p, TK_OP, "=")) {
        Tok *op = p_next(p);
        if (e->tag != NT_VAR && e->tag != NT_INDEX && e->tag != NT_FIELD)
            compile_error_at(p->file, e->line, e->col, "invalid assignment target");
        NNode *n = nn_new(NT_ASSIGN, op->line, op->col);
        n->x = e;
        n->y = p_parse_expr(p);
        return n;
    }
    NNode *n = nn_new(NT_EXPR, e->line, e->col);
    n->x = e;
    return n;
}

static NNode *p_parse_simple(Parser *p) {
    NNode *node;
    if (p_at(p, TK_KW, "let")) node = p_parse_let(p);
    else if (p_at(p, TK_KW, "return")) node = p_parse_return(p);
    else if (p_at(p, TK_KW, "break")) {
        Tok *t = p_next(p);
        node = nn_new(NT_BREAK, t->line, t->col);
    } else if (p_at(p, TK_KW, "continue")) {
        Tok *t = p_next(p);
        node = nn_new(NT_CONTINUE, t->line, t->col);
    } else node = p_parse_assign_or_expr(p);
    if (p_at(p, TK_NL, NULL)) {
        p_next(p);
    } else if (!(p_at(p, TK_EOF, NULL) || p_at(p, TK_DEDENT, NULL))) {
        Tok *t = p_peek(p);
        if (t->kind == TK_OP && (strcmp(t->s, ",") == 0 || strcmp(t->s, ")") == 0 ||
                                 strcmp(t->s, "]") == 0 || strcmp(t->s, "}") == 0)) {
            p->justblock = 0;
            return node;
        }
        if (!p->justblock)
            compile_error_at(p->file, t->line, t->col,
                             "expected end of line, found %s", tok_describe(t));
    }
    p->justblock = 0;
    return node;
}

static NNode *p_parse_and(Parser *p);
static NNode *p_parse_not(Parser *p);
static NNode *p_parse_cmp(Parser *p);
static NNode *p_parse_add(Parser *p);
static NNode *p_parse_mul(Parser *p);
static NNode *p_parse_unary(Parser *p);
static NNode *p_parse_postfix(Parser *p);

static NNode *p_parse_expr(Parser *p);

static NNode *p_parse_expr(Parser *p) {
    return p_parse_or(p);
}

static NNode *p_parse_or(Parser *p) {
    NNode *e = p_parse_and(p);
    while (p_at(p, TK_KW, "or")) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_BIN, op->line, op->col);
        n->s1 = intern("or");
        n->x = e;
        n->y = p_parse_and(p);
        e = n;
    }
    return e;
}

static NNode *p_parse_and(Parser *p) {
    NNode *e = p_parse_not(p);
    while (p_at(p, TK_KW, "and")) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_BIN, op->line, op->col);
        n->s1 = intern("and");
        n->x = e;
        n->y = p_parse_not(p);
        e = n;
    }
    return e;
}

static NNode *p_parse_not(Parser *p) {
    if (p_at(p, TK_KW, "not")) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_UN, op->line, op->col);
        n->s1 = intern("not");
        n->x = p_parse_not(p);
        return n;
    }
    return p_parse_cmp(p);
}

static NNode *p_parse_cmp(Parser *p) {
    NNode *e = p_parse_add(p);
    Tok *t = p_peek(p);
    if (t->kind == TK_OP && (strcmp(t->s, "==") == 0 || strcmp(t->s, "!=") == 0 ||
                             strcmp(t->s, "<") == 0 || strcmp(t->s, "<=") == 0 ||
                             strcmp(t->s, ">") == 0 || strcmp(t->s, ">=") == 0)) {
        p_next(p);
        NNode *n = nn_new(NT_BIN, t->line, t->col);
        n->s1 = intern(t->s);
        n->x = e;
        n->y = p_parse_add(p);
        return n;
    }
    return e;
}

static NNode *p_parse_add(Parser *p) {
    NNode *e = p_parse_mul(p);
    while (p_peek(p)->kind == TK_OP &&
           (strcmp(p_peek(p)->s, "+") == 0 || strcmp(p_peek(p)->s, "-") == 0)) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_BIN, op->line, op->col);
        n->s1 = intern(op->s);
        n->x = e;
        n->y = p_parse_mul(p);
        e = n;
    }
    return e;
}

static NNode *p_parse_mul(Parser *p) {
    NNode *e = p_parse_unary(p);
    while (p_peek(p)->kind == TK_OP &&
           (strcmp(p_peek(p)->s, "*") == 0 || strcmp(p_peek(p)->s, "/") == 0 ||
            strcmp(p_peek(p)->s, "%") == 0)) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_BIN, op->line, op->col);
        n->s1 = intern(op->s);
        n->x = e;
        n->y = p_parse_unary(p);
        e = n;
    }
    return e;
}

static NNode *p_parse_unary(Parser *p) {
    if (p_at(p, TK_OP, "-")) {
        Tok *op = p_next(p);
        NNode *n = nn_new(NT_UN, op->line, op->col);
        n->s1 = intern("-");
        n->x = p_parse_unary(p);
        return n;
    }
    return p_parse_postfix(p);
}

static int p_lambda_ahead(Parser *p) {
    int depth = 0;
    int hascolon = 0;
    int64_t i = p->i + 1;
    while (i < p->n) {
        Tok *t = &p->toks[i];
        if (t->kind == TK_OP && (strcmp(t->s, "(") == 0 || strcmp(t->s, "[") == 0 ||
                                 strcmp(t->s, "{") == 0)) {
            depth++;
        } else if (t->kind == TK_OP && (strcmp(t->s, ")") == 0 ||
                                        strcmp(t->s, "]") == 0 ||
                                        strcmp(t->s, "}") == 0)) {
            depth--;
            if (depth == 0) {
                if (i + 1 >= p->n) return 0;
                Tok *nt = &p->toks[i + 1];
                if (nt->kind == TK_OP && strcmp(nt->s, "->") == 0) return 1;
                return hascolon && nt->kind == TK_OP && strcmp(nt->s, ":") == 0;
            }
        } else if (depth == 1 && t->kind == TK_OP && strcmp(t->s, ":") == 0) {
            hascolon = 1;
        }
        i++;
    }
    return 0;
}

static NNode *p_parse_fnexpr(Parser *p) {
    Tok *t = p_next(p);
    p_expect(p, TK_OP, "(", "`(`");
    NNode *n = nn_new(NT_FNEXPR, t->line, t->col);
    if (!p_at(p, TK_OP, ")")) {
        while (1) {
            if (p_at(p, TK_KW, "mut")) p_next(p);
            Tok *pn = p_expect(p, TK_ID, NULL, "a parameter name");
            p_expect(p, TK_OP, ":", "`:`");
            const char *pt = p_parse_type(p);
            NNode *pair = nn_new(NT_PAIR, pn->line, pn->col);
            pair->s1 = pn->s;
            pair->s2 = pt;
            nn_push(&n->ps, &n->nps, pair);
            if (!p_eat(p, TK_OP, ",")) break;
            if (p_at(p, TK_OP, ")")) break;
        }
    }
    p_expect(p, TK_OP, ")", "`)`");
    if (p_eat(p, TK_OP, "->")) n->s2 = p_parse_type(p);
    int64_t nbody = 0;
    n->xs = p_parse_block(p, &nbody);
    n->nx = nbody;
    return n;
}

static NNode *p_parse_atom(Parser *p);

static NNode *p_parse_postfix(Parser *p) {
    NNode *e = p_parse_atom(p);
    while (1) {
        if (p_at(p, TK_OP, "(")) {
            Tok *op = p_next(p);
            NNode *n = nn_new(NT_CALL, op->line, op->col);
            n->x = e;
            if (!p_at(p, TK_OP, ")")) {
                while (1) {
                    nn_push(&n->xs, &n->nx, p_parse_expr(p));
                    if (!p_eat(p, TK_OP, ",")) break;
                    if (p_at(p, TK_OP, ")")) break;
                }
            }
            p_expect(p, TK_OP, ")", "`)`");
            e = n;
        } else if (p_at(p, TK_OP, "[") && p_scan_targs(p, 0, "(")) {
            (void)p_parse_targs_str(p);   /* type args are checker-only */
            Tok *op = p_expect(p, TK_OP, "(", "`(`");
            NNode *n = nn_new(NT_CALL, op->line, op->col);
            n->x = e;
            if (!p_at(p, TK_OP, ")")) {
                while (1) {
                    nn_push(&n->xs, &n->nx, p_parse_expr(p));
                    if (!p_eat(p, TK_OP, ",")) break;
                    if (p_at(p, TK_OP, ")")) break;
                }
            }
            p_expect(p, TK_OP, ")", "`)`");
            e = n;
        } else if (p_at(p, TK_OP, "[")) {
            Tok *op = p_next(p);
            NNode *idx = p_parse_expr(p);
            p_expect(p, TK_OP, "]", "`]`");
            NNode *n = nn_new(NT_INDEX, op->line, op->col);
            n->x = e;
            n->y = idx;
            e = n;
        } else if (p_at(p, TK_OP, ".")) {
            p_next(p);
            Tok *nm = p_expect(p, TK_ID, NULL, "a field or method name");
            NNode *n = nn_new(NT_FIELD, nm->line, nm->col);
            n->x = e;
            n->s1 = nm->s;
            e = n;
        } else if (p_at(p, TK_OP, "?")) {
            Tok *q = p_next(p);
            NNode *n = nn_new(NT_QUESTION, q->line, q->col);
            n->x = e;
            e = n;
        } else {
            break;
        }
    }
    return e;
}

static NNode *p_parse_slit(Parser *p) {
    Tok *name = p_next(p);
    const char *nm = name->s;
    if (p_at(p, TK_OP, "[")) {
        char *tas = p_parse_targs_str(p);
        nm = scompose("%s[%s]", name->s, tas);
        free(tas);
    }
    p_next(p);   /* `{` */
    NNode *n = nn_new(NT_SLIT, name->line, name->col);
    n->s1 = nm;
    if (!p_at(p, TK_OP, "}")) {
        while (1) {
            Tok *fn = p_expect(p, TK_ID, NULL, "a field name");
            p_expect(p, TK_OP, ":", "`:`");
            NNode *val = p_parse_expr(p);
            NNode *pair = nn_new(NT_PAIR, fn->line, fn->col);
            pair->s1 = fn->s;
            pair->x = val;
            nn_push(&n->ps, &n->nps, pair);
            if (!p_eat(p, TK_OP, ",")) break;
            if (p_at(p, TK_OP, "}")) break;
        }
    }
    p_expect(p, TK_OP, "}", "`}`");
    return n;
}

static NNode *p_parse_dictlit(Parser *p) {
    Tok *t = p_next(p);
    NNode *n = nn_new(NT_DICT, t->line, t->col);
    if (!p_at(p, TK_OP, "}")) {
        while (1) {
            NNode *k = p_parse_expr(p);
            p_expect(p, TK_OP, ":", "`:`");
            NNode *v = p_parse_expr(p);
            NNode *pair = nn_new(NT_PAIR, k->line, k->col);
            pair->x = k;
            pair->y = v;
            nn_push(&n->ps, &n->nps, pair);
            if (!p_eat(p, TK_OP, ",")) break;
            if (p_at(p, TK_OP, "}")) break;
        }
    }
    p_expect(p, TK_OP, "}", "`}`");
    return n;
}

static NNode *p_parse_atom(Parser *p) {
    Tok *t = p_peek(p);
    if (t->kind == TK_INT) {
        p_next(p);
        NNode *n = nn_new(NT_NUM, t->line, t->col);
        n->i1 = t->i;
        return n;
    }
    if (t->kind == TK_FNUM) {
        p_next(p);
        NNode *n = nn_new(NT_FNUM, t->line, t->col);
        n->f1 = t->f;
        return n;
    }
    if (t->kind == TK_STR) {
        p_next(p);
        NNode *n = nn_new(NT_STR, t->line, t->col);
        n->i1 = (int64_t)(intptr_t)t->sv;   /* tokens are immortal */
        return n;
    }
    if (t->kind == TK_ID) {
        Tok *nxt = &p->toks[p->i + 1];
        if (nxt->kind == TK_OP && strcmp(nxt->s, "{") == 0)
            return p_parse_slit(p);
        if (nxt->kind == TK_OP && strcmp(nxt->s, "[") == 0 && p_scan_targs(p, 1, "{"))
            return p_parse_slit(p);
        if (strcmp(t->s, "fn") == 0 && nxt->kind == TK_OP &&
                strcmp(nxt->s, "(") == 0 && p_lambda_ahead(p))
            return p_parse_fnexpr(p);
        p_next(p);
        NNode *n = nn_new(NT_VAR, t->line, t->col);
        n->s1 = t->s;
        return n;
    }
    if (t->kind == TK_KW) {
        if (strcmp(t->s, "true") == 0) {
            p_next(p);
            NNode *n = nn_new(NT_BOOL, t->line, t->col);
            n->b1 = 1;
            return n;
        }
        if (strcmp(t->s, "false") == 0) {
            p_next(p);
            NNode *n = nn_new(NT_BOOL, t->line, t->col);
            n->b1 = 0;
            return n;
        }
        if (strcmp(t->s, "nil") == 0) {
            p_next(p);
            return nn_new(NT_NIL, t->line, t->col);
        }
    }
    if (t->kind == TK_OP && strcmp(t->s, "(") == 0) {
        p_next(p);
        NNode *e = p_parse_expr(p);
        p_expect(p, TK_OP, ")", "`)`");
        return e;
    }
    if (t->kind == TK_OP && strcmp(t->s, "{") == 0)
        return p_parse_dictlit(p);
    if (t->kind == TK_OP && strcmp(t->s, "[") == 0) {
        p_next(p);
        NNode *n = nn_new(NT_LIST, t->line, t->col);
        if (!p_at(p, TK_OP, "]")) {
            while (1) {
                nn_push(&n->xs, &n->nx, p_parse_expr(p));
                if (!p_eat(p, TK_OP, ",")) break;
                if (p_at(p, TK_OP, "]")) break;
            }
        }
        p_expect(p, TK_OP, "]", "`]`");
        return n;
    }
    compile_error_at(p->file, t->line, t->col, "expected an expression, found %s",
                     tok_describe(t));
    return NULL;
}

static NNode *p_parse(Parser *p) {
    /* one statement (the reference's parse() collects top-level items;
     * blocks call this per statement) */
    while (p_at(p, TK_NL, NULL)) p_next(p);
    if (p_at(p, TK_EOF, NULL)) return NULL;
    if (p_at(p, TK_KW, "def")) return p_parse_def(p, 0);
    if (p_at(p, TK_KW, "struct")) return p_parse_struct(p);
    if (p_at(p, TK_KW, "enum")) return p_parse_enum(p);
    if (p_at(p, TK_KW, "import")) return p_parse_import(p);
    if (p_at(p, TK_KW, "from")) return p_parse_from(p);
    if (p_at(p, TK_ID, "extern") && p_extern_ahead(p)) return p_parse_extern(p);
    return p_parse_stmt(p);
}

/* top-level: collect every item into a program node */
static NNode *p_parse_program(Parser *p) {
    NNode *prog = nn_new(NT_PROGRAM, 1, 1);
    while (1) {
        while (p_at(p, TK_NL, NULL)) p_next(p);
        if (p_at(p, TK_EOF, NULL)) break;
        NNode *item = p_parse(p);
        if (item) nn_push(&prog->xs, &prog->nx, item);
    }
    return prog;
}

/* ------------------------------------------------------------------ */
/* interpreter state                                                    */
/* ------------------------------------------------------------------ */

enum { CTL_NONE = 0, CTL_RETURN, CTL_BREAK, CTL_CONTINUE };

typedef struct Ctl {
    int kind;
    Val val;   /* RETURN payload; owns one reference */
} Ctl;

static Env *g_genv;              /* entry module env */
static List *g_argv;             /* args() payload */
static char *g_entry_dir;        /* dirname of the entry file */
static char **g_cur_dir;         /* importer-dir stack */
static int64_t g_cur_dir_n, g_cur_dir_cap;
static char **g_loading;         /* realpath stack for circular-import checks */
static int64_t g_loading_n, g_loading_cap;
static NameMap g_modules;        /* realpath -> Module */
static NameMap g_structs;        /* struct name -> SDef (tag T_SDEF) */
static NameMap g_enums;          /* enum name -> EDef (tag T_EDEF) */
static EDef *g_result_edef;

static Val eval(NNode *node, Env *env);
static Ctl exec_stmt(NNode *node, Env *env);

/* internal tag for immortal declarations carried through NameMaps */
enum { T_SDEF = 16 };

static void dirs_push(char ***st, int64_t *n, int64_t *cap, char *s) {
    if (*n == *cap) {
        *cap = *cap ? *cap * 2 : 8;
        *st = xrealloc(*st, (size_t)*cap * sizeof(char *));
    }
    (*st)[(*n)++] = s;
}

static char *path_join(const char *a, const char *b) {
    size_t la = strlen(a), lb = strlen(b);
    char *r = xmalloc(la + lb + 2);
    memcpy(r, a, la);
    r[la] = '/';
    memcpy(r + la + 1, b, lb + 1);
    return r;
}

static char *dirname_of(const char *p) {
    const char *s = strrchr(p, '/');
    if (!s) return strdup(".");
    int64_t n = s - p;
    if (n == 0) n = 1;
    char *r = xmalloc((size_t)n + 1);
    memcpy(r, p, (size_t)n);
    r[n] = 0;
    return r;
}

static char *abspath_of(const char *p) {
    char *out = xmalloc(PATH_MAX);
    if (p[0] == '/') {
        snprintf(out, PATH_MAX, "%s", p);
    } else {
        char cwd[PATH_MAX];
        if (!getcwd(cwd, sizeof(cwd))) cwd[0] = 0;
        snprintf(out, PATH_MAX, "%s/%s", cwd, p);
    }
    return out;
}

/* reads a file fully; NULL + errno on failure */
static char *read_file_bytes(const char *path, int64_t *out_n) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    rewind(f);
    char *buf = xmalloc((size_t)sz + 1);
    size_t rd = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    buf[rd] = 0;
    *out_n = (int64_t)rd;
    return buf;
}

static int is_file(const char *p) {
    struct stat st;
    return stat(p, &st) == 0 && S_ISREG(st.st_mode);
}

static int is_dir(const char *p) {
    struct stat st;
    return stat(p, &st) == 0 && S_ISDIR(st.st_mode);
}

/* ------------------------------------------------------------------ */
/* struct/enum declarations                                             */
/* ------------------------------------------------------------------ */

static Val make_fn(NNode *def, Env *env) {
    Fn *fn = xmalloc(sizeof(Fn));
    fn->rc = 1;
    fn->def = def;
    fn->env = env;
    return v_ptr_val(fn, T_FN);
}

static void decl_struct(NNode *item, Env *menv) {
    SDef *sd = xmalloc(sizeof(SDef));
    memset(sd, 0, sizeof(SDef));
    sd->is_enum = 0;
    sd->name = item->s1;
    sd->nfields = item->nps;
    sd->fields = xmalloc((size_t)(item->nps ? item->nps : 1) * sizeof(SField));
    for (int64_t i = 0; i < item->nps; i++) {
        sd->fields[i].name = item->ps[i]->s1;
        sd->fields[i].type = item->ps[i]->s2;
    }
    nm_init(&sd->methods);
    for (int64_t i = 0; i < item->nx; i++) {
        NNode *m = item->xs[i];
        nm_put(&sd->methods, m->s1, make_fn(m, menv));
    }
    nm_put(&g_structs, sd->name, v_ptr_val(sd, T_SDEF));
}

static void decl_enum(NNode *item, Env *menv, Module *mod) {
    const char *name = item->s1;
    if (strcmp(name, "Result") == 0)
        compile_error_at(g_cur_file, item->line, item->col,
                         "`Result` is a built-in enum and cannot be redeclared");
    int64_t nv = item->nps;
    const char **vnames = xmalloc((size_t)(nv ? nv : 1) * sizeof(char *));
    int *varities = xmalloc((size_t)(nv ? nv : 1) * sizeof(int));
    int64_t maxar = 0;
    for (int64_t i = 0; i < nv; i++) {
        vnames[i] = item->ps[i]->s1;
        varities[i] = (int)item->ps[i]->nps;
        if (item->ps[i]->nps > maxar) maxar = item->ps[i]->nps;
    }
    SDef *sd = xmalloc(sizeof(SDef));
    memset(sd, 0, sizeof(SDef));
    sd->is_enum = 1;
    sd->name = name;
    sd->nfields = 1 + maxar;
    sd->fields = xmalloc((size_t)sd->nfields * sizeof(SField));
    sd->fields[0].name = intern("tag");
    sd->fields[0].type = intern("int");
    for (int64_t i = 0; i < maxar; i++) {
        char nm[32];
        snprintf(nm, sizeof(nm), "p%lld", (long long)i);
        sd->fields[1 + i].name = intern(nm);
        sd->fields[1 + i].type = intern("");
    }
    sd->vnames = vnames;
    sd->varities = varities;
    sd->nvariants = nv;
    EDef *ed = xmalloc(sizeof(EDef));
    ed->name = name;
    ed->vnames = vnames;
    ed->varities = varities;
    ed->nvariants = nv;
    ed->sd = sd;
    nm_put(&g_enums, name, v_ptr_val(ed, T_EDEF));
    env_bind(menv, name, v_ptr_val(ed, T_EDEF));
    if (mod) nm_put(mod->members, name, v_ptr_val(ed, T_EDEF));
}

static MStruct *enum_construct(EDef *ed, int64_t tag, Val *args, int64_t nargs) {
    if (nargs != ed->varities[tag])
        panic("constructor `%s.%s` takes %d argument(s) but %d were given",
              ed->name, ed->vnames[tag], ed->varities[tag], (int)nargs);
    MStruct *st = xmalloc(sizeof(MStruct));
    st->rc = 1;
    st->sd = ed->sd;
    st->nslots = 1 + nargs;
    st->slots = xmalloc((size_t)st->nslots * sizeof(Val));
    st->slots[0] = v_int(tag);
    for (int64_t i = 0; i < nargs; i++)
        st->slots[1 + i] = v_keep_r(args[i]);   /* args stay owned by caller */
    return st;
}

/* ------------------------------------------------------------------ */
/* module loading                                                       */
/* ------------------------------------------------------------------ */

static Module *load_unit(const char *dotted, const char *path,
                         int64_t line, int64_t col, Env *menv);

static void collect_bases(const char *importer_dir, char ***bases, int64_t *nb) {
    *bases = NULL;
    *nb = 0;
    int64_t cap = 0;
    if (importer_dir && *importer_dir)
        dirs_push(bases, nb, &cap, strdup(importer_dir));
    if (g_entry_dir && *g_entry_dir) {
        int dup = 0;
        for (int64_t i = 0; i < *nb; i++)
            if (strcmp((*bases)[i], g_entry_dir) == 0) dup = 1;
        if (!dup) dirs_push(bases, nb, &cap, strdup(g_entry_dir));
    }
    const char *sl = getenv("MANDELA_STDLIB");
    if (sl && *sl && is_dir(sl)) {
        int dup = 0;
        for (int64_t i = 0; i < *nb; i++)
            if (strcmp((*bases)[i], sl) == 0) dup = 1;
        if (!dup) dirs_push(bases, nb, &cap, strdup(sl));
    }
}

static Module *load_path(const char *dotted, const char *importer_dir,
                         int64_t line, int64_t col, Module **out_leaf) {
    char *rel = strdup(dotted);
    for (char *c = rel; *c; c++)
        if (*c == '.') *c = '/';
    /* split parts */
    const char *parts[64];
    int64_t nparts = 0;
    char *ctx = strdup(dotted);
    char *tok = strtok(ctx, ".");
    while (tok && nparts < 64) {
        parts[nparts++] = tok;
        tok = strtok(NULL, ".");
    }
    char **bases;
    int64_t nb;
    collect_bases(importer_dir, &bases, &nb);
    for (int64_t bi = 0; bi < nb; bi++) {
        char *leaf_base = path_join(bases[bi], rel);
        size_t ll = strlen(leaf_base);
        char *leaf_file = xmalloc(ll + 8);
        snprintf(leaf_file, ll + 8, "%s.mnd", leaf_base);
        char *leaf_pkg = xmalloc(ll + 32);
        snprintf(leaf_pkg, ll + 32, "%s/__init__.mnd", leaf_base);
        Module *leaf = NULL;
        if (is_file(leaf_file)) {
            leaf = load_unit(dotted, leaf_file, line, col, NULL);
        } else if (is_file(leaf_pkg)) {
            leaf = load_unit(dotted, leaf_pkg, line, col, NULL);
        } else {
            free(leaf_file);
            free(leaf_pkg);
            free(leaf_base);
            continue;
        }
        Module **chain = xmalloc((size_t)nparts * sizeof(Module *));
        int64_t nchain = 0;
        chain[nchain++] = leaf;
        for (int64_t i = nparts - 1; i >= 1; i--) {
            /* prefix = parts[:i] joined with "." */
            size_t plen = 0;
            for (int64_t q = 0; q < i; q++) plen += strlen(parts[q]) + 1;
            char *prefix = xmalloc(plen + 1);
            prefix[0] = 0;
            for (int64_t q = 0; q < i; q++) {
                if (q) strcat(prefix, ".");
                strcat(prefix, parts[q]);
            }
            /* pdir = base/parts[:i] */
            size_t dlen = strlen(bases[bi]);
            for (int64_t q = 0; q < i; q++) dlen += strlen(parts[q]) + 1;
            char *pdir = xmalloc(dlen + 2);
            strcpy(pdir, bases[bi]);
            for (int64_t q = 0; q < i; q++) {
                strcat(pdir, "/");
                strcat(pdir, parts[q]);
            }
            size_t pl2 = strlen(pdir);
            char *pinit = xmalloc(pl2 + 32);
            snprintf(pinit, pl2 + 32, "%s/__init__.mnd", pdir);
            Module *pkg;
            if (is_file(pinit)) {
                pkg = load_unit(prefix, pinit, line, col, NULL);
            } else if (is_dir(pdir)) {
                char *rkey = xmalloc(PATH_MAX);
                if (!realpath(pdir, rkey)) {
                    snprintf(rkey, PATH_MAX, "%s", pdir);
                }
                size_t rl = strlen(rkey);
                rkey = xrealloc(rkey, rl + 2);
                strcat(rkey, "/");
                Val *pv = nm_get(&g_modules, rkey);
                if (pv) {
                    pkg = (Module *)pv->u.p;
                } else {
                    pkg = xmalloc(sizeof(Module));
                    memset(pkg, 0, sizeof(Module));
                    pkg->name = intern(prefix);
                    pkg->path = pdir;
                    pkg->env = NULL;
                    pkg->members = xmalloc(sizeof(NameMap));
                    nm_init(pkg->members);
                    nm_put(&g_modules, rkey, v_ptr_val(pkg, T_MODULE));
                }
            } else {
                compile_error_at(g_cur_file, line, col,
                                 "cannot find package `%s`", prefix);
                return NULL;
            }
            chain[nchain++] = pkg;
        }
        for (int64_t k = 0; k + 1 < nchain; k++) {
            /* chain[k+1].members[parts[len-1-k]] = chain[k] */
            nm_put(chain[k + 1]->members,
                   intern(parts[nparts - 1 - k]),
                   v_ptr_val(chain[k], T_MODULE));
        }
        *out_leaf = leaf;
        return chain[nchain - 1];
    }
    /* nothing found: build the "tried" list */
    char *tried = strdup("");
    for (int64_t bi = 0; bi < nb; bi++) {
        char *cand = path_join(bases[bi], rel);
        size_t cl = strlen(cand);
        char *candm = xmalloc(cl + 8);
        snprintf(candm, cl + 8, "%s.mnd", cand);
        char *sep = nb > 0 && strlen(tried) ? ", " : "";
        tried = xrealloc(tried, strlen(tried) + strlen(sep) + strlen(candm) + 8);
        strcat(tried, sep);
        strcat(tried, "`");
        strcat(tried, candm);
        strcat(tried, "`");
        free(cand);
        free(candm);
    }
    compile_error_at(g_cur_file, line, col,
                     "cannot find module `%s` (tried %s)", dotted, tried);
    return NULL;
}

static Module *load_unit(const char *dotted, const char *path,
                         int64_t line, int64_t col, Env *menv) {
    char rkey[PATH_MAX];
    if (!realpath(path, rkey))
        snprintf(rkey, sizeof(rkey), "%s", path);
    for (int64_t i = 0; i < g_loading_n; i++) {
        if (strcmp(g_loading[i], rkey) == 0) {
            /* circular import: names from the cycle start */
            char *names = strdup("");
            for (int64_t q = i; q < g_loading_n; q++) {
                const char *b = strrchr(g_loading[q], '/');
                names = xrealloc(names, strlen(names) + strlen(b ? b + 1 : g_loading[q]) + 8);
                if (q > i) strcat(names, " -> ");
                strcat(names, b ? b + 1 : g_loading[q]);
            }
            const char *b = strrchr(path, '/');
            names = xrealloc(names, strlen(names) + strlen(b ? b + 1 : path) + 16);
            strcat(names, " -> ");
            strcat(names, b ? b + 1 : path);
            compile_error_at(g_cur_file, line, col, "circular import: %s", names);
        }
    }
    Val *mv = nm_get(&g_modules, rkey);
    if (mv) return (Module *)mv->u.p;
    int64_t nsz = 0;
    char *bytes = read_file_bytes(path, &nsz);
    Str *src = NULL;
    if (!bytes || !(src = str_from_utf8(bytes, nsz)))
        compile_error_at(g_cur_file, line, col, "cannot read module file `%s`", path);
    free(bytes);
    Module *mod = xmalloc(sizeof(Module));
    memset(mod, 0, sizeof(Module));
    mod->name = intern(dotted && *dotted ? dotted : "");
    mod->path = abspath_of(path);
    mod->env = NULL;
    mod->members = xmalloc(sizeof(NameMap));
    nm_init(mod->members);
    nm_put(&g_modules, strdup(rkey), v_ptr_val(mod, T_MODULE));
    if (!menv) menv = env_new(NULL);
    mod->env = menv;
    dirs_push(&g_loading, &g_loading_n, &g_loading_cap, strdup(rkey));
    char *mdir = dirname_of(mod->path);
    dirs_push(&g_cur_dir, &g_cur_dir_n, &g_cur_dir_cap, mdir);
    const char *prev_file = g_cur_file;
    g_cur_file = path;
    int64_t ntoks = 0;
    Tok *toks = tokenize(src, path, &ntoks);
    Parser pr = { toks, ntoks, 0, 0, path };
    NNode *prog = p_parse_program(&pr);
    for (int64_t i = 0; i < prog->nx; i++) {
        NNode *item = prog->xs[i];
        if (item->tag == NT_STRUCT) decl_struct(item, menv);
    }
    for (int64_t i = 0; i < prog->nx; i++) {
        NNode *item = prog->xs[i];
        if (item->tag == NT_ENUM) decl_enum(item, menv, mod);
        if (item->tag == NT_DEF) {
            env_bind(menv, item->s1, make_fn(item, menv));
            nm_put(mod->members, item->s1, v_keep_r(*nm_get(&menv->vars, item->s1)));
        }
        if (item->tag == NT_EXTERN) {
            /* stage0 does not carry the FFI layer; the binding exists so
             * module loading and member access work, calls raise */
            env_bind(menv, item->s1, v_ptr_val(item, T_EXTERN));
            nm_put(mod->members, item->s1, v_keep_r(*nm_get(&menv->vars, item->s1)));
        }
    }
    for (int64_t i = 0; i < prog->nx; i++) {
        NNode *item = prog->xs[i];
        if (item->tag == NT_IMPORT || item->tag == NT_FROM)
            exec_stmt(item, menv);
    }
    for (int64_t i = 0; i < prog->nx; i++) {
        NNode *item = prog->xs[i];
        if (item->tag != NT_DEF && item->tag != NT_EXTERN &&
            item->tag != NT_STRUCT && item->tag != NT_ENUM &&
            item->tag != NT_IMPORT && item->tag != NT_FROM)
            exec_stmt(item, menv);
    }
    /* mirror the reference: remaining env bindings become module members */
    NIter it = nm_iter(&menv->vars);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) {
        if (!nm_get(mod->members, k))
            nm_put(mod->members, k, v_keep_r(v));
    }
    g_cur_file = prev_file;
    g_cur_dir_n--;
    g_loading_n--;
    return mod;
}

/* ------------------------------------------------------------------ */
/* evaluator                                                            */
/* ------------------------------------------------------------------ */

static Val eval(NNode *node, Env *env);
static Ctl exec_stmt(NNode *node, Env *env);
static Ctl exec_block(NNode **stmts, int64_t n, Env *env);
static Val eval_method(NNode *node, Env *env);
static Val call_fn(Val fval, Val base, Val *args, int64_t nargs, const char *what);
typedef Val (*BiFn)(Val *args, int64_t n);
static BiFn builtin_lookup(const char *name);
static Val str_method_val(Str *s, const char *name, Val *args, int64_t n);
static Val dict_method_val(Dict *d, const char *name, Val *args, int64_t n);

static void free_args(Val *args, int64_t n) {
    for (int64_t i = 0; i < n; i++) v_drop(args[i]);
    free(args);
}

static Val *eval_args(NNode *call, Env *env, int64_t *out_n) {
    int64_t n = call->nx;
    Val *args = n ? xmalloc((size_t)n * sizeof(Val)) : NULL;
    for (int64_t i = 0; i < n; i++)
        args[i] = eval(call->xs[i], env);   /* each +1, freed by free_args */
    *out_n = n;
    return args;
}

/* ---- free-variable analysis for closures (port of _need_*) ---- */

static void need_expr(NNode *e, NameMap *bound, NameMap *out);

static void need_stmts(NNode **stmts, int64_t n, NameMap *bound, NameMap *out);

static void nm_copy(NameMap *dst, NameMap *src) {
    NIter it = nm_iter(src);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) nm_put(dst, k, v_int(1));
}

static void need_stmt(NNode *s, NameMap *bound, NameMap *out) {
    switch (s->tag) {
    case NT_LET:
        need_expr(s->x, bound, out);
        nm_put(bound, s->s1, v_int(1));
        break;
    case NT_ASSIGN:
        if (s->x->tag != NT_VAR) need_expr(s->x, bound, out);
        need_expr(s->y, bound, out);
        break;
    case NT_EXPR:
        need_expr(s->x, bound, out);
        break;
    case NT_RETURN:
        if (s->x) need_expr(s->x, bound, out);
        break;
    case NT_IF: {
        for (int64_t i = 0; i < s->nx; i++) {
            need_expr(s->xs[i]->x, bound, out);
            NameMap b2;
            nm_init(&b2);
            nm_copy(&b2, bound);
            need_stmts(s->xs[i]->xs, s->xs[i]->nx, &b2, out);
            nm_free_entries(&b2);
            free(b2.tab);
        }
        if (s->y) {
            NameMap b2;
            nm_init(&b2);
            nm_copy(&b2, bound);
            need_stmts(s->ys, s->nys, &b2, out);
            nm_free_entries(&b2);
            free(b2.tab);
        }
        break;
    }
    case NT_WHILE: {
        need_expr(s->x, bound, out);
        NameMap b2;
        nm_init(&b2);
        nm_copy(&b2, bound);
        need_stmts(s->xs, s->nx, &b2, out);
        nm_free_entries(&b2);
        free(b2.tab);
        break;
    }
    case NT_FOR: {
        need_expr(s->x, bound, out);
        NameMap b2;
        nm_init(&b2);
        nm_copy(&b2, bound);
        nm_put(&b2, s->s1, v_int(1));
        need_stmts(s->xs, s->nx, &b2, out);
        nm_free_entries(&b2);
        free(b2.tab);
        break;
    }
    case NT_UNSAFE:
        need_stmts(s->xs, s->nx, bound, out);
        break;
    default:
        break;
    }
}

static void need_stmts(NNode **stmts, int64_t n, NameMap *bound, NameMap *out) {
    for (int64_t i = 0; i < n; i++) need_stmt(stmts[i], bound, out);
}

static void need_expr(NNode *e, NameMap *bound, NameMap *out) {
    if (!e) return;
    switch (e->tag) {
    case NT_VAR:
        if (!nm_get(bound, e->s1)) nm_put(out, e->s1, v_int(1));
        break;
    case NT_BIN:
        need_expr(e->x, bound, out);
        need_expr(e->y, bound, out);
        break;
    case NT_UN:
        need_expr(e->x, bound, out);
        break;
    case NT_CALL:
        need_expr(e->x, bound, out);
        for (int64_t i = 0; i < e->nx; i++) need_expr(e->xs[i], bound, out);
        break;
    case NT_INDEX:
        need_expr(e->x, bound, out);
        need_expr(e->y, bound, out);
        break;
    case NT_FIELD:
        need_expr(e->x, bound, out);
        break;
    case NT_LIST:
        for (int64_t i = 0; i < e->nx; i++) need_expr(e->xs[i], bound, out);
        break;
    case NT_DICT:
        for (int64_t i = 0; i < e->nps; i++) {
            need_expr(e->ps[i]->x, bound, out);
            need_expr(e->ps[i]->y, bound, out);
        }
        break;
    case NT_SLIT:
        for (int64_t i = 0; i < e->nps; i++) need_expr(e->ps[i]->x, bound, out);
        break;
    case NT_FNEXPR: {
        NameMap b2;
        nm_init(&b2);
        nm_copy(&b2, bound);
        for (int64_t i = 0; i < e->nps; i++) nm_put(&b2, e->ps[i]->s1, v_int(1));
        need_stmts(e->xs, e->nx, &b2, out);
        nm_free_entries(&b2);
        free(b2.tab);
        break;
    }
    default:
        break;
    }
}

/* ---- ptr helpers ---- */

static SlotArr *slotarr_new(int64_t n, Val fill) {
    SlotArr *sa = xmalloc(sizeof(SlotArr));
    sa->rc = 1;
    sa->n = n;
    sa->v = n ? xmalloc((size_t)n * sizeof(Val)) : NULL;
    for (int64_t i = 0; i < n; i++) sa->v[i] = v_keep_r(fill);
    return sa;
}

static SlotArr *slotarr_keep(SlotArr *sa) { sa->rc++; return sa; }

static void slotarr_drop(SlotArr *sa) {
    if (--sa->rc == 0) {
        for (int64_t i = 0; i < sa->n; i++) v_drop(sa->v[i]);
        free(sa->v);
        free(sa);
    }
}

static void ptr_alive(MPtr *p) {
    if (p->owner && p->owner->freed)
        panic("use after arena_free");
}

static MPtr *ptr_make(SlotArr *sa, int64_t len, int64_t off, Arena *owner) {
    MPtr *p = xmalloc(sizeof(MPtr));
    p->rc = 1;
    p->slots = slotarr_keep(sa);
    p->len = len;
    p->off = off;
    p->owner = owner;
    return p;
}

/* ---- struct construction ---- */

static MStruct *struct_new(SDef *sd, int64_t nslots) {
    MStruct *st = xmalloc(sizeof(MStruct));
    st->rc = 1;
    st->sd = sd;
    st->nslots = nslots;
    st->slots = xmalloc((size_t)(nslots ? nslots : 1) * sizeof(Val));
    for (int64_t i = 0; i < nslots; i++) st->slots[i] = VNIL;
    return st;
}

static Val eval_slit(NNode *node, Env *env) {
    const char *name = node->s1;
    Val *sv = nm_get(&g_structs, name);
    SDef *sd = NULL;
    if (sv) sd = (SDef *)sv->u.p;
    if (!sd) {
        const char *br = strchr(name, '[');
        if (br) {
            char base[256];
            size_t bl = (size_t)(br - name);
            if (bl > 250) bl = 250;
            memcpy(base, name, bl);
            base[bl] = 0;
            Val *gv = nm_get(&g_structs, base);
            if (gv) {
                SDef *gsd = (SDef *)gv->u.p;
                SDef *nsd = xmalloc(sizeof(SDef));
                *nsd = *gsd;
                nsd->name = name;
                nm_init(&nsd->methods);
                NIter mit = nm_iter(&gsd->methods);
                const char *mk;
                Val mv;
                while (nm_next(&mit, &mk, &mv))
                    nm_put(&nsd->methods, mk, v_keep_r(mv));
                nm_put(&g_structs, name, v_ptr_val(nsd, T_SDEF));
                sd = nsd;
            }
        }
    }
    if (!sd)
        panic("undefined struct '%s'", name);
    /* evaluate the literal's pairs; duplicates panic immediately */
    NameMap vals;
    nm_init(&vals);
    for (int64_t i = 0; i < node->nps; i++) {
        NNode *f = node->ps[i];
        if (nm_get(&vals, f->s1)) {
            /* free partial state before panicking */
            NIter it = nm_iter(&vals);
            const char *k;
            Val v;
            while (nm_next(&it, &k, &v)) v_drop(v);
            free(vals.tab);
            panic("field `%s` specified more than once", f->s1);
        }
        nm_put(&vals, f->s1, eval(f->x, env));
    }
    MStruct *st = struct_new(sd, sd->nfields);
    for (int64_t i = 0; i < sd->nfields; i++) {
        Val *vv = nm_get(&vals, sd->fields[i].name);
        if (!vv) {
            for (int64_t q = 0; q < st->nslots; q++) v_drop(st->slots[q]);
            free(st->slots);
            free(st);
            NIter it = nm_iter(&vals);
            const char *k;
            Val v;
            while (nm_next(&it, &k, &v)) v_drop(v);
            free(vals.tab);
            panic("missing field `%s` in initializer for `%s`",
                  sd->fields[i].name, name);
        }
        st->slots[i] = v_keep_r(*vv);
    }
    /* unknown fields, in the literal's own order */
    NIter it = nm_iter(&vals);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) {
        if (sdef_field_index(sd, k) < 0) {
            for (int64_t q = 0; q < st->nslots; q++) v_drop(st->slots[q]);
            free(st->slots);
            free(st);
            NIter it2 = nm_iter(&vals);
            const char *k2;
            Val v2;
            while (nm_next(&it2, &k2, &v2)) v_drop(v2);
            free(vals.tab);
            panic("struct `%s` has no field named `%s`", name, k);
        }
    }
    it = nm_iter(&vals);
    while (nm_next(&it, &k, &v)) v_drop(v);
    free(vals.tab);
    return v_ptr_val(st, T_STRUCT);
}

static Val eval_field(NNode *node, Env *env) {
    Val base = eval(node->x, env);
    const char *name = node->s1;
    Val r = VNIL;
    if (base.tag == T_EDEF) {
        EDef *ed = (EDef *)base.u.p;
        int64_t tag = -1;
        for (int64_t i = 0; i < ed->nvariants; i++)
            if (strcmp(ed->vnames[i], name) == 0) { tag = i; break; }
        if (tag < 0) {
            v_drop(base);
            panic("no variant `%s` in enum `%s`", name, ed->name);
        }
        if (ed->varities[tag] > 0) {
            v_drop(base);
            panic("constructor `%s.%s` takes %d argument(s)",
                  ed->name, name, ed->varities[tag]);
        }
        MStruct *st = enum_construct(ed, tag, NULL, 0);
        v_drop(base);
        return v_ptr_val(st, T_STRUCT);
    }
    if (base.tag == T_STRUCT) {
        MStruct *st = (MStruct *)base.u.p;
        int64_t idx = sdef_field_index(st->sd, name);
        if (idx >= 0 && idx < st->nslots) {
            r = v_keep_r(st->slots[idx]);
            v_drop(base);
            return r;
        }
        v_drop(base);
        panic("no field `%s` on type `%s`", name, st->sd->name);
    }
    if (base.tag == T_MODULE) {
        Module *m = (Module *)base.u.p;
        Val *mv = nm_get(m->members, name);
        if (mv) {
            r = v_keep_r(*mv);
            v_drop(base);
            return r;
        }
        v_drop(base);
        panic("no member `%s` in module `%s`", name, m->name);
    }
    v_drop(base);
    panic("no field `%s` on type `%s`", name, type_name(base));
    return VNIL;
}

static Val eval_index(NNode *node, Env *env) {
    Val base = eval(node->x, env);
    Val raw = eval(node->y, env);
    Val r;
    if (base.tag == T_DICT) {
        Dict *d = (Dict *)base.u.p;
        if (raw.tag != T_INT && raw.tag != T_STR) {
            v_drop(base); v_drop(raw);
            panic("dict key must be `str` or `int`, found `%s`", type_name(raw));
        }
        int64_t ei = dict_find(d, raw);
        if (ei < 0) {
            Str *kmsg = format_value(raw, 0);
            char *u8 = str_to_utf8(kmsg, NULL);
            v_drop(base); v_drop(raw);
            panic("no key `%s` in dict", u8);
        }
        r = v_keep_r(d->ents[ei].v);
        v_drop(base); v_drop(raw);
        return r;
    }
    int64_t idx = require_index(raw);
    if (base.tag == T_PTR) {
        MPtr *p = (MPtr *)base.u.p;
        ptr_alive(p);
        int64_t pos = p->off + idx;
        if (pos < 0 || pos >= p->len) {
            v_drop(base); v_drop(raw);
            panic_index(p->len, pos);
        }
        r = v_keep_r(p->slots->v[pos]);
        v_drop(base); v_drop(raw);
        return r;
    }
    if (base.tag == T_NIL) {
        v_drop(base); v_drop(raw);
        panic("null pointer access");
    }
    if (base.tag == T_STR) {
        Str *s = (Str *)base.u.p;
        if (idx < 0 || idx >= s->len) {
            v_drop(base); v_drop(raw);
            panic_index(s->len, idx);
        }
        Str *one = str_slice(s, idx, 1);
        v_drop(base); v_drop(raw);
        return v_ptr_val(one, T_STR);
    }
    if (base.tag != T_LIST) {
        v_drop(raw);
        panic("expected a `list`, found `%s`", type_name(base));
    }
    List *l = (List *)base.u.p;
    if (idx < 0 || idx >= l->len) {
        v_drop(base); v_drop(raw);
        panic_index(l->len, idx);
    }
    r = v_keep_r(l->items[idx]);
    v_drop(base); v_drop(raw);
    return r;
}

static Val eval_bin(NNode *node, Env *env) {
    const char *op = node->s1;
    if (strcmp(op, "and") == 0) {
        if (!truthy(eval(node->x, env))) return v_bool(0);
        return v_bool(truthy(eval(node->y, env)));
    }
    if (strcmp(op, "or") == 0) {
        if (truthy(eval(node->x, env))) return v_bool(1);
        return v_bool(truthy(eval(node->y, env)));
    }
    Val l = eval(node->x, env);
    Val r = eval(node->y, env);
    Val out = VNIL;
    if (strcmp(op, "+") == 0) {
        if (l.tag == T_STR && r.tag == T_STR) {
            Str *s = str_concat((Str *)l.u.p, (Str *)r.u.p);
            v_drop(l); v_drop(r);
            return v_ptr_val(s, T_STR);
        }
        if (l.tag == T_PTR && r.tag == T_INT) {
            MPtr *p = ptr_make(((MPtr *)l.u.p)->slots, ((MPtr *)l.u.p)->len,
                               ((MPtr *)l.u.p)->off + r.u.i, ((MPtr *)l.u.p)->owner);
            v_drop(l); v_drop(r);
            return v_ptr_val(p, T_PTR);
        }
        if (l.tag == T_FLOAT && r.tag == T_FLOAT) {
            out = v_float(l.u.f + r.u.f);
            v_drop(l); v_drop(r);
            return out;
        }
        if (l.tag == T_INT && r.tag == T_INT) {
            out = v_int(wrap64((uint64_t)l.u.i + (uint64_t)r.u.i));
            v_drop(l); v_drop(r);
            return out;
        }
        v_drop(l); v_drop(r);
        panic("cannot apply operator `+` to types `%s` and `%s`",
              type_name(l), type_name(r));
    }
    if (strcmp(op, "-") == 0 && l.tag == T_PTR && r.tag == T_INT) {
        MPtr *p = ptr_make(((MPtr *)l.u.p)->slots, ((MPtr *)l.u.p)->len,
                           ((MPtr *)l.u.p)->off - r.u.i, ((MPtr *)l.u.p)->owner);
        v_drop(l); v_drop(r);
        return v_ptr_val(p, T_PTR);
    }
    if (strcmp(op, "-") == 0 || strcmp(op, "*") == 0 ||
        strcmp(op, "/") == 0 || strcmp(op, "%") == 0) {
        if (l.tag == T_FLOAT && r.tag == T_FLOAT) {
            double d;
            if (strcmp(op, "-") == 0) d = l.u.f - r.u.f;
            else if (strcmp(op, "*") == 0) d = l.u.f * r.u.f;
            else if (strcmp(op, "/") == 0) d = l.u.f / r.u.f;
            else d = fmod(l.u.f, r.u.f);
            v_drop(l); v_drop(r);
            return v_float(d);
        }
        if (l.tag != T_INT || r.tag != T_INT) {
            v_drop(l); v_drop(r);
            panic("cannot apply operator `%s` to types `%s` and `%s`",
                  op, type_name(l), type_name(r));
        }
        int64_t li = l.u.i, ri = r.u.i;
        if (strcmp(op, "-") == 0) out = v_int(wrap64((uint64_t)li - (uint64_t)ri));
        else if (strcmp(op, "*") == 0) out = v_int(wrap64((uint64_t)li * (uint64_t)ri));
        else if (strcmp(op, "/") == 0) {
            if (ri == 0) {
                v_drop(l); v_drop(r);
                panic("attempt to divide by zero");
            }
            int64_t q = (li == I64_MIN && ri == -1)
                      ? I64_MIN
                      : (int64_t)((uint64_t)((li < 0 ? -(uint64_t)li : (uint64_t)li)) /
                                  (uint64_t)(ri < 0 ? -(uint64_t)ri : (uint64_t)ri));
            if ((li < 0) != (ri < 0)) q = wrap64((uint64_t)0 - (uint64_t)q);
            out = v_int(q);
        } else {
            if (ri == 0) {
                v_drop(l); v_drop(r);
                panic("attempt to calculate the remainder with a divisor of zero");
            }
            int64_t m = (li == I64_MIN && ri == -1)
                      ? 0
                      : (int64_t)((uint64_t)((li < 0 ? -(uint64_t)li : (uint64_t)li)) %
                                  (uint64_t)(ri < 0 ? -(uint64_t)ri : (uint64_t)ri));
            if (li < 0 && m != 0) m = -m;
            out = v_int(m);
        }
        v_drop(l); v_drop(r);
        return out;
    }
    if (strcmp(op, "==") == 0) {
        out = v_bool(ml_eq(l, r));
        v_drop(l); v_drop(r);
        return out;
    }
    if (strcmp(op, "!=") == 0) {
        out = v_bool(!ml_eq(l, r));
        v_drop(l); v_drop(r);
        return out;
    }
    if (strcmp(op, "<") == 0 || strcmp(op, "<=") == 0 ||
        strcmp(op, ">") == 0 || strcmp(op, ">=") == 0) {
        int ok = (l.tag == T_INT && r.tag == T_INT) ||
                 (l.tag == T_FLOAT && r.tag == T_FLOAT) ||
                 (l.tag == T_STR && r.tag == T_STR);
        if (!ok) {
            v_drop(l); v_drop(r);
            panic("cannot compare `%s` with `%s`", type_name(l), type_name(r));
        }
        int b;
        if (l.tag == T_STR) b = str_cmp((Str *)l.u.p, (Str *)r.u.p);
        else if (l.tag == T_INT) b = l.u.i < r.u.i ? -1 : l.u.i > r.u.i ? 1 : 0;
        else b = l.u.f < r.u.f ? -1 : l.u.f > r.u.f ? 1 : 0;
        if (strcmp(op, "<") == 0) out = v_bool(b < 0);
        else if (strcmp(op, "<=") == 0) out = v_bool(b <= 0);
        else if (strcmp(op, ">") == 0) out = v_bool(b > 0);
        else out = v_bool(b >= 0);
        v_drop(l); v_drop(r);
        return out;
    }
    v_drop(l); v_drop(r);
    panic("interpreter error: unknown operator '%s'", op);
    return VNIL;
}

/* ---- function invocation ---- */

static Val call_fn(Val fval, Val base, Val *args, int64_t nargs, const char *what) {
    if (fval.tag == T_EXTERN) {
        NNode *def = (NNode *)fval.u.p;
        fatal_code(1, "error: extern function `%s` is not available in the "
                     "stage0 bootstrap interpreter (use the native toolchain "
                     "or the Python reference interpreter)", def->s1);
        return VNIL;
    }
    Fn *fn = (Fn *)fval.u.p;
    NNode *def = fn->def;
    int64_t nparams = def->nps;
    int64_t poff = base.tag == T_NIL ? 0 : 1;
    int64_t nrest = nparams - poff;
    const char *kind = base.tag == T_NIL ? "function" : "method";
    if (nargs != nrest) {
        panic("%s `%s` takes %d argument(s) but %d were given",
              kind, what, (int)nrest, (int)nargs);
    }
    Env *fenv = env_new(fn->env);
    if (base.tag != T_NIL)
        env_bind(fenv, def->ps[0]->s1, v_keep_r(base));   /* base borrowed */
    for (int64_t i = 0; i < nrest; i++)
        env_bind(fenv, def->ps[poff + i]->s1, v_keep_r(args[i]));
    Frame fr;
    fr.down = g_frames;
    g_frames = &fr;
    if (setjmp(fr.jb)) {
        Val r = g_err_val;
        g_err_val = VNIL;
        g_frames = fr.down;
        env_free(fenv);
        return r;
    }
    Ctl ctl = exec_block(def->xs, def->nx, fenv);
    g_frames = fr.down;
    env_free(fenv);
    if (ctl.kind == CTL_RETURN) return ctl.val;
    if (ctl.kind == CTL_BREAK)
        raise_kind(EK_BREAK, strdup("`break` outside of a loop"));
    if (ctl.kind == CTL_CONTINUE)
        raise_kind(EK_CONTINUE, strdup("`continue` outside of a loop"));
    return VNIL;
}

static Val eval_call(NNode *node, Env *env) {
    NNode *fn = node->x;
    if (fn->tag == NT_FIELD)
        return eval_method(node, env);
    if (fn->tag != NT_VAR) {
        int64_t nargs = 0;
        Val *args = eval_args(node, env, &nargs);
        Val f = eval(fn, env);
        if (f.tag != T_FN && f.tag != T_EXTERN) {
            v_drop(f);
            free_args(args, nargs);
            panic("cannot call a non-function value");
        }
        Val r = call_fn(f, VNIL, args, nargs, "<expr>");
        v_drop(f);
        free_args(args, nargs);
        return r;
    }
    const char *name = fn->s1;
    int64_t nargs = 0;
    Val *args = eval_args(node, env, &nargs);
    BiFn b = builtin_lookup(name);
    if (b) {
        Val r = b(args, nargs);
        free_args(args, nargs);
        return r;
    }
    Val *fv = NULL;
    for (Env *scope = env; scope; scope = scope->parent) {
        fv = nm_get(&scope->vars, name);
        if (fv) break;
    }
    Val f = fv ? v_keep_r(*fv) : VNIL;
    if ((strcmp(name, "Ok") == 0 || strcmp(name, "Err") == 0) &&
            f.tag == T_NIL) {
        if (nargs != 1) {
            free_args(args, nargs);
            panic("constructor `Result.%s` takes 1 argument but %d were given",
                  name, (int)nargs);
        }
        MStruct *st = enum_construct(g_result_edef,
                                     strcmp(name, "Ok") == 0 ? 0 : 1, args, nargs);
        free_args(args, nargs);
        return v_ptr_val(st, T_STRUCT);
    }
    if (f.tag == T_EXTERN) {
        Val r = call_fn(f, VNIL, args, nargs, name);
        v_drop(f);
        free_args(args, nargs);
        return r;
    }
    if (f.tag != T_FN) {
        v_drop(f);
        free_args(args, nargs);
        panic("undefined function '%s'", name);
    }
    int64_t nparams = ((Fn *)f.u.p)->def->nps;
    if (nargs != nparams) {
        v_drop(f);
        free_args(args, nargs);
        panic("function '%s' takes %d argument(s) but %d were given",
              name, (int)nparams, (int)nargs);
    }
    Val r = call_fn(f, VNIL, args, nargs, name);
    v_drop(f);
    free_args(args, nargs);
    return r;
}

static Val eval_method(NNode *node, Env *env) {
    NNode *fnode = node->x;
    Val base = eval(fnode->x, env);
    const char *mname = fnode->s1;
    int64_t nargs = 0;
    Val *args = eval_args(node, env, &nargs);
    Val r = VNIL;
    if (base.tag == T_EDEF) {
        EDef *ed = (EDef *)base.u.p;
        int64_t tag = -1;
        for (int64_t i = 0; i < ed->nvariants; i++)
            if (strcmp(ed->vnames[i], mname) == 0) { tag = i; break; }
        if (tag < 0) {
            free_args(args, nargs);
            v_drop(base);
            panic("no variant `%s` in enum `%s`", mname, ed->name);
        }
        MStruct *st = enum_construct(ed, tag, args, nargs);
        free_args(args, nargs);
        v_drop(base);
        return v_ptr_val(st, T_STRUCT);
    }
    if (base.tag == T_STR) {
        r = str_method_val((Str *)base.u.p, mname, args, nargs);
    } else if (base.tag == T_DICT) {
        r = dict_method_val((Dict *)base.u.p, mname, args, nargs);
    } else if (base.tag == T_MODULE) {
        Module *m = (Module *)base.u.p;
        Val *mv = nm_get(m->members, mname);
        if (!mv) {
            free_args(args, nargs);
            v_drop(base);
            panic("no member `%s` in module `%s`", mname, m->name);
        }
        Val mem = v_keep_r(*mv);
        if (mem.tag == T_MODULE) {
            v_drop(mem);
            free_args(args, nargs);
            v_drop(base);
            panic("module `%s` is not callable", ((Module *)mem.u.p)->name);
        }
        if (mem.tag != T_FN && mem.tag != T_EXTERN) {
            v_drop(mem);
            free_args(args, nargs);
            v_drop(base);
            panic("member `%s` of module `%s` is not a function", mname, m->name);
        }
        r = call_fn(mem, VNIL, args, nargs, mname);
        v_drop(mem);
    } else if (base.tag != T_STRUCT) {
        free_args(args, nargs);
        v_drop(base);
        panic("no method `%s` on type `%s`", mname, type_name(base));
    } else {
        MStruct *st = (MStruct *)base.u.p;
        Val *mv = nm_get(&st->sd->methods, mname);
        if (!mv) {
            free_args(args, nargs);
            v_drop(base);
            panic("no method `%s` on struct `%s`", mname, st->sd->name);
        }
        Val m = v_keep_r(*mv);
        int64_t nparams = ((Fn *)m.u.p)->def->nps;
        if (nparams == 0) {
            v_drop(m);
            free_args(args, nargs);
            v_drop(base);
            panic("method `%s` has no `self` parameter", mname);
        }
        r = call_fn(m, base, args, nargs, mname);
        v_drop(m);
    }
    free_args(args, nargs);
    v_drop(base);
    return r;
}

/* ---- statements ---- */

static void exec_assign(NNode *node, Env *env) {
    NNode *target = node->x;
    if (target->tag == NT_VAR) {
        const char *name = target->s1;
        for (Env *scope = env; scope; scope = scope->parent) {
            Val *slot = nm_get(&scope->vars, name);
            if (slot) {
                Val nv = eval(node->y, env);
                slot_set(slot, nv);   /* takes ownership of nv */
                return;
            }
        }
        panic("undefined variable '%s'", name);
    }
    if (target->tag == NT_FIELD) {
        Val base = eval(target->x, env);
        Val val = eval(node->y, env);
        if (base.tag != T_STRUCT) {
            v_drop(base); v_drop(val);
            panic("no field `%s` on type `%s`", target->s1, type_name(base));
        }
        MStruct *st = (MStruct *)base.u.p;
        int64_t idx = sdef_field_index(st->sd, target->s1);
        if (idx < 0 || idx >= st->nslots) {
            v_drop(base); v_drop(val);
            panic("no field `%s` on type `%s`", target->s1, st->sd->name);
        }
        slot_set(&st->slots[idx], val);
        v_drop(base);
        return;
    }
    /* index assignment */
    Val base = eval(target->x, env);
    Val raw = eval(target->y, env);
    Val val = eval(node->y, env);
    if (base.tag == T_DICT) {
        Dict *d = (Dict *)base.u.p;
        if (raw.tag != T_INT && raw.tag != T_STR) {
            v_drop(base); v_drop(raw); v_drop(val);
            panic("dict key must be `str` or `int`, found `%s`", type_name(raw));
        }
        dict_put(d, raw, val);   /* takes ownership of both */
        v_drop(base);
        return;
    }
    int64_t idx = require_index(raw);
    if (base.tag == T_PTR) {
        MPtr *p = (MPtr *)base.u.p;
        ptr_alive(p);
        int64_t pos = p->off + idx;
        if (pos < 0 || pos >= p->len) {
            v_drop(base); v_drop(raw); v_drop(val);
            panic_index(p->len, pos);
        }
        slot_set(&p->slots->v[pos], val);
        v_drop(base); v_drop(raw);
        return;
    }
    if (base.tag == T_NIL) {
        v_drop(base); v_drop(raw); v_drop(val);
        panic("null pointer access");
    }
    if (base.tag == T_STR) {
        v_drop(base); v_drop(raw); v_drop(val);
        panic("strings are immutable: cannot assign to a string index");
    }
    if (base.tag != T_LIST) {
        v_drop(raw); v_drop(val);
        panic("expected a `list`, found `%s`", type_name(base));
    }
    List *l = (List *)base.u.p;
    if (idx < 0 || idx >= l->len) {
        v_drop(base); v_drop(raw); v_drop(val);
        panic_index(l->len, idx);
    }
    slot_set(&l->items[idx], val);
    v_drop(base); v_drop(raw);
}

static Ctl exec_block(NNode **stmts, int64_t n, Env *env) {
    for (int64_t i = 0; i < n; i++) {
        Ctl c = exec_stmt(stmts[i], env);
        if (c.kind != CTL_NONE) return c;
    }
    Ctl none = { CTL_NONE, VNIL };
    return none;
}

static int try_match(NNode *pat, Val value, NameMap *binds, Env *env);

static int try_match(NNode *pat, Val value, NameMap *binds, Env *env) {
    const char *kind = pat->s1;
    if (strcmp(kind, "wild") == 0) return 1;
    if (strcmp(kind, "bind") == 0) {
        nm_put(binds, pat->s2, v_keep_r(value));
        return 1;
    }
    if (strcmp(kind, "lit") == 0) {
        Val lit = eval(pat->x, env);
        int eq = ml_eq(value, lit);
        v_drop(lit);
        return eq;
    }
    /* variant */
    const char *ename = pat->s2;
    const char *vname = pat->s3;
    if (value.tag != T_STRUCT || !((MStruct *)value.u.p)->sd->is_enum)
        return 0;
    MStruct *st = (MStruct *)value.u.p;
    if (ename[0] != 0 && strcmp(st->sd->name, ename) != 0) return 0;
    int64_t tag = st->slots[0].u.i;
    if (strcmp(st->sd->vnames[tag], vname) != 0) return 0;
    for (int64_t i = 0; i < pat->nx; i++) {
        if (i >= st->sd->varities[tag]) break;
        if (!try_match(pat->xs[i], st->slots[1 + i], binds, env)) return 0;
    }
    return 1;
}

/* moves all bindings from src into dst (ownership transfers) */
static void nm_take_all(NameMap *src, Env *dst) {
    NIter it = nm_iter(src);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) nm_put(&dst->vars, k, v);
    nm_free_entries(src);
    free(src->tab);
    src->tab = NULL;
    src->cap = src->n = 0;
}

static void nm_drop_all(NameMap *m) {
    NIter it = nm_iter(m);
    const char *k;
    Val v;
    while (nm_next(&it, &k, &v)) v_drop(v);
    nm_free_entries(m);
    free(m->tab);
    m->tab = NULL;
    m->cap = m->n = 0;
}

static void exec_for(NNode *node, Env *env, Ctl *out) {
    Val it = eval(node->x, env);
    Ctl none = { CTL_NONE, VNIL };
    enum { ITER_RANGE, ITER_STR, ITER_DICT, ITER_LIST } mode;
    Range *rg = NULL;
    Str *ss = NULL;
    Dict *dd = NULL;
    List *ll = NULL;
    if (it.tag == T_RANGE) { mode = ITER_RANGE; rg = (Range *)it.u.p; }
    else if (it.tag == T_STR) { mode = ITER_STR; ss = (Str *)it.u.p; }
    else if (it.tag == T_DICT) {
        mode = ITER_DICT;
        dd = (Dict *)it.u.p;
    } else {
        require_list(it);
        mode = ITER_LIST;
        ll = (List *)it.u.p;
    }
    if (mode == ITER_RANGE) {
        int64_t cur = rg->start;
        int64_t step = rg->step;
        while (step > 0 ? cur < rg->stop : cur > rg->stop) {
            Env *benv = env_new(env);
            env_bind(benv, node->s1, v_int(cur));
            Ctl c = exec_block(node->xs, node->nx, benv);
            env_free(benv);
            if (c.kind == CTL_RETURN) { *out = c; return; }
            if (c.kind == CTL_BREAK) break;
            if (step > 0 && cur > I64_MAX - step) break;
            if (step < 0 && cur < I64_MIN - step) break;
            cur += step;
        }
        *out = none;
        return;
    }
    if (mode == ITER_STR) {
        for (int64_t i = 0; i < ss->len; i++) {
            Str *one = str_slice(ss, i, 1);
            Env *benv = env_new(env);
            env_bind(benv, node->s1, v_ptr_val(one, T_STR));
            Ctl c = exec_block(node->xs, node->nx, benv);
            env_free(benv);
            if (c.kind == CTL_RETURN) { *out = c; return; }
            if (c.kind == CTL_BREAK) break;
        }
        *out = none;
        return;
    }
    if (mode == ITER_DICT) {
        /* snapshot of the live keys, in insertion order */
        int64_t nk = 0;
        Val *keys = xmalloc((size_t)(dd->len ? dd->len : 1) * sizeof(Val));
        for (int64_t i = 0; i < dd->len; i++)
            if (dd->ents[i].k.tag != -1)
                keys[nk++] = v_keep_r(dd->ents[i].k);
        int64_t consumed = 0;   /* keys moved into per-iteration envs */
        for (int64_t i = 0; i < nk; i++) {
            Env *benv = env_new(env);
            env_bind(benv, node->s1, keys[i]);   /* moves the kept key */
            consumed = i + 1;
            Ctl c = exec_block(node->xs, node->nx, benv);
            env_free(benv);
            if (c.kind == CTL_RETURN) { *out = c; break; }
            if (c.kind == CTL_BREAK) break;
        }
        for (int64_t q = consumed; q < nk; q++) v_drop(keys[q]);
        free(keys);
        *out = none;
        return;
    }
    /* list iteration: live, like the reference */
    int64_t i = 0;
    while (i < ll->len) {
        Env *benv = env_new(env);
        env_bind(benv, node->s1, v_keep_r(ll->items[i]));
        Ctl c = exec_block(node->xs, node->nx, benv);
        env_free(benv);
        if (c.kind == CTL_RETURN) { *out = c; return; }
        if (c.kind == CTL_BREAK) break;
        i++;
    }
    *out = none;
}

static Ctl exec_stmt(NNode *node, Env *env) {
    Ctl none = { CTL_NONE, VNIL };
    switch (node->tag) {
    case NT_EXPR: {
        Val v = eval(node->x, env);
        v_drop(v);
        return none;
    }
    case NT_LET: {
        Val v = eval(node->x, env);
        env_bind(env, node->s1, v);   /* takes ownership */
        return none;
    }
    case NT_ASSIGN:
        exec_assign(node, env);
        return none;
    case NT_RETURN: {
        Ctl c = { CTL_RETURN, node->x ? eval(node->x, env) : VNIL };
        return c;
    }
    case NT_IF: {
        for (int64_t i = 0; i < node->nx; i++) {
            Val cv = eval(node->xs[i]->x, env);
            int t = truthy(cv);
            v_drop(cv);
            if (t) {
                Env *benv = env_new(env);
                Ctl c = exec_block(node->xs[i]->xs, node->xs[i]->nx, benv);
                env_free(benv);
                return c;
            }
        }
        if (node->ys) {
            Env *benv = env_new(env);
            Ctl c = exec_block(node->ys, node->nys, benv);
            env_free(benv);
            return c;
        }
        return none;
    }
    case NT_WHILE: {
        while (1) {
            Val cv = eval(node->x, env);
            int t = truthy(cv);
            v_drop(cv);
            if (!t) break;
            Env *benv = env_new(env);
            Ctl c = exec_block(node->xs, node->nx, benv);
            env_free(benv);
            if (c.kind == CTL_RETURN) return c;
            if (c.kind == CTL_BREAK) break;
        }
        return none;
    }
    case NT_FOR: {
        Ctl c;
        exec_for(node, env, &c);
        return c;
    }
    case NT_UNSAFE: {
        Env *benv = env_new(env);
        Ctl c = exec_block(node->xs, node->nx, benv);
        env_free(benv);
        return c;
    }
    case NT_IMPORT: {
        Module *leaf = NULL;
        Module *top = load_path(node->s1, g_cur_dir[g_cur_dir_n - 1],
                                node->line, node->col, &leaf);
        if (node->b1) {
            env_bind(env, node->s2, v_ptr_val(leaf, T_MODULE));
        } else {
            const char *first = node->s1;
            const char *dot = strchr(node->s1, '.');
            char buf[256];
            if (dot) {
                size_t fl = (size_t)(dot - node->s1);
                if (fl > 250) fl = 250;
                memcpy(buf, node->s1, fl);
                buf[fl] = 0;
                first = intern(buf);
            }
            env_bind(env, first, v_ptr_val(top, T_MODULE));
        }
        return none;
    }
    case NT_FROM: {
        Module *leaf = NULL;
        load_path(node->s1, g_cur_dir[g_cur_dir_n - 1], node->line, node->col, &leaf);
        char *mdir = dirname_of(leaf->path);
        for (int64_t i = 0; i < node->nps; i++) {
            NNode *pair = node->ps[i];
            const char *name = pair->s1;
            const char *alias = pair->s2;
            const char *bind_as = alias ? alias : name;
            Val *mv = nm_get(leaf->members, name);
            if (mv) {
                env_bind(env, bind_as, v_keep_r(*mv));
                continue;
            }
            char *sub_file = path_join(mdir, name);
            size_t sfl = strlen(sub_file);
            char *sub_pkg = xmalloc(sfl + 32);
            snprintf(sub_pkg, sfl + 32, "%s/__init__.mnd", sub_file);
            if (is_file(sub_file) || is_file(sub_pkg) || is_dir(sub_file)) {
                const char *dotted2 = scompose("%s.%s", node->s1, name);
                Module *sub = NULL;
                load_path(dotted2, g_cur_dir[g_cur_dir_n - 1],
                          node->line, node->col, &sub);
                nm_put(leaf->members, name, v_ptr_val(sub, T_MODULE));
                env_bind(env, bind_as, v_ptr_val(sub, T_MODULE));
                continue;
            }
            Val *ev = nm_get(&g_enums, name);
            if (ev) {
                env_bind(env, bind_as, v_keep_r(*ev));
                continue;
            }
            if (!nm_get(&g_structs, name)) {
                compile_error_at(g_cur_file, node->line, node->col,
                                 "cannot import name `%s` from module `%s`",
                                 name, node->s1);
            }
            if (alias && strcmp(alias, name) != 0) {
                Val *sv = nm_get(&g_structs, name);
                nm_put(&g_structs, alias, v_keep_r(*sv));
            }
        }
        free(mdir);
        return none;
    }
    case NT_MATCH: {
        Val subj = eval(node->x, env);
        for (int64_t i = 0; i < node->nx; i++) {
            NNode *c = node->xs[i];
            NameMap binds;
            nm_init(&binds);
            if (try_match(c->x, subj, &binds, env)) {
                Env *fenv = env_new(env);
                nm_take_all(&binds, fenv);
                Ctl r = exec_block(c->xs, c->nx, fenv);
                env_free(fenv);
                v_drop(subj);
                return r;
            }
            nm_drop_all(&binds);
        }
        v_drop(subj);
        panic("match: no arm matched the value");
        return none;
    }
    case NT_BREAK: {
        Ctl c = { CTL_BREAK, VNIL };
        return c;
    }
    case NT_CONTINUE: {
        Ctl c = { CTL_CONTINUE, VNIL };
        return c;
    }
    }
    panic("interpreter error: unknown statement '%d'", node->tag);
    return none;
}

/* ---- expression dispatch ---- */

static Val eval(NNode *node, Env *env) {
    switch (node->tag) {
    case NT_QUESTION: {
        Val v = eval(node->x, env);
        if (v.tag == T_STRUCT) {
            MStruct *st = (MStruct *)v.u.p;
            if (st->sd->is_enum && strcmp(st->sd->name, "Result") == 0) {
                if (st->slots[0].u.i == 1) {
                    g_err_val = v;   /* owns the Err payload now */
                    if (!g_frames)
                        fatal_code(1, "error: `?` used outside of a function call");
                    longjmp(g_frames->jb, 1);
                }
                Val r = v_keep_r(st->slots[1]);
                v_drop(v);
                return r;
            }
        }
        v_drop(v);
        panic("operand of `?` is not a `Result` value");
        return VNIL;
    }
    case NT_FNEXPR: {
        Env *root = env;
        while (root->parent) root = root->parent;
        Env *env2 = env_new(root);
        NameMap bound, out;
        nm_init(&bound);
        nm_init(&out);
        for (int64_t i = 0; i < node->nps; i++)
            nm_put(&bound, node->ps[i]->s1, v_int(1));
        need_stmts(node->xs, node->nx, &bound, &out);
        NIter it = nm_iter(&out);
        const char *k;
        Val v;
        while (nm_next(&it, &k, &v)) {
            for (Env *scope = env; scope && scope != root; scope = scope->parent) {
                Val *sv = nm_get(&scope->vars, k);
                if (sv) {
                    nm_put(&env2->vars, k, v_keep_r(*sv));
                    break;
                }
            }
        }
        nm_free_entries(&bound);
        free(bound.tab);
        nm_free_entries(&out);
        free(out.tab);
        Fn *fn = xmalloc(sizeof(Fn));
        fn->rc = 1;
        fn->def = node;
        fn->env = env2;
        return v_ptr_val(fn, T_FN);
    }
    case NT_NUM:
        return v_int(node->i1);
    case NT_FNUM:
        return v_float(node->f1);
    case NT_STR:
        return v_keep_r(v_ptr_val((Str *)(intptr_t)node->i1, T_STR));
    case NT_BOOL:
        return v_bool(node->b1);
    case NT_NIL:
        return VNIL;
    case NT_VAR: {
        const char *name = node->s1;
        for (Env *scope = env; scope; scope = scope->parent) {
            Val *sv = nm_get(&scope->vars, name);
            if (sv) return v_keep_r(*sv);
        }
        panic("undefined variable '%s'", name);
        return VNIL;
    }
    case NT_LIST: {
        List *l = list_new(node->nx);
        for (int64_t i = 0; i < node->nx; i++)
            list_push(l, eval(node->xs[i], env));   /* moves each +1 */
        return v_ptr_val(l, T_LIST);
    }
    case NT_DICT: {
        Dict *d = dict_new(node->nps);
        for (int64_t i = 0; i < node->nps; i++) {
            Val k = eval(node->ps[i]->x, env);
            Val v = eval(node->ps[i]->y, env);
            dict_put(d, k, v);   /* takes ownership of both */
        }
        return v_ptr_val(d, T_DICT);
    }
    case NT_SLIT:
        return eval_slit(node, env);
    case NT_FIELD:
        return eval_field(node, env);
    case NT_CALL:
        return eval_call(node, env);
    case NT_INDEX:
        return eval_index(node, env);
    case NT_BIN:
        return eval_bin(node, env);
    case NT_UN: {
        Val v = eval(node->x, env);
        if (strcmp(node->s1, "-") == 0) {
            if (v.tag == T_FLOAT) {
                double d = -v.u.f;
                v_drop(v);
                return v_float(d);
            }
            if (v.tag != T_INT) {
                v_drop(v);
                panic("cannot apply unary `-` to type `%s`", type_name(v));
            }
            int64_t r = wrap64((uint64_t)0 - (uint64_t)v.u.i);
            v_drop(v);
            return v_int(r);
        }
        int t = truthy(v);
        v_drop(v);
        return v_bool(!t);
    }
    }
    panic("interpreter error: unknown expression '%d'", node->tag);
    return VNIL;
}

/* ------------------------------------------------------------------ */
/* builtins                                                             */
/* ------------------------------------------------------------------ */

static void m_arity(Val *args, int64_t n, int64_t want, const char *name) {
    if (n != want)
        panic("%s() takes exactly %d argument%s but %d were given",
              name, (int)want, want == 1 ? "" : "s", (int)n);
}

static Val bi_print(Val *args, int64_t n) {
    if (n != 1)
        panic("print() takes exactly 1 argument but %d were given", (int)n);
    Str *s = format_value(args[0], 0);
    char *u8 = str_to_utf8(s, NULL);
    fputs(u8, stdout);
    fputc('\n', stdout);
    free(u8);
    v_drop(v_ptr_val(s, T_STR));
    return VNIL;
}

static Val bi_eprint(Val *args, int64_t n) {
    if (n != 1)
        panic("eprint() takes exactly 1 argument but %d were given", (int)n);
    Str *s = format_value(args[0], 0);
    char *u8 = str_to_utf8(s, NULL);
    fputs(u8, stderr);
    fputc('\n', stderr);
    free(u8);
    v_drop(v_ptr_val(s, T_STR));
    return VNIL;
}

static Val bi_len(Val *args, int64_t n) {
    if (n != 1)
        panic("len() takes exactly 1 argument but %d were given", (int)n);
    Val v = args[0];
    if (v.tag == T_STR) return v_int(((Str *)v.u.p)->len);
    if (v.tag == T_LIST) return v_int(((List *)v.u.p)->len);
    if (v.tag == T_DICT) return v_int(dict_live_len((Dict *)v.u.p));
    panic("expected `str`, a list or a dict in len(), found `%s`", type_name(v));
    return VNIL;
}

static Val bi_str(Val *args, int64_t n) {
    if (n != 1)
        panic("str() takes exactly 1 argument but %d were given", (int)n);
    return v_ptr_val(format_value(args[0], 0), T_STR);
}

static Val bi_int(Val *args, int64_t n) {
    if (n != 1)
        panic("int() takes exactly 1 argument but %d were given", (int)n);
    Val v = args[0];
    if (v.tag == T_INT) return v_int(v.u.i);
    if (v.tag == T_FLOAT) {
        double f = v.u.f;
        if (f != f)
            panic("cannot convert `nan` to `int`");
        if (f >= 9223372036854775808.0 || f < -9223372036854775808.0)
            panic("number too large to fit in target type");
        return v_int((int64_t)f);   /* trunc toward zero */
    }
    if (v.tag == T_STR) {
        Str *s = (Str *)v.u.p;
        char *u8 = str_to_utf8(s, NULL);
        const char *p = u8;
        int neg = 0;
        if (*p == '+' || *p == '-') {
            neg = *p == '-';
            p++;
        }
        if (*p == 0) {
            free(u8);
            panic("cannot parse integer from empty string");
        }
        uint64_t cap = neg ? 0x8000000000000000ULL : 0x7fffffffffffffffULL;
        uint64_t acc = 0;
        for (const char *q = p; *q; q++) {
            if (*q < '0' || *q > '9') {
                free(u8);
                panic("invalid digit found in string");
            }
            uint64_t d = (uint64_t)(*q - '0');
            if (acc > (cap - d) / 10) {
                free(u8);
                panic("number too large to fit in target type");
            }
            acc = acc * 10 + d;
        }
        free(u8);
        int64_t r = neg ? wrap64((uint64_t)0 - acc) : (int64_t)acc;
        return v_int(r);
    }
    panic("expected `str` or `int` in int(), found `%s`", type_name(v));
    return VNIL;
}

static Val bi_chr(Val *args, int64_t n) {
    if (n != 1)
        panic("chr() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_INT)
        panic("expected `int` in chr(), found `%s`", type_name(args[0]));
    int64_t v = args[0].u.i;
    if (v < 0 || v > 0x10FFFF || (v >= 0xD800 && v <= 0xDFFF))
        panic("invalid code point in chr(): %d", (int)v);
    Str *s = str_new(1);
    s->data[0] = (uint32_t)v;
    return v_ptr_val(s, T_STR);
}

static Val bi_ord(Val *args, int64_t n) {
    if (n != 1)
        panic("ord() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("expected `str` in ord(), found `%s`", type_name(args[0]));
    Str *s = (Str *)args[0].u.p;
    if (s->len != 1)
        panic("expected a single-character string in ord()");
    return v_int(s->data[0]);
}

static Val bi_f64(Val *args, int64_t n) {
    if (n != 1)
        panic("f64() takes exactly 1 argument but %d were given", (int)n);
    Val v = args[0];
    if (v.tag == T_FLOAT) return v_float(v.u.f);
    if (v.tag == T_INT) return v_float((double)v.u.i);
    if (v.tag == T_STR) return v_float(parse_f64_str((Str *)v.u.p));
    panic("expected `str`, `int` or `f64` in f64(), found `%s`", type_name(v));
    return VNIL;
}

static Val bi_abs(Val *args, int64_t n) {
    if (n != 1)
        panic("abs() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag == T_INT) {
        int64_t v = args[0].u.i;
        return v_int(v < 0 ? wrap64((uint64_t)0 - (uint64_t)v) : v);
    }
    if (args[0].tag == T_FLOAT) return v_float(fabs(args[0].u.f));
    panic("expected `int` or `f64` in abs(), found `%s`", type_name(args[0]));
    return VNIL;
}

static Val bi_sqrt(Val *args, int64_t n) {
    if (n != 1)
        panic("sqrt() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_FLOAT)
        panic("expected `f64` in sqrt(), found `%s`", type_name(args[0]));
    double v = args[0].u.f;
    if (v < 0.0) return v_float((double)NAN);
    return v_float(sqrt(v));
}

static Val bi_floor(Val *args, int64_t n) {
    if (n != 1)
        panic("floor() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_FLOAT)
        panic("expected `f64` in floor(), found `%s`", type_name(args[0]));
    return v_float(floor(args[0].u.f));
}

static Val bi_ceil(Val *args, int64_t n) {
    if (n != 1)
        panic("ceil() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_FLOAT)
        panic("expected `f64` in ceil(), found `%s`", type_name(args[0]));
    return v_float(ceil(args[0].u.f));
}

static Val bi_round(Val *args, int64_t n) {
    if (n != 1)
        panic("round() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_FLOAT)
        panic("expected `f64` in round(), found `%s`", type_name(args[0]));
    return v_float(round(args[0].u.f));   /* C round(): half away from zero */
}

static Val bi_pow(Val *args, int64_t n) {
    if (n != 2)
        panic("pow() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_FLOAT || args[1].tag != T_FLOAT)
        panic("pow() expects two `f64` arguments, found `%s` and `%s`",
              type_name(args[0]), type_name(args[1]));
    return v_float(pow(args[0].u.f, args[1].u.f));
}

static Val bi_push(Val *args, int64_t n) {
    if (n != 2)
        panic("push() takes exactly 2 arguments but %d were given", (int)n);
    require_list(args[0]);
    list_push_keep((List *)args[0].u.p, args[1]);
    return v_keep_r(args[0]);
}

static Val bi_pop(Val *args, int64_t n) {
    if (n != 1)
        panic("pop() takes exactly 1 argument but %d were given", (int)n);
    require_list(args[0]);
    List *l = (List *)args[0].u.p;
    if (l->len == 0)
        panic("pop from an empty list");
    return l->items[--l->len];   /* ownership moves to the caller */
}

static Val bi_split(Val *args, int64_t n) {
    if (n != 2)
        panic("split() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_STR || args[1].tag != T_STR)
        panic("split() expects two `str` arguments");
    Str *s = (Str *)args[0].u.p;
    Str *sep = (Str *)args[1].u.p;
    if (sep->len == 0)
        panic("split() separator must not be empty");
    List *out = list_new(8);
    int64_t start = 0;
    while (1) {
        int64_t pos = str_find_from(s, sep, start);
        if (pos < 0) break;
        list_push(out, v_ptr_val(str_slice(s, start, pos - start), T_STR));
        start = pos + sep->len;
    }
    list_push(out, v_ptr_val(str_slice(s, start, s->len - start), T_STR));
    return v_ptr_val(out, T_LIST);
}

static Val bi_substr(Val *args, int64_t n) {
    if (n != 3)
        panic("substr() takes exactly 3 arguments but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("substr() expects a `str`, found `%s`", type_name(args[0]));
    if (args[1].tag != T_INT || args[2].tag != T_INT)
        panic("substr() expects `int` offsets");
    Str *s = (Str *)args[0].u.p;
    int64_t start = args[1].u.i, ln = args[2].u.i;
    if (start < 0) start = 0;
    if (ln < 0) ln = 0;
    if (start > s->len)
        return v_ptr_val(str_new(0), T_STR);
    return v_ptr_val(str_slice(s, start, ln), T_STR);
}

static Val bi_read_file(Val *args, int64_t n) {
    if (n != 1)
        panic("read_file() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("read_file() expects a `str` path");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    int64_t sz = 0;
    char *bytes = read_file_bytes(p, &sz);
    Str *s = NULL;
    if (!bytes || !(s = str_from_utf8(bytes, sz)))
        fatal_code(1, "error: cannot read file '%s'", p);
    free(bytes);
    free(p);
    return v_ptr_val(s, T_STR);
}

static Val bi_file_exists(Val *args, int64_t n) {
    if (n != 1)
        panic("file_exists() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("file_exists() expects a `str` path");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    int r = is_file(p);
    free(p);
    return v_bool(r);
}

static Val bi_dir_exists(Val *args, int64_t n) {
    if (n != 1)
        panic("dir_exists() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("dir_exists() expects a `str` path");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    int r = is_dir(p);
    free(p);
    return v_bool(r);
}

static Val bi_write_file(Val *args, int64_t n) {
    if (n != 2)
        panic("write_file() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_STR || args[1].tag != T_STR)
        panic("write_file() expects two `str` arguments");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    int64_t dn = 0;
    char *data = str_to_utf8((Str *)args[1].u.p, &dn);
    FILE *f = fopen(p, "wb");
    if (!f || fwrite(data, 1, (size_t)dn, f) != (size_t)dn || fclose(f) != 0)
        fatal_code(1, "error: cannot write file '%s'", p);
    free(p);
    free(data);
    return VNIL;
}

static Val bi_args(Val *args, int64_t n) {
    (void)args;
    (void)n;
    List *l = list_new(g_argv->len);
    for (int64_t i = 0; i < g_argv->len; i++)
        list_push(l, v_keep_r(g_argv->items[i]));
    return v_ptr_val(l, T_LIST);
}

static Val bi_fatal(Val *args, int64_t n) {
    if (n != 1)
        panic("fatal() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("fatal() expects a `str` message");
    char *m = str_to_utf8((Str *)args[0].u.p, NULL);
    g_err.code = 1;
    raise_kind(EK_FATAL, m);
    return VNIL;
}

static Val bi_exit(Val *args, int64_t n) {
    if (n != 1)
        panic("exit() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_INT)
        panic("exit() expects an `int` code");
    g_err.code = (int)args[0].u.i;
    raise_kind(EK_FATAL, NULL);
    return VNIL;
}

static Val bi_range(Val *args, int64_t n) {
    if (n < 1 || n > 3)
        panic("range() takes 1 to 3 arguments but %d were given", (int)n);
    for (int64_t i = 0; i < n; i++)
        if (args[i].tag != T_INT)
            panic("range() expects `int` arguments, found `%s`", type_name(args[i]));
    if (n == 3 && args[2].u.i == 0)
        panic("range() arg 3 must not be zero");
    Range *r = xmalloc(sizeof(Range));
    r->rc = 1;
    if (n == 1) { r->start = 0; r->stop = args[0].u.i; r->step = 1; }
    else if (n == 2) { r->start = args[0].u.i; r->stop = args[1].u.i; r->step = 1; }
    else { r->start = args[0].u.i; r->stop = args[1].u.i; r->step = args[2].u.i; }
    return v_ptr_val(r, T_RANGE);
}

static Val bi_map(Val *args, int64_t n) {
    if (n != 2)
        panic("map() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_LIST)
        panic("map() expects a `list` as its first argument, found `%s`",
              type_name(args[0]));
    if (args[1].tag != T_FN && args[1].tag != T_EXTERN)
        panic("map() expects a function as its second argument, found `%s`",
              type_name(args[1]));
    List *l = (List *)args[0].u.p;
    List *out = list_new(l->len);
    for (int64_t i = 0; i < l->len; i++) {
        Val one = v_keep_r(l->items[i]);
        Val r = call_fn(args[1], VNIL, &one, 1, "map");
        v_drop(one);
        list_push(out, r);
    }
    return v_ptr_val(out, T_LIST);
}

static Val bi_filter(Val *args, int64_t n) {
    if (n != 2)
        panic("filter() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_LIST)
        panic("filter() expects a `list` as its first argument, found `%s`",
              type_name(args[0]));
    if (args[1].tag != T_FN && args[1].tag != T_EXTERN)
        panic("filter() expects a function as its second argument, found `%s`",
              type_name(args[1]));
    List *l = (List *)args[0].u.p;
    List *out = list_new(l->len);
    for (int64_t i = 0; i < l->len; i++) {
        Val one = v_keep_r(l->items[i]);
        Val r = call_fn(args[1], VNIL, &one, 1, "filter");
        v_drop(one);
        if (r.tag != T_BOOL) {
            v_drop(r);
            v_drop(v_ptr_val(out, T_LIST));
            panic("filter() predicate must return `bool`, found `%s`",
                  type_name(r));
        }
        if (r.u.b) list_push_keep(out, l->items[i]);
        v_drop(r);
    }
    return v_ptr_val(out, T_LIST);
}

/* stable merge sort with the reference's key order */
static int sort_cmp(Val a, Val b) {
    int af = a.tag == T_BOOL && !a.u.b;
    int at = a.tag == T_BOOL && a.u.b;
    int bf = b.tag == T_BOOL && !b.u.b;
    int bt = b.tag == T_BOOL && b.u.b;
    if (af != bf) return af > bf ? -1 : 1;
    if (at != bt) return at > bt ? -1 : 1;
    if (a.tag == T_BOOL && b.tag == T_BOOL) return 0;
    if (a.tag == T_INT && b.tag == T_INT)
        return a.u.i < b.u.i ? -1 : a.u.i > b.u.i ? 1 : 0;
    if (a.tag == T_FLOAT && b.tag == T_FLOAT)
        return a.u.f < b.u.f ? -1 : a.u.f > b.u.f ? 1 : 0;
    if (a.tag == T_INT && b.tag == T_FLOAT) {
        long double x = (long double)a.u.i;
        return x < b.u.f ? -1 : x > b.u.f ? 1 : 0;
    }
    if (a.tag == T_FLOAT && b.tag == T_INT) {
        long double y = (long double)b.u.i;
        return a.u.f < y ? -1 : a.u.f > y ? 1 : 0;
    }
    if (a.tag == T_STR && b.tag == T_STR)
        return str_cmp((Str *)a.u.p, (Str *)b.u.p);
    panic("sort(): cannot compare `%s` and `%s`", type_name(a), type_name(b));
    return 0;
}

static void sort_rec(Val *a, Val *tmp, int64_t lo, int64_t hi) {
    if (hi - lo < 2) return;
    int64_t mid = (lo + hi) / 2;
    sort_rec(a, tmp, lo, mid);
    sort_rec(a, tmp, mid, hi);
    int64_t i = lo, j = mid, k = lo;
    while (i < mid && j < hi) {
        if (sort_cmp(a[j], a[i]) < 0) tmp[k++] = a[j++];   /* right smaller -> take right first (stability) */
        else tmp[k++] = a[i++];
    }
    while (i < mid) tmp[k++] = a[i++];
    while (j < hi) tmp[k++] = a[j++];
    for (int64_t q = lo; q < hi; q++) a[q] = tmp[q];
}

static Val bi_sort(Val *args, int64_t n) {
    if (n != 1)
        panic("sort() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_LIST)
        panic("sort() expects a `list`, found `%s`", type_name(args[0]));
    List *l = (List *)args[0].u.p;
    for (int64_t i = 0; i < l->len; i++)
        if (l->items[i].tag == T_LIST || l->items[i].tag == T_DICT)
            panic("sort() cannot order `%s` values", type_name(l->items[i]));
    List *out = list_new(l->len);
    for (int64_t i = 0; i < l->len; i++)
        list_push(out, v_keep_r(l->items[i]));
    if (out->len > 1) {
        Val *tmp = xmalloc((size_t)out->len * sizeof(Val));
        sort_rec(out->items, tmp, 0, out->len);
        free(tmp);
    }
    return v_ptr_val(out, T_LIST);
}

static Val bi_write_stdout(Val *args, int64_t n) {
    if (n != 1)
        panic("write_stdout() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("write_stdout() expects a str");
    int64_t dn = 0;
    char *u8 = str_to_utf8((Str *)args[0].u.p, &dn);
    fwrite(u8, 1, (size_t)dn, stdout);
    fflush(stdout);
    free(u8);
    return VNIL;
}

static Val bi_read_chunk(Val *args, int64_t n) {
    if (n != 1)
        panic("read_chunk() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_INT)
        panic("read_chunk() expects an int length");
    int64_t v = args[0].u.i;
    if (v < 0)
        panic("read_chunk() expects a non-negative length");
    if (v == 0)
        return v_ptr_val(str_new(0), T_STR);
    char *buf = xmalloc((size_t)v);
    size_t rd = fread(buf, 1, (size_t)v, stdin);
    if (rd == 0) {
        free(buf);
        return v_ptr_val(str_new(0), T_STR);
    }
    Str *s = str_from_utf8(buf, (int64_t)rd);
    free(buf);
    return v_ptr_val(s, T_STR);
}

static int cmp_cstr(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

static Val bi_list_dir(Val *args, int64_t n) {
    if (n != 1)
        panic("list_dir() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("list_dir expects a str");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    DIR *d = opendir(p);
    if (!d) {
        free(p);
        panic("list_dir: cannot open directory `%s`",
              str_to_utf8((Str *)args[0].u.p, NULL));
    }
    List *out = list_new(16);
    char **names = NULL;
    int64_t nn = 0, ncap = 0;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (nn == ncap) {
            ncap = ncap ? ncap * 2 : 16;
            names = xrealloc(names, (size_t)ncap * sizeof(char *));
        }
        names[nn++] = strdup(de->d_name);
    }
    closedir(d);
    free(p);
    qsort(names, (size_t)nn, sizeof(char *), cmp_cstr);
    for (int64_t i = 0; i < nn; i++) {
        list_push(out, v_ptr_val(str_from_c(names[i]), T_STR));
        free(names[i]);
    }
    free(names);
    return v_ptr_val(out, T_LIST);
}

static Val bi_file_size(Val *args, int64_t n) {
    if (n != 1)
        panic("file_size() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("file_size expects a str");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    struct stat st;
    int64_t r = stat(p, &st) == 0 ? (int64_t)st.st_size : -1;
    free(p);
    return v_int(r);
}

static Val bi_rename_file(Val *args, int64_t n) {
    if (n != 2 || args[0].tag != T_STR || args[1].tag != T_STR)
        panic("rename_file expects two str paths");
    char *a = str_to_utf8((Str *)args[0].u.p, NULL);
    char *b = str_to_utf8((Str *)args[1].u.p, NULL);
    int r = rename(a, b) == 0;
    free(a);
    free(b);
    return v_bool(r);
}

static Val bi_remove_file(Val *args, int64_t n) {
    if (n != 1)
        panic("remove_file() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("remove_file expects a str path");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    int r = remove(p) == 0;   /* drops files and empty directories alike */
    free(p);
    return v_bool(r);
}

static Val bi_env_get(Val *args, int64_t n) {
    if (n != 1)
        panic("env_get() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("env_get expects a str");
    char *p = str_to_utf8((Str *)args[0].u.p, NULL);
    const char *v = getenv(p);
    free(p);
    return v_ptr_val(str_from_c(v ? v : ""), T_STR);
}

static Val bi_env_set(Val *args, int64_t n) {
    if (n != 2 || args[0].tag != T_STR || args[1].tag != T_STR)
        panic("env_set expects two strings");
    char *k = str_to_utf8((Str *)args[0].u.p, NULL);
    char *v = str_to_utf8((Str *)args[1].u.p, NULL);
    setenv(k, v, 1);
    free(k);
    free(v);
    return VNIL;
}

static Val bi_exec(Val *args, int64_t n) {
    if (n != 1)
        panic("exec() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_LIST)
        panic("exec expects a non-empty list of strings");
    List *l = (List *)args[0].u.p;
    if (l->len == 0)
        panic("exec expects a non-empty list of strings");
    char **argv = xmalloc((size_t)(l->len + 1) * sizeof(char *));
    for (int64_t i = 0; i < l->len; i++)
        argv[i] = str_to_utf8((Str *)l->items[i].u.p, NULL);
    argv[l->len] = NULL;
    fflush(stdout);
    fflush(stderr);
    pid_t pid = fork();
    if (pid == 0) {
        execvp(argv[0], argv);
        _exit(127);
    }
    int status = 0;
    waitpid(pid, &status, 0);
    int rc = WIFEXITED(status) ? WEXITSTATUS(status) : 1;
    for (int64_t i = 0; i < l->len; i++) free(argv[i]);
    free(argv);
    return v_int(rc);
}

static Val bi_exec_capture(Val *args, int64_t n) {
    if (n != 1)
        panic("exec_capture() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_LIST)
        panic("exec_capture expects a non-empty list of strings");
    List *l = (List *)args[0].u.p;
    if (l->len == 0)
        panic("exec_capture expects a non-empty list of strings");
    char **argv = xmalloc((size_t)(l->len + 1) * sizeof(char *));
    for (int64_t i = 0; i < l->len; i++)
        argv[i] = str_to_utf8((Str *)l->items[i].u.p, NULL);
    argv[l->len] = NULL;
    int fds[2];
    if (pipe(fds) != 0) {
        for (int64_t i = 0; i < l->len; i++) free(argv[i]);
        free(argv);
        panic("exec_capture: pipe failed");
    }
    fflush(stdout);
    fflush(stderr);
    pid_t pid = fork();
    if (pid == 0) {
        close(fds[0]);
        dup2(fds[1], 1);
        close(fds[1]);
        execvp(argv[0], argv);
        _exit(127);
    }
    close(fds[1]);
    size_t cap = 4096, len = 0;
    char *buf = xmalloc(cap);
    ssize_t rd;
    while ((rd = read(fds[0], buf + len, cap - len)) > 0) {
        len += (size_t)rd;
        if (len == cap) {
            cap *= 2;
            buf = xrealloc(buf, cap);
        }
    }
    close(fds[0]);
    int status = 0;
    waitpid(pid, &status, 0);
    for (int64_t i = 0; i < l->len; i++) free(argv[i]);
    free(argv);
    /* turn the captured bytes into a str up to the first NUL; invalid
     * UTF-8 decodes with U+FFFD like the reference */
    char *nul = memchr(buf, 0, len);
    size_t use = nul ? (size_t)(nul - buf) : len;
    Str *s = str_from_utf8(buf, (int64_t)use);
    free(buf);
    return v_ptr_val(s, T_STR);
}

static Val bi_now_millis(Val *args, int64_t n) {
    (void)args; (void)n;
    return v_int((int64_t)(time(NULL) * 1000));
}

static Val bi_mono_millis(Val *args, int64_t n) {
    (void)args; (void)n;
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return v_int((int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000));
}

static Val bi_bytes_new(Val *args, int64_t n) {
    if (n != 2 || args[0].tag != T_INT || args[1].tag != T_INT)
        panic("bytes_new() expects two ints");
    int64_t ln = args[0].u.i, fill = args[1].u.i;
    if (ln < 0)
        panic("bytes length must not be negative");
    if (fill < 0 || fill > 255)
        panic("byte value must be in 0..255");
    Bytes *b = xmalloc(sizeof(Bytes));
    b->rc = 1;
    b->len = ln;
    b->data = ln ? xmalloc((size_t)ln) : NULL;
    memset(b->data, (int)fill, (size_t)ln);
    return v_ptr_val(b, T_BYTES);
}

static Bytes *bytes_arg(Val v, const char *who) {
    if (v.tag != T_BYTES)
        panic("%s expects bytes", who);
    return (Bytes *)v.u.p;
}

static Val bi_bytes_len(Val *args, int64_t n) {
    if (n != 1)
        panic("bytes_len() takes exactly 1 argument but %d were given", (int)n);
    return v_int(bytes_arg(args[0], "bytes_len")->len);
}

static Val bi_bytes_get(Val *args, int64_t n) {
    if (n != 2)
        panic("bytes_get() expects two arguments");
    Bytes *b = bytes_arg(args[0], "bytes_get");
    if (args[1].tag != T_INT)
        panic("bytes_get() expects an int index");
    int64_t i = args[1].u.i;
    if (i < 0 || i >= b->len)
        panic("index out of bounds: the len is %lld but the index is %lld",
              (long long)b->len, (long long)i);
    return v_int(b->data[i]);
}

static Val bi_bytes_set(Val *args, int64_t n) {
    if (n != 3)
        panic("bytes_set() expects three arguments");
    Bytes *b = bytes_arg(args[0], "bytes_set");
    if (args[1].tag != T_INT || args[2].tag != T_INT)
        panic("bytes_set() expects int index and value");
    int64_t i = args[1].u.i, val = args[2].u.i;
    if (i < 0 || i >= b->len)
        panic("index out of bounds: the len is %lld but the index is %lld",
              (long long)b->len, (long long)i);
    if (val < 0 || val > 255)
        panic("byte value must be in 0..255");
    b->data[i] = (unsigned char)val;
    return VNIL;
}

static Val bi_str_to_bytes(Val *args, int64_t n) {
    if (n != 1)
        panic("str_to_bytes() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_STR)
        panic("str_to_bytes expects a str");
    int64_t dn = 0;
    char *u8 = str_to_utf8((Str *)args[0].u.p, &dn);
    Bytes *b = xmalloc(sizeof(Bytes));
    b->rc = 1;
    b->len = dn;
    b->data = (unsigned char *)u8;
    return v_ptr_val(b, T_BYTES);
}

static Val bi_bytes_to_str(Val *args, int64_t n) {
    if (n != 1)
        panic("bytes_to_str() takes exactly 1 argument but %d were given", (int)n);
    Bytes *b = bytes_arg(args[0], "bytes_to_str");
    Str *s = str_from_utf8((const char *)b->data, b->len);
    return v_ptr_val(s, T_STR);
}

/* the concurrency and FFI layer lives in the native toolchain */
static Val bi_no_threads(Val *args, int64_t n) {
    (void)args; (void)n;
    fatal_code(1, "error: threads are not available in the stage0 bootstrap "
                 "interpreter (spawn/join/Mutex/Atomic live in the native "
                 "toolchain; run via bin/mandela or MANDALA_BOOTSTRAP=1)");
    return VNIL;
}

/* ---- string / dict methods ---- */

static Val bi_alloc(Val *args, int64_t n) {
    if (n != 2)
        panic("alloc() takes exactly 2 arguments but %d were given", (int)n);
    if (args[0].tag != T_INT)
        panic("alloc() expects an `int` length, found `%s`", type_name(args[0]));
    if (args[0].u.i < 0)
        panic("ptr length must not be negative");
    SlotArr *sa = slotarr_new(args[0].u.i, args[1]);
    MPtr *p = ptr_make(sa, args[0].u.i, 0, NULL);
    slotarr_drop(sa);
    return v_ptr_val(p, T_PTR);
}

static Val bi_arena_new(Val *args, int64_t n) {
    if (n != 0)
        panic("arena_new() takes exactly 0 arguments but %d were given", (int)n);
    Arena *a = xmalloc(sizeof(Arena));
    a->rc = 1;
    a->freed = 0;
    a->total = 0;
    return v_ptr_val(a, T_ARENA);
}

static Val bi_arena_alloc(Val *args, int64_t n) {
    if (n != 3)
        panic("arena_alloc() takes exactly 3 arguments but %d were given", (int)n);
    if (args[0].tag != T_ARENA)
        panic("arena_alloc() expects an `Arena`, found `%s`", type_name(args[0]));
    if (args[1].tag != T_INT)
        panic("arena_alloc() expects an `int` length, found `%s`", type_name(args[1]));
    Arena *a = (Arena *)args[0].u.p;
    if (a->freed)
        panic("use of a freed arena");
    if (args[1].u.i < 0)
        panic("ptr length must not be negative");
    a->total += args[1].u.i * 16;
    SlotArr *sa = slotarr_new(args[1].u.i, args[2]);
    MPtr *p = ptr_make(sa, args[1].u.i, 0, a);
    slotarr_drop(sa);
    return v_ptr_val(p, T_PTR);
}

static Val bi_arena_free(Val *args, int64_t n) {
    if (n != 1)
        panic("arena_free() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag != T_ARENA)
        panic("arena_free() expects an `Arena`, found `%s`", type_name(args[0]));
    Arena *a = (Arena *)args[0].u.p;
    if (a->freed)
        panic("double free of an arena");
    a->freed = 1;
    return v_int(a->total);
}

static Val bi_ptr_len(Val *args, int64_t n) {
    if (n != 1)
        panic("ptr_len() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag == T_PTR) {
        MPtr *p = (MPtr *)args[0].u.p;
        ptr_alive(p);
        return v_int(p->len);
    }
    if (args[0].tag == T_NIL)
        panic("null pointer access");
    panic("expected a `ptr` in `ptr_len`, found `%s`", type_name(args[0]));
    return VNIL;
}

static Val bi_is_null(Val *args, int64_t n) {
    if (n != 1)
        panic("is_null() takes exactly 1 argument but %d were given", (int)n);
    if (args[0].tag == T_NIL) return v_bool(1);
    if (args[0].tag == T_PTR) return v_bool(0);
    panic("expected a `ptr` in `is_null`, found `%s`", type_name(args[0]));
    return VNIL;
}

static Val str_method_val(Str *s, const char *name, Val *args, int64_t n) {
    if (strcmp(name, "upper") == 0) {
        m_arity(args, n, 0, "upper");
        Str *r = str_new(s->len);
        for (int64_t i = 0; i < s->len; i++)
            r->data[i] = s->data[i] < 128 ? (uint32_t)toupper((int)s->data[i]) : s->data[i];
        return v_ptr_val(r, T_STR);
    }
    if (strcmp(name, "lower") == 0) {
        m_arity(args, n, 0, "lower");
        Str *r = str_new(s->len);
        for (int64_t i = 0; i < s->len; i++)
            r->data[i] = s->data[i] < 128 ? (uint32_t)tolower((int)s->data[i]) : s->data[i];
        return v_ptr_val(r, T_STR);
    }
    if (strcmp(name, "trim") == 0) {
        m_arity(args, n, 0, "trim");
        int64_t lo = 0, hi = s->len;
        while (lo < hi && strchr(" \t\n\r\v\f", (char)s->data[lo]) &&
               s->data[lo] < 128) lo++;
        while (hi > lo && strchr(" \t\n\r\v\f", (char)s->data[hi - 1]) &&
               s->data[hi - 1] < 128) hi--;
        return v_ptr_val(str_slice(s, lo, hi - lo), T_STR);
    }
    if (strcmp(name, "split") == 0) {
        Val tmp[2] = { v_keep_r(v_ptr_val(s, T_STR)), VNIL };
        for (int64_t i = 0; i < n; i++) tmp[i + 1] = args[i];
        Val r = bi_split(tmp, n + 1);
        v_drop(tmp[0]);
        return r;
    }
    if (strcmp(name, "contains") == 0) {
        m_arity(args, n, 1, "contains");
        if (args[0].tag != T_STR)
            panic("contains() expects a `str` argument");
        return v_bool(str_find_from(s, (Str *)args[0].u.p, 0) >= 0);
    }
    if (strcmp(name, "starts_with") == 0) {
        m_arity(args, n, 1, "starts_with");
        if (args[0].tag != T_STR)
            panic("starts_with() expects a `str` argument");
        Str *w = (Str *)args[0].u.p;
        if (w->len > s->len) return v_bool(0);
        return v_bool(w->len == 0 ||
                      memcmp(s->data, w->data, (size_t)w->len * sizeof(uint32_t)) == 0);
    }
    if (strcmp(name, "ends_with") == 0) {
        m_arity(args, n, 1, "ends_with");
        if (args[0].tag != T_STR)
            panic("ends_with() expects a `str` argument");
        Str *w = (Str *)args[0].u.p;
        if (w->len > s->len) return v_bool(0);
        return v_bool(w->len == 0 ||
                      memcmp(s->data + s->len - w->len, w->data,
                             (size_t)w->len * sizeof(uint32_t)) == 0);
    }
    if (strcmp(name, "replace") == 0) {
        m_arity(args, n, 2, "replace");
        if (args[0].tag != T_STR || args[1].tag != T_STR)
            panic("replace() expects two `str` arguments");
        Str *old = (Str *)args[0].u.p, *nw = (Str *)args[1].u.p;
        if (old->len == 0)
            panic("replace() old must not be empty");
        List *parts = list_new(8);
        int64_t start = 0;
        while (1) {
            int64_t pos = str_find_from(s, old, start);
            if (pos < 0) break;
            list_push(parts, v_ptr_val(str_slice(s, start, pos - start), T_STR));
            start = pos + old->len;
        }
        list_push(parts, v_ptr_val(str_slice(s, start, s->len - start), T_STR));
        Str *acc = str_new(0);
        for (int64_t i = 0; i < parts->len; i++) {
            Str *piece = (Str *)parts->items[i].u.p;
            Str *merged = str_concat(acc, piece);
            v_drop(v_ptr_val(acc, T_STR));
            acc = merged;
            if (i + 1 < parts->len) {
                merged = str_concat(acc, nw);
                v_drop(v_ptr_val(acc, T_STR));
                acc = merged;
            }
        }
        for (int64_t i = 0; i < parts->len; i++) v_drop(parts->items[i]);
        free(parts->items);
        free(parts);
        return v_ptr_val(acc, T_STR);
    }
    if (strcmp(name, "find") == 0) {
        m_arity(args, n, 1, "find");
        if (args[0].tag != T_STR)
            panic("find() expects a `str` argument");
        return v_int(str_find_from(s, (Str *)args[0].u.p, 0));
    }
    if (strcmp(name, "find_from") == 0) {
        m_arity(args, n, 2, "find_from");
        if (args[0].tag != T_STR || args[1].tag != T_INT)
            panic("find_from() expects a `str` and an `int` argument");
        int64_t start = args[1].u.i;
        if (start < 0) start = 0;
        if (start > s->len) return v_int(-1);
        return v_int(str_find_from(s, (Str *)args[0].u.p, start));
    }
    if (strcmp(name, "substr") == 0) {
        Val tmp[3] = { v_keep_r(v_ptr_val(s, T_STR)), VNIL, VNIL };
        for (int64_t i = 0; i < n; i++) tmp[i + 1] = args[i];
        Val r = bi_substr(tmp, n + 1);
        v_drop(tmp[0]);
        return r;
    }
    if (strcmp(name, "repeat") == 0) {
        m_arity(args, n, 1, "repeat");
        if (args[0].tag != T_INT)
            panic("repeat() expects an `int` argument, found `%s`",
                  type_name(args[0]));
        int64_t cnt = args[0].u.i;
        if (cnt <= 0) return v_ptr_val(str_new(0), T_STR);
        Str *r = str_new(s->len * cnt);
        for (int64_t i = 0; i < cnt; i++)
            memcpy(r->data + i * s->len, s->data, (size_t)s->len * sizeof(uint32_t));
        return v_ptr_val(r, T_STR);
    }
    if (strcmp(name, "chars") == 0) {
        m_arity(args, n, 0, "chars");
        List *out = list_new(s->len);
        for (int64_t i = 0; i < s->len; i++) {
            Str *one = str_new(1);
            one->data[0] = s->data[i];
            list_push(out, v_ptr_val(one, T_STR));
        }
        return v_ptr_val(out, T_LIST);
    }
    panic("no method `%s` on type `str`", name);
    return VNIL;
}

static Val dict_method_val(Dict *d, const char *name, Val *args, int64_t n) {
    if (strcmp(name, "keys") == 0) {
        m_arity(args, n, 0, "keys");
        List *out = list_new(dict_live_len(d));
        for (int64_t i = 0; i < d->len; i++)
            if (d->ents[i].k.tag != -1)
                list_push(out, v_keep_r(d->ents[i].k));
        return v_ptr_val(out, T_LIST);
    }
    if (strcmp(name, "values") == 0) {
        m_arity(args, n, 0, "values");
        List *out = list_new(dict_live_len(d));
        for (int64_t i = 0; i < d->len; i++)
            if (d->ents[i].k.tag != -1)
                list_push(out, v_keep_r(d->ents[i].v));
        return v_ptr_val(out, T_LIST);
    }
    if (strcmp(name, "has") == 0) {
        m_arity(args, n, 1, "has");
        if (args[0].tag != T_INT && args[0].tag != T_STR)
            panic("dict key must be `str` or `int`, found `%s`", type_name(args[0]));
        return v_bool(dict_find(d, args[0]) >= 0);
    }
    if (strcmp(name, "remove") == 0) {
        m_arity(args, n, 1, "remove");
        if (args[0].tag != T_INT && args[0].tag != T_STR)
            panic("dict key must be `str` or `int`, found `%s`", type_name(args[0]));
        return v_bool(dict_remove(d, args[0]));
    }
    panic("no method `%s` on type `dict`", name);
    return VNIL;
}

/* ---- builtin registry ---- */

static struct { const char *name; BiFn fn; } BUILTINS[] = {
    { "print", bi_print }, { "eprint", bi_eprint }, { "len", bi_len },
    { "str", bi_str }, { "int", bi_int }, { "f64", bi_f64 },
    { "chr", bi_chr }, { "ord", bi_ord },
    { "push", bi_push }, { "pop", bi_pop },
    { "split", bi_split }, { "substr", bi_substr },
    { "read_file", bi_read_file }, { "file_exists", bi_file_exists },
    { "dir_exists", bi_dir_exists }, { "write_file", bi_write_file },
    { "args", bi_args }, { "fatal", bi_fatal }, { "exit", bi_exit },
    { "range", bi_range },
    { "alloc", bi_alloc }, { "arena_new", bi_arena_new },
    { "arena_alloc", bi_arena_alloc }, { "arena_free", bi_arena_free },
    { "ptr_len", bi_ptr_len }, { "is_null", bi_is_null },
    { "abs", bi_abs }, { "sqrt", bi_sqrt }, { "floor", bi_floor },
    { "ceil", bi_ceil }, { "round", bi_round }, { "pow", bi_pow },
    { "map", bi_map }, { "filter", bi_filter }, { "sort", bi_sort },
    { "spawn", bi_no_threads }, { "join", bi_no_threads },
    { "mutex_new", bi_no_threads }, { "mutex_lock", bi_no_threads },
    { "mutex_unlock", bi_no_threads },
    { "atomic_new", bi_no_threads }, { "atomic_add", bi_no_threads },
    { "atomic_get", bi_no_threads }, { "atomic_set", bi_no_threads },
    { "now_millis", bi_now_millis }, { "mono_millis", bi_mono_millis },
    { "env_get", bi_env_get }, { "env_set", bi_env_set },
    { "exec", bi_exec }, { "exec_capture", bi_exec_capture },
    { "list_dir", bi_list_dir }, { "file_size", bi_file_size },
    { "rename_file", bi_rename_file }, { "remove_file", bi_remove_file },
    { "bytes_new", bi_bytes_new }, { "bytes_len", bi_bytes_len },
    { "bytes_get", bi_bytes_get }, { "bytes_set", bi_bytes_set },
    { "str_to_bytes", bi_str_to_bytes }, { "bytes_to_str", bi_bytes_to_str },
    { "read_chunk", bi_read_chunk }, { "write_stdout", bi_write_stdout },
};

static BiFn builtin_lookup(const char *name) {
    for (size_t i = 0; i < sizeof(BUILTINS) / sizeof(BUILTINS[0]); i++)
        if (strcmp(BUILTINS[i].name, name) == 0) return BUILTINS[i].fn;
    return NULL;
}

/* ------------------------------------------------------------------ */
/* entry                                                                */
/* ------------------------------------------------------------------ */

static void init_state(void) {
    nm_init(&g_modules);
    nm_init(&g_structs);
    nm_init(&g_enums);
    g_genv = env_new(NULL);
    g_argv = list_new(8);
    /* the built-in Result enum: Ok/Err with one payload each */
    SDef *rsd = xmalloc(sizeof(SDef));
    memset(rsd, 0, sizeof(SDef));
    rsd->is_enum = 1;
    rsd->name = intern("Result");
    rsd->nfields = 2;
    rsd->fields = xmalloc(2 * sizeof(SField));
    rsd->fields[0].name = intern("tag");
    rsd->fields[0].type = intern("int");
    rsd->fields[1].name = intern("p0");
    rsd->fields[1].type = intern("");
    nm_init(&rsd->methods);
    rsd->vnames = xmalloc(2 * sizeof(char *));
    rsd->varities = xmalloc(2 * sizeof(int));
    rsd->vnames[0] = intern("Ok");
    rsd->vnames[1] = intern("Err");
    rsd->varities[0] = rsd->varities[1] = 1;
    rsd->nvariants = 2;
    g_result_edef = xmalloc(sizeof(EDef));
    g_result_edef->name = intern("Result");
    g_result_edef->vnames = rsd->vnames;
    g_result_edef->varities = rsd->varities;
    g_result_edef->nvariants = 2;
    g_result_edef->sd = rsd;
}

static void run_files(char **files, int64_t nfiles, char **rest, int64_t nrest) {
    if (nfiles != 1)
        fatal_code(1, "error: expected a single entry file; other modules are "
                     "pulled in with `import`");
    for (int64_t i = 0; i < nrest; i++)
        list_push(g_argv, v_ptr_val(str_from_c(rest[i]), T_STR));
    char *abs = abspath_of(files[0]);
    g_entry_dir = dirname_of(abs);
    dirs_push(&g_cur_dir, &g_cur_dir_n, &g_cur_dir_cap, strdup(g_entry_dir));
    load_unit("", files[0], 1, 1, g_genv);
    g_cur_file = files[0];
}

static int main_work(int argc, char **argv) {
    char **volatile files = NULL;
    volatile int64_t nfiles = 0;
    char **volatile rest = NULL;
    volatile int64_t nrest = 0;
    int split_seen = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--") == 0) {
            split_seen = 1;
            continue;
        }
        if (split_seen) {
            rest = xrealloc(rest, (size_t)(nrest + 1) * sizeof(char *));
            rest[nrest++] = argv[i];
        } else {
            files = xrealloc(files, (size_t)(nfiles + 1) * sizeof(char *));
            files[nfiles++] = argv[i];
        }
    }
    if (nfiles == 0) {
        fprintf(stderr, "usage: stage0 <script.mnd> [-- args]\n");
        return 2;
    }
    if (setjmp(g_top) == 0) {
        run_files((char **)files, nfiles, (char **)rest, nrest);
        return 0;
    }
    switch (g_err.kind) {
    case EK_FATAL:
        if (g_err.msg && g_err.msg[0])
            fprintf(stderr, "%s\n", g_err.msg);
        return g_err.code;
    case EK_PANIC:
        fprintf(stderr, "panic: %s\n", g_err.msg ? g_err.msg : "");
        return 101;
    case EK_COMPILE:
        fprintf(stderr, "error: %s\n  --> %s:%lld:%lld\n",
                g_err.cmsg, g_err.cfile,
                (long long)g_err.cline, (long long)g_err.ccol);
        return 1;
    case EK_BREAK:
        fprintf(stderr, "error: `break` outside of a loop\n");
        return 1;
    case EK_CONTINUE:
        fprintf(stderr, "error: `continue` outside of a loop\n");
        return 1;
    }
    return 1;
}

struct WorkerArg {
    int argc;
    char **argv;
    int code;
};

static void *worker(void *argp) {
    struct WorkerArg *wa = (struct WorkerArg *)argp;
    wa->code = main_work(wa->argc, wa->argv);
    return NULL;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOFBF, 1 << 20);
    signal(SIGPIPE, SIG_IGN);
    init_state();
    /* deep interpreter recursion mirrors the reference's 512 MB stack */
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    size_t stack = 256UL * 1024 * 1024;
    pthread_attr_setstacksize(&attr, stack);
    struct WorkerArg wa = { argc, argv, 1 };
    pthread_t th;
    if (pthread_create(&th, &attr, worker, &wa) != 0) {
        wa.code = main_work(argc, argv);
    } else {
        pthread_join(th, NULL);
    }
    int rc = wa.code;
    fflush(stdout);
    if (ferror(stdout)) rc = 0;   /* a closed pipe ends quietly, like the reference */
    return rc;
}

/* [END] */
