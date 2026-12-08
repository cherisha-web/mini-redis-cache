"""
Test + analysis harness for the Mini-Redis server.

Usage:
    g++ -std=c++17 -pthread -o lru lru_server.cpp
    python3 mini_redis_tests.py                 # normal run
    python3 mini_redis_tests.py --seed-flaky    # adds a deliberately flaky TEST (shared socket)
    python3 mini_redis_tests.py --kill-mid      # kills the server before one run -> "not_executed"
"""
import csv, os, shutil, socket, subprocess, sys, tempfile, threading, time
from collections import defaultdict
from datetime import datetime

BIN = os.path.abspath("./lru")
HOST, PORT = "127.0.0.1", 5000
RUNS = 5                       # each test is repeated this many times, each in a FRESH server
CAPACITY = 100                 # must match LRUCache(100) in the server


# ---------------------------------------------------------------- helpers ---
def resp(*args):
    """Encode a command as RESP, e.g. resp("SET","a","1") -> *3\r\n$3\r\nSET..."""
    out = f"*{len(args)}\r\n"
    for a in args:
        out += f"${len(a.encode())}\r\n{a}\r\n"
    return out.encode()


def talk(payload, timeout=2.0):
    """Open a connection, send raw bytes, read ONE reply, close. Returns str."""
    with socket.create_connection((HOST, PORT), timeout=timeout) as s:
        s.sendall(payload)
        return s.recv(4096).decode(errors="replace")


def cmd(*args):
    return talk(resp(*args))


class Server:
    """Starts/kills the real server in a throwaway folder so data.txt/log.aof never leak between runs."""
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="miniredis_")
        self.proc = None

    def start(self):
        for _ in range(60):                         # retry: bind can fail briefly after a restart
            self.proc = subprocess.Popen([BIN], cwd=self.dir,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(30):                     # poll until the port accepts (NOT a fixed sleep)
                if self.proc.poll() is not None:
                    break
                try:
                    socket.create_connection((HOST, PORT), timeout=0.2).close()
                    return
                except OSError:
                    time.sleep(0.05)
            time.sleep(1)
        raise RuntimeError("server would not start")

    def kill9(self):                                # simulates a crash / power cut
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def restart_after_crash(self):
        self.kill9()
        self.start()

    def cleanup(self):
        self.kill9()
        shutil.rmtree(self.dir, ignore_errors=True)


# ------------------------------------------------------------------ tests ---
# Every test returns (input_description, expected, actual).
# The EXPECTED value comes from the spec of an LRU cache, never from the server's own output.

def t_set_get(srv):
    cmd("SET", "name", "ali")
    return "SET name ali; GET name", "ali", cmd("GET", "name")

def t_delete(srv):
    cmd("SET", "k", "v")
    cmd("DELETE", "k")
    return "SET k v; DELETE k; GET k", "not found", cmd("GET", "k")

def t_lru_eviction(srv):
    for i in range(CAPACITY + 1):                   # 101 keys into a cache of 100
        cmd("SET", f"k{i}", str(i))
    return "SET k0..k100; GET k0", "not found", cmd("GET", "k0")   # oldest must be evicted

def t_lru_get_refreshes(srv):
    for i in range(CAPACITY):
        cmd("SET", f"k{i}", str(i))
    cmd("GET", "k0")                                # k0 is now most-recently-used
    cmd("SET", "extra", "x")                        # forces ONE eviction -> must be k1, not k0
    return "fill 100; GET k0; SET extra; GET k0", "0", cmd("GET", "k0")

def t_persist_kill9(srv):
    cmd("SET", "saved", "yes")
    srv.restart_after_crash()
    return "SET saved yes; kill -9; restart; GET saved", "yes", cmd("GET", "saved")

def t_persist_snapshot(srv):                        # 60 ops crosses the 50-op snapshot boundary
    for i in range(60):
        cmd("SET", f"p{i}", str(i))
    srv.restart_after_crash()
    got = [cmd("GET", "p0"), cmd("GET", "p49"), cmd("GET", "p59")]
    return "SET p0..p59; kill -9; restart; GET p0,p49,p59", ["0", "49", "59"], got

def t_unknown_command(srv):
    return "FOO bar", "Unknown command", cmd("FOO", "bar")

def t_wrong_arg_count(srv):
    return "SET onlykey", "Error: SET requires a value", cmd("SET", "onlykey")

def t_malformed_resp(srv):
    return "garbage bytes (not RESP)", "Error: malformed RESP input\r\n", talk(b"hello world\r\n")

def t_concurrent_sets(srv):                         # the 'does the mutex work?' test
    errors = []
    def worker(n):
        try:
            for i in range(20):
                cmd("SET", f"t{n}_{i}", f"{n}-{i}")
        except Exception as e:
            errors.append(repr(e))
    ts = [threading.Thread(target=worker, args=(n,)) for n in range(5)]   # 5*20=100 keys = capacity
    [t.start() for t in ts]; [t.join() for t in ts]
    bad = [f"t{n}_{i}" for n in range(5) for i in range(20) if cmd("GET", f"t{n}_{i}") != f"{n}-{i}"]
    return "5 threads x 20 SETs, then GET all", [], bad + errors


def t_SEEDED_shared_socket(srv):                    # a deliberately BAD TEST: 2 threads share ONE socket
    s = socket.create_connection((HOST, PORT), timeout=2)
    bad = []
    def worker(n):
        for i in range(30):
            try:
                s.sendall(resp("SET", f"s{n}", f"{n}"))
                if s.recv(100).decode() != "OK":    # may read the OTHER thread's reply
                    bad.append((n, i))
            except OSError:                         # reply was stolen by the other thread -> we wait forever
                bad.append((n, i)); return
    ts = [threading.Thread(target=worker, args=(n,)) for n in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    s.close()
    return "2 threads sharing one socket", [], bad


# name, function, is_input_valid, concurrent?
TESTS = [
    ("set_get",             t_set_get,            True,  False),
    ("delete",              t_delete,             True,  False),
    ("lru_eviction",        t_lru_eviction,       True,  False),
    ("lru_get_refreshes",   t_lru_get_refreshes,  True,  False),
    ("persist_kill9",       t_persist_kill9,      True,  False),
    ("persist_snapshot",    t_persist_snapshot,   True,  False),
    ("unknown_command",     t_unknown_command,    False, False),
    ("wrong_arg_count",     t_wrong_arg_count,    False, False),
    ("malformed_resp",      t_malformed_resp,     False, False),
    ("concurrent_sets",     t_concurrent_sets,    True,  True),
]
if "--seed-flaky" in sys.argv:
    TESTS.append(("SEEDED_shared_socket", t_SEEDED_shared_socket, True, True))


# ---------------------------------------------------------------- running ---
def run_once(name, fn, concurrent, run_no):
    srv = Server()
    row = dict(test=name, run=run_no, input="", expected="", actual="", status="",
               timestamp=datetime.now().isoformat(timespec="seconds"),
               network="up", concurrent=concurrent, error="")
    try:
        srv.start()
        if "--kill-mid" in sys.argv and name == "set_get" and run_no == 3:
            srv.kill9()                              # service dies before the test can talk to it
            row["network"] = "down"
        inp, expected, actual = fn(srv)
        row.update(input=inp, expected=expected, actual=actual,
                   status="pass" if expected == actual else "fail")
    except (ConnectionRefusedError, ConnectionResetError, socket.timeout, RuntimeError) as e:
        row.update(status="not_executed", network="down", error=repr(e))   # test could not even run
    except Exception as e:
        row.update(status="fail", error=repr(e))
    finally:
        srv.cleanup()
    return row


def classify(is_valid, statuses):
    """The rule table. Looks at ALL runs of one test."""
    n = len(statuses)
    if statuses.count("not_executed") == n:
        return "not executed (service/network down)"
    if not is_valid:                                  # we sent bad input on purpose
        return ("BAD INPUT (server rejected it correctly)" if statuses.count("pass") == n
                else "BACKEND BUG (server mishandles bad input)")
    fails = statuses.count("fail") + statuses.count("not_executed")
    if fails == 0:
        return "pass"
    if fails == n:
        return "BACKEND BUG (valid input, always fails)"
    return "FLAKY (valid input, fails sometimes)"


def main():
    if not os.path.exists(BIN):
        sys.exit("compile first: g++ -std=c++17 -pthread -o lru lru_server.cpp")
    rows = []
    for name, fn, valid, conc in TESTS:
        print(f"running {name} x{RUNS} ...", flush=True)
        for r in range(1, RUNS + 1):
            rows.append(run_once(name, fn, conc, r))

    with open("results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)

    by_test = defaultdict(list)
    for r in rows:
        by_test[r["test"]].append(r["status"])

    print("\n%-22s %-6s %-42s %s" % ("TEST", "P/F/NE", "LABEL", ""))
    counts = defaultdict(int)
    for name, fn, valid, conc in TESTS:
        st = by_test[name]
        label = classify(valid, st)
        counts[label.split(" (")[0]] += 1
        print("%-22s %d/%d/%d  %s" % (name, st.count("pass"), st.count("fail"),
                                      st.count("not_executed"), label))
    print("\nCounts per label:", dict(counts))
    print("Full per-run rows saved to results.csv")

if __name__ == "__main__":
    main()
