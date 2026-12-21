<div align="center">

<img src="assets/mandela.jpg" width="180" alt="Mandela">

# Mandela

**Simple syntax · Strict typing · Native code**

English | [Русский](README.md)

[![License: GPL v3](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![CI](https://github.com/mel0k1/mandela/actions/workflows/ci.yml/badge.svg)](https://github.com/mel0k1/mandela/actions/workflows/ci.yml)
[![Stage](https://img.shields.io/badge/stage-v2.1%20additive-blue.svg)]()
[![Tests](https://img.shields.io/badge/tests-592%20passing-brightgreen.svg)](tests/run_tests.sh)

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
repository. Since v1.37 the tree carries no hand-written native code: the
compiler builds itself. Stage 0 is the python host `bootstrap/mandela.py`:
it compiles `src/main.mnd` to C, a system `cc` builds the first native
compiler, and the compiler then rebuilds itself. `run` and `build` go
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
./bin/mandela build program.mnd --minsize    # size build: -Os, no symbols
./bin/mandela build program.mnd --static     # no shared libraries
./bin/mandela build program.mnd --freestanding --target aarch64-linux
                                             # cross ELF for another architecture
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
│bootstrap/  │ │ src/            │ │ bootstrap/mandela.py   │
│mandela.py  │ │ codegen.mnd     │ │ stage 0: the python    │
│interpreter │ │ AST → code → cc │ │ host of the compiler   │
└────────────┘ └─────────────────┘ └────────────────────────┘
 run with       build and run     the first native compiler,
 MANDALA_       by default        then it builds itself
 BOOTSTRAP=1
```

The code generator is written in Mandela and lives inside the compiler
itself (`src/codegen.mnd`): the compiler builds programs and itself into
native code.
`bootstrap/mandela.py` is the reference interpreter and stage 0 of the
build (v1.37): every positive test runs through it a second time, and it
compiles `src/main.mnd` to C, `cc` builds the first native binary. The
hand-written seed `stage0.c` is gone: the only compiler source is
`src/*.mnd`, the tree carries no hand-written C. The compiler then
rebuilds itself, and stage 2's code must match stage 0's byte for byte
(fixed point); `make reference` cross-checks the python host against the
native compiler. A fresh clone goes through the same path via
`bin/mandela`: without a binary, the wrapper builds one through the
python host on first use.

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

## v1.36 features

```mandela
# examples/macros.mnd
macro sq(x) = x * x
macro shout(s) = louder(s)      # the body calls an ordinary function

const LIMIT = sq!(9)            # a macro call folds into a constant

@inline
def louder(s: str) -> str:
    return s + "!"

struct Vec:
    x: int
    y: int

    @inline
    def len2(self) -> int:
        return self.x * self.x + self.y * self.y

@deprecated
def old_path() -> int:
    return 1

print(sq!(12))                  # expansion in the checker, zero runtime cost
print(LIMIT)
print(shout!("mandela"))
```

Language:

- Modules and packages: `import`, `import ... as`, `from ... import ...`,
  namespace packages, name isolation, cycle detection
- Static typing with type inference; `let` is immutable by default, `let mut`
  and `mut self` opt into mutation; `error[E0xxx]` diagnostics with file,
  line and caret, every error in a single pass
- `int` (truncating division, wrap overflow), fixed widths `i8/i16/i32/i64`
  and `u8/u16/u32/u64` with literal suffixes and explicit conversions, `f64`
  and `f32` rounding once per IEEE 754, `bool`, unicode strings, insertion-
  ordered lists and dicts, `Result[T, E]` and `?`
- Fixed-length arrays `[T; N]`, slices `[T]` over arrays, references
  `&T`/`&mut T` with borrow checking in the checker
- Const evaluation (v1.35): `const` bindings and `const def` - the checker
  computes expressions at compile time. Folding works in const initializers,
  array lengths (`[int; SIZE]`), const generic arguments and width checks;
  constant overflow and division by zero are caught at compile time
  (`E0635`, `E0636`) instead of at run time
- Generics with const parameters (v1.35): `struct Mat[T, N: int]` and
  `dot[FOUR](a, b)`; the substitution rewrites array lengths in fields,
  parameters and return types; a const parameter lives in types, `len()`
  gives the runtime length
- Macros (v1.36): `macro sq(x) = x * x`, called as `sq!(6)`. Expansion
  over the AST in the checker before type checking, hygiene: body
  identifiers resolve at the definition site, caller locals never capture
  them; an argument is substituted as an expression (used twice - evaluated
  twice); a macro call folds into a `const`; expansion costs nothing at
  runtime
- Attributes on declarations (v1.36): `@inline`, `@noinline`, `@deprecated`
  on functions and methods next to `@packed`/`@align` on structs;
  `@deprecated` warns at every call site, `inline` and `noinline` carry
  into the emitted C (`static inline`, `__attribute__((noinline))`)
- First-class functions: values, lambdas, closures capturing by value,
  calls through any expression (`fns[0](10)`)
- `match` with literal, variant, binding and wildcard patterns, static
  exhaustiveness checking; enums with payload variants
- Structs with methods and `self`, union types (`union Cell { as_int: int,
  as_f64: f64 }`), layout attributes `@packed` and `@align(N)`,
  `sizeof`/`alignof`/`offset_of`
- Memory without a garbage collector: arenas (`arena_new`, `arena_alloc`,
  `arena_free`), bounds-checked `ptr[T]`, `own[T]` with `own_free` and
  use-after-free traps, `stack_alloc` that cannot escape the function,
  custom allocators (`alloc_new`/`alloc_alloc`/`alloc_reset`), `defer` on
  every exit path, `unsafe` blocks; deterministic panics with exit code 101
  instead of undefined behavior
- Threads over OS threads: `spawn`/`join` passing collections by reference,
  `Mutex`, `Atomic`
- FFI: `extern` declarations with `__asm__` labels, `bytes` for raw buffers
- System library: time, environment, processes with pipes, directories,
  file metadata

Toolchain:

- Self-hosting: the lexer, parser, checker and code generator are written
  in Mandela itself (`src/*.mnd`), the tree carries no hand-written C. The
  first native compiler is built by the python host, stage 2 must match
  byte for byte (fixed point), `make reference` cross-checks the python
  host against the native compiler
- Build cache: `run` and `build` reuse binaries keyed by sha256 of the
  sources and the toolchain, an unchanged program reruns in milliseconds;
  incremental checking over the dependency graph; parallel per-module code
  emission
- An optimizer (v1.38): function purity analysis, inlining of pure calls
  with constant arguments (wrapping arithmetic identical to the runtime),
  removal of unreachable code, dead stores and unused locals before
  emission; program behavior never changes
- Targets and portability (v1.39): `--target x86_64-linux|aarch64-linux`
  for cross builds with no cross toolchain (the native backend writes
  the ELF itself), `--static` with frozen libc in the cache key,
  `--minsize` (-Os, no symbols or dead sections), `--freestanding` -
  a libc-free ELF with direct syscalls
- An exportable ABI (v1.40): `export def` gives functions C signatures
  (int, f64, bool and UTF-8 strings), `--emit lib` builds a shared
  library with a load-time constructor - Mandela code loads from C,
  python and anything else via `dlopen`
- Debugging (v1.41): panics print a Mandela call stack with names and
  lines (interpreter and C path agree), the native binary carries a
  function map with code addresses in the `.mndmap` ELF section
  (`scripts/elfmap.py`), and `--debug` builds with `-O0 -g` keeping
  the generated C next to the binary for gdb
- Packages (v1.42): a `Mandela.toml` manifest, semver dependencies
  from git or local paths, a lockfile with revision and sha256,
  vendoring into `vendor/` and an offline `mandela pkg verify`
- System library round two (v1.43): TCP and UNIX sockets
  (listen/accept/connect/send/recv), poll-style signals
  (`sig_watch`/`sig_last`/`raise_sig`), POSIX shm with a handle
  registry, `poll_read`/`poll_write`/`poll_many` and pipes
- Documentation (v1.44): `##` docs on declarations and `##!` on
  the module, `mandela doc <file|dir> [-o out.md]` builds a
  Markdown reference from sources, `fmt` keeps the docs
- A direct machine-code backend x86-64/ARM64 (`bootstrap/native.py`),
  `--emit c|asm|bin`
- Standard library (v1.45): `collections` (Set, Stack, Queue with
  amortized O(1) dequeue, HeapInt/HeapStr/HeapF64 binary heaps with an
  injected comparator, stable sort_by, sum/min/max/any/all, reversed)
  and `strings` (join_str, reverse, pad, strip_prefix/suffix,
  parse_int/parse_f64 with `Result`, split_lines, word_count) - pure
  Mandela, documented via `mandela doc stdlib`
- Text formats (v1.46): `json` (strict parser into the recursive
  JsonVal enum with error offsets, compact emitter preserving key
  order, lossless 64-bit integers, `\uXXXX` and surrogate pairs),
  `encoding` (base64 and hex both ways over int bytes) and `csv`
  (RFC 4180 quoting, embedded newlines, custom delimiter) - pure
  Mandela, byte-identical on both engines
- Core v1.48: `for (k, v) in d` - dictionary pair iteration in
  insertion order (interpreter and both runtimes); match guards -
  `case pat if cond` run after binding, exhaustiveness counted
  conservatively; checker fix: skip-file mode (warm check cache) now
  binds top-level module lets, so qualified/from-imported global
  access no longer breaks; interpreter fix: module globals are live
  (snapshot -> ModRef), parity with the compiled runtimes
- LSP round two (v1.47): `textDocument/hover` (signature plus the `##`
  doc from docgen), `textDocument/definition` (to local and module
  declarations across the workspace) and `textDocument/completion`
  (module members, struct fields, string methods) - built on the plain
  AST without the checker, diagnostics untouched; the client leg runs
  all of it on a fixed two-file project
- Tooling: `mandela fmt`, `mandela test` with the assert module, an LSP
  carrying compiler diagnostics; `install.sh` and `make release`

## Roadmap

The full plan to 2.0 with a state audit and acceptance criteria —
[ROADMAP.md](ROADMAP.md).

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
| v1.37 | Full self-hosting: the hand-written stage0.c seed is gone, stage 0 is the python host of the compiler and the compiler then builds itself, no hand-written native code left in the tree |
| v1.38 | Optimizer: SSA-style definition versions, inlining pure calls with constant arguments, removal of unreachable code, dead stores and unused locals |
| v1.39 | Targets and portability: cross-builds by target triple, static runtime linking, minimal binary size, a freestanding mode |
| v1.40 | Exportable ABI: `export def` with C signatures for int, f64, bool and str, shared library builds via `--emit lib` with a load-time constructor |
| v1.41 | Debug information: Mandela stack traces on panics in the interpreter and the C path, a function map with code addresses in the native backend's `.mndmap` ELF section, `--debug` keeping the generated C for gdb |
| v1.42 | Packages: a `Mandela.toml` manifest, a lockfile with sha256, semver dependency ranges (`^`, `~`, `>=`...), `mandela pkg init/add/lock/verify`, vendoring into `vendor/` and a local git-clone cache |
| v1.43 | System library round two: TCP/UNIX sockets, polled signals, POSIX shm, poll over descriptors - 24 builtins in both runtimes |
| v1.44 | Documentation: doc comments on declarations, a reference generator over the sources |
| v1.45 | Standard library: `collections` (sets, stack, queue, heaps, stable sorts, list helpers) and `strings` (join, reverse, padding, strip, checked number parsing, lines and words) |
| v1.46 | Text formats: `json` (parser/emitter over the JsonVal enum, errors with offsets), `encoding` (base64/hex both ways) and `csv` (RFC 4180 quoting with a custom delimiter) |
| v1.47 | LSP round two: hover with `##` docs, workspace-wide definition, completion (modules, structs, strings) |
| v1.48 | Core: dictionary pairs `for (k, v) in d` and `case pat if cond` guards; fixes: checker skip mode and live interpreter globals |
| v1.49 | Closures: `capture &mut x`, checker escape analysis, frozen captured variables |
| v1.50 | Release engineering: CI matrix, `make bench`, reproducible archives with MANIFEST.sha256 |
| v2.0 | Stabilization: core freeze, SPEC audit, semver, COMPAT.md, MIGRATION.md |
| v2.1 | Additions: `min`/`max`, stdlib `random`/`mathx`/`timefmt`, `fmt --check`, formatter spacing fixes |
| v2.2 | stdlib `argparse` (CLI parser) and `log` (leveled logging, no timestamps) |

## Development

```bash
make test        # 592 tests: positive (two engines), negative, panic,
                 # modules, toolchain (cache, incrementality, tooling),
                 # targets, version, native-build parity and compiler self-build
make reference   # the python host must emit the native compiler's code
make bench       # timings: self-build, reference compile, both engines;
                 # results in bench/results.txt, compared against bench/baseline.txt
make bench-baseline  # freeze current numbers as the comparison base
make release     # dist/ archive with MANIFEST.sha256 and a checksum file
mandela fmt --check a.mnd b.mnd  # format check without writing: exit 1 if off-canon
```

```bash
```

Every positive test runs twice: on the interpreter and compiled — the output
must match byte for byte. Panic tests verify the interpreter and the native
binary abort with the same message and exit code 101.

Repository layout:

```text
bin/mandela          CLI (default engine: the self-built mandela-bin)
Makefile             bootstrap / reference / test / install / release / version
install.sh           install to PREFIX, self-build at install time (cc and python3)
bootstrap/mandela.py reference interpreter (second test engine)
                     and build stage 0 of the compiler (v1.37)
bootstrap/codegen.py reference code generator (build fallback without a binary)
bootstrap/native.py  direct machine-code backend (x86-64/ARM64)
src/*.mnd            the Mandela compiler (modules: err ast lexer parser checker
                     codegen cruntime main); the codegen lowers AST
                     to the intermediate code itself
spec/SPEC.md         language specification (§22 - bootstrap and self-hosting)
examples/            example programs
tests/               positive, negative, panic, module and native tests
```

## License

[GPL-3.0](LICENSE) © mel0k1
