import asyncio
import logging
from collections.abc import AsyncIterator
from threading import Event

from psycopg import OperationalError, connect, sql


# PostgreSQL notifications are database-wide. Scope them to the ticket schema.
CHANNEL = "'rtc_customer_updates_' || md5(current_schema())"
logger = logging.getLogger(__name__)


class CustomerUpdates:
    """Relay customer updates from a PostgreSQL listener or the local ticket store."""

    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url
        self._stopped = Event()
        self._ready = database_url is None
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = {}

    def stop(self) -> None:
        self._stopped.set()

    async def listen(self) -> None:
        if self._database_url is not None:
            await asyncio.to_thread(self._listen, self._database_url, asyncio.get_running_loop())

    def _listen(self, database_url: str, loop: asyncio.AbstractEventLoop) -> None:
        while not self._stopped.is_set():
            try:
                with connect(database_url, autocommit=True, connect_timeout=5) as connection:
                    row = connection.execute("SELECT " + CHANNEL).fetchone()
                    assert row is not None
                    connection.execute(sql.SQL("LISTEN {}").format(sql.Identifier(row[0])))
                    loop.call_soon_threadsafe(self._listener_ready)
                    while not self._stopped.is_set():
                        for notice in connection.notifies(timeout=1, stop_after=1):
                            loop.call_soon_threadsafe(self.updated, notice.payload)
            except OperationalError:
                loop.call_soon_threadsafe(self._listener_lost)
                if not self._stopped.is_set():
                    logger.warning("Customer update listener disconnected. Retrying PostgreSQL LISTEN.")
                    self._stopped.wait(1)

    def _listener_ready(self) -> None:
        self._ready = True
        self._broadcast_status("ready")

    def _listener_lost(self) -> None:
        if self._ready:
            self._ready = False
            self._broadcast_status("unavailable")

    def _broadcast_status(self, signal: str) -> None:
        for subscribers in self._subscribers.values():
            for subscriber in subscribers:
                if not subscriber.empty():
                    subscriber.get_nowait()
                subscriber.put_nowait(signal)

    def updated(self, ticket_id: str) -> None:
        for subscriber in self._subscribers.get(ticket_id, ()):
            if subscriber.empty():
                subscriber.put_nowait("updated")

    async def events(self, ticket_id: str) -> AsyncIterator[str]:
        subscriber: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        subscribers = self._subscribers.setdefault(ticket_id, set())
        subscribers.add(subscriber)
        subscriber.put_nowait("ready" if self._ready else "unavailable")
        try:
            while True:
                try:
                    signal = await asyncio.wait_for(subscriber.get(), timeout=15)
                except TimeoutError:
                    signal = "heartbeat"
                yield f"event: {signal}\ndata: {{}}\n\n"
        finally:
            subscribers.remove(subscriber)
            if not subscribers:
                del self._subscribers[ticket_id]
