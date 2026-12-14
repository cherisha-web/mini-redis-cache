"""
Mini-Redis Test Assistant (Streamlit)
pip install streamlit pandas google-genai
export GEMINI_API_KEY="paste-your-key-here"
python -m streamlit run mini_redis_ui.py
Key:    set the GEMINI_API_KEY environment variable (never paste it into code)
"""
import json, os, re, shutil, subprocess, sys, difflib
from pathlib import Path

import pandas as pd
import streamlit as st

MODEL = "gemini-2.5-flash"
ss = st.session_state
for key, default in [("report", None), ("review", None), ("decisions", {}), ("notes", {})]:
    ss.setdefault(key, default)

st.set_page_config(page_title="Mini-Redis Test Assistant", layout="wide")
st.title("Mini-Redis Test Assistant")

# ------------------------------------------------------------- sidebar ---
with st.sidebar:
    st.header("Project")
    project = st.text_input("Project folder", value=str(Path(__file__).resolve().parent))
    server_name = st.text_input("Server source file", "lru_server.cpp")
    harness_name = st.text_input("Test file", "mini_redis_tests.py")
    flags = st.multiselect("Test options", ["--seed-flaky", "--kill-mid"])
    st.caption("Your server code and test results are sent to the Anthropic API when you "
               "press 'Ask AI'. Check your company allows this, and keep secrets out of the code.")

proj = Path(project)
server_path = proj / server_name


# ------------------------------------------------------------- helpers ---
def read_source():
    return server_path.read_text(encoding="utf-8")


def numbered(src, start=1, end=None):
    lines = src.splitlines()
    end = end or len(lines)
    return "\n".join(f"{n:4d} | {lines[n - 1]}" for n in range(max(start, 1), min(end, len(lines)) + 1))


def run_pipeline():
    """Compile the server, run the test file, collect results."""
    results = proj / "results.csv"
    if results.exists():
        results.unlink()                          # avoid showing stale results
    comp = subprocess.run(["g++", "-std=c++17", "-pthread", "-o", "lru", server_name],
                          cwd=proj, capture_output=True, text=True)
    if comp.returncode != 0:
        return dict(compile_error=comp.stderr, stdout="", df=None)
    try:
        run = subprocess.run([sys.executable, harness_name, *flags], cwd=proj,
                             capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return dict(compile_error="The test run took longer than 15 minutes and was stopped.",
                    stdout="", df=None)
    df = pd.read_csv(results).fillna("") if results.exists() else None
    return dict(compile_error=None, stdout=run.stdout + run.stderr, df=df)


def summarize(df):
    summary = (df.groupby("test", sort=False)["status"].value_counts()
                 .unstack(fill_value=0))
    for col in ["pass", "fail", "not_executed"]:
        if col not in summary:
            summary[col] = 0
    return summary[["pass", "fail", "not_executed"]]


def failure_text(rep):
    if rep["compile_error"]:
        return "COMPILE ERROR:\n" + rep["compile_error"][-4000:]
    df = rep["df"]
    parts = ["HARNESS OUTPUT:\n" + rep["stdout"][-3000:]]
    for name, g in df[df["status"] != "pass"].groupby("test", sort=False):
        r = g.iloc[0]
        parts.append(f"TEST {name}: {len(g)} bad run(s) of {len(df[df['test'] == name])}; "
                     f"input={r['input']!r}; expected={r['expected']!r}; "
                     f"actual={r['actual']!r}; error={r['error']!r}")
    return "\n".join(parts)


def ask_ai(source, report_text):
    from google import genai
    client = genai.Client()                      # reads GEMINI_API_KEY
    prompt = f"""You are reviewing a C++ Mini-Redis server (an LRU cache) after its tests ran.

SERVER CODE (line numbers added for reference only):
{numbered(source)}

TEST REPORT:
{report_text}

Explain each distinct problem to a beginner in plain words. Reply with ONLY JSON, no markdown:
{{"summary": "one or two sentences",
  "findings": [{{"title": "short title",
                 "test": "failing test name or 'compile'",
                 "cause_in": "server" | "test" | "unclear",
                 "explanation": "what is wrong and why the test failed",
                 "line_start": 0, "line_end": 0,
                 "old_code": "exact text from the server file, WITHOUT line numbers, that appears exactly once",
                 "new_code": "the replacement"}}]}}

Rules: only propose a code change when cause_in is "server" and you are confident; otherwise leave
old_code and new_code empty. Keep each change as small as possible. Never invent problems."""
    resp = client.models.generate_content(model=MODEL, contents=prompt)
    text = resp.text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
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


# ---------------------------------------------------------------- page ---
if not server_path.exists():
    st.error(f"Cannot find {server_path}. Check the project folder and file name in the sidebar.")
    st.stop()

if st.button("1. Compile and run tests", type="primary"):
    with st.spinner("Compiling and running the tests (this can take a few minutes)..."):
        ss.report = run_pipeline()
    ss.review, ss.decisions, ss.notes = None, {}, {}

tab_results, tab_code, tab_review = st.tabs(["Test results", "Backend code", "AI review and fixes"])

with tab_code:
    st.caption(f"{server_name} (current version on disk)")
    st.code(numbered(read_source()), language=None)

rep = ss.report
with tab_results:
    if rep is None:
        st.info("Press 'Compile and run tests' to start.")
    elif rep["compile_error"]:
        st.error("The server did not compile (or the run was stopped).")
        st.code(rep["compile_error"], language=None)
    elif rep["df"] is None:
        st.error("The tests ran but produced no results.csv.")
        st.code(rep["stdout"], language=None)
    else:
        summary = summarize(rep["df"])
        st.dataframe(summary.style.apply(
            lambda row: ["background-color: #f8d7da" if (row["fail"] or row["not_executed"]) else ""] * len(row),
            axis=1), use_container_width=True)
        with st.expander("Full test output"):
            st.code(rep["stdout"], language=None)

has_problem = bool(rep) and (bool(rep["compile_error"]) or
                             (rep["df"] is not None and (rep["df"]["status"] != "pass").any()))

with tab_review:
    if rep is None:
        st.info("Run the tests first.")
    elif not has_problem:
        st.success("All tests passed. Nothing to review.")
    else:
        if st.button("2. Ask AI to explain the problems"):
            if not os.environ.get("GEMINI_API_KEY"):
                st.error("GEMINI_API_KEY is not set. Set it and restart the terminal.")
            else:
                with st.spinner("AI is reading the code and the test report..."):
                    try:
                        ss.review = ask_ai(read_source(), failure_text(rep))
                        ss.decisions, ss.notes = {}, {}
                    except Exception as e:
                        st.error(f"AI request failed: {e}")

        review = ss.review
        if review:
            st.write(review.get("summary", ""))
            source = read_source()
            for i, f in enumerate(review.get("findings", [])):
                with st.container(border=True):
                    st.subheader(f"{i + 1}. {f.get('title', 'Problem')}")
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
                            c1, c2, _ = st.columns([1, 1, 4])
                            if c1.button("Apply fix", key=f"apply{i}"):
                                ok, note = apply_fix(f)
                                ss.decisions[i], ss.notes[i] = ("applied" if ok else None), note
                                st.rerun()
                            if c2.button("Skip", key=f"skip{i}"):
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
