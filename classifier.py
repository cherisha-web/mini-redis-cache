import csv
from collections import defaultdict

def classify(csv_path="results.csv"):
    """Read rows, re-run counts, label each test_name."""
    rows = list(csv.DictReader(open(csv_path)))
    by_test = defaultdict(list)
    for r in rows:
        by_test[r["test_name"]].append(r)

    labels = {}
    for name, runs in by_test.items():
        statuses = [r["status"] for r in runs]
        passes  = statuses.count("PASS")
        fails   = statuses.count("FAIL")

        if all(s == "NOT_EXECUTED" for s in statuses):
            labels[name] = "service-down / not-executed"
        elif passes == 0 and fails > 0:
            # always fails — but is input invalid?
            labels[name] = "valid-input-always-fails → BACKEND BUG (or bad expected)"
        elif passes > 0 and fails > 0:
            labels[name] = "intermittent → FLAKY"
        else:
            labels[name] = "stable pass"
    return labels
