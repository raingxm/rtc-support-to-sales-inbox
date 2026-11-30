"""Check evidence recall against the imported, official Web SDK corpus."""

import argparse
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic

from dotenv import load_dotenv

from api.document_search import search, verified_at, web_corpus
from api.inbox import DocumentationPage
from api.model_analyzer import configured_analyzer
from api.trtc_documents import DEFAULT_INDEX, TrtcDocuments
from api.trtc_topics import candidates, is_chinese, web_sdk_version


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
    ("iframe-en", "My mic works on the page by itself. In an iframe I get a Permission denied error. What should I check?", (EN_FAQ,), "microphone; camera; display-capture;"),
    ("autoplay-en", "I can see the other person, but I only hear them after clicking the page. What should I check?",
     (EN_FAQ, "https://trtc.io/document/59666"), "autoplay policy"),
    ("offscreen-tiles-en", TILES_QUESTION, (TILES_GUIDE,), "Starting with version 5.4.0"),
)
TILES_OLD_QUESTION = TILES_QUESTION.replace("5.4.0", "5.3.x")
MUST_ABSTAIN = (
    "Did my TRTC account finish uploading the screen share recording from this morning?",
    "How do I capture system audio in the Agora Web SDK?",
    "Can I use systemAudio in TRTC Web SDK v4?",
)


async def evaluate_answers(documents: TrtcDocuments) -> int:
    misses = 0
    cases = [(name, [previous, latest] if previous else [latest], True) for name, latest, previous, _ in CASES]
    cases.extend((name, [question], True) for name, question, _, _ in FAQ_CASES)
    cases.extend((f"abstain-{i}", [question], False) for i, question in enumerate(MUST_ABSTAIN, 1))
    for name, messages, should_answer in cases:
        start = monotonic()
        result = await documents.open_turn(messages)
        print(f"\n{name} ({monotonic() - start:.2f}s)")
        if isinstance(result, DocumentationPage):
            print(result.explanation)
            print(f"{result.url}\n{result.quote}")
            for citation in result.additional_citations:
                print(f"{citation.url}\n{citation.quote}")
        else:
            print("No cited answer.")
        misses += isinstance(result, DocumentationPage) != should_answer
    print("Review the answer and citations for factual accuracy, applicability and completeness.")
    return misses


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--live-answers", action="store_true", help="Also run the configured model and verify official pages.")
    args = parser.parse_args()
    if not args.index.is_file():
        parser.error("Import the Web SDK corpus first.")
    misses = 0
    sources, rules = web_corpus()
    with closing(sqlite3.connect(args.index)) as connection:
        for name, latest, previous, required in CASES:
            context = [previous, latest] if previous else [latest]
            legacy = len(candidates(context))
            excerpts = search(connection, latest, previous, "zh" if is_chinese(latest) else "en", sources=sources,
                              version=web_sdk_version(context), section_versions=rules)
            ranks = {text: next((i for i, item in enumerate(excerpts, 1) if text in item.text), None) for text in required}
            misses += sum(rank is None for rank in ranks.values())
            print(f"{name}: legacy candidates={legacy}, evidence ranks={ranks}")
        for name, question, urls, quote in FAQ_CASES:
            version = web_sdk_version([question])
            excerpts = search(connection, question, "", "zh" if is_chinese(question) else "en", sources=sources,
                              version=version, section_versions=rules)
            rank = next((i for i, item in enumerate(excerpts, 1) if item.url in urls and quote in item.text), None)
            if rank is not None:
                print(f"{name}: evidence rank={rank}")
                continue
            if any(verified_at(connection, url, quote, version, rules) for url in urls):
                reason = "outside top 12"
            elif any(verified_at(connection, url, quote, None, ()) for url in urls):
                reason = "excluded by SDK version"
            elif any(connection.execute("SELECT 1 FROM document_passages WHERE url = ?", (url,)).fetchone()
                     for url in urls):
                reason = "source indexed, expected text absent"
            else:
                reason = "source not indexed"
            print(f"{name}: {reason}")
            misses += 1
        old_version = (5, 3, 0)
        old_results = search(connection, TILES_OLD_QUESTION, "", "en", sources=sources,
                             version=web_sdk_version([TILES_OLD_QUESTION]), section_versions=rules)
        leaked = any(rule.covers(item.url, item.section) for rule in rules if rule.minimum > old_version
                     for item in old_results)
        print(f"offscreen-tiles-en 5.3.x: {'old-version leak' if leaked else '5.4.0 instructions excluded'}")
        misses += leaked
    if misses:
        parser.exit(1, f"Missing {misses} required evidence items.\n")
    if args.live_answers:
        load_dotenv(DEFAULT_INDEX.parents[1] / ".env", override=False)
        analyzer = configured_analyzer()
        if analyzer is None:
            parser.error("--live-answers requires a configured model key.")
        misses = asyncio.run(evaluate_answers(TrtcDocuments(
            args.index, sources=sources, section_versions=rules, answer=analyzer.answer_from_documents,
        )))
        if misses:
            parser.exit(1, f"{misses} cases answered or abstained unexpectedly.\n")


if __name__ == "__main__":
    main()
