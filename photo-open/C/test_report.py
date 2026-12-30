"""任意の quickjs-ng で、DOM を簡略化してブラウザ用コードを検査する。"""
import json
from pathlib import Path
from page import render
import unittest

try:
    import quickjs
except ImportError:
    quickjs = None


@unittest.skipUnless(quickjs,"quickjs-ng が必要です")
class TestPage(unittest.TestCase):
    def test_script(self):
        script=render().split("<script>")[1].split("</script>")[0]
        c=quickjs.Context()
        c.eval("""
        class Element {
          constructor() { this.children=[]; this.classList={toggle(){}}; }
          append(...args) { this.children.push(...args); }
          replaceChildren() { this.children=[]; }
          click() {}
        }
        const nodes={};
        const document={createElement:()=>new Element(),getElementById:id=>nodes[id]??(nodes[id]=new Element())};
        const samples=Array.from({length:12},(_,i)=>[0,1,2].map(j=>({
            id:i+'-'+j,copy:j===1,family:j===2?'b':'a',path:'<img>',size:50
        })));
        document.getElementById("data").textContent=JSON.stringify({count:36,run:'ok',groups:samples,errors:[]});
        document.getElementById("filter").value='all';
        let saved;
        class Blob {constructor(parts){saved=parts[0];}}
        const URL={createObjectURL(){return "blob:fake";}};
        const setTimeout=()=>{};
        const confirm=()=>true;
        """)
        c.eval(script)
        self.assertEqual(c.eval("offset"),10)
        self.assertTrue(c.eval('$("save").disabled'))
        self.assertEqual(c.eval('$("next").onclick();offset'),12)
        self.assertEqual(c.eval('$("exact").onclick();selected.size'),12)
        self.assertTrue(c.eval("choose(data.groups[0],all[0],true)"))
        self.assertFalse(c.eval("choose(data.groups[0],all[2],true)"))
        result=json.loads(c.eval('$("save").onclick();saved'))
        self.assertEqual(len(result["ids"]),13)
        self.assertEqual(result["run"],"ok")
        self.assertEqual(c.eval('$("clear").onclick();selected.size'),0)
