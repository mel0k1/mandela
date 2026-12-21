#!/usr/bin/env bash
# v1.50 benchmark harness: self-build, reference compile, both engines.
# Results land in bench/results.txt; pass `baseline` to freeze them as
# bench/baseline.txt, later runs print a comparison table.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
MODE="${1:-run}"
CC_BIN="${CC:-cc}"
mkdir -p bench build

expect="46368
162528
11580
23747500"

now() { date +%s.%N; }
run_timed() { # run_timed <logfile> <cmd...>
    local log t0 t1
    log="$1"
    shift
    t0="$(now)"
    "$@" > "$log" 2>&1
    t1="$(now)"
    awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.2f", b - a}'
}

echo "benchmark: self-build (python-hosted stage0 + two cc stages)"
SELFBUILD_T="$(run_timed bench/selfbuild.log make bootstrap)"

echo "benchmark: compiling the reference workload to C"
COMPILE_T="$(run_timed bench/compile.log sh -c "$ROOT/build/mandela-bin build tests/bench.mnd > build/bench-prog.c")"
"$CC_BIN" -O2 -o build/bench-prog build/bench-prog.c -lm

native_out="$("$ROOT/build/bench-prog")"
interp_out="$(MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run tests/bench.mnd)"

if [ "$native_out" != "$expect" ] || [ "$interp_out" != "$expect" ]; then
    echo "bench parity failure: engines disagree with the reference checksum" >&2
    echo "native: $native_out" >&2
    echo "interp: $interp_out" >&2
    exit 1
fi

echo "benchmark: running the compiled workload"
NATIVE_T="$(run_timed bench/native.log build/bench-prog)"

echo "benchmark: interpreting the workload (bootstrap interpreter)"
INTERP_T="$(run_timed bench/interp.log env MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run tests/bench.mnd)"

VER="$("$ROOT/bin/mandela" version | sed 's/^Mandela //; s/ .*//')"
ARCH="$(uname -m)"
{
    echo "# mandela bench: $VER on $ARCH"
    echo "selfbuild $SELFBUILD_T"
    echo "compile $COMPILE_T"
    echo "run_native $NATIVE_T"
    echo "run_interp $INTERP_T"
} > bench/results.txt
cat bench/results.txt

if [ "$MODE" = "baseline" ]; then
    cp bench/results.txt bench/baseline.txt
    echo "baseline frozen: bench/baseline.txt"
    exit 0
fi

if [ -f bench/baseline.txt ]; then
    echo
    echo "comparison against bench/baseline.txt (baseline -> now, %):"
    awk -F' ' '
        NR == FNR && $1 !~ /^#/ {
            if ($2 ~ /^[0-9.]+$/) base[$1] = $2
            next
        }
        $1 !~ /^#/ && $1 in base {
            d = ($2 - base[$1]) / base[$1] * 100
            printf "  %-11s %8.2f -> %8.2f  %+6.1f%%\n", $1, base[$1], $2, d
        }
        $1 !~ /^#/ && !($1 in base) {
            printf "  %-11s %8.2f (new)\n", $1, $2
        }
    ' bench/baseline.txt bench/results.txt
fi
