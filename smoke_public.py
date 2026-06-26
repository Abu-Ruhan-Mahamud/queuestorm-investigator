"""Smoke-test /analyze-public against the SUST sample-pack using TestClient."""
import json, pathlib, sys, io
# Force UTF-8 on stdout so cp1252 Windows consoles don't choke on Bengali
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient
from app.main import app

src = pathlib.Path(r"c:\Users\Abu Ruhan Mahamud\Downloads\Preliminary Questions and Resources\SUST_Preli_Sample_Cases.json")
data = json.loads(src.read_text(encoding="utf-8"))

client = TestClient(app)
ok = 0
total = 0
for case in data["cases"]:
    total += 1
    r = client.post("/analyze-public", json=case["input"])
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
    print(f"--- {case['id']} {case['label']} ---  HTTP {r.status_code}")
    print(json.dumps(body, indent=2, ensure_ascii=False)[:1500])
    exp = case.get("expected_output", {})
    diffs = []
    if isinstance(body, dict):
        for k in ("relevant_transaction_id", "evidence_verdict",
                  "case_type", "severity", "department",
                  "human_review_required"):
            got = body.get(k)
            want = exp.get(k)
            if got != want:
                diffs.append(f"{k}: got={got!r} want={want!r}")
    if diffs:
        print(f"   DIFF: {' | '.join(diffs)}")
    else:
        ok += 1
        print("   OK (all checked fields match)")
    print()

print(f"\nSummary: {ok}/{total} cases match expected_output on key fields")