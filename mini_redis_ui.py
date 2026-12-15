"""
Mini-Redis Test Assistant (Streamlit)

Put this file, redis_checks.py and lru_server.cpp in one folder, then run:
    python -m streamlit run mini_redis_ui.py

Needs:  python -m pip install streamlit pandas google-genai
Key:    set the GEMINI_API_KEY environment variable (only the "Ask AI" button needs it)
Run it on Linux / WSL / Codespaces (the server uses Linux socket headers).
"""
import difflib, html, json, os, re, shutil
from pathlib import Path

import pandas as pd
import streamlit as st

import redis_checks as rc

MODEL = "gemini-3.5-flash-lite"
ss = st.session_state
for key, default in [("srv", None), ("rows", None), ("compile_error", None),
                     ("review", None), ("decisions", {}), ("notes", {})]:
    ss.setdefault(key, default)

st.set_page_config(page_title="Mini-Redis Test Assistant", layout="wide")
st.title("Mini-Redis Test Assistant")

KIND_NAMES = {"pass": "Passed", "input": "Bad input rejected correctly", "backend": "Backend bugs",
              "flaky": "Flaky (server)", "race": "Race conditions", "durability": "Durability bugs",
              "network": "Network problems", "test-code": "Flaky / bad test code"}

# ------------------------------------------------------------- sidebar ---
with st.sidebar:
    st.header("Project")
    project = st.text_input("Project folder", value=str(Path(__file__).resolve().parent))
    server_name = st.text_input("Server source file", "lru_server.cpp")
    port = st.number_input("Server port", value=5000, step=1)
    capacity = st.number_input("Cache capacity (LRUCache(N) in the server)", value=100, step=1)
    st.header("Tests")
    runs = st.slider("Runs per test (each in a fresh server)", 1, 10, 3)
    cats = st.multiselect("Test groups", rc.CATEGORIES, default=[c for c in rc.CATEGORIES if c != "test-code"],
                          help="test-code is a deliberately bad test (two threads share one socket) "
                               "that shows what flaky TEST code looks like.")
    inject = st.checkbox("Simulate a network outage before one run")
    st.caption("Your server code and test results are sent to the Gemini API when you "
               "press 'Ask AI'. Check your company allows this, and keep secrets out of the code.")

proj = Path(project)
server_path = proj / server_name
rc.configure([str(proj / "lru")], port=int(port), capacity=int(capacity))


# ------------------------------------------------------------- helpers ---
def read_source():
    return server_path.read_text(encoding="utf-8")


def numbered(src, start=1, end=None):
    lines = src.splitlines()
    end = end or len(lines)
    return "\n".join(f"{n:4d} | {lines[n - 1]}" for n in range(max(start, 1), min(end, len(lines)) + 1))


def failure_text(summary, df):
    if ss.compile_error:
        return "COMPILE ERROR:\n" + ss.compile_error[-4000:]
    lines = ["TEST SUMMARY (test | group | pass/fail/not_executed | label):"]
    for s in summary:
        if s["kind"] not in ("pass", "input"):
            lines.append(f"{s['test']} | {s['category']} | {s['passed']}/{s['failed']}/{s['not_executed']} | {s['result']}")
    bad = df[df["status"] != "pass"]
    for name, g in bad.groupby("test", sort=False):
        r = g.iloc[0]
        lines.append(f"DETAIL {name}: input={r['input']!r}; expected={r['expected']!r}; "
                     f"actual={r['actual']!r}; error={r['error']!r}")
    return "\n".join(lines)


def ask_ai(source, report_text):
    from google import genai
    client = genai.Client()                      # reads GEMINI_API_KEY
    prompt = f"""You are reviewing a C++ Mini-Redis server (an LRU cache with RESP input, a mutex, and
append-only-file persistence) after its tests ran.

SERVER CODE (line numbers added for reference only):
{numbered(source)}

TEST REPORT:
{report_text}

Explain each distinct problem to a beginner in plain words. Reply with ONLY JSON, no markdown:
{{"summary": "one or two sentences",
  "findings": [{{"title": "short title",
                 "severity": "Critical" | "High" | "Medium" | "Low",
                 "confidence": "High" | "Medium" | "Low",
                 "problem_summary": "the problem in 1-2 short lines a non-technical manager can understand",
                 "fix_summary": "the recommended fix in 1-2 short lines a non-technical manager can understand",
                 "test": "failing test name or 'compile'",
                 "cause_in": "server" | "test" | "unclear",
                 "explanation": "what is wrong and why the test failed",
                 "line_start": 0, "line_end": 0,
                 "old_code": "exact text from the server file, WITHOUT line numbers, that appears exactly once",
                 "new_code": "the replacement"}}]}}

Rules: only propose a code change when cause_in is "server" and you are confident; otherwise leave
old_code and new_code empty. Tests in the group 'test-code' are bugs in the TEST, not the server.
Network problems where the service was unreachable are not code bugs. Keep each change as small as
possible. Never invent problems.
Severity is the real-world impact: Critical = crash, data loss or security hole; High = a core feature
is wrong; Medium = wrong only in edge cases; Low = minor. Confidence is how sure you are that BOTH the
diagnosis and the fix are correct; use Low when you cannot see enough of the code or the cause may be
in the test."""
    resp = client.models.generate_content(model=MODEL, contents=prompt)
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", resp.text.strip())
    return json.loads(text)


def locate(source, finding):
    """Find the lines of old_code in the CURRENT file (more reliable than the AI's line numbers)."""
    old = finding.get("old_code", "")
    if old and old in source:
        start = source.count("\n", 0, source.index(old)) + 1
        return start, start + old.count("\n")
    return finding.get("line_start") or 0, finding.get("line_end") or 0


def apply_fix(finding):
    source = read_source()
    old, new = finding["old_code"], finding["new_code"]
    if source.count(old) != 1:
        return False, "The code to replace was not found exactly once (it may already be changed)."
    backup = server_path.with_name(server_path.name + ".bak")
    if not backup.exists():
        shutil.copy(server_path, backup)          # keep the original untouched
    server_path.write_text(source.replace(old, new), encoding="utf-8")
    return True, f"Applied. The original is saved as {backup.name}. Re-run the tests to check."


SEV_RANK = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
SEV_COLORS = {"Critical": "#f5a3a3", "High": "#f8c291", "Medium": "#fbe9a0", "Low": "#bfe3c0"}
CONF_COLORS = {"High": "#a9c7f0", "Medium": "#d3e0f5", "Low": "#eceff1"}


def norm(value):
    return (value or "Unknown").strip().capitalize()


def badge(label, value, colors):
    bg = colors.get(value, "#e0e0e0")
    return (f"<span style='background:{bg};color:#000;padding:4px 12px;border-radius:12px;"
            f"font-weight:700'>{label}: {html.escape(value)}</span>")


def color_cells(col):
    table = SEV_COLORS if col.name == "Severity" else CONF_COLORS
    return [f"background-color: {table.get(v, '#e0e0e0')}; color: black; font-weight: bold" for v in col]


# ---------------------------------------------------------------- page ---
if not server_path.exists():
    st.error(f"Cannot find {server_path}. Check the project folder and file name in the sidebar.")
    st.stop()

tab_try, tab_tests, tab_code, tab_ai = st.tabs(
    ["Try a command", "Run tests", "Backend code", "AI review and fixes"])

# ---------------------------------------------------- 1. try a command ---
with tab_try:
    c1, c2, c3, c4 = st.columns(4)
    note = None
    if c1.button("Compile"):
        ok, msg = rc.compile_server(proj, server_name)
        note = ("success", "Compiled.") if ok else ("error", msg)
    if c2.button("Start server"):
        try:
            ss.srv = ss.srv or rc.Server()
            ss.srv.start()
            note = ("success", "Server started.")
        except (RuntimeError, OSError) as e:
            note = ("error", f"Could not start: {e}. Compile first?")
    if c3.button("Kill -9 (crash)"):
        if ss.srv:
            ss.srv.kill9()
        note = ("warning", "Server killed. Commands will now fail with a network error.")
    if c4.button("Restart after crash"):
        try:
            ss.srv = ss.srv or rc.Server()
            ss.srv.restart_after_crash()
            note = ("success", "Restarted. SET something, kill, restart, then GET it to check it was kept.")
        except (RuntimeError, OSError) as e:
            note = ("error", f"Could not restart: {e}")
    if note:
        getattr(st, note[0])(note[1])
    st.markdown(f"**Server:** {'running' if ss.srv and ss.srv.alive() else 'stopped'}")

    mode_label = st.radio("Input type", ["Plain command", "Raw RESP"], horizontal=True)
    mode = "plain" if mode_label == "Plain command" else "raw"
    example = "SET name ali" if mode == "plain" else r"*3\r\n$3\r\nSET\r\n$4\r\nname\r\n$3\r\nali\r\n"
    text = st.text_input("Command", value=example, key=f"cmd_{mode}",
                         help="Plain: SET name ali.  Raw: type \\r\\n where line endings go.")
    v = rc.validate_input(text, mode)
    for c in v["checks"]:
        icon = {True: "✅", False: "❌", None: "⏭️"}[c["ok"]]
        st.write(f"{icon} **{c['layer']}:** {c['msg']}")
    send_anyway = st.checkbox("Send even if invalid (tests how the server rejects bad input)")

    if st.button("Send", type="primary"):
        if v["payload"] is None:
            st.error("Nothing to send.")
        elif not v["valid"] and not send_anyway:
            st.error(f"INPUT ERROR caught before sending (failed at: {v['first_fail']}).")
        else:
            try:
                reply = rc.talk(v["payload"])
            except OSError as e:
                st.error(f"NETWORK ERROR: could not reach the server ({e}). Is it running?")
            else:
                st.write("Sent:")
                st.code(repr(v["payload"]), language=None)
                st.write("Server replied:")
                st.code(repr(reply), language=None)
                if v["valid"]:
                    st.success("Valid input. The server answered.")
                else:
                    want = rc.expected_reply(v)
                    if want is None:
                        st.info("No rule known for what the server should answer to this input.")
                    elif reply == want:
                        st.success("INPUT ERROR handled correctly: the server rejected the bad input.")
                    else:
                        st.error(f"BACKEND BUG: a correct server answers {want!r} to this input.")

# ------------------------------------------------------- 2. run tests ---
summary, df = None, None
with tab_tests:
    metas = [m for m in rc.TESTS if m["category"] in cats]
    st.caption(f"{len(metas)} tests x {runs} runs. Each run starts a fresh server, so results never leak between runs.")
    if st.button("Compile and run selected tests", type="primary"):
        if ss.srv:
            ss.srv.kill9()                         # free the port for the tests
        ok, msg = rc.compile_server(proj, server_name)
        ss.compile_error = None if ok else msg
        ss.rows = None
        if ok:
            bar = st.progress(0.0, "starting")
            ss.rows = rc.run_suite(metas, runs, inject, lambda f, t: bar.progress(f, t))
            bar.empty()
        ss.review, ss.decisions, ss.notes = None, {}, {}

    if ss.compile_error:
        st.error("The server did not compile.")
        st.code(ss.compile_error, language=None)
    elif ss.rows:
        summary = rc.summarize(ss.rows)
        df = pd.DataFrame(ss.rows)
        counts = pd.Series([s["kind"] for s in summary]).value_counts()
        shown = [k for k in KIND_NAMES if counts.get(k, 0)]
        for col, k in zip(st.columns(max(len(shown), 1)), shown):
            col.metric(KIND_NAMES[k], int(counts[k]))

        table = pd.DataFrame(summary).rename(columns={"passed": "pass", "failed": "fail",
                                                      "not_executed": "not executed", "kind": "type"})

        def shade(row):
            color = "#d4edda" if row["type"] in ("pass", "input") else "#f8d7da"
            return [f"background-color: {color}; color: black"] * len(row)

        st.dataframe(table.style.apply(shade, axis=1))
        bad = df[df["status"] != "pass"][["test", "run", "input", "expected", "actual", "error"]]
        if not bad.empty:
            with st.expander(f"Failing runs ({len(bad)})", expanded=True):
                st.dataframe(bad)
        with st.expander("Every run"):
            st.dataframe(df)
    else:
        st.info("Press the button to start.")

# -------------------------------------------------------- 3. the code ---
with tab_code:
    st.caption(f"{server_name} (current version on disk)")
    st.code(numbered(read_source()), language=None)

# ---------------------------------------------------------- 4. AI tab ---
with tab_ai:
    has_problem = bool(ss.compile_error) or bool(summary and any(s["kind"] not in ("pass", "input") for s in summary))
    if not ss.compile_error and not summary:
        st.info("Run the tests first.")
    elif not has_problem:
        st.success("Nothing to review: every test passed or rejected bad input correctly.")
    else:
        if st.button("Ask AI to explain the problems"):
            if not os.environ.get("GEMINI_API_KEY"):
                st.error("GEMINI_API_KEY is not set. Set it and restart the terminal.")
            else:
                with st.spinner("AI is reading the code and the test report..."):
                    try:
                        ss.review = ask_ai(read_source(), failure_text(summary or [], df if df is not None else pd.DataFrame(columns=["test", "status"])))
                        ss.decisions, ss.notes = {}, {}
                    except Exception as e:
                        st.error(f"AI request failed: {e}")

        review = ss.review
        if review:
            st.write(review.get("summary", ""))
            source = read_source()
            findings = review.get("findings", [])
            order = sorted(range(len(findings)), key=lambda i: SEV_RANK.get(norm(findings[i].get("severity")), 9))

            # Decision view: only severity and confidence are colored
            if findings:
                overview = pd.DataFrame([{"#": i + 1, "Problem": findings[i].get("title", ""),
                                          "Severity": norm(findings[i].get("severity")),
                                          "Confidence": norm(findings[i].get("confidence"))} for i in order])
                st.dataframe(overview.style.apply(color_cells, subset=["Severity", "Confidence"]),
                             hide_index=True)

            for i in order:
                f = findings[i]
                sev, conf = norm(f.get("severity")), norm(f.get("confidence"))
                with st.container(border=True):
                    st.subheader(f"{i + 1}. {f.get('title', 'Problem')}")
                    st.markdown(badge("Severity", sev, SEV_COLORS) + "&nbsp;&nbsp;" +
                                badge("Confidence", conf, CONF_COLORS), unsafe_allow_html=True)
                    st.write(f"**Problem:** {f.get('problem_summary') or f.get('explanation', '')}")
                    st.write(f"**Recommended fix:** {f.get('fix_summary') or 'See technical details.'}")

                    with st.expander("Technical details and actions"):
                        st.caption(f"Test: {f.get('test')} | Cause found in: {f.get('cause_in')}")
                        st.write(f.get("explanation", ""))

                        start, end = locate(source, f)
                        if start:
                            st.markdown(f"**Where:** lines {start} to {end}")
                            st.code(numbered(source, max(start - 3, 1), end + 3), language=None)

                        old, new = f.get("old_code", ""), f.get("new_code", "")
                        if f.get("cause_in") == "server" and old and new:
                            diff = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                                                  "current", "proposed", lineterm=""))
                            st.markdown("**Proposed change:**")
                            st.code(diff, language="diff")
                            decision = ss.decisions.get(i)
                            if decision is None:
                                a, b, _ = st.columns([1, 1, 4])
                                if a.button("Apply fix", key=f"apply{i}"):
                                    ok, msg = apply_fix(f)
                                    ss.decisions[i], ss.notes[i] = ("applied" if ok else None), msg
                                    st.rerun()
                                if b.button("Skip", key=f"skip{i}"):
                                    ss.decisions[i] = "skipped"
                                    st.rerun()
                                if ss.notes.get(i):
                                    st.warning(ss.notes[i])
                            elif decision == "applied":
                                st.success(ss.notes.get(i, "Applied."))
                            else:
                                st.info("Skipped. No changes made.")
                        else:
                            st.info("No code change proposed (the problem is not clearly in the server code).")
