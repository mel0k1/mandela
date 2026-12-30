<div align="center">

<img src="assets/mandela.jpg" width="180" alt="Mandela">

# Mandela

**Simple syntax · Strict typing · Native code**

English | [Русский](README.md)

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/mel0k1/mandela/actions/workflows/ci.yml/badge.svg)](https://github.com/mel0k1/mandela/actions/workflows/ci.yml)
[![Stage](https://img.shields.io/badge/stage-v4.10%20coop-blue.svg)]()
[![Tests](https://img.shields.io/badge/tests-769%20passing-brightgreen.svg)](tests/run_tests.sh)

</div>

Mandela is a general-purpose language with an indentation-based syntax. Strict
static typing with type inference, immutability by default, compiler
diagnostics with error numbers and carets. `mandela build` turns a program
into a native executable.

```mandela
def fib(n: int) -> int:
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

for i in range(0, 11):
    print("fib(" + str(i) + ") = " + str(fib(i)))
```

## Quick start

```bash
git clone https://github.com/mel0k1/mandela.git
cd mandela
./bin/mandela run examples/hello.mnd      # interpreter, instant start
./bin/mandela build examples/hello.mnd    # native binary
make bootstrap                            # self-hosting build
```

## The language

- Types: `int` (wrap overflow), fixed widths `i8..u64` with literal
  suffixes, `f64`/`f32` per IEEE 754, `bool`, unicode strings, lists and
  insertion-ordered dicts, fixed arrays `[T; N]`, slices `[T]`, references
  `&T`/`&mut T` with borrow checking
- `Result[T, E]` and `?`; panics are reserved for contracts, exit code 101,
  identical in the interpreter and the binary
- `let` is immutable by default; mutation requires `let mut` and `mut self`
- Structs with methods, `union`, `@packed`/`@align`, `sizeof`/`alignof`
- `match` with exhaustiveness checking, guards `case pat if cond`, enums
  with payload variants
- Generics with const parameters: `struct Mat[T, N: int]`
- AST macros (`macro sq(x) = x * x`), attributes
  `@inline`/`@noinline`/`@deprecated`
- Closures capturing by value and `capture &mut x` with escape analysis
- Memory without a garbage collector: arenas, bounds-checked `ptr[T]`,
  `own[T]` with use-after-free detection, `stack_alloc`, `defer`, `unsafe`
- Threads: `spawn`/`join`, `Mutex`, `Atomic`, `tasks` (scope, race,
  timeout, cancellation); `@derive(show, default)` generates methods
  from the declaration; FFI: `extern`, `bytes`
- System: time, environment, processes with pipes, sockets, signals,
  shm, poll

```mandela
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
    a.move_by(10, 20)
    print(a.dot(Point { x: 3, y: 4 }))
```

A method that mutates `self` is declared `mut self`; calling it on an
immutable variable is a compile error (`E0596`).

Dicts keep insertion order, methods: `keys`, `values`, `has`, `remove`;
strings: `upper`, `lower`, `trim`, `split`, `contains`, `replace`, `find`,
`substr`, `repeat`, `chars`.

## Diagnostics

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
```

All errors in one pass, each with a number, file, line and caret. The full
code list lives in the [specification](spec/SPEC.md).

## Build and CLI

```bash
./bin/mandela run file.mnd [args...]     # cached, repeats are instant
./bin/mandela build file.mnd -o program  # check → native binary
./bin/mandela build file.mnd --emit c    # intermediate code dump
./bin/mandela build file.mnd --static    # no shared libraries
./bin/mandela build file.mnd --minsize   # -Os, stripped
./bin/mandela build file.mnd --freestanding --target aarch64-linux
./bin/mandela check file.mnd             # strict check
./bin/mandela check dir                  # whole-directory check in one pass
./bin/mandela deps file.mnd              # import graph (--edges)
./bin/mandela fmt -w file.mnd            # formatter (--check for CI)
./bin/mandela test .                     # test runner: --list, --filter, --last
./bin/mandela doc stdlib                 # Markdown reference from ## docs
./bin/mandela map stdlib                 # compact outline of a directory (--docs)
./bin/mandela lsp                        # LSP: diagnostics, hover, definition, completion
./bin/mandela lint src                   # imports, names, capabilities (--deny for strict)
./bin/mandela pkg init                   # packages: Mandela.toml, lockfile, vendoring
./bin/mandela workspace test             # pkg/test/fmt/check across every member
```

## Standard library

Pure Mandela, byte-identical on both engines:

- `collections` - Set, Stack, Queue, heaps, stable sorts
- `strings` - join, pad, strip, checked `parse_int`/`parse_f64`
- `json`, `csv`, `encoding` (base64/hex), `toml` (manifests and configs)
- `path` - join, split, abs/rel over strings, no disk access
- `iter` - map/filter/reduce as free functions
- `chan` - MPMC channels over Mutex and Atomic, close wakes the readers
- `tasks` - structured concurrency: scope, race, timeout, cancellation
- `proptest` - seeded input generation with counterexample shrinking
- `random`, `mathx`, `timefmt`, `argparse`, `log`, `assert`

Reference for every module: `mandela doc stdlib`.

## Architecture

The tree contains no hand-written native code. The compiler is written in
Mandela itself (`src/*.mnd`): lexer, parser, checker, code generator.

```text
          your code .mnd
               │
               ▼
   ┌───────────────────────────┐
   │  src/*.mnd                │  ← the Mandela compiler: frontend
   └────────────┬──────────────┘
                │  error[E0308] with a caret
                ▼
┌─────────────┐ ┌────────────────┐ ┌─────────────────────────┐
│bootstrap/   │ │ src/codegen.mnd│ │ bootstrap/mandela.py    │
│mandela.py   │ │ AST → C → cc   │ │ build stage 0           │
└─────────────┘ └────────────────┘ └─────────────────────────┘
```

Stage 0 is the Python host `bootstrap/mandela.py`: it compiles
`src/main.mnd` to C, `cc` builds the first native compiler, then the
compiler rebuilds itself, and stage 2 output must match stage 0
byte-for-byte. `make reference` checks the Python host against the native
build. Every positive test runs twice, interpreted and natively, and the
output must match.

The backend lowers the AST to a self-contained intermediate source that
`cc` compiles with `-O2`; there is also a direct ELF emitter
(x86-64/ARM64) with no external toolchain - `--backend native`, no libc,
scalars plus `list[int]`. `run` and `build` cache
binaries keyed by sha256 of sources and toolchain. `export def` gives
functions C signatures, `--emit lib` builds a shared library loadable
from C and Python via `dlopen`. Panics print a Mandela call stack, the
function map lives in the ELF section `.mndmap`, `--debug` builds with
`-O0 -g`.

## Roadmap

The plan with a state audit and acceptance criteria is in
[ROADMAP.md](ROADMAP.md). The core is frozen since 2.0 (compatibility in
[COMPAT.md](COMPAT.md), migration notes in [MIGRATION.md](MIGRATION.md),
the trusted base in [TRUST.md](TRUST.md)); after that, only add-ons.

| Version | Plan |
| --- | --- |
| v2.5 | stdlib: `toml`, `path`, `iter`, `chan`, `proptest`; runner: `--list`, name filter, `--last` - done |
| v3.0 | `tasks` (scope, race, timeout, cancellation), `@derive`, the incremental checker and `check dir`, the Windows target - done; wasm32 deferred |
| v3.1 | `mandela map` (module and directory outline, `--docs`), `list[int]` in the direct backend - done |
| v3.2 | `Mandela.workspace` (shared lockfile, root-level vendor), `mandela workspace test/fmt/check`, `mandela lint` (imports, names, manifest caps) - done |
| v3.3 | wasm32-wasi via our own emitter (`mc_wasm.py`, no WASI toolchain), a runner and a CI leg - done |
| v3.5 | Differential program generator: a suite leg with an absolute oracle (semantic reification) - done |
| v3.6 | Typed mutations: invalid mutants caught by the predicted error code, valid ones by byte parity - done |
| v3.7 | TRUST.md: trusted base and boundaries; validity stability in COMPAT.md - done |
| v3.8 | Backend debts: f64 printing on wasm32, dict[int] in the direct backend - done |
| v3.9 | Closure optimizations ahead of the C backend (flat closures, FCC) - done |
| v4.0 | Core: monomorphization, lifting §30 (fn params and methods through generics) - done |
| v4.2 | Function values and generic calls in the machine backend - done |
| v4.3 | Closures in the machine backend, derive json, implicit targs, tree-sitter, package index - done |
| v4.4 | Machine backend: sort, fn lists, stack arguments, int() - done |
| v4.5 | Deterministic scheduler, operators on T, indirect recursion, editors - done |
| v4.6 | Constraint system, virtual clock in C, multi-index and publish - done |
| v4.7 | Fibers in the C backend, method targ inference, list[T] in native, methods on T - done |
| v4.8 | Native targ inference, editor integration - done |
| v4.9 | Trace per fiber, closures in wasm, coop for legs - done |
| v4.10 | Coop fibers in the machine backend, wasm-generics confirmed - done |
| beyond | Candidates: chan in the machine backend, configurable fiber stack, wasm constraints |

## Development

```bash
make test        # 841 legs: positive (two engines), negative, panics,
                 # modules, toolchain, targets, engine parity, self-build
make reference   # the Python host must emit the same C as the native compiler
make bench       # timings: self-build, reference compile, both engines
make release     # archive in dist/ with MANIFEST.sha256
```

```text
src/*.mnd            the Mandela compiler (lexer, parser, checker, codegen,
                     cruntime, fmt, lsp, docgen)
bootstrap/mandela.py reference interpreter and build stage 0
bootstrap/native.py  direct machine-code backend (x86-64/ARM64/wasm32-wasi)
stdlib/              the standard library in pure Mandela
spec/SPEC.md         the language specification
tests/               pos/neg/panic, modules, toolchain
examples/            sample programs, including an ASCII mandelbrot
```

## License

[MIT](LICENSE) © mel0k1
