"""NX-E06. 같은 고정 벡터·필터에서 정확 검색과 강제 HNSW의 계획을 확인한다."""

import json
import os
import re
import subprocess
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from scripts.meeting_replay.database import isolated_sessions


def ann_recall(exact, approximate):
    return len(set(exact) & set(approximate)) / len(exact) if exact else None


def percentile(values, p):
    return sorted(values)[int(np.ceil(len(values) * p)) - 1]


def measure(conn, n, repeat):
    rng = np.random.default_rng(81)

    def vector():
        return json.dumps(rng.normal(size=768).round(5).tolist(), separators=(",", ":"))

    # SQL에는 생성한 숫자만 사용한다. 방과 시간 필터는 두 경로에서 동일하다.
    conn.execute(
        "CREATE TEMP TABLE bench (id int, room int, topic int, arrived int, embedding vector(768))"
    )
    with conn.cursor().copy("COPY bench FROM STDIN") as copy:
        for i in range(n):
            copy.write_row(
                (i, 1 if i % 20 == 0 else 2 if i % 2 else 3, i % 3, i, vector())
            )
    conn.execute("ANALYZE bench")
    conn.execute("SET LOCAL max_parallel_maintenance_workers=0")
    conn.execute("SET LOCAL maintenance_work_mem='128MB'")
    sql = "SELECT id FROM bench WHERE room=%s AND arrived < %s ORDER BY embedding <=> %s::vector LIMIT 5"
    queries = [vector() for _ in range(12)]
    writes = [vector() for _ in range(12)]
    exact = {}
    output = []
    plans = {}
    for name, m, efc, ef in [
        ("exact", 0, 0, 0),
        ("default", 16, 64, 40),
        ("ef120", 16, 64, 120),
        ("rebuild", 24, 96, 120),
    ]:
        info = {
            "n": n,
            "repeat": repeat,
            "method": name,
            "m": m,
            "ef_construction": efc,
            "ef_search": ef,
        }
        if name in ("default", "rebuild"):
            if name == "rebuild":
                conn.execute("DROP INDEX pg_temp.bench_idx")
            start = perf_counter()
            conn.execute(
                f"CREATE INDEX bench_idx ON bench USING hnsw (embedding vector_cosine_ops) WITH (m={m},ef_construction={efc})"
            )
            info["build_s"] = round(perf_counter() - start, 5)
        info["disk_mb"] = conn.execute(
            "SELECT pg_indexes_size('pg_temp.bench')/1e6::float"
        ).fetchone()[0]
        if ef:
            conn.execute(f"SET LOCAL hnsw.ef_search={ef}")
        for room, selectivity in ((1, 5), (2, 50)):
            args = (room, n, queries[0])

            def plan(query):
                data = conn.execute(
                    "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) " + query,
                    args,
                    prepare=False,
                ).fetchone()[0][0]
                return json.loads(
                    re.sub(r"\[[-0-9.,e+]{500,}\]", "[vector-768]", json.dumps(data))
                )

            conn.execute("SET LOCAL enable_seqscan=on")
            natural = plan(sql)
            legacy = plan(
                sql.replace("ORDER BY", "ORDER BY CASE WHEN topic=1 THEN 0 ELSE 1 END,")
            )
            if ef:
                conn.execute("SET LOCAL enable_seqscan=off")
            times = []
            recalls = []
            ids = []
            for i, v in enumerate(queries):
                start = perf_counter()
                current = [r[0] for r in conn.execute(sql, (room, n, v), prepare=False)]
                times.append(round(1000 * (perf_counter() - start), 4))
                if not ef:
                    exact[room, i] = current
                recalls.append(ann_recall(exact[room, i], current))
                ids.append(current)
            actual = plan(sql)
            if ef and "bench_idx" not in str(actual):
                raise AssertionError("HNSW plan missing")
            if repeat == 1:
                plans[f"{n}-{name}-{selectivity}"] = {
                    "natural": natural,
                    "legacy": legacy,
                    "measured": actual,
                }
            rss_file = Path(f"/proc/{conn.info.backend_pid}/status")
            rss = None
            if rss_file.exists():
                rss = next(
                    (
                        int(x.split()[1]) * 1024 / 1e6
                        for x in rss_file.read_text().splitlines()
                        if x.startswith("VmRSS:")
                    ),
                    None,
                )
            output.append(
                dict(
                    **info,
                    selectivity=selectivity,
                    backend_rss_mb=rss,
                    first_ms=times[0],
                    warm_p50_ms=median(times[1:]),
                    warm_p95_ms=percentile(times[1:], 0.95),
                    recall=sum(recalls) / len(recalls),
                    times_ms=times,
                    ids=ids,
                    natural_index="bench_idx" in str(natural),
                    legacy_index="bench_idx" in str(legacy),
                )
            )
    # 쓰기 후 인덱스가 변하므로 조회와 분리하고 설정별 새 복제본에서 잰다.
    for name, m, efc in [("exact", 0, 0), ("default", 16, 64), ("rebuild", 24, 96)]:
        conn.execute("DROP INDEX IF EXISTS pg_temp.bench_idx")
        if m:
            conn.execute(
                f"CREATE INDEX bench_idx ON bench USING hnsw (embedding vector_cosine_ops) WITH (m={m},ef_construction={efc})"
            )
        conn.execute("SAVEPOINT before_writes")
        times = []
        for i, v in enumerate(writes):
            start = perf_counter()
            conn.execute(
                "INSERT INTO bench VALUES (%s,1,1,%s,%s::vector)", (n + i, n + i, v)
            )
            times.append(round(1000 * (perf_counter() - start), 4))
        conn.execute("ROLLBACK TO before_writes")
        for row in output:
            if row["method"] == name or (
                name == "default" and row["method"] == "ef120"
            ):
                row["write_ms"] = times
                row["write_p95_ms"] = percentile(times, 0.95)
    return output, plans


if __name__ == "__main__":
    if os.getenv("NODEXR_CI_POSTGRES") != "1":
        raise RuntimeError("isolated PostgreSQL required")
    results = []
    plans = {}
    for size in (512, 4096):
        for repeat in (1, 2, 3):
            with isolated_sessions() as sessions, sessions() as db:
                rows, details = measure(
                    db.connection().connection.driver_connection, size, repeat
                )
                results.extend(rows)
                plans.update(details)
    out = Path("artifacts/evidence")
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.json").write_text(
        json.dumps(
            dict(
                sha=subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True
                ).strip(),
                rows=results,
            ),
            separators=(",", ":"),
        )
        + "\n"
    )
    (out / "plans.json").write_text(json.dumps(plans, separators=(",", ":")) + "\n")
