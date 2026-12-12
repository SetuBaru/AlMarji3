#!/usr/bin/env python3
"""Al-Marji3 functional verification: real production methods + live HTTP API.
Run from the repository root while app.py and Ollama are running.
No ingestion, database changes, or model generation is performed by this script.
"""
import argparse
import csv
import json
import math
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import requests

ROOT = Path.cwd()
if not (ROOT / "rag.py").is_file():
    raise SystemExit("Run this script from the AlMarji3 repository root (where rag.py is).")
sys.path.insert(0, str(ROOT))
from rag import IslamicRAG
from config import HADITH_TOP_K, QURAN_TOP_K, EMBEDDING_MODEL

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--url", default="http://127.0.0.1:8000/api/query")
parser.add_argument("--timeout", type=float, default=120)
parser.add_argument("--output", default="functional_test_results")
args = parser.parse_args()
output = Path(args.output)
output.mkdir(parents=True, exist_ok=True)
results = []
session = requests.Session()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def eq(actual, expected):
    check(actual == expected, f"Expected {expected!r}; observed {actual!r}")


def raises_value_error(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("Expected ValueError, but none was raised")


def run(test_id, group, description, fn, expectation="contract"):
    start = time.perf_counter()
    status, detail = "PASS", "All assertions satisfied"
    try:
        detail = fn() or detail
    except AssertionError as exc:
        status, detail = "FAIL", str(exc)
    except Exception as exc:
        status, detail = "ERROR", f"{type(exc).__name__}: {exc}"
    row = dict(id=test_id, group=group, expectation=expectation,
               description=description, status=status, detail=str(detail),
               elapsed_ms=round((time.perf_counter()-start)*1000, 3))
    results.append(row)
    print(f"{test_id:>3} {status:<5} | {description} | {detail}", flush=True)


# Use the real class/methods from rag.py. Bypass __init__ only for unit tests
# to avoid connecting to Ollama or ChromaDB. Mock external dependencies only.
engine = IslamicRAG.__new__(IslamicRAG)
fixture = "Synthetic test fixture: the speaker encouraged kindness and generosity."

print("\n=== UNIT TESTS: production rag.py, external dependencies mocked ===")
for test_id, question, expected in [
    ("U01", "What does the Quran say about patience?", "quran"),
    ("U02", "Hadith about intentions", "hadith"),
    ("U03", "Quran and Sunnah on charity", "both"),
    ("U04", "What does Islam say about hardship?", "both"),
]:
    run(test_id, "unit", f"Automatic routing: {question}",
        lambda q=question, e=expected: eq(engine.detect_source(q), e))
run("U05", "unit", "Single-Hadith request selects one result",
    lambda: eq(engine.get_hadith_top_k("Give me one Hadith on kindness"), 1))
run("U06", "unit", "Reject cross-reference-only record",
    lambda: eq(engine.is_useless_document("See previous hadith."), True))
run("U07", "unit", "Reject incomplete narration",
    lambda: eq(engine.is_useless_document("A hadith like this is transmitted on the authority of Nafi."), True))
run("U08", "unit", "Retain standalone synthetic record",
    lambda: eq(engine.is_useless_document(fixture), False))


def mock_collection(prefix):
    c = Mock()
    c.count.return_value = 100
    def query(**kwargs):
        n = kwargs["n_results"]
        docs = [f"Synthetic {prefix} record {i}: the speaker encouraged kindness and generosity." for i in range(n)]
        if prefix == "hadith":
            docs[:2] = ["See previous hadith.", "A hadith like this is transmitted on the authority of Nafi."][:n]
        return {"documents": [docs], "metadatas": [[{"test_id": i} for i in range(n)]],
                "distances": [[i/100 for i in range(n)]]}
    c.query.side_effect = query
    return c


def mocked_engine():
    e = IslamicRAG.__new__(IslamicRAG)
    e.embed_query = Mock(return_value=[0.1, 0.2])
    e.quran_collection = mock_collection("quran")
    e.hadith_collection = mock_collection("hadith")
    return e


def both_and_filter():
    e = mocked_engine()
    d = e.retrieve("Islamic references", source="both", top_k=3)
    eq(d["route"], "both")
    eq(len(d["quran"]), 3)
    eq(len(d["hadith"]), 3)
    e.embed_query.assert_called_once_with("Islamic references")
    for c in (e.quran_collection, e.hadith_collection):
        eq(c.query.call_args.kwargs["n_results"], 15)
        eq(c.query.call_args.kwargs["query_embeddings"], [[0.1, 0.2]])
    check(all(not e.is_useless_document(x["document"]) for x in d["hadith"]), "Incomplete Hadith was returned")
    return "One query embedding; 15 candidates per collection; 3 valid results each"


def override():
    e = mocked_engine()
    d = e.retrieve("What does the Quran say?", source="hadith", top_k=2)
    eq(d["route"], "hadith")
    eq(len(d["quran"]), 0)
    eq(len(d["hadith"]), 2)
    e.quran_collection.query.assert_not_called()


def clamp():
    e = mocked_engine()
    d = e.retrieve("Patience", source="quran", top_k=100)
    eq(len(d["quran"]), 20)
    eq(e.quran_collection.query.call_args.kwargs["n_results"], 100)


def empty_collection():
    e = mocked_engine()
    e.quran_collection.count.return_value = 0
    eq(e.query_collection(e.quran_collection, [0.1, 0.2], 3), [])
    e.quran_collection.query.assert_not_called()

run("U09", "unit", "Combined retrieval, oversampling, filtering and shared embedding", both_and_filter)
run("U10", "unit", "Explicit source overrides automatic routing", override)
run("U11", "unit", "Top-K clamped to maximum of 20", clamp)
run("U12", "unit", "Blank question rejected", lambda: raises_value_error(lambda: engine.retrieve("   ")))
run("U13", "unit", "Invalid source rejected", lambda: raises_value_error(lambda: engine.retrieve("Patience", source="invalid")))
run("U14", "unit", "Empty collection handled without search", empty_collection)
run("U15", "unit", "Retain a complete short synthetic narration containing reference terms",
    lambda: eq(engine.is_useless_document("Narrated on the authority of a witness: the speaker encouraged kindness."), False),
    "desired_behavior")
run("U16", "unit", "Respect negation of Hadith source in natural language",
    lambda: eq(engine.detect_source("What does Islam say about kindness, not hadith?"), "quran"),
    "desired_behavior")

# Keep raw response bodies as evidence, including errors. No assertion is
# treated as a relevance judgment, and synthetic texts are not religious sources.
raw_responses = []

def post(test_id, payload, expected_status=200):
    start = time.perf_counter()
    r = session.post(args.url, json=payload, timeout=args.timeout)
    ms = (time.perf_counter()-start)*1000
    try:
        data = r.json()
    except ValueError:
        data = r.text
    raw_responses.append({"test_id": test_id, "request": payload, "http_status": r.status_code,
                          "latency_ms": round(ms,3), "response": data})
    eq(r.status_code, expected_status)
    check(isinstance(data, dict), "Expected JSON object")
    return data


def verify_response(d, route, k):
    eq(d.get("success"), True)
    eq(d.get("engine"), "retrieval_only")
    eq(d.get("generation_enabled"), False)
    eq(d.get("route"), route)
    rows = d.get("retrieved")
    check(isinstance(rows, list), "retrieved is not a list")
    eq(d.get("count"), len(rows))
    actual = Counter(x.get("type") for x in rows)
    eq(d.get("quran_count"), actual["quran"])
    eq(d.get("hadith_count"), actual["hadith"])
    # For these common queries the populated collections should fill top_k.
    eq(actual["quran"], k if route in ("quran", "both") else 0)
    eq(actual["hadith"], k if route in ("hadith", "both") else 0)
    eq(len(rows), actual["quran"]+actual["hadith"])
    distances = []
    for x in rows:
        text = x.get("text")
        check(isinstance(text, str) and bool(text.strip()), "Empty evidence text")
        m = x.get("metadata")
        check(isinstance(m, dict), "Missing metadata")
        fields = ("surah", "ayah", "surah_name") if x["type"] == "quran" else ("source", "hadith_no")
        for field in fields:
            check(m.get(field) not in (None, "", "?", "Unknown"), f"Missing source metadata: {field}")
        if x["type"] == "hadith":
            check(not engine.is_useless_document(text), "Hadith failed the production quality filter")
        distance = x.get("distance")
        check(isinstance(distance, (float, int)) and math.isfinite(distance) and distance >= 0, "Invalid L2 distance")
        distances.append(distance)
    eq(distances, sorted(distances))
    eq(d.get("answer_sources"), rows[:3])
    answer = d.get("answer")
    check(isinstance(answer, str) and bool(answer.strip()), "Empty formatted answer")
    # Reconstruct expected formatting independently from the API contract.
    parts = []
    for i, x in enumerate(rows[:3], 1):
        m = x["metadata"]
        text = x["text"].strip()
        if x["type"] == "quran":
            header = f"### {i}. Quran — {m['surah_name']} ({m['surah']}:{m['ayah']})"
        else:
            header = f"### {i}. {m['source']} — Hadith {m['hadith_no']}"
            chapter = str(m.get("chapter") or "").strip()
            if chapter:
                header += f"\n\n**Chapter:** {chapter}"
        parts.append(header + "\n\n" + text)
    eq(answer, "\n\n---\n\n".join(parts) if parts else "No relevant references found.")
    return f"route={route}; {len(rows)} records; {len(rows[:3])} exact formatted sources; sorted distances"


def live(test_id, question, source, k, route):
    payload = {"question": question, "source": source, "top_k": k}
    return verify_response(post(test_id, payload), route, max(1, min(k, 20)))


def invalid(test_id, payload):
    d = post(test_id, payload, 400)
    eq(d.get("success"), False)
    check(bool(d.get("error")), "No error message returned")
    return "HTTP 400 and explicit error"

print("\n=== INTEGRATION TESTS: live local API, real Ollama and ChromaDB ===")
try:
    probe = session.get(args.url.rsplit("/api/query", 1)[0] + "/api/health", timeout=5)
    print(f"Server reachable (health HTTP {probe.status_code})")
except requests.RequestException:
    print("WARNING: API may be offline. Integration requests will record ERROR if unreachable.")

for tid, q, source, k, route, desc in [
    ("I01", "What does the Quran say about patience and hardship?", "quran", 5, "quran", "Quran-only retrieval"),
    ("I02", "Hadith about marriage", "hadith", 5, "hadith", "Hadith-only retrieval"),
    ("I03", "Quran and Hadith references on charity", "both", 5, "both", "Combined retrieval"),
    ("I04", "What does the Quran say about patience?", "auto", 3, "quran", "Automatic Quran routing"),
    ("I05", "Hadith about intentions", "auto", 3, "hadith", "Automatic Hadith routing"),
    ("I06", "What does Islam teach about kindness?", "auto", 3, "both", "Automatic general routing"),
    ("I07", "What does the Quran say about mercy?", "hadith", 2, "hadith", "Explicit source overrides question"),
    ("I08", "Islamic references on generosity", "all", 2, "both", "All alias maps to both"),
    ("I09", "Quran about forgiveness", "quran", 0, "quran", "Lower Top-K bound"),
    ("I10", "Quran about forgiveness", "quran", 100, "quran", "Upper Top-K bound"),
]:
    run(tid, "integration", desc,
        lambda tid=tid,q=q,s=source,k=k,r=route: live(tid,q,s,k,r))
for tid, payload, desc in [
    ("I11", {"question":"   ","source":"both","top_k":5}, "Reject blank query"),
    ("I12", {"question":"Patience","source":"invalid","top_k":5}, "Reject invalid source"),
    ("I13", {"question":"Patience","source":"quran","top_k":"not-a-number"}, "Reject invalid Top-K"),
    ("I14", {}, "Reject missing question"),
]:
    run(tid, "integration", desc, lambda tid=tid,p=payload: invalid(tid,p))


def singular_api():
    d = post("I15", {"question":"Give me one Hadith about intentions", "source":"hadith"})
    eq(d.get("success"), True)
    eq(d.get("hadith_count"), 1)
    return "One Hadith returned when no explicit top_k is provided"


def unrelated_api():
    d = post("I16", {"question":"zxqv-9841 hexadecimal compiler register allocation benchmark", "source":"both", "top_k":5})
    eq(d.get("success"), True)
    check(len(d.get("retrieved", [])) == 0, f"No-answer policy desired; observed {len(d.get('retrieved', []))} returned records")
    return "No evidence returned for deliberately unrelated query"

run("I15", "integration", "Honor singular Hadith request without explicit top_k", singular_api, "desired_behavior")
run("I16", "integration", "Abstain on deliberately unrelated query", unrelated_api, "desired_behavior")

# Save all evidence before exiting; failures remain visible in reports.
def git(*cmd):
    try:
        return subprocess.check_output(["git", *cmd], cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None

summary = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "api_url": args.url,
           "git_commit": git("rev-parse", "HEAD"), "git_status": git("status", "--short"),
           "python": sys.version.split()[0], "embedding_model": EMBEDDING_MODEL,
           "configured_defaults": {"quran": QURAN_TOP_K, "hadith": HADITH_TOP_K},
           "overall": dict(Counter(r["status"] for r in results)), "by_group": {}, "by_expectation": {}}
for group in ("unit", "integration"):
    subset = [r for r in results if r["group"] == group]
    summary["by_group"][group] = {"total":len(subset), **dict(Counter(r["status"] for r in subset))}
for name in ("contract", "desired_behavior"):
    subset = [r for r in results if r["expectation"] == name]
    summary["by_expectation"][name] = {"total":len(subset), **dict(Counter(r["status"] for r in subset))}
with (output / "functional_results.csv").open("w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=list(results[0]))
    writer.writeheader()
    writer.writerows(results)
(output / "functional_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
(output / "api_responses.json").write_text(json.dumps(raw_responses, indent=2, ensure_ascii=False), encoding="utf-8")
session.close()
print("\n=== SUMMARY ===")
print(json.dumps(summary, indent=2))
print(f"\nReports saved to {output.resolve()}")
# Nonzero exit status is intentional if any test failed or errored.
sys.exit(0 if all(r["status"] == "PASS" for r in results) else 1)
