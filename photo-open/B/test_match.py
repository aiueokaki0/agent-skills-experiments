"""Linux の Duktape で比較処理と退避リストの受け渡しを検証する。"""
import ctypes as c
import hashlib
import json
from pathlib import Path
from page import render
import subprocess
import sys
import tempfile

from test_organize import png, TOOL


def run_js(code):
    lib = c.CDLL("libduktape.so.207")
    lib.duk_create_heap.restype = c.c_void_p
    ctx = c.c_void_p(lib.duk_create_heap(None, None, None, None, None))
    lib.duk_safe_to_lstring.restype = c.c_char_p
    try:
        lib.duk_get_global_string(ctx, b"eval")
        lib.duk_push_string(ctx, code.encode())
        status = lib.duk_pcall(ctx, 1)
        result = lib.duk_safe_to_lstring(ctx, -1, None).decode()
        if status:
            raise ValueError(result)
        return result
    finally:
        lib.duk_destroy_heap(ctx)


html = render()
match = html.split('<script id="match">')[1].split("</script>")[0]
tests = TOOL.with_name("test.js").read_text(encoding="utf-8")
assert run_js(match + tests) == "OK"
with tempfile.TemporaryDirectory(dir=".") as temp:
    root = Path(temp) / "Pictures"
    root.mkdir()
    data = []
    for name, tone in [("a.png", 10), ("b.png", 10), ("c.png", 16), ("d.png", 170)]:
        content = png(tone)
        (root/name).write_bytes(content)
        data.append([name, hashlib.sha256(content).hexdigest(), tone, len(content)])
    code = match + tests + "\nvar inputs=" + json.dumps(data) + """
    var found = classify(inputs.map(function(row){
      var p = photo.apply(null,row)
      p.width = p.height = 16
      return p
    }))
    check(found.length===1 && found[0].items.length===3,'mixed gallery')
    found[0].items.forEach(function(p){p.selected=p.copy})
    JSON.stringify(planFor(found,'Pictures'))
    """
    selection = Path(temp)/"selection.json"
    selection.write_text(run_js(code), encoding="utf-8")
    subprocess.run([sys.executable, TOOL, root, selection], input="MOVE\n", text=True, check=True)
    assert sorted(p.name for p in root.glob("*.png")) == ["a.png","c.png","d.png"]
    hold, = root.glob(".photo-hold-*")
    subprocess.run([sys.executable, TOOL, "--restore", hold], input="RESTORE\n", text=True, check=True)
    assert (root/"b.png").read_bytes() == png(10)
print("OK")
