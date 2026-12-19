<div align="center">

<img src="assets/mandela.jpg" width="180" alt="Mandela">

# Mandela

**Simple syntax · Strict typing · Native code**

English | [Русский](README.md)

[![License: GPL v3](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![Stage](https://img.shields.io/badge/stage-v1.34%20layout-orange.svg)]()
[![Tests](https://img.shields.io/badge/tests-451%20passing-brightgreen.svg)](tests/run_tests.sh)

</div>

---

Mandela is a general-purpose programming language. A concise, indentation-based
syntax: no braces, no semicolons, programs read like pseudocode. Strict static
typing with type inference, immutability by default. Detailed compiler
diagnostics catch mistakes before the program runs. And `mandela build` turns a
program into a native executable — machine code for your platform.

## Principles

- **Simplified syntax.** Indentation-based blocks, `def`, `for x in ...`,
  `print`, `len` — minimal ceremony, maximum readability.
- **Strict typing.** The type of every variable is known before the program
  runs. No implicit conversions; `let` is immutable by default, mutation
  requires `let mut`.
- **Honest errors.** Every diagnostic carries a number (`error[E0308]`), a
  file, a line and a caret under the offending token. All errors in one pass.
- **Native result.** One `.mnd` file → check → intermediate representation →
  machine code via the system toolchain.

## Quick start

```bash
git clone https://github.com/mel0k1/mandela.git
cd mandela
./bin/mandela run examples/hello.mnd      # instant start: interpreter
./bin/mandela build examples/hello.mnd    # or a native binary right away
./hello
```

For the first run the reference interpreter is enough — it ships with the
repository. Since v1.28 `make bootstrap` and installation need no external
interpreter at all: the native seed in `bootstrap/stage0.c` compiles the
compiler itself, only a system `cc` is required. `run` and `build` go
through the self-built compiler; pure interpretation stays available
via `MANDALA_BOOTSTRAP=1`.

## Example

```mandela
# examples/fib.mnd
def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

for i in range(0, 11):
    print("fib(" + str(i) + ") = " + str(fib(i)))
```

```text
$ ./bin/mandela run examples/fib.mnd
fib(0) = 0
fib(1) = 1
...
fib(10) = 55
```

An ASCII mandelbrot fits in plain integers too — see [examples/mandel.mnd](examples/mandel.mnd),
and a floating-point version lives in [examples/mandelbrot.mnd](examples/mandelbrot.mnd).

## Structs and methods

```mandela
# examples/structs.mnd
struct Point:
    x: int
    y: int

    def dot(self, other: Point) -> int:
        return self.x * other.x + self.y * other.y

    def move_by(mut self, dx: int, dy: int):
        self.x = self.x + dx
        self.y = self.y + dy

def main():
    let mut a = Point { x: 1, y: 2 }
    let b = Point { x: 3, y: 4 }
    a.move_by(10, 20)      # ok: a is `let mut`
    print(a.dot(b))
```

A method that mutates `self` declares `mut self`; calling it on an immutable
binding is a compile-time error (`E0596`).

## Dictionaries and string methods

```mandela
# examples/dicts.mnd
let mut freq: dict[str, int] = {}
for w in "to be or not to be".split(" "):
    if freq.has(w):
        freq[w] = freq[w] + 1
    else:
        freq[w] = 1
print(freq)                       # {"to": 2, "be": 2, "or": 1, "not": 1}

print("  Hello  ".trim().upper()) # HELLO
print("mandela".replace("a", "4"))# m4ndel4
```

Dictionaries keep insertion order; keys are `str` or `int`. Dictionary methods:
`keys`, `values`, `has`, `remove`. String methods: `upper`, `lower`, `trim`,
`split`, `contains`, `starts_with`, `ends_with`, `replace`, `find`, `substr`,
`repeat`, `chars`.

## Floating point

```mandela
# examples/floats.mnd
let radius = 2.5
let pi = 3.14159
print(pi * radius * radius)      # 19.6349375

def hypot(a: f64, b: f64) -> f64:
    return sqrt(a * a + b * b)

print(hypot(3.0, 4.0))           # 5.0
print(f64(7) / 2.0)              # 3.5 — explicit int → f64 conversion
print(int(3.9))                  # 3   — truncation toward zero
print(1.0 / 0.0)                 # inf — IEEE 754, no panic
```

The `f64` type is an IEEE 754 double. `int` and `f64` never mix implicitly
(`x + n` is `error[E0369]`); conversions are explicit: `f64(x)` and `int(x)`.
Division by zero does not panic: `1.0/0.0 = inf`, `0.0/0.0 = nan`. Output uses
the shortest decimal string that round-trips: `2.0`, `0.1`,
`0.30000000000000004`, `1e+16`. Math built-ins: `abs`, `sqrt`, `floor`,
`ceil`, `round`, `pow`.

## Pointers and arenas

There is no garbage collector: bulk buffers are allocated explicitly from
arenas and released as whole regions. Every memory operation is checked at
runtime — there is no undefined behavior; a broken program fails with an
honest, deterministic panic:

```mandela
# examples/arenas.mnd
struct Vec:
    data: ptr[int]
    len: int
    cap: int

    def push(mut self, a: Arena, v: int):
        if self.len == self.cap:
            self.grow(a)              # doubling inside the same arena
        unsafe:
            self.data[self.len] = v
        self.len = self.len + 1

def main():
    let a = arena_new()
    let mut v = Vec { data: alloc(4, 0), len: 0, cap: 4 }
    for i in range(1, 21):
        v.push(a, i * i)
    unsafe:
        print(arena_free(a))          # 896: the whole region at once
```

Reading and writing through a pointer, as well as `arena_free`, are only
allowed inside an `unsafe` block (`E0133`). Out-of-bounds access, use of `nil`,
use after `arena_free` and double free are deterministic panics with exit code
101 — identical in the interpreter and in the native binary.

## The compiler catches it

`./bin/mandela check` reports mistakes before the program runs, each with a
code, a location and a caret:

```text
error[E0384]: cannot assign to `n`, as it is not declared as mutable
  --> demo.mnd:5:1
  |
5 | n = "ten"
  | ^
error[E0308]: mismatched types: expected `int`, found `str`
  --> demo.mnd:5:1
  |
5 | n = "ten"
  | ^
error[E0061]: this function takes 2 arguments but 1 arguments were supplied
  --> demo.mnd:6:11
  |
6 | print(area(2))
  |           ^
```

Diagnostics are numbered with codes: `E0061`, `E0062`, `E0063`, `E0308`,
`E0369`, `E0384`, `E0412`, `E0425`, `E0428`, `E0596`, `E0599`, `E0609` and
more. The full list lives in the [specification](spec/SPEC.md).

## Building native code

```bash
./bin/mandela build program.mnd -o program   # check → native binary
./program
./bin/mandela build program.mnd --emit c     # dump the intermediate representation
./bin/mandela build program.mnd --emit asm   # assembly listing
```

The pipeline: the checker validates types → the backend lowers the
AST to a self-contained intermediate representation — a single portable source
whose runtime is described by a handful of structs: a tagged value, a string, a
list, a struct, a dict; user structs become definition tables, methods become
plain functions. The system compiler then turns it into machine code with
`-O2`. The test suite guarantees the interpreter and the native binary print
the same output.

## Architecture

The compiler front-end (lexer, parser, type checker) lives in `src/*.mnd` and
goes through the same checks as any other Mandela code:

```text
          your .mnd code
               │
               ▼
   ┌───────────────────────────┐
   │  src/*.mnd                │  ← the Mandela compiler:
   │  lexer · parser · checker │    front-end
   └────────────┬──────────────┘
                │  error[E0308] with a caret
                ▼
        check passed?
                │
      ┌─────────┼──────────────┐
      ▼         ▼              ▼
┌────────────┐ ┌─────────────────┐ ┌────────────────────────┐
│bootstrap/  │ │ src/            │ │ bootstrap/             │
│mandela.py  │ │ codegen.mnd     │ │ stage0.c (native seed) │
│interpreter │ │ AST → code → cc │ │ compiles src itself    │
└────────────┘ └─────────────────┘ └────────────────────────┘
 run with       build and run     building the compiler
 MANDALA_       by default        without an external interpreter (v1.28)
 BOOTSTRAP=1
```

The code generator is written in Mandela and lives inside the compiler
itself (`src/codegen.mnd`): the compiler builds programs and itself into
native code, and an external interpreter takes no part in the build
pipeline.
`bootstrap/mandela.py` is the reference interpreter: every positive test
runs through it a second time, and `make reference` checks its code against
the seed's byte for byte. `bootstrap/stage0.c` (v1.28) is the native seed that
closes the build: an interpreter for the very subset of Mandela the
compiler is written in; it runs `src/main.mnd`, the compiler emits the intermediate code,
and `cc` builds the first native binary — `make bootstrap` works
without an external interpreter. The compiler then rebuilds itself,
and stage 2's code must match the seed's byte for byte (fixed point).
A fresh clone goes through the same path via `bin/mandela`: without a
binary, the wrapper builds one through the seed on first use.

## CLI

```bash
./bin/mandela run file.mnd [args...]    # build and execute; the cache makes repeats instant
./bin/mandela build file.mnd [-o out]   # check and build a native binary (cached)
./bin/mandela build file.mnd --emit c   # dump the intermediate representation (cached)
./bin/mandela build file.mnd --emit asm # assembly listing from the cached code
./bin/mandela check file.mnd            # strict check; unchanged modules come from the cache
./bin/mandela deps file.mnd             # build modules; --edges prints import edges
./bin/mandela lex file.mnd              # token dump (debug)
./bin/mandela ast file.mnd              # AST dump as s-expressions (debug)
```

## v1.34 features

- Modules and packages: `import`, `import ... as`, `from ... import ...`;
  a module is a `.mnd` file, a package is a directory with or without
  `__init__.mnd` (namespace package); namespace isolation, module execution
  on first import, cycle detection
- Static typing with inference: `let x = 5`, `let x = 2.5`, `list[int]`,
  `dict[str, int]`, `ptr[int]`, `ptr[Node]`
- Generics: `def swap[T](a: T, b: T) -> list[T]`, `struct Box[T]` with
  methods; explicit type arguments at every call site (`swap[int](1, 2)`,
  `Box[int]{val: 1}`), substitutions checked by the compiler, the runtime
  stays dynamically typed
- Functions as first-class values: `let g = add`, lambdas
  `fn(x: int) -> int: return x * 2`, closures capturing locals by value,
  functions as parameters (`fn(int) -> int`) and results, calls through any
  expression (`fns[0](10)`, `make_adder(5)(1)`)
- Pattern matching (v0.12): enums with constructor variants
  (`Shape.circle(r: f64)`), `match` with literal, variant, binding and
  wildcard patterns, static exhaustiveness checking (`E0004`)
- Unicode strings (v1.0): per-character `len`, indexing, `substr`, `find`,
  `chars` and iteration in the native runtime (`"привет"[0] == "п"`,
  `len("🌍") == 1`)
- Collections (v1.0): `map`, `filter` and `sort` over function values —
  lambdas, closures and named functions; stable sort for int/f64/str
- Error handling (v1.1): built-in `Result[T, E]` (`Ok`/`Err`) and the `?`
  operator for early error return in functions, methods and lambdas;
  `match` with bare `case Ok(v)` / `case Err(e)` patterns; panics stay for
  contract violations
- Release toolchain (v1.2): self-building as the default installation path —
  `make bootstrap` compiles `mandela-bin` from its own source and every
  front-end command runs through the native binary (checking the compiler
  with itself: ~13 s on the bootstrap interpreter vs ~0.2 s); `install.sh`
  installs the toolchain into a PREFIX and self-builds on architectures with
  no prebuilt binary; `make release` packages the release
- Code generator written in Mandela (v1.3): `src/codegen.mnd` lowers the AST
  to the intermediate code itself, with no external layer in the pipeline.
  Its output is byte-identical to the reference code generator on every
  program in the suite. `make bootstrap` is now two-stage: the reference
  engine builds the first native copy, that copy rebuilds the compiler
  without it, and stage 2's code must match stage 1 byte for byte
  (fixed point). `run` now compiles and executes
  the binary; the pure interpreter remains under `MANDALA_BOOTSTRAP=1`
- Build cache (v1.4): `run` and `build` reuse artifacts keyed by a sha256 of
  the entry file, every imported module, the compiler binary and the system
  `cc`. A repeat run of an unchanged program executes the cached binary in
  ~15 ms instead of ~2 s; editing an imported module changes the key even
  when the entry file is untouched. The cache lives under `~/.cache/mandela`
  (up to 400 entries), `MANDELA_CACHE=off` disables it, `MANDELA_DEBUG=1`
  reports hits and misses
- Incremental checking (v1.5): the checker re-checks only the modules that
  changed. A marker in the cache records a module's content together with
  every module loaded before it, so editing the entry file leaves its
  imports cached, while editing an imported module re-checks its
  dependents. Bodies of skipped functions are not re-verified, but their
  interface stays visible to dependents. Invalidation is conservative: a
  change to any earlier-loaded module re-checks everything after it.
  Warnings of skipped modules are not repeated; `MANDELA_DEBUG=1` prints
  the skip counter
- Exact invalidation (v1.6): the marker key is built from the dependency
  graph edges printed by `mandela deps --edges`. The key is a sha256 of the
  compiler binary, the module path, its own content and the content of all
  its transitive dependencies. Editing a module no longer re-checks
  unrelated neighbors: the conservative load order is replaced by the exact
  transitive closure. A marker stores the module's warnings and the checker
  replays them on a skip, so repeated checks print the same diagnostics.
  Markers are refreshed per unit, so a module that passed stays cached even
  when a sibling failed
- Manifest index (v1.7): after a passing check the wrapper stores a graph
  snapshot under `check/manifests`: module paths in load order, content
  hashes and marker keys. A repeat check re-hashes the files and verifies
  marker existence without launching the compiler: on a full match the
  warnings are replayed from the markers right in the wrapper and the
  compiler never starts. Any change to a file, the compiler or the cache
  falls back to the regular path, which rewrites the manifest afterwards
- Build-cache manifest index (v1.8): the same trick for run and build.
  After a successful build the wrapper stores a snapshot next to the obj
  key: compiler and cc hashes, the entry and every dependency, plus the key
  itself. A repeat run re-hashes the files and executes the cached binary
  right away, without launching the compiler even to compute the key. Any
  change to a file, the compiler or cc falls back to the regular path with
  a fresh key, and a successful build rewrites the manifest
- Parallel per-module code emission (v1.9): a large program is split into
  translation units: rt.h with the types and prototypes, rt.c with the
  runtime and the struct tables, one file per module. The wrapper compiles
  them with a pool of cc processes (MANDELA_JOBS, up to 8) and links the
  objects. The single prog.c stays byte-identical, so the `--emit c` cache
  is unchanged; small programs keep the single cc invocation, and the size
  threshold is MANDELA_SPLIT_MIN
- Runtime string cache (v1.10): the char length and the byte offset of a
  char are no longer recomputed by walking the string on every `len()`
  and `s[i]`. Strings are immutable, so the runtime memoizes the computed
  length and a monotonic offset hint, and repeated queries resume from
  it. Profiling showed those two walks took 98.5% of a self-build before
  the change. After it, check on a self-build dropped from 2.7s to 0.4s,
  build from 8.4s to 1.3s, and the compiler's full cold build from
  24.6s to 9.0s
- String object arena (v1.11): a string's header and byte buffer used
  to take two separate mallocs, and the compiler's self-build made
  10.14M malloc calls. Strings are immutable and never freed, so the
  runtime carves them from a bump arena: one malloc per 1 MiB chunk,
  headers and buffers 16-byte aligned. Malloc calls dropped to 0.48M,
  peak RSS fell from 665 MiB to 599 MiB, and check on a self-build
  dropped from 0.38s to 0.31s
- One arena for every VM object (v1.12): the bump allocator that served
  strings since v1.11 now serves lists, dicts, struct instances, AST
  nodes and fn values too. The only exception is the user-facing arena:
  its chunks are released by arena_free() and stay on real malloc. A
  compiler self-build makes 612 malloc calls, down from 475K in v1.11
  and 10.14M in v1.10; peak RSS is 595 MiB, down from 665
- Bulk lexer tokenization (v1.13): string literals were built by
  per-character concatenation, identifiers accumulated through
  w = w + c, and the keyword list was rebuilt for every identifier. Now
  a literal is scanned to its closing quote and cut out with one
  substr, literals containing escapes are decoded from the segments
  between escape sequences, identifiers are cut with one substr after
  an end scan, and the keyword list became a module constant. An honest
  rdtsc profile also showed the hint-based char-to-byte walks from
  v1.10 are already amortized (3-5ms per check), so the target moved to
  the real costs: 3.54M string allocations instead of 3.89M, 595K
  concatenations instead of 683K, and check on a self-build dropped
  from 0.295s to 0.276s
- Parser and checker hot path (v1.14): finding a function signature
  scanned the whole declared list with a string comparison per step,
  scope and keyword lookups compared strings without a length prefilter,
  and the builtin list was rebuilt on every call. Signatures now live in
  a dict that is lazily rebuilt after every list mutation, name lookups
  compare lengths first, and p_at tests the token kind before the
  empty-value sentinel. String comparisons dropped from 3.85M to 3.02M,
  string allocations from 3.54M to 3.41M, and the minimum check time on
  a self-build fell from 0.276s to 0.263s
- Lexer and literal hot path (v1.15): keyword lookup walked a 26-word
  list for every identifier, character classification called helper
  functions per sign, and indent counting read each character twice.
  Keywords now sit in length buckets inside a dict, sign tests are
  inlined into the scan loops, and the indent reads a character once.
  The main change is in the runtime: strings of up to two bytes are
  interned in a 1024-slot table, and since a string in the language is
  immutable and never freed, evaluating a short literal no longer
  allocates memory again. String comparisons dropped from 3.02M to
  2.59M, len calls from 1.56M to 0.67M, check on a self-build fell from
  0.263s to 0.180s, and build from 1.216s to 1.122s
- find_from and lexer jumps (v1.16): substring search only worked from
  the start of a string, so jumping to the closing quote required
  slicing the line remainder and escape decoding walked the text
  character by character. The new s.find_from(sub, start) method
  searches from a char offset and returns the absolute char index or
  -1, with a negative offset treated as zero. A string literal now
  jumps to its closing quote in one call, the backslash parity check
  looks a couple of characters back, and escape decoding jumps from
  escape to escape. Instrumented lx_string time fell from 152ms to
  86ms, and check on a self-build fell from 0.179s to 0.150s
- Four-byte intern cache and an equality fast path (v1.17): string
  canonicalization only covered strings up to two bytes, so three- and
  four-byte literals such as "str", "true" and "==" were allocated
  fresh on every occurrence and compared byte by byte. The cache now
  covers strings up to four bytes, insertion stops at three quarters of
  the table so misses never pay long probe chains, and string equality
  checks pointer identity first: interned keys compare in one step,
  everything else goes through length and bytes. Instrumented
  mnd_str_new time fell from 85ms to 76ms, and check on a self-build
  fell from 0.151s to 0.142s
- Literal interning and canonical token values (v1.18): long string
  literals were allocated fresh on every evaluation, so a literal lived
  for one call and comparing a token value against a keyword literal
  walked the bytes. The runtime gained an intern table for literals
  longer than four bytes: repeated evaluation of the same literal
  returns one canonical instance, short literals keep sharing the
  litcache with substr slices. The lexer now emits the keyword list
  element itself as the value of a keyword token instead of a fresh
  slice, so both sides of the parser comparisons are canonical and
  equality for short operators and long keywords alike collapses to a
  pointer check. Instrumented mnd_str_new calls fell from 2.93 million
  to 2.81 million and their time from 76ms to 66ms, while total check
  wall time stayed flat
- Symbol-class dispatch for lx_line (v1.19): the operator chain ran in
  an unlucky order, brackets and punctuation were tested last, and
  two-character operators were detected with a substr slice that was
  allocated for every minus, equals, exclamation mark, less-than and
  greater-than before anyone knew whether the operator was
  two-character at all. Brackets and punctuation are now tested first,
  the second character is read straight from the line, the slice is
  created only after a two-character operator is confirmed, a lone
  exclamation mark is separated and falls into the same unexpected
  character diagnostics, and the lx_is_digit calls in the exponent tail
  are replaced with an inline range test. Instrumented lx_line time
  fell from 235ms to 217ms, and check on a self-build fell from
  0.138s to 0.131s
- Byte-level fast path for indexing and slicing ASCII strings (v1.20):
  reading one character went through a char-count call on every access,
  a coff walk computing the sequence length for every byte, and building
  the one-byte result through the literal cache hash. When a string's
  char count is known and equals its byte length, the string is pure
  ASCII, the char index is the byte offset, and reading a character
  becomes a direct lookup in a 256-slot table whose canonical instance
  is created through mnd_str_new, so pointer comparisons survive. substr
  goes direct and marks its slice ASCII, the char-offset walk clamps
  out-of-range indexes exactly as before, and the char-count walk
  inlines the range test for bytes below 0x80. The code emission phase,
  which indexes large accumulated ASCII strings, got 4.8 times faster:
  building the compiler from its own sources fell from 1.14s to 0.235s,
  instrumented mnd_str_coff time in build mode fell from 1145ms to
  0.1ms, and check fell from 0.135s to 0.129s
- Counting chars when a string is created (v1.21): a concatenation
  result was born with an unknown char count, and the first length,
  index or slice access triggered a walk over the whole accumulated
  string even though the ASCII-ness of both inputs was already known.
  ASCII-ness now flows through concatenation, repeat and the byte-wise
  upper and lower: two ASCII inputs produce a result with the char
  count ready and not a single walk, and mnd_str_new counts chars right
  at creation, so an interned literal is scanned once for its whole
  life. Non-ASCII results stay lazy so that huge accumulated strings
  are never recounted on every concatenation. Instrumented mnd_str_clen
  time in build mode fell from 56ms to 6.6ms, building the compiler
  fell from 0.236s to 0.198s, and check stayed flat
- Decoding string escapes with a balanced concat tree (v1.22): lx_decode
  built the result with a single accumulator, so every escape copied the
  whole output gathered so far, and a megabyte literal with ten thousand
  escapes cost about ten gigabytes of memcpy. Segments now go into a
  list and are merged pairwise, which copies O(n log n) in total for
  the same result, because concatenation is associative; segment order,
  escape replacements, invalid-sequence diagnostics and the panic on a
  dangling backslash are unchanged. Instrumented lx_string time fell
  from 81.3ms to 8.9ms, check got twice as fast, from 0.131s to 0.066s,
  and building the compiler fell from 0.203s to 0.138s
- Caching string literals at their use sites (v1.23): every executed
  comparison like `t.kind == "id"` first built the literal value again,
  probing the canonical-instance table, and check mode performed 2.3
  million such probes. The code generator now gives every literal
  occurrence its own file-scope slot `mnd_lit_N` and emits a ternary at
  the use site, "create when the slot is empty, otherwise reuse it", so
  the probe runs once per process. mnd_str_new calls in check dropped
  from 2.30 million to 58.5 thousand, check fell from 0.068s to 0.060s,
  and building the compiler from 0.143s to 0.135s; the values are
  semantically the same, and the slot declarations land both in the
  single-file prog.c and in the split layout (definitions in rt.c,
  extern declarations in rt.h)
- FFI: `extern` declarations (v1.24): a native function is declared without
  a body and with an explicit result type, `extern def getenv(name:
  str) -> str`, and called directly; the FFI types are `int`, `f64`,
  `bool` and `str`, plus `nil` for the return type. The prototype is
  emitted as an alias with an `__asm__` label (`__asm__("strlen")`), so the
  declared signature is a contract that never conflicts with the
  system headers; a string passes its NUL-terminated buffer (all
  Mandela strings are stored NUL-terminated), and a returned
  raw pointer is copied into a Mandela string, with NULL becoming `nil`.
  The `-l` and `-L` flags are appended to the system compiler command and
  take part in the build cache key; the direct machine-code backend
  does not support extern functions yet
- Floating point `f64` (IEEE 754): literals `2.5`, `1.5e-3`, panic-free
  arithmetic (`inf`/`nan`), shortest round-trip printing, math built-ins
  `abs sqrt floor ceil round pow`, explicit `f64()`/`int()` conversions
- Direct machine-code backend for x86-64/ARM64 (v0.6): the ELF is emitted
  byte by byte, no intermediate code, no external assembler or linker
- Immutability by default: `let` vs `let mut`, `mut self` for methods
- 64-bit integers (truncating division, two's-complement wrap-around),
  strings, `bool`, `nil`, lists, insertion-ordered dictionaries
- String methods: `upper lower trim split contains starts_with ends_with
  replace find substr repeat chars`
- Dictionary methods: `keys values has remove`
- Structs with fields and methods, `self`, `mut self` discipline
- Memory: arenas (`arena_new`, `arena_alloc`, `arena_free`), `ptr[T]` pointers
  with fill initialization, `unsafe` blocks, deterministic panics instead of UB
- `if/elif/else`, `while`, `for x in range(...)/list/string/dict`,
  `break`, `continue`
- Functions with mandatory parameter annotations, recursion, function hoisting
- Built-ins: `print eprint len str int f64 chr ord push pop split substr
  read_file write_file file_exists dir_exists args fatal exit range alloc
  arena_new arena_alloc arena_free ptr_len is_null abs sqrt floor ceil round
  pow`
- Code generation: native binaries for programs with modules via the system
  toolchain, `--emit c|asm|bin`
- Strict type checker with `E0xxx` diagnostics, unused-variable and
  unused-import warnings
- Threads over OS threads (v1.25): `spawn(fn, arg)`/`join` with deep value
  copies at the boundary, per-thread arenas released at join, `Mutex`
  behind an `unsafe` gate and atomic counters (`atomic_add/get`)
- System standard library and `bytes` (v1.26): `now_millis`/`mono_millis`,
  `env_get`/`env_set` (not the system library names, so an extern `getenv` still
  lives), `exec` returning the exit status and `exec_capture` collecting
  stdout through a pipe, `list_dir` with sorting, `file_size`,
  `rename_file`, `remove_file`; the `bytes` type is a raw mutable
  length-carrying buffer: an extern parameter crosses as a writable
  raw byte pointer, the content is copied back after the call, bounds are
  checked, `str_to_bytes`/`bytes_to_str` convert UTF-8, eq and hash by
  content, printing as `bytes[65, 65, 66]`
- Tooling (v1.27): `mandela fmt` normalizes the layout on the same
  token stream the compiler reads and never changes behavior;
  `mandela test` discovers `test_*.mnd`/`*_test.mnd` files, runs each
  through the cached pipeline and sums pass/fail with an exit code;
  the assert module (`stdlib/assert.mnd` via `MANDELA_STDLIB`) gives
  `ok`/`eq_int`/`eq_str`/`approx`; `mandela lsp` speaks a minimal LSP
  over stdio with diagnostics carrying the code, message and position;
  a syntax error in a document never kills the server (the check runs
  in a child `check --json-errors` process)
- Native bootstrap (v1.28): `bootstrap/stage0.c` is the native seed — an
  interpreter for the subset of Mandela the compiler itself is written
  in. `make bootstrap` builds the compiler without an external
  interpreter: the seed lowers `src/` to the intermediate code, `cc`
  builds the binary, and the compiler rebuilds itself with the code
  required to match byte for byte (fixed point). The intermediate code
  is identical from the seed, the reference interpreter and the
  self-built compiler. The wrapper on a
  fresh clone builds its binary through the seed on first use;
  `make reference` checks the reference against the seed; installation
  needs only `cc`. The seed covers the language core (modules, structs
  with methods, enums and match, closures with the same capture
  analysis, insertion-ordered dict iteration, UTF-32 strings, i64
  wrap-around, shortest round-trip floats) plus the whole IO/system set;
  threads and FFI stay out of it — they live in the native toolchain
- Fixed-width integers (v1.30): `i8`/`i16`/`i32`/`i64` and `u8`/`u16`/`u32`/`u64` with literal suffixes (`42i8`, `18446744073709551615u64`); arithmetic wraps modulo the width in every engine, bare literals fit their context, widths mix only through explicit `i8(x)`..`u64(x)` conversions
- Fixed-length arrays (v1.31): the type `[T; N]`, a literal `[1, 2, 3]` in a typed slot must carry exactly N elements of one type, bare numeric literals adopt the element type; indexing reads and writes with bounds checks, `len` returns the length, `for` walks the elements, `==` compares item by item; arrays behave like reference values next to lists: assignment shares the slots, spawn/join pass an array by reference, nesting is free (`[[int; 2]; 3]`), arrays sit in struct fields (generic ones included), arguments, returns, list elements and dict values
- Slices (v1.32): the type `[T]` - a length-carrying view over an array or another slice, built by range indexing `a[lo..hi]`; the bounds are checked when the view is made (`0 <= lo <= hi <= len`, panics report the length and the range), a slice shares the base slots: a write through the slice is visible in the array and the other way round; `len`, indexing with bounds checks, `for` over the elements, re-slicing, `==` item by item (different lengths are unequal); an array coerces to `[T]` implicitly where a slice is expected - in an argument, a return, an annotation; slices sit in struct fields and list elements, spawn passes them by reference; lists do not slice - they grow, the view would dangle
- Single-precision f32 (v1.32): suffixed literals (`2.5f32`) and bare literals adopting the f32 slot; every operation computes on exact f32 operands and rounds once in float precision (IEEE 754), conversions `f32(x)` from int/f64, `f64(x)` widens exactly, `int(x)` truncates; comparisons and `==`, unary minus and `abs`; f32 sits in arrays, struct fields, lists and dict values; print gives the shortest representation of the widened value, identical on both engines
- References and borrowing (v1.32): `&T` (read-only) and `&mut T` (read and write) parameters over structs, arrays, slices, lists and dicts; the borrow checker runs in the compiler: an argument is a place rooted in a variable, `&mut` needs a mutable variable, one call holds neither two mutable borrows of the same root nor a mutable one next to an immutable one (`E0499`/`E0596`); a write through `&T` and a mutating method on it are rejected (`E0595`); references do not nest, do not cross a spawn boundary (`E0625`) and stay out of every position but parameters (`E0624`); at runtime a reference is the same handle, passing copies nothing, as with values in general
- Ownership and release (v1.33): the type `own[T]` - a heap buffer released deterministically with `own_free(o)`; the access `o[i]` is checked and needs no `unsafe`, plus `len`, `for`, item-wise `==` and printing; after `own_free` every use is trapped (`use after free of an owned buffer`), so is a second release (`double free`); a buffer does not cross a spawn boundary (`E0625`), assignment copies the handle and the release shows through every name
- Stack buffers (v1.33): `stack_alloc(n, fill)` allocates the slots on the C frame's stack and returns `ptr[T]`; the checker keeps the buffer inside the function - returning, spawning, storing into a list or struct and closure capture are rejected (`E0628`), an alias within the function is fine; combined with unchecked access this is the road to C speed on hot paths
- Unchecked indexing inside `unsafe` (v1.33): `p[i]` inside an `unsafe` block no longer checks bounds - an access past the buffer is undefined behaviour on native builds; null and freed arenas still trap deterministically; the "no UB" contract held through v1.32, from v1.33 `unsafe` means manual memory management in the full sense
- `defer` (v1.33): `defer free(o)` records an expression that evaluates when the function exits - at every `return`, at the end of the body and at the early exit through `?`; the expression evaluates at exit time and sees the final values of the locals, several defers run in reverse order, a panic skips defers; a deferred expression may only reference function-scope variables (`E0627`), outside a function defer is rejected (`E0626`)
- User allocators (v1.34): `alloc_new(a)` binds an allocator to an arena, `alloc_alloc(al, n, fill)` carves a `ptr[T]` out of that arena - functions take an allocator parameter and allocate into whatever storage the caller chose; `alloc_total(al)` reports the arena's bytes, `alloc_reset(al)` (unsafe) frees its chunks and returns the released byte count while the arena stays usable, and a pointer born before the reset traps deterministically (`use of a pointer from a reset arena`); `alloc_free(al)` (unsafe) closes the arena like `arena_free`; an allocator never crosses a spawn boundary
- Union types (v1.34): `union Cell { as_int: int, as_f64: f64 }` - a value holds exactly one member at a time; the literal sets exactly one field (`E0630`), writing a member switches the active one, reading an inactive member panics (`reading inactive field ...`), `union_active(c)` names the active member; `==` holds only when the active member and the value match, printing shows the active field (`Cell { as_f64: 3.5 }`), spawn passes a union by reference
- Memory layout (v1.34): `sizeof(T)`, `alignof(T)` and `offset_of(T, "field")` compute the C-model layout at compile time; scalars keep their width, `bool` is one byte, everything that is not a struct or a union is an eight-byte handle, slices included; structs and unions lay out by value with natural alignment, the `@packed` attribute removes the padding and `@align(N)` raises the alignment of the whole type to a power of two; offset_of reports the byte shift C would give, so binary formats and wire protocols are written without guesswork
- Shared collections and ptr through FFI (v1.29): spawn/join pass
  lists, dicts and structs by reference — both threads see the same
  object, mutations are visible on both sides of the boundary, and
  shared collections are guarded with a Mutex; the child chunk chain is
  no longer released at join (shared objects live in it). ptr[T]
  crosses the FFI boundary as an opaque native address: an extern can return
  a pointer (malloc, library handles), it can be passed to another
  extern, shifted with pointer arithmetic and checked with is_null;
  NULL reads as nil; alloc() views stay Mandela-value memory and panic
  at the boundary with a clear message

## Roadmap

| Version | Done / plan |
| --- | --- |
| v0.5 | Floating point |
| v0.6 | Direct machine-code backend (x86-64/ARM64) without an intermediate representation |
| v0.7 | Modules and packages: imports, namespace isolation, the compiler itself moved to modules |
| v0.8 | Modules in code generation: native builds of programs with imports, self-build via `--emit c` |
| v0.9 | Self-build: tokens and the AST moved to structs, the compiler type-checks itself with the strict checker and builds itself into a native binary |
| v0.10 | Generics: functions and structs with type parameters, substitutions checked by the compiler at the call site |
| v0.11 | Functions as first-class values: lambdas and closures capturing by value, functions as parameters and results |
| v0.12 | Pattern matching: enums with payload variants, match with exhaustiveness checking |
| v1.0 | Unicode strings: per-character indexing and length in the native runtime; collections: map, filter, sort |
| v1.1 | Error handling: `Result[T, E]` and `?` for user code; panics stay for contract violations |
| v1.2 | Release toolchain: the self-built compiler as the default front-end engine, install.sh with self-build at install time, release package; bootstrap remains the builder and fallback engine |
| v1.3 | Code generator written in Mandela itself: the compiler builds programs and itself without an external layer |
| v1.4 | Build cache: `run` reuses binaries keyed by a source hash, incremental builds |
| v1.5 | Incremental checking: the checker re-checks only modules that changed |
| v1.6 | Exact check invalidation from the dependency graph edges, cache warning replay |
| v1.7 | Cache manifest index: hits without launching the compiler |
| v1.8 | Build-cache manifest index: run/build hits without launching the compiler |
| v1.9 | Parallel per-module code emission: faster cold builds |
| v1.10 | Profiling and speeding up the compiler's serial phase (lexer, parser, checker, emission) |
| v1.11 | String arena: remove millions of small mallocs in the VM |
| v1.12 | One arena for the remaining VM objects (lists, dicts, AST nodes) |
| v1.13 | Bulk lexer tokenization: literals and identifiers cut with one substr instead of per-character concatenation |
| v1.14 | Checker signature dict with lazy rebuild, length prefilters in name lookups, p_at reorder |
| v1.15 | Runtime intern cache for short strings, keyword length buckets, inlined character classification |
| v1.16 | find_from with a char offset, lexer jumps to quotes and between escapes |
| v1.17 | Intern cache up to four bytes, equality fast path on pointer identity |
| v1.18 | Interning token values in the lexer, pointer comparisons for long keywords |
| v1.19 | Symbol-class dispatch for lx_line, jumps instead of char-by-char scanning |
| v1.20 | Byte-level fast path for indexing and slicing ASCII strings in the runtime |
| v1.21 | Counting chars when a concatenation result is created instead of lazily warming clen |
| v1.22 | Decoding string escapes with a balanced concat tree instead of quadratic rebuilding |
| v1.23 | Caching string literals at their use sites: static canonical instances in the emitted code |
| v1.24 | FFI: extern declarations, prototype aliases with `__asm__` labels, -l and -L linking in the cache key |
| v1.25 | Threads over OS threads: spawn/join with deep copies, per-thread arenas, Mutex and Atomic |
| v1.26 | System library: time, environment, processes with pipes, directory and file metadata, bytes for FFI |
| v1.27 | Tooling: mandela fmt, mandela test with the assert module, a minimal LSP |
| v1.28 | Native bootstrap: the stage0 seed lowers the compiler to the intermediate code itself, make bootstrap without an external interpreter, make reference cross-checks the seed, the wrapper self-builds on a fresh clone |
| v1.29 | Limitation cleanup: lists, dicts and structs are shared across threads (spawn/join by reference), ptr[T] crosses the FFI as an opaque native address |
| v1.30 | Fixed-width integers: `i8`/`i16`/`i32`/`i64`, `u8`/`u16`/`u32`/`u64`; literal suffixes, wrap-around overflow per width, explicit conversions only |
| v1.31 | Arrays: fixed-length `[T; N]`, literals in typed slots, bounds-checked indexing, `len`, `for` over the elements, nesting and the list-style shared semantics |
| v1.32 | References and slices: `&T`/`&mut T` parameters with borrow checking in the checker, `[T]` slices over arrays with bounds checked on creation, `f32` rounding once, arrays coercing to slices implicitly |
| v1.33 | Ownership and release: `own[T]` with `own_free` and use-after-free traps, `stack_alloc` that cannot escape the function, unchecked indexing inside `unsafe`, `defer` on every exit path |
| v1.34 | Custom allocators on top of arenas, memory layout: struct layout attributes, union types, field alignment and packing for direct work with native data formats |
| v1.35 | Const evaluation: const functions, constant folding in the checker, const generic parameters |
| v1.36 | Macros and attributes: hygienic AST macros, declaration attributes, boilerplate removal without runtime cost |
| v1.37 | Full self-hosting: the stage0 seed rewritten in Mandela and built by the compiler's own compiler, no hand-written native code left in the tree |
| v1.38 | Optimizer: SSA form of the intermediate representation, call inlining, dead code elimination, escape analysis |
| v1.39 | Targets and portability: cross-builds by target triple, static runtime linking, minimal binary size, a freestanding mode |
| v1.40 | Exportable ABI: `export def` symbols, stable naming, shared and static libraries built from Mandela code |
| v1.41 | Debug information: source maps in binaries, stack traces with Mandela names and positions, debugger integration |
| v1.42 | Packages: project manifest, lockfile, semantic dependency versions, a local package cache |
| v1.43 | System library round two: sockets, signals, shared memory, evented IO |
| v1.44 | Documentation: doc comments on declarations, a reference generator over the sources |
| v2.0 | Stabilization: core freeze, extension audit, cross-version compatibility guarantees |

## Language roadmap

The performance arc is closed: check on the compiler's own source runs
in 0.3s and emitting its code takes 0.2s (both grew with the three tooling
modules v1.27 added to the source), and the profile
no longer shows any layer costing more than a few milliseconds. Future
versions target the language surface and the standard library.
The first item of this map, FFI, shipped in v1.24: extern declarations,
prototype aliases with `__asm__` labels, string conversions at the
boundary and
linking through `-l`/`-L`; `ptr[T]` stayed outside the boundary because
it stores Mandela values and is incompatible with native memory.
The second item, concurrency, shipped in v1.25: spawn/join over
OS threads with deep copies at the boundary, per-thread arenas with the
child's arena released at join, a Mutex behind an `unsafe` gate and an
atomic counter; the shared-lists-and-dicts limitation is recorded in
the SPEC.

The third item, the system standard library, shipped in v1.26: time,
environment and processes without a shell, directory listing and file
metadata, plus a `bytes` type with a raw writable pointer for FFI and
UTF-8 conversions.

Tooling shipped in v1.27: `mandela fmt`, `mandela test` with the
assert module, and a minimal LSP that keeps compiler diagnostics alive
in the editor.

The map is closed in v1.28: `bootstrap/stage0.c` is the native seed — an
interpreter for the subset of Mandela the compiler itself is written
in. It runs `src/main.mnd`, the compiler emits the intermediate code,
and `cc` builds the first native binary — `make bootstrap` works
without an external interpreter, the compiler rebuilds itself, and
stage 2's code matches the seed's byte for byte. `make reference` adds
the agreement leg: the reference interpreter must emit the same code.
The reference engine stays in the repository (the second run of every
positive test, `run` under `MANDALA_BOOTSTRAP=1`), but no build or
install step needs it.

The widths shipped in v1.30: eight integer types with suffixes and
wrap-around arithmetic, f32 follows with the arrays.

Ownership, stack buffers, unchecked accesses and defer shipped in
v1.33: `own[T]` with deterministic release and use-after-free traps,
alloca buffers that never leave the function, honestly dangerous
`unsafe`, and deferred expressions on every exit path. Allocators over
arenas, union types and the C-model layout (`sizeof`, `alignof`,
`offset_of`, `@packed`, `@align`) shipped in v1.34.

The v1.29 limitation cleanup shipped: lists, dicts and structs cross
the spawn boundary by reference — both threads see the same object,
mutations are visible on both sides, and shared collections are guarded
with a Mutex; only arenas, thread handles (both panic, even nested) and
ptr, which still copies its slots, stay excluded. ptr[T] now crosses
the FFI boundary too: an extern returns a native address as an opaque
pointer (NULL reads as nil through is_null), it can be passed to
another extern and shifted with arithmetic; alloc() views point at
Mandela values and panic at the boundary. The child chunk chain is no
longer released at join: shared objects live in it until process exit,
like everything else in the no-collector memory model.

The old map is spent, and a new one takes its place: bringing Mandela
all the way to a full systems language. The first circle is types and
memory: fixed-width integers with literal suffixes (v1.30), arrays and
slices with stack buffers (v1.31), `&T`/`&mut T` references with borrow
checking in the checker (v1.32), ownership on top of `ptr[T]` with
`defer` (v1.33), user allocators over arenas, union types and memory
layout with alignment (v1.34).

Next comes metaprogramming and self-hosting: const evaluation in the
checker (v1.35), hygienic AST macros and declaration attributes
(v1.36), and full self-hosting in v1.37 — the stage0 seed is rewritten
in Mandela and built by the compiler's own compiler, leaving no
hand-written native code in the tree.

Then the machine side: an optimizer with inlining and dead code
elimination (v1.38), cross-builds by target triple (v1.39), an
exportable ABI (v1.40), debug information in the binary (v1.41),
packages with a manifest and lockfile (v1.42), the system library
round two: sockets, signals, shared memory and evented IO (v1.43), doc
comments with a documentation generator (v1.44). In v2.0 the core
freezes, extensions go through an audit, and versions get
compatibility guarantees.

## Development

```bash
make test        # 423 tests: positive (pipeline and interpreter), negative, panic, modules, generics, first-class functions, enums and match, Result and `?`, unicode and collections, build cache (hits, dependency invalidation, run/build manifest hits without the compiler), incremental checking (skips, exact graph invalidation, warning replay, manifest hits without the compiler), parallel code emission (split TUs, cc pool, byte parity), runtime string cache (unicode, forward and backward access), string object arena, unified VM arena, bulk lexer tokenization, string and literal interning, find_from method, equality fast path, lexer dispatch, byte-level ASCII fast path, char count at creation, balanced escape decoding, FFI and extern declarations, FFI pointers ptr[T], threads over OS threads with shared collections, system library and bytes, fixed-width integers, arrays, slices and references, f32, ownership and defer, stack buffers, allocators, unions, memory layout, formatter, test runner and a minimal LSP, toolchain version, native-build parity, compiler self-build with fixed point and the native bootstrap (seed byte parity, reference agreement, wrapper self-build)
make reference   # the reference interpreter must emit the same code as the seed
```

Every positive test runs twice: on the interpreter and compiled — the output
must match byte for byte. Panic tests verify the interpreter and the native
binary abort with the same message and exit code 101.

Repository layout:

```text
bin/mandela          CLI (default engine: the self-built mandela-bin)
Makefile             bootstrap / reference / test / install / release / version
install.sh           install to PREFIX, self-build at install time (cc only)
bootstrap/stage0.c   Native seed: interpreter for the compiler-source
                     subset, builds the first mandela-bin without an
                     external interpreter (v1.28)
bootstrap/mandela.py reference interpreter (second test engine, fallback)
bootstrap/codegen.py reference code generator (build fallback without a binary)
bootstrap/native.py  direct machine-code backend (x86-64/ARM64)
src/*.mnd            the Mandela compiler (modules: err ast lexer parser checker
                     codegen cruntime main); the codegen lowers AST
                     to the intermediate code itself
spec/SPEC.md         language specification (§22 - native bootstrap)
examples/            example programs
tests/               positive, negative, panic, module and native tests
```

## License

[GPL-3.0](LICENSE) © mel0k1
