#!/usr/bin/env python3
import struct
import sys


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: elfmap.py <binary>\n")
        return 2
    with open(sys.argv[1], "rb") as fh:
        data = fh.read()
    if data[0:4] != b"\x7fELF":
        sys.stderr.write("error: not an ELF file\n")
        return 1
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    if shoff == 0 or shnum == 0:
        sys.stderr.write("error: no section headers (map requires v1.41+)\n")
        return 1
    strhdr = data[shoff + shstrndx * shentsize:shoff + (shstrndx + 1) * shentsize]
    stroff, strsize = struct.unpack_from("<QQ", strhdr, 24)
    strtab = data[stroff:stroff + strsize]
    target = None
    for i in range(shnum):
        hdr = data[shoff + i * shentsize:shoff + (i + 1) * shentsize]
        nameoff, typ = struct.unpack_from("<II", hdr, 0)
        off, size = struct.unpack_from("<QQ", hdr, 24)
        end = strtab.find(b"\x00", nameoff)
        name = strtab[nameoff:end].decode("utf-8", "replace")
        if name == ".mndmap":
            target = data[off:off + size]
            break
    if target is None or target[0:8] != b"MNDMAP1\x00":
        sys.stderr.write("error: no .mndmap source map in this binary\n")
        return 1
    count, = struct.unpack_from("<I", target, 8)
    pos = 12
    for _ in range(count):
        nlen, = struct.unpack_from("<I", target, pos)
        pos += 4
        name = target[pos:pos + nlen].decode("utf-8")
        pos += nlen
        flen, = struct.unpack_from("<I", target, pos)
        pos += 4
        fname = target[pos:pos + flen].decode("utf-8")
        pos += flen
        line, start, stop = struct.unpack_from("<QQQ", target, pos)
        pos += 24
        print("%s %s:%d [0x%x-0x%x]" % (name, fname, line, start, stop))
    return 0


if __name__ == "__main__":
    sys.exit(main())
