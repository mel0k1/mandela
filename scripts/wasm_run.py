#!/usr/bin/env python3

import sys

from wasmtime import Config, Engine, Linker, Module, Store, WasiConfig


def exit_code(exc):
    msg = str(exc)
    if "exit status" not in msg and "wasi exit" not in msg:
        return None
    for tok in msg.replace("(", " ").replace(")", " ").split():
        if tok.isdigit():
            return int(tok)
    return 0


def main():
    if len(sys.argv) < 2:
        sys.stderr.write("usage: wasm_run.py <file.wasm> [args...]\n")
        sys.exit(2)
    path = sys.argv[1]
    config = Config()
    engine = Engine(config)
    module = Module.from_file(engine, path)
    linker = Linker(engine)
    linker.define_wasi()
    wasi = WasiConfig()
    wasi.inherit_stdout()
    wasi.inherit_stderr()
    if len(sys.argv) > 2:
        wasi.argv = sys.argv[1:]
    store = Store(engine)
    store.set_wasi(wasi)
    inst = linker.instantiate(store, module)
    start = inst.exports(store)["_start"]
    try:
        start(store)
        code = 0
    except Exception as exc:
        code = exit_code(exc)
        if code is None:
            raise
    sys.exit(code)


if __name__ == "__main__":
    main()
