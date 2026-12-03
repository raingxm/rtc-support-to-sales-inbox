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
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import make_conninfo
from uvicorn import Config, Server

from api.document_search import SectionVersion
from api.inbox import (
    DocumentationPage, HandoffRejected, Inbox, Letter, Owner, QuoteRejected, ReplyContextChanged, SAMPLES, SupportPerson,
    TicketNotFound, _Draft,
)
from api.postgres import PostgresTicketStore
from api.main import create_app
from api.model_analyzer import DocumentAnswer, DocumentEvidence
from api.postgres_documents import PostgresDocumentIndex
from api.trtc_documents import ReadingPage, TrtcDocuments, configured_documents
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
                    IF NEW.content->'replies'->-1->>'body' = 'Rollback this reply' THEN
                        RAISE EXCEPTION 'test rejects reply at commit';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE CONSTRAINT TRIGGER reject_test_reply
                AFTER UPDATE ON rtc_tickets DEFERRABLE INITIALLY DEFERRED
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
        with patch("api.customer_updates.connect", side_effect=connect_listener):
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
            rows = connection.execute("SELECT ticket_number, owner FROM rtc_handoffs").fetchall()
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

        kept = self.open_inbox().get(ticket.id, _SUPPORT)
        self.assertEqual(kept, handed)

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


class _Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)
