"""Tests loop_guard_patch.py on the real FastMCP (mcp 1.x), the way server.py uses it."""
import asyncio, json, os, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
PATCH = (HERE / "loop_guard_patch.py").read_text()

HEADER = '''
from __future__ import annotations
import functools, hashlib, json, os, re, threading, time
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from typing import Literal, get_type_hints
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("test")
WORKSPACE_ROOT = Path(os.environ["TEST_WS"]).resolve()
MAX_LIST_ENTRIES = 500
'''

TOOLS = '''
_state = {"n": 0}

@mcp.tool()
def always_fails(path: str) -> dict[str, object]:
    raise ValueError(f"Path not found: {path} (code {len(path)})")

@mcp.tool()
def info(x: str = "a") -> dict[str, object]:
    return {"x": x, "n": 1}

@mcp.tool()
def calc(expression: str) -> dict[str, int | float]:
    return {"result": 3}

@mcp.tool()
def text(t: str = "a") -> str:
    return "same text"

@mcp.tool()
def changing(mode: Literal["run", "test"] = "run") -> dict[str, object]:
    _state["n"] += 1
    return {"exit_code": 0, "output": f"result {_state['n']}", "duration_seconds": 0.1 * _state["n"]}

@mcp.tool()
def run_like(code: str) -> dict[str, object]:
    # failing run with a stable error line, like a repeated NameError
    return {"exit_code": 1, "output": "Traceback...\\nNameError: name 'foo' is not defined", "duration_seconds": 0.2}

@mcp.tool()
def fine(i: int) -> dict[str, object]:
    return {"i": i}
'''


def build(env_guard="on"):
    os.environ["LOOP_GUARD"] = env_guard
    ws = tempfile.mkdtemp()
    os.environ["TEST_WS"] = ws
    ns = {"__name__": "server_test"}
    exec(compile(HEADER + PATCH + TOOLS, "server_test", "exec"), ns)
    return ns, Path(ws)


async def call(ns, name, **args):
    try:
        res = await ns["mcp"].call_tool(name, args)
    except Exception as exc:
        return "err", str(exc)
    if isinstance(res, tuple):
        content, structured = res
        return "ok", structured.get("result", structured) if isinstance(structured, dict) and set(structured) == {"result"} else structured
    return "ok", res


results = []
def check(label, cond, detail=""):
    results.append((bool(cond), label, str(detail)[:110].replace("\n", " ")))


async def main():
    # 1. schemas intact through the wrapper
    ns, ws = build()
    tools = {t.name: t for t in await ns["mcp"].list_tools()}
    check("all tools registered incl. loop_check/report_loop", {"always_fails", "changing", "loop_check", "report_loop"} <= set(tools))
    check("Literal param still an enum in schema", "enum" in json.dumps(tools["changing"].inputSchema), tools["changing"].inputSchema)

    # 2. failing tool, different args each time -> warn -> lock -> blocked
    outs = []
    for i in range(7):
        outs.append(await call(ns, "always_fails", path=f"/x/{'a'*i}"))
    check("1st-2nd failure: plain error, no warning", all(o[0] == "err" and "LOOP" not in o[1] for o in outs[:2]), outs[1])
    check("3rd failure: LOOP WARNING appended", "LOOP WARNING" in outs[2][1] and "report_loop" in outs[2][1], outs[2][1])
    check("5th failure: tools suspended (breaker)", "LOOP BREAKER" in outs[4][1], outs[4][1])
    check("6th call blocked without running tool", "LOOP BREAKER" in outs[5][1] and "Path not found" not in outs[5][1], outs[5][1])
    kind, other = await call(ns, "info", x="zzz")
    check("lockout also blocks unrelated tools", kind == "err" and "LOOP BREAKER" in other, other)
    kind, chk = await call(ns, "loop_check")
    check("loop_check still works when locked", kind == "ok" and chk["tools_suspended"] is True and chk["patterns_detected"], chk)
    kind, rep = await call(ns, "report_loop", summary="Could not find the file", root_cause="Path does not exist", suggestion="Add list_files before reading", missing_capability="search by content")
    check("report_loop succeeds and clears breaker", kind == "ok" and "report" in rep, rep)
    report_text = (ws / rep["report"]).read_text() if kind == "ok" else ""
    check("report has model account + auto evidence", "Path does not exist" in report_text and "always_fails" in report_text and "Patterns detected" in report_text and "search by content" in report_text)
    kind, after = await call(ns, "info", x="after")
    check("tools work again after report_loop", kind == "ok", after)

    # 3. identical successful calls -> warning injected only where safe; block at 5
    ns, ws = build()
    outs = [await call(ns, "info", x="same") for _ in range(5)]
    check("identical call+result x2: no warning", "loop_warning" not in str(outs[1][1]))
    check("identical x3: loop_warning added to dict[str, object] result", outs[2][0] == "ok" and "loop_warning" in outs[2][1], outs[2][1])
    check("identical x5: result carries the lockout text", "LOOP BREAKER" in str(outs[4][1]), outs[4])
    kind, sixth = await call(ns, "info", x="same")
    check("6th identical call refused without running", kind == "err" and "LOOP BREAKER" in sixth, sixth)
    kind, _x = await call(ns, "fine", i=1)
    check("lockout also covers different tools", kind == "err", _x)

    # 3b. model interleaves the repeated call with unrelated calls (never reaches lockout)
    ns, ws = build()
    sixth_kind = None
    for i in range(6):
        await call(ns, "info", x="same")
        await call(ns, "fine", i=i)
    kind, msg = await call(ns, "info", x="same")
    check("interleaved repeats: that exact call blocked, others still work", kind == "err" and "this exact call is blocked" in msg, msg)
    kind, ok_other = await call(ns, "fine", i=99)
    check("interleaved repeats: other tools unaffected", kind == "ok", ok_other)
    ns, ws = build()
    outs = [await call(ns, "calc", expression="1+1") for _ in range(4)]
    check("dict[str,int|float] tool never gets a foreign key (schema-safe)", all(o[0] == "ok" and "loop_warning" not in str(o[1]) for o in outs), outs[3])
    outs = [await call(ns, "text") for _ in range(4)]
    check("str tool result never modified", all(o[0] == "ok" and "LOOP" not in str(o[1]) for o in outs[:4]) or all("LOOP" not in str(o[1]) for o in outs), outs[3])

    # 4. legit iteration: same call, DIFFERENT results (edit/test cycle) must not trigger
    ns, ws = build()
    outs = [await call(ns, "changing", mode="test") for _ in range(9)]
    check("same args, changing results: no warning/block (9 calls)", all(o[0] == "ok" and "loop_warning" not in o[1] for o in outs), outs[-1])

    # 5. failed run_code-style results count as failures
    ns, ws = build()
    outs = [await call(ns, "run_like", code=f"print({i})") for i in range(3)]
    check("same traceback line x3 with different code -> warning in result", outs[2][0] == "ok" and "loop_warning" in outs[2][1] and "failed 3 times with the same error" in outs[2][1]["loop_warning"], outs[2])
    outs = [await call(ns, "run_like", code=f"print({i})") for i in range(3, 6)]
    check("keeps escalating to breaker", any(o[0] == "err" and "LOOP BREAKER" in o[1] for o in outs), outs[-1])

    # 6. A,B,A,B,A,B cycle with identical results
    ns, ws = build()
    seq = []
    for _ in range(3):
        seq.append(await call(ns, "info", x="A"))
        seq.append(await call(ns, "text", t="B"))
    kind, chk = await call(ns, "loop_check")
    check("ABABAB cycle detected by loop_check", any("cycle of 2" in p for p in chk["patterns_detected"]), chk["patterns_detected"])

    # 7. changing approach clears the alarm (strikes decay)
    ns, ws = build()
    for i in range(3):
        await call(ns, "always_fails", path=f"/p{i}")
    for i in range(4):
        await call(ns, "fine", i=i)
    kind, chk = await call(ns, "loop_check")
    check("healthy calls clear warnings (strikes decay to 0)", chk["warnings_in_a_row"] == 0 and not chk["patterns_detected"] and not chk["tools_suspended"], chk)

    # 8. idle reset after 15 min
    ns, ws = build()
    for i in range(5):
        await call(ns, "always_fails", path=f"/q{i}")
    kind, _msg = await call(ns, "fine", i=1)
    assert kind == "err"
    ns["_loop"].calls[-1]["t"] -= 16 * 60
    kind, after = await call(ns, "fine", i=2)
    check("breaker auto-resets after 15 min idle", kind == "ok", after)

    # 9. disabled via env
    ns, ws = build(env_guard="off")
    outs = [await call(ns, "always_fails", path=f"/z{i}") for i in range(7)]
    check("LOOP_GUARD=off: no warnings or lockout", all("LOOP" not in o[1] for o in outs), outs[-1])
    os.environ["LOOP_GUARD"] = "on"

    # 10. report_loop input validation, exempt tools never counted
    ns, ws = build()
    kind, msg = await call(ns, "report_loop", summary="", root_cause="x", suggestion="y")
    check("report_loop rejects empty fields", kind == "err" and "summary" in msg, msg)
    for _ in range(6):
        await call(ns, "loop_check")
    kind, chk = await call(ns, "loop_check")
    check("loop_check calls themselves are not recorded", chk["recent_calls"] == [], chk["recent_calls"])

    bad = 0
    for ok, label, detail in results:
        print(("PASS " if ok else "FAIL ") + label + (f"   [{detail}]" if (not ok and detail) else ""))
        bad += not ok
    sys.exit(1 if bad else 0)


asyncio.run(main())
