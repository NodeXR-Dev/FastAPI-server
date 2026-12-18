"""python -m scripts.run_agent_replay --output artifacts/meeting-replay/suite"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


def publish_summary(report, client):
    """승인한 실행에서 고정된 집계 필드만 보낸다. 개별 이벤트나 검수 내용은 제외한다."""
    client.create_run(
        id=uuid4(),
        end_time=datetime.now(UTC),
        name="NX-E09-suite-v2",
        run_type="chain",
        inputs={"repetitions": report["repetitions"], "level": "L2-fixed"},
        outputs={
            m: {
                k: report["summary"][m][k]
                for k in ("tasks", "successes", "errors", "grounded_rate")
            }
            for m in ("fixed", "rules")
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("artifacts/meeting-replay/suite")
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--approved-judge-model",
        help="승인한 합성 응답·근거만 외부 심사에 전송. 전용 키 필요",
    )
    parser.add_argument("--reviews", type=Path, help="검수한 응답 ID별 true/false JSON")
    parser.add_argument(
        "--publish-approved-summary",
        action="store_true",
        help="승인된 집계만 LangSmith로 전송",
    )
    parser.add_argument(
        "--preview-reviews",
        action="store_true",
        help="합성 응답과 출처를 로컬 터미널에서만 확인",
    )
    args = parser.parse_args()
    if args.preview_reviews and not sys.stdout.isatty():
        parser.error("review preview requires a local terminal")
    if os.environ.get("NODEXR_CI_POSTGRES") != "1":
        parser.error(
            "set NODEXR_CI_POSTGRES=1 for disposable loopback test PostgreSQL only"
        )
    # app 설정을 읽기 전에 테스트 대상으로 고정한다.
    os.environ.update(
        POSTGRES_HOST="127.0.0.1",
        POSTGRES_PORT="5432",
        POSTGRES_DB="test",
        POSTGRES_USER="test",
        POSTGRES_PASSWORD="test",
        DB_ECHO="false",
        DATABASE_URL="postgresql+psycopg://test:test@127.0.0.1:5432/test",
        MINIO_ENDPOINT="localhost:9000",
        MINIO_ACCESS_KEY="test",
        MINIO_SECRET_KEY="test-only",
        OPENAI_API_KEY="test-only",
        GEMINI_API_KEY="test-only",
        MESHY_API_KEY="test-only",
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
        HF_HUB_OFFLINE="1",
    )
    from scripts.meeting_replay.suite import run_suite

    reviews = json.loads(args.reviews.read_bytes()) if args.reviews else {}
    judge = None
    if args.approved_judge_model:
        from scripts.meeting_replay.judge import GroundingJudge

        if not os.getenv("NODEXR_JUDGE_KEY"):
            parser.error("set NODEXR_JUDGE_KEY only for approved external evaluations")
        judge = GroundingJudge(
            args.approved_judge_model, os.environ["NODEXR_JUDGE_KEY"]
        )
    seen = set()

    def preview(item, messages, facts):
        if item["id"] not in seen:
            seen.add(item["id"])
            print(
                json.dumps(
                    {"review": item, "answers": messages, "context": facts},
                    ensure_ascii=False,
                )
            )

    report, runs = asyncio.run(
        run_suite(
            args.output,
            args.repeats,
            reviews=reviews,
            judge=judge,
            preview=preview if args.preview_reviews else None,
        )
    )
    print(json.dumps(report, indent=2))
    if args.publish_approved_summary:
        from langsmith import Client

        client = Client(auto_batch_tracing=False)
        try:
            publish_summary(report, client)
        finally:
            client.close()
    if (
        not report["contracts_ok"]
        or any(r["metrics"]["errors"] for r in runs)
        or any(s["reproducible"] is False for s in report["summary"].values())
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
