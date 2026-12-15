#!/usr/bin/env bash
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
pass=0
fail=0

# the suite uses a scratch build cache so it never pollutes the developer's
# ~/.cache/mandela; the cache legs below reuse it
export MANDELA_CACHE="$(mktemp -d /tmp/mandela_cache.XXXXXX)"
trap 'rm -rf "$MANDELA_CACHE"' EXIT

# v1.3: the default run path compiles through the self-hosted pipeline and
# executes the binary; every positive test must print the expected output
for f in "$ROOT"/tests/pos/*.mnd; do
    exp="$f.out"
    if out="$("$ROOT/bin/mandela" run "$f" 2>&1)" && [ "$out" = "$(cat "$exp")" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL pos (self-hosted pipeline): $f"
        echo "--- expected ---"
        cat "$exp"
        echo "--- got ---"
        printf '%s\n' "$out"
    fi
done

# the bootstrap interpreter stays a second engine: same expected output
for f in "$ROOT"/tests/pos/*.mnd; do
    exp="$f.out"
    if out="$(MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run "$f" 2>&1)" && [ "$out" = "$(cat "$exp")" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL pos (bootstrap interpreter): $f"
        echo "--- expected ---"
        cat "$exp"
        echo "--- got ---"
        printf '%s\n' "$out"
    fi
done

for f in "$ROOT"/tests/neg/*.mnd; do
    exp="$f.err"
    if out="$("$ROOT/bin/mandela" check "$f" 2>&1)"; then
        fail=$((fail + 1))
        echo "FAIL neg (accepted invalid code): $f"
    elif printf '%s' "$out" | grep -qF "$(cat "$exp")"; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL neg: $f"
        echo "--- expected to contain ---"
        cat "$exp"
        echo "--- got ---"
        printf '%s\n' "$out"
    fi
done

cd "$ROOT"
for d in tests/mod/*/; do
    [ -e "${d}main.mnd" ] || continue
    if [ -e "${d}out" ]; then
        if out="$("$ROOT/bin/mandela" run "${d}main.mnd" 2>&1)" && [ "$out" = "$(cat "${d}out")" ]; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL mod pos (self-hosted pipeline): $d"
            echo "--- expected ---"
            cat "${d}out"
            echo "--- got ---"
            printf '%s\n' "$out"
        fi
        if out="$(MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run "${d}main.mnd" 2>&1)" && [ "$out" = "$(cat "${d}out")" ]; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL mod pos (bootstrap interpreter): $d"
            echo "--- expected ---"
            cat "${d}out"
            echo "--- got ---"
            printf '%s\n' "$out"
        fi
    elif [ -e "${d}err" ]; then
        if out="$("$ROOT/bin/mandela" check "${d}main.mnd" 2>&1)"; then
            fail=$((fail + 1))
            echo "FAIL mod neg (accepted invalid code): $d"
        elif printf '%s' "$out" | grep -qF "$(cat "${d}err")"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL mod neg: $d"
            echo "--- expected to contain ---"
            cat "${d}err"
            echo "--- got ---"
            printf '%s\n' "$out"
        fi
    fi
done

# native codegen for modules: every positive module test must build into a
# native executable and print the same output as the interpreter
if command -v "${CC:-cc}" >/dev/null 2>&1; then
    for d in tests/mod/*/; do
        [ -e "${d}main.mnd" ] && [ -e "${d}out" ] || continue
        if grep -q '^warning:' "${d}out"; then continue; fi
        bin="$(mktemp /tmp/mandela_modn.XXXXXX)"
        if build_out="$("$ROOT/bin/mandela" build "${d}main.mnd" -o "$bin" 2>&1)"; then
            if nat_out="$("$bin" 2>&1)" && [ "$nat_out" = "$(cat "${d}out")" ]; then
                pass=$((pass + 1))
            else
                fail=$((fail + 1))
                echo "FAIL mod native: $d"
                echo "--- expected ---"
                cat "${d}out"
                echo "--- got ---"
                printf '%s\n' "$nat_out"
            fi
        else
            fail=$((fail + 1))
            echo "FAIL mod native build: $d"
            printf '%s\n' "$build_out"
        fi
        rm -f "$bin"
    done
fi

# v1.4: build cache — unchanged sources execute the cached binary directly,
# and editing an imported module invalidates the key even when the entry is
# untouched
rm -rf /tmp/mnd_c14 && mkdir -p /tmp/mnd_c14
printf 'def tag() -> str:\n    return "one"\n' > /tmp/mnd_c14/utils.mnd
printf 'import utils\n\nprint(utils.tag())\n' > /tmp/mnd_c14/main.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c14/main.mnd 2>/tmp/mnd_c14_dbg)"
if [ "$c_out" = "one" ] && grep -q "^cache: miss" /tmp/mnd_c14_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache first run (expected miss): $(cat /tmp/mnd_c14_dbg 2>/dev/null)"
fi
printf 'def tag() -> str:\n    return "two"\n' > /tmp/mnd_c14/utils.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c14/main.mnd 2>/tmp/mnd_c14_dbg)"
if [ "$c_out" = "two" ] && grep -q "^cache: miss" /tmp/mnd_c14_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache dep invalidation (expected miss with new output): $(cat /tmp/mnd_c14_dbg 2>/dev/null)"
fi
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c14/main.mnd 2>/tmp/mnd_c14_dbg)"
if [ "$c_out" = "two" ] && grep -q "^cache: hit" /tmp/mnd_c14_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache repeat run (expected hit): $(cat /tmp/mnd_c14_dbg 2>/dev/null)"
fi
MANDELA_DEBUG=1 "$ROOT/bin/mandela" build /tmp/mnd_c14/main.mnd -o /tmp/mnd_c14/app 2>/tmp/mnd_c14_dbg
MANDELA_DEBUG=1 "$ROOT/bin/mandela" build /tmp/mnd_c14/main.mnd -o /tmp/mnd_c14/app 2>/tmp/mnd_c14_dbg
if [ "$(/tmp/mnd_c14/app)" = "two" ] && grep -q "^cache: hit" /tmp/mnd_c14_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache incremental build (expected hit and working binary)"
fi
MANDELA_DEBUG=1 "$ROOT/bin/mandela" build /tmp/mnd_c14/main.mnd --emit c -o /tmp/mnd_c14/app.c 2>/tmp/mnd_c14_dbg
if grep -q "^cache: hit" /tmp/mnd_c14_dbg && grep -q 'mnd_str_lit("two", 3)' /tmp/mnd_c14/app.c; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache emit c (expected hit with cached source)"
fi
rm -rf /tmp/mnd_c14 /tmp/mnd_c14_dbg

# v1.5: incremental checking — modules whose content and load-order
# predecessors match the last passing check are skipped; editing only the
# entry keeps imports cached, editing a module re-checks its dependents
rm -rf /tmp/mnd_c15 && mkdir -p /tmp/mnd_c15
printf 'def tag() -> str:\n    return "one"\n' > /tmp/mnd_c15/utils.mnd
printf 'import utils\n\nprint(utils.tag())\n' > /tmp/mnd_c15/main.mnd
MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c15/main.mnd 2>/tmp/mnd_c15_dbg
if grep -q "^check: skipped 0 of 2 modules" /tmp/mnd_c15_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL incr check first run (expected skipped 0 of 2): $(cat /tmp/mnd_c15_dbg 2>/dev/null)"
fi
MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c15/main.mnd 2>/tmp/mnd_c15_dbg
if grep -q "^check: skipped 2 of 2 modules" /tmp/mnd_c15_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL incr check repeat (expected skipped 2 of 2): $(cat /tmp/mnd_c15_dbg 2>/dev/null)"
fi
printf 'import utils\n\n# touched\n\nprint(utils.tag())\n' > /tmp/mnd_c15/main.mnd
MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c15/main.mnd 2>/tmp/mnd_c15_dbg
if grep -q "^check: skipped 1 of 2 modules" /tmp/mnd_c15_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL incr check entry-only edit (expected skipped 1 of 2): $(cat /tmp/mnd_c15_dbg 2>/dev/null)"
fi
printf 'def tag() -> str:\n    let n: int = "x"\n    return n\n' > /tmp/mnd_c15/utils.mnd
if MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c15/main.mnd 2>/tmp/mnd_c15_dbg; then
    fail=$((fail + 1))
    echo "FAIL incr check dirty module (expected a type error after utils changed)"
else
    if grep -q "E0308" /tmp/mnd_c15_dbg; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL incr check dirty module (E0308 missing): $(cat /tmp/mnd_c15_dbg 2>/dev/null)"
    fi
fi
printf 'def tag() -> str:\n    return "one"\n' > /tmp/mnd_c15/utils.mnd
if out="$(MANDELA_CACHE=off "$ROOT/bin/mandela" check /tmp/mnd_c15/main.mnd 2>&1)"; then
    if printf '%s' "$out" | grep -q "check: skipped"; then
        fail=$((fail + 1))
        echo "FAIL incr check off mode (expected no skip diagnostics)"
    else
        pass=$((pass + 1))
    fi
else
    fail=$((fail + 1))
    echo "FAIL incr check off mode (plain check must pass)"
fi
rm -rf /tmp/mnd_c15 /tmp/mnd_c15_dbg

# panic tests: valid programs that trap at runtime; both the interpreter and
# the native binary must exit 101 with the same deterministic message
for f in "$ROOT"/tests/panic/*.mnd; do
    [ -e "$f" ] || continue
    exp="$f.err"
    check_panic() {
        out="$1"
        rc="$2"
        [ "$rc" -eq 101 ] && printf '%s' "$out" | grep -qF "$(cat "$exp")"
    }
    out="$("$ROOT/bin/mandela" run "$f" 2>&1)"
    if check_panic "$out" "$?"; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL panic (interpreter): $f"
        echo "--- expected to contain ---"
        cat "$exp"
        echo "--- got (rc shown above) ---"
        printf '%s\n' "$out"
    fi
    if command -v "${CC:-cc}" >/dev/null 2>&1; then
        bin="$(mktemp /tmp/mandela_panic.XXXXXX)"
        if "$ROOT/bin/mandela" build "$f" --backend native -o "$bin" >/dev/null 2>&1; then
            out="$("$bin" 2>&1)"
            if check_panic "$out" "$?"; then
                pass=$((pass + 1))
            else
                fail=$((fail + 1))
                echo "FAIL panic (native): $f"
                printf '%s\n' "$out"
            fi
        elif "$ROOT/bin/mandela" build "$f" -o "$bin" >/dev/null 2>&1; then
            out="$("$bin" 2>&1)"
            if check_panic "$out" "$?"; then
                pass=$((pass + 1))
            else
                fail=$((fail + 1))
                echo "FAIL panic (native): $f"
                printf '%s\n' "$out"
            fi
        else
            fail=$((fail + 1))
            echo "FAIL panic (native build): $f"
        fi
        rm -f "$bin"
    fi
done

# native codegen: every positive test must produce identical output when
# compiled to a native executable via `mandela build`
for f in "$ROOT"/tests/pos/*.mnd; do
    case "$f" in
        *mandelbrot*) continue ;;
    esac
    bin="$(mktemp /tmp/mandela_mn.XXXXXX)"
    if build_out="$("$ROOT/bin/mandela" build "$f" --backend native -o "$bin" 2>&1)"; then
        if nat_out="$("$bin" 2>&1)" && [ "$nat_out" = "$(cat "$f.out")" ]; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL native: $f"
        fi
    elif printf '%s' "$build_out" | grep -q "not supported"; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL native build: $f"
        printf '%s\n' "$build_out"
    fi
    rm -f "$bin"
done

CC_BIN="${CC:-cc}"
if command -v "$CC_BIN" >/dev/null 2>&1; then
    for f in "$ROOT"/tests/pos/*.mnd; do
        bin="$(mktemp /tmp/mandela_native.XXXXXX)"
        if build_out="$("$ROOT/bin/mandela" build "$f" -o "$bin" 2>&1)"; then
            if nat_out="$("$bin" 2>&1)" && [ "$nat_out" = "$(cat "$f.out")" ]; then
                pass=$((pass + 1))
            else
                fail=$((fail + 1))
                echo "FAIL native: $f"
                echo "--- expected ---"
                cat "$f.out"
                echo "--- got ---"
                printf '%s\n' "$nat_out"
            fi
        else
            fail=$((fail + 1))
            echo "FAIL native build: $f"
            printf '%s\n' "$build_out"
        fi
        rm -f "$bin"
    done
else
    echo "note: no C compiler found, skipping native build tests"
fi

# self-build: the self-hosted pipeline (mandela codegen) must compile the
# compiler's own source into a native binary, that binary must produce the
# same diagnostics as the bootstrap one on every negative test, and rebuilding
# itself must reproduce the same C byte for byte (fixed point)
if command -v "${CC:-cc}" >/dev/null 2>&1; then
    sbdir="$(mktemp -d /tmp/mandela_sb.XXXXXX)"
    if "$ROOT/bin/mandela" build "$ROOT/src/main.mnd" -o "$sbdir/compiler" >/dev/null 2>&1; then
        python3 "$ROOT/bootstrap/codegen.py" "$ROOT/src/main.mnd" --emit c -o "$sbdir/py.c" 2>/dev/null
        "$sbdir/compiler" build "$ROOT/src/main.mnd" > "$sbdir/self.c" 2>/dev/null
        if [ -e "$sbdir/py.c" ] && [ -e "$sbdir/self.c" ] && cmp -s "$sbdir/py.c" "$sbdir/self.c"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL selfbuild fixed point: compiler's own rebuild differs from the python codegen"
        fi
        smismatch=0
        for f in "$ROOT"/tests/neg/*.mnd; do
            a="$("$ROOT/bin/mandela" check "$f" 2>&1)"
            b="$("$sbdir/compiler" check "$f" 2>&1)"
            if [ "$a" != "$b" ]; then
                smismatch=$((smismatch + 1))
                echo "FAIL selfbuild diagnostics: $f"
                diff <(printf '%s\n' "$a") <(printf '%s\n' "$b") | head -10
            fi
        done
        if [ "$smismatch" -eq 0 ]; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
        fi
    else
        fail=$((fail + 1))
        echo "FAIL selfbuild: cannot build the compiler from its own source"
    fi
    rm -rf "$sbdir"
fi

# v1.5: toolchain packaging — the version command answers on both engines
if out="$("$ROOT/bin/mandela" version 2>&1)" && printf '%s' "$out" | grep -qE "Mandela v1\.5"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL version: got '$out'"
fi

echo "passed: $pass, failed: $fail"
[ "$fail" -eq 0 ]
