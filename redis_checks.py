"""
redis_checks.py - test engine for the Mini-Redis server (no Streamlit needed).

It does four jobs:
  1. validate_input()  checks a command BEFORE it is sent (is it RESP? valid RESP? declared command? right arguments?)
  2. Server            starts / kills (kill -9) / restarts the real server in a throwaway folder
  3. TESTS             input, functional, concurrency, network, kill/restart and test-code tests
  4. classify()        turns repeated runs into a label: input error, backend bug, network error, flaky, race, durability

Quick command-line use (from the folder that contains the compiled ./lru):
    python redis_checks.py
"""
import os, shlex, shutil, socket, subprocess, sys, tempfile, threading, time
from datetime import datetime

CFG = dict(host="127.0.0.1", port=5000, capacity=100, launch=["./lru"])

# The commands the server declares, and how many arguments each one takes.
COMMANDS = {"SET": 2, "GET": 1, "DELETE": 1}

# What the server should answer (taken from your test file / LRU spec).
EXPECT = dict(ok="OK", missing="not found", unknown="Unknown command",
              set_args="Error: SET requires a value",
              malformed="Error: malformed RESP input\r\n")


def configure(launch, port=5000, capacity=100):
    CFG.update(launch=list(launch), port=port, capacity=capacity)


# ------------------------------------------------------------------ RESP ---
def resp(*args):
    """Encode a command as RESP, e.g. resp("SET","a","1")."""
    out = f"*{len(args)}\r\n"
    for a in args:
        out += f"${len(a.encode())}\r\n{a}\r\n"
    return out.encode()


def parse_resp(data: bytes):
    """Return (parts, error). parts is the list of words, error explains what is wrong."""
    if not data.startswith(b"*"):
        return None, "a command must start with '*' (RESP array)"
    pos = 0

    def line():
        nonlocal pos
        end = data.find(b"\r\n", pos)
        if end == -1:
            raise ValueError("a line is missing its \\r\\n ending")
        piece = data[pos:end]
        pos = end + 2
        return piece

    try:
        n = int(line()[1:])
        if n < 1:
            raise ValueError("array length must be at least 1")
        parts = []
        for i in range(n):
            head = line()
            if not head.startswith(b"$"):
                raise ValueError(f"element {i + 1} must start with '$'")
            size = int(head[1:])
            if size < 0:
                raise ValueError(f"element {i + 1} has a negative length")
            chunk = data[pos:pos + size]
            if len(chunk) != size:
                raise ValueError(f"element {i + 1} is shorter than its declared length {size}")
            pos += size
            if data[pos:pos + 2] != b"\r\n":
                raise ValueError(f"element {i + 1} is not followed by \\r\\n (length mismatch)")
            pos += 2
            parts.append(chunk.decode(errors="replace"))
        if pos != len(data):
            raise ValueError("extra bytes after the last element")
        return parts, None
    except ValueError as e:
        return None, str(e)


def validate_input(text, mode):
    """
    mode 'plain': text like  SET name ali      (the interface encodes it to RESP)
    mode 'raw'  : text like  *3\\r\\n$3\\r\\nSET...  (you write the RESP yourself)
    Returns dict(checks, valid, payload, parts, first_fail).
    """
    checks = []

    def add(layer, ok, msg):
        checks.append(dict(layer=layer, ok=ok, msg=msg))

    layers = ["Input given", "Is RESP", "Valid RESP", "Command declared", "Argument count"]
    payload, parts = None, None

    if mode == "plain":
        words = None
        try:
            words = shlex.split(text)
        except ValueError as e:
            add("Input given", False, f"cannot read it: {e}")
        else:
            add("Input given", bool(words), f"{len(words)} word(s)" if words else "nothing typed")
            words = words or None
        if words:
            payload, parts = resp(*words), words
            add("Is RESP", True, "the interface encoded it as RESP for you")
            add("Valid RESP", True, "encoding is always well formed")
    else:
        raw = text.replace("\\r\\n", "\r\n").replace("\r\n", "\n").replace("\n", "\r\n")
        add("Input given", bool(raw.strip()), "text received" if raw.strip() else "nothing typed")
        if raw.strip():
            payload = raw.encode()
            add("Is RESP", payload.startswith(b"*"),
                "starts with '*'" if payload.startswith(b"*") else "does not start with '*'")
            if payload.startswith(b"*"):
                parts, err = parse_resp(payload)
                add("Valid RESP", err is None, "structure is correct" if err is None else err)

    done = {c["layer"] for c in checks}
    failed = next((c["layer"] for c in checks if c["ok"] is False), None)

    if failed is None and parts:
        name = parts[0]
        declared = name in COMMANDS
        add("Command declared", declared,
            f"{name} is declared" if declared else
            f"'{name}' is not one of {', '.join(COMMANDS)} (names are case-sensitive)")
        if declared:
            want, got = COMMANDS[name], len(parts) - 1
            add("Argument count", want == got, f"{name} takes {want} argument(s), got {got}")

    done = {c["layer"] for c in checks}
    for layer in layers:
        if layer not in done:
            add(layer, None, "skipped (an earlier check failed)")
    checks.sort(key=lambda c: layers.index(c["layer"]))
    failed = next((c["layer"] for c in checks if c["ok"] is False), None)
    return dict(checks=checks, valid=failed is None, payload=payload, parts=parts, first_fail=failed)


def expected_reply(v):
    """What a correct server should answer to INVALID input (None = no rule known)."""
    f = v["first_fail"]
    if f in ("Input given", "Is RESP", "Valid RESP"):
        return EXPECT["malformed"]
    if f == "Command declared":
        return EXPECT["unknown"]
    if f == "Argument count" and v["parts"] and v["parts"][0] == "SET":
        return EXPECT["set_args"]
    return None


# --------------------------------------------------------------- sockets ---
def talk(payload, timeout=2.0):
    """Open a connection, send raw bytes, read ONE reply, close."""
    with socket.create_connection((CFG["host"], CFG["port"]), timeout=timeout) as s:
        s.sendall(payload)
        return s.recv(4096).decode(errors="replace")


def cmd(*args):
    return talk(resp(*args))


def port_open():
    try:
        socket.create_connection((CFG["host"], CFG["port"]), timeout=0.2).close()
        return True
    except OSError:
        return False


def compile_server(project, source):
    """g++ the server next to its source. Returns (ok, compiler_messages)."""
    c = subprocess.run(["g++", "-std=c++17", "-pthread", "-o", "lru", source],
                       cwd=project, capture_output=True, text=True)
    return c.returncode == 0, c.stderr


class Server:
    """Runs the real server in a throwaway folder so data files never leak between runs."""
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="miniredis_")
        self.proc = None
        self.log_path = os.path.join(self.dir, "server.log")   # the server's own output / crash messages
        self._log = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if port_open():
            raise RuntimeError(f"port {CFG['port']} is already in use (is another server still running?)")
        for _ in range(10):
            if self._log is None or self._log.closed:
                self._log = open(self.log_path, "ab")
            self.proc = subprocess.Popen(CFG["launch"], cwd=self.dir,
                                         stdout=self._log, stderr=subprocess.STDOUT)
            for _ in range(30):                      # poll until the port accepts (not a fixed sleep)
                if self.proc.poll() is not None:
                    break
                if port_open():
                    return
                time.sleep(0.05)
            self.kill9()
            time.sleep(1)
        raise RuntimeError("server would not start")

    def kill9(self):                                 # simulates a crash / power cut
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def restart_after_crash(self):
        self.kill9()
        self.start()

    def tail_log(self, n=600):
        try:
            if self._log and not self._log.closed:
                self._log.flush()
            with open(self.log_path, "rb") as f:
                return f.read()[-n:].decode(errors="replace")
        except OSError:
            return ""

    def cleanup(self):
        self.kill9()
        if self._log and not self._log.closed:
            self._log.close()
        shutil.rmtree(self.dir, ignore_errors=True)


# ----------------------------------------------------------------- tests ---
# Every test returns (input_description, expected, actual).
# EXPECTED comes from the LRU/RESP spec, never from the server's own output.
TESTS = []


def test(name, category):
    def deco(fn):
        TESTS.append(dict(name=name, fn=fn, category=category))
        return fn
    return deco


# ---- input errors: bad input must be rejected politely, not crash the server
@test("unknown_command", "input")
def _(srv):
    return "FOO bar", EXPECT["unknown"], cmd("FOO", "bar")


@test("wrong_arg_count", "input")
def _(srv):
    return "SET onlykey", EXPECT["set_args"], cmd("SET", "onlykey")


@test("not_resp_at_all", "input")
def _(srv):
    return "hello world (not RESP)", EXPECT["malformed"], talk(b"hello world\r\n")


# ---- functional: valid input, correct answers
@test("set_get", "functional")
def _(srv):
    cmd("SET", "name", "ali")
    return "SET name ali; GET name", "ali", cmd("GET", "name")


@test("delete", "functional")
def _(srv):
    cmd("SET", "k", "v")
    cmd("DELETE", "k")
    return "SET k v; DELETE k; GET k", EXPECT["missing"], cmd("GET", "k")


@test("lru_eviction", "functional")
def _(srv):
    cap = CFG["capacity"]
    for i in range(cap + 1):
        cmd("SET", f"k{i}", str(i))
    return f"SET k0..k{cap}; GET k0", EXPECT["missing"], cmd("GET", "k0")


@test("lru_get_refreshes", "functional")
def _(srv):
    cap = CFG["capacity"]
    for i in range(cap):
        cmd("SET", f"k{i}", str(i))
    cmd("GET", "k0")                                 # k0 is now most recently used
    cmd("SET", "extra", "x")                         # one eviction -> must be k1, not k0
    return "fill; GET k0; SET extra; GET k0", "0", cmd("GET", "k0")


# ---- concurrency: does the locking work?
@test("concurrent_sets", "concurrency")
def _(srv):
    per = max(1, CFG["capacity"] // 5)
    errors = []

    def worker(n):
        try:
            for i in range(per):
                cmd("SET", f"t{n}_{i}", f"{n}-{i}")
        except Exception as e:
            errors.append(repr(e))

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    bad = [f"t{n}_{i}" for n in range(5) for i in range(per) if cmd("GET", f"t{n}_{i}") != f"{n}-{i}"]
    return f"5 threads x {per} SETs (own sockets), GET all", [], bad + errors


@test("concurrent_same_key", "concurrency")
def _(srv):
    values = {f"v{n}" for n in range(8)}
    errors = []

    def worker(n):
        try:
            for _ in range(25):
                cmd("SET", "hot", f"v{n}")
        except Exception as e:
            errors.append(repr(e))

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    final = cmd("GET", "hot")
    ok = "one of the written values"
    return "8 threads SET the same key 25 times", ok, (ok if final in values and not errors else f"{final} {errors}")


# ---- network: broken connections must not hurt the server
@test("net_outage_and_recovery", "network")
def _(srv):
    srv.kill9()                                      # the server disappears
    try:
        cmd("GET", "x")
        seen = "got a reply from a dead server"
    except OSError:
        seen = "connection refused"
    srv.start()                                      # it comes back
    cmd("SET", "after", "back")
    return ("kill server; GET (expect refusal); restart; SET+GET",
            ["connection refused", "back"], [seen, cmd("GET", "after")])


@test("net_half_request_then_hangup", "network")
def _(srv):
    s = socket.create_connection((CFG["host"], CFG["port"]), timeout=2)
    s.sendall(b"*3\r\n$3\r\nSET\r\n$1\r\n")           # incomplete request
    s.close()
    time.sleep(0.2)
    cmd("SET", "after", "ok")
    return "half a request then disconnect; then SET+GET", "ok", cmd("GET", "after")


@test("net_fragmented_request", "network")
def _(srv):
    payload = resp("SET", "frag", "yes")
    with socket.create_connection((CFG["host"], CFG["port"]), timeout=3) as s:
        for i in range(len(payload)):                # TCP may split a request into pieces
            s.sendall(payload[i:i + 1])
            time.sleep(0.01)
        reply = s.recv(4096).decode(errors="replace")
    return "SET sent one byte at a time", EXPECT["ok"], reply


@test("net_clients_hang_up_early", "network")
def _(srv):
    for i in range(20):
        s = socket.create_connection((CFG["host"], CFG["port"]), timeout=2)
        s.sendall(resp("SET", f"d{i}", "v"))
        s.close()                                    # never reads the reply
    time.sleep(0.3)
    cmd("SET", "alive", "yes")
    return "20 clients send SET then hang up; then SET+GET", "yes", cmd("GET", "alive")


# ---- kill / restart: is data retained?
@test("persist_kill9", "kill")
def _(srv):
    cmd("SET", "saved", "yes")
    srv.restart_after_crash()
    return "SET saved yes; kill -9; restart; GET saved", "yes", cmd("GET", "saved")


@test("persist_snapshot", "kill")
def _(srv):                                          # 60 ops crosses the 50-op snapshot boundary
    for i in range(60):
        cmd("SET", f"p{i}", str(i))
    srv.restart_after_crash()
    return ("SET p0..p59; kill -9; restart; GET p0,p49,p59",
            ["0", "49", "59"], [cmd("GET", "p0"), cmd("GET", "p49"), cmd("GET", "p59")])


@test("persist_kill_during_writes", "kill")
def _(srv):
    acked, stop = [], threading.Event()
    limit = max(5, CFG["capacity"] - 5)              # stay under capacity so nothing is evicted

    def writer():
        i = 0
        while not stop.is_set() and i < limit:
            try:
                if cmd("SET", f"w{i}", str(i)) == EXPECT["ok"]:
                    acked.append(i)
            except OSError:
                return
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    for _ in range(200):                             # kill while writes are still arriving
        if len(acked) >= limit // 2:
            break
        time.sleep(0.01)
    srv.kill9()
    stop.set()
    t.join()
    srv.start()
    lost = [f"w{i}" for i in list(acked) if cmd("GET", f"w{i}") != str(i)]
    return "write keys; kill -9 mid-stream; restart; GET every acknowledged key", [], lost


# ---- deliberately bad TEST CODE (shows what a flaky test looks like)
@test("SEEDED_shared_socket", "test-code")
def _(srv):
    s = socket.create_connection((CFG["host"], CFG["port"]), timeout=2)
    bad = []

    def worker(n):
        for i in range(30):
            try:
                s.sendall(resp("SET", f"s{n}", f"{n}"))
                if s.recv(100).decode() != "OK":     # may read the OTHER thread's reply
                    bad.append((n, i))
            except OSError:
                bad.append((n, i))
                return

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    s.close()
    return "2 threads sharing ONE socket", [], bad


CATEGORIES = ["input", "functional", "concurrency", "network", "kill", "test-code"]


# --------------------------------------------------------------- running ---
def run_once(meta, run_no, inject_outage=False):
    srv = Server()
    row = dict(test=meta["name"], category=meta["category"], run=run_no, input="", expected="",
               actual="", status="", error="", server_log="", timestamp=datetime.now().isoformat(timespec="seconds"))
    try:
        srv.start()
        if inject_outage:
            srv.kill9()                              # the service dies before the test can talk to it
        inp, expected, actual = meta["fn"](srv)
        row.update(input=inp, expected=str(expected), actual=str(actual)[:300],
                   status="pass" if expected == actual else "fail")
    except (OSError, RuntimeError) as e:
        crashed = srv.proc is not None and srv.proc.poll() is not None and not inject_outage
        if crashed:                                  # the server itself died -> that is a backend bug
            row.update(status="fail", error=f"server process died (exit code {srv.proc.returncode}): {e!r}")
        else:                                        # we could not reach it -> network / service problem
            row.update(status="not_executed", error=repr(e))
    except Exception as e:
        row.update(status="fail", error=repr(e))
    finally:
        if row["status"] != "pass":                  # keep the server's own messages as evidence
            row["server_log"] = srv.tail_log()
            code = srv.proc.returncode if srv.proc is not None else None
            if code not in (None, 0, -9):            # -9 is our own kill; -11 means a segmentation fault
                row["server_log"] += f"\n[server exited with code {code}]"
        srv.cleanup()
    return row


def classify(category, statuses):
    """Look at ALL runs of one test. Returns (kind, label)."""
    n = len(statuses)
    p, f, ne = statuses.count("pass"), statuses.count("fail"), statuses.count("not_executed")
    if ne == n:
        return "network", "NETWORK ERROR (service unreachable, test could not run)"
    if category == "input":
        if p == n:
            return "input", "INPUT ERROR handled correctly (bad input rejected)"
        return "backend", "BACKEND BUG (server mishandles bad input)"
    if f + ne == 0:
        return "pass", "pass"
    sometimes = (f + ne) < n
    if category == "test-code":
        return "test-code", ("FLAKY TEST CODE (the test is wrong, not the server)" if sometimes
                             else "TEST CODE BUG (always fails)")
    if category == "concurrency":
        return "race", ("RACE CONDITION (fails sometimes)" if sometimes else "CONCURRENCY BUG (always fails)")
    if category == "kill":
        return "durability", ("DURABILITY BUG (data lost sometimes after kill -9)" if sometimes
                              else "DURABILITY BUG (data lost after kill -9)")
    if category == "network":
        return "network", ("NETWORK HANDLING BUG (fails sometimes)" if sometimes
                           else "NETWORK HANDLING BUG (server breaks on bad connections)")
    return ("flaky", "FLAKY (valid input, fails sometimes)") if sometimes else \
           ("backend", "BACKEND BUG (valid input, always fails)")


def run_suite(metas, runs=3, inject_outage=False, progress=None):
    rows, total, done = [], len(metas) * runs, 0
    inject_run = min(3, runs)
    for meta in metas:
        for r in range(1, runs + 1):
            inject = inject_outage and meta["name"] == "set_get" and r == inject_run
            rows.append(run_once(meta, r, inject))
            done += 1
            if progress:
                progress(done / total, f"{meta['name']} (run {r}/{runs})")
    return rows


def summarize(rows):
    out = []
    for meta in {r["test"]: r["category"] for r in rows}.items():
        name, category = meta
        st = [r["status"] for r in rows if r["test"] == name]
        kind, label = classify(category, st)
        out.append(dict(test=name, category=category, passed=st.count("pass"), failed=st.count("fail"),
                        not_executed=st.count("not_executed"), kind=kind, result=label))
    return out


if __name__ == "__main__":
    metas = [m for m in TESTS if m["category"] != "test-code" or "--seed-flaky" in sys.argv]
    for s in summarize(run_suite(metas, runs=3)):
        print("%-30s %-12s %d/%d/%d  %s" % (s["test"], s["category"], s["passed"], s["failed"],
                                          s["not_executed"], s["result"]))
