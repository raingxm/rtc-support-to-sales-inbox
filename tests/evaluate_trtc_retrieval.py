"""Compare keyword candidates with keyword + multilingual vector retrieval."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from api.documents.trtc_topics import candidates
from tests.trtc_pilot_cases import CASES


_ENCODER = "minishlab/potion-multilingual-128M"
_REVISION = "73908c3438cf03b6a01bcb9611d62b23d0726f08"
_TOP_K = 5


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True, help="An index populated by api.documents.trtc_documents.")
    args = parser.parse_args()
    if not args.index.is_file():
        parser.error("Import the TRTC documents before running retrieval evaluation.")

    from huggingface_hub import snapshot_download
    from model2vec import StaticModel

    with closing(sqlite3.connect(args.index)) as connection:
        corpus = {
            (key, url): quote for key, url, quote in connection.execute(
                "SELECT key, url, quote FROM passages ORDER BY key, url",
            )
        }
    if not corpus:
        parser.error("The index has no passages.")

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
