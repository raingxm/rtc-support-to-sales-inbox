import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest import skipUnless
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from api.db.engine import get_engine
from api.db.migrations import upgrade_schema
from api.documents.fetcher import ReadingPage
from api.documents.postgres import PostgresDocumentIndex
from api.documents.search import SectionVersion
from api.documents.service import TrtcDocuments
from api.documents.topics import PASSAGES, candidates
from api.model_analyzer import DocumentAnswer, DocumentEvidence
from api.tickets.domain import DocumentationPage, Letter, SupportPerson, _Draft
from api.tickets.inbox import Inbox
from tests.trtc_pilot_cases import CASES
from tests.trtc_reading_pages import JOIN, WEB_EN, WEB_ZH, reading_page, reading_pages


@skipUnless(os.getenv("RTC_TEST_DATABASE_URL"), "set RTC_TEST_DATABASE_URL to run against PostgreSQL")
class CustomerDocumentTests(unittest.IsolatedAsyncioTestCase):
    person = SupportPerson(name="Riley")

    async def settled(self, inbox, ticket):
        async with asyncio.timeout(2):
            while (view := inbox.open_customer(ticket.id, ticket.credential)).awaiting_reply:
                await asyncio.sleep(0.005)
        return view

    async def test_saved_ticket_address_opens_while_document_lookup_is_waiting(self):
        started = asyncio.Event()
        release = asyncio.Event()

        class Documents:
            async def open(self, body):
                started.set()
                await release.wait()
                return DocumentationPage(
                    url="https://trtc.io/document/48424",
                    quote="Call trtc.enterRoom() to enter the room.",
                    explanation="Use TRTC Web SDK v5 to join the room.",
                )

        inbox = Inbox(documents=Documents())
        ticket = await inbox.submit(
            Letter(customer="Pilot", body="How do I join a room with Web v5?"),
            acknowledge=True,
        )
        try:
            await asyncio.wait_for(started.wait(), 1)
            view = inbox.open_customer(ticket.id, ticket.credential)
            self.assertTrue(view.awaiting_reply)
            self.assertEqual(view.messages[0].body, "How do I join a room with Web v5?")
            self.assertEqual(view.replies, ())
        finally:
            release.set()

        view = await self.settled(inbox, ticket)
        self.assertIn("Web SDK v5", view.replies[0].body)
        self.assertEqual(view.replies[0].citation.url, "https://trtc.io/document/48424")
        self.assertIsNone(inbox.get(ticket.id, self.person).pending)

    def setUp(self):
        database_url = os.environ["RTC_TEST_DATABASE_URL"]
        self.schema = sql.Identifier(f"rtc_test_{uuid4().hex}")
        with connect(database_url) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(self.schema))
        self.addCleanup(self.drop_test_schema)
        self.dsn = make_conninfo(database_url, options=f"-c search_path={self.schema.as_string()}")
        upgrade_schema(get_engine(self.dsn))
        self.pages = reading_pages()
        self.now_at = datetime(2026, 11, 19, tzinfo=timezone.utc)
        self.docs = self.documents(self.pages.__getitem__)
        self.inbox = Inbox(documents=self.docs, clock=self)

    def drop_test_schema(self) -> None:
        from api.tickets.postgres import dispose_ticket_engines

        dispose_ticket_engines()
        with connect(os.environ["RTC_TEST_DATABASE_URL"]) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(self.schema))

    def documents(self, fetch, *, sources=(), section_versions=(), answer=None) -> TrtcDocuments:
        return TrtcDocuments(
            PostgresDocumentIndex(self.dsn, sources, section_versions),
            fetch=fetch, now=self.now, answer=answer,
        )

    def now(self):
        return self.now_at

    async def ask(self, question, inbox=None):
        inbox = inbox or self.inbox
        ticket = await inbox.submit(Letter(customer="Pilot", body=question), acknowledge=True)
        return ticket, await self.settled(inbox, ticket)

    async def test_trial_questions_have_independent_retrieval_and_reply_expectations(self):
        for case in CASES:
            with self.subTest(case=case.name):
                matches = candidates([case.question])[:5]
                if case.passage:
                    self.assertIn(case.passage, {passage.key for passage, _ in matches})
                else:
                    self.assertEqual(matches, ())
                ticket, view = await self.ask(case.question)
                reply, = view.replies
                self.assertIn(case.expected_reply, reply.body)
                pending = self.inbox.get(ticket.id, self.person).pending
                if case.passage:
                    expected_urls = next(p.urls for p in PASSAGES if p.key == case.passage)
                    self.assertIn(reply.citation.url, expected_urls)
                    self.assertIn(case.expected_quote, reply.citation.quote)
                    self.assertIsNone(pending)
                else:
                    self.assertIsNone(reply.citation)
                    self.assertEqual(pending.reason, "documentation-unopened")

    async def test_related_follow_up_uses_same_address_and_current_language(self):
        ticket, _ = await self.ask(CASES[0].question)
        later = await self.inbox.append_customer_message(
            ticket.id, "What if the room ID is a string?", credential=ticket.credential, acknowledge=True,
        )
        view = await self.settled(self.inbox, later)
        self.assertEqual(view.id, ticket.id)
        self.assertEqual(len(view.messages), 2)
        self.assertIn("pass strRoomId", view.replies[-1].body)
        self.assertEqual(view.replies[-1].citation.url, WEB_EN)

    async def test_unsupported_platform_product_and_sdk_versions_go_to_support(self):
        for question in (
            "How do I join a room with the Zoom Video SDK Web v5?",
            "How do I join a room with Cisco Webex Web SDK v5?",
            "How do I use the Acme Web SDK v5 to join a room?",
            "How do I join a room with TRTC Web SDK v4?",
            "How do I join a room with TRTC Web SDK v6?",
            "How do I use enterRoom with TRTC Web SDK v6?",
            "How do I join a room with SDK 6.0 on TRTC Web?",
            "TRTC Web SDK v5: why does enterRoom fail with 12344?",
            "Does camera flash work on OHOS in App SDK 13.4? I saw it in 13.5.",
            "Does Web SDK v5 report Android native error -3301?",
            "Can TRTC cloud recording save each participant separately to AWS S3?",
            "Using TRTC Web SDK v4, can the local SDK record each participant separately?",
            "Can you check whether recording 998 was saved separately?",
        ):
            with self.subTest(question=question):
                ticket, view = await self.ask(question)
                self.assertIsNone(view.replies[0].citation)
                self.assertEqual(self.inbox.get(ticket.id, self.person).pending.reason, "documentation-unopened")

    async def test_follow_up_does_not_reuse_web_v5_after_a_platform_or_version_correction(self):
        for correction in ("Actually, we're on v4.", "Actually, we're using Flutter."):
            with self.subTest(correction=correction):
                ticket, _ = await self.ask(CASES[6].question)
                for body in (correction, "How do I join the room?"):
                    ticket = await self.inbox.append_customer_message(
                        ticket.id, body, credential=ticket.credential, acknowledge=True,
                    )
                    view = await self.settled(self.inbox, ticket)
                self.assertIsNone(view.replies[-1].citation)
                self.assertEqual(self.inbox.get(ticket.id, self.person).pending.reason, "documentation-unopened")

    async def test_an_official_passage_must_support_all_claims_in_the_reply(self):
        for url in ("https://trtc.io/document/39426", "https://trtc.io/zh/document/39426"):
            self.pages[url] = reading_page("TRTC SDK 13.5", "OHOS: Removed support for camera flash.")
        for url in ("https://trtc.io/document/40140", "https://trtc.io/zh/document/40140"):
            self.pages[url] = reading_page("-3301", "Failed to enter the room. Reinstall the app.")
        for question in (CASES[8].question, CASES[1].question):
            with self.subTest(question=question):
                ticket, view = await self.ask(question)
                self.assertIsNone(view.replies[-1].citation)
                self.assertEqual(self.inbox.get(ticket.id, self.person).pending.reason, "documentation-unopened")

    async def test_missing_web_version_asks_for_package_and_preserves_customer_log_context(self):
        _, view = await self.ask("How do I join a room with the TRTC Web SDK?")
        self.assertIn("package.json", view.replies[0].body)

        redacted = asyncio.Future()

        class Analyzer:
            async def draft(self, body):
                redacted.set_result(body)
                return _Draft(title="Native login issue", kind="support", summary="Check authentication.",
                              support_steps=[], questions=[], evidence=[])

        inbox = Inbox(analyzer=Analyzer(), documents=self.docs, clock=self)
        question = "Android SDK 13.5 at 11:30 UTC: -100018\nUserSig=fake-sig\nSDKSecretKey=fake-key"
        _, view = await self.ask(question, inbox)
        self.assertEqual(view.messages[0].body, question)
        self.assertIn("UserSig verification failed", view.replies[0].body)
        model_input = await asyncio.wait_for(redacted, 1)
        self.assertIn("Android SDK 13.5 at 11:30 UTC: -100018", model_input)
        self.assertNotIn("fake-sig", model_input)
        self.assertNotIn("fake-key", model_input)

    async def test_cache_is_reused_before_but_not_at_or_after_48_hours(self):
        checked_at = self.now()
        await self.ask(CASES[6].question)
        self.pages[WEB_EN] = ReadingPage(429)
        self.pages[WEB_ZH] = ReadingPage(503)
        for elapsed in (timedelta(hours=47, minutes=59), timedelta(hours=48), timedelta(hours=49)):
            with self.subTest(elapsed=elapsed):
                self.now_at = checked_at + elapsed
                ticket, view = await self.ask(CASES[6].question)
                self.assertEqual(view.replies[0].citation is not None, elapsed < timedelta(hours=48))
                self.assertEqual(self.inbox.get(ticket.id, self.person).pending is None, elapsed < timedelta(hours=48))

    async def test_404_410_and_deleted_quote_invalidate_cache_even_after_next_outage(self):
        for response in (
            ReadingPage(404),
            ReadingPage(410),
            ReadingPage(200, f"<article><p>API removed</p><script>{JOIN}</script></article>"),
        ):
            with self.subTest(status=response.status):
                self.pages[WEB_EN] = reading_page(JOIN)
                self.pages[WEB_ZH] = ReadingPage(503)
                _, view = await self.ask(CASES[6].question)
                self.assertIsNotNone(view.replies[0].citation)
                self.pages[WEB_EN] = response
                _, view = await self.ask(CASES[6].question)
                self.assertIsNone(view.replies[0].citation)
                self.pages[WEB_EN] = ReadingPage(503)
                _, view = await self.ask(CASES[6].question)
                self.assertIsNone(view.replies[0].citation)

    async def test_reimport_replaces_paragraphs_and_keeps_duplicate_imports_idempotent(self):
        initial_count = await asyncio.to_thread(self.docs.reimport)
        self.assertEqual(await asyncio.to_thread(self.docs.reimport), initial_count)
        changed = JOIN.replace("1234", "7654")
        self.pages[WEB_EN] = reading_page(changed, "If you need to use a string type roomId, use strRoomId.")
        self.assertEqual(await asyncio.to_thread(self.docs.reimport), initial_count)
        self.assertEqual(await asyncio.to_thread(self.docs.reimport), initial_count)
        self.pages[WEB_EN] = ReadingPage(503)
        _, view = await self.ask(CASES[6].question)
        self.assertEqual(view.replies[0].citation.quote, changed)

    async def test_an_older_read_cannot_restore_a_passage_after_a_newer_gone_response(self):
        first_read = Event()
        release = Event()

        def fetch(url):
            if url == WEB_ZH:
                return ReadingPage(503)
            if first_read.is_set():
                return ReadingPage(410)
            first_read.set()
            if not release.wait(2):
                raise TimeoutError
            return reading_page(JOIN)

        inbox = Inbox(documents=self.documents(fetch), clock=self)
        older = await inbox.submit(Letter(customer="Old read", body=CASES[6].question), acknowledge=True)
        try:
            self.assertTrue(await asyncio.to_thread(first_read.wait, 1))
            _, newer = await self.ask(CASES[6].question, inbox)
            self.assertIsNone(newer.replies[0].citation)
        finally:
            release.set()
        view = await self.settled(inbox, older)
        self.assertIsNone(view.replies[0].citation)

    async def test_unreadable_index_leaves_saved_ticket_in_support_queue(self):
        inbox = Inbox(documents=TrtcDocuments(
            PostgresDocumentIndex("postgresql://rtc@/none?host=/tmp/rtc-no-such-socket", (), ()),
            fetch=self.pages.__getitem__, now=self.now,
        ), clock=self)
        ticket, view = await self.ask(CASES[6].question, inbox)
        self.assertEqual(view.messages[0].body, CASES[6].question)
        self.assertIsNone(view.replies[0].citation)
        self.assertEqual(inbox.get(ticket.id, self.person).pending.reason, "documentation-unopened")

    async def test_web_search_uses_imported_pages_on_an_unmapped_question(self):
        urls = ("https://trtc.io/document/35166", "https://trtc.io/document/59655")
        auth_quote = "During development, use the console to generate a temporary UserSig."
        production_quote = "In production, your application server generates the UserSig."
        network_quote = "Listen for the NETWORK_QUALITY event to measure uplink and downlink quality."
        self.pages[urls[0]] = ReadingPage(200, f"""<article>
            <h2>How to generate UserSig for development and production</h2>
            <p>{auth_quote}</p><p>{production_quote}</p></article>""")
        self.pages[urls[1]] = ReadingPage(200, f"""<article>
            <h2>Network quality</h2><p>{network_quote}</p></article>""")
        bad_quote = False
        model_calls = []

        def answer(messages, passages):
            model_calls.append(messages)
            if "upload" in messages[-1]:
                return DocumentAnswer(answer=None, evidence=[])
            if "NETWORK_QUALITY" in messages[-1]:
                quotes = (network_quote,)
            else:
                self.assertNotIn("fixture-secret", " ".join(messages))
                quotes = (auth_quote, production_quote)
            evidence = [DocumentEvidence(
                excerpt=next(i for i, item in enumerate(passages) if quote in item.text),
                quote=f"{quote} fabricated" if bad_quote else quote,
            ) for quote in quotes]
            return DocumentAnswer(answer=" ".join(quotes), evidence=evidence)

        docs = self.documents(self.pages.__getitem__, sources=urls, answer=answer)
        await asyncio.to_thread(docs.reimport)
        inbox = Inbox(documents=docs, clock=self)
        auth_question = "How do I generate a temporary UserSig and then generate one for production?\nSDKSecretKey=fixture-secret"
        ticket, view = await self.ask(auth_question, inbox)
        self.assertEqual(view.replies[-1].citation.quote, auth_quote)
        self.assertEqual(view.replies[-1].additional_citations[0].quote, production_quote)
        self.assertIsNone(inbox.get(ticket.id, self.person).pending)

        _, view = await self.ask("What does NETWORK_QUALITY report about my network?", inbox)
        self.assertEqual(view.replies[-1].citation.quote, network_quote)
        call_count = len(model_calls)
        _, view = await self.ask("How do I generate a UserSig in Agora Web SDK?", inbox)
        self.assertIsNone(view.replies[-1].citation)
        self.assertEqual(len(model_calls), call_count)
        _, view = await self.ask("Did my UserSig log upload successfully?", inbox)
        self.assertIsNone(view.replies[-1].citation)

        bad_quote = True
        ticket, view = await self.ask(auth_question, inbox)
        self.assertIsNone(view.replies[-1].citation)
        self.assertEqual(inbox.get(ticket.id, self.person).pending.reason, "documentation-unopened")
        bad_quote = False
        self.pages[urls[0]] = ReadingPage(200, f"<article><p>{auth_quote}</p></article>")
        _, view = await self.ask(auth_question, inbox)
        self.assertIsNone(view.replies[-1].citation)
        self.pages[urls[0]] = ReadingPage(503)
        excerpts = await docs.open_turn(["NETWORK_QUALITY"])
        self.assertTrue(docs.can_publish(excerpts, self.now()))
        self.now_at += timedelta(hours=48)
        self.assertFalse(docs.can_publish(excerpts, self.now()))

    async def test_web_search_clarifies_missing_version_and_enforces_section_minimum(self):
        url = "https://trtc.io/document/59665"
        quote = "Set receiveWhenViewVisible to true when starting remote video."
        self.pages[url] = ReadingPage(200, f"""<article>
            <h2>Only subscribe while visible</h2><h3>Example</h3><p>{quote}</p></article>""")
        model_calls = []

        def answer(messages, passages):
            model_calls.append(messages)
            self.assertIn(quote, passages[0].text)
            return DocumentAnswer(answer=quote, evidence=[DocumentEvidence(excerpt=0, quote=quote)])

        docs = self.documents(
            self.pages.__getitem__, sources=(url,), answer=answer,
            section_versions=(SectionVersion(url, "Only subscribe while visible", (5, 4, 0)),),
        )
        await asyncio.to_thread(docs.reimport)
        inbox = Inbox(documents=docs, clock=self)
        question = "How do I use receiveWhenViewVisible in TRTC Web SDK?"
        needs_version, view = await self.ask(question, inbox)
        self.assertIn("full SDK version", view.replies[0].body)
        _, view = await self.ask(f"{question} I am on SDK 5.3.x.", inbox)
        self.assertIsNone(view.replies[0].citation)
        self.assertEqual(model_calls, [])

        _, view = await self.ask(f"{question} I am on SDK 5.4.0.", inbox)
        self.assertEqual(view.replies[0].citation.quote, quote)
        self.assertEqual(len(model_calls), 1)

        follow_up = await inbox.append_customer_message(
            needs_version.id, '"trtc-sdk-v5": "^5.4.0"', credential=needs_version.credential, acknowledge=True,
        )
        view = await self.settled(inbox, follow_up)
        self.assertEqual(view.replies[-1].citation.quote, quote)

        self.pages[url] = ReadingPage(200, f"<article><h2>Renamed heading</h2><p>{quote}</p></article>")
        _, view = await self.ask(f"{question} I am on SDK 5.4.0.", inbox)
        self.assertIsNone(view.replies[0].citation)
        self.pages[url] = ReadingPage(503)
        _, view = await self.ask(f"{question} I am on SDK 5.4.0.", inbox)
        self.assertIsNone(view.replies[0].citation)

    async def test_late_cached_passage_must_still_be_fresh_at_publication(self):
        for expires in (False, True):
            with self.subTest(expires=expires):
                self.now_at = datetime(2026, 11, 19, tzinfo=timezone.utc)
                self.pages[WEB_EN] = reading_page(JOIN)
                await self.ask(CASES[6].question)
                self.now_at += timedelta(hours=47, minutes=59)
                self.pages[WEB_EN] = ReadingPage(503)
                ready = asyncio.Event()
                release = asyncio.Event()

                class LateDocuments(TrtcDocuments):
                    async def open_turn(self, messages):
                        evidence = await super().open_turn(messages)
                        ready.set()
                        await release.wait()
                        return evidence

                documents = LateDocuments(
                    PostgresDocumentIndex(self.dsn, (), ()), fetch=self.pages.__getitem__, now=self.now,
                )
                inbox = Inbox(documents=documents, clock=self, wait_limit=0.03)
                ticket, view = await self.ask(CASES[6].question, inbox)
                await asyncio.wait_for(ready.wait(), 1)
                self.assertEqual(view.replies, ())
                self.assertEqual(inbox.get(ticket.id, self.person).pending.reason, "stopped-waiting")
                if expires:
                    self.now_at += timedelta(minutes=1)
                release.set()
                if not expires:
                    async with asyncio.timeout(1):
                        while not (view := inbox.open_customer(ticket.id, ticket.credential)).replies:
                            await asyncio.sleep(0.005)
                    self.assertEqual(view.replies[0].citation.quote, JOIN)
                    self.assertIsNone(inbox.get(ticket.id, self.person).pending)
                else:
                    # Let the result reach the store before checking that the next round
                    # can still be handled by support.
                    await asyncio.sleep(0.05)
                    self.assertEqual(inbox.open_customer(ticket.id, ticket.credential).replies, ())
                    self.assertEqual(inbox.get(ticket.id, self.person).pending.reason, "stopped-waiting")
