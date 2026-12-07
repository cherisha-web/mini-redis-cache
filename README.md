
# Mini-Redis: In-Memory Cache Server in C++

A key-value cache server built in C++, implementing core ideas behind Redis and Memcached — in-memory store, LRU eviction, TCP networking,
RESP protocol parsing, crash-safe persistence, and concurrent client handling.

## What it does

Stores key-value pairs in memory for fast access, evicts the least recently used entries when
full, and lets client programs connect over TCP to SET, GET, and DELETE keys — similar to how
a real application would talk to a caching layer sitting in front of a database. Speaks a
RESP-style wire protocol (the same format real Redis uses), and persists data so it survives
restarts and hard crashes.

## Features

- [x] Core in-memory store — SET / GET / DELETE using a hash map
- [x] LRU eviction — hash map + doubly linked list, O(1) get/set/evict
- [x] TCP networking — client-server communication over sockets
- [x] Concurrent client handling — multi-threaded server with mutex-protected shared state
- [x] RESP protocol parsing — length-prefixed wire format, handles keys/values containing spaces correctly
- [x] Crash-safe persistence — append-only log (AOF) + periodic atomic snapshotting
- [ ] Benchmarking — throughput/latency measurements under concurrent load
- [ ] TTL / key expiration

## Architecture

```
TCP Socket (RESP protocol) - Client
   |
Server
   |
+----------------------------------+
| HashMap<Key, Pointer>            |  --> O(1) lookup
| Doubly Linked List <Key,value    |  --> tracks MRU/LRU order
+----------------------------------+
   |
log.aof (append-only log) --> data.txt (periodic snapshot) 
```

- The hash map stores an **iterator** into the linked list, not the value directly — this is
  what makes moving a node to the front (marking it "recently used") an O(1) operation instead
  of a search.
- The linked list's head is the most recently used (MRU) entry; the tail is the least recently
  used (LRU) — the one evicted first when the cache is full.
- Every SET/DELETE is appended as one line to `log.aof` before the client gets a response.
  Every 50 operations, the full in-memory state is snapshotted to `data.txt` via a temp file
  + atomic `rename()`, and the log is truncated. On startup, the server loads `data.txt` (if
  present), then replays `log.aof` on top of it to reconstruct the latest state.

## Tech stack

- C++ (STL: `unordered_map`, doubly linked list, `fstream`)
- POSIX sockets for TCP networking
- `std::thread` + `std::mutex` for concurrency
- Custom RESP (REdis Serialization Protocol) parser

## Build & run

```bash
g++ -std=c++17 -pthread -o lru server.cpp
./lru
```

The server listens on port 5000. It loads `data.txt` (snapshot) and replays `log.aof` on startup.

## Quick manual test

The server speaks RESP, not plain text, so testing with raw `nc` requires hand-typing RESP
byte sequences, which is impractical and error-prone. `test_client.py` is a minimal Python script that
encodes commands into RESP and sends them over a real TCP socket:

```bash
python3 test_client.py
```

```python
import socket

def send_command(*args):
    msg = f"*{len(args)}\r\n"
    for a in args:
        msg += f"${len(a)}\r\n{a}\r\n"
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect(("localhost", 5000))
    s.sendall(msg.encode())
    print(s.recv(1024).decode())
    s.close()

send_command("SET", "greeting", "hello world")
send_command("GET", "greeting")
```

Because the protocol is language-agnostic (the server only cares about the bytes it receives,
not what produced them), a Python client talking to a C++ server works exactly the way a real
Redis client would.

## Automated test & failure analysis

`mini_redis_tests.py` runs 10 tests against the real server and classifies every failure by
likely cause. Build the server first (`-o lru`, as above), then:

```bash
python3 mini_redis_tests.py                # normal run
python3 mini_redis_tests.py --seed-flaky   # adds a deliberately flaky test (shared socket)
python3 mini_redis_tests.py --kill-mid     # kills the server before one run -> "not executed"
```

**How it works**

- Each test runs 5 times, each time against a fresh server started in a temp folder, so
  `data.txt` and `log.aof` never leak between runs.
- Expected values come from the definition of an LRU cache, not from the server's own output.
- Every run is saved as a row in `results.csv`: test, run, input, expected, actual, status,
  timestamp, network, concurrent, error.

**Tests**

| Group                    | Tests                                                                                         |
|--------------------------|-----------------------------------------------------------------------------------------------|
| Core / LRU / persistence | `set_get`, `delete`, `lru_eviction`, `lru_get_refreshes`, `persist_kill9`, `persist_snapshot` |
| Bad input                | `unknown_command`, `wrong_arg_count`, `malformed_resp`                                        |
| Concurrency              | `concurrent_sets`                                                                             |

**Classification rules**

| Observation                                  | Label                         |
|----------------------------------------------|-------------------------------|
| Bad input, server returns the expected error | Bad input (handled correctly) |
| Valid input, fails every run                 | Backend bug                   |
| Valid input, fails only some runs            | Flaky                         |
| Server unreachable                           | Not executed                  |

The classifier only sees pass/fail, so it cannot tell a wrong assertion in a test from a real
server bug. Always compare `expected` and `actual` in `results.csv` before trusting a label.

## Crash Recovery / Durability

The cache is designed to survive a hard process kill (`kill -9`, OOM kill, container restart)
without losing acknowledged writes.

### Design

- **Append-only log (`log.aof`)**: every SET/DELETE is RESP-encoded and appended to `log.aof`
  (open → write → close) *before* the client receives a response. By the time a client sees
  `OK`, the write has already been handed to the OS via a completed `write()` syscall.
- **Snapshotting (`data.txt`)**: after every 50 operations, the full in-memory state is written
  to a temp file and swapped into place with `rename()`, which is atomic on POSIX filesystems —
  readers/restarts never see a half-written `data.txt`.
- **Startup recovery**: on boot, the server loads `data.txt` (if present), then replays
  `log.aof` on top of it, reconstructing state up to the last acknowledged write.

### What this protects against

- **Process crash / `kill -9`**: data already written to `log.aof` survives, because the OS
  page cache holds it independently of the process. Verified by killing the server mid-session
  (before the 50-op snapshot threshold) and confirming all writes were recovered on restart via
  log replay alone.
- **Partial/corrupt snapshot**: the temp-file + `rename()` pattern means a crash during
  snapshotting can never leave `data.txt` truncated or half-written — the old snapshot stays
  valid until the new one is completely ready.
- **Replayed-but-already-applied log entries**: if a crash happens between the snapshot
  `rename()` and the subsequent log truncation, some log entries may be replayed again on top
  of a snapshot that already contains them. This is safe: both SET and DELETE are idempotent,
  so re-applying them is a no-op, not data corruption.

### What this does NOT protect against

- **True power loss**: writes are handed to the OS page cache but not `fsync()`'d to disk. A
  `kill -9` survives because the OS is still alive to flush that cache; a hard power cut before
  the OS flushes it would not. Closing this gap would require `fsync()` on the log file
  descriptor after each write — a durability/throughput tradeoff not currently made.

### How I tested it

1. Started the server fresh (`data.txt` and `log.aof` deleted).
2. Sent 10 SET commands — deliberately fewer than the 50-op snapshot threshold, so all 10
   writes were sitting only in memory and `log.aof`.
3. Found the server's PID and killed it with `kill -9 <pid>` — no clean shutdown, no flush.
4. Confirmed the process was actually gone.
5. Restarted the server, forcing `replayLog` to reconstruct state from `log.aof` alone.
6. Ran 10 GETs and got back all 10 correct values — full recovery from log replay, despite the
   process never shutting down cleanly.

## Design decisions & what I learned

**Why a hash map + doubly linked list, and not some other structure, for LRU?**
A doubly linked list maintains usage order, allowing insertion at the front and removal from
the back in O(1). On its own, finding a specific node to move would take O(n) — the hash map
fixes that by mapping each key directly to its node's position in the list, giving O(1) average
lookup, insert, and delete together.

**What race condition did I actually hit while adding multi-threading, and how did I fix it?**
Since multiple client threads share the same hash map and linked list, two threads could
execute `put()`, `get()`, or `DELETE()` at the same time — for example, two `put()` calls both
modifying `head->frontptr` simultaneously, corrupting the list. Fixed by wrapping the critical
section in a `std::mutex` + `std::lock_guard`, so only one thread touches the shared cache at a
time. This does mean cache operations are effectively serialized — threading here mainly
parallelizes network I/O wait time (a slow client's `recv()` doesn't block other clients),
not the cache access itself. A finer-grained locking scheme (e.g. sharding) would allow real
concurrent cache access, at the cost of exact global LRU ordering — a tradeoff I considered but
didn't implement, to avoid the correctness risk of building it without fully working through
the semantics first.

**What would break first under real production traffic, and why?**
Every successful SET/GET/DELETE originally rewrote the entire cache to disk — replaced with
append-only logging plus periodic snapshotting, which turns most writes into an O(1) append
instead of an O(n) full rewrite. The remaining known limitation: snapshotting currently only
runs after every 50 operations, so a very long-running session between snapshots could still
grow the log for a while — real Redis handles this with background/triggered rewrites
(`BGREWRITEAOF`), which this project doesn't implement. Durability is also capped at
"survives process death" rather than "survives power loss," since writes aren't `fsync()`'d
(see Crash Recovery section above).

## Resources used

- [Beej's Guide to Network Programming](https://beej.us/guide/bgnet/) — sockets
- [LeetCode: LRU Cache](https://leetcode.com/problems/lru-cache/) — core data structure
- [cppreference: std::thread](https://en.cppreference.com/w/cpp/thread/thread) / [std::mutex](https://en.cppreference.com/w/cpp/thread/mutex) — concurrency
- [Redis RESP protocol spec](https://redis.io/docs/latest/develop/reference/protocol-spec/) — wire format reference
