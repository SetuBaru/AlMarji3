
import requests
import time
import statistics
import random
import csv
import json
import numpy as np

# Configuration
API_URL = "http://127.0.0.1:8000/api/query"
TOP_K = 5
TIMEOUT = 120
RANDOM_SEED = 42

# 25 Islamic topics
TOPICS = [
    "patience and hardship",
    "marriage",
    "charity",
    "forgiveness",
    "prayer",
    "fasting",
    "seeking knowledge",
    "honesty",
    "justice",
    "kindness to parents",
    "repentance",
    "gratitude",
    "mercy",
    "intention",
    "brotherhood",
    "humility",
    "anger management",
    "helping the poor",
    "trustworthiness",
    "friendship",
    "family responsibilities",
    "generosity",
    "arrogance",
    "faith",
    "good character"
]

# Four query variations per topic = 100 queries
queries = []

for topic in TOPICS:
    queries.extend([
        {
            "question": f"What does the Quran say about {topic}?",
            "source": "quran"
        },
        {
            "question": f"Give me Hadith references about {topic}.",
            "source": "hadith"
        },
        {
            "question": f"What does Islam teach about {topic}?",
            "source": "both"
        },
        {
            "question": f"Find Quran and Hadith references about {topic}.",
            "source": "both"
        }
    ])

# Randomize query order reproducibly
random.Random(RANDOM_SEED).shuffle(queries)

session = requests.Session()


def execute_query(query):
    payload = {
        "question": query["question"],
        "source": query["source"],
        "top_k": TOP_K
    }

    start = time.perf_counter()

    try:
        response = session.post(
            API_URL,
            json=payload,
            timeout=TIMEOUT
        )

        latency_ms = (time.perf_counter() - start) * 1000

        response.raise_for_status()
        data = response.json()

        success = (
            data.get("success") is True
            and isinstance(data.get("retrieved"), list)
        )

        return {
            "question": query["question"],
            "source": query["source"],
            "latency_ms": latency_ms,
            "status_code": response.status_code,
            "success": success,
            "quran_count": data.get("quran_count", 0),
            "hadith_count": data.get("hadith_count", 0),
            "total_results": len(data.get("retrieved", [])),
            "answer_sources": len(data.get("answer_sources", [])),
            "error": "" if success else str(data.get("error", "Invalid response"))
        }

    except (requests.RequestException, ValueError) as error:
        latency_ms = (time.perf_counter() - start) * 1000

        return {
            "question": query["question"],
            "source": query["source"],
            "latency_ms": latency_ms,
            "status_code": getattr(
                getattr(error, "response", None),
                "status_code",
                None
            ),
            "success": False,
            "quran_count": 0,
            "hadith_count": 0,
            "total_results": 0,
            "answer_sources": 0,
            "error": str(error)
        }


def calculate_metrics(latencies):
    if not latencies:
        return {}

    return {
        "mean_ms": round(statistics.mean(latencies), 3),
        "median_ms": round(statistics.median(latencies), 3),
        "std_dev_ms": round(
            statistics.stdev(latencies), 3
        ) if len(latencies) > 1 else None,
        "minimum_ms": round(min(latencies), 3),
        "maximum_ms": round(max(latencies), 3),
        "p95_ms": round(float(np.percentile(latencies, 95)), 3),
        "p99_ms": round(float(np.percentile(latencies, 99)), 3)
    }


print("=" * 65)
print("AL-MARJI3 PERFORMANCE BENCHMARK")
print("=" * 65)
print(f"Number of measured queries: {len(queries)}")
print(f"Top-K per collection: {TOP_K}")
print(f"API: {API_URL}")

# Warm-up requests (excluded from benchmark statistics)
print("\nWarming up embedding model and vector database...")

warmup_results = []

for i in range(3):
    result = execute_query({
        "question": "What does Islam say about compassion?",
        "source": "both"
    })

    warmup_results.append(result)

    print(
        f"Warm-up {i + 1}: "
        f"{result['latency_ms']:.2f} ms | "
        f"Success: {result['success']}"
    )

    if not result["success"]:
        raise SystemExit(
            f"Warm-up failed: {result['error']}"
        )

# Run benchmark
print("\nStarting benchmark...\n")

results = []
benchmark_start = time.perf_counter()

for i, query in enumerate(queries, start=1):

    result = execute_query(query)
    result["query_id"] = i
    results.append(result)

    status = "PASS" if result["success"] else "FAIL"

    print(
        f"[{i:03d}/{len(queries)}] "
        f"{status} | "
        f"{result['source']:<7} | "
        f"{result['latency_ms']:8.2f} ms | "
        f"{result['total_results']} results | "
        f"{result['question']}"
    )

total_seconds = time.perf_counter() - benchmark_start

# Calculate successful request statistics
successful = [r for r in results if r["success"]]
failed = [r for r in results if not r["success"]]

latencies = [r["latency_ms"] for r in successful]

metrics = calculate_metrics(latencies)

metrics.update({
    "total_queries": len(results),
    "successful_queries": len(successful),
    "failed_queries": len(failed),
    "success_rate_percent": round(
        len(successful) / len(results) * 100, 2
    ),
    "total_execution_seconds": round(total_seconds, 3),
    "throughput_queries_per_second": round(
        len(successful) / total_seconds, 3
    ),
    "total_documents_retrieved": sum(
        r["total_results"] for r in successful
    )
})

# Calculate separate statistics for each source
source_metrics = {}

for source in ["quran", "hadith", "both"]:

    source_latencies = [
        r["latency_ms"]
        for r in successful
        if r["source"] == source
    ]

    source_metrics[source] = {
        "successful_queries": len(source_latencies),
        **calculate_metrics(source_latencies)
    }

# Print final results
print("\n" + "=" * 65)
print("OVERALL BENCHMARK RESULTS")
print("=" * 65)

for key, value in metrics.items():
    print(f"{key:<35}: {value}")

print("\n" + "=" * 65)
print("RESULTS BY SEARCH SCOPE")
print("=" * 65)

for source, values in source_metrics.items():
    print(f"\n{source.upper()}")

    for key, value in values.items():
        print(f"  {key:<30}: {value}")

# Save individual query results
with open(
    "benchmark_results.csv",
    "w",
    newline="",
    encoding="utf-8"
) as file:

    writer = csv.DictWriter(
        file,
        fieldnames=list(results[0].keys())
    )

    writer.writeheader()
    writer.writerows(results)

# Save statistical summary
with open(
    "benchmark_summary.json",
    "w",
    encoding="utf-8"
) as file:

    json.dump(
        {
            "configuration": {
                "api_url": API_URL,
                "top_k": TOP_K,
                "random_seed": RANDOM_SEED,
                "warmup_queries": 3,
                "measured_queries": len(queries),
                "concurrency": 1
            },
            "overall": metrics,
            "by_source": source_metrics,
            "warmup_results": warmup_results
        },
        file,
        indent=4
    )

print("\nResults saved successfully:")
print("  benchmark_results.csv")
print("  benchmark_summary.json")

session.close()
