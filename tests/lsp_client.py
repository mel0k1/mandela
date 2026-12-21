#!/usr/bin/env python3
"""Minimal LSP client driver: exercises mandela lsp over stdio.

Sends initialize, opens a document with type errors, expects diagnostics,
changes the document to a correct program, expects empty diagnostics, then
shuts down. Exits 0 when the whole transcript matches."""
import json
import os
import subprocess
import sys

proc = subprocess.Popen(
    [sys.argv[1], "lsp"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)
next_id = 1


def send(obj):
    body = json.dumps(obj).encode("utf-8")
    proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    proc.stdin.flush()


def recv():
    headers = {}
    while True:
        line = proc.stdout.readline()
        if not line:
            raise SystemExit("lsp: server closed the stream unexpectedly")
        line = line.strip()
        if not line:
            break
        k, v = line.split(b":", 1)
        headers[k.strip().lower()] = v.strip()
    n = int(headers[b"content-length"])
    return json.loads(proc.stdout.read(n))


def request(method, params):
    global next_id
    send({"jsonrpc": "2.0", "id": next_id, "method": method, "params": params})
    next_id += 1
    while True:
        msg = recv()
        if msg.get("id") == next_id - 1:
            return msg


def notify(method, params):
    print("client: notify %s" % method, file=sys.stderr)
    send({"jsonrpc": "2.0", "method": method, "params": params})


def wait_diagnostic_count(expected):
    print("client: waiting for %d diagnostics" % expected, file=sys.stderr)
    for _ in range(50):
        msg = recv()
        if msg.get("method") == "textDocument/publishDiagnostics":
            diags = msg["params"]["diagnostics"]
            if len(diags) == expected:
                return diags
            if expected == 0:
                continue
            return diags
    raise SystemExit("lsp: no publishDiagnostics with %d items" % expected)


resp = request("initialize", {"processId": None, "rootUri": None})
caps = resp["result"]["capabilities"]
assert caps.get("textDocumentSync") == 1, caps

BAD = 'let x: int = "oops"\nprint(missing)\n'
GOOD = 'let x: int = 5\nprint(x)\n'
uri = "file:///lsp_demo.mnd"
notify("initialized", {})
notify("textDocument/didOpen", {
    "textDocument": {"uri": uri, "languageId": "mandela", "version": 1, "text": BAD},
})
diags = wait_diagnostic_count(2)
assert diags[0]["message"].startswith("mismatched types"), diags
assert diags[0]["range"]["start"]["line"] == 0, diags
assert diags[0]["source"] == "mandela", diags

notify("textDocument/didChange", {
    "textDocument": {"uri": uri, "version": 2},
    "contentChanges": [{"text": GOOD}],
})
diags = wait_diagnostic_count(0)
assert diags == [], diags

# a syntax error must not kill the server
BADSYN = "let x = (@\n"
notify("textDocument/didChange", {
    "textDocument": {"uri": uri, "version": 3},
    "contentChanges": [{"text": BADSYN}],
})
diags = wait_diagnostic_count(1)
assert "syntax error" in diags[0]["message"], diags

notify("textDocument/didChange", {
    "textDocument": {"uri": uri, "version": 4},
    "contentChanges": [{"text": GOOD}],
})
wait_diagnostic_count(0)

# v1.47: hover, definition and completion over a fixed two-file project
proj = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lsp_project")
main_path = os.path.join(proj, "main.mnd")
shapes_path = os.path.join(proj, "shapes.mnd")
main_uri = "file://" + main_path

with open(main_path, encoding="utf-8") as f:
    MAIN_TEXT = f.read()

notify("textDocument/didOpen", {
    "textDocument": {"uri": main_uri, "languageId": "mandela", "version": 1, "text": MAIN_TEXT},
})
diags = wait_diagnostic_count(0)
assert diags == [], diags


def pos(line, ch):
    return {"textDocument": {"uri": main_uri}, "position": {"line": line, "character": ch}}


def hover(line, ch):
    return request("textDocument/hover", pos(line, ch))["result"]


def definition(line, ch):
    return request("textDocument/definition", pos(line, ch))["result"]


def completion(line, ch):
    return request("textDocument/completion", pos(line, ch))["result"]


# hover: module, const, function, struct field, local, string method
h = hover(6, 8)   # shapes in `print(shapes.MAX_SIDES)`
assert "`module shapes`" in h["contents"]["value"], h
h = hover(6, 14)  # MAX_SIDES
assert "`MAX_SIDES: int`" in h["contents"]["value"], h
assert "Largest polygon" in h["contents"]["value"], h
h = hover(7, 14)  # area
assert "area() -> f64" in h["contents"]["value"], h
h = hover(5, 8)   # p.x field
assert "`x: f64`" in h["contents"]["value"], h
h = hover(5, 6)   # local p
assert "`p: Point`" in h["contents"]["value"], h
h = hover(9, 10)  # s.split
assert "str.split(sep: str) -> list[str]" in h["contents"]["value"], h

# definition: constructor, annotation, local, module const, module fn
d = definition(3, 17)  # Point{...
assert d["uri"].endswith("shapes.mnd"), d
assert d["range"]["start"]["line"] == 6, d   # struct Point
d = definition(3, 10)  # annotation Point
assert d["uri"].endswith("shapes.mnd"), d
assert d["range"]["start"]["line"] == 6, d
d = definition(5, 6)   # local p
assert d["uri"].endswith("main.mnd"), d
assert d["range"]["start"]["line"] == 3, d   # let p
d = definition(6, 14)  # shapes.MAX_SIDES
assert d["uri"].endswith("shapes.mnd"), d
assert d["range"]["start"]["line"] == 3, d   # const MAX_SIDES
d = definition(7, 14)  # shapes.area
assert d["uri"].endswith("shapes.mnd"), d
assert d["range"]["start"]["line"] == 24, d  # def area
assert definition(9, 10) is None, "string methods have no file"

# completion: module members, struct fields, string methods
c = completion(6, 13)  # shapes.
labels = [i["label"] for i in c["items"]]
for want in ("MAX_SIDES", "Point", "Fill", "area"):
    assert want in labels, (want, labels)
c = completion(5, 8)   # p.
labels = [i["label"] for i in c["items"]]
for want in ("x", "y", "sum2"):
    assert want in labels, (want, labels)
c = completion(9, 8)   # s.
labels = [i["label"] for i in c["items"]]
for want in ("split", "trim", "chars"):
    assert want in labels, (want, labels)
assert completion(0, 0) is None, "no completion context at plain position"

resp = request("shutdown", None)
assert resp["result"] is None, resp
notify("exit", {})
proc.stdin.close()
rc = proc.wait(timeout=15)
assert rc == 0, "lsp: exit code %d" % rc
print("lsp ok")
