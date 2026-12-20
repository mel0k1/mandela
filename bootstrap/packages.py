#!/usr/bin/env python3
import hashlib
import os
import shutil
import subprocess
import sys

MANIFEST = "Mandela.toml"
LOCKFILE = "mandela.lock"
VENDOR = "vendor"


class PkgError(Exception):
    pass


def die(msg, code=1):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(code)


def usage():
    sys.stderr.write(
        "usage: mandela pkg <command>\n"
        "\n"
        "commands:\n"
        "  init [name]                      create a Mandela.toml in the current directory\n"
        "  add <name> (--git URL|--path DIR) [--version RANGE]\n"
        "                                   add a dependency, vendor it and update the lockfile\n"
        "  lock                             re-resolve all dependencies and vendor them\n"
        "  verify                           check vendor/ against the manifest and the lockfile\n")


# ---- manifest subset (valid TOML: sections, key = value, single-line inline tables) ----

def parse_value(v):
    if v.startswith("{") and v.endswith("}"):
        t = {}
        body = v[1:-1].strip()
        if body:
            for part in split_top(body, ","):
                if "=" not in part:
                    raise PkgError("malformed table entry `%s`" % part.strip())
                k, vv = part.split("=", 1)
                t[k.strip()] = parse_value(vv.strip())
        return t
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if v in ("true", "false"):
        return v == "true"
    try:
        return int(v)
    except ValueError:
        return v


def split_top(s, sep):
    out = []
    depth = 0
    cur = ""
    q = False
    for c in s:
        if q:
            cur += c
            if c == '"':
                q = False
            continue
        if c == '"':
            q = True
            cur += c
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == sep and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += c
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_manifest(text, where=MANIFEST):
    root = {}
    cur = root
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            if not line.endswith("]"):
                raise PkgError("malformed section header in %s: %s" % (where, line))
            name = line[1:-1].strip()
            if name.startswith("[") and name.endswith("]"):
                arr = root.setdefault(name[1:-1].strip(), [])
                if not isinstance(arr, list):
                    raise PkgError("%s: `%s` used both as table and list" % (where, name))
                cur = {}
                arr.append(cur)
                continue
            cur = root
            for part in name.split("."):
                nxt = cur.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    cur[part] = nxt
                cur = nxt
            continue
        if "=" not in line:
            raise PkgError("malformed line in %s: %s" % (where, line))
        k, v = line.split("=", 1)
        cur[k.strip()] = parse_value(v.strip())
    return root


def emit_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, dict):
        inner = ", ".join("%s = %s" % (k, emit_value(x)) for k, x in v.items())
        return "{ %s }" % inner
    return '"%s"' % str(v).replace("\\", "\\\\").replace('"', '\\"')


def emit_manifest(root):
    out = []
    for k, v in root.items():
        if isinstance(v, dict):
            out.append("[%s]" % k)
            for k2, v2 in v.items():
                out.append("%s = %s" % (k2, emit_value(v2)))
            out.append("")
        elif isinstance(v, list):
            for item in v:
                out.append("[[%s]]" % k)
                for k2, v2 in item.items():
                    out.append("%s = %s" % (k2, emit_value(v2)))
                out.append("")
        else:
            out.append("%s = %s" % (k, emit_value(v)))
    return "\n".join(out).rstrip("\n") + "\n"


# ---- semver ----

def parse_version(s):
    t = s.strip()
    if t.startswith("v"):
        t = t[1:]
    nums = []
    for p in t.split("."):
        if not p.isdigit():
            raise PkgError("not a semver version: `%s`" % s)
        nums.append(int(p))
    if not 1 <= len(nums) <= 3:
        raise PkgError("not a semver version: `%s`" % s)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def constraint_set(text):
    """Parse a constraint into (op, version) pairs; empty or `*` matches all."""
    text = text.strip()
    if text in ("", "*"):
        return []
    out = []
    for part in split_top(text, ","):
        p = part.strip()
        if not p:
            continue
        for op in (">=", "<=", "^", "~", ">", "<", "="):
            if p.startswith(op):
                out.append((op, parse_version(p[len(op):])))
                break
        else:
            out.append(("=", parse_version(p)))
    return out


def constraint_ok(pairs, ver):
    for op, cv in pairs:
        if op == ">=" and not ver >= cv:
            return False
        if op == "<=" and not ver <= cv:
            return False
        if op == ">" and not ver > cv:
            return False
        if op == "<" and not ver < cv:
            return False
        if op == "=" and ver != cv:
            return False
        if op == "^":
            if ver < cv:
                return False
            maj, mi, pa = cv
            if maj > 0:
                top = (maj + 1, 0, 0)
            elif mi > 0:
                top = (maj, mi + 1, 0)
            else:
                top = (maj, mi, pa + 1)
            if ver >= top:
                return False
        if op == "~":
            if ver < cv:
                return False
            if ver >= (cv[0], cv[1] + 1, 0):
                return False
    return True


def fmt_version(v):
    return "%d.%d.%d" % v


# ---- content hashing and vendoring ----

IGNORE = {".git", ".hg", ".svn"}


def tree_sha256(root):
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE)
        rel = os.path.relpath(dirpath, root)
        for fn in sorted(filenames):
            fp = os.path.join(dirpath, fn)
            r = fn if rel == "." else os.path.join(rel, fn)
            h.update(r.encode("utf-8"))
            with open(fp, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()


def vendor_copy(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst,
                    ignore=shutil.ignore_patterns(*IGNORE))


# ---- manifest access ----

def read_manifest(root):
    path = os.path.join(root, MANIFEST)
    if not os.path.isfile(path):
        raise PkgError("%s has no %s" % (root, MANIFEST))
    with open(path, encoding="utf-8") as fh:
        man = parse_manifest(fh.read(), MANIFEST)
    pkg = man.get("package")
    if not isinstance(pkg, dict) or not pkg.get("name"):
        raise PkgError("%s: missing [package] name" % path)
    return man


def pkg_version(man):
    v = man.get("package", {}).get("version", "")
    return str(v) if v else ""


def pkg_deps(man):
    d = man.get("dependencies", {})
    if not isinstance(d, dict):
        raise PkgError("manifest [dependencies] must be a table")
    return d


# ---- git fetching ----

def run_git(args, cwd=None):
    try:
        return subprocess.run(["git"] + args, cwd=cwd, check=True,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE).stdout.decode()
    except (OSError, subprocess.CalledProcessError) as e:
        detail = ""
        if getattr(e, "stderr", None):
            detail = e.stderr.decode(errors="replace").strip().split("\n")[-1]
        raise PkgError("git %s failed%s" % (args[0], ": " + detail if detail else ""))


def cache_root():
    base = os.environ.get("MANDELA_PKG_CACHE", "")
    if not base:
        home = os.environ.get("HOME") or "/tmp"
        base = os.path.join(home, ".cache", "mandela", "pkg")
    os.makedirs(base, exist_ok=True)
    return base


def url_key(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def list_tags(url):
    out = run_git(["ls-remote", "--tags", url])
    tags = []
    for line in out.split("\n"):
        if "\trefs/tags/" not in line:
            continue
        ref = line.split("\trefs/tags/", 1)[1]
        if ref.endswith("^{}"):
            continue
        tags.append(ref)
    return tags


def pick_tag(url, rng):
    pairs = constraint_set(rng)
    best = None
    for t in list_tags(url):
        try:
            ver = parse_version(t)
        except PkgError:
            continue
        if not constraint_ok(pairs, ver):
            continue
        if best is None or ver > best[0]:
            best = (ver, t)
    return best[1] if best else None


def ensure_clone(url, ref):
    dest = os.path.join(cache_root(), url_key(url), ref or "HEAD")
    if not os.path.isdir(dest):
        tmp = dest + ".tmp"
        if os.path.isdir(tmp):
            shutil.rmtree(tmp)
        args = ["clone", "--depth", "1"]
        if ref:
            args += ["--branch", ref]
        args += [url, tmp]
        run_git(args)
        if os.path.exists(dest):
            shutil.rmtree(tmp)
        else:
            os.replace(tmp, dest)
    rev = run_git(["rev-parse", "HEAD"], cwd=dest).strip()
    return dest, rev


# ---- resolution ----

def resolve(root):
    man = read_manifest(root)
    locked = []
    vendored = {}
    seen = {}

    def walk(name, dep, base, via):
        src = dep.get("git") or dep.get("path")
        if isinstance(src, dict) or src is None:
            raise PkgError("dependency `%s` needs `git = \"...\"` or `path = \"...\"`"
                           % name)
        src = str(src)
        rng = str(dep.get("version", ""))
        if dep.get("path") is not None:
            pkgroot = os.path.normpath(os.path.join(base, src))
            if not os.path.isdir(pkgroot):
                raise PkgError("path dependency `%s` not found: %s (via %s)"
                               % (name, pkgroot, via))
            key = ("path", pkgroot)
            if key in seen:
                return
            seen[key] = True
            dman = read_manifest(pkgroot)
            ver = pkg_version(dman)
            pairs = constraint_set(rng)
            if pairs and ver:
                v = parse_version(ver)
                if not constraint_ok(pairs, v):
                    raise PkgError("dependency `%s` %s does not satisfy `%s`"
                                   % (name, ver, rng))
            sha = tree_sha256(pkgroot)
            vendored[name] = (pkgroot, "path")
            locked.append({
                "name": name, "source": "path", "path": src,
                "version": ver, "sha256": sha, "via": via,
            })
            for dn, dd in sorted(pkg_deps(dman).items()):
                walk(dn, dd if isinstance(dd, dict) else {"path": str(dd)},
                     pkgroot, name)
        else:
            key = ("git", src, rng)
            if key in seen:
                return
            seen[key] = True
            ref = pick_tag(src, rng)
            clone, rev = ensure_clone(src, ref)
            dman = read_manifest(clone)
            ver = pkg_version(dman)
            if ref and ver and parse_version(ref.lstrip("v")) != parse_version(ver):
                raise PkgError("dependency `%s`: tag %s disagrees with the "
                               "manifest version %s" % (name, ref, ver))
            if not ver and ref:
                ver = ref[1:] if ref.startswith("v") else ref
            pairs = constraint_set(rng)
            if pairs and ver:
                try:
                    v = parse_version(ver)
                except PkgError:
                    v = None
                if v is not None and not constraint_ok(pairs, v):
                    raise PkgError("dependency `%s` %s does not satisfy `%s`"
                                   % (name, ver, rng))
            pairs = constraint_set(rng)
            if pairs and not ver:
                raise PkgError("dependency `%s` cannot satisfy `%s`: no "
                               "version tag and no manifest version"
                               % (name, rng))
            if name in vendored:
                raise PkgError("dependency `%s` is provided by two sources" % name)
            vendored[name] = (clone, "git")
            locked.append({
                "name": name, "source": "git", "url": src, "rev": rev,
                "version": ver, "sha256": tree_sha256(clone),
                "via": via,
            })
            for dn, dd in sorted(pkg_deps(dman).items()):
                walk(dn, dd if isinstance(dd, dict) else {"git": str(dd)},
                     clone, name)

    for name in sorted(pkg_deps(man)):
        walk(name, pkg_deps(man)[name], root, "manifest")
    return man, locked, vendored


def write_vendor(vendored, root):
    vd = os.path.join(root, VENDOR)
    for name, (src, _) in sorted(vendored.items()):
        vendor_copy(src, os.path.join(vd, name))


def load_lock(root):
    path = os.path.join(root, LOCKFILE)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        try:
            return parse_manifest(fh.read(), LOCKFILE)
        except PkgError as e:
            die("corrupt %s: %s" % (LOCKFILE, e))


def write_lock(root, man, locked):
    deps_blob = "\n".join(
        "%s = %s" % (k, emit_value(pkg_deps(man)[k]))
        for k in sorted(pkg_deps(man)))
    doc = {"lock": {
        "name": man["package"]["name"],
        "manifest": hashlib.sha256(deps_blob.encode("utf-8")).hexdigest(),
    }}
    entries = []
    for p in locked:
        e = dict(p)
        via = e.pop("via")
        e["required_by"] = via
        entries.append(e)
    doc["pkg"] = entries
    with open(os.path.join(root, LOCKFILE), "w", encoding="utf-8") as fh:
        fh.write(emit_manifest(doc))


def check_manifest_freshness(root, man):
    lock = load_lock(root)
    if lock is None:
        die("no %s; run `mandela pkg lock`" % LOCKFILE)
    deps_blob = "\n".join(
        "%s = %s" % (k, emit_value(pkg_deps(man)[k]))
        for k in sorted(pkg_deps(man)))
    want = hashlib.sha256(deps_blob.encode("utf-8")).hexdigest()
    got = lock.get("lock", {}).get("manifest", "")
    if got != want:
        die("Mandela.toml changed since the last lock; run `mandela pkg lock`")


# ---- commands ----

def cmd_init(argv):
    name = argv[0] if argv else os.path.basename(os.path.abspath("."))
    if os.path.exists(MANIFEST):
        die("%s already exists here" % MANIFEST)
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        fh.write(
            "[package]\n"
            "name = \"%s\"\n"
            "version = \"0.1.0\"\n"
            "\n"
            "[dependencies]\n" % name)
    print("created %s (package %s)" % (MANIFEST, name))


def cmd_add(argv):
    if not argv:
        usage()
        sys.exit(2)
    name = argv[0]
    opts = {"git": "", "path": "", "version": ""}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("--git", "--path", "--version") and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1]
            i += 2
        elif a.startswith("--"):
            usage()
            sys.exit(2)
        else:
            die("unexpected argument `%s`" % a)
    if bool(opts["git"]) == bool(opts["path"]):
        die("pick exactly one of --git URL or --path DIR")
    if not os.path.isfile(MANIFEST):
        die("no %s here; run `mandela pkg init` first" % MANIFEST)
    if opts["path"]:
        if not os.path.isdir(opts["path"]):
            die("path `%s` does not exist" % opts["path"])
        if not os.path.isfile(os.path.join(opts["path"], MANIFEST)):
            die("path dependency `%s`: no %s in %s" % (name, MANIFEST, opts["path"]))
        if opts["version"]:
            try:
                pairs = constraint_set(opts["version"])
            except PkgError as e:
                die(str(e))
            v = pkg_version(read_manifest(opts["path"]))
            if v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`" % (name, v, opts["version"]))
    else:
        try:
            pairs = constraint_set(opts["version"])
            ref = pick_tag(opts["git"], opts["version"])
            clone, rev = ensure_clone(opts["git"], ref)
            v = pkg_version(read_manifest(clone))
            if pairs and v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`"
                    % (name, v, opts["version"]))
        except PkgError as e:
            die(str(e))
    with open(MANIFEST, encoding="utf-8") as fh:
        root = parse_manifest(fh.read())
    dep = {}
    if opts["git"]:
        dep["git"] = opts["git"]
    else:
        dep["path"] = opts["path"]
    if opts["version"]:
        dep["version"] = opts["version"]
    if name in root.get("dependencies", {}):
        die("dependency `%s` is already in %s" % (name, MANIFEST))
    root.setdefault("dependencies", {})[name] = dep
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        fh.write(emit_manifest(root))
    cmd_lock([])
    for p in _last_locked:
        if p["name"] == name:
            loc = p.get("url") or p.get("path")
            print("added %s %s (%s: %s)" % (p["name"],
                  p["version"] or "?", p["source"], loc))


_last_locked = []


def cmd_lock(argv):
    if not os.path.isfile(MANIFEST):
        die("no %s here; run `mandela pkg init` first" % MANIFEST)
    try:
        man, locked, vendored = resolve(".")
    except PkgError as e:
        die(str(e))
    write_vendor(vendored, ".")
    write_lock(".", man, locked)
    _last_locked[:] = locked
    for p in locked:
        loc = p.get("url") or p.get("path")
        print("locked %s %s (%s: %s)" % (p["name"],
              p["version"] or "?", p["source"], loc))


def cmd_verify(argv):
    if not os.path.isfile(MANIFEST):
        die("no %s here" % MANIFEST)
    man = read_manifest(".")
    check_manifest_freshness(".", man)
    lock = load_lock(".")
    entries = {e["name"]: e for e in lock.get("pkg", [])}
    n = 0
    for name, dep in sorted(pkg_deps(man).items()):
        e = entries.get(name)
        if e is None:
            die("dependency `%s` is not in %s" % (name, LOCKFILE))
        path = os.path.join(".", VENDOR, name)
        if not os.path.isdir(path):
            die("dependency `%s` is not vendored; run `mandela pkg lock`" % name)
        sha = tree_sha256(path)
        if sha != e.get("sha256", ""):
            die("dependency `%s` content differs from the lockfile" % name)
        if dep.get("path") is not None:
            pkgroot = os.path.normpath(os.path.join(".", str(dep["path"])))
            if os.path.isdir(pkgroot) and os.path.isfile(
                    os.path.join(pkgroot, MANIFEST)):
                cur = tree_sha256(pkgroot)
                if cur != sha:
                    die("path dependency `%s` changed; run `mandela pkg lock`" % name)
        n += 1
    print("ok: %d package(s) verified" % n)


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        usage()
        sys.exit(0 if args else 2)
    cmd, rest = args[0], args[1:]
    handlers = {"init": cmd_init, "add": cmd_add, "lock": cmd_lock,
                "verify": cmd_verify}
    if cmd not in handlers:
        usage()
        sys.exit(2)
    try:
        handlers[cmd](rest)
    except PkgError as e:
        die(str(e))


if __name__ == "__main__":
    main()
