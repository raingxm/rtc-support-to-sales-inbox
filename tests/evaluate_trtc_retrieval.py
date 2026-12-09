"""Compare keyword candidates with keyword + multilingual vector retrieval."""

import argparse
import os
from uuid import uuid4

from dotenv import load_dotenv
from pathlib import Path
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from api.db.engine import get_engine
from api.db.migrations import upgrade_schema
from api.documents.trtc_topics import candidates
from tests.trtc_pilot_cases import CASES


_ENCODER = "minishlab/potion-multilingual-128M"
_REVISION = "73908c3438cf03b6a01bcb9611d62b23d0726f08"
_TOP_K = 5


def _isolated_quotes(database_url: str) -> dict[tuple[str, str], str]:
    with connect(database_url, connect_timeout=5) as source:
        rows = source.execute(
            "SELECT key, url, quote FROM rtc_document_quotes ORDER BY key, url"
        ).fetchall()
    if not rows:
        return {}
    schema = sql.Identifier(f"rtc_eval_{uuid4().hex}")
    with connect(database_url, connect_timeout=5) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    dsn = make_conninfo(database_url, options=f"-c search_path={schema.as_string()}")
    try:
        upgrade_schema(get_engine(dsn))
        with connect(dsn, connect_timeout=5) as dest:
            pages = sorted({url for _key, url, _quote in rows})
            dest.executemany(
                "INSERT INTO rtc_document_pages (url, check_started) VALUES (%s, 1)",
                [(url,) for url in pages],
            )
            dest.executemany(
                "INSERT INTO rtc_document_quotes (key, url, quote) VALUES (%s, %s, %s)",
                rows,
            )
            stored = dest.execute(
                "SELECT key, url, quote FROM rtc_document_quotes ORDER BY key, url"
            ).fetchall()
        return {(key, url): quote for key, url, quote in stored}
    finally:
        from api.tickets.postgres import dispose_ticket_engines

        dispose_ticket_engines()
        with connect(database_url, connect_timeout=5) as connection:
            connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="", help="PostgreSQL URL (defaults to DATABASE_URL).")
    args = parser.parse_args()
    database_url = args.database_url.strip() or os.getenv("DATABASE_URL", "").strip() or os.getenv("RTC_TEST_DATABASE_URL", "").strip()
    if not database_url:
        parser.error("--database-url, DATABASE_URL, or RTC_TEST_DATABASE_URL is required.")
    try:
        corpus = _isolated_quotes(database_url)
    except Exception as error:
        parser.exit(1, f"Import curated TRTC passages into PostgreSQL before evaluating.\n{error}\n")
    if not corpus:
        parser.error("The PostgreSQL document index has no curated passages.")

    from huggingface_hub import snapshot_download
    from model2vec import StaticModel

    model_folder = snapshot_download(
        _ENCODER, revision=_REVISION, allow_patterns=["*.json", "*.safetensors", "README.md"],
    )
    model = StaticModel.from_pretrained(model_folder)
    vectors = model.encode(list(corpus.values()))
    queries = model.encode([case.question for case in CASES])
    keyword_hits = hybrid_hits = relevant = 0
    print(f"{'Case':<17} {'Keyword rank':<15} {'Hybrid rank':<15}")
    for case, query in zip(CASES, queries, strict=True):
        keyword = [(passage.key, url) for passage, url in candidates([case.question]) if (passage.key, url) in corpus]
        # Keep precise keyword hits first. The experimental hybrid fills remaining
        # positions with cosine-ranked candidates for human inspection.
        cosine_ranked = sorted(zip(corpus, vectors @ query, strict=True), key=lambda item: -item[1])
        hybrid = list(dict.fromkeys([*keyword, *(item[0] for item in cosine_ranked)]))

        def rank(results: list[tuple[str, str]]) -> int | None:
            return next((index for index, item in enumerate(results[:_TOP_K], 1) if item[0] == case.passage), None)

        if case.passage is None:
            print(f"{case.name:<17} {'no match' if not keyword else 'unexpected':<15} {'manual review':<15}")
        else:
            keyword_rank, hybrid_rank = rank(keyword), rank(hybrid)
            relevant += 1
            keyword_hits += keyword_rank is not None
            hybrid_hits += hybrid_rank is not None
            print(f"{case.name:<17} {keyword_rank or 'miss':<15} {hybrid_rank or 'miss':<15}")

    print(f"Relevant passages in top {_TOP_K}: keyword {keyword_hits}/{relevant}, hybrid {hybrid_hits}/{relevant}.")
    print("Run test_customer_docs.py separately to check the answers, verbatim citations, and manual queue.")


if __name__ == "__main__":
    main()
