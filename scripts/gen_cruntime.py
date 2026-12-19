#!/usr/bin/env python3
import re

SRC = "bootstrap/codegen.py"
DST = "src/cruntime.mnd"

text = open(SRC, encoding="utf-8").read()
m = re.search(r"RUNTIME_C = r'''(.*?)'''\n", text, re.S)
assert m, "RUNTIME_C block not found"
body = m.group(1)

esc = (body.replace("\\", "\\\\").replace('"', '\\"')
       .replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n"))

out = "let RUNTIME: str = \"%s\"\n" % esc
open(DST, "w", encoding="utf-8").write(out)
print("cruntime.mnd: %d chars of template, %d chars written"
      % (len(body), len(out)))
