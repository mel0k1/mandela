#!/usr/bin/env python3
import glob
import hashlib
import os
import shutil
import subprocess
import sys

MANIFEST = "Mandela.toml"
WORKSPACE = "Mandela.workspace"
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
        "  add <name>[@VERSION]             resolve NAME through the package index\n"
        "                                   (MANDELA_INDEX, or [index] source in\n"
        "                                   Mandela.toml), vendor it and update\n"
        "                                   the lockfile\n"
        "  publish [--force]                register the current package into the\n"
        "                                   local index (MANDELA_INDEX, or\n"
        "                                   [index] publish in Mandela.toml);\n"
        "                                   refuses to overwrite an existing\n"
        "                                   version unless --force\n"
        "  lock                             re-resolve all dependencies and vendor them\n"
        "                                   (workspace-aware: one shared lockfile and\n"
        "                                   vendor/ at the Mandela.workspace root)\n"
        "  verify                           check vendor/ against the manifest and the lockfile\n"
        "\n"
        "usage: mandela workspace <command> [args...]\n"
        "\n"
        "commands:\n"
        "  test [args...]                   run `mandela test` in every member\n"
        "  fmt [args...]                    run `mandela fmt .` in every member\n"
        "  check [args...]                  run `mandela check .` in every member\n")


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
    if v.startswith("[") and v.endswith("]"):
        return [parse_value(x) for x in split_top(v[1:-1].strip(), ",")
                if x.strip()]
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


def section_parts(name):
    return [p[1:-1] if len(p) >= 2 and p.startswith('"') and p.endswith('"')
            else p for p in name.split(".")]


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
                parts = section_parts(name[1:-1].strip())
                arr = root
                for part in parts[:-1]:
                    nxt = arr.get(part)
                    if not isinstance(nxt, dict):
                        nxt = {}
                        arr[part] = nxt
                    arr = nxt
                last = parts[-1]
                lst = arr.get(last)
                if isinstance(lst, dict):
                    raise PkgError("%s: `%s` used both as table and list" % (where, name))
                if not isinstance(lst, list):
                    lst = []
                    arr[last] = lst
                cur = {}
                lst.append(cur)
                continue
            cur = root
            for part in section_parts(name):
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
    if isinstance(v, list):
        return "[ %s ]" % ", ".join(emit_value(x) for x in v)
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


# ---- local package index ----

INDEX = "index.toml"


def is_git_url(url):
    return "://" in url or url.startswith("git@")


def index_path(url, index_file):
    if os.path.isabs(url):
        return os.path.normpath(url)
    return os.path.normpath(os.path.join(os.path.dirname(index_file), url))


def index_locations():
    out = []
    env = os.environ.get("MANDELA_INDEX", "").strip()
    if env:
        for part in env.split(":"):
            part = part.strip()
            if part:
                out.append((os.path.abspath(part), "MANDELA_INDEX"))
        return out
    man_dir = find_up(MANIFEST)
    if man_dir is not None:
        try:
            with open(os.path.join(man_dir, MANIFEST), encoding="utf-8") as fh:
                man = parse_manifest(fh.read(), MANIFEST)
            idx = man.get("index")
            if isinstance(idx, dict):
                srcs = []
                arr = idx.get("sources")
                if isinstance(arr, list):
                    for x in arr:
                        if isinstance(x, str) and x.strip():
                            srcs.append(x.strip())
                one = idx.get("source")
                if isinstance(one, str) and one.strip():
                    srcs.append(one.strip())
                if srcs:
                    base = man_dir if man_dir else os.getcwd()
                    for s in srcs:
                        out.append((os.path.normpath(os.path.join(base, s)),
                                    "[index] source in %s" % os.path.join(base, MANIFEST)))
        except (OSError, PkgError):
            pass
    return out


def load_index(path):
    if not os.path.isfile(path):
        raise PkgError("package index not found: %s" % path)
    with open(path, encoding="utf-8") as fh:
        doc = parse_manifest(fh.read(), INDEX)
    pkg = doc.get("package", {})
    if not isinstance(pkg, dict):
        raise PkgError("%s: [package] must be a table of entries" % path)
    out = {}
    for name, entry in pkg.items():
        entries = entry if isinstance(entry, list) else [entry]
        for e in entries:
            if not isinstance(e, dict):
                raise PkgError("%s: entry for `%s` must be a table" % (path, name))
            if not e.get("url") or not isinstance(e.get("url"), str):
                raise PkgError("%s: entry for `%s` needs a `url` (git URL or local path)"
                               % (path, name))
            if not e.get("version"):
                raise PkgError("%s: entry for `%s` needs a `version`" % (path, name))
            out.setdefault(str(name), []).append(e)
    return out


def resolve_index_entry(name, rng):
    locs = index_locations()
    if not locs:
        raise PkgError("cannot resolve package `%s`: no package index configured "
                       "(searched: MANDELA_INDEX is not set, no [index] source in "
                       "Mandela.toml here or above)" % name)
    pairs = constraint_set(rng)
    tried = []
    for path, where in locs:
        if not os.path.isfile(path):
            tried.append("%s (%s): index file not found" % (path, where))
            continue
        index = load_index(path)
        entries = index.get(name)
        best = None
        if entries:
            for e in entries:
                try:
                    v = parse_version(str(e.get("version", "")))
                except PkgError:
                    continue
                if not constraint_ok(pairs, v):
                    continue
                if best is None or v > best[0]:
                    best = (v, e)
        if best is not None:
            entry = dict(best[1])
            entry["_index"] = path
            return entry
        if entries:
            avail = ", ".join(sorted({str(e.get("version", "?")) for e in entries}))
            tried.append("%s (%s): no version of `%s` satisfies `%s` (available: %s)"
                         % (path, where, name, rng, avail))
        else:
            known = ", ".join(sorted(index)) or "the index is empty"
            tried.append("%s (%s): package `%s` not found (available: %s)"
                         % (path, where, name, known))
    raise PkgError("cannot resolve package `%s`: no matching entry in %d "
                   "registries:\n  %s" % (name, len(locs), "\n  ".join(tried)))


def index_dep(name, rng):
    entry = resolve_index_entry(name, rng)
    url = str(entry["url"])
    ref = str(entry["ref"]) if entry.get("ref") else ""
    version = str(entry["version"])
    git = is_git_url(url)
    pkgroot = None
    if not git:
        pkgroot = url if os.path.isabs(url) else index_path(url, entry["_index"])
        if os.path.isdir(pkgroot) and os.path.exists(os.path.join(pkgroot, ".git")):
            git = True
            url = pkgroot
            pkgroot = None
    if git:
        try:
            pairs = constraint_set(rng)
            clone_ref = ref or pick_tag(url, rng if rng else version)
            clone, _ = ensure_clone(url, clone_ref)
            v = pkg_version(read_manifest(clone))
            if pairs and v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`" % (name, v, rng))
        except PkgError as e:
            die(str(e))
        dep = {"git": url}
        if ref:
            dep["ref"] = ref
    else:
        if pkgroot is None or not os.path.isdir(pkgroot):
            die("package `%s` not found: index entry points to `%s` which does "
                "not exist (%s)" % (name, url, pkgroot))
        if not os.path.isfile(os.path.join(pkgroot, MANIFEST)):
            die("package `%s`: no %s in %s" % (name, MANIFEST, pkgroot))
        try:
            pairs = constraint_set(rng)
            v = pkg_version(read_manifest(pkgroot))
            if pairs and v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`" % (name, v, rng))
        except PkgError as e:
            die(str(e))
        dep = {"path": pkgroot}
    dep["version"] = rng if rng else version
    dep["index"] = True
    return dep


def add_from_index(name, rng):
    dep = index_dep(name, rng)
    with open(MANIFEST, encoding="utf-8") as fh:
        root = parse_manifest(fh.read())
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


# ---- publish ----

def publish_target():
    env = os.environ.get("MANDELA_INDEX", "").strip()
    if env:
        for part in env.split(":"):
            part = part.strip()
            if part:
                return os.path.abspath(part), "MANDELA_INDEX"
    man_dir = find_up(MANIFEST)
    if man_dir is not None:
        try:
            with open(os.path.join(man_dir, MANIFEST), encoding="utf-8") as fh:
                man = parse_manifest(fh.read(), MANIFEST)
            idx = man.get("index")
            if isinstance(idx, dict):
                pub = idx.get("publish")
                if isinstance(pub, str) and pub.strip():
                    return (os.path.normpath(os.path.join(man_dir, pub.strip())),
                            "[index] publish in %s" % os.path.join(man_dir, MANIFEST))
        except (OSError, PkgError):
            pass
    raise PkgError("no publish target: set MANDELA_INDEX or [index] publish = "
                   "\"...\" in %s" % MANIFEST)


def write_index_file(path, entries):
    out = []
    for name in sorted(entries):
        lst = entries[name]
        for e in lst:
            if len(lst) == 1:
                out.append('[package."%s"]' % name)
            else:
                out.append('[[package."%s"]]' % name)
            for k, v in e.items():
                out.append("%s = %s" % (k, emit_value(v)))
            out.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out).rstrip("\n") + "\n")


def cmd_publish(argv):
    force = False
    for a in argv:
        if a == "--force":
            force = True
        else:
            usage()
            sys.exit(2)
    man = read_manifest(".")
    version = pkg_version(man)
    if not version:
        raise PkgError("%s: missing [package] version" % MANIFEST)
    parse_version(version)
    name = str(man["package"]["name"])
    url = man.get("package", {}).get("url")
    if isinstance(url, str) and url.strip():
        loc = url.strip()
    else:
        loc = os.path.abspath(".")
    target, where = publish_target()
    entries = {}
    if os.path.isfile(target):
        entries = load_index(target)
    dup = None
    for e in entries.get(name, []):
        if str(e.get("version", "")) == version:
            dup = e
    if dup is not None and not force:
        raise PkgError("version %s of package `%s` is already in %s; pass "
                       "--force to overwrite it" % (version, name, target))
    if dup is not None:
        dup["version"] = version
        dup["url"] = loc
    else:
        entries.setdefault(name, []).append({"version": version, "url": loc})
    d = os.path.dirname(target)
    if d:
        os.makedirs(d, exist_ok=True)
    write_index_file(target, entries)
    if dup is not None:
        print("overwrote %s %s in %s (%s)" % (name, version, target, where))
    else:
        print("published %s %s to %s (%s)" % (name, version, target, where))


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
            entry = {
                "name": name, "source": "path", "path": src,
                "version": ver, "sha256": sha, "via": via,
            }
            if dep.get("index"):
                entry["index"] = True
            locked.append(entry)
            for dn, dd in sorted(pkg_deps(dman).items()):
                walk(dn, dd if isinstance(dd, dict) else {"path": str(dd)},
                     pkgroot, name)
        else:
            ref = dep.get("ref")
            if ref is not None:
                ref = str(ref)
            key = ("git", src, rng, ref)
            if key in seen:
                return
            seen[key] = True
            if ref is None:
                ref = pick_tag(src, rng)
            clone, rev = ensure_clone(src, ref)
            dman = read_manifest(clone)
            ver = pkg_version(dman)
            if ref and ver:
                try:
                    rv = parse_version(ref.lstrip("v"))
                except PkgError:
                    rv = None
                if rv is not None and rv != parse_version(ver):
                    raise PkgError("dependency `%s`: ref %s disagrees with the "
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
            entry = {
                "name": name, "source": "git", "url": src, "rev": rev,
                "version": ver, "sha256": tree_sha256(clone),
                "via": via,
            }
            if dep.get("index"):
                entry["index"] = True
            locked.append(entry)
            for dn, dd in sorted(pkg_deps(dman).items()):
                walk(dn, dd if isinstance(dd, dict) else {"git": str(dd)},
                     clone, name)

    for name in sorted(pkg_deps(man)):
        dep = pkg_deps(man)[name]
        if not isinstance(dep, dict):
            raise PkgError("dependency `%s` must be a table with `git` or "
                           "`path`, found a bare string" % name)
        walk(name, dep, root, "manifest")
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


# ---- workspace ----

def find_up(name):
    d = os.getcwd()
    while True:
        if os.path.isfile(os.path.join(d, name)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def read_workspace(root):
    path = os.path.join(root, WORKSPACE)
    with open(path, encoding="utf-8") as fh:
        man = parse_manifest(fh.read(), WORKSPACE)
    ws = man.get("workspace")
    if not isinstance(ws, dict) or not ws.get("members"):
        raise PkgError("%s: missing [workspace] members" % path)
    return ws


def pkg_name_of(root):
    return str(read_manifest(root)["package"]["name"])


def expand_members(root, patterns):
    if not isinstance(patterns, list) or not patterns:
        raise PkgError("%s: [workspace] needs members = [ ... ]" % WORKSPACE)
    found = {}
    for pat in patterns:
        hit = 0
        for m in sorted(glob.glob(os.path.join(root, str(pat)), recursive=True)):
            if not os.path.isdir(m) or os.path.samefile(m, root):
                continue
            if not os.path.isfile(os.path.join(m, MANIFEST)):
                continue
            hit += 1
            mname = pkg_name_of(m)
            ap = os.path.abspath(m)
            if mname in found and found[mname] != ap:
                raise PkgError("two members share the package name `%s`" % mname)
            found[mname] = ap
        if hit == 0:
            raise PkgError("member pattern `%s` matched no packages" % pat)
    members = []
    for mname, ap in sorted(found.items()):
        for oname, oap in sorted(found.items()):
            if oname != mname and ap.startswith(oap + os.sep):
                raise PkgError("member `%s` sits inside member `%s`" % (mname, oname))
        members.append((mname, ap))
    return members


def ws_members_with_root(root, ws):
    members = expand_members(root, ws.get("members"))
    if os.path.isfile(os.path.join(root, MANIFEST)):
        rname = pkg_name_of(root)
        for mname, _ in members:
            if mname == rname:
                raise PkgError("member `%s` collides with the workspace "
                               "root package name" % rname)
        members.append((rname, os.path.abspath(root)))
        members.sort()
    return members


def dep_ident(entry, base):
    if entry.get("path") is not None:
        return ("path", os.path.normpath(os.path.join(base, str(entry["path"]))))
    return ("git", str(entry.get("url", "")), str(entry.get("rev", "")))


def ws_manifest_hash(members):
    h = hashlib.sha256()
    for name, mdir in members:
        man = read_manifest(mdir)
        blob = "\n".join("%s = %s" % (k, emit_value(pkg_deps(man)[k]))
                         for k in sorted(pkg_deps(man)))
        h.update((name + "\n" + blob + "\n").encode("utf-8"))
    return h.hexdigest()


def cmd_lock_ws(ws_root):
    ws = read_workspace(ws_root)
    members = ws_members_with_root(ws_root, ws)
    by_name = {}
    order = []
    vendored = {}
    for mname, mdir in members:
        _, locked, vnd = resolve(mdir)
        for p in locked:
            ident = dep_ident(p, mdir)
            e = by_name.get(p["name"])
            if e is None:
                e = dict(p)
                e["_members"] = [mname]
                e["_ident"] = ident
                by_name[p["name"]] = e
                order.append(e)
            elif e["_ident"] != ident:
                raise PkgError("dependency `%s` is provided by two sources "
                               "across members" % p["name"])
            elif mname not in e["_members"]:
                e["_members"].append(mname)
        for dn, src in vnd.items():
            if dn in vendored and vendored[dn] != src:
                raise PkgError("dependency `%s` is vendored from two places" % dn)
            vendored[dn] = src
    write_vendor(vendored, ws_root)
    doc = {"lock": {
        "name": str(ws.get("name") or os.path.basename(os.path.abspath(ws_root))),
        "manifest": ws_manifest_hash(members),
    }}
    entries = []
    for e in order:
        e2 = dict(e)
        mem = sorted(e2.pop("_members"))
        e2.pop("_ident")
        e2.pop("via")
        e2["required_by"] = "manifest"
        e2["member"] = ", ".join(mem)
        entries.append(e2)
    doc["pkg"] = entries
    with open(os.path.join(ws_root, LOCKFILE), "w", encoding="utf-8") as fh:
        fh.write(emit_manifest(doc))
    _last_locked[:] = [{k: v for k, v in e.items()
                        if k not in ("_members", "_ident")} for e in order]
    for e in order:
        loc = e.get("url") or e.get("path")
        print("locked %s %s (%s: %s)" % (e["name"], e["version"] or "?",
              e["source"], loc))
    print("workspace: %d member(s), %d package(s)" % (len(members), len(order)))


def cmd_verify_ws(ws_root):
    ws = read_workspace(ws_root)
    members = ws_members_with_root(ws_root, ws)
    lock = load_lock(ws_root)
    if lock is None:
        die("no %s; run `mandela pkg lock`" % LOCKFILE)
    if lock.get("lock", {}).get("manifest", "") != ws_manifest_hash(members):
        die("a member manifest changed since the last lock; run `mandela pkg lock`")
    entries = {e["name"]: e for e in lock.get("pkg", [])}
    n = 0
    for mname, mdir in members:
        man = read_manifest(mdir)
        for dn, dep in sorted(pkg_deps(man).items()):
            e = entries.get(dn)
            if e is None:
                die("dependency `%s` of member `%s` is not in %s" % (dn, mname, LOCKFILE))
            if mname not in [m.strip() for m in e.get("member", "").split(",")]:
                die("dependency `%s` of member `%s` is missing from the "
                    "lockfile member list" % (dn, mname))
            path = os.path.join(ws_root, VENDOR, dn)
            if not os.path.isdir(path):
                die("dependency `%s` is not vendored; run `mandela pkg lock`" % dn)
            sha = tree_sha256(path)
            if sha != e.get("sha256", ""):
                die("dependency `%s` content differs from the lockfile" % dn)
            if dep.get("path") is not None:
                pkgroot = os.path.normpath(os.path.join(mdir, str(dep["path"])))
                if os.path.isdir(pkgroot) and os.path.isfile(
                        os.path.join(pkgroot, MANIFEST)):
                    if tree_sha256(pkgroot) != sha:
                        die("path dependency `%s` changed; run `mandela pkg lock`" % dn)
            n += 1
    print("ok: %d member(s), %d package(s) verified" % (len(members), n))


def cmd_workspace(argv):
    if not argv or argv[0] not in ("test", "fmt", "check"):
        usage()
        sys.exit(2)
    tool, extra = argv[0], argv[1:]
    ws_root = find_up(WORKSPACE)
    if ws_root is None:
        die("no %s here or above" % WORKSPACE)
    ws = read_workspace(ws_root)
    members = ws_members_with_root(ws_root, ws)
    mandela_bin = os.environ.get("MANDALA_EXE") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "bin", "mandela")
    if not os.path.isfile(mandela_bin):
        mandela_bin = "mandela"
    env = None
    vd = os.path.join(ws_root, VENDOR)
    if os.path.isdir(vd):
        env = dict(os.environ)
        env["MANDELA_VENDOR"] = vd
    failed = []
    for mname, mdir in members:
        print("=== %s (%s)" % (mname, os.path.relpath(mdir, ws_root)))
        args = [mandela_bin, tool] + extra
        if tool != "test":
            args.append(".")
        if subprocess.run(args, cwd=mdir, env=env).returncode != 0:
            failed.append(mname)
    print("workspace: %d member(s), %d failed" % (len(members), len(failed)))
    if failed:
        sys.exit(1)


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
    spec = argv[0]
    name = spec
    at_range = ""
    if "@" in spec:
        name, at_range = spec.split("@", 1)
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
    rng = opts["version"] or at_range
    if not os.path.isfile(MANIFEST):
        die("no %s here; run `mandela pkg init` first" % MANIFEST)
    if not opts["git"] and not opts["path"]:
        if ("/" in spec or "\\" in spec or spec.startswith(".")
                or os.path.isdir(spec) or os.path.isfile(spec)):
            opts["path"] = spec
        else:
            add_from_index(name, rng)
            return
    if bool(opts["git"]) == bool(opts["path"]):
        die("pick exactly one of --git URL or --path DIR")
    if opts["path"]:
        if not os.path.isdir(opts["path"]):
            die("path `%s` does not exist" % opts["path"])
        if not os.path.isfile(os.path.join(opts["path"], MANIFEST)):
            die("path dependency `%s`: no %s in %s" % (name, MANIFEST, opts["path"]))
        if rng:
            try:
                pairs = constraint_set(rng)
            except PkgError as e:
                die(str(e))
            v = pkg_version(read_manifest(opts["path"]))
            if v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`" % (name, v, rng))
    else:
        try:
            pairs = constraint_set(rng)
            ref = pick_tag(opts["git"], rng)
            clone, rev = ensure_clone(opts["git"], ref)
            v = pkg_version(read_manifest(clone))
            if pairs and v and not constraint_ok(pairs, parse_version(v)):
                die("dependency `%s` %s does not satisfy `%s`"
                    % (name, v, rng))
        except PkgError as e:
            die(str(e))
    with open(MANIFEST, encoding="utf-8") as fh:
        root = parse_manifest(fh.read())
    dep = {}
    if opts["git"]:
        dep["git"] = opts["git"]
    else:
        dep["path"] = opts["path"]
    if rng:
        dep["version"] = rng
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
    ws_root = find_up(WORKSPACE)
    if ws_root is not None:
        try:
            cmd_lock_ws(ws_root)
        except PkgError as e:
            die(str(e))
        return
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
    ws_root = find_up(WORKSPACE)
    if ws_root is not None:
        cmd_verify_ws(ws_root)
        return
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
                "verify": cmd_verify, "publish": cmd_publish,
                "workspace": cmd_workspace}
    if cmd not in handlers:
        usage()
        sys.exit(2)
    try:
        handlers[cmd](rest)
    except PkgError as e:
        die(str(e))


if __name__ == "__main__":
    main()
