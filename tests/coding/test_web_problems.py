"""Web problems (M9) graded in headless Chromium: steps and scripts, verdicts (AC, WA, CE,
TLE), partial credit, React, the page's isolation (no network, no Satyank origin) and the
checks on test specs. Skipped where Chromium or the built web runtime isn't available."""
import json

import pytest

from backend.app.services.coding import judge as J, web

pytestmark = pytest.mark.skipif(web.availability() is not None, reason=f"web grading unavailable: {web.availability()}")

COUNTER_HTML = {
    "index.html": """<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head>
<body><h1 class="title">Counter</h1><p id="n">0</p><button id="add">Add</button>
<form id="f"><input id="name"><button>Greet</button></form><p id="hi"></p>
<ul id="items"></ul><script src="script.js"></script></body></html>""",
    "style.css": "h1 { color: red; font-size: 32px; }",
    "script.js": """let n = 0;
document.getElementById('add').addEventListener('click', () => {
  n += 1; document.getElementById('n').textContent = n;
  const li = document.createElement('li'); li.textContent = 'item ' + n; document.getElementById('items').appendChild(li);
});
document.getElementById('f').addEventListener('submit', (e) => {
  e.preventDefault(); document.getElementById('hi').textContent = 'Hello, ' + document.getElementById('name').value + '!';
});
localStorage.setItem('seen', 'yes');
""",
}

COUNTER_STEPS = {"steps": [
    {"expect": "text", "selector": "h1", "equals": "Counter"},
    {"expect": "style", "selector": "h1", "property": "color", "equals": "red"},
    {"do": "click", "selector": "#add"}, {"do": "click", "selector": "#add"},
    {"expect": "text", "selector": "#n", "equals": "2"},
    {"expect": "count", "selector": "#items li", "equals": 2},
    {"do": "fill", "selector": "#name", "text": "Asha"}, {"do": "click", "selector": "#f button"},
    {"expect": "text", "selector": "#hi", "equals": "Hello, Asha!"},
    {"expect": "class", "selector": "h1", "name": "title"},
    {"expect": "no_errors"},
]}

REACT_APP = {
    "App.jsx": """import { useState } from 'react';
import Item from './Item';
import './style.css';

export default function App() {
  const [items, setItems] = useState([]);
  const [text, setText] = useState('');
  return (
    <main>
      <input aria-label="todo" value={text} onChange={(e) => setText(e.target.value)} />
      <button onClick={() => { setItems([...items, text]); setText(''); }}>Add</button>
      <ul>{items.map((t, i) => <Item key={i} text={t} />)}</ul>
    </main>
  );
}
""",
    "Item.jsx": "export default function Item({ text }) { return <li className=\"todo\">{text}</li>; }\n",
    "style.css": ".todo { font-weight: 700; }",
}


def _judge(tmp_path, files, specs, language="html", time_limit_ms=5000, groups=None):
    cases = []
    for i, spec in enumerate(specs):
        path = tmp_path / f"t{i}.json"
        path.write_text(spec if isinstance(spec, str) else json.dumps(spec), encoding="utf-8")
        cases.append(J.TestCase(name=f"t{i}", input_path=path, answer_path=None, group="main"))
    source = files if isinstance(files, str) else web.bundle(files)
    return web.judge(source.encode("utf-8"), language, cases, groups or [J.TestGroup("main", 100.0)],
                     time_limit_ms, 256)


def test_html_page_passes_steps(tmp_path):
    j = _judge(tmp_path, COUNTER_HTML, [COUNTER_STEPS])
    assert j.verdict == "AC", [t.message for t in j.tests]
    assert j.score == 100 and j.toolchain["playwright"] and j.sandbox == "chromium"


def test_wrong_page_gets_wa_with_a_readable_reason(tmp_path):
    files = {**COUNTER_HTML, "script.js": COUNTER_HTML["script.js"].replace("n += 1", "n += 2")}
    j = _judge(tmp_path, files, [COUNTER_STEPS])
    assert j.verdict == "WA"
    assert "Step 5" in j.tests[0].message and "“#n”" in j.tests[0].message and '"4"' in j.tests[0].message


def test_react_components_render_and_respond(tmp_path):
    spec = {"steps": [
        {"do": "fill", "selector": "input", "text": "milk"}, {"do": "click", "selector": "button"},
        {"do": "fill", "selector": "input", "text": "eggs"}, {"do": "click", "selector": "button"},
        {"expect": "count", "selector": "li.todo", "equals": 2},
        {"expect": "text", "selector": "li.todo:last-child", "equals": "eggs"},
        {"expect": "style", "selector": "li.todo", "property": "font-weight", "equals": "bold"},
        {"expect": "value", "selector": "input", "equals": ""},
    ]}
    j = _judge(tmp_path, REACT_APP, [spec], language="react")
    assert j.verdict == "AC", [t.message for t in j.tests] + [t.stderr for t in j.tests]


def test_script_tests_give_partial_credit(tmp_path):
    script = """
test('starts at zero', () => expect(text('#n')).toBe('0'));
test('adds one', async () => { await click('#add'); expect(text('#n')).toBe('1'); });
test('adds ten', async () => { for (let i = 0; i < 10; i++) await click('#add'); expect(text('#n')).toBe('10'); });
test('remembers', () => expect(localStorage.getItem('seen')).toBe('yes'));
"""
    j = _judge(tmp_path, COUNTER_HTML, [{"script": script}])
    t = j.tests[0]
    assert t.verdict == "WA" and t.score == 0.75, t.message
    assert "3 of 4 checks passed" in t.message and "adds ten" in t.message and '"11"' in t.message
    assert j.score == 75


def test_jsx_syntax_error_is_ce_with_file_and_line(tmp_path):
    files = {**REACT_APP, "Item.jsx": "export default function Item() {\n  return <li>{</li>;\n}\n"}
    j = _judge(tmp_path, files, [{"steps": [{"expect": "exists", "selector": "main"}]}], language="react")
    assert j.verdict == "CE" and "Item.jsx" in j.compile_output and "line 2" in j.compile_output


def test_importing_a_package_is_ce(tmp_path):
    files = {"App.jsx": "import _ from 'lodash';\nexport default function App() { return <p>x</p>; }\n"}
    j = _judge(tmp_path, files, [{"steps": [{"expect": "exists", "selector": "p"}]}], language="react")
    assert j.verdict == "CE" and "lodash" in j.compile_output


def test_endless_loop_is_tle(tmp_path):
    files = {"index.html": "<button id=b>x</button><script>document.getElementById('b').onclick=()=>{while(true){}}</script>"}
    spec = {"steps": [{"do": "click", "selector": "#b"}, {"expect": "exists", "selector": "#b"}]}
    j = _judge(tmp_path, files, [spec, {"steps": [{"expect": "exists", "selector": "#b"}]}], time_limit_ms=1500)
    assert [t.verdict for t in j.tests] == ["TLE", "AC"]   # the next test gets a fresh page


def test_page_has_no_network_and_no_satyank_origin(tmp_path):
    files = {"index.html": """<p id=out>…</p><script>
const out = [];
fetch('http://127.0.0.1:8000/api/auth/me').then(() => out.push('fetch-ok')).catch(() => out.push('fetch-blocked'))
  .finally(() => {
    try { out.push('cookie:' + document.cookie); } catch (e) { out.push('cookie-blocked'); }
    try { out.push('parent:' + parent.document.title); } catch (e) { out.push('parent-blocked'); }
    const done = (word) => { out.push(word); document.getElementById('out').textContent = out.join(' '); };
    try {
      const ws = new WebSocket('ws://127.0.0.1:8000/');
      ws.onopen = () => done('ws-open'); ws.onerror = () => done('ws-blocked');
    } catch (e) { done('ws-blocked'); }
  });
</script>"""}
    spec = {"steps": [{"expect": "text", "selector": "#out", "equals": "fetch-blocked cookie-blocked parent-blocked ws-blocked"}]}
    j = _judge(tmp_path, files, [spec])
    assert j.verdict == "AC", j.tests[0].message


def test_single_html_file_is_accepted(tmp_path):
    j = _judge(tmp_path, "<h1>Hi</h1>", [{"steps": [{"expect": "text", "selector": "h1", "equals": "Hi"}]}])
    assert j.verdict == "AC"


def test_script_error_is_reported(tmp_path):
    files = {"index.html": "<h1>x</h1><script>undefinedFunction()</script>"}
    j = _judge(tmp_path, files, [{"steps": [{"expect": "no_errors"}]}])
    assert j.verdict == "WA" and "undefinedFunction" in j.tests[0].stderr


@pytest.mark.parametrize("spec,needle", [
    ("not json", "valid JSON"),
    ({"steps": []}, "needs steps"),
    ({"steps": [{"do": "teleport", "selector": "x"}]}, "isn't an action"),
    ({"steps": [{"expect": "text", "selector": "h1"}]}, "one of equals"),
    ({"steps": [{"expect": "count", "selector": "li"}]}, "count needs"),
    ({"steps": [{"expect": "text", "selector": "h1", "matches": "("}]}, "valid pattern"),
    ({"steps": [{"do": "click"}]}, "needs “selector”"),
    ({"script": 5}, "must be text"),
    ({"steps": [{"expect": "exists", "selector": "p"}], "extra": 1}, "unknown keys"),
])
def test_bad_specs_are_explained(spec, needle):
    with pytest.raises(web.SpecError) as err:
        web.validate_spec(spec if isinstance(spec, str) else json.dumps(spec))
    assert needle in str(err.value)


def test_file_names_are_checked():
    with pytest.raises(J.SourceProblem):
        web.parse_files(json.dumps({"files": {"../evil.html": "x"}}), "html")
    with pytest.raises(J.SourceProblem):
        web.parse_files(json.dumps({"files": {"run.exe": "x"}}), "html")
    assert web.parse_files("<p>x</p>", "react") == {"App.jsx": "<p>x</p>"}


def test_validation_gate_for_a_react_problem():
    """A correct reference page passes every test and a wrong one gets its verdict, so the
    problem becomes ready: the same gate as for programs."""
    from backend.app.services.coding import store, validation

    p = store.create_problem({"title": "Todo list", "kind": "web", "languages": ["react"]}, None)
    spec = {"steps": [{"do": "fill", "selector": "input", "text": "milk"}, {"do": "click", "selector": "button"},
                      {"expect": "count", "selector": "li.todo", "equals": 1},
                      {"expect": "text", "selector": "li.todo", "equals": "milk"}]}
    store.add_test(p["id"], None, json.dumps(spec).encode(), None, group="samples")
    store.add_test(p["id"], None, json.dumps({"script": "test('starts empty', () => expect($$('li').length).toBe(0));"}).encode(), None)
    store.save_solution(p["id"], None, {"name": "Reference", "language": "react", "source": web.bundle(REACT_APP),
                                        "expected": "AC", "is_main": True})
    broken = {**REACT_APP, "Item.jsx": "export default function Item({ text }) { return <li>{text}</li>; }\n"}
    store.save_solution(p["id"], None, {"name": "Forgets the class", "language": "react", "source": web.bundle(broken),
                                        "expected": "WA"})
    validation.handle_validate_job({"ref_id": p["id"], "attempts": 1}, 0, None)
    after = store.get_problem(p["id"])
    report = after["validation"]
    assert report["passed"], report
    assert after["status"] == "ready"
    assert [s["verdict"] for s in report["solutions"]] == ["AC", "WA"]
    names = [c["name"] for c in report["checks"]]
    assert not any("answer" in n for n in names)
