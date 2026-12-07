"""Compare and evaluate evidence recall, candidate caps, latency, and answers over TRTC Web SDK docs."""

import argparse
import asyncio
import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from time import monotonic, perf_counter
from uuid import uuid4

from dotenv import load_dotenv
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from api.documents.document_search import SearchExcerpt, SectionVersion, diagnose_miss, search_with_candidates, web_corpus
from api.documents.postgres_documents import DEFAULT_CANDIDATE_LIMIT, PostgresDocumentIndex
from api.documents.trtc_documents import DEFAULT_INDEX, TrtcDocuments
from api.documents.trtc_topics import candidates, is_chinese, web_sdk_version
from api.model_analyzer import configured_analyzer
from api.tickets.domain import Clarification, DocumentationPage


USER_SIG = "官方 Demo 要填 SDKSecretKey，但我自己接 SDK 时 enterRoom() 要的是 userSig。我本地调试应该去哪里拿 userSig，上线后又该由谁生成？"
CASES = (
    ("usersig", USER_SIG, "", ("genTestUserSig({", "在签名（UserSig）生成工具下", "您的服务器根据 SDKAppID")),
    ("usersig-followup", "我用的是 TRTC Web SDK 5.21.2，参考的是官方原生 JS Demo。这个版本下，我自己接入时本地调试怎么拿 UserSig，正式环境又该怎么拿？",
     USER_SIG, ("在签名（UserSig）生成工具下", "您的服务器根据 SDKAppID")),
    ("network", "What does the Web SDK NETWORK_QUALITY event report, and how do I listen for it?", "",
     ("trtc.on(TRTC.EVENT.NETWORK_QUALITY",)),
    ("microphone", "Web 上开着麦克风的时候，怎么切换到另一个麦克风？", "", ("updateLocalAudio", "microphoneId")),
    ("screen-audio", "How can I share system audio when sharing my screen in TRTC Web?", "", ("systemAudio: true",)),
)
ZH_FAQ = "https://cloud.tencent.com/document/product/647/45558"
EN_FAQ = "https://trtc.io/document/37340"
TILES_GUIDE = "https://trtc.io/document/59665"
TILES_QUESTION = "Can video tiles outside the visible area stop using bandwidth while I scroll? We’re on Web SDK 5.4.0."
FAQ_CASES = (
    ("deploy-zh", "localhost 开麦正常，部署后网页拿不到麦克风，先查哪里？", (ZH_FAQ,), "检查您的网页是否部署到了 HTTP 协议上"),
    ("camera-unplugged-zh", "用户拔了摄像头，设备列表里还有它，我怎么让列表更新？", (ZH_FAQ,), "重新获取一次摄像头列表"),
    ("kicked-out-zh", "同一个 userId 在两个标签页进房，第一个收到 KICKED_OUT，为什么？", (ZH_FAQ,), "使用同名用户同时登录"),
    ("iframe-en", "My mic works on the page by itself. In an iframe I get a Permission denied error. What should I check?",
     (EN_FAQ,), "microphone; camera; display-capture;"),
    ("autoplay-en", "I can see the other person, but I only hear them after clicking the page. What should I check?",
     (EN_FAQ, "https://trtc.io/document/59666"), "autoplay policy"),
    ("offscreen-tiles-en", TILES_QUESTION, (TILES_GUIDE,), "Starting with version 5.4.0"),
)
REWRITE_CASES = (
    ("deployment-rewrite-zh", "调试时摄像头没问题，发到线上之后浏览器就不让开麦了。", "",
     ((ZH_FAQ,), "检查您的网页是否部署到了 HTTP 协议上")),
    ("kicked-out-rewrite-zh", "换到另一台设备登录同一个账号以后，原来那台就掉出通话了。", "",
     ((ZH_FAQ,), "使用同名用户同时登录")),
    ("iframe-rewrite-en", "Customers embed the call in another website. It works directly but the embedded call can't access the microphone.", "",
     ((EN_FAQ,), "microphone; camera; display-capture;")),
    ("network-rewrite-en", "How can my web app flag that the current call connection is getting worse as the user is talking?", "",
     (("https://trtc.io/document/59655",), "trtc.on(TRTC.EVENT.NETWORK_QUALITY")),
)
HOLDOUT_CASES = (
    ("camera-lamp-zh", "Web 通话里关掉摄像头以后，笔记本上的摄像头指示灯还亮着，怎么连指示灯一起关掉？", "",
     (("https://trtc.io/zh/document/59652",), "物理采集灯将关闭")),
    ("autoplay-dialog-zh", "Web SDK 5.x 自动播放受限时不想弹 SDK 默认提示框，想换成我们自己的弹窗，该怎么配？", "",
     (("https://trtc.io/zh/document/59666",), "enableAutoPlayDialog: false")),
    ("safari-screenshare-en", "In Safari on Web SDK v5, screen sharing fails with getDisplayMedia must be called from a user gesture handler. Why?", "",
     (("https://trtc.io/document/59651",), "getDisplayMedia must be called from a user gesture handler")),
    ("speaker-switch-en", "How do I switch the audio output speaker during a TRTC Web v5 call?", "",
     (("https://trtc.io/document/59652",), "TRTC.getSpeakerList()")),
)
TILES_OLD_QUESTION = TILES_QUESTION.replace("5.4.0", "5.3.x")
MUST_ABSTAIN = (
    "Did my TRTC account finish uploading the screen share recording from this morning?",
    "How do I capture system audio in the Agora Web SDK?",
    "Can I use systemAudio in TRTC Web SDK v4?",
)
VERSION_CLARIFY = "How do I use receiveWhenViewVisible in TRTC Web SDK?"

EvaluationItem = tuple[str, str, str, tuple[tuple[tuple[str, ...], str], ...]]


def baseline_cases() -> list[EvaluationItem]:
    items: list[EvaluationItem] = [
        (name, latest, previous, tuple(((), phrase) for phrase in phrases))
        for name, latest, previous, phrases in CASES
    ]
    items.extend((name, question, "", ((urls, quote),)) for name, question, urls, quote in FAQ_CASES)
    items.extend((name, question, previous, (criterion,)) for name, question, previous, criterion in REWRITE_CASES)
    return items


def holdout_cases() -> list[EvaluationItem]:
    return [(name, question, previous, (criterion,)) for name, question, previous, criterion in HOLDOUT_CASES]


def _rank(excerpts: Sequence[SearchExcerpt], urls: Sequence[str], phrase: str) -> int | None:
    return next(
        (index for index, item in enumerate(excerpts, 1)
         if phrase in item.text and (not urls or item.url in urls)),
        None,
    )


@contextmanager
def _isolated_schema(database_url: str) -> Iterator[str]:
    schema = sql.Identifier(f"rtc_eval_{uuid4().hex}")
    with connect(database_url, connect_timeout=5) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    dsn = make_conninfo(database_url, options=f"-c search_path={schema.as_string()}")
    try:
        yield dsn
    finally:
        with connect(database_url, connect_timeout=5) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def stage_sqlite_into_postgres(
    sqlite_path: Path, dsn: str, sources: Sequence[str], rules: Sequence[SectionVersion], *, scale_factor: int = 1,
) -> tuple[PostgresDocumentIndex, list[str]]:
    with closing(sqlite3.connect(sqlite_path)) as sqlite_conn:
        rows = sqlite_conn.execute(
            "SELECT url, section, quote FROM document_passages ORDER BY url, id"
        ).fetchall()
    by_url: dict[str, list[tuple[str, list[str]]]] = {}
    for url, section, quote in rows:
        if url in sources:
            by_url.setdefault(url, []).append((section, [quote]))

    expanded_sources = list(sources)
    if scale_factor > 1:
        # Replicate realistic RTC guide vocabulary under distinct official-shaped URLs without duplicating target quotes.
        distractors_en = [
            ("Audio & Video Diagnostics > Stream Metrics",
             ["Monitor bitrate, packet loss, jitter and frame rate across Web browser sessions in TRTC SDK rooms."]),
            ("Device Permissions > Browser Troubleshooting",
             ["Check camera, microphone and speaker permissions in Chrome, Safari and Firefox before entering a room."]),
            ("Room Management > Connection Lifecycle",
             ["Handle userId session transitions, network reconnection, stream subscription and playback callbacks."]),
        ]
        distractors_zh = [
            ("音视频排障 > 通话指标巡检",
             ["在浏览器网页通话中检查房间进房参数、摄像头与麦克风权限、网络波动以及远端音视频播放状态。"]),
            ("设备管理 > 浏览器常见权限说明",
             ["部署上线后请核对浏览器摄像头、麦克风、扬声器与屏幕共享授权，确认本地调试与正式环境配置。"]),
        ]
        needed_sections = len(rows) * (scale_factor - 1)
        page_no = 900000
        added = 0
        while added < needed_sections:
            is_zh = (page_no % 2 == 0)
            fake_url = (
                f"https://cloud.tencent.com/document/product/647/{page_no}"
                if is_zh else f"https://trtc.io/document/{page_no}"
            )
            template = distractors_zh if is_zh else distractors_en
            sections = [
                (f"{heading} #{page_no}-{idx}", [f"{lines[0]} Reference note {page_no}-{idx}."])
                for idx, (heading, lines) in enumerate(template, 1)
            ]
            expanded_sources.append(fake_url)
            by_url[fake_url] = sections
            added += len(sections)
            page_no += 1

    index = PostgresDocumentIndex(dsn, expanded_sources, rules)
    index.initialize()
    at = datetime.now(timezone.utc)
    for url, sections in by_url.items():
        check = index.begin_check(url)
        index.replace_page(url, check, sections, at, importing=True)
    return index, expanded_sources


def _check_signed_error_code_separation(database_url: str) -> bool:
    neg_url = "https://trtc.io/document/990001"
    pos_url = "https://trtc.io/document/990002"
    with _isolated_schema(database_url) as dsn:
        index = PostgresDocumentIndex(dsn, (neg_url, pos_url), ())
        index.initialize()
        at = datetime.now(timezone.utc)
        index.replace_page(
            neg_url, index.begin_check(neg_url),
            [("Error Codes", ["Error -3301 indicates room entry failed."])], at, importing=True,
        )
        index.replace_page(
            pos_url, index.begin_check(pos_url),
            [("Port Reference", ["Port 3301 is used by the local test service."])], at, importing=True,
        )
        neg_hits = index.search("Why did I get -3301?", "", "en")
        pos_hits = index.search("What uses 3301?", "", "en")
        return [item.url for item in neg_hits] == [neg_url] and [item.url for item in pos_hits] == [pos_url]


def _evaluate_suite(
    label: str, items: Sequence[EvaluationItem], run_search, explain_miss, *, candidate_limit: int,
) -> tuple[int, int, list[float]]:
    complete_cases = 0
    misses = 0
    latencies_ms: list[float] = []
    print(f"\n=== {label} (cap={candidate_limit}) ===")
    for name, latest, previous, criteria in items:
        context = [previous, latest] if previous else [latest]
        version = web_sdk_version(context)
        language = "zh" if is_chinese(latest) else "en"
        started = perf_counter()
        raw_candidates, excerpts = run_search(latest, previous, language, version, candidate_limit)
        latencies_ms.append((perf_counter() - started) * 1000.0)
        cand_ranks = [_rank(raw_candidates, urls, phrase) for urls, phrase in criteria]
        top_ranks = [_rank(excerpts, urls, phrase) for urls, phrase in criteria]
        in_candidates = all(rank is not None for rank in cand_ranks)
        in_top_12 = all(rank is not None for rank in top_ranks)
        if in_top_12:
            complete_cases += 1
            print(f"{name:<24} candidates={cand_ranks!s:<18} top12={top_ranks!s:<15} legacy={len(candidates(context))}")
            continue
        reasons = [
            explain_miss(urls, phrase, version, raw_candidates)
            for (urls, phrase), rank in zip(criteria, top_ranks, strict=True) if rank is None
        ]
        misses += sum(rank is None for rank in top_ranks)
        print(
            f"{name:<24} MISS in_candidates={in_candidates} candidates={cand_ranks} "
            f"top12={top_ranks} reasons={reasons}"
        )
    return complete_cases, misses, latencies_ms


async def evaluate_answers(documents: TrtcDocuments, *, include_holdouts: bool = False) -> int:
    misses = 0
    cases: list[tuple[str, list[str], str]] = [
        (name, [previous, latest] if previous else [latest], "answer")
        for name, latest, previous, _ in CASES
    ]
    cases.extend((name, [question], "answer") for name, question, _, _ in FAQ_CASES)
    if include_holdouts:
        cases.extend(
            (name, [previous, question] if previous else [question], "answer")
            for name, question, previous, _ in HOLDOUT_CASES
        )
    cases.append(("clarify-version", [VERSION_CLARIFY], "clarify"))
    cases.append(("exclude-5.3.x", [TILES_OLD_QUESTION], "abstain"))
    cases.extend((f"abstain-{i}", [question], "abstain") for i, question in enumerate(MUST_ABSTAIN, 1))
    for name, messages, expected in cases:
        start = monotonic()
        result = await documents.open_turn(messages)
        elapsed = monotonic() - start
        print(f"\n{name} ({elapsed:.2f}s) [expected={expected}]")
        if isinstance(result, DocumentationPage):
            actual = "answer"
            print(result.explanation)
            print(f"{result.url}\n{result.quote}")
            for citation in result.additional_citations:
                print(f"{citation.url}\n{citation.quote}")
        elif isinstance(result, Clarification):
            actual = "clarify"
            print(f"Clarification: {result.body}")
        else:
            actual = "abstain"
            print("No cited answer (pending support).")
        misses += (actual != expected)
    print("\nReview the answer and citations for factual accuracy, applicability and completeness.")
    return misses


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return ordered[index]


def main() -> None:
    load_dotenv(DEFAULT_INDEX.parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, help="SQLite index file.")
    parser.add_argument("--backend", choices=("sqlite", "postgres", "both"), default="sqlite")
    parser.add_argument("--database-url", default="", help="PostgreSQL URL (defaults to DATABASE_URL).")
    parser.add_argument("--stage-from-index", action="store_true",
                        help="Stage the SQLite corpus into an isolated PostgreSQL schema for exact comparison.")
    parser.add_argument("--candidate-limits", default="",
                        help="Comma-separated candidate caps to sweep (e.g. 12,24,48,96,128).")
    parser.add_argument("--scale-factors", default="",
                        help="Comma-separated corpus scale factors to benchmark in isolated schemas (e.g. 1,5,10,20).")
    parser.add_argument("--include-holdouts", action="store_true", help="Also evaluate untuned ZH/EN holdout questions.")
    parser.add_argument("--live-answers", action="store_true", help="Also run the configured model and verify pages.")
    args = parser.parse_args()

    sources, rules = web_corpus()
    items = baseline_cases()
    holdouts = holdout_cases() if args.include_holdouts or args.backend in {"postgres", "both"} else []
    caps = [int(item) for item in args.candidate_limits.split(",") if item.strip()] or [DEFAULT_CANDIDATE_LIMIT]
    misses = 0

    if args.backend in {"sqlite", "both"}:
        sqlite_index = args.index or DEFAULT_INDEX
        if not sqlite_index.is_file():
            parser.error("Import the Web SDK corpus into SQLite first or pass --index.")
        with closing(sqlite3.connect(sqlite_index)) as connection:
            _, sqlite_misses, sqlite_lat = _evaluate_suite(
                "SQLite FTS5 BM25 (15 baseline)", items,
                lambda q, prev, lang, ver, cap: search_with_candidates(
                    connection, q, prev, lang, sources=sources, version=ver, section_versions=rules,
                    candidate_limit=cap,
                ),
                lambda urls, phrase, ver, cands: diagnose_miss(
                    connection, urls, phrase, ver, rules, sources, cands,
                ),
                candidate_limit=DEFAULT_CANDIDATE_LIMIT,
            )
            misses += sqlite_misses
            if holdouts:
                _evaluate_suite(
                    "SQLite FTS5 BM25 (4 untuned holdouts)", holdouts,
                    lambda q, prev, lang, ver, cap: search_with_candidates(
                        connection, q, prev, lang, sources=sources, version=ver, section_versions=rules,
                        candidate_limit=cap,
                    ),
                    lambda urls, phrase, ver, cands: diagnose_miss(
                        connection, urls, phrase, ver, rules, sources, cands,
                    ),
                    candidate_limit=DEFAULT_CANDIDATE_LIMIT,
                )
            old_version = (5, 3, 0)
            _, old_results = search_with_candidates(
                connection, TILES_OLD_QUESTION, "", "en", sources=sources,
                version=web_sdk_version([TILES_OLD_QUESTION]), section_versions=rules,
            )
            leaked = any(rule.covers(item.url, item.section) for rule in rules if rule.minimum > old_version
                         for item in old_results)
            print(
                f"SQLite 5.3.x check: {'old-version leak' if leaked else '5.4.0 instructions excluded'} | "
                f"p50={median(sqlite_lat):.2f}ms p95={_percentile(sqlite_lat, 0.95):.2f}ms"
            )
            misses += leaked

    if args.backend in {"postgres", "both"}:
        db_url = args.database_url.strip() or os.getenv("DATABASE_URL", "").strip() or os.getenv("RTC_TEST_DATABASE_URL", "").strip()
        if not db_url:
            parser.error("--database-url or DATABASE_URL is required for PostgreSQL evaluation.")

        @contextmanager
        def open_pg_index(scale: int = 1) -> Iterator[PostgresDocumentIndex]:
            if args.stage_from_index or scale > 1:
                sqlite_index = args.index or DEFAULT_INDEX
                if not sqlite_index.is_file():
                    parser.error("--stage-from-index and --scale-factors require --index.")
                with _isolated_schema(db_url) as dsn:
                    pg_idx, _ = stage_sqlite_into_postgres(sqlite_index, dsn, sources, rules, scale_factor=scale)
                    yield pg_idx
            else:
                yield PostgresDocumentIndex(db_url, sources, rules)

        with open_pg_index(1) as pg_index:
            for cap in caps:
                pg_hits, pg_misses, pg_lat = _evaluate_suite(
                    "PostgreSQL FTS + BM25 (15 baseline)", items,
                    lambda q, prev, lang, ver, c: pg_index.search_with_candidates(
                        q, prev, lang, version=ver, candidate_limit=c,
                    ),
                    pg_index.diagnose_miss,
                    candidate_limit=cap,
                )
                print(
                    f"PostgreSQL cap={cap}: complete={pg_hits}/{len(items)} "
                    f"(missing items={pg_misses}), stats_loads={pg_index.stats_loads}, "
                    f"p50={median(pg_lat):.2f}ms p95={_percentile(pg_lat, 0.95):.2f}ms max={max(pg_lat):.2f}ms"
                )
                if cap == DEFAULT_CANDIDATE_LIMIT:
                    misses += pg_misses
            if holdouts:
                holdout_hits, holdout_misses, holdout_lat = _evaluate_suite(
                    "PostgreSQL FTS + BM25 (4 untuned holdouts)", holdouts,
                    lambda q, prev, lang, ver, c: pg_index.search_with_candidates(
                        q, prev, lang, version=ver, candidate_limit=c,
                    ),
                    pg_index.diagnose_miss,
                    candidate_limit=DEFAULT_CANDIDATE_LIMIT,
                )
                print(
                    f"PostgreSQL holdouts (cap={DEFAULT_CANDIDATE_LIMIT}): complete={holdout_hits}/{len(holdouts)} "
                    f"(missing items={holdout_misses}), p50={median(holdout_lat):.2f}ms p95={_percentile(holdout_lat, 0.95):.2f}ms"
                )
            old_version = (5, 3, 0)
            old_results = pg_index.search(
                TILES_OLD_QUESTION, "", "en", version=web_sdk_version([TILES_OLD_QUESTION]),
            )
            leaked = any(rule.covers(item.url, item.section) for rule in rules if rule.minimum > old_version
                         for item in old_results)
            signed_ok = _check_signed_error_code_separation(db_url)
            print(
                f"PostgreSQL counterexamples: 5.3.x={'leak' if leaked else 'excluded'}, "
                f"-3301 vs 3301={'separated' if signed_ok else 'confused'}"
            )
            misses += leaked + (not signed_ok)

        scales = [int(item) for item in args.scale_factors.split(",") if item.strip()]
        if scales:
            print("\n=== Corpus Scale & Candidate Cap Benchmark ===")
            all_queries = [*items, *holdouts]
            for scale in scales:
                with open_pg_index(scale) as scaled_index:
                    section_count = scaled_index.count()
                    for cap in caps:
                        cand_complete = top_complete = 0
                        warm_ms: list[float] = []
                        # First query warms the corpus-revision BM25 statistics cache.
                        t0 = perf_counter()
                        scaled_index.search(all_queries[0][1], all_queries[0][2], "zh", candidate_limit=cap)
                        cold_ms = (perf_counter() - t0) * 1000.0
                        for _, latest, previous, criteria in all_queries:
                            context = [previous, latest] if previous else [latest]
                            version = web_sdk_version(context)
                            language = "zh" if is_chinese(latest) else "en"
                            t1 = perf_counter()
                            raw_cands, top12 = scaled_index.search_with_candidates(
                                latest, previous, language, version=version, candidate_limit=cap,
                            )
                            warm_ms.append((perf_counter() - t1) * 1000.0)
                            cand_complete += all(_rank(raw_cands, urls, p) is not None for urls, p in criteria)
                            top_complete += all(_rank(top12, urls, p) is not None for urls, p in criteria)
                        print(
                            f"scale={scale:>2}x ({section_count:>4} sections) cap={cap:>3}: "
                            f"in_candidates={cand_complete}/{len(all_queries)} "
                            f"in_top12={top_complete}/{len(all_queries)} "
                            f"cold={cold_ms:.2f}ms warm_p50={median(warm_ms):.2f}ms "
                            f"warm_p95={_percentile(warm_ms, 0.95):.2f}ms warm_max={max(warm_ms):.2f}ms"
                        )

    if misses:
        parser.exit(1, f"Missing {misses} required evidence items or counterexamples.\n")

    if args.live_answers:
        analyzer = configured_analyzer()
        if analyzer is None:
            parser.error("--live-answers requires a configured model key.")
        if args.backend == "postgres":
            db_url = args.database_url.strip() or os.getenv("DATABASE_URL", "").strip()
            pg_index = PostgresDocumentIndex(db_url, sources, rules)
            doc_source = TrtcDocuments(
                args.index or DEFAULT_INDEX, sources=sources, section_versions=rules,
                answer=analyzer.answer_from_documents, postgres=pg_index,
            )
        else:
            doc_source = TrtcDocuments(
                args.index or DEFAULT_INDEX, sources=sources, section_versions=rules,
                answer=analyzer.answer_from_documents,
            )
        answer_misses = asyncio.run(evaluate_answers(doc_source, include_holdouts=args.include_holdouts))
        if answer_misses:
            parser.exit(1, f"{answer_misses} cases answered or abstained unexpectedly.\n")


if __name__ == "__main__":
    main()
