#!/usr/bin/env python3
"""Al-Marji3 retrieval experiment: collect a blind dense/BM25 pool, then score.
Run from the Al-Marji3 project root. No ingestion or model downloads.
"""
import argparse
import csv
import hashlib
import json
import math
import random
import re
import statistics
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

SEED = 42
KS = (1, 3, 5, 10)
QUESTIONS = {
    'quran': [
        'Find Quran 94:5-6 about ease after hardship.',
        'What does the Quran say about patience during adversity?',
        'Find the Quranic verse about no compulsion in religion.',
        'What does the Quran say about treating parents kindly?',
        'Find verses concerning the prohibition of interest (riba).',
        'What does the Quran say about avoiding suspicion and backbiting?',
        'Find the Quranic account of the sleepers in the cave.',
        'What does the Quran say about keeping promises and agreements?',
        'Find verses about forgiveness after wrongdoing.',
        'What does the Quran say about giving charity without humiliating recipients?',
    ],
    'hadith': [
        'Find the Hadith stating that actions are judged by intentions.',
        'Find Hadith about marriage and fasting for those unable to marry.',
        'Find the Hadith about removing harmful objects from the road.',
        'What did the Prophet say about controlling anger?',
        'Find Hadith about the rights of neighbours.',
        'Find narrations about kindness to animals.',
        'Find the Hadith comparing believers to one body.',
        'Find Hadith about honesty in buying and selling.',
        'Find narrations about seeking knowledge.',
        'Find Hadith about caring for orphans.',
    ],
    'both': [
        'What do the Quran and Hadith teach about helping people in poverty?',
        'What do Islamic sources say about maintaining family ties?',
        'Find evidence about justice even when it is against oneself.',
        'What do Islamic sources say about the value of prayer?',
        'Find references concerning fasting during Ramadan.',
        'What do Islamic sources teach about repentance?',
        'Find evidence concerning arrogance and humility.',
        'What do Islamic sources say about protecting other people from harm?',
        'Find references about gratitude for blessings.',
        'What do Islamic sources teach about fulfilling trusts?',
    ]
}


def tokens(s):
    return re.findall(r'\w+', str(s).casefold(), flags=re.UNICODE)


def doc_key(kind, text, metadata):
    # Retain distinct source references even when their text is identical.
    fields = ('surah', 'ayah') if kind == 'quran' else ('source', 'hadith_no', 'chapter_no', 'hadith_id')
    identity = [kind, [str(metadata.get(k, '')) for k in fields], text]
    return 'd_' + hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def record(kind, text, metadata):
    return {'id': doc_key(kind, text, metadata), 'type': kind,
            'text': text, 'metadata': metadata}


def source_label(doc):
    m = doc['metadata']
    if doc['type'] == 'quran':
        return f"{m.get('surah_name', '')} ({m.get('surah', '?')}:{m.get('ayah', '?')})"
    return f"{m.get('source', '')} | Hadith {m.get('hadith_no', '?')} | {m.get('chapter', '')}"


def read_corpus():
    import chromadb
    from config import CHROMA_DIR, QURAN_COLLECTION, HADITH_COLLECTION
    from rag import IslamicRAG
    if not Path(CHROMA_DIR).is_dir():
        raise RuntimeError(f'Existing database not found: {CHROMA_DIR}')
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    corpus = {}
    counts = {}
    configurations = {}
    for kind, name in [('quran', QURAN_COLLECTION), ('hadith', HADITH_COLLECTION)]:
        c = client.get_collection(name=name)
        n = c.count()
        counts[kind] = n
        configurations[kind] = c.configuration
        for offset in range(0, n, 500):
            page = c.get(limit=500, offset=offset, include=['documents', 'metadatas'])
            for text, meta in zip(page['documents'], page['metadatas']):
                if not text:
                    continue
                d = record(kind, text, meta or {})
                corpus[d['id']] = d
        print(f'{name}: {n} indexed rows', flush=True)
    # Use the same standalone-Hadith eligibility rule as dense retrieval.
    eligible = {i: d for i, d in corpus.items() if d['type'] != 'hadith'
                or not IslamicRAG.is_useless_document(d['text'])}
    return corpus, eligible, counts, configurations


class BM25:
    """Okapi BM25, k1=1.2, b=0.75, positive Robertson IDF; no stemming."""
    def __init__(self, docs, vocabulary):
        self.lengths = {}
        self.kinds = {}
        self.postings = defaultdict(list)
        for i, d in docs.items():
            ts = tokens(d['text'])
            self.lengths[i] = len(ts)
            self.kinds[i] = d['type']
            for term, freq in Counter(t for t in ts if t in vocabulary).items():
                self.postings[term].append((i, freq))
        self.stats = {}
        for scope in ('quran', 'hadith', 'both'):
            lengths = [n for i, n in self.lengths.items() if scope == 'both' or self.kinds[i] == scope]
            self.stats[scope] = (len(lengths), statistics.mean(lengths) if lengths else 1)

    def rank(self, question, scope, depth):
        n, avg = self.stats[scope]
        scores = defaultdict(float)
        for term in sorted(set(tokens(question))):
            postings = [(i, tf) for i, tf in self.postings.get(term, [])
                        if scope == 'both' or self.kinds[i] == scope]
            df = len(postings)
            if not df:
                continue
            idf = math.log1p((n - df + 0.5) / (df + 0.5))
            for i, tf in postings:
                denom = tf + 1.2 * (1 - 0.75 + 0.75 * self.lengths[i] / avg)
                scores[i] += idf * tf * 2.2 / denom
        return sorted(scores, key=lambda i: (-scores[i], i))[:depth]


def git_state():
    def run(*args):
        try:
            return subprocess.check_output(['git', *args], text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    return {'commit': run('rev-parse', 'HEAD'), 'status': run('status', '--short')}


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding='utf-8')


def write_csv(path, rows, fields):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def collect(args):
    import requests
    out = Path(args.out)
    if out.exists():
        raise SystemExit(f'{out} already exists. Use a new --out directory to avoid overwriting judgments.')
    queries = []
    for scope, questions in QUESTIONS.items():
        for question in questions:
            queries.append({'query_id': f'Q{len(queries)+1:03d}', 'scope': scope, 'question': question})
    # Smoke-test the live API before loading the corpus.
    session = requests.Session()
    def ask(q):
        r = session.post(args.url, json={'question': q['question'], 'source': q['scope'], 'top_k': args.depth}, timeout=120)
        r.raise_for_status()
        data = r.json()
        if data.get('success') is not True or data.get('engine') != 'retrieval_only' or data.get('generation_enabled') is not False:
            raise RuntimeError('Expected successful retrieval-only API response')
        if data.get('route') != q['scope']:
            raise RuntimeError(f"Unexpected route: {data.get('route')}")
        return data
    ask(queries[0])
    corpus, eligible, counts, configuration = read_corpus()
    vocabulary = set(t for q in queries for t in tokens(q['question']))
    bm25 = BM25(eligible, vocabulary)
    runs, responses, rows = {}, {}, []
    rng = random.Random(SEED)
    for q in queries:
        qid = q['query_id']
        data = ask(q)
        responses[qid] = data
        dense = []
        distances = [float(x['distance']) for x in data['retrieved']]
        if distances != sorted(distances):
            raise RuntimeError(f'{qid}: API results are not in ascending distance order')
        for x in data['retrieved']:
            if q['scope'] != 'both' and x['type'] != q['scope']:
                raise RuntimeError(f'{qid}: unexpected document type')
            i = doc_key(x['type'], x['text'], x['metadata'])
            if i not in corpus:
                raise RuntimeError(f'{qid}: API record does not match local collection; check server/database paths')
            if i not in dense:
                dense.append(i)
        dense = dense[:args.depth]
        lexical = bm25.rank(q['question'], q['scope'], args.depth)
        runs[qid] = {'dense': dense, 'bm25': lexical}
        pooled = sorted(set(dense) | set(lexical))
        rng.shuffle(pooled)
        for i in pooled:
            d = corpus[i]
            rows.append({**q, 'document_id': i, 'document_type': d['type'],
                         'reference': source_label(d), 'document_text': d['text'],
                         'relevance': '', 'notes': ''})
        print(f"{qid}: {len(dense)} dense, {len(lexical)} BM25, {len(pooled)} unique candidates", flush=True)
    session.close()
    out.mkdir(parents=True)
    write_csv(out/'judgments.csv', rows, list(rows[0]))
    write_json(out/'runs.json', {'queries': queries, 'rankings': runs, 'depth': args.depth,
                                'seed': SEED, 'api': args.url, 'git': git_state(),
                                'indexed_counts': counts, 'unique_eligible_records': len(eligible),
                                'index_configuration': configuration,
                                'bm25': {'k1': 1.2, 'b': 0.75, 'tokenization': 'Unicode word regex, casefold, no stemming/stopword removal', 'scope_specific_statistics': True}})
    write_json(out/'api_responses.json', responses)
    print(f'\nSaved {len(rows)} query-document pairs to {out}/judgments.csv.\nGrade each pair 0, 1, or 2 before scoring.')


def metrics(ranked, judgments, k):
    relevant = sum(g >= 1 for g in judgments.values())
    grades = [judgments[i] for i in ranked[:k]]
    hits = sum(g >= 1 for g in grades)
    rr = next((1 / (r+1) for r, g in enumerate(grades) if g >= 1), 0.0)
    def dcg(gs):
        return sum((2**g - 1) / math.log2(r+2) for r, g in enumerate(gs))
    ideal = dcg(sorted(judgments.values(), reverse=True)[:k])
    return {'precision': hits/k, 'pooled_recall': hits/relevant if relevant else None,
            'reciprocal_rank': rr, 'ndcg': dcg(grades)/ideal if ideal else None}


def score(args):
    out = Path(args.out)
    experiment = json.loads((out/'runs.json').read_text(encoding='utf-8'))
    runs = experiment['rankings']
    qrels = defaultdict(dict)
    path = Path(args.judgments) if args.judgments else out/'judgments.csv'
    expected = {(q, i) for q, methods in runs.items() for ids in methods.values() for i in ids}
    seen = set()
    errors = []
    with path.open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            q, i = row['query_id'], row['document_id']
            key = (q, i)
            if key not in expected or key in seen:
                errors.append(f'{q}/{i}: unexpected or duplicate pair')
                continue
            seen.add(key)
            grade = row['relevance'].strip()
            if grade not in {'0', '1', '2'}:
                errors.append(f'{q}/{i}: grade must be 0, 1, or 2')
                continue
            qrels[q][i] = int(grade)
    missing = expected-seen
    if errors or missing:
        raise SystemExit(f'Judgments incomplete/invalid: {len(errors)} invalid rows, {len(missing)} missing rows.\n'+'\n'.join(errors[:8]))
    details = []
    for q in experiment['queries']:
        qid = q['query_id']
        for method, ranked in runs[qid].items():
            for k in KS:
                details.append({'query_id': qid, 'scope': q['scope'], 'method': method, 'k': k,
                                'pool_size': len(qrels[qid]), 'pool_relevant': sum(g>=1 for g in qrels[qid].values()),
                                **metrics(ranked, qrels[qid], k)})
    summary = []
    for method in ('dense', 'bm25'):
        for scope in ('overall', 'quran', 'hadith', 'both'):
            for k in KS:
                rows = [r for r in details if r['method']==method and r['k']==k and (scope=='overall' or r['scope']==scope)]
                item = {'method': method, 'scope': scope, 'k': k, 'queries': len(rows),
                        'queries_with_relevant_pool_document': sum(r['pool_relevant']>0 for r in rows)}
                for m, name in [('precision','precision'), ('pooled_recall','pooled_recall'), ('reciprocal_rank','mrr'), ('ndcg','ndcg')]:
                    vals = [r[m] for r in rows if r[m] is not None]
                    item[name] = round(statistics.mean(vals), 6) if vals else None
                summary.append(item)
    write_csv(out/'per_query_metrics.csv', details, list(details[0]))
    write_csv(out/'metrics_summary.csv', summary, list(summary[0]))
    write_json(out/'metrics_summary.json', {'judged_pairs': len(expected), 'queries': len(experiment['queries']),
                'relevant_definition': 'grade >= 1', 'recall': 'pooled, not corpus-wide',
                'no_relevant_pool': 'recall and nDCG undefined/excluded; precision and MRR zero', 'results': summary})
    print('\nOverall macro-averaged retrieval results:')
    for r in summary:
        if r['scope']=='overall':
            print(f"{r['method']:5} @ {r['k']:2} | P={r['precision']} | pooled R={r['pooled_recall']} | MRR={r['mrr']} | nDCG={r['ndcg']}")
    print(f'\nSaved metrics in {out}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['collect', 'score'])
    p.add_argument('--out', default='retrieval_evaluation_results')
    p.add_argument('--url', default='http://127.0.0.1:8000/api/query')
    p.add_argument('--depth', type=int, choices=[10,20], default=10)
    p.add_argument('--judgments', help='Optional path to final/adjudicated judgment CSV')
    a = p.parse_args()
    (collect if a.stage=='collect' else score)(a)


if __name__ == '__main__':
    main()
