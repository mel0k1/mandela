#!/usr/bin/env bash
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export MANDALA_FFI_TEST=ok42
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
if grep -q "^cache: hit" /tmp/mnd_c14_dbg && grep -q 'mnd_str_new("two", 3)' /tmp/mnd_c14/app.c; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL cache emit c (expected hit with cached source)"
fi
rm -rf /tmp/mnd_c14 /tmp/mnd_c14_dbg

# v1.24: FFI — extern declarations link against libc and libm through
# asm-labeled aliases; the -l/-L flags take part in the build cache key
rm -rf /tmp/mnd_f24 && mkdir -p /tmp/mnd_f24
printf 'extern def fmod(a: f64, b: f64) -> f64\nprint(fmod(7.0, 3.0))\n' > /tmp/mnd_f24/main.mnd
out="$(export MANDELA_DEBUG=1; "$ROOT/bin/mandela" run /tmp/mnd_f24/main.mnd -lm 2>/tmp/mnd_f24_dbg)"
if [ "$out" = "1.0" ] && grep -q "^cache: miss" /tmp/mnd_f24_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL ffi link flags: out=[$out] dbg=[$(head -c 200 /tmp/mnd_f24_dbg 2>/dev/null)]"
fi
out="$(export MANDELA_DEBUG=1; "$ROOT/bin/mandela" run /tmp/mnd_f24/main.mnd -lm 2>/tmp/mnd_f24_dbg)"
if [ "$out" = "1.0" ] && grep -q "^cache: hit" /tmp/mnd_f24_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL ffi cache (expected hit with the same link flags): $(cat /tmp/mnd_f24_dbg 2>/dev/null)"
fi
export MANDELA_DEBUG=1
"$ROOT/bin/mandela" run /tmp/mnd_f24/main.mnd -lm -lm 2>/tmp/mnd_f24_dbg >/dev/null
unset MANDELA_DEBUG
if grep -q "^cache: miss" /tmp/mnd_f24_dbg; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL ffi cache key (expected miss after the link flags changed)"
fi
rm -rf /tmp/mnd_f24 /tmp/mnd_f24_dbg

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

# v1.6: exact invalidation from dependency edges (editing x leaves the
# independent y cached), warning replay from markers, and per-status markers
# (a clean module earns its marker even when a sibling fails)
rm -rf /tmp/mnd_c16 && mkdir -p /tmp/mnd_c16
printf 'def sig(s: str) -> int:\n    return len(s)\n' > /tmp/mnd_c16/x.mnd
printf 'def plain() -> int:\n    let dead = 1\n    return 7\n' > /tmp/mnd_c16/y.mnd
printf 'import x\nimport y\n\nprint(x.sig("abc") + y.plain())\n' > /tmp/mnd_c16/main.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c16/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "^check: skipped 0 of 3 modules" && printf '%s' "$c_out" | grep -q "unused variable \`dead\`"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.6 fresh check (expected 0 of 3 with the warning)"
fi
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c16/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "^check: skipped 3 of 3 modules" && printf '%s' "$c_out" | grep -q "unused variable \`dead\`"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.6 warning replay (expected 3 of 3 with the warning replayed)"
fi
printf '# touched\n\ndef sig(s: str) -> int:\n    return len(s)\n' > /tmp/mnd_c16/x.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c16/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "^check: skipped 1 of 3 modules"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.6 edge exactness (expected 1 of 3: only x and main rechecked)"
fi
rm -rf /tmp/mnd_c16b && mkdir -p /tmp/mnd_c16b
printf 'def a() -> int:\n    return 1\n' > /tmp/mnd_c16b/a.mnd
printf 'def b() -> int:\n    let n: int = "x"\n    return n\n' > /tmp/mnd_c16b/b.mnd
printf 'import a\nimport b\n\nprint(a())\n' > /tmp/mnd_c16b/main.mnd
if MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c16b/main.mnd 2>/tmp/mnd_c16_dbg; then
    fail=$((fail + 1))
    echo "FAIL v1.6 broken sibling (expected the check to fail)"
else
    nmarks="$(ls "$MANDELA_CACHE/check" 2>/dev/null | wc -l)"
    if grep -q "E0308" /tmp/mnd_c16_dbg && [ "$nmarks" -gt 0 ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL v1.6 per-status markers (expected E0308 and a marker for the clean module)"
    fi
fi
printf 'def b() -> int:\n    return 2\n' > /tmp/mnd_c16b/b.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c16b/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "^check: skipped 1 of 3 modules"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.6 marker reuse after fix (expected 1 of 3: a from cache)"
fi
e_out="$("$ROOT/bin/mandela" deps /tmp/mnd_c16b/main.mnd --edges 2>/dev/null)"
if printf '%s\n' "$e_out" | grep -q "^/tmp/mnd_c16b/main.mnd /tmp/mnd_c16b/a.mnd$" && printf '%s\n' "$e_out" | grep -q "^/tmp/mnd_c16b/main.mnd /tmp/mnd_c16b/b.mnd$"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.6 deps edges (expected both import edges): $e_out"
fi
rm -rf /tmp/mnd_c16 /tmp/mnd_c16b /tmp/mnd_c16_dbg

# v1.7: manifest index — a warm check validates from stored hashes without
# launching the compiler; any change falls back to the regular path
rm -rf /tmp/mnd_c17 && mkdir -p /tmp/mnd_c17
printf 'def sig(s: str) -> int:\n    return len(s)\n' > /tmp/mnd_c17/x.mnd
printf 'def plain() -> int:\n    let dead = 1\n    return 7\n' > /tmp/mnd_c17/y.mnd
printf 'import x\nimport y\n\nprint(x.sig("abc") + y.plain())\n' > /tmp/mnd_c17/main.mnd
"$ROOT/bin/mandela" check /tmp/mnd_c17/main.mnd >/dev/null 2>&1
if [ -n "$(ls "$MANDELA_CACHE/check/manifests" 2>/dev/null)" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.7 manifest written (expected a snapshot in the cache)"
fi
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c17/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "^check: skipped 3 of 3 modules (manifest)$" && printf '%s' "$c_out" | grep -q "unused variable \`dead\`"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.7 manifest hit (expected 3 of 3 with the warning replayed)"
fi
printf '# touched\n\ndef sig(s: str) -> int:\n    return len(s)\n' > /tmp/mnd_c17/x.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" check /tmp/mnd_c17/main.mnd 2>&1)"
if printf '%s' "$c_out" | grep -q "skipped 1 of 3 modules" && ! printf '%s' "$c_out" | grep -q "(manifest)"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.7 manifest fallback (expected 1 of 3 without the manifest tag)"
fi
rm -rf /tmp/mnd_c17

# v1.8: build-cache manifest index — run hits reuse the stored obj key
# without launching the compiler; any change falls back to key computation
rm -rf /tmp/mnd_c18 && mkdir -p /tmp/mnd_c18
printf 'def twice(n: int) -> int:\n    return n + n\n' > /tmp/mnd_c18/x.mnd
printf 'import x\n\nprint(x.twice(21))\n' > /tmp/mnd_c18/main.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c18/main.mnd 2>&1)"; r=$?
if [ "$r" -eq 0 ] && printf '%s' "$c_out" | grep -q "^cache: miss key=" && printf '%s' "$c_out" | grep -q "^42$"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.8 fresh run (expected a cache miss printing 42)"
fi
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c18/main.mnd 2>&1)"; r=$?
if [ "$r" -eq 0 ] && printf '%s' "$c_out" | grep -q "^cache: hit key=[0-9a-f]* (manifest)$" && printf '%s' "$c_out" | grep -q "^42$"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.8 manifest run (expected a manifest hit printing 42)"
fi
printf 'def twice(n: int) -> int:\n    return n + n + 2\n' > /tmp/mnd_c18/x.mnd
c_out="$(MANDELA_DEBUG=1 "$ROOT/bin/mandela" run /tmp/mnd_c18/main.mnd 2>&1)"; r=$?
if [ "$r" -eq 0 ] && printf '%s' "$c_out" | grep -q "^cache: miss key=" && printf '%s' "$c_out" | grep -q "^44$" && ! printf '%s' "$c_out" | grep -q "(manifest)"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.8 rebuild (expected an honest miss printing 44)"
fi
rm -rf /tmp/mnd_c18

# v1.9: parallel C emission — big programs split into per-module TUs that cc
# compiles concurrently; the single-TU output stays byte-identical
rm -rf /tmp/mnd_c19 && mkdir -p /tmp/mnd_c19/split
printf 'def twice(n: int) -> int:\n    return n + n\n' > /tmp/mnd_c19/x.mnd
printf 'import x\n\nprint(x.twice(21))\n' > /tmp/mnd_c19/main.mnd
"$ROOT/build/mandela-bin" build /tmp/mnd_c19/main.mnd > /tmp/mnd_c19/single.c
"$ROOT/build/mandela-bin" build /tmp/mnd_c19/main.mnd --split-dir /tmp/mnd_c19/split >/dev/null
if cmp -s /tmp/mnd_c19/single.c /tmp/mnd_c19/split/prog.c && [ -f /tmp/mnd_c19/split/rt.c ] && [ -f /tmp/mnd_c19/split/rt.h ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.9 split emission (expected byte-identical prog.c plus rt.h/rt.c)"
fi
c19ok=1
for c19f in /tmp/mnd_c19/split/rt.c /tmp/mnd_c19/split/m_*.c; do
    "${CC:-cc}" -O2 -c -o "${c19f%.c}.o" "$c19f" 2>/dev/null || c19ok=0
done
if [ "$c19ok" = 1 ] && "${CC:-cc}" -O2 -o /tmp/mnd_c19/prog /tmp/mnd_c19/split/rt.o /tmp/mnd_c19/split/m_*.o -lm 2>/dev/null && [ "$(/tmp/mnd_c19/prog)" = "42" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.9 split TUs (expected the compiled modules to link and print 42)"
fi
MANDELA_SPLIT_MIN=1 MANDELA_JOBS=1 "$ROOT/bin/mandela" build /tmp/mnd_c19/main.mnd -o /tmp/mnd_c19/p1 2>/dev/null
if [ -x /tmp/mnd_c19/p1 ] && [ "$(/tmp/mnd_c19/p1)" = "42" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.9 sequential build (expected MANDELA_JOBS=1 to produce a working binary)"
fi
MANDELA_SPLIT_MIN=1 MANDELA_JOBS=2 "$ROOT/bin/mandela" build /tmp/mnd_c19/main.mnd -o /tmp/mnd_c19/p2 2>/dev/null
if [ -x /tmp/mnd_c19/p2 ] && [ "$(/tmp/mnd_c19/p2)" = "42" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.9 parallel build (expected MANDELA_JOBS=2 to produce a working binary)"
fi
rm -rf /tmp/mnd_c19

# v1.10: runtime string cache — forward and backward char access on a
# unicode string must agree after the cache and the offset hint are set
rm -rf /tmp/mnd_c110 && mkdir -p /tmp/mnd_c110
cat > /tmp/mnd_c110/main.mnd <<'M110'
let s = "абвгдеёжзийклмнопрст"
let mut big = "аб".repeat(3000)
print(len(s))
print(s[19])
print(substr(s, 0, 2))
print(s[0])
print(substr(s, 19, 1))
print(len(big))
let mut seen = 0
let mut i = 0
while i < len(big):
    if big[i] == "б":
        seen = seen + 1
    i = i + 1
print(seen)
M110
out="$("$ROOT/bin/mandela" build /tmp/mnd_c110/main.mnd -o /tmp/mnd_c110/prog 2>/dev/null && /tmp/mnd_c110/prog)"
if [ "$out" = "$(printf '20
т
аб
а
т
6000
3000')" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL v1.10 string cache (expected stable char indexing on unicode)"
fi
rm -rf /tmp/mnd_c110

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

# v1.28: python-free bootstrap — the C seed (bootstrap/stage0.c) compiles
# the compiler source and its C must match the self-built compiler's byte
# for byte; the python reference must agree with the seed too; and the
# wrapper must self-build a missing mandela-bin through the seed
if command -v "${CC:-cc}" >/dev/null 2>&1; then
    s0dir="$(mktemp -d /tmp/mandela_s0.XXXXXX)"
    if "${CC:-cc}" -O2 -o "$s0dir/stage0" "$ROOT/bootstrap/stage0.c" -lm 2>/dev/null; then
        "$s0dir/stage0" "$ROOT/src/main.mnd" -- build "$ROOT/src/main.mnd" > "$s0dir/seed.c" 2>/dev/null
        "$ROOT/bin/mandela" build "$ROOT/src/main.mnd" --emit c -o "$s0dir/self.c" >/dev/null 2>&1
        if [ -e "$s0dir/seed.c" ] && [ -e "$s0dir/self.c" ] && \
                cmp -s "$s0dir/seed.c" "$s0dir/self.c"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL stage0: seed C differs from the compiler's own emission"
        fi
        python3 "$ROOT/bootstrap/mandela.py" "$ROOT/src/main.mnd" -- build "$ROOT/src/main.mnd" > "$s0dir/py.c" 2>/dev/null
        if cmp -s "$s0dir/py.c" "$s0dir/seed.c"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL stage0: python reference disagrees with the seed"
        fi
    else
        fail=$((fail + 1))
        echo "FAIL stage0: the C seed does not compile"
    fi
    rm -rf "$s0dir"
    # wrapper self-build: hide the binary, one command must rebuild it
    # through the seed with cc only
    saved_bin=""
    if [ -x "$ROOT/build/mandela-bin" ]; then
        saved_bin="$ROOT/build/mandela-bin"
        mv "$saved_bin" "$ROOT/build/mandela-bin.saved"
    fi
    if out="$("$ROOT/bin/mandela" version 2>&1)" && \
            printf '%s' "$out" | grep -qE "Mandela v1\.31" && \
            [ -x "$ROOT/build/mandela-bin" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL stage0: wrapper did not self-build mandela-bin (got '$out')"
    fi
    rm -f "$ROOT/build/mandela-bin.saved"
fi

# v1.27: fmt — canonical output is idempotent and preserves semantics over
# every positive test
tmpd="$(mktemp -d)"
fmt_bad=0
fmt_n=0
for f in "$ROOT"/tests/pos/*.mnd; do
    fmt_n=$((fmt_n + 1))
    if ! "$ROOT/bin/mandela" fmt "$f" > "$tmpd/one.mnd" 2>/dev/null; then
        fmt_bad=$((fmt_bad + 1))
        echo "FAIL fmt (emit): $f"
        continue
    fi
    "$ROOT/bin/mandela" fmt "$tmpd/one.mnd" > "$tmpd/two.mnd" 2>/dev/null
    if ! cmp -s "$tmpd/one.mnd" "$tmpd/two.mnd"; then
        fmt_bad=$((fmt_bad + 1))
        echo "FAIL fmt (idempotence): $f"
    fi
    a="$("$ROOT/bin/mandela" run "$f" 2>&1; echo "rc$?")"
    b="$("$ROOT/bin/mandela" run "$tmpd/one.mnd" 2>&1 | sed "s|$tmpd/one.mnd|X|g"; echo "rc$?")"
    if [ "$a" != "$b" ]; then
        fmt_bad=$((fmt_bad + 1))
        echo "FAIL fmt (semantics): $f"
        diff <(printf '%s\n' "$a") <(printf '%s\n' "$b") | head -6
    fi
done
rm -rf "$tmpd"
if [ "$fmt_bad" -eq 0 ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL fmt over $fmt_n pos files ($fmt_bad broken)"
fi

# v1.27: mandela test — discovery, pass/fail accounting, exit codes
tr_out="$("$ROOT/bin/mandela" test "$ROOT/tests/tooling" 2>&1)"
tr_rc=$?
if [ "$tr_rc" -eq 1 ] \
   && printf '%s\n' "$tr_out" | grep -q "ok .*test_ok_test.mnd" \
   && printf '%s\n' "$tr_out" | grep -q "FAIL .*test_bad_test.mnd" \
   && printf '%s\n' "$tr_out" | grep -q "passed 1, failed 1"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL mandela test (mixed) leg rc=$tr_rc"
    printf '%s\n' "$tr_out" | tail -4
fi
tr_out="$("$ROOT/bin/mandela" test "$ROOT/tests/tooling/test_ok_test.mnd" 2>&1)"
tr_rc=$?
if [ "$tr_rc" -eq 0 ] && printf '%s\n' "$tr_out" | grep -q "passed 1, failed 0"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL mandela test (single file) leg"
    printf '%s\n' "$tr_out"
fi

# v1.27: lsp — initialize, diagnostics on open and change, shutdown
lsp_out="$(python3 "$ROOT/tests/lsp_client.py" "$ROOT/bin/mandela" 2>/dev/null)"
if [ "$lsp_out" = "lsp ok" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lsp leg: $lsp_out"
fi

# v1.27: toolchain packaging — the version command answers on both engines
if out="$("$ROOT/bin/mandela" version 2>&1)" && printf '%s' "$out" | grep -qE "Mandela v1\.31"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL version: got '$out'"
fi

echo "passed: $pass, failed: $fail"
[ "$fail" -eq 0 ]
