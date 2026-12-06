"""Run the RAG evaluation set and store recall/MRR per case.

    uv run python -m scripts.eval_rag            # run + store in agent.eval_runs
    uv run python -m scripts.eval_rag --no-store --limit-cases 10
"""

import argparse
import asyncio
import subprocess
from collections import defaultdict

from sqlalchemy import select

from app.core.masking import mask_log_value
from app.db.models.agent import EvalCase, EvalResult, EvalRun
from app.db.session import dispose_engine, get_session_factory
from app.rag.retriever import hybrid_search
from app.services.masking import refresh_global_masker


def _git_sha() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit-cases", type=int, default=0)
    parser.add_argument("--limit", type=int, default=10, help="retrieved per question")
    parser.add_argument("--no-store", action="store_true")
    args = parser.parse_args()

    factory = get_session_factory()
    async with factory() as db:
        await refresh_global_masker(db)
        cases = (
            await db.execute(select(EvalCase).order_by(EvalCase.id))
        ).scalars().all()
        if args.limit_cases:
            cases = cases[: args.limit_cases]
        if not cases:
            print("no eval cases; run scripts.seed_eval_cases first")
            return 1

        run = EvalRun(git_sha=_git_sha(), status="running")
        if not args.no_store:
            db.add(run)
            await db.flush()

        results = []
        per_category: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
        for case in cases:
            expected = set((case.expected_sources or {}).get("source_keys") or [])
            hits = await hybrid_search(
                db, case.question, scope=None, limit=args.limit, use_rerank=False
            )
            keys = [hit.source_key for hit in hits]
            ranks = [index + 1 for index, key in enumerate(keys) if key in expected]
            first_rank = min(ranks) if ranks else None
            recall5 = 1.0 if first_rank and first_rank <= 5 else 0.0
            recall10 = 1.0 if first_rank and first_rank <= 10 else 0.0
            mrr = 1.0 / first_rank if first_rank else 0.0
            per_category[case.category].append((recall5, recall10, mrr))
            results.append(
                {
                    "case_id": case.id,
                    "recall5": recall5,
                    "recall10": recall10,
                    "mrr": mrr,
                    "retrieved": keys,
                }
            )
            if not args.no_store:
                db.add(
                    EvalResult(
                        eval_run_id=run.id,
                        case_id=case.id,
                        retrieved={"source_keys": keys},
                        recall_at_5=recall5,
                        recall_at_10=recall10,
                        mrr=mrr,
                    )
                )
            mark = "✓" if recall5 else ("~" if recall10 else "✗")
            print(
                f"{mark} {case.id} rank={first_rank} "
                f"{mask_log_value(case.question[:48])}"
            )

        metrics: dict[str, dict] = {}
        for category, values in per_category.items():
            count = len(values)
            metrics[category] = {
                "cases": count,
                "recall@5": round(sum(v[0] for v in values) / count, 4),
                "recall@10": round(sum(v[1] for v in values) / count, 4),
                "mrr": round(sum(v[2] for v in values) / count, 4),
            }
        total = len(results)
        overall = {
            "cases": total,
            "recall@5": round(sum(r["recall5"] for r in results) / total, 4),
            "recall@10": round(sum(r["recall10"] for r in results) / total, 4),
            "mrr": round(sum(r["mrr"] for r in results) / total, 4),
        }
        metrics["overall"] = overall

        print("\n== RAG eval ==")
        for key, value in metrics.items():
            print(f"{key:9s} cases={value['cases']:3d} recall@5={value['recall@5']:.3f} "
                  f"recall@10={value['recall@10']:.3f} mrr={value['mrr']:.3f}")

        if not args.no_store:
            from datetime import UTC, datetime

            run.status = "done"
            run.finished_at = datetime.now(UTC)
            run.metrics = metrics
            await db.commit()
        else:
            await db.rollback()

    await dispose_engine()
    threshold_ok = overall["recall@10"] >= 0.85
    print(f"threshold recall@10>=0.85: {'PASS' if threshold_ok else 'FAIL'}")
    return 0 if threshold_ok else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
