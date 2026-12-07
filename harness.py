import socket

HOST, PORT = "localhost", 5000

def send_command(*args):
    """Send one RESP command, return raw reply as a string."""
    msg = f"*{len(args)}\r\n"
    for a in args:
        msg += f"${len(a)}\r\n{a}\r\n"
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(3)                       # don't hang forever on a dead server
    try:
        s.connect((HOST, PORT))
        s.sendall(msg.encode())
        return s.recv(4096).decode()
    finally:
        s.close()

def run_test(test_name, command, expected):
    """Run one command, compare to expected, return a result row (dict)."""
    try:
        actual = send_command(*command)
        passed = (actual == expected)
        return {
            "test_name": test_name,
            "input": command,
            "expected": expected,
            "actual": actual,
            "status": "PASS" if passed else "FAIL",
            "error": "",
        }
    except Exception as e:
        return {
            "test_name": test_name,
            "input": command,
            "expected": expected,
            "actual": "",
            "status": "NOT_EXECUTED",
            "error": str(e),
        }

if __name__ == "__main__":
    print(run_test("set_get", ("GET", "greeting"), expected="hello world"))
TESTS = [
    # --- invalid input (expect server error, but NOT a crash) ---
    ("unknown_cmd",     ("FOO", "bar"),                 "ERR unknown command\r\n"),
    ("wrong_arg_count", ("GET",),                       "ERR wrong number of arguments\r\n"),
    ("malformed_resp",  ("GET", "a b"),                 "ERR ..."),   # adjust to real reply

    # --- backend bug candidates (valid input, expect correct result) ---
    ("set_get",         ("GET", "greeting"),            "hello world\r\n"),
    ("del_then_get",    ("GET", "deleted_key"),         "\r\n"),      # nil after DEL
    ("overwrite",       ("GET", "overwrite_key"),       "new\r\n"),

    # --- flaky candidates (run under concurrency later) ---
    ("concurrent_get",  ("GET", "shared_key"),          "value\r\n"),
]

import csv, time

def run_all(tag="single", csv_path="results.csv"):
    rows = []
    for name, command, expected in TESTS:
        row = run_test(name, command, expected)
        row["timestamp"] = time.strftime("%Y-%m-%d %H:%M:%S")
        row["concurrent"] = (tag == "concurrent")
        rows.append(row)
    # append to CSV
    with open(csv_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        if f.tell() == 0:
            w.writeheader()
        w.writerows(rows)
    return rows

if __name__ == "__main__":
    run_all()
