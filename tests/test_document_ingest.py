import os
from datetime import datetime, timedelta, timezone
from unittest import TestCase, skipUnless
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from api.db.engine import dispose_engines, get_engine
from api.db.migrations import upgrade_schema
from api.documents.postgres import PostgresDocumentIndex

from api.documents.trtc_markdown import MarkdownSource, chunk_markdown, index_url, parse_index, parse_markdown

_TEST_DATABASE_URL = os.getenv("RTC_TEST_DATABASE_URL")


class TrtcIndexTest(TestCase):
    def test_discovers_localized_markdown_under_nested_index_headings(self):
        index = """# RTC Engine
## Platforms
https://trtc.io/ja/llms/rtc-engine/web.txt
## Core SDK
### Client APIs
- [Join a room](https://trtc.io/ja/document/123.md): Description
- [English](https://trtc.io/document/123.md)
- [External](https://example.com/ja/document/123.md)
### FAQs
- [Troubleshooting](/ja/document/456.md)
## All_Platform
- [Privacy policy](/ja/document/789.md)
"""
        self.assertEqual(index_url("ja", "web"), "https://trtc.io/ja/llms/rtc-engine/web.txt")
        self.assertEqual(index_url("en", "general"), "https://trtc.io/llms/rtc-engine.txt")
        api, faq, shared = parse_index(index, "ja", "web")
        self.assertEqual(
            (api.markdown_url, api.url, api.title, api.language, api.platforms, api.doc_type),
            ("https://trtc.io/ja/document/123.md", "https://trtc.io/ja/document/123",
             "Join a room", "ja", ("web",), "api"),
        )
        self.assertEqual((faq.url, faq.doc_type), ("https://trtc.io/ja/document/456", "faq"))
        self.assertEqual(shared.doc_type, "general")


class TrtcMarkdownTest(TestCase):
    def test_chunks_preserve_breadcrumbs_and_raw_prose_code_and_tables(self):
        fence = "~~~~ js\n# This is code\n~~~\n" + "const value = 1;\n" * 180 + "~~~~"
        table = "| Name | Meaning |\n| --- | --- |\n" + "| option | message |\n" * 160
        html_table = "<table>\n<tr>\n" + "<td>sample value</td>\n\n" * 90 + "</tr>\n</table>"
        quoted_fence = "> ``` js\n" + "> const value = 1;\n" * 90 + "> ```"
        prose = " ".join(f"word{number:04}" for number in range(500))
        raw = (
            "# Onboarding\r\n\r\n"
            "For AI agents: read [llms.txt](https://trtc.io/llms.txt).\r\n\r\n"
            "> **Description**: Useful page.\r\n"
            "> **Page Title**: Start here\r\n"
            "> **URL**: https://trtc.io/document/123\r\n\r\n---\r\n"
            f"## Setup\n### Code\n\n{fence}\n\n### Options\n\n{table}\n"
            f"\n### HTML options\n\n{html_table}\n\n### Quoted code\n\n{quoted_fence}\n"
            f"\n### Details\n\n{prose}\n\n## Finish\n\nLast paragraph.\n"
        )
        page = parse_markdown(raw)
        self.assertEqual((page.title, page.description), ("Start here", "Useful page."))
        chunks = chunk_markdown(page)
        self.assertIn(("Onboarding > Setup > Code", fence), chunks)
        self.assertIn(("Onboarding > Setup > Options", table.rstrip()), chunks)
        self.assertIn(("Onboarding > Setup > HTML options", html_table), chunks)
        self.assertIn(("Onboarding > Setup > Quoted code", quoted_fence), chunks)
        self.assertIn(("Onboarding > Finish", "Last paragraph."), chunks)
        self.assertTrue(all(quote in raw and "llms.txt" not in quote for _, quote in chunks))

        details = [quote for section, quote in chunks if section == "Onboarding > Setup > Details"]
        self.assertGreater(len(details), 1)
        self.assertTrue(all(len(quote) <= 1400 for quote in details))
        for word in prose.split():
            self.assertTrue(any(word in quote for quote in details), word)
        self.assertTrue(set(details[0].split()) & set(details[1].split()))


@skipUnless(_TEST_DATABASE_URL, "set RTC_TEST_DATABASE_URL to run against PostgreSQL")
class TrtcMarkdownPostgresTest(TestCase):
    def setUp(self):
        self.schema = sql.Identifier(f"rtc_ingest_test_{uuid4().hex}")
        with connect(_TEST_DATABASE_URL) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(self.schema))
        self.addCleanup(self.drop_schema)
        self.dsn = make_conninfo(_TEST_DATABASE_URL, options=f"-c search_path={self.schema.as_string()}")
        upgrade_schema(get_engine(self.dsn))

    def drop_schema(self):
        dispose_engines()
        with connect(_TEST_DATABASE_URL) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.schema))

    def test_unchanged_markdown_refreshes_verification_without_replacing_passages(self):
        url = "https://trtc.io/document/123"
        source = MarkdownSource(url, "Index title", "en", ("general", "web"), "guide")
        index = PostgresDocumentIndex(self.dsn, [url], [])
        markdown = PostgresDocumentIndex(self.dsn, [url], [], source_format="markdown")
        at = datetime.now(timezone.utc)
        refreshed = at + timedelta(minutes=1)
        original = "Join a room using the Web SDK."
        raw = f"# Onboarding\n\n> **Page Title**: Official title\n\n---\n## Join\n\n{original}\n"
        html_quote = "A rendered quote remains valid for the current Web answer."
        index.replace_page(url, index.begin_check(url), [("Join", [html_quote])], at, {"join": html_quote})

        self.assertEqual(markdown.ingest_markdown(source, markdown.begin_check(url), raw, at), "added")
        self.assertTrue(markdown.verifies([(url, original)], None, at - timedelta(seconds=1)))
        self.assertIn(original, [excerpt.text for excerpt in markdown.search("join a room", "", "en")])
        self.assertTrue(index.verifies([(url, html_quote)], None, at - timedelta(seconds=1)))
        self.assertTrue(index.verifies_curated("join", url, html_quote, at - timedelta(seconds=1)))
        self.assertFalse(index.verifies([(url, original)], None, at - timedelta(seconds=1)))

        with connect(self.dsn) as connection:
            before = connection.execute(
                """SELECT xmin, quote, language, platforms, doc_type, chunk_hash
                   FROM rtc_document_passages WHERE source_format = 'markdown'"""
            ).fetchone()
            revision = connection.execute("SELECT revision FROM rtc_document_revisions").fetchone()
        self.assertEqual(before[1:5], (original, "en", ["general", "web"], "guide"))
        self.assertEqual(before[-1], "19d1b4b371f45d50c33dd534790f23017b9aea18efccb4d0ad49e7f3bbd88324")

        older = markdown.begin_check(url)
        scoped_source = MarkdownSource(url, "Index title", "en", ("web",), "general")
        self.assertEqual(markdown.ingest_markdown(scoped_source, markdown.begin_check(url), raw, refreshed), "skipped")
        self.assertEqual(markdown.ingest_markdown(source, older, raw + "Stale copy.", refreshed), "skipped")
        with connect(self.dsn) as connection:
            self.assertEqual(connection.execute(
                """SELECT xmin, quote, language, platforms, doc_type, chunk_hash
                   FROM rtc_document_passages WHERE source_format = 'markdown'"""
            ).fetchone(), before)
            self.assertEqual(connection.execute("SELECT revision FROM rtc_document_revisions").fetchone(), revision)
            page = connection.execute(
                """SELECT title, language, platforms, doc_type, content_hash, markdown_verified_at
                   FROM rtc_document_pages WHERE url = %s""", (url,)
            ).fetchone()
        self.assertEqual(page[:4], ("Official title", "en", ["general", "web"], "guide"))
        self.assertEqual(page[4], "1c1e9c0f4018cf3e6063d5aeb30772598e1c005becbf2fe62f0f837bf30c4997")
        self.assertEqual(page[5], refreshed)

        index.replace_page(url, index.begin_check(url), [], refreshed)
        self.assertTrue(markdown.verifies([(url, original)], None, at))
        new_text = "Enter a room using the latest Web SDK."
        self.assertEqual(markdown.ingest_markdown(
            source, markdown.begin_check(url), raw.replace(original, new_text), refreshed,
        ), "updated")
        self.assertTrue(markdown.verifies([(url, new_text)], None, at))
        self.assertFalse(markdown.verifies([(url, original)], None, at))

    def test_ingest_deduplicates_indexes_retries_and_reports_failed_pages(self):
        from collections import Counter
        from urllib.error import HTTPError

        from api.documents.ingest import ingest

        first = "https://trtc.io/document/123.md"
        second = "https://trtc.io/document/456.md"
        missing = "https://trtc.io/document/789.md"
        responses = {
            index_url("en", "general"): f"## Basics\n- [Shared]({first})\n- [Missing]({missing})",
            index_url("en", "web"): f"### Client APIs\n- [Reference]({first})\n- [Other]({second})",
            first: "# Join\n\nJoin a room using the Web SDK.\n",
            second: "# Leave\n\nLeave after video ends.\n",
        }
        calls = Counter()

        def fetch(url):
            calls[url] += 1
            if url == missing or (url == second and calls[url] == 1):
                raise HTTPError(url, 404 if url == missing else 503, "test failure", {}, None)
            return responses[url]

        result = ingest(
            PostgresDocumentIndex(self.dsn, [], []), ("en",), ("general", "web"),
            concurrency=2, fetch=fetch, sleep=lambda _: None,
        )
        self.assertEqual((result.discovered, result.selected, result.added, result.updated, result.skipped),
                         (3, 3, 2, 0, 0))
        self.assertEqual(len(result.failures), 1)
        self.assertIn(missing, result.failures[0])
        self.assertEqual((calls[first], calls[second], calls[missing]), (1, 2, 3))
        with connect(self.dsn) as connection:
            self.assertEqual(connection.execute(
                "SELECT platforms, doc_type FROM rtc_document_pages WHERE url = %s",
                (first.removesuffix(".md"),),
            ).fetchone(), (["general", "web"], "api"))
