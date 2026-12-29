#!/usr/bin/env python3

import copy
import ctypes
import math
from fractions import Fraction
import os
import socket as _socket
import select as _select
import signal as _signal
import mmap as _mmap
import struct as _struct
import queue as _queue
import subprocess
import sys
import time
import threading

class CompileError(Exception):
    def __init__(self, msg, line, col):
        super().__init__(msg)
        self.msg = msg
        self.line = line
        self.col = col
        self.file = CUR_FILE

class Panic(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg

class Fatal(Exception):
    def __init__(self, msg, code):
        super().__init__(msg if msg is not None else "")
        self.msg = msg
        self.code = code

class ReturnEx(Exception):
    def __init__(self, value):
        self.value = value

class ErrEx(Exception):
    def __init__(self, value):
        Exception.__init__(self)
        self.value = value

class BreakEx(Exception):
    pass

class ContinueEx(Exception):
    pass

class StructDef:
    __slots__ = ("name", "fields", "methods")

    def __init__(self, name, fields, methods):
        self.name = name
        self.fields = fields
        self.methods = methods

class XStructDef(StructDef):
    __slots__ = ("tps", "packed", "align")

    def __init__(self, name, fields, methods, tps=(), packed=0, align=0):
        StructDef.__init__(self, name, fields, methods)
        self.tps = list(tps)
        self.packed = packed
        self.align = align

class UStructDef(StructDef):
    __slots__ = ("is_union",)

    def __init__(self, name, fields):
        StructDef.__init__(self, name, fields, {})
        self.is_union = True

class EStructDef(StructDef):
    __slots__ = ("is_enum", "variants", "varieties")

    def __init__(self, name, fields, methods):
        StructDef.__init__(self, name, fields, methods)
        self.is_enum = True
        self.variants = []
        self.varieties = []

class EDef:
    __slots__ = ("name", "variants", "sd")

    def __init__(self, name, variants, sd):
        self.name = name
        self.variants = variants
        self.sd = sd

    def tag_of(self, vname):
        for i, (vn, _) in enumerate(self.variants):
            if vn == vname:
                return i
        return -1

    def build(self, tag, args):
        ar = self.sd.varieties[tag]
        if len(args) != ar:
            raise Panic("constructor `%s.%s` takes %d argument(s) but %d "
                        "were given" % (self.name, self.sd.variants[tag],
                                        ar, len(args)))
        vals = {"tag": tag}
        pts = self.variants[tag][1]
        for i, a in enumerate(args):
            vals["p%d" % i] = coerce(pts[i], a) if i < len(pts) else a
        return MStruct(self.sd, vals)

class WL(list):
    def __init__(self, items=()):
        super().__init__(items)
        self.w = None

def _digits_of(v):
    s = str(v)
    i = 0
    while i < len(s) and s[i].isdigit():
        i += 1
    return s[:i] if i else s

def wl(items, w=None):
    out = WL(items)
    out.w = w
    return out

class WA(list):
    n = 0
    w = None

class MndDict:
    __slots__ = ("d", "kw", "vw")

    def __init__(self):
        self.d = {}
        self.kw = None
        self.vw = None

class MndArena:
    __slots__ = ("freed", "total", "since", "gen")

    def __init__(self):
        self.freed = False
        self.total = 0
        self.since = 0
        self.gen = 0

    def __deepcopy__(self, memo):
        raise Panic("an arena value cannot cross a spawn boundary")

class MndPtr:
    __slots__ = ("slots", "ln", "off", "owner", "gen")

    def __init__(self, slots, ln, off, owner):
        self.slots = slots
        self.ln = ln
        self.off = off
        self.owner = owner
        self.gen = owner.gen if owner is not None else 0

    def __deepcopy__(self, memo):
        return MndPtr([copy.deepcopy(s, memo) for s in self.slots],
                      self.ln, 0, None)

class MStruct:
    __slots__ = ("sd", "vals")

    def __init__(self, sd, vals):
        self.sd = sd
        self.vals = vals

    def __deepcopy__(self, memo):
        return MStruct(self.sd, copy.deepcopy(self.vals, memo))

class MUnion:
    __slots__ = ("sd", "active", "val")

    def __init__(self, sd, active, val):
        self.sd = sd
        self.active = active
        self.val = val

    def __deepcopy__(self, memo):
        return MUnion(self.sd, self.active, copy.deepcopy(self.val, memo))

class MndAlloc:
    __slots__ = ("ar",)

    def __init__(self, ar):
        self.ar = ar

    def __deepcopy__(self, memo):
        raise Panic("an allocator cannot cross a spawn boundary")

class PyMutex:
    __slots__ = ("lock",)

    def __init__(self):
        self.lock = threading.Lock()

    def __deepcopy__(self, memo):
        return self

class PyAtomic:
    __slots__ = ("lock", "v")

    def __init__(self, v):
        self.lock = threading.Lock()
        self.v = v

    def __deepcopy__(self, memo):
        return self

class PyThread:
    __slots__ = ("t", "box", "joined")

    def __init__(self, t, box):
        self.t = t
        self.box = box
        self.joined = False

    def __deepcopy__(self, memo):
        return self

_COOP_MODE = os.environ.get("MANDELA_SCHED", "") == "coop"

class _CoopFiber:
    __slots__ = ("t", "idx", "alive", "waiting")

    def __init__(self, idx):
        self.t = None
        self.idx = idx
        self.alive = True
        self.waiting = False

_COOP = {"rot": [], "turn": 0, "cond": None, "clock": 0}

def _coop_init():
    if _COOP["cond"] is None:
        _COOP["cond"] = threading.Condition()
        me = _CoopFiber(0)
        _COOP["rot"].append(me)
        _COOP["clock"] = int(time.monotonic() * 1000)
        threading.current_thread()._mnd_coop_fiber = me

def _coop_me():
    rec = getattr(threading.current_thread(), "_mnd_coop_fiber", None)
    if rec is not None:
        return rec
    _coop_init()
    rec = _COOP["rot"][0]
    threading.current_thread()._mnd_coop_fiber = rec
    return rec

def _coop_runnable_after(i):
    rot = _COOP["rot"]
    n = len(rot)
    for k in range(1, n + 1):
        j = (i + k) % n
        r = rot[j]
        if r.alive and not r.waiting:
            return j
    return None

def _coop_yield(me):
    if len(_COOP["rot"]) < 2:
        return
    c = _COOP["cond"]
    with c:
        j = _coop_runnable_after(me.idx)
        if j is None:
            return
        _COOP["turn"] = j
        c.notify_all()
        while _COOP["turn"] != me.idx:
            c.wait()

def _coop_join_fiber(me, target):
    c = _COOP["cond"]
    with c:
        me.waiting = True
        j = _coop_runnable_after(me.idx)
        if j is None and target.alive:
            j = target.idx
        if j is not None:
            _COOP["turn"] = j
            c.notify_all()
    target.t.join()
    with c:
        me.waiting = False
    _coop_yield(me)

def _coop_drain():
    _coop_init()
    me = _coop_me()
    while True:
        target = None
        with _COOP["cond"]:
            for r in _COOP["rot"]:
                if r.alive and r is not me:
                    target = r
                    break
        if target is None:
            break
        _coop_join_fiber(me, target)

class PyBytes:
    __slots__ = ("buf",)

    def __init__(self, buf):
        self.buf = buf

    def __eq__(self, other):
        return isinstance(other, PyBytes) and self.buf == other.buf

    def __hash__(self):
        return hash(bytes(self.buf))

    def __deepcopy__(self, memo):
        return PyBytes(bytearray(self.buf))

def _bytes_arg(v, who):
    if not isinstance(v, PyBytes):
        raise Panic("%s expects bytes" % who)
    return v

def bi_now_millis(args, ip):
    return int(time.time() * 1000)

def bi_mono_millis(args, ip):
    if _COOP_MODE:
        _coop_init()
        _COOP["clock"] += 1
        _coop_yield(_coop_me())
        return _COOP["clock"]
    return int(time.monotonic() * 1000)

_SOCKS = {}
_SHM = {}
_SHM_NEXT = [0x500000000000]
_SIG_LAST = [0]

_SIGQ = _queue.Queue()
_SIGREADY = threading.Event()

def _sig_ok(sig):
    return sig in (1, 2, 15, 10, 12)


def _sig_catcher(signum, frame):
    _SIG_LAST[0] = signum


def _sock_by_fd(v, who):
    if not is_int(v):
        raise Panic("%s expects an int fd" % who)
    s = _SOCKS.get(v)
    if s is None:
        raise Panic("%s: fd %d is not a socket from this runtime" % (who, v))
    return s


def bi_tcp_listen(args, ip):
    if len(args) != 1 or not is_int(args[0]):
        raise Panic("tcp_listen() expects a port int")
    port = args[0]
    if port < 0 or port > 65535:
        raise Panic("tcp_listen: port must be in 0..65535")
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(64)
    except OSError as e:
        raise Panic("tcp_listen: %s" % (e.strerror or e))
    fd = s.fileno()
    _SOCKS[fd] = s
    return fd


def bi_tcp_accept(args, ip):
    s = _sock_by_fd(one_arg(args, "tcp_accept()"), "tcp_accept")
    try:
        c, _ = s.accept()
    except OSError as e:
        raise Panic("tcp_accept: %s" % (e.strerror or e))
    fd = c.fileno()
    _SOCKS[fd] = c
    return fd


def bi_tcp_connect(args, ip):
    if len(args) != 2 or not isinstance(args[0], str) or not is_int(args[1]):
        raise Panic("tcp_connect expects a str host and an int port")
    last = None
    for ai in _socket.getaddrinfo(args[0], args[1], 0, _socket.SOCK_STREAM):
        s = None
        try:
            s = _socket.socket(ai[0], ai[1], ai[2])
            s.connect(ai[4])
            fd = s.fileno()
            _SOCKS[fd] = s
            return fd
        except OSError as e:
            last = e
            if s is not None:
                s.close()
    raise Panic("tcp_connect: cannot connect (%s)" % (last or "no routes"))


def bi_unix_listen(args, ip):
    v = one_arg(args, "unix_listen()")
    if not isinstance(v, str):
        raise Panic("unix_listen expects a str path")
    try:
        os.unlink(v)
    except (FileNotFoundError, IsADirectoryError):
        pass
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        s.bind(v)
        s.listen(64)
    except OSError as e:
        raise Panic("unix_listen: %s" % (e.strerror or e))
    fd = s.fileno()
    _SOCKS[fd] = s
    return fd


def bi_unix_connect(args, ip):
    v = one_arg(args, "unix_connect()")
    if not isinstance(v, str):
        raise Panic("unix_connect expects a str path")
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        s.connect(v)
    except OSError as e:
        raise Panic("unix_connect: %s" % (e.strerror or e))
    fd = s.fileno()
    _SOCKS[fd] = s
    return fd


def bi_sock_send(args, ip):
    if len(args) != 2:
        raise Panic("sock_send() expects an fd and bytes")
    s = _sock_by_fd(args[0], "sock_send")
    b = _bytes_arg(args[1], "sock_send")
    try:
        return s.send(b.buf, getattr(_socket, "MSG_NOSIGNAL", 0))
    except OSError as e:
        raise Panic("sock_send: %s" % (e.strerror or e))


def bi_sock_recv(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("sock_recv() expects an fd and a length")
    if args[1] <= 0:
        raise Panic("sock_recv: length must be positive")
    s = _sock_by_fd(args[0], "sock_recv")
    try:
        data = s.recv(args[1])
    except OSError as e:
        raise Panic("sock_recv: %s" % (e.strerror or e))
    return PyBytes(bytearray(data))


def bi_sock_port(args, ip):
    s = _sock_by_fd(one_arg(args, "sock_port()"), "sock_port")
    sa = s.getsockname()
    if isinstance(sa, tuple) and len(sa) > 1 and isinstance(sa[1], int):
        return sa[1]
    return 0


def bi_fd_read(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("fd_read() expects an fd and a length")
    if args[1] <= 0:
        raise Panic("fd_read: length must be positive")
    try:
        data = os.read(args[0], args[1])
    except OSError as e:
        raise Panic("fd_read: %s" % (e.strerror or e))
    return PyBytes(bytearray(data))


def bi_fd_write(args, ip):
    if len(args) != 2 or not is_int(args[0]):
        raise Panic("fd_write() expects an fd and bytes")
    b = _bytes_arg(args[1], "fd_write")
    try:
        return os.write(args[0], b.buf)
    except OSError as e:
        raise Panic("fd_write: %s" % (e.strerror or e))


def bi_fd_close(args, ip):
    fd = one_arg(args, "fd_close()")
    if not is_int(fd):
        raise Panic("fd_close expects an int fd")
    s = _SOCKS.pop(fd, None)
    if s is not None:
        s.close()
        return None
    try:
        os.close(fd)
    except OSError:
        pass
    return None


def _sig_dispatch(kind, sig):
    """Register a handler in the python main thread; the program itself
    runs in a worker thread for the large stack."""
    if threading.current_thread() is threading.main_thread():
        _signal.signal(sig, _sig_catcher if kind == "reg"
                       else _signal.SIG_DFL)
        return
    _SIGQ.put((kind, sig))
    _SIGREADY.wait(2.0)
    _SIGREADY.clear()


def bi_sig_watch(args, ip):
    sig = one_arg(args, "sig_watch()")
    if not is_int(sig):
        raise Panic("sig_watch expects an int signal number")
    if not _sig_ok(sig):
        raise Panic("sig_watch: unsupported signal (use 1, 2, 10, 12, 15)")
    _sig_dispatch("reg", sig)
    return None


def bi_sig_last(args, ip):
    return _SIG_LAST[0]


def bi_sig_default(args, ip):
    sig = one_arg(args, "sig_default()")
    if not is_int(sig):
        raise Panic("sig_default expects an int signal number")
    if not _sig_ok(sig):
        raise Panic("sig_default: unsupported signal (use 1, 2, 10, 12, 15)")
    _sig_dispatch("def", sig)
    return None


def bi_raise_sig(args, ip):
    sig = one_arg(args, "raise_sig()")
    if not is_int(sig) or sig < 1 or sig > 31:
        raise Panic("raise_sig: signal must be in 1..31")
    os.kill(os.getpid(), sig)
    return 0


def bi_pid_kill(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("pid_kill expects two ints")
    try:
        os.kill(args[0], args[1])
        return 0
    except OSError:
        return -1


def bi_shm_create(args, ip):
    if len(args) != 2 or not isinstance(args[0], str) or not is_int(args[1]):
        raise Panic("shm_create() expects a str name and an int size")
    name = args[0]
    if not name or "/" in name:
        raise Panic("shm_create: name must not be empty or contain '/'")
    if args[1] <= 0:
        raise Panic("shm_create: size must be positive")
    fd = os.open("/dev/shm/" + name, os.O_CREAT | os.O_RDWR, 0o600)
    os.ftruncate(fd, args[1])
    return fd


def bi_shm_map(args, ip):
    if len(args) != 3 or not is_int(args[0]) or not is_int(args[1]) \
            or not isinstance(args[2], bool):
        raise Panic("shm_map() expects an fd, a size and a bool")
    if args[1] <= 0:
        raise Panic("shm_map: size must be positive")
    prot = _mmap.PROT_READ | (_mmap.PROT_WRITE if args[2] else 0)
    m = _mmap.mmap(args[0], args[1], prot=prot)
    addr = _SHM_NEXT[0]
    _SHM_NEXT[0] += 0x100000
    _SHM[addr] = (m, args[1])
    return addr


def bi_shm_unmap(args, ip):
    addr = one_arg(args, "shm_unmap()")
    if not is_int(addr):
        raise Panic("shm_unmap expects an int handle")
    rec = _SHM.pop(addr, None)
    if rec is None:
        raise Panic("shm_unmap: unknown handle %d" % addr)
    rec[0].close()
    return None


def _shm_view(addr, idx, who):
    rec = _SHM.get(addr)
    if rec is None:
        raise Panic("%s: unknown handle %d" % (who, addr))
    off = idx * 8
    if off < 0 or off + 8 > rec[1]:
        raise Panic("%s: index out of range" % who)
    return rec[0], off


def bi_shm_get_i64(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("shm_get_i64() expects a handle and an index")
    m, off = _shm_view(args[0], args[1], "shm_get_i64")
    return _struct.unpack_from("<q", m, off)[0]


def bi_shm_set_i64(args, ip):
    if len(args) != 3 or not is_int(args[0]) or not is_int(args[1]) \
            or not is_int(args[2]):
        raise Panic("shm_set_i64() expects a handle, an index and a value")
    m, off = _shm_view(args[0], args[1], "shm_set_i64")
    _struct.pack_into("<q", m, off, args[2])
    return None


def bi_shm_unlink(args, ip):
    v = one_arg(args, "shm_unlink()")
    if not isinstance(v, str):
        raise Panic("shm_unlink expects a str name")
    try:
        os.unlink("/dev/shm/" + v)
    except FileNotFoundError:
        pass
    return None


def _poll_mask(events, mask):
    return 1 if any(ev & mask for _, ev in events) else 0


def bi_poll_read(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("poll_read() expects an fd and a timeout")
    p = _select.poll()
    p.register(args[0], _select.POLLIN)
    t = None if args[1] < 0 else args[1]
    return _poll_mask(p.poll(t), _select.POLLIN | _select.POLLERR
                      | _select.POLLHUP)


def bi_poll_write(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("poll_write() expects an fd and a timeout")
    p = _select.poll()
    p.register(args[0], _select.POLLOUT)
    t = None if args[1] < 0 else args[1]
    return _poll_mask(p.poll(t), _select.POLLOUT | _select.POLLERR
                      | _select.POLLHUP)


def bi_poll_many(args, ip):
    if len(args) != 3 or not is_int(args[2]):
        raise Panic("poll_many() expects two fd lists and a timeout")
    for lst in (args[0], args[1]):
        if not isinstance(lst, list):
            raise Panic("poll_many expects two lists of int fds")
        for fd in lst:
            if not is_int(fd):
                raise Panic("poll_many expects two lists of int fds")
    p = _select.poll()
    for fd in args[0]:
        p.register(fd, _select.POLLIN)
    for fd in args[1]:
        p.register(fd, _select.POLLOUT)
    t = None if args[2] < 0 else args[2]
    ready = {}
    for fd, ev in p.poll(t):
        ready[fd] = ev
    out = []
    for fd in args[0]:
        out.append(1 if ready.get(fd, 0) & (_select.POLLIN | _select.POLLERR
                                            | _select.POLLHUP) else 0)
    for fd in args[1]:
        out.append(2 if ready.get(fd, 0) & (_select.POLLOUT | _select.POLLERR
                                            | _select.POLLHUP) else 0)
    return out


def bi_pipe_pair(args, ip):
    r, w = os.pipe()
    return [r, w]


def bi_env_get(args, ip):
    v = one_arg(args, "env_get()")
    if not isinstance(v, str):
        raise Panic("env_get expects a str")
    return os.getenv(v, "")

def bi_env_set(args, ip):
    if len(args) != 2 or not isinstance(args[0], str) \
            or not isinstance(args[1], str):
        raise Panic("env_set expects two strings")
    os.environ[args[0]] = args[1]
    return None

def _argv_list(v, who):
    if not isinstance(v, list) or not v or \
            not all(isinstance(x, str) for x in v):
        raise Panic(who)
    return v

def bi_exec(args, ip):
    return subprocess.run(_argv_list(one_arg(args, "exec()"),
                                     "exec expects a non-empty list of strings"),
                          check=False).returncode

def bi_exec_capture(args, ip):
    argv = _argv_list(one_arg(args, "exec_capture()"),
                      "exec_capture expects a non-empty list of strings")
    raw = subprocess.run(argv, check=False,
                         stdout=subprocess.PIPE).stdout
    return raw.split(b"\x00")[0].decode("utf-8", "replace")

def bi_list_dir(args, ip):
    v = one_arg(args, "list_dir()")
    if not isinstance(v, str):
        raise Panic("list_dir expects a str")
    try:
        names = os.listdir(v)
    except OSError:
        raise Panic("list_dir: cannot open directory `%s`" % v)
    return sorted(names)

def bi_file_size(args, ip):
    v = one_arg(args, "file_size()")
    if not isinstance(v, str):
        raise Panic("file_size expects a str")
    try:
        return os.stat(v).st_size
    except OSError:
        return -1

def bi_rename_file(args, ip):
    if len(args) != 2 or not isinstance(args[0], str) \
            or not isinstance(args[1], str):
        raise Panic("rename_file expects two str paths")
    try:
        os.rename(args[0], args[1])
        return True
    except OSError:
        return False

def bi_remove_file(args, ip):
    v = one_arg(args, "remove_file()")
    if not isinstance(v, str):
        raise Panic("remove_file expects a str path")
    try:
        os.remove(v)
        return True
    except OSError:
        pass
    try:
        os.rmdir(v)
        return True
    except OSError:
        return False

def bi_bytes_new(args, ip):
    if len(args) != 2 or not is_int(args[0]) or not is_int(args[1]):
        raise Panic("bytes_new() expects two ints")
    n, fill = args
    if n < 0:
        raise Panic("bytes length must not be negative")
    if fill < 0 or fill > 255:
        raise Panic("byte value must be in 0..255")
    return PyBytes(bytearray([fill]) * n)

def bi_bytes_len(args, ip):
    return len(_bytes_arg(one_arg(args, "bytes_len()"), "bytes_len").buf)

def bi_bytes_get(args, ip):
    if len(args) != 2:
        raise Panic("bytes_get() expects two arguments")
    b = _bytes_arg(args[0], "bytes_get")
    if not is_int(args[1]):
        raise Panic("bytes_get() expects an int index")
    i = args[1]
    if i < 0 or i >= len(b.buf):
        raise Panic("index out of bounds: the len is %d but the index is %d"
                    % (len(b.buf), i))
    return b.buf[i]

def bi_bytes_set(args, ip):
    if len(args) != 3:
        raise Panic("bytes_set() expects three arguments")
    b = _bytes_arg(args[0], "bytes_set")
    if not is_int(args[1]) or not is_int(args[2]):
        raise Panic("bytes_set() expects int index and value")
    i, val = args[1], args[2]
    if i < 0 or i >= len(b.buf):
        raise Panic("index out of bounds: the len is %d but the index is %d"
                    % (len(b.buf), i))
    if val < 0 or val > 255:
        raise Panic("byte value must be in 0..255")
    b.buf[i] = val
    return None

def bi_str_to_bytes(args, ip):
    v = one_arg(args, "str_to_bytes()")
    if not isinstance(v, str):
        raise Panic("str_to_bytes expects a str")
    return PyBytes(bytearray(v.encode("utf-8")))

def bi_bytes_to_str(args, ip):
    b = _bytes_arg(one_arg(args, "bytes_to_str()"), "bytes_to_str")
    return b.buf.decode("utf-8", "replace")

def bi_read_chunk(args, ip):
    v = one_arg(args, "read_chunk()")
    if not is_int(v):
        raise Panic("read_chunk() expects an int length")
    if v < 0:
        raise Panic("read_chunk() expects a non-negative length")
    if v == 0:
        return ""
    raw = sys.stdin.buffer.read(v)
    if not raw:
        return ""
    return raw.decode("utf-8", "replace")

def bi_write_stdout(args, ip):
    v = one_arg(args, "write_stdout()")
    if not isinstance(v, str):
        raise Panic("write_stdout() expects a str")
    sys.stdout.buffer.write(v.encode("utf-8"))
    sys.stdout.buffer.flush()
    return None

def _spawn_share_check(v, _depth=0):
    if _depth > 100000:
        raise Panic("spawn argument nesting is too deep")
    if isinstance(v, MndArena):
        raise Panic("an arena value cannot cross a spawn boundary")
    if isinstance(v, PyThread):
        raise Panic("a thread handle cannot cross a spawn boundary")
    if isinstance(v, list):
        for x in v:
            _spawn_share_check(x, _depth + 1)
    elif isinstance(v, MStruct):
        for val in v.vals.values():
            _spawn_share_check(val, _depth + 1)
    elif isinstance(v, MndDict):
        for k, x in v.d.items():
            _spawn_share_check(k, _depth + 1)
            _spawn_share_check(x, _depth + 1)
    elif isinstance(v, MndPtr):
        for slot in v.slots:
            _spawn_share_check(slot, _depth + 1)
    elif isinstance(v, SL):
        for i in range(v.lo, v.hi):
            _spawn_share_check(v.w[i], _depth + 1)
    elif isinstance(v, Own):
        raise Panic("an owned buffer cannot cross a spawn boundary")
    elif isinstance(v, MUnion):
        _spawn_share_check(v.val, _depth + 1)
    elif isinstance(v, MndAlloc):
        raise Panic("an allocator cannot cross a spawn boundary")

def bi_spawn(args, ip):
    if not args:
        raise Panic("spawn expects a function as its first argument")
    f = args[0]
    if not (isinstance(f, tuple) and len(f) == 4):
        raise Panic("spawn expects a function as its first argument")
    is_ext = f[0] == "extern"
    nparams = len(f[2]) if is_ext else len(f[0])
    if len(args) - 1 != nparams:
        raise Panic("function passed to spawn takes %d argument(s) but %d "
                    "were given" % (nparams, len(args) - 1))
    for a in args[1:]:
        _spawn_share_check(a)
    cargs = [copy.deepcopy(a) if isinstance(a, MndPtr) else a
             for a in args[1:]]
    box = {}

    if _COOP_MODE:
        _coop_init()
        with _COOP["cond"]:
            rec = _CoopFiber(len(_COOP["rot"]))
            _COOP["rot"].append(rec)

        def run():
            c = _COOP["cond"]
            try:
                with c:
                    while _COOP["turn"] != rec.idx:
                        c.wait()
                try:
                    if is_ext:
                        box["r"] = ip.ext_call(f[1], f[2], f[3], cargs)
                    else:
                        box["r"] = ip.call_fn(f, None, cargs, "spawn")
                except ReturnEx as r:
                    box["r"] = r.value
                except ErrEx as e:
                    box["r"] = e.value
                except Panic as p:
                    sys.stderr.write("panic: %s\n" % p)
                    print_trace(ip.calls)
                    os._exit(101)
            finally:
                with c:
                    rec.alive = False
                    j = _coop_runnable_after(rec.idx)
                    if j is not None:
                        _COOP["turn"] = j
                    c.notify_all()

        th = threading.Thread(target=run)
        rec.t = th
        th._mnd_coop_fiber = rec
        th.start()
        return PyThread(th, box)

    def run():
        try:
            if is_ext:
                box["r"] = ip.ext_call(f[1], f[2], f[3], cargs)
            else:
                box["r"] = ip.call_fn(f, None, cargs, "spawn")
        except ReturnEx as r:
            box["r"] = r.value
        except ErrEx as e:
            box["r"] = e.value
        except Panic as p:
            sys.stderr.write("panic: %s\n" % p)
            print_trace(ip.calls)
            os._exit(101)

    th = threading.Thread(target=run)
    th.start()
    return PyThread(th, box)

def bi_join(args, ip):
    if not args or not isinstance(args[0], PyThread):
        raise Panic("join expects a thread handle")
    h = args[0]
    if h.joined:
        raise Panic("the thread has already been joined")
    if _COOP_MODE:
        _coop_init()
        rec = getattr(h.t, "_mnd_coop_fiber", None)
        if rec is not None and rec.alive:
            _coop_join_fiber(_coop_me(), rec)
        h.joined = True
        return h.box.get("r")
    h.t.join()
    h.joined = True
    return h.box.get("r")

def bi_mutex_new(args, ip):
    return PyMutex()

def bi_mutex_lock(args, ip):
    if not args or not isinstance(args[0], PyMutex):
        raise Panic("mutex_lock expects a Mutex")
    if _COOP_MODE:
        lock = args[0].lock
        while True:
            _coop_yield(_coop_me())
            if lock.acquire(blocking=False):
                return None
    args[0].lock.acquire()
    return None

def bi_mutex_unlock(args, ip):
    if not args or not isinstance(args[0], PyMutex):
        raise Panic("mutex_unlock expects a Mutex")
    args[0].lock.release()
    return None

def bi_atomic_new(args, ip):
    if not args or not isinstance(args[0], int) or isinstance(args[0], bool):
        raise Panic("atomic_new expects an int")
    return PyAtomic(args[0])

def bi_atomic_add(args, ip):
    if len(args) != 2 or not isinstance(args[0], PyAtomic):
        raise Panic("atomic_add expects an Atomic and an int")
    if _COOP_MODE:
        _coop_yield(_coop_me())
    with args[0].lock:
        args[0].v += args[1]
    return args[0].v

def bi_atomic_get(args, ip):
    if not args or not isinstance(args[0], PyAtomic):
        raise Panic("atomic_get expects an Atomic")
    if _COOP_MODE:
        _coop_yield(_coop_me())
    with args[0].lock:
        return args[0].v

def bi_atomic_set(args, ip):
    if len(args) != 2 or not isinstance(args[0], PyAtomic):
        raise Panic("atomic_set expects an Atomic and an int")
    if _COOP_MODE:
        _coop_yield(_coop_me())
    with args[0].lock:
        args[0].v = args[1]
    return None

class ModRef:
    """Live view of a module-level let/const: reads resolve through
    the owning module's environment, so rebinding the global in its
    own functions is visible to qualified and from-imported access,
    matching the compiled runtimes."""
    __slots__ = ("env", "name")

    def __init__(self, env, name):
        self.env = env
        self.name = name

    def get(self):
        return self.env.vars[self.name]


class MModule:
    __slots__ = ("name", "path", "env", "members")

    def __init__(self, name, path):
        self.name = name
        self.path = path
        self.env = None
        self.members = {}


def modref_val(v):
    if isinstance(v, ModRef):
        return v.get()
    return v

KEYWORDS = {
    "def", "return", "if", "elif", "else", "while", "for", "in", "let",
    "mut", "true", "false", "nil", "and", "or", "not", "break", "continue",
    "struct", "unsafe", "import", "from", "as", "union", "const",
    "match", "case", "enum", "defer", "macro", "export", "capture",
}

OPS2 = ("->", "==", "!=", "<=", ">=", "..")
OPS1 = set("+-*/%=<>()[],:.{}?;&@!")

def strip_indent(raw):
    i = 0
    wchars = 0
    width = 0
    while i < len(raw):
        c = raw[i]
        if c == " ":
            wchars += 1
            width += 1
            i += 1
        elif c == "\t":
            wchars += 1
            width += 4
            i += 1
        else:
            break
    return raw[i:], wchars, width

def tokenize(src):
    toks = []
    lines = src.split("\n")
    indents = [0]
    depth = 0
    pend_cm = ""
    for idx, raw in enumerate(lines):
        ln = idx + 1
        if raw.endswith("\r"):
            raw = raw[:-1]
        content, wchars, width = strip_indent(raw)
        if content == "" or content.startswith("#"):
            if depth == 0:
                toks.append(("nl", content, ln, 1))
            continue
        if depth == 0:
            if width > indents[-1]:
                indents.append(width)
                toks.append(("indent", None, ln, 1))
            else:
                while indents[-1] > width:
                    indents.pop()
                    toks.append(("dedent", None, ln, 1))
                if indents[-1] != width:
                    raise CompileError(
                        "unindent does not match any outer indentation level", ln, 1)
        j = 0
        n = len(content)
        while j < n:
            c = content[j]
            if c in " \t":
                j += 1
                continue
            if c == "#":
                pend_cm = content[j:]
                break
            col = wchars + j + 1
            if c.isdigit():
                k = j
                while k < n and content[k].isdigit():
                    k += 1
                if k + 1 < n and content[k] == "." and content[k + 1].isdigit():
                    k += 1
                    while k < n and content[k].isdigit():
                        k += 1
                    if k < n and content[k] in "eE":
                        m = k + 1
                        if m < n and content[m] in "+-":
                            m += 1
                        if m < n and content[m].isdigit():
                            k = m
                            while k < n and content[k].isdigit():
                                k += 1
                    if content[k:k + 3] == "f32" and (
                            k + 3 >= n or not (content[k + 3].isalnum()
                                               or content[k + 3] == "_")):
                        toks.append(("fnum", f32_from_str(content[j:k]),
                                     ln, col, "f32"))
                        j = k + 3
                    else:
                        toks.append(("fnum", float(content[j:k]), ln, col))
                        j = k
                    continue
                suf = num_suffix(content, k, n)
                v = 0
                while j < k:
                    v = v * 10 + ord(content[j]) - 48
                    j += 1
                toks.append(("int", v, ln, col, suf))
                j = k + len(suf)
                continue
            if c.isalpha() or c == "_":
                k = j
                while k < n and (content[k].isalnum() or content[k] == "_"):
                    k += 1
                word = content[j:k]
                toks.append(("kw" if word in KEYWORDS else "id", word, ln, col))
                j = k
                continue
            if c == '"':
                k = j + 1
                buf = []
                while True:
                    if k >= n:
                        raise CompileError("unterminated string literal", ln, col)
                    ch = content[k]
                    if ch == '"':
                        k += 1
                        break
                    if ch == "\\":
                        if k + 1 >= n:
                            raise CompileError("unterminated string literal", ln, col)
                        esc = content[k + 1]
                        if esc == "n":
                            buf.append("\n")
                        elif esc == "t":
                            buf.append("\t")
                        elif esc == "r":
                            buf.append("\r")
                        elif esc == "0":
                            buf.append("\0")
                        elif esc == '"':
                            buf.append('"')
                        elif esc == "\\":
                            buf.append("\\")
                        else:
                            raise CompileError(
                                "invalid escape sequence '\\%s' in string literal" % esc,
                                ln, wchars + k + 1)
                        k += 2
                        continue
                    buf.append(ch)
                    k += 1
                toks.append(("str", "".join(buf), ln, col))
                j = k
                continue
            two = content[j:j + 2]
            if two in OPS2:
                toks.append(("op", two, ln, col))
                j += 2
                continue
            if c in OPS1:
                toks.append(("op", c, ln, col))
                if c in "([{":
                    depth += 1
                elif c in ")]}":
                    if depth > 0:
                        depth -= 1
                j += 1
                continue
            raise CompileError("unexpected character '%s'" % c, ln, col)
        if depth == 0 and toks and toks[-1][0] not in ("nl", "indent", "dedent"):
            toks.append(("nl", pend_cm, ln, col))
            pend_cm = ""
    if depth > 0:
        raise CompileError("unclosed '(' or '[' at end of file", len(lines), 1)
    if toks and toks[-1][0] != "nl":
        toks.append(("nl", pend_cm, len(lines), 1))
        pend_cm = ""
    while indents[-1] > 0:
        indents.pop()
        toks.append(("dedent", None, len(lines), 1))
    toks.append(("eof", None, len(lines) + 1, 1))
    return toks

def describe(t):
    tt, v = t[0], t[1]
    if tt in ("op", "kw"):
        return "`%s`" % v
    if tt == "id":
        return "identifier `%s`" % v
    if tt == "int":
        return "integer `%d`" % v
    if tt == "fnum":
        return "floating-point `%s`" % v
    if tt == "str":
        return "string literal"
    if tt == "nl":
        return "end of line"
    if tt == "indent":
        return "an indented block"
    if tt == "dedent":
        return "end of block"
    return "end of file"

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0
        self.justblock = False
        self.pend_packed = 0
        self.pend_align = 0
        self.pend_fnattrs = []
        self.pend_any = False

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, ttype, val=None):
        t = self.toks[self.i]
        return t[0] == ttype and (val is None or t[1] == val)

    def eat(self, ttype, val=None):
        if self.at(ttype, val):
            return self.next()
        return None

    def expect(self, ttype, val, what):
        if self.at(ttype, val):
            return self.next()
        t = self.peek()
        raise CompileError("expected %s, found %s" % (what, describe(t)), t[2], t[3])

    def parse(self):
        items = []
        while True:
            while self.at("nl"):
                self.next()
            if self.at("eof"):
                break
            if self.at("kw", "def"):
                items.append(self.parse_def())
            elif self.at("kw", "export"):
                items.append(self.parse_export_def())
            elif self.at("kw", "const"):
                items.append(self.parse_constdef(False))
            elif self.at("kw", "struct"):
                items.append(self.parse_struct())
            elif self.at("kw", "union"):
                items.append(self.parse_union())
            elif self.at("kw", "macro"):
                items.append(self.parse_macrodef())
            elif self.at("op", "@"):
                self.parse_attrs()
                if self.at("kw", "struct"):
                    items.append(self.parse_struct())
                elif self.at("kw", "export"):
                    items.append(self.parse_export_def())
                elif self.at("kw", "def"):
                    items.append(self.parse_def())
                else:
                    tok = self.peek()
                    raise CompileError("attributes must precede a struct or a "
                                       "function declaration, found %s"
                                       % describe(tok), tok[2], tok[3])
            elif self.at("kw", "enum"):
                items.append(self.parse_enum())
            elif self.at("kw", "import"):
                items.append(self.parse_import())
            elif self.at("kw", "from"):
                items.append(self.parse_from())
            elif self.at("id", "extern") and self.extern_ahead():
                items.append(self.parse_extern())
            else:
                items.append(self.parse_stmt())
        return ["program", items, 1, 1]

    def parse_dotted(self):
        t = self.expect("id", None, "a module path")
        parts = [t[1]]
        while self.eat("op", "."):
            t = self.expect("id", None, "a module path component")
            parts.append(t[1])
        return ".".join(parts)

    def parse_import(self):
        t = self.next()
        dotted = self.parse_dotted()
        alias = ""
        if self.eat("kw", "as"):
            alias = self.expect("id", None, "an alias")[1]
        return ["import", dotted, alias, t[2], t[3]]

    def parse_from(self):
        t = self.next()
        dotted = self.parse_dotted()
        self.expect("kw", "import", "`import`")
        names = []
        while True:
            n = self.expect("id", None, "an imported name")
            alias = ""
            if self.eat("kw", "as"):
                alias = self.expect("id", None, "an alias")[1]
            names.append([n[1], alias])
            if not self.eat("op", ","):
                break
        return ["from", dotted, names, t[2], t[3]]

    KNOWN_ATTRS = ("packed", "align", "inline", "noinline", "deprecated", "derive")
    STRUCT_ATTRS = ("packed", "align", "derive")
    FN_ATTRS = ("inline", "noinline", "deprecated")
    DERIVE_TRAITS = ("show", "default", "json")

    def parse_attrs(self):
        packed = 0
        align = 0
        fnattrs = []
        derive = ""
        while self.at("op", "@"):
            self.next()
            an = self.expect("id", None, "an attribute name")
            if an[1] not in self.KNOWN_ATTRS:
                raise CompileError("unknown attribute `@%s`" % an[1], an[2], an[3])
            if an[1] == "align":
                self.expect("op", "(", "`(` after `@align`")
                nt = self.expect("int", None, "an alignment value")
                self.expect("op", ")", "`)`")
                align = int(nt[1])
            elif an[1] == "derive":
                self.expect("op", "(", "`(` after `@derive`")
                names = []
                if not self.at("op", ")"):
                    while True:
                        dn = self.expect("id", None, "a derive trait")
                        if dn[1] not in self.DERIVE_TRAITS:
                            raise CompileError("unknown derive trait `%s` in "
                                               "@derive" % dn[1], dn[2], dn[3])
                        names.append(dn[1])
                        if not self.eat("op", ","):
                            break
                self.expect("op", ")", "`)`")
                derive = ",".join(names)
            elif self.at("op", "("):
                tok = self.peek()
                raise CompileError("attribute `@%s` takes no arguments" % an[1],
                                   tok[2], tok[3])
            if an[1] == "packed":
                packed = 1
            if an[1] in self.FN_ATTRS:
                fnattrs.append(an[1])
            while self.at("nl"):
                self.next()
        self.pend_packed = packed
        self.pend_align = align
        self.pend_fnattrs = fnattrs
        self.pend_derive = derive
        self.pend_any = True
        return packed, align, fnattrs, derive

    def parse_struct(self):
        packed = 0
        align = 0
        fnattrs = []
        derive = ""
        if self.at("op", "@"):
            packed, align, fnattrs, derive = self.parse_attrs()
        elif self.pend_any:
            packed = self.pend_packed
            align = self.pend_align
            fnattrs = self.pend_fnattrs
            derive = getattr(self, "pend_derive", "")
            self.pend_any = False
        if fnattrs:
            while self.at("nl"):
                self.next()
        for a in fnattrs:
            if a not in self.STRUCT_ATTRS:
                tok = self.peek()
                raise CompileError("attribute `@%s` is not allowed on a struct "
                                   "or a union" % a, tok[2], tok[3])
        t = self.expect("kw", "struct", "`struct`")
        name = self.expect("id", None, "struct name")
        tps = self.parse_tparams()
        self.expect("op", ":", "`:`")
        self.expect("nl", None, "end of line")
        while self.at("nl"):
            self.next()
        if not self.at("indent"):
            tok = self.peek()
            raise CompileError("expected an indented struct body, found %s"
                               % describe(tok), tok[2], tok[3])
        self.next()
        fields = []
        methods = []
        while not self.at("dedent") and not self.at("eof"):
            while self.at("nl"):
                self.next()
            if self.at("dedent") or self.at("eof"):
                break
            if self.at("op", "@"):
                _, _, mattrs, _ = self.parse_attrs()
                for a in mattrs:
                    if a not in self.FN_ATTRS:
                        tok = self.peek()
                        raise CompileError("attribute `@%s` is not allowed on "
                                           "a function" % a, tok[2], tok[3])
                while self.at("nl"):
                    self.next()
                if not self.at("kw", "def"):
                    tok = self.peek()
                    raise CompileError("expected `def` after the attributes, "
                                       "found %s" % describe(tok), tok[2], tok[3])
                methods.append(self.parse_def())
            elif self.at("kw", "def"):
                methods.append(self.parse_def())
            else:
                fn = self.expect("id", None, "a field name")
                self.expect("op", ":", "`:`")
                ft = self.parse_type()
                fields.append([fn[1], ft, fn[2], fn[3]])
                if not (self.at("nl") or self.at("dedent") or self.at("eof")):
                    tok = self.peek()
                    raise CompileError("expected end of line, found %s"
                                       % describe(tok), tok[2], tok[3])
        if not self.at("dedent"):
            tok = self.peek()
            raise CompileError("unexpected end of file: unclosed struct body",
                               tok[2], tok[3])
        self.next()
        return ["struct", name[1], fields, methods, t[2], t[3], tps, packed, align, derive]

    def parse_union(self):
        t = self.expect("kw", "union", "`union`")
        name = self.expect("id", None, "union name")
        self.expect("op", ":", "`:`")
        if not self.eat("nl"):
            tok = self.peek()
            raise CompileError("expected an indented union body, found %s"
                               % describe(tok), tok[2], tok[3])
        while self.at("nl"):
            self.next()
        if not self.at("indent"):
            tok = self.peek()
            raise CompileError("expected an indented union body, found %s"
                               % describe(tok), tok[2], tok[3])
        self.next()
        fields = []
        while not self.at("dedent") and not self.at("eof"):
            while self.at("nl"):
                self.next()
            if self.at("dedent") or self.at("eof"):
                break
            fn = self.expect("id", None, "a field name")
            self.expect("op", ":", "`:`")
            ft = self.parse_type()
            fields.append([fn[1], ft, fn[2], fn[3]])
            if not (self.at("nl") or self.at("dedent") or self.at("eof")):
                tok = self.peek()
                raise CompileError("expected end of line, found %s"
                                   % describe(tok), tok[2], tok[3])
        if not self.at("dedent"):
            tok = self.peek()
            raise CompileError("unexpected end of file: unclosed union body",
                               tok[2], tok[3])
        self.next()
        return ["union", name[1], fields, t[2], t[3]]

    def parse_tparams(self):
        tps = []
        if self.eat("op", "["):
            tps.append(self.parse_tp_entry())
            while self.eat("op", ","):
                tps.append(self.parse_tp_entry())
            self.expect("op", "]", "`]`")
        return tps

    def parse_tp_entry(self):
        t = self.expect("id", None, "a type parameter name")
        name = t[1]
        if self.eat("op", ":"):
            ann = self.expect("id", None, "a type annotation")
            name = "%s:%s" % (name, ann[1])
        return name

    def scan_targs(self, off, closer):
        t0 = self.toks[self.i + off]
        if t0[0] != "op" or t0[1] != "[":
            return False
        depth = 0
        any = False
        anyid = False
        commas = 0
        i = self.i + off + 1
        while i < len(self.toks):
            t = self.toks[i]
            if t[0] == "op" and t[1] == "[":
                depth = depth + 1
            elif t[0] == "op" and t[1] == "]":
                if depth == 0:
                    if not any:
                        return False
                    nt = self.toks[i + 1]
                    if not (nt[0] == "op" and nt[1] == closer):
                        return False
                    if closer == "{":
                        return True
                    return anyid or commas > 0
                depth = depth - 1
            elif t[0] == "id":
                any = True
                anyid = True
            elif t[0] == "int":
                any = True
            elif t[0] == "op" and t[1] == ",":
                if depth == 0:
                    commas += 1
            elif t[0] == "op" and t[1] in ("[", "]"):
                pass
            else:
                return False
            i = i + 1
        return False

    def parse_targs(self):
        self.expect("op", "[", "`[`")
        tas = [self.parse_type()]
        while self.eat("op", ","):
            tas.append(self.parse_type())
        self.expect("op", "]", "`]`")
        return tas

    def parse_def(self):
        fnattrs = []
        if self.at("op", "@"):
            _, _, fnattrs, _ = self.parse_attrs()
        elif self.pend_any:
            fnattrs = self.pend_fnattrs
            self.pend_any = False
        for a in fnattrs:
            if a not in self.FN_ATTRS:
                tok = self.peek()
                raise CompileError("attribute `@%s` is not allowed on a "
                                   "function" % a, tok[2], tok[3])
        self.next()
        name = self.expect("id", None, "function name")
        tps = self.parse_tparams()
        self.expect("op", "(", "`(`")
        params = []
        if not self.at("op", ")"):
            while True:
                if self.at("kw", "mut"):
                    self.next()
                pn = self.expect("id", None, "parameter name")
                pt = ""
                if pn[1] != "self" or self.at("op", ":"):
                    self.expect("op", ":", "`:`")
                    pt = self.parse_type()
                params.append([pn[1], pt, pn[2], pn[3]])
                if not self.eat("op", ","):
                    break
        self.expect("op", ")", "`)`")
        ret = ""
        if self.eat("op", "->"):
            ret = self.parse_type()
        body = self.parse_block()
        return ["def", name[1], params, ret, body, name[2], name[3], tps, fnattrs]

    def parse_macrodef(self):
        t = self.next()
        name = self.expect("id", None, "a macro name")
        self.expect("op", "(", "`(`")
        params = []
        if not self.at("op", ")"):
            while True:
                pn = self.expect("id", None, "a parameter name")
                params.append(pn[1])
                if not self.eat("op", ","):
                    break
        self.expect("op", ")", "`)`")
        self.expect("op", "=", "`=`")
        body = self.parse_expr()
        return ["macrodef", name[1], params, body, t[2], t[3]]

    def extern_ahead(self):
        if self.i + 1 >= len(self.toks):
            return False
        nt = self.toks[self.i + 1]
        return nt[0] == "kw" and nt[1] == "def"

    def parse_export_def(self):
        self.next()
        nt = self.peek()
        if not self.at("kw", "def"):
            raise CompileError("expected `def` after `export`, found %s"
                               % describe(nt), nt[2], nt[3])
        d = self.parse_def()
        d.append(True)
        return d

    def parse_extern(self):
        self.next()
        self.expect("kw", "def", "`def`")
        name = self.expect("id", None, "function name")
        self.expect("op", "(", "`(`")
        params = []
        if not self.at("op", ")"):
            while True:
                pn = self.expect("id", None, "parameter name")
                self.expect("op", ":", "`:`")
                pt = self.parse_type()
                params.append([pn[1], pt, pn[2], pn[3]])
                if not self.eat("op", ","):
                    break
        self.expect("op", ")", "`)`")
        self.expect("op", "->", "`->`")
        ret = self.parse_type()
        body = []
        if self.at("op", ":"):
            body = self.parse_block()
        return ["extern", name[1], params, ret, body, name[2], name[3]]

    def parse_type(self):
        if self.at("op", "&"):
            self.next()
            if self.eat("kw", "mut"):
                return "&mut " + self.parse_type()
            return "&" + self.parse_type()
        if self.at("op", "["):
            self.next()
            inner = self.parse_type()
            if self.eat("op", ";"):
                ntok = self.peek()
                if ntok[0] == "int":
                    self.next()
                    nval = _digits_of(ntok[1])
                elif ntok[0] == "id":
                    self.next()
                    nval = ntok[1]
                else:
                    raise CompileError("expected an array length, found %s"
                                       % describe(ntok), ntok[2], ntok[3])
                self.expect("op", "]", "`]`")
                return "[%s;%s]" % (inner, nval)
            self.expect("op", "]", "`]`")
            return "[%s]" % inner
        if self.at("kw", "nil"):
            self.next()
            return "nil"
        if self.at("int", None):
            it = self.next()
            return _digits_of(it[1])
        t = self.expect("id", None, "a type name")
        if t[1] == "list":
            self.expect("op", "[", "`[` after `list`")
            inner = self.parse_type()
            self.expect("op", "]", "`]`")
            return "list[%s]" % inner
        if t[1] == "dict":
            self.expect("op", "[", "`[` after `dict`")
            k = self.parse_type()
            self.expect("op", ",", "`,`")
            v = self.parse_type()
            self.expect("op", "]", "`]`")
            return "dict[%s,%s]" % (k, v)
        if t[1] == "ptr":
            self.expect("op", "[", "`[` after `ptr`")
            inner = self.parse_type()
            self.expect("op", "]", "`]`")
            return "ptr[%s]" % inner
        if t[1] == "fn" and self.at("op", "("):
            self.next()
            sig = "fn("
            if not self.at("op", ")"):
                sig = sig + self.parse_type()
                while self.eat("op", ","):
                    sig = sig + "," + self.parse_type()
            self.expect("op", ")", "`)`")
            if self.eat("op", "->"):
                return sig + ")->" + self.parse_type()
            return sig + ")->nil"
        if self.at("op", "["):
            self.next()
            nm = t[1] + "[" + self.parse_type()
            while self.eat("op", ","):
                nm = nm + "," + self.parse_type()
            self.expect("op", "]", "`]`")
            return nm + "]"
        return t[1]

    def parse_block(self):
        self.expect("op", ":", "`:`")
        self.justblock = False
        while self.at("nl"):
            self.next()
        if self.at("indent"):
            self.next()
            body = []
            while not self.at("dedent") and not self.at("eof"):
                while self.at("nl"):
                    self.next()
                if self.at("dedent") or self.at("eof"):
                    break
                body.append(self.parse_stmt())
            if not self.at("dedent"):
                t = self.peek()
                raise CompileError("unexpected end of file: unclosed block", t[2], t[3])
            self.next()
            self.justblock = True
            return body
        body = [self.parse_simple()]
        self.justblock = True
        return body

    def parse_pattern(self):
        t = self.peek()
        if t[0] in ("int", "fnum", "str"):
            self.next()
            if t[0] == "int":
                e = ["num", t[1], t[2], t[3], t[4]]
            elif t[0] == "fnum":
                e = ["fnum", t[1], t[2], t[3]]
                if len(t) > 4:
                    e.append(t[4])
            else:
                e = ["str", t[1], t[2], t[3]]
            return ["pat", "lit", e, t[2], t[3]]
        if t[0] == "op" and t[1] == "-":
            nt = self.toks[self.i + 1]
            if nt[0] in ("int", "fnum"):
                self.next()
                self.next()
                if nt[0] == "int":
                    e = ["num", nt[1], nt[2], nt[3], nt[4]]
                else:
                    e = ["fnum", nt[1], nt[2], nt[3]]
                if len(nt) > 4:
                    e.append(nt[4])
                return ["pat", "lit", ["un", "-", e, t[2], t[3]], t[2], t[3]]
        if t[0] == "kw" and t[1] in ("true", "false", "nil"):
            self.next()
            if t[1] == "true":
                e = ["bool", True, t[2], t[3]]
            elif t[1] == "false":
                e = ["bool", False, t[2], t[3]]
            else:
                e = ["nil", t[2], t[3]]
            return ["pat", "lit", e, t[2], t[3]]
        if t[0] == "id":
            if t[1] == "_":
                self.next()
                return ["pat", "wild", t[2], t[3]]
            self.next()
            if self.at("op", "."):
                self.next()
                vt = self.expect("id", None, "a variant name")
                subs = []
                if self.eat("op", "("):
                    if not self.at("op", ")"):
                        while True:
                            subs.append(self.parse_pattern())
                            if not self.eat("op", ","):
                                break
                            if self.at("op", ")"):
                                break
                    self.expect("op", ")", "`)`")
                return ["pat", "variant", t[1], vt[1], subs, t[2], t[3]]
            if self.eat("op", "("):
                subs = []
                if not self.at("op", ")"):
                    while True:
                        subs.append(self.parse_pattern())
                        if not self.eat("op", ","):
                            break
                        if self.at("op", ")"):
                            break
                self.expect("op", ")", "`)`")
                return ["pat", "variant", "", t[1], subs, t[2], t[3]]
            return ["pat", "bind", t[1], t[2], t[3]]
        raise CompileError("expected a pattern, found %s" % describe(t), t[2], t[3])

    def parse_match(self):
        t = self.next()
        subj = self.parse_expr()
        self.expect("op", ":", "`:`")
        if not self.eat("nl"):
            nt = self.peek()
            raise CompileError("expected a newline after the `match` subject",
                               nt[2], nt[3])
        if not self.at("indent"):
            nt = self.peek()
            raise CompileError("expected an indented `match` body, found %s"
                               % describe(nt), nt[2], nt[3])
        self.next()
        cases = []
        while True:
            while self.at("nl"):
                self.next()
            if self.at("dedent"):
                self.next()
                break
            if self.at("eof"):
                nt = self.peek()
                raise CompileError("unexpected end of file: unclosed `match`",
                                   nt[2], nt[3])
            ct = self.expect("kw", "case", "`case`")
            pat = self.parse_pattern()
            guard = None
            if self.eat("kw", "if"):
                guard = self.parse_expr()
            body = self.parse_block()
            cases.append(["case", pat, body, guard, ct[2], ct[3]])
        return ["match", subj, cases, t[2], t[3]]

    def parse_enum(self):
        t = self.next()
        name = self.expect("id", None, "an enum name")
        self.expect("op", ":", "`:`")
        if not self.eat("nl"):
            nt = self.peek()
            raise CompileError("expected a newline after the `enum` header",
                               nt[2], nt[3])
        while self.at("nl"):
            self.next()
        if not self.at("indent"):
            nt = self.peek()
            raise CompileError("expected an indented `enum` body, found %s"
                               % describe(nt), nt[2], nt[3])
        self.next()
        variants = []
        while True:
            while self.at("nl"):
                self.next()
            if self.at("dedent"):
                self.next()
                break
            if self.at("eof"):
                nt = self.peek()
                raise CompileError("unexpected end of file: unclosed `enum`",
                                   nt[2], nt[3])
            vt = self.expect("id", None, "a variant name")
            pairs = []
            if self.eat("op", "("):
                if not self.at("op", ")"):
                    while True:
                        pn = self.expect("id", None, "a payload name")
                        self.expect("op", ":", "`:`")
                        pt = self.parse_type()
                        pairs.append([pn[1], pt, pn[2], pn[3]])
                        if not self.eat("op", ","):
                            break
                        if self.at("op", ")"):
                            break
                self.expect("op", ")", "`)`")
            variants.append(["evar", vt[1], pairs, vt[2], vt[3]])
        return ["enum", name[1], variants, t[2], t[3]]

    def parse_stmt(self):
        if self.at("kw", "if"):
            node = self.parse_if()
        elif self.at("kw", "while"):
            node = self.parse_while()
        elif self.at("kw", "for"):
            node = self.parse_for()
        elif self.at("kw", "unsafe"):
            node = self.parse_unsafe()
        elif self.at("kw", "match"):
            node = self.parse_match()
        elif self.at("kw", "enum"):
            t = self.peek()
            raise CompileError("`enum` is only allowed at the top level of a module",
                               t[2], t[3])
        elif self.at("kw", "union"):
            t = self.peek()
            raise CompileError("`union` is only allowed at the top level of a module",
                               t[2], t[3])
        else:
            if self.at("kw", "import") or self.at("kw", "from"):
                t = self.peek()
                raise CompileError("`import` is only allowed at the top level of a module",
                                   t[2], t[3])
            return self.parse_simple()
        self.justblock = False
        return node

    def parse_unsafe(self):
        t = self.next()
        body = self.parse_block()
        return ["unsafe", body, t[2], t[3]]

    def parse_simple(self):
        if self.at("kw", "let"):
            node = self.parse_let()
        elif self.at("kw", "const"):
            node = self.parse_constdef(True)
        elif self.at("kw", "return"):
            node = self.parse_return()
        elif self.at("kw", "break"):
            t = self.next()
            node = ["break", t[2], t[3]]
        elif self.at("kw", "continue"):
            t = self.next()
            node = ["continue", t[2], t[3]]
        elif self.at("kw", "defer"):
            t = self.next()
            node = ["defer", self.parse_expr(), t[2], t[3]]
        else:
            node = self.parse_assign_or_expr()
        if self.at("nl"):
            self.next()
        elif not (self.at("eof") or self.at("dedent")):
            t = self.peek()
            if t[0] == "op" and t[1] in (",", ")", "]", "}"):
                self.justblock = False
                return node
            if not self.justblock:
                raise CompileError("expected end of line, found %s" % describe(t), t[2], t[3])
        self.justblock = False
        return node

    def parse_let(self):
        self.next()
        mut = False
        if self.at("kw", "mut"):
            self.next()
            mut = True
        name = self.expect("id", None, "a variable name")
        ty = ""
        if self.eat("op", ":"):
            ty = self.parse_type()
        self.expect("op", "=", "`=`")
        val = self.parse_expr()
        return ["let", name[1], ty, val, mut, name[2], name[3]]

    def parse_constdef(self, in_body):
        t = self.next()
        if self.at("kw", "def"):
            if in_body:
                raise CompileError("functions can only be declared at the top "
                                   "level of a module", t[2], t[3])
            return self.parse_def()
        name = self.expect("id", None, "a constant name")
        ty = ""
        if self.eat("op", ":"):
            ty = self.parse_type()
        self.expect("op", "=", "`=`")
        val = self.parse_expr()
        return ["const", name[1], ty, val, False, name[2], name[3]]

    def parse_return(self):
        t = self.next()
        val = None
        if not (self.at("nl") or self.at("eof") or self.at("dedent")):
            val = self.parse_expr()
        return ["return", val, t[2], t[3]]

    def parse_assign_or_expr(self):
        e = self.parse_expr()
        if self.at("op", "="):
            op = self.next()
            if e[0] not in ("var", "index", "field"):
                raise CompileError("invalid assignment target", e[-2], e[-1])
            rhs = self.parse_expr()
            return ["assign", e, rhs, op[2], op[3]]
        return ["expr", e, e[-2], e[-1]]

    def parse_if(self):
        t = self.next()
        branches = []
        cond = self.parse_expr()
        body = self.parse_block()
        branches.append([cond, body])
        els = None
        while True:
            while self.at("nl"):
                self.next()
            if self.at("kw", "elif"):
                self.next()
                c2 = self.parse_expr()
                b2 = self.parse_block()
                branches.append([c2, b2])
            elif self.at("kw", "else"):
                self.next()
                els = self.parse_block()
                break
            else:
                break
        return ["if", branches, els, t[2], t[3]]

    def parse_while(self):
        t = self.next()
        cond = self.parse_expr()
        body = self.parse_block()
        return ["while", cond, body, t[2], t[3]]

    def parse_for(self):
        t = self.next()
        if self.eat("op", "("):
            k = self.expect("id", None, "a key variable name")
            self.expect("op", ",", "`,` between the pair names")
            v = self.expect("id", None, "a value variable name")
            self.expect("op", ")", "`)`")
            self.expect("kw", "in", "`in`")
            it = self.parse_expr()
            body = self.parse_block()
            return ["forpair", k[1], v[1], it, body, t[2], t[3]]
        name = self.expect("id", None, "a loop variable name")
        self.expect("kw", "in", "`in`")
        it = self.parse_expr()
        body = self.parse_block()
        return ["for", name[1], it, body, t[2], t[3]]

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        e = self.parse_and()
        while self.at("kw", "or"):
            op = self.next()
            e = ["bin", "or", e, self.parse_and(), op[2], op[3]]
        return e

    def parse_and(self):
        e = self.parse_not()
        while self.at("kw", "and"):
            op = self.next()
            e = ["bin", "and", e, self.parse_not(), op[2], op[3]]
        return e

    def parse_not(self):
        if self.at("kw", "not"):
            op = self.next()
            return ["un", "not", self.parse_not(), op[2], op[3]]
        return self.parse_cmp()

    def parse_cmp(self):
        e = self.parse_add()
        t = self.peek()
        if t[0] == "op" and t[1] in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            return ["bin", t[1], e, self.parse_add(), t[2], t[3]]
        return e

    def parse_add(self):
        e = self.parse_mul()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.next()
            e = ["bin", op[1], e, self.parse_mul(), op[2], op[3]]
        return e

    def parse_mul(self):
        e = self.parse_unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/", "%"):
            op = self.next()
            e = ["bin", op[1], e, self.parse_unary(), op[2], op[3]]
        return e

    def parse_unary(self):
        if self.at("op", "-"):
            op = self.next()
            return ["un", "-", self.parse_unary(), op[2], op[3]]
        return self.parse_postfix()

    def lambda_ahead(self):
        depth = 0
        hascolon = False
        i = self.i + 1
        while i < len(self.toks):
            t = self.toks[i]
            if t[0] == "op" and t[1] in ("(", "[", "{"):
                depth = depth + 1
            elif t[0] == "op" and t[1] in (")", "]", "}"):
                depth = depth - 1
                if depth == 0:
                    nt = self.toks[i + 1]
                    if nt[0] == "op" and nt[1] == "->":
                        return True
                    return hascolon and nt[0] == "op" and nt[1] == ":"
            elif depth == 1 and t[0] == "op" and t[1] == ":":
                hascolon = True
            i = i + 1
        return False

    def parse_fnexpr(self):
        t = self.next()
        self.expect("op", "(", "`(`")
        params = []
        if not self.at("op", ")"):
            while True:
                is_mut = False
                if self.at("kw", "mut"):
                    self.next()
                    is_mut = True
                pn = self.expect("id", None, "a parameter name")
                self.expect("op", ":", "`:`")
                pt = self.parse_type()
                params.append([pn[1], pt, pn[2], pn[3]])
                if not self.eat("op", ","):
                    break
                if self.at("op", ")"):
                    break
        self.expect("op", ")", "`)`")
        ret = ""
        if self.eat("op", "->"):
            ret = self.parse_type()
        caps = []
        if self.at("kw", "capture"):
            self.next()
            while True:
                self.expect("op", "&", "`&`")
                self.expect("kw", "mut", "`mut`")
                cn = self.expect("id", None, "a capture name")
                caps.append(cn[1])
                if not self.eat("op", ","):
                    break
        body = self.parse_block()
        return ["fnexpr", params, ret, body, t[2], t[3], caps]

    def parse_postfix(self):
        e = self.parse_atom()
        while True:
            if self.at("op", "("):
                op = self.next()
                args = []
                if not self.at("op", ")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.eat("op", ","):
                            break
                        if self.at("op", ")"):
                            break
                self.expect("op", ")", "`)`")
                e = ["call", e, args, op[2], op[3], []]
            elif self.at("op", "[") and self.scan_targs(0, "("):
                tas = self.parse_targs()
                op = self.expect("op", "(", "`(`")
                args = []
                if not self.at("op", ")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.eat("op", ","):
                            break
                        if self.at("op", ")"):
                            break
                self.expect("op", ")", "`)`")
                e = ["call", e, args, op[2], op[3], tas]
            elif self.at("op", "["):
                op = self.next()
                idx = self.parse_expr()
                if self.at("op", ".."):
                    self.next()
                    hi = self.parse_expr()
                    idx = ["rng", idx, hi, op[2], op[3]]
                self.expect("op", "]", "`]`")
                e = ["index", e, idx, op[2], op[3]]
            elif self.at("op", "."):
                self.next()
                nm = self.expect("id", None, "a field or method name")
                e = ["field", e, nm[1], nm[2], nm[3]]
            elif self.at("op", "?"):
                q = self.next()
                e = ["question", e, q[2], q[3]]
            elif self.at("op", "!"):
                if e[0] != "var":
                    raise CompileError("`!` must follow a macro name",
                                       e[2], e[3])
                op = self.next()
                self.expect("op", "(", "`(` after `!`")
                args = []
                if not self.at("op", ")"):
                    while True:
                        args.append(self.parse_expr())
                        if not self.eat("op", ","):
                            break
                        if self.at("op", ")"):
                            break
                self.expect("op", ")", "`)`")
                e = ["mac", e[1], args, op[2], op[3]]
            else:
                break
        return e

    def parse_atom(self):
        t = self.peek()
        if t[0] == "int":
            self.next()
            return ["num", t[1], t[2], t[3], t[4]]
        if t[0] == "fnum":
            self.next()
            e = ["fnum", t[1], t[2], t[3]]
            if len(t) > 4:
                e.append(t[4])
            return e
        if t[0] == "str":
            self.next()
            return ["str", t[1], t[2], t[3]]
        if t[0] == "id":
            nxt = self.toks[self.i + 1]
            if t[1] == "sizeof" and nxt[0] == "op" and nxt[1] == "(":
                self.next()
                self.expect("op", "(", "`(`")
                ty = self.parse_type()
                self.expect("op", ")", "`)`")
                return ["sizeof", ty, t[2], t[3]]
            if t[1] == "alignof" and nxt[0] == "op" and nxt[1] == "(":
                self.next()
                self.expect("op", "(", "`(`")
                ty = self.parse_type()
                self.expect("op", ")", "`)`")
                return ["alignof", ty, t[2], t[3]]
            if t[1] == "offset_of" and nxt[0] == "op" and nxt[1] == "(":
                self.next()
                self.expect("op", "(", "`(`")
                ty = self.parse_type()
                self.expect("op", ",", "`,`")
                ft = self.expect("str", None, "a field name string")
                self.expect("op", ")", "`)`")
                return ["offsetof", ty, ft[1], t[2], t[3]]
            if nxt[0] == "op" and nxt[1] == "{":
                return self.parse_slit()
            if nxt[0] == "op" and nxt[1] == "[" and self.scan_targs(1, "{"):
                return self.parse_slit()
            if t[1] == "fn" and nxt[0] == "op" and nxt[1] == "(" and self.lambda_ahead():
                return self.parse_fnexpr()
            self.next()
            return ["var", t[1], t[2], t[3]]
        if t[0] == "kw":
            if t[1] == "true":
                self.next()
                return ["bool", True, t[2], t[3]]
            if t[1] == "false":
                self.next()
                return ["bool", False, t[2], t[3]]
            if t[1] == "nil":
                self.next()
                return ["nil", t[2], t[3]]
        if t[0] == "op" and t[1] == "(":
            self.next()
            e = self.parse_expr()
            self.expect("op", ")", "`)`")
            return e
        if t[0] == "op" and t[1] == "{":
            return self.parse_dictlit()
        if t[0] == "op" and t[1] == "[":
            self.next()
            items = []
            if not self.at("op", "]"):
                while True:
                    items.append(self.parse_expr())
                    if not self.eat("op", ","):
                        break
                    if self.at("op", "]"):
                        break
            self.expect("op", "]", "`]`")
            return ["list", items, t[2], t[3]]
        raise CompileError("expected an expression, found %s" % describe(t), t[2], t[3])

    def parse_dictlit(self):
        t = self.next()
        pairs = []
        if not self.at("op", "}"):
            while True:
                k = self.parse_expr()
                self.expect("op", ":", "`:`")
                v = self.parse_expr()
                pairs.append([k, v, k[-2], k[-1]])
                if not self.eat("op", ","):
                    break
                if self.at("op", "}"):
                    break
        self.expect("op", "}", "`}`")
        return ["dict", pairs, t[2], t[3]]

    def parse_slit(self):
        name = self.next()
        nm = name[1]
        if self.at("op", "["):
            tas = self.parse_targs()
            nm = name[1] + "[" + ",".join(tas) + "]"
        self.next()
        fields = []
        if not self.at("op", "}"):
            while True:
                fn = self.expect("id", None, "a field name")
                self.expect("op", ":", "`:`")
                v = self.parse_expr()
                fields.append([fn[1], v, fn[2], fn[3]])
                if not self.eat("op", ","):
                    break
                if self.at("op", "}"):
                    break
        self.expect("op", "}", "`}`")
        return ["slit", nm, fields, name[2], name[3]]

def _mclone(n):
    if isinstance(n, list):
        return [_mclone(x) for x in n]
    return n

def _mac_has_fnexpr(e):
    if isinstance(e, list):
        if e and isinstance(e[0], str) and e[0] == "fnexpr":
            return True
        return any(_mac_has_fnexpr(x) for x in e)
    return False

def _mac_mark(e, params):
    if isinstance(e, list):
        if e and isinstance(e[0], str):
            if e[0] == "var":
                if e[1] not in params and not (len(e) > 4 and e[4] == "m"):
                    e.append("m")
                return
            if e[0] in ("num", "str", "bool", "fnum", "nil"):
                return
            for x in e[1:]:
                _mac_mark(x, params)
        else:
            for x in e:
                _mac_mark(x, params)

def _mac_subst(e, pmap):
    if isinstance(e, list):
        if e and isinstance(e[0], str):
            if e[0] == "var":
                if e[1] in pmap and not (len(e) > 4 and e[4] == "m"):
                    e[:] = _mclone(pmap[e[1]])
                return
            for x in e[1:]:
                _mac_subst(x, pmap)
        else:
            for x in e:
                _mac_subst(x, pmap)

def expand_macros(items):
    macs = {}
    for it in items:
        if it[0] == "macrodef":
            if it[1] in macs:
                raise CompileError("the macro `%s` is defined multiple times"
                                   % it[1], it[4], it[5])
            macs[it[1]] = it
    if not macs:
        return
    for it in items:
        if it[0] != "macrodef":
            _expand_node(it, macs, 0)

DERIVE_TRAITS = ("show", "default", "json")
NODE_WIDTHS = ("i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64")


def expand_derives(items):
    extra = []
    unit_structs = []
    json_structs = []
    for it in items:
        if it[0] == "struct":
            unit_structs.append(it[1])
            if len(it) > 9 and it[9] and not it[6] and "json" in it[9].split(","):
                json_structs.append(it[1])
    for it in items:
        if it[0] == "struct" and len(it) > 9 and it[9]:
            _derive_struct(it, extra, unit_structs, json_structs)
    items.extend(extra)


def _derive_struct(item, extra, unit_structs, json_structs):
    name = item[1]
    line, col = item[4], item[5]
    if item[6]:
        raise CompileError("@derive does not support the generic struct `%s`"
                           % name, line, col)
    for trait in item[9].split(","):
        if trait == "show":
            item[3].append(_derive_show_py(item))
        elif trait == "default":
            extra.append(_derive_default_py(item))
        elif trait == "json":
            _derive_json_py(item, extra, unit_structs, json_structs)


def _derive_show_py(item):
    name = item[1]
    line, col = item[4], item[5]
    body = [["let", "out", "str", ["str", name + "{", line, col], True, line, col]]
    for i, f in enumerate(item[2]):
        pre = (", " + f[0] + ": ") if i > 0 else (f[0] + ": ")
        a1 = ["bin", "+", ["var", "out", line, col], ["str", pre, line, col], line, col]
        a2 = ["bin", "+", a1, _show_value_py(f[1], f[0], line, col), line, col]
        body.append(["assign", ["var", "out", line, col], a2, line, col])
    tail = ["bin", "+", ["var", "out", line, col], ["str", "}", line, col], line, col]
    body.append(["return", tail, line, col])
    return ["def", "show", [["self", name, line, col]], "str", body, line, col, [], []]


def _show_value_py(ftype, fname, line, col):
    fv = ["field", ["var", "self", line, col], fname, line, col]
    if ftype == "str":
        return fv
    if (ftype in ("int", "f64", "f32", "bool", "bytes")
            or ftype.startswith(("list[", "dict[", "ptr[", "own["))
            or ftype in NODE_WIDTHS):
        return ["call", ["var", "str", line, col], [fv], line, col, []]
    return ["call", ["field", fv, "show", line, col], [], line, col, []]


def _derive_default_py(item):
    name = item[1]
    line, col = item[4], item[5]
    fields = []
    for f in item[2]:
        fields.append([f[0], _zero_value_py(f[1], name, f[0], line, col), f[2], f[3]])
    slit = ["slit", name, fields, line, col]
    body = [["return", slit, line, col]]
    return ["def", name + "_default", [], name, body, line, col, [], []]


def _zero_value_py(ftype, sname, fname, line, col):
    if ftype == "int" or ftype in NODE_WIDTHS:
        return ["num", 0, line, col, ""]
    if ftype == "f64" or ftype == "f32":
        return ["fnum", 0.0, line, col, ""]
    if ftype == "bool":
        return ["bool", False, line, col]
    if ftype == "str":
        return ["str", "", line, col]
    if ftype.startswith("list["):
        return ["list", [], line, col]
    if ftype.startswith("dict["):
        return ["dict", [], line, col]
    if ftype.startswith("ptr[") or ftype.startswith("own["):
        return ["nil", line, col]
    if ftype == "bytes":
        zero = ["num", 0, line, col, ""]
        return ["call", ["var", "bytes_new", line, col], [zero, zero], line, col, []]
    if ftype in ("Arena", "Allocator") or ftype.startswith(
            ("thread[", "fn(")):
        raise CompileError("@derive default cannot build field `%s.%s` of "
                           "type `%s`" % (sname, fname, ftype), line, col)
    return ["call", ["var", ftype + "_default", line, col], [], line, col, []]


def _json_needs_escape_py(t):
    if t == "str":
        return True
    if t.startswith("list[") and t.endswith("]") and len(t) >= 7:
        return _json_needs_escape_py(t[5:-1])
    if t.startswith("dict[") and t.endswith("]") and len(t) >= 8:
        inner = t[5:-1]
        ci = _ty_comma(inner)
        if ci >= 0:
            if inner[:ci] == "str":
                return True
            return _json_needs_escape_py(inner[ci + 1:])
        return False
    return False


def _json_hex_py(v, line, col):
    return ["call", ["var", "substr", line, col],
            [["str", "0123456789abcdef", line, col], v,
             ["num", 1, line, col, ""]], line, col, []]


def _json_value_py(t, v, sname, line, col):
    if t == "str":
        esc = ["call", ["var", sname + "_json_escape", line, col], [v], line, col, []]
        return ["bin", "+", ["str", "\"", line, col],
                ["bin", "+", esc, ["str", "\"", line, col], line, col], line, col]
    if t in ("int", "f64", "f32", "bool") or t in NODE_WIDTHS:
        return ["call", ["var", "str", line, col], [v], line, col, []]
    if t.startswith("ptr[") or t.startswith("own["):
        return ["str", "null", line, col]
    return ["call", ["field", v, "to_json", line, col], [], line, col, []]


def _json_field_py(t, v, stmts, sname, depth, line, col):
    if t.startswith("list[") and t.endswith("]") and len(t) >= 7:
        et = t[5:-1]
        stmts.append(["assign", ["var", "out", line, col],
                      ["bin", "+", ["var", "out", line, col], ["str", "[", line, col], line, col],
                      line, col])
        iname = "jv%d" % depth
        stmts.append(["let", iname, "int", ["num", 0, line, col, ""], True, line, col])
        ev = ["index", v, ["var", iname, line, col], line, col]
        cond = ["bin", "<", ["var", iname, line, col],
                ["call", ["var", "len", line, col], [v], line, col, []], line, col]
        loop = [["if", [[["bin", ">", ["var", iname, line, col],
                          ["num", 0, line, col, ""], line, col],
                         [["assign", ["var", "out", line, col],
                           ["bin", "+", ["var", "out", line, col],
                            ["str", ",", line, col], line, col], line, col]]]], None, line, col]]
        _json_field_py(et, ev, loop, sname, depth + 1, line, col)
        loop.append(["assign", ["var", iname, line, col],
                     ["bin", "+", ["var", iname, line, col],
                      ["num", 1, line, col, ""], line, col], line, col])
        stmts.append(["while", cond, loop, line, col])
        stmts.append(["assign", ["var", "out", line, col],
                      ["bin", "+", ["var", "out", line, col], ["str", "]", line, col], line, col],
                      line, col])
        return
    if t.startswith("dict[") and t.endswith("]") and len(t) >= 8:
        inner = t[5:-1]
        ci = _ty_comma(inner)
        if ci < 0:
            return
        kt = inner[:ci]
        vt = inner[ci + 1:]
        stmts.append(["assign", ["var", "out", line, col],
                      ["bin", "+", ["var", "out", line, col], ["str", "{", line, col], line, col],
                      line, col])
        kname = "jk%d" % depth
        stmts.append(["let", kname, "list[%s]" % kt,
                      ["call", ["field", v, "keys", line, col], [], line, col, []],
                      False, line, col])
        iname = "jv%d" % depth
        stmts.append(["let", iname, "int", ["num", 0, line, col, ""], True, line, col])
        kv = ["index", ["var", kname, line, col], ["var", iname, line, col], line, col]
        cond = ["bin", "<", ["var", iname, line, col],
                ["call", ["var", "len", line, col], [["var", kname, line, col]], line, col, []],
                line, col]
        loop = [["if", [[["bin", ">", ["var", iname, line, col],
                          ["num", 0, line, col, ""], line, col],
                         [["assign", ["var", "out", line, col],
                           ["bin", "+", ["var", "out", line, col],
                            ["str", ",", line, col], line, col], line, col]]]], None, line, col]]
        if kt == "str":
            loop.append(["assign", ["var", "out", line, col],
                         ["bin", "+", ["var", "out", line, col],
                          ["bin", "+", ["str", "\"", line, col],
                           ["bin", "+", ["call", ["var", sname + "_json_escape", line, col],
                                         [kv], line, col, []],
                            ["str", "\"", line, col], line, col], line, col], line, col],
                         line, col])
        else:
            loop.append(["assign", ["var", "out", line, col],
                         ["bin", "+", ["var", "out", line, col],
                          ["bin", "+", ["str", "\"", line, col],
                           ["bin", "+", ["call", ["var", "str", line, col], [kv], line, col, []],
                            ["str", "\"", line, col], line, col], line, col], line, col],
                         line, col])
        loop.append(["assign", ["var", "out", line, col],
                     ["bin", "+", ["var", "out", line, col], ["str", ":", line, col], line, col],
                     line, col])
        _json_field_py(vt, ["index", v, kv, line, col], loop, sname, depth + 1, line, col)
        loop.append(["assign", ["var", iname, line, col],
                     ["bin", "+", ["var", iname, line, col],
                      ["num", 1, line, col, ""], line, col], line, col])
        stmts.append(["while", cond, loop, line, col])
        stmts.append(["assign", ["var", "out", line, col],
                      ["bin", "+", ["var", "out", line, col], ["str", "}", line, col], line, col],
                      line, col])
        return
    stmts.append(["assign", ["var", "out", line, col],
                  ["bin", "+", ["var", "out", line, col],
                   _json_value_py(t, v, sname, line, col), line, col], line, col])


def _json_ok_py(t, sname, fname, line, col, unit_structs, json_structs):
    if t in ("int", "f64", "f32", "bool", "str") or t in NODE_WIDTHS:
        return True
    if t.startswith("ptr[") or t.startswith("own["):
        return True
    if t.startswith("list[") and t.endswith("]") and len(t) >= 7:
        return _json_ok_py(t[5:-1], sname, fname, line, col, unit_structs, json_structs)
    if t.startswith("dict[") and t.endswith("]") and len(t) >= 8:
        inner = t[5:-1]
        ci = _ty_comma(inner)
        if ci < 0:
            raise CompileError("@derive json cannot serialize field `%s.%s` of "
                               "type `%s`" % (sname, fname, t), line, col)
        kt = inner[:ci]
        if kt not in ("str", "int"):
            raise CompileError("@derive json cannot serialize field `%s.%s`: dict "
                               "keys must be `str` or `int`, found `%s`"
                               % (sname, fname, kt), line, col)
        return _json_ok_py(inner[ci + 1:], sname, fname, line, col, unit_structs, json_structs)
    if t[:1] == "[":
        raise CompileError("@derive json cannot serialize field `%s.%s` of "
                           "type `%s`" % (sname, fname, t), line, col)
    if t in ("bytes", "Arena", "Allocator", "Mutex", "Atomic") or t.startswith(
            ("fn(", "thread[", "Result[")):
        raise CompileError("@derive json cannot serialize field `%s.%s` of "
                           "type `%s`" % (sname, fname, t), line, col)
    if t in json_structs:
        return True
    if t in unit_structs:
        raise CompileError("@derive json cannot serialize field `%s.%s` of "
                           "type `%s`: struct `%s` does not derive `json`"
                           % (sname, fname, t, t), line, col)
    return True


def _json_escape_fn_py(sname, line, col):
    out = ["var", "out", line, col]

    def st(s):
        return ["str", s, line, col]

    def nm(n):
        return ["num", n, line, col, ""]

    def asg(v):
        return ["assign", out, ["bin", "+", out, v, line, col], line, col]

    body = [["let", "out", "str", st(""), True, line, col],
            ["let", "ji", "int", nm(0), True, line, col]]
    cond = ["bin", "<", ["var", "ji", line, col],
            ["call", ["var", "len", line, col], [["var", "s", line, col]], line, col, []],
            line, col]
    cv = ["call", ["var", "substr", line, col],
          [["var", "s", line, col], ["var", "ji", line, col], nm(1)], line, col, []]
    co = ["call", ["var", "ord", line, col], [["var", "jc", line, col]], line, col, []]
    loop = [["let", "jc", "str", cv, False, line, col],
            ["let", "jo", "int", co, False, line, col]]
    jv = ["var", "jc", line, col]
    jo = ["var", "jo", line, col]
    branches = [
        [["bin", "==", jv, st("\""), line, col], [asg(st("\\\""))]],
        [["bin", "==", jv, st("\\"), line, col], [asg(st("\\\\"))]],
        [["bin", "==", jo, nm(8), line, col], [asg(st("\\b"))]],
        [["bin", "==", jo, nm(9), line, col], [asg(st("\\t"))]],
        [["bin", "==", jo, nm(10), line, col], [asg(st("\\n"))]],
        [["bin", "==", jo, nm(12), line, col], [asg(st("\\f"))]],
        [["bin", "==", jo, nm(13), line, col], [asg(st("\\r"))]],
        [["bin", "<", jo, nm(32), line, col],
         [asg(["bin", "+",
               ["bin", "+", st("\\u00"),
                _json_hex_py(["bin", "/", jo, nm(16), line, col], line, col), line, col],
               _json_hex_py(["bin", "%", jo, nm(16), line, col], line, col), line, col])]],
    ]
    loop.append(["if", branches, [asg(jv)], line, col])
    loop.append(["assign", ["var", "ji", line, col],
                 ["bin", "+", ["var", "ji", line, col], nm(1), line, col], line, col])
    body.append(["while", cond, loop, line, col])
    body.append(["return", out, line, col])
    return ["def", sname + "_json_escape", [["s", "str", line, col]], "str", body, line, col,
            [], []]


def _derive_json_py(item, extra, unit_structs, json_structs):
    name = item[1]
    line, col = item[4], item[5]
    ok = True
    esc = False
    for f in item[2]:
        if not _json_ok_py(f[1], name, f[0], f[2], f[3], unit_structs, json_structs):
            ok = False
        if _json_needs_escape_py(f[1]):
            esc = True
    if not ok:
        return
    body = [["let", "out", "str", ["str", "{", line, col], True, line, col]]
    for i, f in enumerate(item[2]):
        pre = (",\"" + f[0] + "\":") if i > 0 else ("\"" + f[0] + "\":")
        a1 = ["bin", "+", ["var", "out", line, col], ["str", pre, line, col], line, col]
        body.append(["assign", ["var", "out", line, col], a1, line, col])
        _json_field_py(f[1], ["field", ["var", "self", line, col], f[0], line, col], body,
                       name, 0, line, col)
    body.append(["assign", ["var", "out", line, col],
                 ["bin", "+", ["var", "out", line, col], ["str", "}", line, col], line, col],
                 line, col])
    body.append(["return", ["var", "out", line, col], line, col])
    item[3].append(["def", "to_json", [["self", name, line, col]], "str", body, line, col,
                    [], []])
    if esc:
        extra.append(_json_escape_fn_py(name, line, col))


def _expand_node(e, macs, depth):
    if depth > 64:
        raise CompileError("macro expansion depth exceeded; a macro probably "
                           "expands into itself", 1, 1)
    if not isinstance(e, list) or not e:
        return
    if isinstance(e[0], str):
        tag = e[0]
        if tag == "mac":
            name = e[1]
            if name not in macs:
                raise CompileError(
                    "cannot find macro `%s` in this module; macros are "
                    "module-local and cannot be imported" % name, e[2], e[3])
            d = macs[name]
            params = d[2]
            args = e[2]
            if len(args) != len(params):
                raise CompileError(
                    "macro `%s` takes %d argument(s) but %d were supplied"
                    % (name, len(params), len(args)), e[2], e[3])
            body = _mclone(d[3])
            if _mac_has_fnexpr(body):
                raise CompileError("macro bodies are single expressions and "
                                   "cannot contain `fn` expressions",
                                   e[2], e[3])
            _mac_mark(body, set(params))
            pmap = {}
            for i, pn in enumerate(params):
                pmap[pn] = args[i]
            _mac_subst(body, pmap)
            e[:] = body
            _expand_node(e, macs, depth + 1)
            return
        if tag in ("num", "str", "bool", "fnum", "nil"):
            return
        for x in e[1:]:
            _expand_node(x, macs, depth + 1)
    else:
        for x in e:
            _expand_node(x, macs, depth + 1)

class Env:
    __slots__ = ("vars", "wmap", "parent", "defers", "file")

    def __init__(self, parent=None, file=None):
        self.vars = {}
        self.wmap = {}
        self.parent = parent
        self.defers = None
        self.file = file

class MutCell:
    """A mutable capture: reference to a variable slot in an outer frame."""
    __slots__ = ("scope", "name")

    def __init__(self, scope, name):
        self.scope = scope
        self.name = name

def type_name(v):
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, FI):
        return "u64" if v.w == "u64" else "int"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "f64"
    if isinstance(v, str):
        return "str"
    if isinstance(v, F32):
        return "f32"
    if isinstance(v, Own):
        return "own"
    if isinstance(v, SL):
        return "slice"
    if isinstance(v, WA):
        return "array"
    if isinstance(v, list):
        return "list"
    if isinstance(v, MndDict):
        return "dict"
    if isinstance(v, MStruct):
        return v.sd.name
    if isinstance(v, MndPtr):
        return "ptr"
    if isinstance(v, MndArena):
        return "arena"
    return type(v).__name__

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)

def is_f64(v):
    return isinstance(v, float)

def fdiv(l, r):
    if r != 0.0:
        return l / r
    if l != l or l == 0.0:
        return float("nan")
    return math.copysign(math.inf, l) * math.copysign(1.0, r)

def fmod_(l, r):
    if l != l or r != r or math.isinf(l) or r == 0.0:
        return float("nan")
    if math.isinf(r):
        return l
    return math.fmod(l, r)

def c_round(v):
    if v != v or math.isinf(v) or v == 0.0:
        return v
    f = math.floor(v)
    d = v - f
    if d > 0.5:
        return float(f + 1)
    if d < 0.5:
        return float(f)
    if v > 0:
        return float(f + 1)
    return float(f)

def parse_f64_str(s):
    if s == "":
        raise Panic("cannot parse float from empty string")
    i, n = 0, len(s)
    if s[i] in "+-":
        i += 1
    dig = 0
    while i < n and "0" <= s[i] <= "9":
        i += 1
        dig += 1
    if i < n and s[i] == ".":
        i += 1
        while i < n and "0" <= s[i] <= "9":
            i += 1
            dig += 1
    if dig == 0:
        raise Panic("invalid float literal")
    if i < n and (s[i] == "e" or s[i] == "E"):
        i += 1
        if i < n and s[i] in "+-":
            i += 1
        edig = 0
        while i < n and "0" <= s[i] <= "9":
            i += 1
            edig += 1
        if edig == 0:
            raise Panic("invalid float literal")
    if i != n:
        raise Panic("invalid float literal")
    return float(s)

def wrap64(v):
    v &= (1 << 64) - 1
    if v >= 1 << 63:
        v -= 1 << 64
    return v

class FI(int):

    def __new__(cls, v, w):
        self = super().__new__(cls, v)
        self.w = w
        return self

FI_BITS = {"i8": 8, "i16": 16, "i32": 32, "i64": 64,
           "u8": 8, "u16": 16, "u32": 32, "u64": 64}

def fi_of(v):
    return getattr(v, "w", None)

class F32(float):
    __slots__ = ()

class Own:
    __slots__ = ("slots", "freed")

    def __init__(self, slots):
        self.slots = slots
        self.freed = False

class SL:
    __slots__ = ("w", "lo", "hi")

    def __init__(self, w, lo, hi):
        self.w = w
        self.lo = lo
        self.hi = hi

def _halfeven(fr):
    q, r = divmod(fr.numerator, fr.denominator)
    twice = 2 * r
    if twice > fr.denominator or (twice == fr.denominator and q % 2 == 1):
        q += 1
    return q

def f32_round(fr):
    if fr == 0:
        return 0.0
    sign = -1.0 if fr < 0 else 1.0
    a = -fr if fr < 0 else fr
    e = a.numerator.bit_length() - a.denominator.bit_length()
    if 2 ** e > a:
        e -= 1
    if e > 127:
        return sign * float("inf")
    if e >= -126:
        m = _halfeven(a * Fraction(2) ** (23 - e))
        if m == 1 << 24:
            e += 1
            if e > 127:
                return sign * float("inf")
            m = 1 << 23
        return sign * float(Fraction(m) * Fraction(2) ** (e - 23))
    m = _halfeven(a * (Fraction(1) * Fraction(2) ** 149))
    return sign * float(Fraction(m) / Fraction(2) ** 149)

def f32_from_str(text):
    return F32(f32_round(Fraction(text)))

def f32_bin(op, l, r):
    if l != l or r != r:
        return F32(float("nan"))
    if math.isinf(l) or math.isinf(r):
        if op == "+":
            return F32(l + r)
        if op == "-":
            return F32(l - r)
        if op == "*":
            return F32(l * r)
        if op == "/":
            if math.isinf(l) and math.isinf(r):
                return F32(float("nan"))
            neg = (l < 0) != (r < 0)
            if math.isinf(r):
                return F32(-0.0 if neg else 0.0)
            return F32(-float("inf") if neg else float("inf"))
    a = Fraction(l)
    b = Fraction(r)
    if op == "+":
        res = a + b
    elif op == "-":
        res = a - b
    elif op == "*":
        res = a * b
    else:
        if b == 0:
            if a == 0:
                return F32(float("nan"))
            neg = (a < 0) != (b < 0)
            return F32(-float("inf") if neg else float("inf"))
        res = a / b
    return F32(f32_round(res))

def f32_rem(l, r):
    if l != l or r != r or math.isinf(l):
        return F32(float("nan"))
    if r == 0:
        return F32(float("nan"))
    if math.isinf(r):
        return F32(l)
    return F32(math.fmod(l, r))

def slice_view(base, lo, hi):
    if isinstance(base, SL):
        n = base.hi - base.lo
        off = base.lo
    elif isinstance(base, WA):
        n = len(base)
        off = 0
    else:
        raise Panic("cannot slice into a value of type `%s`: a slice views an array or another slice" % type_name(base))
    if not is_int(lo) or not is_int(hi):
        raise Panic("slice bounds must be `int`")
    if lo > hi:
        raise Panic("slice start %d is greater than end %d" % (lo, hi))
    if lo < 0 or hi > n:
        raise Panic("slice bounds: the len is %d but the range is %d..%d"
                    % (n, lo, hi))
    return SL(base.w if isinstance(base, SL) else base, off + lo, off + hi)

def _ty_comma(s):
    depth = 0
    for i, c in enumerate(s):
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == "," and depth == 0:
            return i
    return -1

def _arr_split(ty):
    if not (ty.startswith("[") and ty.endswith("]")):
        return None
    depth = 0
    semi = -1
    for i, c in enumerate(ty):
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == ";" and depth == 1:
            semi = i
    if semi <= 0:
        return None
    return ty[1:semi], ty[semi + 1:-1]

def _decl_len(s, fallback):
    s = s.strip()
    try:
        return int(s)
    except ValueError:
        return fallback

def sd_field_ty(sd, name):
    for f in sd.fields:
        if f[0] == name:
            return f[1]
    return ""

def coerce(ty, v):
    if ty == "" or ty is None or v is None:
        return v
    if ty in FI_BITS:
        if is_int(v):
            return fi_wrap(v, ty)
        return v
    if ty == "f32":
        if isinstance(v, F32) or isinstance(v, bool):
            return v
        if is_int(v) or isinstance(v, float):
            if v != v or math.isinf(v):
                return F32(v)
            return F32(f32_round(Fraction(v)))
        return v
    parts = _arr_split(ty)
    if parts is not None:
        if isinstance(v, WA):
            v.n = _decl_len(parts[1], len(v))
            v.w = parts[0]
        elif isinstance(v, WL):
            v.__class__ = WA
            v.n = _decl_len(parts[1], len(v))
            v.w = parts[0]
        elif isinstance(v, list):
            nv = WA(v)
            nv.n = _decl_len(parts[1], len(v))
            nv.w = parts[0]
            return nv
        if isinstance(v, WA):
            et = parts[0]
            ep = _arr_split(et)
            if ep is not None:
                for x in v:
                    coerce(et, x)
        return v
    if isinstance(v, WL) and ty.startswith("list[") and ty.endswith("]"):
        if v.w is None:
            v.w = ty[5:-1]
        return v
    if isinstance(v, MndDict) and ty.startswith("dict[") and ty.endswith("]"):
        inner = ty[5:-1]
        ci = _ty_comma(inner)
        if ci >= 0:
            if v.kw is None:
                v.kw = inner[:ci]
            if v.vw is None:
                v.vw = inner[ci + 1:]
        return v
    if isinstance(v, MStruct) and not getattr(v.sd, "is_enum", False):
        if ty == v.sd.name or ty.startswith(v.sd.name + "["):
            for fname, fty in ((f[0], f[1]) for f in v.sd.fields):
                if fname in v.vals:
                    v.vals[fname] = coerce(fty, v.vals[fname])
        return v
    return v

def fi_wrap(v, w):
    b = FI_BITS[w]
    m = v & ((1 << b) - 1)
    if w[0] == "i" and m >= 1 << (b - 1):
        m -= 1 << b
    return FI(m, w)

def num_suffix(s, k, n):
    if k >= n:
        return ""
    c = s[k]
    if c not in "iu":
        return ""
    for w in ("64", "32", "16"):
        wl = len(w)
        if k + 1 + wl <= n and s[k + 1:k + 1 + wl] == w:
            if k + 1 + wl >= n or not (s[k + 1 + wl].isalnum() or s[k + 1 + wl] == "_"):
                return s[k:k + 1 + wl]
    if k + 2 <= n and s[k + 1] == "8":
        if k + 2 >= n or not (s[k + 2].isalnum() or s[k + 2] == "_"):
            return s[k:k + 2]
    return ""

def truthy(v):
    if not isinstance(v, bool):
        raise Panic("expected `bool`, found `%s`" % type_name(v))
    return v

def ml_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and a == b
    if isinstance(a, Own) or isinstance(b, Own):
        if not (isinstance(a, Own) and isinstance(b, Own)):
            return False
        if a.freed or b.freed:
            raise Panic("use after free of an owned buffer")
        if len(a.slots) != len(b.slots):
            return False
        return all(ml_eq(x, y) for x, y in zip(a.slots, b.slots))
    if isinstance(a, SL) or isinstance(b, SL):
        if not (isinstance(a, SL) and isinstance(b, SL)):
            return False
        if a.hi - a.lo != b.hi - b.lo:
            return False
        return all(ml_eq(a.w[a.lo + i], b.w[b.lo + i])
                   for i in range(a.hi - a.lo))
    if isinstance(a, list) or isinstance(b, list):
        if not (isinstance(a, list) and isinstance(b, list)):
            return False
        return len(a) == len(b) and all(ml_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, MUnion) or isinstance(b, MUnion):
        if not (isinstance(a, MUnion) and isinstance(b, MUnion)):
            return False
        if a.sd.name != b.sd.name or a.active != b.active:
            return False
        return ml_eq(a.val, b.val)
    if isinstance(a, MStruct) or isinstance(b, MStruct):
        if not (isinstance(a, MStruct) and isinstance(b, MStruct)):
            return False
        if a.sd.name != b.sd.name:
            return False
        return all(ml_eq(a.vals[f[0]], b.vals[f[0]]) for f in a.sd.fields)
    if isinstance(a, MndDict) or isinstance(b, MndDict):
        if not (isinstance(a, MndDict) and isinstance(b, MndDict)):
            return False
        if len(a.d) != len(b.d):
            return False
        for k in a.d:
            if k not in b.d or not ml_eq(a.d[k], b.d[k]):
                return False
        return True
    if isinstance(a, MndPtr) or isinstance(b, MndPtr):
        if not (isinstance(a, MndPtr) and isinstance(b, MndPtr)):
            return False
        if a.off != b.off:
            return False
        return a.slots is b.slots or (len(a.slots) == 0 and len(b.slots) == 0)
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, float) and isinstance(b, float) and a == b
    return a == b

def panic_index(n, i):
    raise Panic("index out of bounds: the len is %d but the index is %d" % (n, i))


def stmt_line(node):
    """Source line of a statement node. Most statements end with
    [line, col]; an `expr` statement wraps an expression whose tail is
    [line, col] or [line, col, extra], so the line sits one slot deeper."""
    if not isinstance(node, list) or len(node) < 3:
        return 0
    if node[0] == "expr":
        e = node[1]
        if (isinstance(e, list) and len(e) >= 4
                and isinstance(e[-1], list)
                and isinstance(e[-2], int) and isinstance(e[-3], int)):
            return e[-3]
        if (isinstance(e, list) and len(e) >= 3
                and isinstance(e[-1], int) and isinstance(e[-2], int)):
            return e[-2]
        return 0
    if isinstance(node[-1], int) and isinstance(node[-2], int):
        return node[-2]
    return 0


def print_trace(calls):
    if not calls:
        return
    sys.stderr.write("stack (most recent first):\n")
    shown = calls[-256:]
    if len(calls) > 256:
        sys.stderr.write("  ... (%d earlier frames)\n" % (len(calls) - 256))
    for name, file, line in reversed(shown):
        sys.stderr.write("  at %s (%s:%d)\n" % (name, file, line))
    sys.stderr.flush()


def ptr_alive(p):
    if p.owner is not None and p.owner.freed:
        raise Panic("use after arena_free")
    if p.owner is not None and p.gen != p.owner.gen:
        raise Panic("use of a pointer from a reset arena")

def require_list(v):
    if not isinstance(v, list):
        raise Panic("expected a `list`, found `%s`" % type_name(v))

def require_index(v):
    if not is_int(v):
        raise Panic("index must be `int`, found `%s`" % type_name(v))
    return v

def format_value(v, nested=False):
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(v)
    if isinstance(v, str):
        if nested:
            s = (v.replace("\\", "\\\\").replace('"', '\\"')
                  .replace("\n", "\\n").replace("\t", "\\t"))
            return '"%s"' % s
        return v
    if isinstance(v, Own):
        if v.freed:
            raise Panic("use after free of an owned buffer")
        return "[" + ", ".join(format_value(x, True) for x in v.slots) + "]"
    if isinstance(v, SL):
        return "[" + ", ".join(
            format_value(v.w[i], True) for i in range(v.lo, v.hi)) + "]"
    if isinstance(v, list):
        return "[" + ", ".join(format_value(x, True) for x in v) + "]"
    if isinstance(v, PyBytes):
        return "bytes[" + ", ".join(str(x) for x in v.buf) + "]"
    if (isinstance(v, tuple) and len(v) == 4 and isinstance(v[0], list)
            and isinstance(v[2], list)):
        return "<fn>"
    if isinstance(v, MStruct) and getattr(v.sd, "is_enum", False):
        tag = v.vals["tag"]
        vn = v.sd.variants[tag]
        ar = v.sd.varieties[tag]
        if ar == 0:
            return "%s.%s" % (v.sd.name, vn)
        return "%s.%s(%s)" % (v.sd.name, vn, ", ".join(
            format_value(v.vals["p%d" % i], True) for i in range(ar)))
    if isinstance(v, MUnion):
        return "%s { %s: %s }" % (v.sd.name, v.sd.fields[v.active][0],
                                  format_value(v.val, True))
    if isinstance(v, MndAlloc):
        return "<allocator>"
    if isinstance(v, MStruct):
        parts = ["%s: %s" % (f[0], format_value(v.vals[f[0]], True))
                 for f in v.sd.fields]
        return "%s { %s }" % (v.sd.name, ", ".join(parts))
    if isinstance(v, MndDict):
        parts = ["%s: %s" % (format_value(k, True), format_value(x, True))
                 for k, x in v.d.items()]
        return "{" + ", ".join(parts) + "}"
    if isinstance(v, MndPtr):
        return "<ptr>"
    if isinstance(v, MndArena):
        return "<arena>"
    return str(v)

def _num_pair(args, name):
    if len(args) != 2:
        raise Panic("%s() takes exactly 2 arguments but %d were given" % (name, len(args)))
    return args[0], args[1]

def one_arg(args, name):
    if len(args) != 1:
        raise Panic("%s takes exactly 1 argument but %d were given" % (name, len(args)))
    return args[0]

def bi_print(args, ip):
    sys.stdout.write(format_value(one_arg(args, "print()")) + "\n")
    return None

def bi_eprint(args, ip):
    sys.stderr.write(format_value(one_arg(args, "eprint()")) + "\n")
    return None

def bi_len(args, ip):
    v = one_arg(args, "len()")
    if isinstance(v, Own):
        if v.freed:
            raise Panic("use after free of an owned buffer")
        return len(v.slots)
    if isinstance(v, SL):
        return v.hi - v.lo
    if isinstance(v, str) or isinstance(v, list):
        return len(v)
    if isinstance(v, MndDict):
        return len(v.d)
    raise Panic("expected `str`, a list or a dict in len(), found `%s`" % type_name(v))

def bi_str(args, ip):
    return format_value(one_arg(args, "str()"))

def bi_int(args, ip):
    v = one_arg(args, "int()")
    if is_int(v):
        return v + 0
    if isinstance(v, float):
        if v != v:
            raise Panic("cannot convert `nan` to `int`")
        if v >= 9223372036854775808.0 or v < -9223372036854775808.0:
            raise Panic("number too large to fit in target type")
        return math.trunc(v)
    if isinstance(v, str):
        s = v
        neg = False
        if s[:1] in ("+", "-"):
            neg = s[0] == "-"
            s = s[1:]
        if s == "":
            raise Panic("cannot parse integer from empty string")
        for c in s:
            if not ("0" <= c <= "9"):
                raise Panic("invalid digit found in string")
        n = int(s)
        if neg:
            n = -n
        if n < -(2 ** 63) or n > 2 ** 63 - 1:
            raise Panic("number too large to fit in target type")
        return n
    raise Panic("expected `str` or `int` in int(), found `%s`" % type_name(v))

def bi_chr(args, ip):
    v = one_arg(args, "chr()")
    if not is_int(v):
        raise Panic("expected `int` in chr(), found `%s`" % type_name(v))
    if v < 0 or v > 0x10FFFF or 0xD800 <= v <= 0xDFFF:
        raise Panic("invalid code point in chr(): %d" % v)
    return chr(v)

def bi_ord(args, ip):
    v = one_arg(args, "ord()")
    if not isinstance(v, str):
        raise Panic("expected `str` in ord(), found `%s`" % type_name(v))
    if len(v) != 1:
        raise Panic("expected a single-character string in ord()")
    return ord(v)

def bi_f64(args, ip):
    v = one_arg(args, "f64()")
    if isinstance(v, F32):
        return v + 0.0
    if is_f64(v):
        return v
    if is_int(v):
        return float(v)
    if isinstance(v, str):
        return parse_f64_str(v)
    raise Panic("expected `str`, `int` or `f64` in f64(), found `%s`" % type_name(v))

def bi_stack_alloc(args, ip):
    if len(args) != 2:
        raise Panic("stack_alloc() takes exactly 2 arguments but %d were given" % len(args))
    n, fill = args
    if not is_int(n):
        raise Panic("stack buffer length must be `int`")
    if n < 0:
        raise Panic("stack buffer length must not be negative")
    slots = [copy.deepcopy(fill) for _ in range(n)]
    return MndPtr(slots, n, 0, None)

def bi_own_new(args, ip):
    if len(args) != 2:
        raise Panic("own_new() takes exactly 2 arguments but %d were given" % len(args))
    n, fill = args
    if not is_int(n):
        raise Panic("owned buffer length must be `int`")
    if n < 0:
        raise Panic("owned buffer length must not be negative")
    return Own([copy.deepcopy(fill) for _ in range(n)])

def bi_free(args, ip):
    v = one_arg(args, "own_free()")
    if not isinstance(v, Own):
        raise Panic("expected an owned buffer in own_free(), found `%s`" % type_name(v))
    if v.freed:
        raise Panic("double free of an owned buffer")
    v.slots = None
    v.freed = True
    return None

def bi_f32(args, ip):
    v = one_arg(args, "f32()")
    if isinstance(v, F32):
        return v
    if is_int(v) or isinstance(v, float):
        if isinstance(v, float) and (v != v or math.isinf(v)):
            return F32(v)
        return F32(f32_round(Fraction(v)))
    raise Panic("expected `int`, `f64` or `f32` in f32(), found `%s`" % type_name(v))

def make_bi_width(w):
    def bi_width(args, ip):
        v = one_arg(args, w + "()")
        if is_int(v):
            return fi_wrap(v, w)
        if is_f64(v):
            return fi_wrap(bi_int([v], ip), w)
        raise Panic("expected a number in %s(), found `%s`" % (w, type_name(v)))
    return bi_width

def bi_abs(args, ip):
    v = one_arg(args, "abs()")
    if is_int(v):
        w = fi_of(v)
        if w is not None:
            return fi_wrap(abs(v), w)
        return wrap64(abs(v))
    if isinstance(v, F32):
        return F32(abs(v))
    if is_f64(v):
        return abs(v)
    raise Panic("expected `int`, `f64`, `f32` or a fixed-width integer in abs(), found `%s`" % type_name(v))

def bi_min(args, ip):
    a, b = _num_pair(args, "min()")
    if is_int(a) and is_int(b):
        w = fi_of(a)
        r = a if a <= b else b
        if w is not None:
            return fi_wrap(r, w)
        return wrap64(r)
    if isinstance(a, F32) and isinstance(b, F32):
        return F32(a if a <= b else b)
    if is_f64(a) and is_f64(b):
        return a if a <= b else b
    raise Panic("min() expects two numbers of the same type, found `%s` and `%s`"
                % (type_name(a), type_name(b)))

def bi_max(args, ip):
    a, b = _num_pair(args, "max()")
    if is_int(a) and is_int(b):
        w = fi_of(a)
        r = a if a >= b else b
        if w is not None:
            return fi_wrap(r, w)
        return wrap64(r)
    if isinstance(a, F32) and isinstance(b, F32):
        return F32(a if a >= b else b)
    if is_f64(a) and is_f64(b):
        return a if a >= b else b
    raise Panic("max() expects two numbers of the same type, found `%s` and `%s`"
                % (type_name(a), type_name(b)))

def bi_sqrt(args, ip):
    v = one_arg(args, "sqrt()")
    if not is_f64(v):
        raise Panic("expected `f64` in sqrt(), found `%s`" % type_name(v))
    if v < 0.0:
        return float("nan")
    return math.sqrt(v)

def bi_floor(args, ip):
    v = one_arg(args, "floor()")
    if not is_f64(v):
        raise Panic("expected `f64` in floor(), found `%s`" % type_name(v))
    if v != v or math.isinf(v) or v == 0.0:
        return v
    return float(math.floor(v))

def bi_ceil(args, ip):
    v = one_arg(args, "ceil()")
    if not is_f64(v):
        raise Panic("expected `f64` in ceil(), found `%s`" % type_name(v))
    if v != v or math.isinf(v) or v == 0.0:
        return v
    return float(math.ceil(v))

def bi_round(args, ip):
    v = one_arg(args, "round()")
    if not is_f64(v):
        raise Panic("expected `f64` in round(), found `%s`" % type_name(v))
    return c_round(v)

def fpow(a, b):
    try:
        return math.pow(a, b)
    except OverflowError:
        neg = (math.copysign(1.0, a) < 0 and b == math.floor(b)
               and int(b) % 2 == 1)
        return math.copysign(math.inf, -1.0 if neg else 1.0)
    except ValueError:
        if a == 0.0 and b < 0.0:
            if (math.copysign(1.0, a) < 0 and b == math.floor(b)
                    and int(b) % 2 == 1):
                return float("-inf")
            return float("inf")
        return float("nan")
    except ZeroDivisionError:
        return float("inf")

def bi_pow(args, ip):
    if len(args) != 2:
        raise Panic("pow() takes exactly 2 arguments but %d were given" % len(args))
    a, b = args
    if not (is_f64(a) and is_f64(b)):
        raise Panic("pow() expects two `f64` arguments, found `%s` and `%s`"
                    % (type_name(a), type_name(b)))
    return fpow(a, b)

def bi_push(args, ip):
    if len(args) != 2:
        raise Panic("push() takes exactly 2 arguments but %d were given" % len(args))
    require_list(args[0])
    if isinstance(args[0], WA):
        raise Panic("expected a `list`, found `%s`" % type_name(args[0]))
    args[0].append(coerce(getattr(args[0], "w", None), args[1]))
    return args[0]

def bi_pop(args, ip):
    l = one_arg(args, "pop()")
    require_list(l)
    if isinstance(l, WA):
        raise Panic("expected a `list`, found `%s`" % type_name(l))
    if len(l) == 0:
        raise Panic("pop from an empty list")
    return l.pop()

def bi_split(args, ip):
    if len(args) != 2:
        raise Panic("split() takes exactly 2 arguments but %d were given" % len(args))
    s, sep = args
    if not isinstance(s, str) or not isinstance(sep, str):
        raise Panic("split() expects two `str` arguments")
    if sep == "":
        raise Panic("split() separator must not be empty")
    return s.split(sep)

def bi_map(args, ip):
    if len(args) != 2:
        raise Panic("map() takes exactly 2 arguments but %d were given" % len(args))
    lst, f = args
    if not isinstance(lst, list) or isinstance(lst, WA):
        raise Panic("map() expects a `list` as its first argument, found `%s`"
                    % type_name(lst))
    if not (isinstance(f, tuple) and len(f) == 4):
        raise Panic("map() expects a function as its second argument, found `%s`"
                    % type_name(f))
    out = wl(())
    for item in lst:
        out.append(ip.call_fn(f, None, [item], "map"))
    return out

def bi_filter(args, ip):
    if len(args) != 2:
        raise Panic("filter() takes exactly 2 arguments but %d were given" % len(args))
    lst, f = args
    if not isinstance(lst, list) or isinstance(lst, WA):
        raise Panic("filter() expects a `list` as its first argument, found `%s`"
                    % type_name(lst))
    if not (isinstance(f, tuple) and len(f) == 4):
        raise Panic("filter() expects a function as its second argument, found `%s`"
                    % type_name(f))
    out = wl((), w=getattr(lst, "w", None))
    for item in lst:
        r = ip.call_fn(f, None, [item], "filter")
        if not isinstance(r, bool):
            raise Panic("filter() predicate must return `bool`, found `%s`"
                        % type_name(r))
        if r:
            out.append(item)
    return out

def bi_sort(args, ip):
    v = one_arg(args, "sort()")
    if not isinstance(v, list) or isinstance(v, WA):
        raise Panic("sort() expects a `list`, found `%s`" % type_name(v))
    for x in v:
        if isinstance(x, list) or isinstance(x, MndDict):
            raise Panic("sort() cannot order `%s` values" % type_name(x))
    return wl(sorted(v, key=lambda x: (x is False, x is True, x)),
              getattr(v, "w", None))

def bi_substr(args, ip):
    if len(args) != 3:
        raise Panic("substr() takes exactly 3 arguments but %d were given" % len(args))
    s, start, ln = args
    if not isinstance(s, str):
        raise Panic("substr() expects a `str`, found `%s`" % type_name(s))
    if not is_int(start) or not is_int(ln):
        raise Panic("substr() expects `int` offsets")
    if start < 0:
        start = 0
    if ln < 0:
        ln = 0
    if start > len(s):
        return ""
    return s[start:start + ln]

def bi_read_file(args, ip):
    p = one_arg(args, "read_file()")
    if not isinstance(p, str):
        raise Panic("read_file() expects a `str` path")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        raise Fatal("error: cannot read file '%s'" % p, 1)

def bi_file_exists(args, ip):
    p = one_arg(args, "file_exists()")
    if not isinstance(p, str):
        raise Panic("file_exists() expects a `str` path")
    return os.path.isfile(p)

def bi_dir_exists(args, ip):
    p = one_arg(args, "dir_exists()")
    if not isinstance(p, str):
        raise Panic("dir_exists() expects a `str` path")
    return os.path.isdir(p)

def bi_write_file(args, ip):
    if len(args) != 2:
        raise Panic("write_file() takes exactly 2 arguments but %d were given" % len(args))
    p, data = args
    if not isinstance(p, str) or not isinstance(data, str):
        raise Panic("write_file() expects two `str` arguments")
    try:
        with open(p, "w", encoding="utf-8") as f:
            f.write(data)
    except OSError:
        raise Fatal("error: cannot write file '%s'" % p, 1)
    return None

def bi_range(args, ip):
    if len(args) < 1 or len(args) > 3:
        raise Panic("range() takes 1 to 3 arguments but %d were given" % len(args))
    for a in args:
        if not is_int(a):
            raise Panic("range() expects `int` arguments, found `%s`" % type_name(a))
    if len(args) == 3 and args[2] == 0:
        raise Panic("range() arg 3 must not be zero")
    if len(args) == 1:
        return range(args[0])
    if len(args) == 2:
        return range(args[0], args[1])
    return range(args[0], args[1], args[2])

def bi_fatal(args, ip):
    msg = one_arg(args, "fatal()")
    if not isinstance(msg, str):
        raise Panic("fatal() expects a `str` message")
    raise Fatal(msg, 1)

def bi_exit(args, ip):
    code = one_arg(args, "exit()")
    if not is_int(code):
        raise Panic("exit() expects an `int` code")
    raise Fatal(None, code)

def bi_alloc(args, ip):
    if len(args) != 2:
        raise Panic("alloc() takes exactly 2 arguments but %d were given" % len(args))
    n, fill = args
    if not is_int(n):
        raise Panic("alloc() expects an `int` length, found `%s`" % type_name(n))
    if n < 0:
        raise Panic("ptr length must not be negative")
    return MndPtr([fill] * n, n, 0, None)

def bi_arena_new(args, ip):
    if args:
        raise Panic("arena_new() takes exactly 0 arguments but %d were given" % len(args))
    return MndArena()

def bi_arena_alloc(args, ip):
    if len(args) != 3:
        raise Panic("arena_alloc() takes exactly 3 arguments but %d were given" % len(args))
    a, n, fill = args
    if not isinstance(a, MndArena):
        raise Panic("arena_alloc() expects an `Arena`, found `%s`" % type_name(a))
    if not is_int(n):
        raise Panic("arena_alloc() expects an `int` length, found `%s`" % type_name(n))
    if a.freed:
        raise Panic("use of a freed arena")
    if n < 0:
        raise Panic("ptr length must not be negative")
    a.total += n * 16
    p = MndPtr([fill] * n, n, 0, a)
    p.gen = a.gen
    return p

def bi_arena_free(args, ip):
    a = one_arg(args, "arena_free()")
    if not isinstance(a, MndArena):
        raise Panic("arena_free() expects an `Arena`, found `%s`" % type_name(a))
    if a.freed:
        raise Panic("double free of an arena")
    a.freed = True
    return a.total

def bi_alloc_new(args, ip):
    if len(args) != 1:
        raise Panic("alloc_new() takes exactly 1 argument but %d were given" % len(args))
    a = args[0]
    if not isinstance(a, MndArena):
        raise Panic("alloc_new() expects an `Arena`, found `%s`" % type_name(a))
    if a.freed:
        raise Panic("use of a freed arena")
    return MndAlloc(a)

def _alloc_arg(v, who):
    if not isinstance(v, MndAlloc):
        raise Panic("%s expects an `Allocator`, found `%s`" % (who, type_name(v)))
    return v.ar

def bi_alloc_alloc(args, ip):
    if len(args) != 3:
        raise Panic("alloc_alloc() takes exactly 3 arguments but %d were given" % len(args))
    ar = _alloc_arg(args[0], "alloc_alloc()")
    n, fill = args[1], args[2]
    if not is_int(n):
        raise Panic("alloc_alloc() expects an `int` length, found `%s`" % type_name(n))
    if ar.freed:
        raise Panic("use of a freed arena")
    if n < 0:
        raise Panic("ptr length must not be negative")
    ar.total += n * 16
    p = MndPtr([fill] * n, n, 0, ar)
    p.gen = ar.gen
    return p

def bi_alloc_reset(args, ip):
    al = one_arg(args, "alloc_reset()")
    ar = _alloc_arg(al, "alloc_reset()")
    if ar.freed:
        raise Panic("use of a freed arena")
    released = ar.total - ar.since
    ar.since = ar.total
    ar.gen += 1
    return released

def bi_alloc_free(args, ip):
    al = one_arg(args, "alloc_free()")
    ar = _alloc_arg(al, "alloc_free()")
    if ar.freed:
        raise Panic("double free of an arena")
    ar.freed = True
    return ar.total

def bi_alloc_total(args, ip):
    al = one_arg(args, "alloc_total()")
    ar = _alloc_arg(al, "alloc_total()")
    return ar.total

def bi_union_active(args, ip):
    v = one_arg(args, "union_active()")
    if not isinstance(v, MUnion):
        raise Panic("union_active() expects a union, found `%s`" % type_name(v))
    return v.sd.fields[v.active][0]

def bi_ptr_len(args, ip):
    v = one_arg(args, "ptr_len()")
    if isinstance(v, MndPtr):
        ptr_alive(v)
        return v.ln
    if v is None:
        raise Panic("null pointer access")
    raise Panic("expected a `ptr` in `ptr_len`, found `%s`" % type_name(v))

def bi_is_null(args, ip):
    v = one_arg(args, "is_null()")
    if v is None:
        return True
    if isinstance(v, MndPtr):
        return False
    raise Panic("expected a `ptr` in `is_null`, found `%s`" % type_name(v))

def m_arity(args, n, name):
    if len(args) != n:
        raise Panic("%s() takes exactly %d argument%s but %d were given"
                    % (name, n, "" if n == 1 else "s", len(args)))

def require_key(v, name):
    if not is_int(v) and not isinstance(v, str):
        raise Panic("dict key must be `str` or `int`, found `%s`" % type_name(v))
    return v

def sm_upper(s, args):
    m_arity(args, 0, "upper")
    return s.upper()

def sm_lower(s, args):
    m_arity(args, 0, "lower")
    return s.lower()

def sm_trim(s, args):
    m_arity(args, 0, "trim")
    return s.strip()

def sm_split(s, args):
    return bi_split([s] + list(args), None)

def sm_contains(s, args):
    m_arity(args, 1, "contains")
    if not isinstance(args[0], str):
        raise Panic("contains() expects a `str` argument")
    return args[0] in s

def sm_starts_with(s, args):
    m_arity(args, 1, "starts_with")
    if not isinstance(args[0], str):
        raise Panic("starts_with() expects a `str` argument")
    return s.startswith(args[0])

def sm_ends_with(s, args):
    m_arity(args, 1, "ends_with")
    if not isinstance(args[0], str):
        raise Panic("ends_with() expects a `str` argument")
    return s.endswith(args[0])

def sm_replace(s, args):
    m_arity(args, 2, "replace")
    old, new = args
    if not isinstance(old, str) or not isinstance(new, str):
        raise Panic("replace() expects two `str` arguments")
    if old == "":
        raise Panic("replace() old must not be empty")
    return s.replace(old, new)

def sm_find(s, args):
    m_arity(args, 1, "find")
    if not isinstance(args[0], str):
        raise Panic("find() expects a `str` argument")
    return s.find(args[0])

def sm_find_from(s, args):
    m_arity(args, 2, "find_from")
    if not isinstance(args[0], str) or not isinstance(args[1], int):
        raise Panic("find_from() expects a `str` and an `int` argument")
    start = args[1]
    if start < 0:
        start = 0
    if start > len(s):
        return -1
    return s.find(args[0], start)

def sm_substr(s, args):
    return bi_substr([s] + list(args), None)

def sm_repeat(s, args):
    m_arity(args, 1, "repeat")
    if not is_int(args[0]):
        raise Panic("repeat() expects an `int` argument, found `%s`"
                    % type_name(args[0]))
    return s * args[0] if args[0] > 0 else ""

def sm_chars(s, args):
    m_arity(args, 0, "chars")
    return list(s)

STR_METHODS = {
    "upper": sm_upper, "lower": sm_lower, "trim": sm_trim, "split": sm_split,
    "contains": sm_contains, "starts_with": sm_starts_with,
    "ends_with": sm_ends_with, "replace": sm_replace, "find": sm_find, "find_from": sm_find_from,
    "substr": sm_substr, "repeat": sm_repeat, "chars": sm_chars,
}

def dm_keys(d, args):
    m_arity(args, 0, "keys")
    return list(d.d.keys())

def dm_values(d, args):
    m_arity(args, 0, "values")
    return list(d.d.values())

def dm_has(d, args):
    m_arity(args, 1, "has")
    return require_key(args[0], "has") in d.d

def dm_remove(d, args):
    m_arity(args, 1, "remove")
    return d.d.pop(require_key(args[0], "remove"), _MISSING) is not _MISSING

_MISSING = object()

DICT_METHODS = {
    "keys": dm_keys, "values": dm_values, "has": dm_has, "remove": dm_remove,
}

def call_str_method(s, name, args):
    fn = STR_METHODS.get(name)
    if fn is None:
        raise Panic("no method `%s` on type `str`" % name)
    return fn(s, args)

def call_dict_method(d, name, args):
    fn = DICT_METHODS.get(name)
    if fn is None:
        raise Panic("no method `%s` on type `dict`" % name)
    return fn(d, args)

def _need_stmts(stmts, bound, out):
    for s in stmts:
        _need_stmt(s, bound, out)

def _need_stmt(s, bound, out):
    t = s[0]
    if t == "let" or t == "const":
        _need_expr(s[3], bound, out)
        bound.add(s[1])
    elif t == "assign":
        if s[1][0] != "var":
            _need_expr(s[1], bound, out)
        _need_expr(s[2], bound, out)
    elif t == "expr":
        _need_expr(s[1], bound, out)
    elif t == "return":
        if s[1] is not None:
            _need_expr(s[1], bound, out)
    elif t == "if":
        for cond, body in s[1]:
            _need_expr(cond, bound, out)
            _need_stmts(body, set(bound), out)
        if s[2] is not None:
            _need_stmts(s[2], set(bound), out)
    elif t == "while":
        _need_expr(s[1], bound, out)
        _need_stmts(s[2], set(bound), out)
    elif t == "for":
        _need_expr(s[2], bound, out)
        _need_stmts(s[3], bound | {s[1]}, out)
    elif t == "unsafe":
        _need_stmts(s[1], bound, out)

def _need_expr(e, bound, out):
    if e is None or not isinstance(e, list):
        return
    t = e[0]
    if t == "var":
        if e[1] not in bound:
            out.add(e[1])
    elif t == "bin":
        _need_expr(e[2], bound, out)
        _need_expr(e[3], bound, out)
    elif t == "un":
        _need_expr(e[2], bound, out)
    elif t == "call":
        _need_expr(e[1], bound, out)
        for a in e[2]:
            _need_expr(a, bound, out)
    elif t == "index":
        _need_expr(e[1], bound, out)
        _need_expr(e[2], bound, out)
    elif t == "field":
        _need_expr(e[1], bound, out)
    elif t == "list":
        for x in e[1]:
            _need_expr(x, bound, out)
    elif t == "dict":
        for kv in e[1]:
            _need_expr(kv[0], bound, out)
            _need_expr(kv[1], bound, out)
    elif t == "slit":
        for f in e[2]:
            _need_expr(f[1], bound, out)
    elif t == "fnexpr":
        extra = set(p[0] for p in e[1])
        extra |= set(e[6]) if len(e) > 6 else set()
        _need_stmts(e[3], bound | extra, out)

BUILTINS = {
    "print": bi_print, "eprint": bi_eprint, "len": bi_len, "str": bi_str,
    "int": bi_int, "f64": bi_f64, "chr": bi_chr, "ord": bi_ord,
    "push": bi_push, "pop": bi_pop,
    "split": bi_split, "substr": bi_substr, "read_file": bi_read_file,
    "file_exists": bi_file_exists, "dir_exists": bi_dir_exists,
    "write_file": bi_write_file, "args": lambda a, ip: list(ip.argv),
    "fatal": bi_fatal, "exit": bi_exit, "range": bi_range,
    "alloc": bi_alloc, "arena_new": bi_arena_new, "arena_alloc": bi_arena_alloc,
    "arena_free": bi_arena_free, "ptr_len": bi_ptr_len, "is_null": bi_is_null,
    "alloc_new": bi_alloc_new, "alloc_alloc": bi_alloc_alloc,
    "alloc_reset": bi_alloc_reset, "alloc_free": bi_alloc_free,
    "alloc_total": bi_alloc_total, "union_active": bi_union_active,
    "abs": bi_abs, "min": bi_min, "max": bi_max, "sqrt": bi_sqrt, "floor": bi_floor, "ceil": bi_ceil,
    "round": bi_round, "pow": bi_pow,
    "map": bi_map, "filter": bi_filter, "sort": bi_sort,
    "spawn": bi_spawn, "join": bi_join,
    "mutex_new": bi_mutex_new, "mutex_lock": bi_mutex_lock,
    "mutex_unlock": bi_mutex_unlock,
    "atomic_new": bi_atomic_new, "atomic_add": bi_atomic_add,
    "atomic_get": bi_atomic_get, "atomic_set": bi_atomic_set,
    "now_millis": bi_now_millis, "mono_millis": bi_mono_millis,
    "tcp_listen": bi_tcp_listen, "tcp_accept": bi_tcp_accept,
    "tcp_connect": bi_tcp_connect, "sock_port": bi_sock_port,
    "unix_listen": bi_unix_listen, "unix_connect": bi_unix_connect,
    "sock_send": bi_sock_send, "sock_recv": bi_sock_recv,
    "fd_read": bi_fd_read, "fd_write": bi_fd_write,
    "fd_close": bi_fd_close,
    "sig_watch": bi_sig_watch, "sig_last": bi_sig_last,
    "sig_default": bi_sig_default, "raise_sig": bi_raise_sig,
    "pid_kill": bi_pid_kill,
    "shm_create": bi_shm_create, "shm_map": bi_shm_map,
    "shm_unmap": bi_shm_unmap, "shm_unlink": bi_shm_unlink,
    "shm_get_i64": bi_shm_get_i64, "shm_set_i64": bi_shm_set_i64,
    "poll_read": bi_poll_read, "poll_write": bi_poll_write,
    "poll_many": bi_poll_many, "pipe_pair": bi_pipe_pair,
    "env_get": bi_env_get, "env_set": bi_env_set,
    "exec": bi_exec, "exec_capture": bi_exec_capture,
    "list_dir": bi_list_dir, "file_size": bi_file_size,
    "rename_file": bi_rename_file, "remove_file": bi_remove_file,
    "bytes_new": bi_bytes_new, "bytes_len": bi_bytes_len,
    "bytes_get": bi_bytes_get, "bytes_set": bi_bytes_set,
    "str_to_bytes": bi_str_to_bytes, "bytes_to_str": bi_bytes_to_str,
    "read_chunk": bi_read_chunk, "write_stdout": bi_write_stdout,
}

BUILTINS["f32"] = bi_f32
BUILTINS["own_new"] = bi_own_new
BUILTINS["own_free"] = bi_free
BUILTINS["stack_alloc"] = bi_stack_alloc

for _w in ("i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64"):
    BUILTINS[_w] = make_bi_width(_w)

class Interp:
    def __init__(self, argv):
        self.unsafe_depth = 0
        self.genv = Env(None)
        self.argv = argv
        self.structs = {}
        self.enums = {}
        self.modules = {}
        rsd = EStructDef("Result", [("tag", "int"), ("p0", "")], {})
        rsd.is_enum = True
        rsd.variants = ["Ok", "Err"]
        rsd.varieties = [1, 1]
        self.result_edef = EDef("Result",
                                [("Ok", ["_"]), ("Err", ["_"])], rsd)
        self.loading = []
        self.entry_dir = os.getcwd()
        self.cur_dir = []
        self.calls = []

    def search_bases(self, importer_dir):
        bases = []
        for b in (importer_dir, self.entry_dir):
            if b and b not in bases:
                bases.append(b)
        vd = os.path.join(self.entry_dir, "vendor")
        if os.path.isdir(vd) and vd not in bases:
            bases.append(vd)
        ven = os.getenv("MANDELA_VENDOR", "")
        if ven and os.path.isdir(ven) and ven not in bases:
            bases.append(ven)
        sl = os.getenv("MANDELA_STDLIB", "")
        if sl and os.path.isdir(sl) and sl not in bases:
            bases.append(sl)
        return bases

    def load_path(self, dotted, importer_dir, line, col):
        rel = dotted.replace(".", "/")
        parts = dotted.split(".")
        for base in self.search_bases(importer_dir):
            leaf_file = os.path.join(base, rel + ".mnd")
            leaf_pkg = os.path.join(base, rel, "__init__.mnd")
            if os.path.isfile(leaf_file):
                leaf = self.load_unit(dotted, leaf_file, line, col)
            elif os.path.isfile(leaf_pkg):
                leaf = self.load_unit(dotted, leaf_pkg, line, col)
            else:
                continue
            chain = [leaf]
            for i in range(len(parts) - 1, 0, -1):
                prefix = ".".join(parts[:i])
                pdir = os.path.join(base, "/".join(parts[:i]))
                pinit = os.path.join(pdir, "__init__.mnd")
                if os.path.isfile(pinit):
                    pkg = self.load_unit(prefix, pinit, line, col)
                elif os.path.isdir(pdir):
                    key = os.path.realpath(pdir) + "/"
                    pkg = self.modules.get(key)
                    if pkg is None:
                        pkg = MModule(prefix, pdir)
                        self.modules[key] = pkg
                else:
                    raise CompileError("cannot find package `%s`" % prefix, line, col)
                chain.append(pkg)
            for k in range(len(chain) - 1):
                chain[k + 1].members[parts[len(parts) - k - 1]] = chain[k]
            return chain[-1], leaf
        tried = ", ".join("`%s`" % os.path.join(b, rel + ".mnd")
                          for b in self.search_bases(importer_dir))
        raise CompileError("cannot find module `%s` (tried %s)" % (dotted, tried),
                           line, col)

    def load_unit(self, dotted, path, line, col, menv=None):
        global CUR_FILE
        key = os.path.realpath(path)
        if key in self.loading:
            names = [os.path.basename(p) for p in self.loading[self.loading.index(key):]]
            names.append(os.path.basename(path))
            raise CompileError("circular import: %s" % " -> ".join(names), line, col)
        if key in self.modules:
            return self.modules[key]
        prev_file = CUR_FILE
        CUR_FILE = path
        try:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
        except (OSError, UnicodeDecodeError):
            raise CompileError("cannot read module file `%s`" % path, line, col)
        mod = MModule(dotted, os.path.abspath(path))
        self.modules[key] = mod
        if menv is None:
            menv = Env(None)
        menv.file = os.path.abspath(path)
        mod.env = menv
        self.loading.append(key)
        self.cur_dir.append(os.path.dirname(os.path.abspath(path)))
        try:
            ast = Parser(tokenize(src)).parse()
            expand_macros(ast[1])
            expand_derives(ast[1])
            for item in ast[1]:
                if item[0] == "struct":
                    self.decl_struct(item, menv)
                if item[0] == "union":
                    self.decl_union(item, menv)
            for item in ast[1]:
                if item[0] == "enum":
                    self.decl_enum(item, menv, mod)
                if item[0] == "def":
                    fnval = (item[2], item[3], item[4], menv)
                    menv.vars[item[1]] = fnval
                    mod.members[item[1]] = fnval
                if item[0] == "extern":
                    fnval = ("extern", item[1], [p[1] for p in item[2]], item[3])
                    menv.vars[item[1]] = fnval
                    mod.members[item[1]] = fnval
            for item in ast[1]:
                if item[0] in ("import", "from"):
                    self.exec_stmt(item, menv)
            for item in ast[1]:
                if item[0] not in ("def", "extern", "struct", "union", "enum",
                                   "import", "from", "macrodef"):
                    self.exec_stmt(item, menv)
            letnames = set(item[1] for item in ast[1]
                           if item[0] in ("let", "const"))
            for k, v in menv.vars.items():
                if k not in mod.members:
                    mod.members[k] = ModRef(menv, k) if k in letnames else v
        finally:
            self.loading.pop()
            self.cur_dir.pop()
            CUR_FILE = prev_file
        return mod

    def decl_struct(self, item, menv):
        methods = {}
        for m in item[3]:
            methods[m[1]] = (m[2], m[3], m[4], menv)
        packed = item[7] if len(item) > 7 else 0
        align = item[8] if len(item) > 8 else 0
        self.structs[item[1]] = XStructDef(item[1], item[2], methods,
                                           tps=item[6], packed=packed,
                                           align=align)

    def decl_union(self, item, menv):
        self.structs[item[1]] = UStructDef(item[1], item[2])

    def decl_enum(self, item, menv, mod=None):
        name = item[1]
        if name == "Result":
            raise CompileError("`Result` is a built-in enum and cannot be "
                               "redeclared", item[3], item[4])
        variants = [(v[1], [p[1] for p in v[2]]) for v in item[2]]
        maxar = max((len(pts) for _, pts in variants), default=0)
        fields = [("tag", "int")] + [("p%d" % i, "") for i in range(maxar)]
        sd = EStructDef(name, fields, {})
        sd.variants = [vn for vn, _ in variants]
        sd.varieties = [len(pts) for _, pts in variants]
        edef = EDef(name, variants, sd)
        self.enums[name] = edef
        menv.vars[name] = edef
        if mod is not None:
            mod.members[name] = edef

    def exec_block(self, stmts, env):
        for s in stmts:
            self.exec_stmt(s, env)

    def exec_stmt(self, node, env):
        if self.calls:
            self.calls[-1][2] = stmt_line(node)
        tag = node[0]
        if tag == "expr":
            self.eval(node[1], env)
        elif tag == "let" or tag == "const":
            env.vars[node[1]] = coerce(node[2], self.eval(node[3], env))
            env.wmap[node[1]] = node[2]
        elif tag == "assign":
            self.exec_assign(node, env)
        elif tag == "defer":
            scope = env
            while scope is not None and scope.defers is None:
                scope = scope.parent
            if scope is not None:
                scope.defers.append(node[1])
        elif tag == "return":
            v = self.eval(node[1], env) if node[1] is not None else None
            raise ReturnEx(v)
        elif tag == "if":
            for cond, body in node[1]:
                if truthy(self.eval(cond, env)):
                    self.exec_block(body, Env(env))
                    return
            if node[2] is not None:
                self.exec_block(node[2], Env(env))
        elif tag == "while":
            while truthy(self.eval(node[1], env)):
                try:
                    self.exec_block(node[2], Env(env))
                except BreakEx:
                    break
                except ContinueEx:
                    continue
        elif tag == "for":
            self.exec_for(node, env)
        elif tag == "forpair":
            self.exec_forpair(node, env)
        elif tag == "unsafe":
            self.unsafe_depth += 1
            try:
                self.exec_block(node[1], Env(env))
            finally:
                self.unsafe_depth -= 1
        elif tag == "import":
            top, leaf = self.load_path(node[1], self.cur_dir[-1], node[3], node[4])
            if node[2]:
                env.vars[node[2]] = leaf
            else:
                env.vars[node[1].split(".")[0]] = top
        elif tag == "from":
            mod = self.load_path(node[1], self.cur_dir[-1], node[3], node[4])[1]
            mdir = os.path.dirname(mod.path)
            for pair in node[2]:
                name, alias = pair[0], pair[1]
                if name in mod.members:
                    env.vars[alias or name] = mod.members[name]
                    continue
                sub_file = os.path.join(mdir, name + ".mnd")
                sub_pkg = os.path.join(mdir, name, "__init__.mnd")
                sub_dir = os.path.join(mdir, name)
                if (os.path.isfile(sub_file) or os.path.isfile(sub_pkg)
                        or os.path.isdir(sub_dir)):
                    sub = self.load_path(node[1] + "." + name,
                                         self.cur_dir[-1], node[3], node[4])[1]
                    mod.members[name] = sub
                    env.vars[alias or name] = sub
                    continue
                if name in self.enums:
                    env.vars[alias or name] = self.enums[name]
                    continue
                if name not in self.structs:
                    raise CompileError("cannot import name `%s` from module `%s`"
                                       % (name, node[1]), node[3], node[4])
                if alias and alias != name:
                    self.structs[alias] = self.structs[name]
        elif tag == "match":
            subject = self.eval(node[1], env)
            for c in node[2]:
                binds = {}
                if self.try_match(c[1], subject, binds, env):
                    fenv = Env(env)
                    fenv.vars.update(binds)
                    if c[3] is not None and not self.eval(c[3], fenv):
                        continue
                    self.exec_block(c[2], fenv)
                    return
            raise Panic("match: no arm matched the value")
        elif tag == "break":
            raise BreakEx()
        elif tag == "continue":
            raise ContinueEx()
        else:
            raise Panic("interpreter error: unknown statement '%s'" % tag)

    def try_match(self, pat, value, binds, env):
        kind = pat[1]
        if kind == "wild":
            return True
        if kind == "bind":
            binds[pat[2]] = value
            return True
        if kind == "lit":
            return ml_eq(value, self.eval(pat[2], env))
        ename, vname, subs = pat[2], pat[3], pat[4]
        if not isinstance(value, MStruct) or not getattr(value.sd, "is_enum",
                                                         False):
            return False
        if ename != "" and value.sd.name != ename:
            return False
        tag = value.vals["tag"]
        if value.sd.variants[tag] != vname:
            return False
        for i, sp in enumerate(subs):
            if i >= value.sd.varieties[tag]:
                break
            if not self.try_match(sp, value.vals["p%d" % i], binds, env):
                return False
        return True

    def exec_for(self, node, env):
        it = self.eval(node[2], env)
        if isinstance(it, range):
            seq = it
        elif isinstance(it, str):
            seq = list(it)
        elif isinstance(it, MndDict):
            seq = list(it.d.keys())
        elif isinstance(it, Own):
            if it.freed:
                raise Panic("use after free of an owned buffer")
            seq = list(it.slots)
        elif isinstance(it, SL):
            seq = [it.w[i] for i in range(it.lo, it.hi)]
        else:
            require_list(it)
            seq = it
        for x in seq:
            benv = Env(env)
            benv.vars[node[1]] = x
            try:
                self.exec_block(node[3], benv)
            except BreakEx:
                break
            except ContinueEx:
                continue

    def exec_forpair(self, node, env):
        it = self.eval(node[3], env)
        if not isinstance(it, MndDict):
            raise Panic("`%s` is not a dict; `for (k, v)` iterates dictionaries"
                        % type_name(it))
        for k, v in list(it.d.items()):
            benv = Env(env)
            benv.vars[node[1]] = k
            benv.vars[node[2]] = v
            try:
                self.exec_block(node[4], benv)
            except BreakEx:
                break
            except ContinueEx:
                continue

    def exec_assign(self, node, env):
        target = node[1]
        if target[0] == "var":
            name = target[1]
            scope = env
            while scope is not None:
                if name in scope.vars:
                    val = self.eval(node[2], env)
                    if name in scope.wmap:
                        val = coerce(scope.wmap[name], val)
                    cell = scope.vars[name]
                    if isinstance(cell, MutCell):
                        cell.scope.vars[cell.name] = val
                    else:
                        scope.vars[name] = val
                    return
                scope = scope.parent
            raise Panic("undefined variable '%s'" % name)
        if target[0] == "field":
            base = self.eval(target[1], env)
            val = self.eval(node[2], env)
            if isinstance(base, MUnion):
                idx = -1
                fty = None
                for k, f in enumerate(base.sd.fields):
                    if f[0] == target[2]:
                        idx = k
                        fty = f[1]
                if idx < 0:
                    raise Panic("no field `%s` on union `%s`"
                                % (target[2], base.sd.name))
                base.active = idx
                base.val = coerce(fty, val)
                return
            if not isinstance(base, MStruct):
                raise Panic("no field `%s` on type `%s`"
                            % (target[2], type_name(base)))
            if target[2] not in base.vals:
                raise Panic("no field `%s` on type `%s`"
                            % (target[2], base.sd.name))
            base.vals[target[2]] = coerce(sd_field_ty(base.sd, target[2]), val)
            return
        base = self.eval(target[1], env)
        raw = self.eval(target[2], env)
        val = self.eval(node[2], env)
        if isinstance(base, MndDict):
            if not is_int(raw) and not isinstance(raw, str):
                raise Panic("dict key must be `str` or `int`, found `%s`" % type_name(raw))
            base.d[coerce(base.kw, raw)] = coerce(base.vw, val)
            return
        idx = require_index(raw)
        if isinstance(base, MndPtr):
            if self.unsafe_depth > 0:
                ptr_alive(base)
                base.slots[base.off + idx] = val
                return
            ptr_alive(base)
            pos = base.off + idx
            if pos < 0 or pos >= base.ln:
                panic_index(base.ln, pos)
            base.slots[pos] = val
            return
        if base is None:
            raise Panic("null pointer access")
        if isinstance(base, str):
            raise Panic("strings are immutable: cannot assign to a string index")
        if isinstance(base, Own):
            if base.freed:
                raise Panic("use after free of an owned buffer")
            n = len(base.slots)
            if idx < 0 or idx >= n:
                panic_index(n, idx)
            base.slots[idx] = val
            return
        if isinstance(base, SL):
            n = base.hi - base.lo
            if idx < 0 or idx >= n:
                panic_index(n, idx)
            base.w[base.lo + idx] = val
            return
        require_list(base)
        if idx < 0 or idx >= len(base):
            panic_index(len(base), idx)
        base[idx] = coerce(getattr(base, "w", None), val)

    def eval(self, node, env):
        tag = node[0]
        if tag == "question":
            v = self.eval(node[1], env)
            if isinstance(v, MStruct) and getattr(v.sd, "is_enum", False) \
                    and v.sd.name == "Result":
                if v.vals["tag"] == 1:
                    raise ErrEx(v)
                return v.vals["p0"]
            raise Panic("operand of `?` is not a `Result` value")
        if tag == "fnexpr":
            root = env
            while root.parent is not None:
                root = root.parent
            env2 = Env(root)
            need = set()
            _need_stmts(node[3], set(p[0] for p in node[1]), need)
            for name in need:
                scope = env
                while scope is not None and scope is not root:
                    if name in scope.vars:
                        env2.vars[name] = scope.vars[name]
                        break
                    scope = scope.parent
            for name in (node[6] if len(node) > 6 else []):
                scope = env
                while scope is not None and scope is not root:
                    if name in scope.vars:
                        env2.vars[name] = MutCell(scope, name)
                        break
                    scope = scope.parent
                else:
                    raise Panic("cannot capture `%s`: it is not a local variable" % name)
            return (node[1], node[2], node[3], env2)
        if tag == "num":
            suf = node[4] if len(node) > 4 else ""
            if suf == "":
                return node[1] if node[1] < (1 << 63) else wrap64(node[1])
            return fi_wrap(node[1], suf)
        if tag == "fnum":
            if len(node) > 4 and node[4] == "f32":
                return F32(node[1])
            return node[1]
        if tag == "str" or tag == "bool":
            return node[1]
        if tag == "nil":
            return None
        if tag == "var":
            name = node[1]
            if len(node) > 4 and node[4] == "m":
                root = env
                while root.parent is not None:
                    root = root.parent
                if name in root.vars:
                    return modref_val(root.vars[name])
                raise Panic("undefined variable '%s'" % name)
            scope = env
            while scope is not None:
                if name in scope.vars:
                    v = scope.vars[name]
                    if isinstance(v, MutCell):
                        v = v.scope.vars[v.name]
                    return modref_val(v)
                scope = scope.parent
            raise Panic("undefined variable '%s'" % name)
        if tag == "list":
            return wl(self.eval(x, env) for x in node[1])
        if tag == "dict":
            d = MndDict()
            for p in node[1]:
                d.d[self.eval(p[0], env)] = self.eval(p[1], env)
            return d
        if tag == "sizeof" or tag == "alignof":
            if tag == "sizeof":
                v = self.lay_size(node[1], [])
            else:
                v = self.lay_align(node[1], [])
            if v < 0:
                raise Panic("type `%s` has no compile-time layout" % node[1])
            return v
        if tag == "offsetof":
            v = self.lay_field_offset(node[1], node[2], [])
            if v == -3:
                raise Panic("no field `%s` on type `%s`" % (node[2], node[1]))
            if v < 0:
                raise Panic("type `%s` has no compile-time layout" % node[1])
            return v
        if tag == "slit":
            return self.eval_slit(node, env)
        if tag == "field":
            return self.eval_field(node, env)
        if tag == "call":
            return self.eval_call(node, env)
        if tag == "index":
            base = self.eval(node[1], env)
            if node[2][0] == "rng":
                lo = self.eval(node[2][1], env)
                hi = self.eval(node[2][2], env)
                return slice_view(base, lo, hi)
            raw = self.eval(node[2], env)
            if isinstance(base, MndDict):
                if not is_int(raw) and not isinstance(raw, str):
                    raise Panic("dict key must be `str` or `int`, found `%s`"
                                % type_name(raw))
                if raw not in base.d:
                    raise Panic("no key `%s` in dict" % raw)
                return base.d[raw]
            idx = require_index(raw)
            if isinstance(base, MndPtr):
                if self.unsafe_depth > 0:
                    ptr_alive(base)
                    return base.slots[base.off + idx]
                ptr_alive(base)
                pos = base.off + idx
                if pos < 0 or pos >= base.ln:
                    panic_index(base.ln, pos)
                return base.slots[pos]
            if base is None:
                raise Panic("null pointer access")
            if isinstance(base, str):
                if idx < 0 or idx >= len(base):
                    panic_index(len(base), idx)
                return base[idx]
            if isinstance(base, Own):
                if base.freed:
                    raise Panic("use after free of an owned buffer")
                n = len(base.slots)
                if idx < 0 or idx >= n:
                    panic_index(n, idx)
                return base.slots[idx]
            if isinstance(base, SL):
                n = base.hi - base.lo
                if idx < 0 or idx >= n:
                    panic_index(n, idx)
                return base.w[base.lo + idx]
            require_list(base)
            if idx < 0 or idx >= len(base):
                panic_index(len(base), idx)
            return base[idx]
        if tag == "bin":
            return self.eval_bin(node, env)
        if tag == "un":
            v = self.eval(node[2], env)
            if node[1] == "-":
                if isinstance(v, F32):
                    return F32(-v)
                if is_f64(v):
                    return -v
                if not is_int(v):
                    raise Panic("cannot apply unary `-` to type `%s`" % type_name(v))
                w = fi_of(v)
                if w is not None:
                    return fi_wrap(0 - v, w)
                return wrap64(-v)
            return not truthy(v)
        raise Panic("interpreter error: unknown expression '%s'" % tag)

    def _lay_handle(self, t):
        if t in ("str", "nil", "bytes", "Arena", "Allocator", "Mutex", "Atomic"):
            return True
        for pre in ("ptr[", "own[", "thread["):
            if t.startswith(pre) and t.endswith("]"):
                return True
        if t.startswith("[") and t.endswith("]"):
            if self._lay_semi(t) < 0:
                return True
        if t.startswith("fn("):
            return True
        return False

    def _lay_semi(self, s):
        depth = 0
        semi = -1
        for i, c in enumerate(s):
            if c in "([":
                depth += 1
            elif c in ")]":
                depth -= 1
            elif c == ";" and depth == 1:
                semi = i
        return semi

    def _lay_num(self, n):
        v = 0
        for c in n:
            if not ("0" <= c <= "9"):
                break
            v = v * 10 + ord(c) - 48
        return v

    def _lay_align_up(self, v, a):
        if a <= 1:
            return v
        r = v % a
        return v if r == 0 else v + a - r

    def _lay_enc(self, sd):
        return (getattr(sd, "packed", 0), getattr(sd, "align", 0))

    def lay_size(self, t, seen):
        if t in ("i8", "u8", "bool"):
            return 1
        if t in ("i16", "u16"):
            return 2
        if t in ("i32", "u32", "f32"):
            return 4
        if t in ("int", "i64", "u64", "f64", "nil"):
            return 8
        if t in self.enums:
            return 8
        if self._lay_handle(t):
            return 8
        if t.startswith("[") and t.endswith("]"):
            ci = self._lay_semi(t)
            if ci >= 0:
                es = self.lay_size(t[1:ci], seen)
                if es < 0:
                    return es
                return es * self._lay_num(t[ci + 1:-1])
            return 16
        bi = t.find("[")
        base = t[:bi] if bi >= 0 else t
        sd = self.structs.get(base)
        if sd is None or getattr(sd, "tps", None):
            return -1
        if base in seen:
            return -2
        seen.append(base)
        packed, align = self._lay_enc(sd)
        isu = getattr(sd, "is_union", False)
        total = 0
        mal = 1
        bad = 0
        for f in sd.fields:
            fa = self.lay_align(f[1], seen)
            if fa < 0:
                bad = fa
                break
            fs = self.lay_size(f[1], seen)
            if fs < 0:
                bad = fs
                break
            if isu:
                if fs > total:
                    total = fs
            elif packed:
                total += fs
            else:
                total = self._lay_align_up(total, fa) + fs
            if fa > mal:
                mal = fa
        seen.pop()
        if bad:
            return bad
        if isu:
            return self._lay_align_up(total, mal)
        if packed:
            return total
        al = mal if mal > align else align
        return self._lay_align_up(total, al)

    def lay_align(self, t, seen):
        if t in ("i8", "u8", "bool"):
            return 1
        if t in ("i16", "u16"):
            return 2
        if t in ("i32", "u32", "f32"):
            return 4
        if t in ("int", "i64", "u64", "f64", "nil"):
            return 8
        if t in self.enums:
            return 8
        if self._lay_handle(t):
            return 8
        if t.startswith("[") and t.endswith("]"):
            ci = self._lay_semi(t)
            if ci >= 0:
                return self.lay_align(t[1:ci], seen)
            return 8
        bi = t.find("[")
        base = t[:bi] if bi >= 0 else t
        sd = self.structs.get(base)
        if sd is None or getattr(sd, "tps", None):
            return -1
        if base in seen:
            return -2
        seen.append(base)
        packed, align = self._lay_enc(sd)
        mal = 1
        bad = 0
        for f in sd.fields:
            fa = self.lay_align(f[1], seen)
            if fa < 0:
                bad = fa
                break
            if fa > mal:
                mal = fa
        seen.pop()
        if bad:
            return bad
        if getattr(sd, "is_union", False):
            return mal
        if packed:
            return 1
        return align if align > mal else mal

    def lay_field_offset(self, t, fname, seen):
        bi = t.find("[")
        base = t[:bi] if bi >= 0 else t
        sd = self.structs.get(base)
        if sd is None or getattr(sd, "tps", None):
            return -1
        if getattr(sd, "is_union", False):
            for f in sd.fields:
                if f[0] == fname:
                    return 0
            return -3
        if base in seen:
            return -2
        seen.append(base)
        packed, _align = self._lay_enc(sd)
        off = 0
        res = -3
        for f in sd.fields:
            fa = self.lay_align(f[1], seen)
            if fa < 0:
                res = fa
                break
            if not packed:
                off = self._lay_align_up(off, fa)
            if f[0] == fname:
                res = off
                break
            fs = self.lay_size(f[1], seen)
            if fs < 0:
                res = fs
                break
            off += fs
        seen.pop()
        return res

    def eval_slit(self, node, env):
        name = node[1]
        sd = self.structs.get(name)
        if sd is None and "[" in name:
            base = name[:name.index("[")]
            gsd = self.structs.get(base)
            if gsd is not None:
                sd = XStructDef(name, gsd.fields, gsd.methods,
                                tps=getattr(gsd, "tps", ()))
                self.structs[name] = sd
        if isinstance(sd, UStructDef):
            if len(node[2]) != 1:
                raise Panic("a union literal must set exactly one field")
            fname = node[2][0][0]
            fty = None
            idx = -1
            for k, f in enumerate(sd.fields):
                if f[0] == fname:
                    fty = f[1]
                    idx = k
            if fty is None:
                raise Panic("union `%s` has no field named `%s`" % (name, fname))
            return MUnion(sd, idx, coerce(fty, self.eval(node[2][0][1], env)))
        if sd is None:
            raise Panic("undefined struct '%s'" % name)
        vals = {}
        for f in node[2]:
            if f[0] in vals:
                raise Panic("field `%s` specified more than once" % f[0])
            vals[f[0]] = self.eval(f[1], env)
        for f in sd.fields:
            if f[0] in vals:
                vals[f[0]] = coerce(f[1], vals[f[0]])
        for f in sd.fields:
            if f[0] not in vals:
                raise Panic("missing field `%s` in initializer for `%s`"
                            % (f[0], name))
        known = set(f[0] for f in sd.fields)
        for k in vals:
            if k not in known:
                raise Panic("struct `%s` has no field named `%s`" % (name, k))
        return MStruct(sd, vals)

    def eval_field(self, node, env):
        base = self.eval(node[1], env)
        name = node[2]
        if isinstance(base, EDef):
            tag = base.tag_of(name)
            if tag < 0:
                raise Panic("no variant `%s` in enum `%s`" % (name, base.name))
            if base.sd.varieties[tag] > 0:
                raise Panic("constructor `%s.%s` takes %d argument(s)"
                            % (base.name, name, base.sd.varieties[tag]))
            return base.build(tag, [])
        if isinstance(base, MUnion):
            idx = -1
            for k, f in enumerate(base.sd.fields):
                if f[0] == name:
                    idx = k
            if idx < 0:
                raise Panic("no field `%s` on union `%s`" % (name, base.sd.name))
            if idx != base.active:
                raise Panic("reading inactive field `%s` of union `%s`"
                            % (name, base.sd.name))
            return base.val
        if isinstance(base, MStruct):
            if name in base.vals:
                return base.vals[name]
            raise Panic("no field `%s` on type `%s`" % (name, base.sd.name))
        if isinstance(base, MModule):
            if name in base.members:
                return modref_val(base.members[name])
            raise Panic("no member `%s` in module `%s`" % (name, base.name))
        raise Panic("no field `%s` on type `%s`" % (name, type_name(base)))

    def eval_call(self, node, env):
        fn = node[1]
        if fn[0] == "field":
            return self.eval_method(node, env)
        if fn[0] != "var":
            args = [self.eval(a, env) for a in node[2]]
            f = self.eval(fn, env)
            if not isinstance(f, tuple):
                raise Panic("cannot call a non-function value")
            return self.call_fn(f, None, args, "<expr>")
        name = fn[1]
        args = [self.eval(a, env) for a in node[2]]
        b = BUILTINS.get(name)
        if b is not None:
            return b(args, self)
        f = None
        scope = env
        while scope is not None:
            if name in scope.vars:
                f = scope.vars[name]
                break
            scope = scope.parent
        if name in ("Ok", "Err") and f is None:
            if len(args) != 1:
                raise Panic("constructor `Result.%s` takes 1 argument but %d "
                            "were given" % (name, len(args)))
            return self.result_edef.build(
                self.result_edef.tag_of(name), args)
        if isinstance(f, tuple) and len(f) == 4 and f[0] == "extern":
            return self.ext_call(f[1], f[2], f[3], args)
        if f is None or not isinstance(f, tuple):
            raise Panic("undefined function '%s'" % name)
        params, ret, body, menv = f
        if len(args) != len(params):
            raise Panic("function '%s' takes %d argument(s) but %d were given"
                        % (name, len(params), len(args)))
        fenv = Env(menv)
        fenv.defers = []
        for p, a in zip(params, args):
            fenv.vars[p[0]] = coerce(p[1], a)
        self.calls.append([name, menv.file or CUR_FILE, 0])
        try:
            self.exec_block(body, fenv)
            self.run_defers(fenv)
        except ReturnEx as r:
            self.run_defers(fenv)
            self.calls.pop()
            return coerce(ret, r.value)
        except ErrEx as e:
            self.run_defers(fenv)
            self.calls.pop()
            return coerce(ret, e.value)
        self.calls.pop()
        return None

    def run_defers(self, fenv):
        for d in reversed(fenv.defers):
            self.eval(d, fenv)

    def ext_call(self, name, pts, ret, args):
        if not hasattr(self, "_ext_lib"):
            self._ext_lib = ctypes.CDLL(None)
        fn = getattr(self._ext_lib, name)
        cargs = []
        bytes_args = []
        for i, t in enumerate(pts):
            v = args[i]
            if t == "str":
                if not isinstance(v, str):
                    raise Panic("FFI: argument %d of `%s` must be str"
                                % (i + 1, name))
                cargs.append(v.encode("utf-8"))
            elif t == "bytes":
                if not isinstance(v, PyBytes):
                    raise Panic("FFI: argument %d of `%s` must be bytes"
                                % (i + 1, name))
                cb = ctypes.create_string_buffer(bytes(v.buf))
                cargs.append(cb)
                bytes_args.append((v, cb))
            elif t.startswith("ptr["):
                if isinstance(v, MndPtr):
                    if v.slots:
                        raise Panic("only opaque pointers cross the FFI boundary")
                    cargs.append(ctypes.c_void_p(v.off))
                elif v is None:
                    cargs.append(ctypes.c_void_p())
                else:
                    raise Panic("FFI: a ptr argument must be a ptr or nil")
            elif t == "f64":
                cargs.append(ctypes.c_double(v))
            elif t == "bool":
                cargs.append(ctypes.c_int(1 if v else 0))
            else:
                cargs.append(ctypes.c_longlong(v))
        sys.stdout.flush()
        sys.stderr.flush()
        if ret == "str":
            fn.restype = ctypes.c_char_p
        elif ret == "f64":
            fn.restype = ctypes.c_double
        elif ret == "bool":
            fn.restype = ctypes.c_int
        elif ret == "nil":
            fn.restype = None
        elif isinstance(ret, str) and ret.startswith("ptr["):
            fn.restype = ctypes.c_void_p
        else:
            fn.restype = ctypes.c_longlong
        r = fn(*cargs)
        for v, cb in bytes_args:
            v.buf[:] = cb.raw[:len(v.buf)]
        self._ext_lib.fflush(None)
        if ret == "str":
            if r is None:
                return None
            return r.decode("utf-8", "replace")
        if ret == "bool":
            return r != 0
        if ret == "nil":
            return None
        if isinstance(ret, str) and ret.startswith("ptr["):
            if r is None:
                return None
            return MndPtr([], 0, r, None)
        if ret == "f64":
            return float(r)
        return r

    def call_fn(self, f, base, args, what):
        if isinstance(f, tuple) and len(f) == 4 and f[0] == "extern":
            if base is not None:
                raise Panic("extern functions cannot be methods")
            return self.ext_call(f[1], f[2], f[3], args)
        params, ret, body, menv = f
        rest = params[1:] if base is not None else params
        if len(args) != len(rest):
            kind = "method" if base is not None else "function"
            raise Panic("%s `%s` takes %d argument(s) but %d were given"
                        % (kind, what, len(rest), len(args)))
        fenv = Env(menv)
        fenv.defers = []
        if base is not None:
            fenv.vars[params[0][0]] = base
        for p, a in zip(rest, args):
            fenv.vars[p[0]] = coerce(p[1], a)
        self.calls.append([what, menv.file or CUR_FILE, 0])
        try:
            self.exec_block(body, fenv)
            self.run_defers(fenv)
        except ReturnEx as r:
            self.run_defers(fenv)
            self.calls.pop()
            return coerce(ret, r.value)
        except ErrEx as e:
            self.run_defers(fenv)
            self.calls.pop()
            return coerce(ret, e.value)
        self.calls.pop()
        return None

    def eval_method(self, node, env):
        fnode = node[1]
        base = self.eval(fnode[1], env)
        mname = fnode[2]
        args = [self.eval(a, env) for a in node[2]]
        if isinstance(base, EDef):
            tag = base.tag_of(mname)
            if tag < 0:
                raise Panic("no variant `%s` in enum `%s`" % (mname, base.name))
            return base.build(tag, args)
        if isinstance(base, str):
            return call_str_method(base, mname, args)
        if isinstance(base, MndDict):
            return call_dict_method(base, mname, args)
        if isinstance(base, MModule):
            m = base.members.get(mname)
            if m is None:
                raise Panic("no member `%s` in module `%s`" % (mname, base.name))
            if isinstance(m, MModule):
                raise Panic("module `%s` is not callable" % m.name)
            if not isinstance(m, tuple):
                raise Panic("member `%s` of module `%s` is not a function"
                            % (mname, base.name))
            return self.call_fn(m, None, args, mname)
        if not isinstance(base, MStruct):
            raise Panic("no method `%s` on type `%s`" % (mname, type_name(base)))
        m = base.sd.methods.get(mname)
        if m is None:
            raise Panic("no method `%s` on struct `%s`" % (mname, base.sd.name))
        if not m[0]:
            raise Panic("method `%s` has no `self` parameter" % mname)
        return self.call_fn(m, base, args, mname)

    def eval_bin(self, node, env):
        op = node[1]
        if op == "and":
            if not truthy(self.eval(node[2], env)):
                return False
            return truthy(self.eval(node[3], env))
        if op == "or":
            if truthy(self.eval(node[2], env)):
                return True
            return truthy(self.eval(node[3], env))
        l = self.eval(node[2], env)
        r = self.eval(node[3], env)
        if op == "+":
            if isinstance(l, F32) and isinstance(r, F32):
                return f32_bin("+", l, r)
            if isinstance(l, str) and isinstance(r, str):
                return l + r
            if isinstance(l, MndPtr) and is_int(r):
                return MndPtr(l.slots, l.ln, l.off + r, l.owner)
            if is_f64(l) and is_f64(r):
                return l + r
            if is_int(l) and is_int(r):
                w = fi_of(l) or fi_of(r)
                if w is None:
                    return wrap64(l + r)
                return fi_wrap(l + r, w)
            raise Panic("cannot apply operator `+` to types `%s` and `%s`"
                        % (type_name(l), type_name(r)))
        if op == "-" and isinstance(l, MndPtr) and is_int(r):
            return MndPtr(l.slots, l.ln, l.off - r, l.owner)
        if op in ("-", "*", "/", "%"):
            if isinstance(l, F32) and isinstance(r, F32):
                if op == "-":
                    return f32_bin("-", l, r)
                if op == "*":
                    return f32_bin("*", l, r)
                if op == "/":
                    return f32_bin("/", l, r)
                return f32_rem(l, r)
            if is_f64(l) and is_f64(r):
                if op == "-":
                    return l - r
                if op == "*":
                    return l * r
                if op == "/":
                    return fdiv(l, r)
                return fmod_(l, r)
            if not (is_int(l) and is_int(r)):
                raise Panic("cannot apply operator `%s` to types `%s` and `%s`"
                            % (op, type_name(l), type_name(r)))
            if op == "-":
                w = fi_of(l) or fi_of(r)
                if w is None:
                    return wrap64(l - r)
                return fi_wrap(l - r, w)
            if op == "*":
                w = fi_of(l) or fi_of(r)
                if w is None:
                    return wrap64(l * r)
                return fi_wrap(l * r, w)
            if r == 0:
                if op == "/":
                    raise Panic("attempt to divide by zero")
                raise Panic("attempt to calculate the remainder with a divisor of zero")
            w = fi_of(l) or fi_of(r)
            if op == "/":
                q = abs(l) // abs(r)
                q = q if (l >= 0) == (r >= 0) else -q
                return wrap64(q) if w is None else fi_wrap(q, w)
            m = abs(l) % abs(r)
            m = m if l >= 0 else -m
            return wrap64(m) if w is None else fi_wrap(m, w)
        if op == "==":
            return ml_eq(l, r)
        if op == "!=":
            return not ml_eq(l, r)
        if op in ("<", "<=", ">", ">="):
            ok = ((is_int(l) and is_int(r)) or (is_f64(l) and is_f64(r))
                  or (isinstance(l, str) and isinstance(r, str)))
            if not ok:
                raise Panic("cannot compare `%s` with `%s`" % (type_name(l), type_name(r)))
            if op == "<":
                return l < r
            if op == "<=":
                return l <= r
            if op == ">":
                return l > r
            return l >= r
        raise Panic("interpreter error: unknown operator '%s'" % op)

CUR_FILE = "<unknown>"
CUR_IP = None

def run_files(files, argv):
    global CUR_FILE, CUR_IP
    if len(files) != 1:
        raise Fatal("error: expected a single entry file; other modules are "
                    "pulled in with `import`", 1)
    ip = Interp(argv)
    ip.entry_dir = os.path.dirname(os.path.abspath(files[0]))
    ip.cur_dir = [ip.entry_dir]
    CUR_IP = ip
    ip.load_unit("", files[0], 1, 1, menv=ip.genv)
    CUR_FILE = files[0]
    if _COOP_MODE:
        _coop_drain()

def main_work(argv):
    args = argv[1:]
    if "--" in args:
        k = args.index("--")
        files, rest = args[:k], args[k + 1:]
    else:
        files, rest = args, []
    if not files:
        sys.stderr.write("usage: mandela.py <script.mnd> [-- args]\n")
        return 2
    try:
        run_files(files, rest)
        return 0
    except Fatal as e:
        if e.msg:
            sys.stderr.write(str(e.msg) + "\n")
        return e.code
    except Panic as e:
        sys.stderr.write("panic: %s\n" % e.msg)
        if CUR_IP is not None:
            print_trace(CUR_IP.calls)
        return 101
    except CompileError as e:
        sys.stderr.write("error: %s\n  --> %s:%d:%d\n" % (e.msg, e.file, e.line, e.col))
        return 1
    except RecursionError:
        sys.stderr.write("panic: stack overflow\n")
        if CUR_IP is not None:
            print_trace(CUR_IP.calls)
        return 101
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0
    except BreakEx:
        sys.stderr.write("error: `break` outside of a loop\n")
        return 1
    except ContinueEx:
        sys.stderr.write("error: `continue` outside of a loop\n")
        return 1

def main():
    for mb in (512, 256, 64):
        try:
            threading.stack_size(mb * 1024 * 1024)
            break
        except (ValueError, RuntimeError, OverflowError):
            continue
    sys.setrecursionlimit(200000)
    holder = {"code": 1}

    def worker():
        try:
            holder["code"] = main_work(sys.argv)
        except BaseException as e:
            sys.stderr.write("fatal: internal bootstrap error: %s: %s\n"
                             % (type(e).__name__, e))
            holder["code"] = 1
        finally:
            _SIGQ.put(("done", 0))

    t = threading.Thread(target=worker)
    t.start()
    while t.is_alive():
        try:
            kind, sig = _SIGQ.get(timeout=0.05)
        except _queue.Empty:
            continue
        if kind == "done":
            break
        try:
            _signal.signal(sig, _sig_catcher if kind == "reg"
                           else _signal.SIG_DFL)
        except (ValueError, OSError):
            pass
        _SIGREADY.set()
    t.join()
    sys.exit(holder["code"])

if __name__ == "__main__":
    main()
