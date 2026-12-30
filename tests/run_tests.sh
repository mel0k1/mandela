#!/usr/bin/env bash
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export MANDALA_FFI_TEST=ok42
pass=0
fail=0

export MANDELA_CACHE="$(mktemp -d /tmp/mandela_cache.XXXXXX)"
trap 'rm -rf "$MANDELA_CACHE"' EXIT

for f in "$ROOT"/tests/pos/*.mnd; do
    exp="$f.out"
    case "$f" in
        *stdlib_tasks*|*stdlib_chan*) sched_env="MANDELA_SCHED=coop MANDELA_VTIME=1" ;;
        *) sched_env="" ;;
    esac
    if out="$(env $sched_env "$ROOT/bin/mandela" run "$f" 2>&1)" && [ "$out" = "$(cat "$exp")" ]; then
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

for f in "$ROOT"/tests/pos/*.mnd; do
    exp="$f.out"
    case "$f" in
        *stdlib_tasks*) sched_env="MANDELA_SCHED=coop" ;;
        *) sched_env="" ;;
    esac
    if out="$(env $sched_env MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run "$f" 2>&1)" && [ "$out" = "$(cat "$exp")" ]; then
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

trdir="$(mktemp -d /tmp/mandela_trace.XXXXXX)"
cat > "$trdir/deep.mnd" <<'MND_EOF'
def low(n: int) -> int:
    let xs = [1, 2, 3]
    return xs[n]

def mid(n: int) -> int:
    return low(n + 1)

def main():
    print(mid(2))

main()
MND_EOF
tr_exp="panic: index out of bounds: the len is 3 but the index is 3
stack (most recent first):
  at low ($trdir/deep.mnd:3)
  at mid ($trdir/deep.mnd:6)
  at main ($trdir/deep.mnd:9)"

tr_out="$(MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run "$trdir/deep.mnd" 2>&1)"
if [ "$?" -eq 101 ] && [ "$tr_out" = "$tr_exp" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL trace (interpreter):"
    printf '%s\n' "$tr_out"
fi

tr_out="$("$ROOT/bin/mandela" run "$trdir/deep.mnd" 2>&1)"
if [ "$?" -eq 101 ] && [ "$tr_out" = "$tr_exp" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL trace (C executable):"
    printf '%s\n' "$tr_out"
fi

if "$ROOT/bin/mandela" build "$trdir/deep.mnd" --debug -o "$trdir/deepdbg" >/dev/null 2>&1 && \
        [ -f "$trdir/deepdbg.c" ]; then
    tr_out="$("$trdir/deepdbg" 2>&1)"
    if [ "$?" -eq 101 ] && [ "$tr_out" = "$tr_exp" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL trace (debug build):"
        printf '%s\n' "$tr_out"
    fi
else
    fail=$((fail + 1))
    echo "FAIL debug build: no binary or no kept C source"
fi

cat > "$trdir/div.mnd" <<'MND_EOF'
def low(n: int) -> int:
    return n / n

def main():
    print(low(0))

main()
MND_EOF
if "$ROOT/bin/mandela" build "$trdir/div.mnd" --backend native -o "$trdir/divnat" >/dev/null 2>&1; then
    emap="$(python3 "$ROOT/scripts/elfmap.py" "$trdir/divnat" 2>&1)"
    if printf '%s' "$emap" | grep -qE "^low $trdir/div\.mnd:1 \[0x[0-9a-f]+-0x[0-9a-f]+\]" && \
            printf '%s' "$emap" | grep -q "^<main>"; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL source map: unexpected elfmap output:"
        printf '%s\n' "$emap"
    fi
else
    fail=$((fail + 1))
    echo "FAIL source map: native build failed"
fi
rm -rf "$trdir"

pkroot="$(mktemp -d /tmp/mandela_pkg.XXXXXX)"
git -C "$pkroot" init -q jsonkit
cat > "$pkroot/jsonkit/Mandela.toml" <<'PKG_EOF'
[package]
name = "jsonkit"
version = "1.2.0"

[dependencies]
PKG_EOF
cat > "$pkroot/jsonkit/__init__.mnd" <<'PKG_EOF'
def ver() -> str:
    return "1.2.0"

def greet(name: str) -> str:
    return "hi " + name
PKG_EOF
git -C "$pkroot/jsonkit" add -A
git -C "$pkroot/jsonkit" -c user.name=pkg -c user.email=pkg@local commit -qm v1.2.0
git -C "$pkroot/jsonkit" tag v1.2.0
printf 'def ver() -> str:\n    return "2.0.0"\n' > "$pkroot/jsonkit/__init__.mnd"
git -C "$pkroot/jsonkit" add -A
git -C "$pkroot/jsonkit" -c user.name=pkg -c user.email=pkg@local commit -qm v2.0.0
git -C "$pkroot/jsonkit" tag v2.0.0
mkdir "$pkroot/app"
if ( cd "$pkroot/app" && \
        "$ROOT/bin/mandela" pkg init demo >/dev/null && \
        "$ROOT/bin/mandela" pkg add jsonkit --git "$pkroot/jsonkit" --version "^1.2" >/dev/null && \
        grep -q 'version = "1.2.0"' mandela.lock && \
        grep -q "sha256" mandela.lock && \
        [ -f vendor/jsonkit/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL packages: init/add/lock/vendor"
fi

printf 'import jsonkit\n\ndef main():\n    print(jsonkit.ver())\n    print(jsonkit.greet("world"))\n\nmain()\n' \
    > "$pkroot/app/main.mnd"
pk_out="$( cd "$pkroot/app" && "$ROOT/bin/mandela" run main.mnd 2>&1 )"
if [ "$pk_out" = "1.2.0
hi world" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL packages: run against vendor:"
    printf '%s\n' "$pk_out"
fi

if ( cd "$pkroot/app" && "$ROOT/bin/mandela" pkg verify >/dev/null ) && \
        ( cd "$pkroot/app" && printf '#x\n' >> vendor/jsonkit/__init__.mnd && \
          ! "$ROOT/bin/mandela" pkg verify >/dev/null 2>&1 ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL packages: verify/tamper detection"
fi

if ( cd "$pkroot/app" && "$ROOT/bin/mandela" pkg lock >/dev/null && \
        "$ROOT/bin/mandela" pkg verify >/dev/null ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL packages: relock restores vendor"
fi

if ( cd "$pkroot/app" && \
        ! "$ROOT/bin/mandela" pkg add badkit --git "$pkroot/jsonkit" --version "^9.9" >/dev/null 2>&1 && \
        ! grep -q badkit Mandela.toml ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL packages: impossible constraint must be rejected before touching the manifest"
fi
rm -rf "$pkroot"

ixroot="$(mktemp -d /tmp/mandela_index.XXXXXX)"
mkdir -p "$ixroot/pkgs/strkit"
cat > "$ixroot/pkgs/strkit/Mandela.toml" <<'IDX_EOF'
[package]
name = "strkit"
version = "0.3.0"

[dependencies]
IDX_EOF
cat > "$ixroot/pkgs/strkit/__init__.mnd" <<'IDX_EOF'
def shout(s: str) -> str:
    return s.upper() + "!"

def ver() -> str:
    return "0.3.0"
IDX_EOF
cat > "$ixroot/index.toml" <<'IDX_EOF'
[package."strkit"]
version = "0.3.0"
url = "pkgs/strkit"

[package."mathkit"]
version = "1.4.2"
url = "pkgs/mathkit"
IDX_EOF
mkdir -p "$ixroot/pkgs/mathkit"
cat > "$ixroot/pkgs/mathkit/Mandela.toml" <<'IDX_EOF'
[package]
name = "mathkit"
version = "1.4.2"

[dependencies]
IDX_EOF
printf 'def double(x: int) -> int:\n    return x * 2\n' > "$ixroot/pkgs/mathkit/__init__.mnd"
mkdir "$ixroot/app"
if ( cd "$ixroot/app" && \
        "$ROOT/bin/mandela" pkg init demo >/dev/null && \
        MANDELA_INDEX="$ixroot/index.toml" "$ROOT/bin/mandela" pkg add strkit >/dev/null && \
        grep -q 'index = true' Mandela.toml && \
        grep -q 'index = true' mandela.lock && \
        [ -f vendor/strkit/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: pkg add resolves through the local registry and vendors"
fi

printf 'import strkit\n\ndef main():\n    print(strkit.shout("hi"))\n    print(strkit.ver())\n\nmain()\n' \
    > "$ixroot/app/main.mnd"
ix_out="$( cd "$ixroot/app" && "$ROOT/bin/mandela" run main.mnd 2>&1 )"
if [ "$ix_out" = "HI!
0.3.0" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: build runs against the vendored copy:"
    printf '%s\n' "$ix_out"
fi

if ( cd "$ixroot/app" && "$ROOT/bin/mandela" pkg verify >/dev/null ) && \
        ( cd "$ixroot/app" && \
          ! MANDELA_INDEX="$ixroot/index.toml" "$ROOT/bin/mandela" pkg add noway@1.0 >/dev/null 2>&1 && \
          ! grep -q noway Mandela.toml ) && \
        ( cd "$ixroot/app" && \
          ! MANDELA_INDEX="$ixroot/none.toml" "$ROOT/bin/mandela" pkg add strkit >/dev/null 2>&1 ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: unknown package and missing index must fail with precise errors"
fi

mkdir "$ixroot/app2"
if ( cd "$ixroot/app2" && \
        printf '[package]\nname = "demo2"\nversion = "0.1.0"\n\n[index]\nsource = "../index.toml"\n\n[dependencies]\n' > Mandela.toml && \
        "$ROOT/bin/mandela" pkg add mathkit@1.4.2 >/dev/null && \
        grep -q 'index = true' mandela.lock && \
        [ -f vendor/mathkit/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: [index] source in Mandela.toml drives resolution"
fi

cat > "$ixroot/r2.toml" <<'IDX_EOF'
[package."strkit"]
version = "0.4.0"
url = "pkgs/strkit_next"

[package."wavkit"]
version = "0.9.1"
url = "pkgs/wavkit"
IDX_EOF
mkdir -p "$ixroot/pkgs/strkit_next"
cat > "$ixroot/pkgs/strkit_next/Mandela.toml" <<'IDX_EOF'
[package]
name = "strkit"
version = "0.4.0"

[dependencies]
IDX_EOF
printf 'def ver() -> str:\n    return "0.4.0"\n' > "$ixroot/pkgs/strkit_next/__init__.mnd"
mkdir -p "$ixroot/pkgs/wavkit"
cat > "$ixroot/pkgs/wavkit/Mandela.toml" <<'IDX_EOF'
[package]
name = "wavkit"
version = "0.9.1"

[dependencies]
IDX_EOF
printf 'def ping() -> str:\n    return "pong 0.9.1"\n' > "$ixroot/pkgs/wavkit/__init__.mnd"
mkdir "$ixroot/app3"
if ( cd "$ixroot/app3" && \
        "$ROOT/bin/mandela" pkg init demo3 >/dev/null && \
        MANDELA_INDEX="$ixroot/index.toml:$ixroot/r2.toml" "$ROOT/bin/mandela" pkg add strkit >/dev/null && \
        grep -q 'version = "0.3.0"' mandela.lock && \
        [ -f vendor/strkit/__init__.mnd ] && \
        MANDELA_INDEX="$ixroot/index.toml:$ixroot/r2.toml" "$ROOT/bin/mandela" pkg add wavkit >/dev/null && \
        [ -f vendor/wavkit/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: MANDELA_INDEX registries search in order, first match wins"
fi
err="$( cd "$ixroot/app3" && MANDELA_INDEX="$ixroot/index.toml:$ixroot/r2.toml" "$ROOT/bin/mandela" pkg add nosuchkit 2>&1 )"
if [ $? -ne 0 ] && printf '%s' "$err" | grep -qF "$ixroot/index.toml" && \
        printf '%s' "$err" | grep -qF "$ixroot/r2.toml"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: resolution failure names every searched registry"
    printf '%s\n' "$err"
fi
mkdir "$ixroot/app4"
if ( cd "$ixroot/app4" && \
        printf '[package]\nname = "demo4"\nversion = "0.1.0"\n\n[index]\nsources = ["../r2.toml", "../index.toml"]\n\n[dependencies]\n' > Mandela.toml && \
        "$ROOT/bin/mandela" pkg add strkit >/dev/null && \
        grep -q 'version = "0.4.0"' mandela.lock && \
        grep -q 'index = true' mandela.lock && \
        "$ROOT/bin/mandela" pkg add wavkit >/dev/null && \
        [ -f vendor/wavkit/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: [index] sources array drives resolution order"
fi

mkdir -p "$ixroot/pubsrc"
cat > "$ixroot/pubsrc/Mandela.toml" <<'IDX_EOF'
[package]
name = "pubkit"
version = "0.7.0"

[dependencies]
IDX_EOF
printf 'def tag() -> str:\n    return "pub 0.7.0"\n' > "$ixroot/pubsrc/__init__.mnd"
if ( cd "$ixroot/pubsrc" && MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg publish >/dev/null ) && \
        grep -qF '[package."pubkit"]' "$ixroot/pubindex.toml" && \
        grep -qF 'version = "0.7.0"' "$ixroot/pubindex.toml" && \
        grep -qF "url = \"$ixroot/pubsrc\"" "$ixroot/pubindex.toml"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: publish registers the local package into an empty index"
fi
pub_dup_ok=1
( cd "$ixroot/pubsrc" && MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg publish >/dev/null 2>&1 ) || pub_dup_ok=0
if [ "$pub_dup_ok" = 0 ] && \
        ( cd "$ixroot/pubsrc" && MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg publish --force >/dev/null ) && \
        [ "$(grep -cF 'version = "0.7.0"' "$ixroot/pubindex.toml")" = 1 ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: publish refuses a duplicate version without --force"
fi
printf '[package]\nname = "pubkit"\nversion = "0.8.0"\n\n[dependencies]\n' > "$ixroot/pubsrc/Mandela.toml"
printf 'def tag() -> str:\n    return "pub 0.8.0"\n' > "$ixroot/pubsrc/__init__.mnd"
if ( cd "$ixroot/pubsrc" && MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg publish >/dev/null ) && \
        grep -qF 'version = "0.7.0"' "$ixroot/pubindex.toml" && \
        grep -qF 'version = "0.8.0"' "$ixroot/pubindex.toml" && \
        grep -qF '[[package."pubkit"]]' "$ixroot/pubindex.toml"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: publish keeps earlier versions and stacks the new one"
fi
mkdir -p "$ixroot/pubsrc2"
cat > "$ixroot/pubsrc2/Mandela.toml" <<'IDX_EOF'
[package]
name = "gitkit"
version = "0.2.0"
url = "git@example.local:acme/gitkit.git"

[dependencies]
IDX_EOF
printf 'def tag() -> str:\n    return "git"\n' > "$ixroot/pubsrc2/__init__.mnd"
if ( cd "$ixroot/pubsrc2" && MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg publish >/dev/null ) && \
        grep -qF 'url = "git@example.local:acme/gitkit.git"' "$ixroot/pubindex.toml"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: publish uses the manifest [package] url as the location"
fi
mkdir -p "$ixroot/pubsrc3"
cat > "$ixroot/pubsrc3/Mandela.toml" <<'IDX_EOF'
[package]
name = "localkit"
version = "0.5.0"

[index]
publish = "../pubindex2.toml"

[dependencies]
IDX_EOF
printf 'def tag() -> str:\n    return "local"\n' > "$ixroot/pubsrc3/__init__.mnd"
if ( cd "$ixroot/pubsrc3" && "$ROOT/bin/mandela" pkg publish >/dev/null ) && \
        grep -qF '[package."localkit"]' "$ixroot/pubindex2.toml" && \
        grep -qF "url = \"$ixroot/pubsrc3\"" "$ixroot/pubindex2.toml"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: [index] publish names the registry to write to"
fi
mkdir "$ixroot/app5"
cat > "$ixroot/app5/main.mnd" <<'IDX_EOF'
import pubkit

def main():
    print(pubkit.tag())

main()
IDX_EOF
if ( cd "$ixroot/app5" && \
        "$ROOT/bin/mandela" pkg init demo5 >/dev/null && \
        MANDELA_INDEX="$ixroot/pubindex.toml" "$ROOT/bin/mandela" pkg add pubkit >/dev/null && \
        [ -f vendor/pubkit/__init__.mnd ] && \
        [ "$("$ROOT/bin/mandela" run main.mnd 2>&1)" = "pub 0.8.0" ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL index: pkg add pulls the published version and the program runs"
fi
rm -rf "$ixroot"

ldir="$(mktemp -d /tmp/mandela_lint.XXXXXX)"
mkdir -p "$ldir/sub"
cat > "$ldir/Mandela.toml" <<'LINT_EOF'
[package]
name = "probe"
version = "0.1.0"
caps = [".Fs"]

[lint]
naming = true
LINT_EOF
cat > "$ldir/helper.mnd" <<'LINT_EOF'
def helper_add(a: int, b: int) -> int:
    return a + b
LINT_EOF
cat > "$ldir/bad.mnd" <<'LINT_EOF'
import helper
from helper import helper_add

def BadName(x: int) -> int:
    return helper_add(x, 1)
LINT_EOF
cat > "$ldir/sub/net.mnd" <<'LINT_EOF'
def dial(host: str, port: int) -> int:
    return tcp_connect(host, port)
LINT_EOF

lint_out="$(cd "$ldir" && "$ROOT/bin/mandela" lint bad.mnd 2>&1)"
if printf '%s\n' "$lint_out" | grep -q "warning: unused import \`helper\`" && \
        printf '%s\n' "$lint_out" | grep -q "def \`BadName\` should be snake_case" && \
        ! printf '%s\n' "$lint_out" | grep -q "tcp_connect"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: unused import and naming rules"
    printf '%s\n' "$lint_out"
fi

if ( cd "$ldir" && "$ROOT/bin/mandela" lint bad.mnd >/dev/null 2>&1 ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: warnings must not fail the run without --deny"
fi

if ( cd "$ldir" && ! "$ROOT/bin/mandela" lint bad.mnd --deny >/dev/null 2>&1 ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: --deny turns warnings into a failing exit code"
fi

lint_out="$(cd "$ldir" && "$ROOT/bin/mandela" lint sub 2>&1)"
if printf '%s\n' "$lint_out" | grep -q "uses capability .Net which is not declared"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: undeclared capability warning"
    printf '%s\n' "$lint_out"
fi

printf '[package]\nname = "probe"\nversion = "0.1.0"\ncaps = [".Fs", ".Db"]\n\n[lint]\nnaming = true\n' \
    > "$ldir/Mandela.toml"
lint_out="$(cd "$ldir" && "$ROOT/bin/mandela" lint sub 2>&1)"
if printf '%s\n' "$lint_out" | grep -q "unknown capability \`.Db\`" && \
        printf '%s\n' "$lint_out" | grep -q "uses capability .Net"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: unknown capability warning"
    printf '%s\n' "$lint_out"
fi

printf '[package]\nname = "probe"\nversion = "0.1.0"\n\n[lint]\nnaming = false\ncaps = false\n' \
    > "$ldir/Mandela.toml"
lint_out="$(cd "$ldir" && "$ROOT/bin/mandela" lint bad.mnd 2>&1)"
if ! printf '%s\n' "$lint_out" | grep -q "should be snake_case" && \
        printf '%s\n' "$lint_out" | grep -q "unused import"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: [lint] toggles switch the rules off"
    printf '%s\n' "$lint_out"
fi

if "$ROOT/bin/mandela" lint "$ROOT/src" >/dev/null 2>&1 && \
        "$ROOT/bin/mandela" lint "$ROOT/stdlib" >/dev/null 2>&1 && \
        "$ROOT/bin/mandela" lint "$ROOT/examples" >/dev/null 2>&1; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lint: the compiler tree lints clean"
fi
rm -rf "$ldir"

wsroot="$(mktemp -d /tmp/mandela_ws.XXXXXX)"
mkdir -p "$wsroot/pkg/core" "$wsroot/apps/cli"
cat > "$wsroot/Mandela.workspace" <<'WS_EOF'
[workspace]
name = "wsprobe"
members = ["pkg/**", "apps/*"]
WS_EOF
cat > "$wsroot/pkg/core/Mandela.toml" <<'WS_EOF'
[package]
name = "core"
version = "0.2.0"

[dependencies]
WS_EOF
printf 'def core_twice(x: int) -> int:\n    return x + x\n' > "$wsroot/pkg/core/__init__.mnd"
cat > "$wsroot/apps/cli/Mandela.toml" <<'WS_EOF'
[package]
name = "cli"
version = "0.1.0"

[dependencies]
core = { path = "../../pkg/core" }
WS_EOF
printf 'from core import core_twice\n\nprint(core_twice(20))\n' > "$wsroot/apps/cli/cli.mnd"
printf 'print("ws test ok")\n' > "$wsroot/apps/cli/test_ws.mnd"

if ( cd "$wsroot" && "$ROOT/bin/mandela" pkg lock >/dev/null && \
        grep -q 'member = "cli"' mandela.lock && \
        [ -f vendor/core/__init__.mnd ] ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: shared lockfile and vendor at the root"
fi

if ( cd "$wsroot" && "$ROOT/bin/mandela" pkg verify >/dev/null ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: pkg verify over members"
fi

ws_out="$(cd "$wsroot" && "$ROOT/bin/mandela" workspace check 2>&1)"
if [ $? -eq 0 ] && printf '%s\n' "$ws_out" | grep -q "=== cli (" && \
        printf '%s\n' "$ws_out" | grep -q "workspace: 2 member(s), 0 failed"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: check over members with MANDELA_VENDOR imports"
    printf '%s\n' "$ws_out"
fi

ws_out="$(cd "$wsroot" && "$ROOT/bin/mandela" workspace test 2>&1)"
if printf '%s\n' "$ws_out" | grep -q "workspace: 2 member(s), 0 failed" && \
        printf '%s\n' "$ws_out" | grep -q "test_ws.mnd"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: test over members"
    printf '%s\n' "$ws_out"
fi

printf 'broken )(\n' > "$wsroot/apps/cli/bad.mnd"
if ( cd "$wsroot" && ! "$ROOT/bin/mandela" workspace check >/dev/null 2>&1 ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: failing member turns the run red"
fi
rm "$wsroot/apps/cli/bad.mnd"

if ( cd "$wsroot" && printf '#x\n' >> vendor/core/__init__.mnd && \
        ! "$ROOT/bin/mandela" pkg verify >/dev/null 2>&1 && \
        "$ROOT/bin/mandela" pkg lock >/dev/null && \
        "$ROOT/bin/mandela" pkg verify >/dev/null ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: tamper detection and relock restore"
fi

if ( cd "$wsroot/apps/cli" && sed -i '/^core = /d' Mandela.toml && \
        ! "$ROOT/bin/mandela" pkg verify >/dev/null 2>&1 && \
        "$ROOT/bin/mandela" pkg lock >/dev/null && \
        "$ROOT/bin/mandela" pkg verify >/dev/null ); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL workspace: member manifest freshness and lock from a nested dir"
fi
rm -rf "$wsroot"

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
        case "$f" in
            *stdlib_tasks*|*stdlib_chan*) sched_env="MANDELA_SCHED=coop MANDELA_VTIME=1" ;;
            *) sched_env="" ;;
        esac
        if build_out="$(env $sched_env "$ROOT/bin/mandela" build "$f" -o "$bin" 2>&1)"; then
            if nat_out="$(env $sched_env "$bin" 2>&1)" && [ "$nat_out" = "$(cat "$f.out")" ]; then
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

if command -v "${CC:-cc}" >/dev/null 2>&1; then
    vbin="$(mktemp /tmp/mandela_vt.XXXXXX)"
    vt_start="$(date +%s%3N)"
    vt_reason=""
    if MANDELA_VTIME=1 "$ROOT/bin/mandela" build "$ROOT/tests/pos/stdlib_tasks.mnd" -o "$vbin" >/dev/null 2>&1; then
        vt_out="$(MANDELA_VTIME=1 "$vbin" 2>&1)"
        if [ "$vt_out" != "$(cat "$ROOT/tests/pos/stdlib_tasks.mnd.out")" ]; then
            vt_reason="output differs from the golden real-clock run"
        fi
    else
        vt_reason="C-backend build failed"
    fi
    vt_ms=$(( $(date +%s%3N) - vt_start ))
    if [ -z "$vt_reason" ] && [ "$vt_ms" -lt 8000 ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        if [ -n "$vt_reason" ]; then
            echo "FAIL vtime: stdlib_tasks under MANDELA_VTIME=1: $vt_reason"
        else
            echo "FAIL vtime: stdlib_tasks under MANDELA_VTIME=1 took ${vt_ms}ms (virtual clock did not engage)"
        fi
    fi
    vcbin="$(mktemp /tmp/mandela_vt.XXXXXX)"
    vc_reason=""
    if MANDELA_VTIME=1 "$ROOT/bin/mandela" build "$ROOT/tests/pos/stdlib_chan.mnd" -o "$vcbin" >/dev/null 2>&1; then
        vc_out="$(MANDELA_VTIME=1 "$vcbin" 2>&1)"
        if [ "$vc_out" != "$(cat "$ROOT/tests/pos/stdlib_chan.mnd.out")" ]; then
            vc_reason="output differs from the golden real-clock run"
        fi
    else
        vc_reason="C-backend build failed"
    fi
    if [ -z "$vc_reason" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL vtime: stdlib_chan under MANDELA_VTIME=1: $vc_reason"
    fi
    rm -f "$vbin" "$vcbin"
fi

if command -v "${CC:-cc}" >/dev/null 2>&1; then
    cp1="$(mktemp /tmp/mandela_coop.XXXXXX)"
    cp_start="$(date +%s%3N)"
    cp_reason=""
    if MANDELA_SCHED=coop "$ROOT/bin/mandela" build "$ROOT/tests/pos/stdlib_tasks.mnd" -o "$cp1" >/dev/null 2>&1; then
        cp_out="$(MANDELA_SCHED=coop "$cp1" 2>&1)"
        if [ "$cp_out" != "$(cat "$ROOT/tests/pos/stdlib_tasks.mnd.out")" ]; then
            cp_reason="output differs from the golden run"
        fi
    else
        cp_reason="C-backend build failed"
    fi
    cp_ms=$(( $(date +%s%3N) - cp_start ))
    if [ -z "$cp_reason" ] && [ "$cp_ms" -lt 8000 ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        if [ -n "$cp_reason" ]; then
            echo "FAIL coop: stdlib_tasks under MANDELA_SCHED=coop: $cp_reason"
        else
            echo "FAIL coop: stdlib_tasks under MANDELA_SCHED=coop took ${cp_ms}ms (fibers did not engage)"
        fi
    fi
    cp2="$(mktemp /tmp/mandela_coop.XXXXXX)"
    cp2_reason=""
    if MANDELA_SCHED=coop "$ROOT/bin/mandela" build "$ROOT/tests/pos/stdlib_chan.mnd" -o "$cp2" >/dev/null 2>&1; then
        cp2_out="$(MANDELA_SCHED=coop "$cp2" 2>&1)"
        if [ "$cp2_out" != "$(cat "$ROOT/tests/pos/stdlib_chan.mnd.out")" ]; then
            cp2_reason="output differs from the golden run"
        fi
    else
        cp2_reason="C-backend build failed"
    fi
    if [ -z "$cp2_reason" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL coop: stdlib_chan under MANDELA_SCHED=coop: $cp2_reason"
    fi
    rm -f "$cp1" "$cp2"
fi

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

if command -v "${CC:-cc}" >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    s0dir="$(mktemp -d /tmp/mandela_s0.XXXXXX)"
    if python3 "$ROOT/bootstrap/mandela.py" "$ROOT/src/main.mnd" -- build "$ROOT/src/main.mnd" > "$s0dir/seed.c" 2>/dev/null; then
        "$ROOT/bin/mandela" build "$ROOT/src/main.mnd" --emit c -o "$s0dir/self.c" >/dev/null 2>&1
        if [ -e "$s0dir/seed.c" ] && [ -e "$s0dir/self.c" ] && \
                cmp -s "$s0dir/seed.c" "$s0dir/self.c"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL stage0: hosted seed C differs from the compiler's own emission"
        fi
    else
        fail=$((fail + 1))
        echo "FAIL stage0: the python-hosted seed does not compile"
    fi
    rm -rf "$s0dir"
    saved_bin=""
    if [ -x "$ROOT/build/mandela-bin" ]; then
        saved_bin="$ROOT/build/mandela-bin"
        mv "$saved_bin" "$ROOT/build/mandela-bin.saved"
    fi
    if out="$("$ROOT/bin/mandela" version 2>&1)" && \
            printf '%s' "$out" | grep -qE "Mandela v[0-9]+\.[0-9]+" && \
            [ -x "$ROOT/build/mandela-bin" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL stage0: wrapper did not self-build mandela-bin (got '$out')"
    fi
    rm -f "$ROOT/build/mandela-bin.saved"
fi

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
if "$ROOT/bin/mandela" fmt --check "$ROOT/src" "$ROOT/stdlib" "$ROOT/examples" >/dev/null 2>&1; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL fmt (dir mode): fmt --check over src/stdlib/examples"
fi
rm -rf "$tmpd"
if [ "$fmt_bad" -eq 0 ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL fmt over $fmt_n pos files ($fmt_bad broken)"
fi

doc_tmp="$(mktemp)"
if "$ROOT/bin/mandela" doc "$ROOT/tests/doclib.mnd" | cmp -s - "$ROOT/tests/doclib.mnd.md"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL doc: generated reference differs from the golden markdown"
fi
if "$ROOT/bin/mandela" doc "$ROOT/tests/doclib.mnd" -o "$doc_tmp" && cmp -s "$doc_tmp" "$ROOT/tests/doclib.mnd.md"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL doc (-o): file output differs from the golden markdown"
fi
rm -rf "$doc_tmp"

if "$ROOT/bin/mandela" doc "$ROOT/stdlib/collections.mnd" | grep -qF '### `heap_pop_int(h: HeapInt) -> int`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/strings.mnd" | grep -qF '### `parse_int(s: str) -> Result[int,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/json.mnd" | grep -qF '### `json_parse(s: str) -> Result[JsonVal,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/encoding.mnd" | grep -qF '### `b64_decode(s: str) -> Result[list[int],str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/csv.mnd" | grep -qF '### `csv_emit(rows: list[list[str]], sep: str) -> str`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/random.mnd" | grep -qF '### `rng_next(r: Rng) -> int`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/mathx.mnd" | grep -qF '### `sqrt_int(n: int) -> int`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/timefmt.mnd" | grep -qF '### `iso_to_epoch(s: str) -> Result[int,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/argparse.mnd" | grep -qF '### `args_parse(argv: list[str], value_flags: list[str]) -> Result[Args,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/log.mnd" | grep -qF '### `log_line(level: int, msg: str) -> str`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/toml.mnd" | grep -qF '### `toml_parse(s: str) -> Result[dict[str,TomlVal],str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/path.mnd" | grep -qF '### `path_rel(p: str, base: str) -> str`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/iter.mnd" | grep -qF '### `iter_reduce_int(xs: list[int], init: int, f: fn(int,int)->int) -> int`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/chan.mnd" | grep -qF '### `chan_recv[T](c: Chan[T]) -> Result[T,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/proptest.mnd" | grep -qF '### `prop_int(name: str, seed: int, runs: int, f: fn(int)->bool) -> PropRes`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib/tasks.mnd" | grep -qF '### `task_race_int(fs: list[fn()->int]) -> Result[int,str]`' \
   && "$ROOT/bin/mandela" doc "$ROOT/stdlib" | grep -q "# module strings"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL doc (stdlib): library reference incomplete"
fi

## doc dir index (v2.4.0): the summary carries module and declaration
## anchors, two runs are byte-identical, links match generated headings.
doc_idx1="$(mktemp)"
doc_idx2="$(mktemp)"
"$ROOT/bin/mandela" doc "$ROOT/stdlib" -o "$doc_idx1" >/dev/null 2>&1
"$ROOT/bin/mandela" doc "$ROOT/stdlib" -o "$doc_idx2" >/dev/null 2>&1
if grep -qF 'Contents:' "$doc_idx1" \
   && grep -qFe '- [`json`](#module-json)' "$doc_idx1" \
   && grep -qFe '- [`struct Args`](#struct-args)' "$doc_idx1" \
   && grep -qFe '- [`json_parse(s: str) -> Result[JsonVal,str]`](#json_parses-str---resultjsonvalstr)' "$doc_idx1" \
   && grep -qF '# module json' "$doc_idx1" \
   && cmp -s "$doc_idx1" "$doc_idx2"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL doc (dir index): contents list missing, anchor wrong, or nondeterministic"
fi
rm -f "$doc_idx1" "$doc_idx2"

mp_tmp="$(mktemp)"
mp_tmp2="$(mktemp)"
"$ROOT/bin/mandela" map "$ROOT/tests/doclib.mnd" -o "$mp_tmp" >/dev/null 2>&1
"$ROOT/bin/mandela" map "$ROOT/tests/doclib.mnd" --docs -o "$mp_tmp2" >/dev/null 2>&1
if grep -qF 'def greet(name: str) -> str' "$mp_tmp" \
   && grep -qF 'const LIMIT: int' "$mp_tmp" \
   && grep -qF 'struct Named' "$mp_tmp" \
   && grep -qF '  label: str' "$mp_tmp" \
   && grep -qF '  def show() -> str' "$mp_tmp" \
   && grep -qF 'enum Mode' "$mp_tmp" \
   && grep -qF '  pool(limit: int)' "$mp_tmp" \
   && ! grep -qF 'Warm greeting.' "$mp_tmp" \
   && grep -qF '  > Warm greeting.' "$mp_tmp2" \
   && grep -qF '> Sample library used by the doc-generator test leg: exercises' "$mp_tmp2" \
   && grep -qF '  > Internal helper, still documented.' "$mp_tmp2" \
   && cmp -s "$mp_tmp" <("$ROOT/bin/mandela" map "$ROOT/tests/doclib.mnd"); then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL map: file outline wrong, docs leak without --docs or output nondeterministic"
fi
mp_dir1="$(mktemp)"
mp_dir2="$(mktemp)"
"$ROOT/bin/mandela" map "$ROOT/stdlib" -o "$mp_dir1" >/dev/null 2>&1
"$ROOT/bin/mandela" map "$ROOT/stdlib" -o "$mp_dir2" >/dev/null 2>&1
if head -1 "$mp_dir1" | grep -qF '# stdlib' \
   && grep -qF '## chan' "$mp_dir1" \
   && grep -qF 'def chan_send[T](c: Chan[T], v: T) -> bool' "$mp_dir1" \
   && grep -qF 'struct Set[T]' "$mp_dir1" \
   && cmp -s "$mp_dir1" "$mp_dir2"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL map (dir): module outline missing or nondeterministic"
fi
rm -f "$mp_tmp" "$mp_tmp2" "$mp_dir1" "$mp_dir2"

## test runner (v2.5.0): --list, --filter, failure report and --last
## rerun, the report refreshed after every run.
tr_tmp="$(mktemp -d /tmp/mandela_runner.XXXXXX)"
mkdir -p "$tr_tmp/sub"
printf 'print("alpha ok")\n' > "$tr_tmp/test_alpha.mnd"
printf 'print("beta ok")\n' > "$tr_tmp/sub/test_beta.mnd"
printf 'print("gamma ok")\n' > "$tr_tmp/test_gamma.mnd"
printf 'fatal("delta boom")\n' > "$tr_tmp/test_delta.mnd"
printf 'print("not a test")\n' > "$tr_tmp/other.mnd"
list_out="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test . --list)"
filter_out="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test . --filter sub/ 2>&1)"
all_out="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test . 2>&1)"
last_out="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test --last 2>&1)"
if printf '%s' "$list_out" | grep -qF './sub/test_beta.mnd' \
   && printf '%s' "$list_out" | grep -qF '4 tests' \
   && ! printf '%s' "$list_out" | grep -qF 'other.mnd' \
   && printf '%s' "$filter_out" | grep -qF 'test result: passed 1, failed 0' \
   && printf '%s' "$all_out" | grep -qF 'test result: passed 3, failed 1' \
   && [ "$(cat "$tr_tmp/.mandela_test_last")" = "./test_delta.mnd" ] \
   && printf '%s' "$last_out" | grep -qF 'test result: passed 0, failed 1'; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL test runner: list, filter, report or --last wrong"
    echo "--- list ---"; printf '%s\n' "$list_out"
    echo "--- all ---"; printf '%s\n' "$all_out"
    echo "--- last ---"; printf '%s\n' "$last_out"
fi
printf 'print("delta fixed")\n' > "$tr_tmp/test_delta.mnd"
fix_out="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test --last 2>&1)"
noout="$(cd "$tr_tmp" && "$ROOT/bin/mandela" test --last 2>&1)"
if printf '%s' "$fix_out" | grep -qF 'test result: passed 1, failed 0' \
   && [ ! -s "$tr_tmp/.mandela_test_last" ] \
   && [ "$noout" = "no failed tests" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL test runner: --last did not clear the fixed failure"
    echo "--- fix ---"; printf '%s\n' "$fix_out"
    echo "--- none ---"; printf '%s\n' "$noout"
fi
rm -rf "$tr_tmp"

## check directory (v3.0.0): project check walks .mnd files, reports
## per-file status and exits 1 on any failure; the checker memo
## verifies shared imports once per run.
cd_tmp="$(mktemp -d /tmp/mandela_chk.XXXXXX)"
mkdir -p "$cd_tmp/sub"
printf 'def tag() -> str:\n    return "v1"\n' > "$cd_tmp/util.mnd"
printf 'import util\n\nprint(util.tag())\n' > "$cd_tmp/a.mnd"
printf 'import util\n\ndef twice(s: str) -> str:\n    return s + s\n' > "$cd_tmp/b.mnd"
printf 'def broken():\n    let x: int = "no"\n' > "$cd_tmp/sub/c.mnd"
dir_out="$(cd "$cd_tmp" && "$ROOT/bin/mandela" check . 2>&1)"
dir_rc=$?
printf 'def tag() -> str:\n    return "v2"\n' > "$cd_tmp/util.mnd"
printf 'def broken():\n    let x: int = 1\n' > "$cd_tmp/sub/c.mnd"
fix_out="$(cd "$cd_tmp" && "$ROOT/bin/mandela" check . 2>&1)"
if [ "$dir_rc" = "1" ] \
   && printf '%s' "$dir_out" | grep -qF '=== ./a.mnd ok' \
   && printf '%s' "$dir_out" | grep -qF '=== ./b.mnd ok' \
   && printf '%s' "$dir_out" | grep -qF '=== ./sub/c.mnd fail' \
   && printf '%s' "$dir_out" | grep -qF 'checked 4 files: 3 ok, 1 failed' \
   && printf '%s\n' "$fix_out" | grep -qF 'checked 4 files: 4 ok, 0 failed' \
   && ! printf '%s' "$fix_out" | grep -qF '.mnd fail'; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL check dir: project check status or memo invalidation wrong"
    echo "--- dir ---"; printf '%s\n' "$dir_out"
    echo "--- fix ---"; printf '%s\n' "$fix_out"
fi
rm -rf "$cd_tmp"

## fmt --check (v2.1.0): formatted files pass silently, a misformatted
## copy is rejected with exit 1.
tmpfmt="$(mktemp /tmp/mandela_fmtchk.XXXXXX.mnd)"
printf 'def main():\n  print(1)\n\nmain()\n' > "$tmpfmt"
if "$ROOT/bin/mandela" fmt --check "$tmpfmt" >/dev/null 2>&1; then
    fail=$((fail + 1))
    echo "FAIL fmt --check: misformatted file accepted"
else
    pass=$((pass + 1))
fi
"$ROOT/bin/mandela" fmt -w "$tmpfmt" >/dev/null 2>&1
if "$ROOT/bin/mandela" fmt --check "$tmpfmt" >/dev/null 2>&1; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL fmt --check: freshly formatted file rejected"
fi
rm -f "$tmpfmt"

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

lsp_out="$(python3 "$ROOT/tests/lsp_client.py" "$ROOT/bin/mandela" 2>/dev/null)"
if [ "$lsp_out" = "lsp ok" ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL lsp leg: $lsp_out"
fi

# regression: qualified and from-imported module globals must survive
# skip-file checking -- the launcher's warm check cache re-checks a
# program with its already-verified modules skipped, and their
# top-level lets and consts still have to bind (v1.48 core fix)
gs_dir="$(mktemp -d /tmp/mandela_skipreg.XXXXXX)"
cat > "$gs_dir/lib.mnd" <<'GS_EOF'
##! Counter module for the skip-file regression leg.
let mut g: int = 5

def bump():
    g = g + 1
GS_EOF
cat > "$gs_dir/prog.mnd" <<'GS_EOF'
import lib
from lib import g, bump

bump()
print(lib.g)
print(g)
GS_EOF
sk1="$(sha256sum "$gs_dir/lib.mnd" | awk '{print $1}')"
printf '%s|%s\n' "$gs_dir/lib.mnd" "$sk1" > "$gs_dir/skipf.txt"
gs_rc=0
gs_out="$(cd "$gs_dir" && "$ROOT/bin/mandela" check prog.mnd --skip-file "$gs_dir/skipf.txt" --report 2>&1)" || gs_rc=1
if printf '%s\n' "$gs_out" | grep -q "error\["; then gs_rc=1; fi
(cd "$gs_dir" && "$ROOT/bin/mandela" check prog.mnd --skip-file "$gs_dir/skipf.txt" >/dev/null 2>&1) || gs_rc=1
(cd "$gs_dir" && "$ROOT/bin/mandela" check prog.mnd >/dev/null 2>&1) || gs_rc=1
# warm the launcher's check cache, then re-check through it: the
# second pass runs with the module skipped
(cd "$gs_dir" && "$ROOT/bin/mandela" check prog.mnd >/dev/null 2>&1) || gs_rc=1
if [ "$gs_rc" -eq 0 ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL skip-file globals leg"
    printf '%s\n' "$gs_out"
fi
rm -rf "$gs_dir"

# regression: module globals read through qualified and from-imported
# views must be live in both engines (v1.48 core fix)
lg_out="$("$ROOT/bin/mandela" run "$ROOT/tests/mod/globals_m1/main.mnd" 2>&1)"
lg_exp="$(cat "$ROOT/tests/mod/globals_m1/out")"
lg_rc=0
[ "$lg_out" = "$lg_exp" ] || lg_rc=1
lg_out="$(MANDALA_BOOTSTRAP=1 "$ROOT/bin/mandela" run "$ROOT/tests/mod/globals_m1/main.mnd" 2>&1)"
[ "$lg_out" = "$lg_exp" ] || lg_rc=1
if [ "$lg_rc" -eq 0 ]; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL live module globals leg"
    printf '%s\n' "$lg_out"
fi

if out="$("$ROOT/bin/mandela" version 2>&1)" && printf '%s' "$out" | grep -qE "Mandela v[0-9]+\.[0-9]+"; then
    pass=$((pass + 1))
else
    fail=$((fail + 1))
    echo "FAIL version: got '$out'"
fi

tgt_mnd="$(mktemp /tmp/mandela_tgt.XXXXXX.mnd)"
printf 'def main():\n    print("targets ok")\n\nmain()\n' > "$tgt_mnd"
tgt_exp="targets ok"

if tbin="$(mktemp /tmp/mandela_t64.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" >/dev/null 2>&1 && \
            [ "$("$tbin" 2>&1)" = "$tgt_exp" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL targets: default x86_64 build"
    fi
    rm -f "$tbin"
fi

if tbin="$(mktemp /tmp/mandela_ta64.XXXXXX)" && command -v od >/dev/null 2>&1; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" --freestanding --target aarch64-linux >/dev/null 2>&1 && \
            [ "$(od -An -tx1 -j18 -N2 "$tbin" | tr -d ' ')" = "b700" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL targets: aarch64-linux cross build"
    fi
    rm -f "$tbin"
fi

if tbin="$(mktemp /tmp/mandela_tx64.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" --freestanding --target x86_64-linux >/dev/null 2>&1 && \
            [ "$("$tbin" 2>&1)" = "$tgt_exp" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL targets: x86_64-linux freestanding build"
    fi
    rm -f "$tbin"
fi

if tbin="$(mktemp /tmp/mandela_tbad.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" --freestanding --target sparc-linux >/dev/null 2>&1; then
        fail=$((fail + 1))
        echo "FAIL targets: unknown triple accepted"
    else
        pass=$((pass + 1))
    fi
    rm -f "$tbin"
fi

if tbin="$(mktemp /tmp/mandela_tstat.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" --static >/dev/null 2>&1 && \
            [ "$("$tbin" 2>&1)" = "$tgt_exp" ]; then
        if command -v ldd >/dev/null 2>&1 && \
                ! ldd "$tbin" 2>&1 | grep -q "not a dynamic executable"; then
            fail=$((fail + 1))
            echo "FAIL targets: --static build links dynamically"
        else
            pass=$((pass + 1))
        fi
    else
        fail=$((fail + 1))
        echo "FAIL targets: --static build"
    fi
    rm -f "$tbin"
fi

if tbin="$(mktemp /tmp/mandela_tmin.XXXXXX)" && dbin="$(mktemp /tmp/mandela_tdfl.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$tgt_mnd" -o "$dbin" >/dev/null 2>&1 && \
            "$ROOT/bin/mandela" build "$tgt_mnd" -o "$tbin" --minsize >/dev/null 2>&1 && \
            [ "$("$tbin" 2>&1)" = "$tgt_exp" ] && \
            [ "$(wc -c < "$tbin")" -lt "$(wc -c < "$dbin")" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL targets: --minsize build"
    fi
    rm -f "$tbin" "$dbin"
fi
rm -f "$tgt_mnd"

mc_mnd="$(mktemp /tmp/mandela_mc.XXXXXX.mnd)"
cat > "$mc_mnd" <<'MC_EOF'
def total(xs: list[int]) -> int:
    let mut s: int = 0
    for x in xs:
        s = s + x
    return s

def main():
    let xs: list[int] = [1, 2, 3]
    push(xs, 4)
    print(len(xs))
    print(total(xs))
    xs[0] = 10
    print(xs[0] + xs[3])
    print(pop(xs))
    print(len(xs))
    let ys: list[int] = []
    for i in range(5):
        push(ys, i * i)
    let mut acc: int = 0
    for v in ys:
        acc = acc + v
    print(acc)
    let zs: list[int] = []
    print(len(zs))

main()
MC_EOF
mc_exp="$("$ROOT/bin/mandela" run "$mc_mnd" 2>&1)"
if mc_bin="$(mktemp /tmp/mandela_mcx.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$mc_mnd" --backend native -o "$mc_bin" >/dev/null 2>&1 && \
            [ "$("$mc_bin" 2>&1)" = "$mc_exp" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL mc lists: native backend output differs from the interpreter"
        printf '%s\n' "$mc_exp"
        printf '%s\n' "$("$mc_bin" 2>&1)"
    fi
    if "$ROOT/bin/mandela" build "$mc_mnd" --backend native -o "$mc_bin" --target aarch64-linux >/dev/null 2>&1 && \
            [ "$(od -An -tx1 -j18 -N2 "$mc_bin" | tr -d ' ')" = "b700" ]; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL mc lists: aarch64 cross build"
    fi
    rm -f "$mc_bin"
fi
mc_panic_mnd="$(mktemp /tmp/mandela_mcp.XXXXXX.mnd)"
mc_panic_exp="$(mktemp /tmp/mandela_mce.XXXXXX)"
printf 'def main():\n    let xs: list[int] = [1, 2]\n    print(xs[5])\n\nmain()\n' > "$mc_panic_mnd"
printf 'index out of bounds: the len is 2 but the index is 5\n' > "$mc_panic_exp"
if mc_bin="$(mktemp /tmp/mandela_mcb.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$mc_panic_mnd" --backend native -o "$mc_bin" >/dev/null 2>&1; then
        out="$("$mc_bin" 2>&1)"
        rc=$?
        if [ "$rc" -eq 101 ] && printf '%s' "$out" | grep -qF "$(cat "$mc_panic_exp")"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL mc lists: index panic wrong (rc=$rc)"
            printf '%s\n' "$out"
        fi
    else
        fail=$((fail + 1))
        echo "FAIL mc lists: panic fixture build failed"
    fi
    rm -f "$mc_bin"
fi
printf 'def main():\n    let xs: list[int] = []\n    print(pop(xs))\n\nmain()\n' > "$mc_panic_mnd"
printf 'pop from an empty list\n' > "$mc_panic_exp"
if mc_bin="$(mktemp /tmp/mandela_mcb.XXXXXX)"; then
    if "$ROOT/bin/mandela" build "$mc_panic_mnd" --backend native -o "$mc_bin" >/dev/null 2>&1; then
        out="$("$mc_bin" 2>&1)"
        rc=$?
        if [ "$rc" -eq 101 ] && printf '%s' "$out" | grep -qF "$(cat "$mc_panic_exp")"; then
            pass=$((pass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL mc lists: pop panic wrong (rc=$rc)"
            printf '%s\n' "$out"
        fi
    else
        fail=$((fail + 1))
        echo "FAIL mc lists: pop fixture build failed"
    fi
    rm -f "$mc_bin"
fi
rm -f "$mc_mnd" "$mc_panic_mnd" "$mc_panic_exp"

if command -v "${CC:-cc}" >/dev/null 2>&1; then
    libdir="$(mktemp -d /tmp/mandela_lib.XXXXXX)"
    libout="$libdir/libabi.so"
    if "$ROOT/bin/mandela" build "$ROOT/tests/tooling/lib_abi.mnd" --emit lib -o "$libout" >/dev/null 2>&1; then
        cat > "$libdir/driver.c" <<'DRVEOF'
#include <stdio.h>
#include <dlfcn.h>
typedef long long (*i2)(long long, long long);
typedef long long (*i1)(long long);
typedef double (*f2)(double, double);
typedef const char *(*ss)(const char *);
typedef int (*i3)(long long, long long, long long);
int main(void) {
    void *h = dlopen(MND_LIB_PATH, RTLD_NOW);
    if (!h) { printf("dlopen: %s\n", dlerror()); return 1; }
    i2 add = (i2)dlsym(h, "add");
    i1 fact = (i1)dlsym(h, "fact");
    ss greeting = (ss)dlsym(h, "greeting");
    f2 ratio = (f2)dlsym(h, "ratio");
    i3 between = (i3)dlsym(h, "between");
    if (!add || !fact || !greeting || !ratio || !between) {
        printf("dlsym failed\n");
        return 1;
    }
    printf("%lld\n", add(20, 22));
    printf("%lld\n", fact(5));
    printf("%s\n", greeting("mandela"));
    printf("%.1f\n", ratio(10.0, 4.0));
    printf("%d\n", between(5, 1, 10));
    return 0;
}
DRVEOF
        if "$CC_BIN" -DMND_LIB_PATH="\"$libout\"" -o "$libdir/driver" \
                "$libdir/driver.c" -ldl >/dev/null 2>&1 && \
                "$libdir/driver" > "$libdir/out" 2>/dev/null; then
            printf '42\n120\nhi, mandela!\n2.5\n1\n' > "$libdir/exp"
            if cmp -s "$libdir/out" "$libdir/exp"; then
                pass=$((pass + 1))
            else
                fail=$((fail + 1))
                echo "FAIL exported ABI: driver output differs"
                diff "$libdir/exp" "$libdir/out" | head -8
            fi
        else
            fail=$((fail + 1))
            echo "FAIL exported ABI: driver build or run failed"
        fi
    else
        fail=$((fail + 1))
        echo "FAIL exported ABI: could not build the shared library"
    fi
    nlout="$("$ROOT/bin/mandela" build "$ROOT/tests/tooling/lib_abi.mnd" --backend native --emit lib 2>&1)"
    if printf '%s' "$nlout" | grep -q "shared libraries use the C backend"; then
        pass=$((pass + 1))
    else
        fail=$((fail + 1))
        echo "FAIL exported ABI: native backend accepted --emit lib"
    fi
    rm -rf "$libdir"
fi

if command -v python3 >/dev/null 2>&1; then
    dpass=0
    for cfg in "5150 10 24" "2026 10 30"; do
        dseed="${cfg%% *}"
        drest="${cfg#* }"
        dcount="${drest%% *}"
        dstmts="${drest#* }"
        if dout="$(python3 "$ROOT/scripts/diffgen.py" --seed "$dseed" --count "$dcount" --stmts "$dstmts" --quiet 2>&1)"; then
            dpass=$((dpass + dcount))
        else
            dfail="$(printf '%s\n' "$dout" | tail -1 | sed -n 's/.*fail=\([0-9]*\).*/\1/p')"
            [ -n "$dfail" ] || dfail=1
            fail=$((fail + dfail))
            echo "FAIL diffgen leg (seed $dseed): $dfail programs diverged from the oracle"
            printf '%s\n' "$dout" | tail -6
        fi
    done
    echo "diffgen leg: $dpass programs, oracle-checked on both engines"
    pass=$((pass + dpass))
fi

if command -v python3 >/dev/null 2>&1; then
    mpass=0
    for cfg in "71 15" "137 15"; do
        mseed="${cfg%% *}"
        mcount="${cfg#* }"
        if mout="$(python3 "$ROOT/scripts/mutgen.py" --seed "$mseed" --count "$mcount" --quiet 2>&1)"; then
            mpass=$((mpass + mcount))
        else
            mfail="$(printf '%s\n' "$mout" | tail -1 | sed -n 's/.*fail=\([0-9]*\).*/\1/p')"
            [ -n "$mfail" ] || mfail=1
            fail=$((fail + mfail))
            echo "FAIL mutgen leg (seed $mseed): $mfail false predictions"
            printf '%s\n' "$mout" | tail -6
        fi
    done
    echo "mutgen leg: $mpass mutants, zero false predictions"
    pass=$((pass + mpass))
fi

if python3 -c "import wasmtime" 2>/dev/null; then
    wtmp="$(mktemp -d /tmp/mandela_wasm.XXXXXX)"
    trap 'rm -rf "$wtmp"' EXIT
    wpass=0; wskip=0
    for f in "$ROOT"/tests/pos/*.mnd; do
        exp="$f.out"
        [ -e "$exp" ] || continue
        wbin="$wtmp/$(basename "$f" .mnd).wasm"
        if ! wbuild="$("$ROOT/bin/mandela" build --backend native --target wasm32-wasi "$f" -o "$wbin" 2>&1)"; then
            if printf '%s' "$wbuild" | grep -q "not supported"; then
                wskip=$((wskip + 1))
                continue
            fi
            fail=$((fail + 1))
            echo "FAIL wasm build: $f"
            printf '%s\n' "$wbuild" | tail -3
            continue
        fi
        if wout="$(python3 "$ROOT/scripts/wasm_run.py" "$wbin" 2>&1)" && [ "$wout" = "$(cat "$exp")" ]; then
            wpass=$((wpass + 1))
        else
            fail=$((fail + 1))
            echo "FAIL wasm run: $f"
            echo "--- expected ---"
            head -6 "$exp"
            echo "--- got ---"
            printf '%s\n' "$wout" | head -6
        fi
        rm -f "$wbin"
    done
    echo "wasm leg: $wpass passed, $wskip skipped"
    pass=$((pass + wpass))
fi

echo "passed: $pass, failed: $fail"
[ "$fail" -eq 0 ]
