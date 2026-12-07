import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager, contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import LockNotAvailable, UniqueViolation
from uvicorn import Config, Server

from api.documents.document_search import SectionVersion
from api.documents.postgres_documents import DEFAULT_CANDIDATE_LIMIT, PostgresDocumentIndex
from api.documents.trtc_documents import ReadingPage, TrtcDocuments, configured_documents
from api.http.app import create_app
from api.model_analyzer import DocumentAnswer, DocumentEvidence
from api.tickets.domain import (
    DocumentationPage, HandoffRejected, Letter, Owner, QuoteRejected, ReplyContextChanged, SupportPerson,
    TicketNotFound, _Draft,
)
from api.tickets.inbox import Inbox, SAMPLES
from api.tickets.postgres import PostgresTicketStore
from tests.evaluate_document_search import USER_SIG
from tests.trtc_pilot_cases import CASES as PILOT_CASES
from tests.trtc_reading_pages import JOIN, WEB_EN, WEB_ZH, reading_page, reading_pages


_TEST_DATABASE_URL = os.getenv("RTC_TEST_DATABASE_URL")
_PILOT = "We want to launch a pilot next month."
_SUPPORT = SupportPerson(name="Riley Cho")


class FixedAnalyzer:
    async def draft(self, body: str) -> _Draft:
        return _Draft(
            title="Recording issue and pilot",
            kind="mixed",
            summary="Troubleshoot recording and follow up on the pilot.",
            support_steps=["Ask for the call ID."],
            questions=[],
            evidence=[_PILOT],
        )


@skipUnless(_TEST_DATABASE_URL, "set RTC_TEST_DATABASE_URL to run against PostgreSQL")
class PostgresInboxTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.schema = sql.Identifier(f"rtc_test_{uuid4().hex}")
        with connect(_TEST_DATABASE_URL) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(self.schema))
        self.addCleanup(self.drop_test_schema)
        self.dsn = make_conninfo(_TEST_DATABASE_URL, options=f"-c search_path={self.schema.as_string()}")

    def drop_test_schema(self) -> None:
        from api.tickets.postgres import dispose_ticket_engines

        dispose_ticket_engines()
        with connect(_TEST_DATABASE_URL) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.schema))

    def open_inbox(self) -> Inbox:
        return Inbox.open(SAMPLES, analyzer=FixedAnalyzer(), store=PostgresTicketStore(self.dsn))

    @asynccontextmanager
    async def serve(self, *, listener_name="", inbox=None):
        dsn = make_conninfo(self.dsn, application_name=listener_name)
        app = create_app(inbox if inbox is not None else self.open_inbox(), staff={"test-token": _SUPPORT}, database_url=dsn)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            server = Server(Config(app, log_config=None, timeout_graceful_shutdown=2))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if task.done():
                            await task
                            self.fail("API instance did not start")
                        await asyncio.sleep(0.01)
                yield listener.getsockname()[1]
            finally:
                server.should_exit = True
                await task

    async def test_committed_support_reply_notifies_only_its_ticket_across_api_instances(self):
        self.open_inbox()
        with connect(self.dsn) as connection:
            connection.execute("""
                CREATE FUNCTION reject_test_reply() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.kind = 'reply' AND NEW.body = 'Rollback this reply' THEN
                        RAISE EXCEPTION 'test rejects reply at commit';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE CONSTRAINT TRIGGER reject_test_reply
                AFTER INSERT ON rtc_ticket_messages DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION reject_test_reply();
            """)
        async with self.serve() as reader_port, self.serve() as writer_port:
            await asyncio.to_thread(self.check_reply_notifications, reader_port, writer_port)

    @contextmanager
    def http_requests(self):
        with ExitStack() as connections:
            def request(port, method, path, payload=None, *, support=False):
                connection = HTTPConnection("127.0.0.1", port, timeout=5)
                connections.callback(connection.close)
                headers = {"Content-Type": "application/json"}
                if support:
                    headers["Authorization"] = "Bearer test-token"
                connection.request(method, path, json.dumps(payload) if payload else None, headers)
                response = connection.getresponse()
                connections.callback(response.close)
                return connection, response

            yield request

    def open_customer_ticket(self, request, port, name, body=_PILOT):
        _, response = request(port, "POST", "/customer-tickets", {"customer": name, "body": body})
        self.assertEqual(response.status, 201)
        return json.load(response)

    async def read_settled_ticket(self, request, port, ticket):
        path = f"/customer-tickets/{ticket['id']}/{ticket['credential']}"
        async with asyncio.timeout(4):
            while True:
                _, response = await asyncio.to_thread(request, port, "GET", path)
                self.assertEqual(response.status, 200)
                customer = json.load(response)
                if not customer["awaiting_reply"]:
                    break
                await asyncio.sleep(.02)
        _, response = await asyncio.to_thread(request, port, "GET", f"/tickets/{ticket['id']}", support=True)
        self.assertEqual(response.status, 200)
        return customer, json.load(response)

    async def test_customer_and_support_see_usersig_evidence_imported_into_postgres(self):
        auth_url = "https://cloud.tencent.com/document/product/647/17275"
        demo_url = "https://cloud.tencent.com/document/product/647/32398"
        demo_quote = "官方 Web Demo 在本地用 SDKSecretKey 生成测试 UserSig。"
        console_quote = "在控制台选择 SDKAppID 和 UserID，生成调试用的 UserSig。"
        production_quote = "正式环境由您的服务器计算 UserSig，并将签名返回给应用。"
        evidence = ((demo_url, demo_quote), (auth_url, console_quote), (auth_url, production_quote))
        pages = {demo_url: reading_page(demo_quote), auth_url: reading_page(console_quote, production_quote)}
        document_removed = False
        body = "Demo 在本地生成测试签名。自己接入可在控制台拿到调试签名。上线后由应用服务端签发。"

        def answer(messages, excerpts):
            self.assertEqual(messages, [USER_SIG])
            self.assertLessEqual(len(excerpts), 12)
            result = DocumentAnswer(answer=body, evidence=[DocumentEvidence(
                excerpt=next(i for i, item in enumerate(excerpts) if item.url == url and quote in item.text),
                quote=quote,
            ) for url, quote in evidence])
            if document_removed:
                pages[auth_url] = reading_page(console_quote)
            return result

        with TemporaryDirectory() as directory:
            sqlite_path = Path(directory) / "unused.sqlite3"
            sqlite_path.write_text("No documents imported into SQLite", encoding="utf-8")
            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                def fetch(url):
                    return pages.get(url, ReadingPage(404))

                importer = configured_documents(database_url=self.dsn, fetch=fetch)
                self.assertEqual(await asyncio.to_thread(importer.reimport), 2)
                self.assertEqual(await asyncio.to_thread(importer.reimport), 2)
                documents = configured_documents(answer, database_url=self.dsn, fetch=fetch)
                inbox = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=documents)
                async with self.serve(inbox=inbox) as port:
                    with self.http_requests() as request:
                        ticket = await asyncio.to_thread(self.open_customer_ticket, request, port, "TRTC Web", USER_SIG)
                        customer, support = await self.read_settled_ticket(request, port, ticket)
                        document_removed = True
                        next_ticket = await asyncio.to_thread(
                            self.open_customer_ticket, request, port, "TRTC Web", USER_SIG,
                        )
                        unanswered, pending = await self.read_settled_ticket(request, port, next_ticket)

        reply, = customer["replies"]
        self.assertEqual(customer["messages"][0]["body"], USER_SIG)
        self.assertEqual(reply["body"], body)
        self.assertEqual([reply["citation"], *reply["additional_citations"]], [
            {"url": url, "quote": quote} for url, quote in evidence
        ])
        self.assertEqual(support["replies"], customer["replies"])
        self.assertIsNone(support["pending"])
        self.assertEqual(unanswered["messages"][0]["body"], USER_SIG)
        self.assertEqual([item["body"] for item in unanswered["replies"]], ["这次答不了。"])
        self.assertEqual(pending["pending"]["reason"], "documentation-unopened")

    async def test_postgres_omits_version_inapplicable_evidence_before_answering(self):
        url = "https://trtc.io/document/59665"
        heading = "Only subscribe while visible"
        quote = "Set receiveWhenViewVisible to true when starting remote video."
        page = ReadingPage(200, f"<article><h2>{heading}</h2><h3>Example</h3><p>{quote}</p></article>")
        sources = (url,)
        rules = (SectionVersion(url, heading, (5, 4, 0)),)
        calls = []

        def answer(messages, excerpts):
            calls.append(messages)
            self.assertEqual(excerpts[0].text, quote)
            return DocumentAnswer(answer=quote, evidence=[DocumentEvidence(excerpt=0, quote=quote)])

        with TemporaryDirectory() as directory:
            documents = TrtcDocuments(
                Path(directory) / "unused.sqlite3", fetch=lambda _: page, sources=sources, section_versions=rules,
                answer=answer, postgres=PostgresDocumentIndex(self.dsn, sources, rules),
            )
            await asyncio.to_thread(documents.reimport)
            inbox = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=documents)

            async def ask(version):
                ticket = await inbox.submit(Letter(
                    customer="RTC developer", body=f"How do I use receiveWhenViewVisible in Web SDK {version}?",
                ), acknowledge=True)
                async with asyncio.timeout(4):
                    while (view := inbox.open_customer(ticket.id, ticket.credential)).awaiting_reply:
                        await asyncio.sleep(.02)
                return view

            old = await ask("5.3.0")
            self.assertIsNone(old.replies[0].citation)
            self.assertEqual(inbox.get(old.id, _SUPPORT).pending.reason, "documentation-unopened")
            self.assertEqual(calls, [])

            supported = await ask("5.4.0")
            self.assertEqual(supported.replies[0].citation.quote, quote)

    async def test_postgres_serves_curated_quotes_and_full_web_corpus_without_sqlite(self):
        network_url = "https://trtc.io/document/59655"
        network_quote = "Listen for TRTC.EVENT.NETWORK_QUALITY to observe uplink and downlink quality."
        pages = reading_pages()
        pages[network_url] = ReadingPage(
            200, f"<article><h2>Network quality</h2><p>{network_quote}</p></article>",
        )
        clock = _Clock()

        def fetch(url):
            return pages.get(url, ReadingPage(404))

        def answer(messages, excerpts):
            if "NETWORK_QUALITY" not in messages[-1]:
                return DocumentAnswer(answer=None, evidence=[])
            idx = next(i for i, item in enumerate(excerpts) if item.url == network_url and network_quote in item.text)
            return DocumentAnswer(
                answer="Listen for NETWORK_QUALITY.",
                evidence=[DocumentEvidence(excerpt=idx, quote=network_quote)],
            )

        with TemporaryDirectory() as directory:
            sqlite_path = Path(directory) / "never" / "created.sqlite3"
            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "0", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                curated_only = configured_documents(database_url=self.dsn, fetch=fetch)
                curated_only._now = clock.now
                self.assertEqual(await asyncio.to_thread(curated_only.reimport), 1)
                self.assertEqual(await asyncio.to_thread(curated_only.reimport), 1)
                pages[network_url] = ReadingPage(503)
                with self.assertRaisesRegex(ValueError, network_url):
                    await asyncio.to_thread(curated_only.reimport)
                pages[network_url] = ReadingPage(
                    200, f"<article><h2>Network quality</h2><p>{network_quote}</p></article>",
                )

            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                documents = configured_documents(answer, database_url=self.dsn, fetch=fetch)
                documents._now = clock.now
                inbox = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=documents, clock=clock)

                async def ask(body):
                    ticket = await inbox.submit(Letter(customer="Pilot", body=body), acknowledge=True)
                    async with asyncio.timeout(4):
                        while (view := inbox.open_customer(ticket.id, ticket.credential)).awaiting_reply:
                            await asyncio.sleep(.02)
                    return ticket, view

                for case in PILOT_CASES:
                    with self.subTest(case=case.name):
                        ticket, view = await ask(case.question)
                        reply, = view.replies
                        self.assertIn(case.expected_reply, reply.body)
                        if case.expected_quote is not None:
                            self.assertIn(case.expected_quote, reply.citation.quote)
                            self.assertIsNone(inbox.get(ticket.id, _SUPPORT).pending)
                        else:
                            self.assertIsNone(reply.citation)
                            self.assertEqual(inbox.get(ticket.id, _SUPPORT).pending.reason, "documentation-unopened")

                _, web_view = await ask("What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?")
                self.assertEqual(web_view.replies[0].citation.quote, network_quote)

                # Runtime verification must not silently swap in changed curated wording; manual reimport does.
                changed = JOIN.replace("1234", "9876")
                pages[WEB_EN] = reading_page(changed, "If you need to use a string type roomId, use strRoomId.")
                pages[WEB_ZH] = ReadingPage(404)
                _, rejected = await ask(PILOT_CASES[6].question)
                self.assertIsNone(rejected.replies[0].citation)
                await asyncio.to_thread(documents.reimport)
                _, updated = await ask(PILOT_CASES[6].question)
                self.assertEqual(updated.replies[0].citation.quote, changed)

                # Temporary outage keeps the verified quote for under 48 hours, while 404 revokes it immediately.
                pages[WEB_EN] = ReadingPage(503)
                clock.advance(47 * 3600)
                _, cached = await ask(PILOT_CASES[6].question)
                self.assertEqual(cached.replies[0].citation.quote, changed)
                clock.advance(2 * 3600)
                _, expired = await ask(PILOT_CASES[6].question)
                self.assertIsNone(expired.replies[0].citation)

                pages[WEB_EN] = reading_page(changed)
                await asyncio.to_thread(documents.reimport)
                pages[WEB_EN] = ReadingPage(404)
                _, gone = await ask(PILOT_CASES[6].question)
                self.assertIsNone(gone.replies[0].citation)
                pages[WEB_EN] = ReadingPage(503)
                _, still_gone = await ask(PILOT_CASES[6].question)
                self.assertIsNone(still_gone.replies[0].citation)
                self.assertFalse(sqlite_path.exists())

    async def test_two_instances_share_citation_invalidation_outage_windows_and_check_order(self):
        url = "https://trtc.io/document/59655"
        quote = "Listen for TRTC.EVENT.NETWORK_QUALITY to observe uplink and downlink quality."
        second_quote = "The callback reports uplinkQuality and downlinkQuality every two seconds."
        clock = _Clock()
        pages_a = {url: ReadingPage(200, f"<article><h2>Network</h2><p>{quote}</p><p>{second_quote}</p></article>")}
        pages_b = dict(pages_a)

        def answer(messages, excerpts):
            target = second_quote if "two seconds" in messages[-1] else quote
            idx = next((i for i, item in enumerate(excerpts) if item.url == url and target in item.text), None)
            if idx is None:
                return DocumentAnswer(answer=None, evidence=[])
            return DocumentAnswer(answer=target, evidence=[DocumentEvidence(excerpt=idx, quote=target)])

        def build_inbox(fetch_fn):
            docs = TrtcDocuments(
                Path("unused.sqlite3"), fetch=fetch_fn, now=clock.now, sources=(url,), answer=answer,
                postgres=PostgresDocumentIndex(self.dsn, (url,), ()),
            )
            return docs, Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=docs, clock=clock)

        docs_a, inbox_a = build_inbox(lambda u: pages_a.get(u, ReadingPage(404)))
        docs_b, inbox_b = build_inbox(lambda u: pages_b.get(u, ReadingPage(404)))
        await asyncio.to_thread(docs_b.reimport)

        async with self.serve(inbox=inbox_a) as port_a, self.serve(inbox=inbox_b) as port_b:
            with self.http_requests() as request:
                # Instance A answers the initial question on a shared ticket; Instance B reads the same history.
                ticket = await asyncio.to_thread(
                    self.open_customer_ticket, request, port_a, "Dual Instance",
                    "What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?",
                )
                first_customer, _ = await self.read_settled_ticket(request, port_b, ticket)
                self.assertEqual(first_customer["replies"][0]["citation"]["quote"], quote)

                # Temporary outages (408, 429, 503) allow < 48h, reject exact 48h and > 48h.
                base_time = clock.now()
                for status, delta, allowed in (
                    (408, timedelta(hours=47, minutes=59, seconds=59), True),
                    (429, timedelta(hours=48), False),
                    (503, timedelta(hours=49), False),
                ):
                    clock.current = base_time + delta
                    pages_a[url] = ReadingPage(status)
                    probe = await asyncio.to_thread(
                        self.open_customer_ticket, request, port_a, "Outage Probe",
                        "What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?",
                    )
                    probe_customer, probe_support = await self.read_settled_ticket(request, port_a, probe)
                    self.assertEqual(probe_customer["replies"][0]["citation"] is not None, allowed)
                    self.assertEqual(probe_support["pending"] is None, allowed)

                # Restore and reimport, then test 404, 410 and deleted quote committed by Instance B
                # while Instance A experiences a 503 outage (so A must rely on shared PostgreSQL state).
                for invalid_page in (
                    ReadingPage(404),
                    ReadingPage(410),
                    ReadingPage(200, f"<article><h2>Network</h2><p>{quote}</p></article>"),
                ):
                    clock.current = base_time + timedelta(hours=50)
                    base_time = clock.now()
                    pages_b[url] = ReadingPage(
                        200, f"<article><h2>Network</h2><p>{quote}</p><p>{second_quote}</p></article>",
                    )
                    await asyncio.to_thread(docs_b.reimport)
                    pages_a[url] = ReadingPage(503)
                    pages_b[url] = invalid_page
                    await asyncio.to_thread(docs_b.reimport)

                    _, follow = await asyncio.to_thread(
                        request, port_a, "POST",
                        f"/customer-tickets/{ticket['id']}/{ticket['credential']}/messages",
                        {"body": "Does NETWORK_QUALITY report every two seconds in Web SDK v5?"},
                    )
                    self.assertEqual(follow.status, 200)
                    after_customer, after_support = await self.read_settled_ticket(request, port_a, ticket)
                    # Earlier published reply stays intact, while the newly invalidated quote is not published.
                    self.assertEqual(after_customer["replies"][0]["citation"]["quote"], quote)
                    self.assertIsNone(after_customer["replies"][-1]["citation"])
                    self.assertEqual(after_support["pending"]["reason"], "documentation-unopened")

                # An older check on Instance A finishing with 200 after Instance B's 410 must not restore citations.
                pages_b[url] = ReadingPage(
                    200, f"<article><h2>Network</h2><p>{quote}</p><p>{second_quote}</p></article>",
                )
                await asyncio.to_thread(docs_b.reimport)
                started_old = Event()
                release_old = Event()

                def slow_fetch_a(u):
                    if u == url and not started_old.is_set():
                        started_old.set()
                        if not release_old.wait(timeout=5):
                            raise TimeoutError
                        return ReadingPage(200, f"<article><h2>Network</h2><p>{quote}</p></article>")
                    return ReadingPage(503)

                slow_docs_a, slow_inbox_a = build_inbox(slow_fetch_a)
                slow_turn = asyncio.create_task(
                    slow_inbox_a.submit(
                        Letter(customer="Race", body="What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?"),
                        acknowledge=True,
                    )
                )
                ticket_old = await slow_turn
                try:
                    self.assertTrue(await asyncio.to_thread(started_old.wait, 2))
                    pages_b[url] = ReadingPage(410)
                    await asyncio.to_thread(docs_b.reimport)
                finally:
                    release_old.set()
                async with asyncio.timeout(4):
                    while (settled_old := slow_inbox_a.open_customer(ticket_old.id, ticket_old.credential)).awaiting_reply:
                        await asyncio.sleep(.02)
                self.assertIsNone(settled_old.replies[-1].citation)
                self.assertFalse(
                    slow_docs_a.can_publish(
                        DocumentationPage(url=url, quote=quote, explanation="stale"), clock.now(),
                    )
                )

    async def test_publication_and_invalidation_serialize_within_ticket_transaction(self):
        url = "https://trtc.io/document/59655"
        quote = "Listen for TRTC.EVENT.NETWORK_QUALITY to observe uplink and downlink quality."
        valid_html = f"<article><h2>Network</h2><p>{quote}</p></article>"
        clock = _Clock()
        pages = {url: ReadingPage(200, valid_html)}

        def answer(messages, excerpts):
            idx = next(i for i, item in enumerate(excerpts) if item.url == url and quote in item.text)
            return DocumentAnswer(answer=quote, evidence=[DocumentEvidence(excerpt=idx, quote=quote)])

        # Case 1: Publication check acquires FOR SHARE inside the ticket write transaction;
        # a concurrent invalidation blocks until the ticket reply commits.
        checked_in_tx = Event()
        release_tx_commit = Event()
        invalidation_done = Event()

        class PausingStore(PostgresTicketStore):
            def _write(self, connection, previous, ticket):
                result = super()._write(connection, previous, ticket)
                if previous.awaiting_reply and not ticket.awaiting_reply and checked_in_tx is not None:
                    checked_in_tx.set()
                    if not release_tx_commit.wait(timeout=5):
                        raise TimeoutError
                return result

        index_a = PostgresDocumentIndex(self.dsn, (url,), ())
        index_b = PostgresDocumentIndex(self.dsn, (url,), ())
        ready_to_land = asyncio.Event()
        release_land = asyncio.Event()

        class PausingDocuments(TrtcDocuments):
            async def open_turn(self, messages):
                result = await super().open_turn(messages)
                ready_to_land.set()
                await release_land.wait()
                return result

        docs_a = PausingDocuments(
            Path("unused.sqlite3"), fetch=lambda u: pages.get(u, ReadingPage(404)),
            now=clock.now, sources=(url,), answer=answer, postgres=index_a,
        )
        await asyncio.to_thread(docs_a.reimport)
        inbox_a = Inbox.open(SAMPLES, store=PausingStore(self.dsn), documents=docs_a, clock=clock)

        ticket_1 = await inbox_a.submit(
            Letter(customer="Tx Lock", body="What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?"),
            acknowledge=True,
        )
        await asyncio.wait_for(ready_to_land.wait(), timeout=3)
        started_b_check = await asyncio.to_thread(index_b.begin_check, url)
        release_land.set()
        self.assertTrue(await asyncio.to_thread(checked_in_tx.wait, 3))

        def invalidate_on_b():
            index_b.replace_page(url, started_b_check, [], clock.now())
            invalidation_done.set()

        invalidation_task = asyncio.create_task(asyncio.to_thread(invalidate_on_b))
        try:
            async with asyncio.timeout(2):
                while True:
                    with connect(self.dsn) as observer:
                        waiting = observer.execute(
                            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = %s AND query LIKE %s",
                            ("Lock", "%UPDATE rtc_document_pages%"),
                        ).fetchone()[0]
                    if waiting >= 1:
                        break
                    await asyncio.sleep(0.02)
            self.assertFalse(invalidation_done.is_set())
        finally:
            release_tx_commit.set()
        await asyncio.wait_for(invalidation_task, timeout=4)
        async with asyncio.timeout(4):
            while (view_1 := inbox_a.open_customer(ticket_1.id, ticket_1.credential)).awaiting_reply:
                await asyncio.sleep(.02)
        self.assertEqual(view_1.replies[0].citation.quote, quote)

        # Case 2: Invalidation holds the page lock and commits BEFORE publication acquires FOR SHARE;
        # even when open_turn already built RetrievedPage, publication waits and sees the invalidation.
        pages[url] = ReadingPage(200, valid_html)
        await asyncio.to_thread(docs_a.reimport)
        ready_to_land.clear()
        release_land.clear()
        inbox_2 = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=docs_a, clock=clock)
        ticket_2 = await inbox_2.submit(
            Letter(customer="Invalidate First", body="What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?"),
            acknowledge=True,
        )
        await asyncio.wait_for(ready_to_land.wait(), timeout=3)

        check_num = await asyncio.to_thread(index_b.begin_check, url)
        with connect(self.dsn) as inv_conn:
            inv_conn.execute(
                "UPDATE rtc_document_pages SET check_applied = %s, verified_at = NULL WHERE url = %s",
                (check_num, url),
            )
            inv_conn.execute("DELETE FROM rtc_document_passages WHERE url = %s", (url,))
            release_land.set()
            await asyncio.sleep(0.15)
            # Publication is blocked on FOR SHARE while invalidation transaction is uncommitted.
            self.assertTrue(inbox_2.open_customer(ticket_2.id, ticket_2.credential).awaiting_reply)
            inv_conn.commit()

        async with asyncio.timeout(4):
            while (view_2 := inbox_2.open_customer(ticket_2.id, ticket_2.credential)).awaiting_reply:
                await asyncio.sleep(.02)
        self.assertIsNone(view_2.replies[0].citation)
        self.assertEqual(inbox_2.get(ticket_2.id, _SUPPORT).pending.reason, "documentation-unopened")

    def test_postgres_caches_bm25_statistics_by_corpus_revision_and_diagnoses_misses(self):
        url_a = "https://trtc.io/document/59655"
        url_b = "https://trtc.io/document/59665"
        unindexed_url = "https://trtc.io/document/59666"
        rules = (SectionVersion(url_b, "Visible Only", (5, 4, 0)),)
        at = datetime(2026, 12, 3, tzinfo=timezone.utc)

        with patch.dict(os.environ, {"RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_CANDIDATE_LIMIT": "64"}):
            configured = configured_documents(database_url=self.dsn)
            self.assertEqual(configured._postgres.candidate_limit, 64)
        with patch.dict(os.environ, {"RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_CANDIDATE_LIMIT": "0"}):
            with self.assertRaises(ValueError):
                configured_documents(database_url=self.dsn)

        index = PostgresDocumentIndex(self.dsn, (url_a, url_b, unindexed_url), rules)
        self.assertEqual(index.candidate_limit, DEFAULT_CANDIDATE_LIMIT)
        index.initialize()
        index.replace_page(
            url_a, index.begin_check(url_a),
            [
                ("Error Reference", ["Error -3301 means room entry failed in native SDK."]),
                ("Port Notes", ["Local port 3301 is used by the development server."]),
                ("Extra 1", [" Monitor network quality callback metrics in Web SDK."]),
                ("Extra 2", [" Check network quality uplink and downlink values."]),
            ],
            at, importing=True,
        )
        index.replace_page(
            url_b, index.begin_check(url_b),
            [("Visible Only", ["Enable receiveWhenViewVisible in SDK 5.4.0 or later."])],
            at, importing=True,
        )

        # Signed error code -3301 and unsigned 3301 do not match each other.
        neg_results = index.search("Why did I get -3301?", "", "en")
        pos_results = index.search("What uses 3301?", "", "en")
        self.assertEqual([item.section for item in neg_results], ["Error Reference"])
        self.assertEqual([item.section for item in pos_results], ["Port Notes"])
        self.assertEqual(index.stats_loads, 1)
        first_revision = index.cached_revision
        self.assertIsNotNone(first_revision)

        # Subsequent searches on an unchanged corpus reuse the cached revision statistics.
        index.search("network quality", "", "en")
        self.assertEqual(index.stats_loads, 1)
        self.assertEqual(index.cached_revision, first_revision)

        # Refreshing a page increments corpus revision and reloads BM25 statistics once for the new snapshot.
        index.replace_page(
            url_a, index.begin_check(url_a),
            [
                ("Error Reference", ["Error -3301 means room entry failed in native SDK."]),
                ("Port Notes", ["Local port 3301 is used by the development server."]),
                ("Extra 1", [" Monitor network quality callback metrics in Web SDK."]),
                ("Extra 2", [" Check network quality uplink and downlink values."]),
                ("Extra 3", [" Inspect network quality status during screen share."]),
            ],
            at, importing=True,
        )
        index.search("network quality", "", "en")
        self.assertEqual(index.stats_loads, 2)
        self.assertGreater(index.cached_revision, first_revision)

        # Five-way miss diagnostics distinguish unindexed, absent text, version exclusion, candidate cap and top-k.
        self.assertEqual(index.diagnose_miss((unindexed_url,), "anything", (5, 4, 0), ()), "source not indexed")
        self.assertEqual(index.diagnose_miss((url_a,), "nonexistent phrase", (5, 4, 0), ()), "source indexed, expected text absent")
        self.assertEqual(
            index.diagnose_miss((url_b,), "receiveWhenViewVisible", (5, 3, 0), ()),
            "excluded by SDK version",
        )
        capped_cands, _ = index.search_with_candidates("network quality", "", "en", candidate_limit=1)
        self.assertEqual(len(capped_cands), 1)
        missing_quote = next(
            q for q in ("callback metrics", "uplink and downlink", "during screen share")
            if q not in capped_cands[0].text
        )
        self.assertEqual(index.diagnose_miss((url_a,), missing_quote, None, capped_cands), "outside candidate cap")
        all_cands, top_one = index.search_with_candidates("network quality", "", "en", limit=1, candidate_limit=10)
        low_quote = next(item.text for item in all_cands if item not in top_one)
        self.assertEqual(index.diagnose_miss((url_a,), low_quote, None, all_cands), "outside top 12")

    async def test_sqlite_rollback_export_preserves_tickets_and_excludes_revoked_citations(self):
        url_keep = "https://trtc.io/document/59655"
        url_revoke = "https://trtc.io/document/35166"
        network_quote = "Listen for TRTC.EVENT.NETWORK_QUALITY to observe uplink and downlink quality."
        auth_quote = "Use the TRTC console to generate a temporary UserSig during local testing."
        pages = reading_pages()
        pages[url_keep] = ReadingPage(200, f"<article><h2>Network</h2><p>{network_quote}</p></article>")
        pages[url_revoke] = ReadingPage(200, f"<article><h2>UserSig</h2><p>{auth_quote}</p></article>")
        clock = _Clock()

        def fetch(url):
            return pages.get(url, ReadingPage(404))

        def answer(messages, excerpts):
            target = network_quote if "NETWORK_QUALITY" in messages[-1] else auth_quote
            idx = next((i for i, item in enumerate(excerpts) if target in item.text), None)
            if idx is None:
                return DocumentAnswer(answer=None, evidence=[])
            return DocumentAnswer(answer=target, evidence=[DocumentEvidence(excerpt=idx, quote=target)])

        async def ask(inbox, body):
            ticket = await inbox.submit(Letter(customer="Cutover", body=body), acknowledge=True)
            async with asyncio.timeout(4):
                while (view := inbox.open_customer(ticket.id, ticket.credential)).awaiting_reply:
                    await asyncio.sleep(.02)
            return ticket, view

        with TemporaryDirectory() as directory:
            sqlite_path = Path(directory) / "passages.sqlite3"
            # 1. Pre-cutover SQLite holds valid curated and searchable quotes on disk.
            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "sqlite", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                pre_sqlite = configured_documents(answer, database_url=self.dsn, fetch=fetch)
                pre_sqlite._now = clock.now
                await asyncio.to_thread(pre_sqlite.reimport)

            # 2. Cut over to PostgreSQL at T0 and publish a cited reply on a persisted ticket.
            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "postgres", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                pg_docs = configured_documents(answer, database_url=self.dsn, fetch=fetch)
                pg_docs._now = clock.now
                await asyncio.to_thread(pg_docs.reimport)
                pg_inbox = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=pg_docs, clock=clock)
                saved_ticket, saved_view = await ask(pg_inbox, "How do I get a temporary UserSig in Web SDK v5?")
                self.assertEqual(saved_view.replies[0].citation.quote, auth_quote)

                # 3. Ten hours later, url_revoke becomes 404 and WEB_EN removes JOIN in PostgreSQL,
                # while stale sqlite_path on disk still had both quotes from pre-cutover.
                clock.advance(10 * 3600)
                pages[url_revoke] = ReadingPage(404)
                pages[WEB_EN] = ReadingPage(200, "<article><p>Removed entry example</p></article>")
                pages[WEB_ZH] = ReadingPage(404)
                _, revoked_pg = await ask(pg_inbox, "How do I get a temporary UserSig in Web SDK v5?")
                self.assertIsNone(revoked_pg.replies[0].citation)
                _, revoked_curated_pg = await ask(pg_inbox, PILOT_CASES[6].question)
                self.assertIsNone(revoked_curated_pg.replies[0].citation)

                # 4. During a total upstream 503 outage, export PostgreSQL's current valid state to SQLite.
                for key in list(pages):
                    pages[key] = ReadingPage(503)
                exported_quotes, exported_sections = await asyncio.to_thread(
                    pg_docs._postgres.export_to_sqlite, sqlite_path,
                )
                self.assertGreater(exported_quotes, 0)
                self.assertEqual(exported_sections, 1)

            # 5. Roll back to SQLite: existing tickets/replies survive, revoked quotes stay revoked,
            # and unrevoked quotes retain their original T0 verified_at timestamp rather than resetting 48h.
            with patch.dict(os.environ, {
                "RTC_TRTC_RAG": "1", "RTC_TRTC_DOC_BACKEND": "sqlite", "RTC_TRTC_DOC_INDEX": str(sqlite_path),
            }):
                rb_docs = configured_documents(answer, database_url=self.dsn, fetch=fetch)
                rb_docs._now = clock.now
                rb_inbox = Inbox.open(SAMPLES, store=PostgresTicketStore(self.dsn), documents=rb_docs, clock=clock)

                kept = rb_inbox.open_customer(saved_ticket.id, saved_ticket.credential)
                self.assertEqual(kept.replies[0].citation.quote, auth_quote)
                self.assertEqual(rb_inbox.get(saved_ticket.id, _SUPPORT).replies, kept.replies)

                _, after_rb_auth = await ask(rb_inbox, "How do I get a temporary UserSig in Web SDK v5?")
                self.assertIsNone(after_rb_auth.replies[0].citation)
                _, after_rb_curated = await ask(rb_inbox, PILOT_CASES[6].question)
                self.assertIsNone(after_rb_curated.replies[0].citation)

                # T0 + 47h59m (37h59m after rollback): url_keep is still under 48h from T0.
                clock.advance(37 * 3600 + 59 * 60)
                _, still_fresh = await ask(rb_inbox, "What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?")
                self.assertEqual(still_fresh.replies[0].citation.quote, network_quote)

                # T0 + 48h01m: expires on schedule from T0.
                clock.advance(2 * 60)
                _, now_expired = await ask(rb_inbox, "What does TRTC.EVENT.NETWORK_QUALITY report in Web SDK v5?")
                self.assertIsNone(now_expired.replies[0].citation)

    def assert_event(self, response, name):
        frame = response.readline() + response.readline() + response.readline()
        self.assertEqual(frame, f"event: {name}\ndata: {{}}\n\n".encode())

    def check_reply_notifications(self, reader_port, writer_port):
        with self.http_requests() as request:
            target = self.open_customer_ticket(request, reader_port, "Target")
            other = self.open_customer_ticket(request, reader_port, "Other")
            target_path = f"/customer-tickets/{target['id']}/{target['credential']}"
            other_path = f"/customer-tickets/{other['id']}/{other['credential']}"
            other_credential_path = f"/customer-tickets/{target['id']}/{other['credential']}"
            self.assertEqual(request(reader_port, "GET", f"{other_credential_path}/events")[1].status, 404)
            target_connection, target_events = request(reader_port, "GET", f"{target_path}/events")
            other_connection, other_events = request(reader_port, "GET", f"{other_path}/events")
            for response in (target_events, other_events):
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                self.assert_event(response, "ready")

            reply_path = f"/tickets/{target['id']}/replies"
            _, sent = request(writer_port, "POST", reply_path, {"body": "Here is a committed reply"}, support=True)
            self.assertEqual(sent.status, 200)
            self.assert_event(target_events, "updated")
            rejected = request(writer_port, "POST", reply_path, {"body": "Rollback this reply"}, support=True)[1]
            self.assertEqual(rejected.status, 500)
            _, read = request(reader_port, "GET", target_path)
            self.assertEqual(read.status, 200)
            self.assertEqual(
                [(reply["body"], reply["author"]) for reply in json.load(read)["replies"]],
                [("Here is a committed reply", _SUPPORT.name)],
            )
            for connection, response in ((other_connection, other_events), (target_connection, target_events)):
                connection.sock.settimeout(0.5)
                with self.assertRaises(TimeoutError):
                    response.readline()

    async def test_listener_recovery_signals_existing_stream_to_read_replies_in_the_gap(self):
        listener_name = f"reader_{uuid4().hex}"
        reader_dsn = make_conninfo(self.dsn, application_name=listener_name)
        connected = Event()
        resume_listener = Event()

        def connect_listener(dsn, **kwargs):
            if dsn != reader_dsn:
                return connect(dsn, **kwargs)
            if connected.is_set() and not resume_listener.wait(timeout=10):
                raise AssertionError("Test did not release the reader's PostgreSQL reconnect")
            connection = connect(dsn, **kwargs)
            connected.set()
            return connection

        # Hold only the reader's reconnect so the real writes must commit in the listener gap.
        with patch("api.http.customer_updates.connect", side_effect=connect_listener):
            async with self.serve(listener_name=listener_name) as reader_port, self.serve() as writer_port:
                try:
                    await asyncio.to_thread(
                        self.check_listener_recovery, reader_port, writer_port, listener_name, resume_listener,
                    )
                finally:
                    resume_listener.set()

    def check_listener_recovery(self, reader_port, writer_port, listener_name, resume_listener):
        with self.http_requests() as request, connect(self.dsn, autocommit=True) as db:
            ticket = self.open_customer_ticket(request, reader_port, "Reconnect")
            read_path = f"/customer-tickets/{ticket['id']}/{ticket['credential']}"
            reply_path = f"/tickets/{ticket['id']}/replies"
            _, stream = request(reader_port, "GET", read_path + "/events")
            self.assertEqual(stream.status, 200)
            self.assert_event(stream, "ready")

            listener = db.execute(
                "SELECT pid FROM pg_stat_activity WHERE application_name = %s AND query LIKE 'LISTEN %%'",
                (listener_name,),
            ).fetchone()
            self.assertIsNotNone(listener)
            self.assertEqual(db.execute("SELECT pg_terminate_backend(%s, 1000)", listener).fetchone(), (True,))
            self.assert_event(stream, "unavailable")

            replies = ["First reply in the listener gap", "Second reply in the listener gap"]
            for body in replies:
                _, sent = request(writer_port, "POST", reply_path, {"body": body}, support=True)
                self.assertEqual(sent.status, 200)

            # With no further writes, the original stream tells the customer to read the ticket.
            resume_listener.set()
            self.assert_event(stream, "ready")
            _, saved = request(reader_port, "GET", read_path)
            self.assertEqual(saved.status, 200)
            self.assertEqual([reply["body"] for reply in json.load(saved)["replies"]], replies)

    async def test_reopening_keeps_the_ticket_and_first_handoff(self) -> None:
        inbox = self.open_inbox()
        body = "📹 Recording failed. " + _PILOT
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=body))
        self.assertEqual(ticket.id, "RTC-1043")
        assigned = inbox.confirm_handoff(ticket.id, "Maya Chen", person=_SUPPORT)
        sample_assigned = inbox.confirm_handoff("RTC-1042", "Jordan Lee", person=_SUPPORT)

        reopened = self.open_inbox()
        self.assertEqual([item.id for item in reopened.list_tickets(_SUPPORT)], [
            "RTC-1042", "RTC-1041", "RTC-1040", "RTC-1043",
        ])
        self.assertEqual(reopened.get(ticket.id, _SUPPORT), assigned)
        self.assertEqual(reopened.get("RTC-1042", _SUPPORT), sample_assigned)
        self.assertEqual(
            reopened.confirm_handoff(ticket.id, "Jordan Lee", person=_SUPPORT).handoff.owner,
            "Maya Chen",
        )

        with self.assertRaises(HandoffRejected):
            reopened.confirm_handoff("RTC-1041", "Maya Chen", person=_SUPPORT)
        with self.assertRaises(TicketNotFound):
            reopened.confirm_handoff("RTC-01043", "Maya Chen", person=_SUPPORT)
        with self.assertRaises(QuoteRejected):
            await reopened.submit(Letter(customer="Cypress Video", body="Recording failed."))
        self.assertEqual(len(reopened.list_tickets(_SUPPORT)), 4)

    async def test_reopening_keeps_a_later_customer_message(self) -> None:
        inbox = self.open_inbox()
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        updated = await inbox.append_customer_message(
            ticket.id, "The recordings are still failing.", credential=ticket.credential,
        )

        reopened = self.open_inbox()
        stored = reopened.get(ticket.id, _SUPPORT)
        self.assertEqual(stored, updated)
        self.assertEqual([message.body for message in stored.messages], [
            _PILOT,
            "The recordings are still failing.",
        ])
        self.assertEqual(stored.triage.kind, "mixed")

    async def test_concurrent_confirmations_store_one_owner(self) -> None:
        first_inbox = self.open_inbox()
        second_inbox = self.open_inbox()
        ticket = await first_inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        start = Barrier(2)

        def confirm(inbox: Inbox, owner: Owner):
            start.wait(timeout=5)
            return inbox.confirm_handoff(ticket.id, owner, person=_SUPPORT).handoff

        first, second = await asyncio.gather(
            asyncio.to_thread(confirm, first_inbox, "Maya Chen"),
            asyncio.to_thread(confirm, second_inbox, "Jordan Lee"),
        )
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        with connect(self.dsn) as connection:
            rows = connection.execute(
                "SELECT ticket_number, owner FROM rtc_handoffs WHERE owner IS NOT NULL"
            ).fetchall()
        self.assertEqual(rows, [(1043, first.owner)])

    async def test_reopening_keeps_who_confirmed_who_withdrew_and_who_handed_back(self) -> None:
        inbox = self.open_inbox()
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        assigned = inbox.confirm_handoff(ticket.id, "Maya Chen", person=_SUPPORT)
        self.assertEqual(assigned.confirmed_by, _SUPPORT.name)
        withdrawn = inbox.withdraw_handoff(ticket.id, person=SupportPerson(name="Avery Quinn"))
        self.assertIsNone(withdrawn.handoff)
        self.assertEqual(withdrawn.confirmed_by, _SUPPORT.name)
        self.assertEqual(withdrawn.withdrawn_by, "Avery Quinn")
        self.assertEqual(withdrawn.replies, ())

        reopened = self.open_inbox()
        stored = reopened.get(ticket.id, _SUPPORT)
        self.assertEqual(stored, withdrawn)
        again = reopened.confirm_handoff(ticket.id, "Jordan Lee", person=_SUPPORT)
        self.assertEqual(again.handoff.owner, "Jordan Lee")
        self.assertEqual(again.confirmed_by, _SUPPORT.name)
        self.assertIsNone(again.withdrawn_by)

        spoken = reopened.reply(ticket.id, "I'll check the recording failure.", person=_SUPPORT)
        self.assertIs(spoken.taken_over, True)
        handed = reopened.hand_back(ticket.id, person=SupportPerson(name="Avery Quinn"))
        self.assertIs(handed.taken_over, False)
        self.assertEqual(handed.handed_back_by, "Avery Quinn")
        self.assertEqual([reply.author for reply in handed.replies], [_SUPPORT.name])
        customer = reopened.open_customer(ticket.id, ticket.credential)
        self.assertNotIn("Avery Quinn", customer.model_dump_json())
        self.assertNotIn("Maya Chen", customer.model_dump_json())
        self.assertNotIn("taken_over", customer.model_dump())
        self.assertNotIn("operations", customer.model_dump())

        kept = self.open_inbox().get(ticket.id, _SUPPORT)
        self.assertEqual(kept, handed)
        assert kept is not None
        self.assertEqual(
            [(operation.kind, operation.actor, operation.engineer) for operation in kept.operations],
            [
                ("confirm", _SUPPORT.name, "Maya Chen"),
                ("withdraw", "Avery Quinn", None),
                ("confirm", _SUPPORT.name, "Jordan Lee"),
                ("takeover", _SUPPORT.name, None),
                ("hand-back", "Avery Quinn", None),
            ],
        )

    async def test_reopening_keeps_a_timed_out_ticket_its_wait_and_a_signed_reply(self) -> None:
        class Hanging:
            async def draft(self, body: str) -> _Draft:
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

        clock = _Clock()
        inbox = Inbox.open(
            SAMPLES, analyzer=Hanging(), store=PostgresTicketStore(self.dsn), clock=clock, wait_limit=0.05,
        )
        body = "Recording failed and nobody answered."
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=body))
        clock.advance(120)

        reopened = Inbox.open(
            SAMPLES, analyzer=Hanging(), store=PostgresTicketStore(self.dsn), clock=clock, wait_limit=0.05,
        )
        support = reopened.get(ticket.id, _SUPPORT)
        self.assertIsNotNone(support)
        assert support is not None and support.pending is not None
        self.assertEqual(support.id, ticket.id)
        self.assertEqual([message.body for message in support.messages], [body])
        self.assertEqual(support.pending.reason, "stopped-waiting")
        self.assertEqual(support.pending.waiting_seconds, 120)
        customer = reopened.open_customer(ticket.id, ticket.credential)
        self.assertEqual([message.body for message in customer.messages], [body])
        self.assertEqual(customer.replies, ())
        self.assertNotIn("pending", customer.model_dump())

        reopened.reply(ticket.id, "I'll check the recording failure.", person=_SUPPORT)
        again = Inbox.open(
            SAMPLES, analyzer=Hanging(), store=PostgresTicketStore(self.dsn), clock=clock, wait_limit=0.05,
        )
        signed = again.get(ticket.id, _SUPPORT)
        self.assertIsNotNone(signed)
        assert signed is not None
        self.assertEqual(
            [(reply.author, reply.body) for reply in signed.replies],
            [(_SUPPORT.name, "I'll check the recording failure.")],
        )
        self.assertIsNone(signed.pending)
        seen = again.open_customer(ticket.id, ticket.credential)
        self.assertEqual(
            [(reply.author, reply.body) for reply in seen.replies],
            [(_SUPPORT.name, "I'll check the recording failure.")],
        )

    async def test_a_persisted_support_draft_expires_when_the_customer_speaks(self) -> None:
        release = asyncio.Event()
        quote = "Cloud recording can be stored in COS or VOD."

        class Analyzer(FixedAnalyzer):
            async def draft(self, body: str) -> _Draft:
                draft = await super().draft(body)
                if "reject this follow-up" in body:
                    return draft.model_copy(update={"evidence": ["fabricated evidence"]})
                return draft

        class Documents:
            async def open(self, body: str) -> DocumentationPage:
                await release.wait()
                return DocumentationPage(url="https://trtc.io/document/45169", quote=quote)

        inbox = Inbox.open(
            SAMPLES, analyzer=Analyzer(), documents=Documents(),
            store=PostgresTicketStore(self.dsn), wait_limit=0.05,
        )
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        inbox.reply(ticket.id, "I'll check the recording settings.", person=_SUPPORT)
        release.set()
        reopened = self.open_inbox()
        async with asyncio.timeout(3):
            while True:
                drafted = reopened.get(ticket.id, _SUPPORT)
                assert drafted is not None
                if drafted.reply_draft is not None:
                    break
                await asyncio.sleep(0.01)

        self.assertIn(quote, drafted.reply_draft)
        self.assertNotIn(quote, reopened.open_customer(ticket.id, ticket.credential).model_dump_json())
        with self.assertRaises(QuoteRejected):
            await inbox.append_customer_message(
                ticket.id, "Please reject this follow-up.", credential=ticket.credential,
            )
        restored = reopened.get(ticket.id, _SUPPORT)
        assert restored is not None
        self.assertEqual(restored.messages, drafted.messages)
        self.assertEqual(restored.reply_draft, drafted.reply_draft)

        latest = await inbox.append_customer_message(
            ticket.id, "Can you check the storage region?", credential=ticket.credential,
        )
        self.assertIsNone(latest.reply_draft)
        self.assertEqual(latest.replies, drafted.replies)

        colleague = SupportPerson(name="Avery Quinn")
        with self.assertRaises(ReplyContextChanged):
            reopened.reply(ticket.id, "Old edited draft", person=colleague, expected_revision=drafted.reply_revision)
        signed = reopened.reply(
            ticket.id, "I'll check the storage region.", person=colleague, expected_revision=latest.reply_revision,
        )
        self.assertEqual([reply.author for reply in signed.replies], [_SUPPORT.name, colleague.name])
        self.assertEqual(signed, reopened.get(ticket.id, _SUPPORT))

    async def test_reopening_keeps_a_quoted_reply_and_an_unopened_page(self) -> None:
        class Analyzer:
            async def draft(self, body: str) -> _Draft:
                return _Draft(
                    title="Cloud recording",
                    kind="support",
                    summary="Read the opened page." if "AWS" not in body else "The page did not open.",
                    support_steps=[],
                    evidence=[],
                    questions=[],
                )

        class Documents:
            async def open(self, body: str) -> DocumentationPage | None:
                if "AWS" in body:
                    return None
                return DocumentationPage(
                    url="https://trtc.io/document/45169",
                    quote="Cloud recording can be stored in COS or VOD.",
                )

        clock = _Clock()
        inbox = Inbox.open(
            SAMPLES,
            analyzer=Analyzer(),
            documents=Documents(),
            store=PostgresTicketStore(self.dsn),
            clock=clock,
        )
        quoted = await inbox.submit(Letter(customer="Cypress Video", body="Do you support cloud recording?"))
        unanswered = await inbox.submit(Letter(
            customer="Northwind Studio", body="Can recordings be stored on AWS?",
        ))
        clock.advance(45)

        reopened = Inbox.open(
            SAMPLES,
            analyzer=Analyzer(),
            documents=Documents(),
            store=PostgresTicketStore(self.dsn),
            clock=clock,
        )
        kept = reopened.get(quoted.id, _SUPPORT)
        self.assertIsNotNone(kept)
        assert kept is not None and kept.triage is not None
        self.assertIsNone(kept.pending)
        self.assertEqual(kept.triage.summary, "Read the opened page.")
        self.assertEqual(
            [(reply.author, reply.body) for reply in kept.replies],
            [(None, "Cloud recording can be stored in COS or VOD.\nhttps://trtc.io/document/45169")],
        )
        customer = reopened.open_customer(quoted.id, quoted.credential)
        self.assertEqual(customer.replies, kept.replies)
        self.assertNotIn("pending", customer.model_dump())

        waiting = reopened.get(unanswered.id, _SUPPORT)
        self.assertIsNotNone(waiting)
        assert waiting is not None and waiting.pending is not None
        self.assertEqual(
            [(reply.author, reply.body) for reply in waiting.replies],
            [(None, "I can't answer this.")],
        )
        self.assertEqual(waiting.pending.reason, "documentation-unopened")
        self.assertEqual(waiting.pending.waiting_seconds, 45)

    def test_alembic_creates_four_ticket_tables_in_the_search_path(self) -> None:
        PostgresTicketStore(self.dsn)
        with connect(self.dsn) as connection:
            tables = {
                row[0] for row in connection.execute(
                    """
                    SELECT table_name FROM information_schema.tables
                    WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'
                    """
                ).fetchall()
            }
            ticket_columns = {
                row[0] for row in connection.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'rtc_tickets'
                    """
                ).fetchall()
            }
            cascades = connection.execute(
                """
                SELECT tc.table_name, rc.delete_rule
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.referential_constraints AS rc
                  ON rc.constraint_schema = tc.constraint_schema
                 AND rc.constraint_name = tc.constraint_name
                WHERE tc.constraint_schema = current_schema()
                  AND tc.constraint_type = 'FOREIGN KEY'
                """
            ).fetchall()
            identity = connection.execute(
                """
                SELECT is_identity, identity_start
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'rtc_tickets' AND column_name = 'number'
                """
            ).fetchone()
            generated_id = connection.execute(
                """
                SELECT is_generated, generation_expression
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'rtc_tickets' AND column_name = 'id'
                """
            ).fetchone()
            def columns(table: str) -> set[str]:
                return {
                    row[0] for row in connection.execute(
                        """
                        SELECT column_name FROM information_schema.columns
                        WHERE table_schema = current_schema() AND table_name = %s
                        """,
                        (table,),
                    ).fetchall()
                }

            handoff_columns = columns("rtc_handoffs")
            message_columns = columns("rtc_ticket_messages")
            operation_columns = columns("rtc_ticket_operations")
            message_index = connection.execute(
                """
                SELECT indexdef FROM pg_indexes
                WHERE schemaname = current_schema() AND tablename = 'rtc_ticket_messages'
                  AND indexdef LIKE '%%message_index%%'
                """
            ).fetchone()
            revision = connection.execute("SELECT version_num FROM alembic_version").fetchall()

        self.assertTrue(
            {"rtc_tickets", "rtc_handoffs", "rtc_ticket_messages", "rtc_ticket_operations", "alembic_version"} <= tables
        )
        self.assertFalse(tables & {
            "rtc_opportunities", "rtc_messages", "rtc_operations",
            "rtc_document_pages", "rtc_document_passages", "rtc_document_quotes",
        })
        self.assertNotIn("content", ticket_columns)
        self.assertEqual(ticket_columns, {
            "number", "id", "sample_order", "title", "customer", "credential", "reply_draft", "reply_revision",
            "taken_over", "handed_back_by", "awaiting_reply", "pending_reason", "triage_kind", "triage_payload",
        })
        self.assertEqual(handoff_columns, {"ticket_number", "owner", "confirmed_by", "withdrawn_by"})
        self.assertEqual(message_columns, {
            "id", "ticket_number", "seq", "kind", "message_index", "body", "author", "occurred_at", "citations",
        })
        self.assertEqual(operation_columns, {
            "id", "ticket_number", "seq", "kind", "actor", "at", "engineer",
        })
        self.assertEqual(
            {table for table, rule in cascades if rule == "CASCADE"},
            {"rtc_handoffs", "rtc_ticket_messages", "rtc_ticket_operations"},
        )
        self.assertEqual(identity, ("YES", "1043"))
        self.assertEqual(generated_id[0], "ALWAYS")
        self.assertIn("RTC-", generated_id[1])
        self.assertIsNotNone(message_index)
        self.assertIn("message_index IS NOT NULL", message_index[0])
        self.assertEqual(revision, [("0001_relational_tickets",)])

    async def test_deleting_a_ticket_removes_its_conversation_opportunity_and_operations(self) -> None:
        store = PostgresTicketStore(self.dsn)
        inbox = Inbox.open(SAMPLES, analyzer=FixedAnalyzer(), store=store)
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        inbox.confirm_handoff(ticket.id, "Maya Chen", person=_SUPPORT)
        inbox.reply(ticket.id, "I'll check the recording failure.", person=_SUPPORT)
        store.delete(ticket.id)

        with connect(self.dsn) as connection:
            counts = connection.execute(
                """
                SELECT
                    (SELECT count(*) FROM rtc_tickets WHERE id = %s),
                    (SELECT count(*) FROM rtc_ticket_messages WHERE ticket_number = 1043),
                    (SELECT count(*) FROM rtc_handoffs WHERE ticket_number = 1043),
                    (SELECT count(*) FROM rtc_ticket_operations WHERE ticket_number = 1043)
                """,
                (ticket.id,),
            ).fetchone()
        self.assertEqual(counts, (0, 0, 0, 0))

    def test_a_ticket_keeps_at_most_one_current_solution_engineer(self) -> None:
        PostgresTicketStore(self.dsn)
        Inbox.open(SAMPLES, analyzer=FixedAnalyzer(), store=PostgresTicketStore(self.dsn))
        with connect(self.dsn) as connection:
            with self.assertRaises(UniqueViolation):
                connection.execute(
                    """
                    INSERT INTO rtc_handoffs (ticket_number, owner, confirmed_by)
                    VALUES (
                        (SELECT number FROM rtc_tickets WHERE id = 'RTC-1042'),
                        'Maya Chen', 'Riley Cho'
                    ),
                    (
                        (SELECT number FROM rtc_tickets WHERE id = 'RTC-1042'),
                        'Jordan Lee', 'Riley Cho'
                    )
                    """
                )
            connection.rollback()

    async def test_an_update_locks_the_ticket_and_keeps_unchanged_conversation_rows(self) -> None:
        held = Event()
        release = Event()

        class PausingStore(PostgresTicketStore):
            def _write(self, connection, previous, ticket):
                result = super()._write(connection, previous, ticket)
                signed = ticket.replies[-1].author if ticket.replies != previous.replies and ticket.replies else None
                if signed:
                    held.set()
                    if not release.wait(timeout=5):
                        raise TimeoutError
                return result

        store = PausingStore(self.dsn)
        inbox = Inbox.open(SAMPLES, analyzer=FixedAnalyzer(), store=store)
        ticket = await inbox.submit(Letter(customer="Cypress Video", body=_PILOT))
        with connect(self.dsn) as connection:
            before = connection.execute(
                """
                SELECT seq, ctid::text, body FROM rtc_ticket_messages
                WHERE ticket_number = (SELECT number FROM rtc_tickets WHERE id = %s)
                ORDER BY seq
                """,
                (ticket.id,),
            ).fetchall()

        def reply() -> None:
            inbox.reply(ticket.id, "I'll check the recording failure.", person=_SUPPORT)

        writing = asyncio.create_task(asyncio.to_thread(reply))
        try:
            self.assertTrue(await asyncio.to_thread(held.wait, 3))
            with connect(self.dsn, autocommit=True) as connection:
                with self.assertRaises(LockNotAvailable):
                    connection.execute(
                        "SELECT id FROM rtc_tickets WHERE id = %s FOR UPDATE NOWAIT",
                        (ticket.id,),
                    )
        finally:
            release.set()
        await writing

        with connect(self.dsn) as connection:
            after = connection.execute(
                """
                SELECT seq, ctid::text, kind, body FROM rtc_ticket_messages
                WHERE ticket_number = (SELECT number FROM rtc_tickets WHERE id = %s)
                ORDER BY seq
                """,
                (ticket.id,),
            ).fetchall()
        self.assertEqual(after[0][:3], (*before[0][:2], "customer"))
        self.assertEqual(after[0][3], _PILOT)
        self.assertEqual([row[2] for row in after], ["customer", "reply"])
        self.assertEqual(after[1][3], "I'll check the recording failure.")


class _Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class TicketStorageBoundaryTest(TestCase):
    def test_domain_and_http_do_not_own_ticket_tables_or_sessions(self) -> None:
        roots = [
            Path("api/tickets/domain.py"),
            Path("api/tickets/inbox.py"),
            Path("api/tickets/store.py"),
            Path("api/http/app.py"),
            Path("api/http/customer_updates.py"),
            Path("api/documents"),
        ]
        offenders = []
        for root in roots:
            paths = [root] if root.is_file() else root.rglob("*.py")
            for path in paths:
                source = path.read_text()
                if "sqlalchemy" in source or "Session(" in source or "rtc_ticket_messages" in source:
                    offenders.append(str(path))
        self.assertEqual(offenders, [])
