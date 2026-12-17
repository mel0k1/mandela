#!/usr/bin/env python3
"""Minimal LSP client driver: exercises mandela lsp over stdio.

Sends initialize, opens a document with type errors, expects diagnostics,
changes the document to a correct program, expects empty diagnostics, then
shuts down. Exits 0 when the whole transcript matches."""
import json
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

resp = request("shutdown", None)
assert resp["result"] is None, resp
notify("exit", {})
proc.stdin.close()
rc = proc.wait(timeout=15)
assert rc == 0, "lsp: exit code %d" % rc
print("lsp ok")
