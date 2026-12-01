"use client";

import { ArrowRight, AudioLines } from "lucide-react";
import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { DeskFrame } from "../frame";
import { ReplyCitations } from "../reply-citation";
import {
  appendCustomerMessage, fetchCustomerTicket, LetterSubmissionError, openCustomerTicket, readWithTimeout,
  subscribeToCustomerTicket,
  type CustomerTicket as CustomerRecord, type Reply,
} from "../../lib/tickets";

type Submission =
  | { status: "idle" | "invalid" | "pending" }
  | { status: "error"; message: string };

function failure(error: unknown, fallback: string) {
  return error instanceof LetterSubmissionError
    ? "Could not save that message. Nothing new was added. Try again."
    : fallback;
}

export function OpenTicket() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [body, setBody] = useState("");
  const [submission, setSubmission] = useState<Submission>({ status: "idle" });
  const nameField = useRef<HTMLInputElement>(null);
  const messageField = useRef<HTMLTextAreaElement>(null);
  const pending = submission.status === "pending";
  const nameInvalid = submission.status === "invalid" && !name.trim();
  const messageInvalid = submission.status === "invalid" && !body.trim();

  async function openTicket(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    if (!name.trim() || !body.trim()) {
      setSubmission({ status: "invalid" });
      (name.trim() ? messageField : nameField).current?.focus();
      return;
    }

    setSubmission({ status: "pending" });
    try {
      const ticket = await openCustomerTicket({ customer: name.trim(), body });
      router.push("/customer/" + encodeURIComponent(ticket.id) + "/" + encodeURIComponent(ticket.credential));
    } catch (error) {
      setSubmission({
        status: "error",
        message: failure(error, "Could not confirm that your ticket opened. Try again."),
      });
    }
  }

  return (
    <DeskFrame section="Customer">
      <main className="frame workspace">
        <div className="page-intro">
          <p className="eyebrow">Customer</p>
          <h1>Open a ticket</h1>
          <p>Ask about joining a TRTC room, native SDK errors, App SDK releases, or cloud recording.</p>
          <ul className="customer-examples">
            <li>Which parameters do I pass when joining a room with Web SDK v5?</li>
            <li>What does error -3301 mean in the Android SDK?</li>
            <li>Can cloud recording save each participant separately?</li>
          </ul>
        </div>
        <section className="customer-panel">
          <form className="customer-form" onSubmit={openTicket} noValidate aria-busy={pending}>
            <label htmlFor="customer-name">Your name</label>
            <input
              id="customer-name" ref={nameField} value={name} required disabled={pending}
              autoComplete="name"
              aria-invalid={nameInvalid} aria-describedby={nameInvalid ? "customer-name-error" : undefined}
              onChange={(event) => setName(event.target.value)}
            />
            {nameInvalid && <p className="error-note" id="customer-name-error">Enter your name.</p>}
            <label htmlFor="customer-message">Your message</label>
            <textarea
              id="customer-message" className="resize-none" ref={messageField} value={body} rows={5}
              required disabled={pending}
              aria-invalid={messageInvalid} aria-describedby={messageInvalid ? "customer-message-error" : undefined}
              onChange={(event) => setBody(event.target.value)}
            />
            {messageInvalid && <p className="error-note" id="customer-message-error">Write your message.</p>}
            <button className="action" type="submit" disabled={pending}>
              <span>{pending ? "Sending…" : "Open ticket"}</span>
              <ArrowRight size={16} />
            </button>
            {submission.status === "error" && <p className="error-note" role="alert">{submission.message}</p>}
          </form>
        </section>
      </main>
    </DeskFrame>
  );
}

type TicketView =
  | { status: "loading" }
  | { status: "missing" }
  | { status: "error" }
  | { status: "ready"; ticket: CustomerRecord };

function sameConversation(current: CustomerRecord, next: CustomerRecord) {
  return current.title === next.title
    && current.awaiting_reply === next.awaiting_reply
    && current.messages.length === next.messages.length
    && current.replies.length === next.replies.length
    && current.messages.every((message, index) =>
      message.body === next.messages[index]?.body && message.spoken_at === next.messages[index]?.spoken_at)
    && current.replies.every((reply, index) =>
      reply.body === next.replies[index]?.body && reply.author === next.replies[index]?.author);
}

function olderThan(current: CustomerRecord, next: CustomerRecord) {
  return next.messages.length < current.messages.length || next.replies.length < current.replies.length;
}

function sentAt(value: string | null | undefined) {
  if (!value) return null;
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : time;
}

type ThreadTurn = {
  key: string;
  role: "customer" | "desk";
  body: string;
  author: string | null;
  at: number | null;
  index: number;
  citation?: Reply["citation"];
  additional_citations?: Reply["additional_citations"];
};

function threadTurns(ticket: CustomerRecord): ThreadTurn[] {
  const turns: ThreadTurn[] = [
    ...ticket.messages.map((message, index) => ({
      key: "message-" + index,
      role: "customer" as const,
      body: message.body,
      author: null,
      at: sentAt(message.spoken_at),
      index,
    })),
    ...ticket.replies.map((reply, index) => ({
      key: "reply-" + index,
      role: "desk" as const,
      body: reply.body,
      author: reply.author,
      at: sentAt(reply.sent_at),
      index,
      citation: reply.citation,
      additional_citations: reply.additional_citations,
    })),
  ];
  return turns.sort((left, right) => {
    if (left.at !== null && right.at !== null && left.at !== right.at) return left.at - right.at;
    if (left.at !== null && right.at === null) return -1;
    if (left.at === null && right.at !== null) return 1;
    if (left.role !== right.role) return left.role === "customer" ? -1 : 1;
    return left.index - right.index;
  });
}

export function CustomerTicket({ ticketId, credential }: { ticketId: string; credential: string }) {
  const [view, setView] = useState<TicketView>({ status: "loading" });
  const [body, setBody] = useState("");
  const [submission, setSubmission] = useState<Submission>({ status: "idle" });
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [connection, setConnection] = useState<"connecting" | "ready" | "unavailable">("connecting");
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [manualRefreshing, setManualRefreshing] = useState(false);
  const refreshConversation = useRef<(() => void) | null>(null);
  const [expiredDeadline, setExpiredDeadline] = useState<number | null>(null);
  const messageField = useRef<HTMLTextAreaElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const pending = submission.status === "pending";
  const messageInvalid = submission.status === "invalid" && !body.trim();
  const ticket = view.status === "ready" ? view.ticket : undefined;
  const deadline = ticket?.replyWaitDeadline ?? null;
  const awaitingReply = ticket?.awaiting_reply && (deadline === null || deadline !== expiredDeadline);

  useEffect(() => {
    if (deadline === null) return;
    const timer = window.setTimeout(() => setExpiredDeadline(deadline), Math.max(0, deadline - performance.now()));
    return () => window.clearTimeout(timer);
  }, [deadline]);

  useEffect(() => {
    const controller = new AbortController();
    void readWithTimeout(controller.signal, (signal) => fetchCustomerTicket(ticketId, credential, signal)).then(
      (ticket) => {
        if (!controller.signal.aborted) setView(ticket ? { status: "ready", ticket } : { status: "missing" });
      },
      () => {
        if (!controller.signal.aborted) setView({ status: "error" });
      },
    );
    return () => controller.abort();
  }, [ticketId, credential, loadAttempt]);

  useEffect(() => {
    if (view.status !== "ready") return;
    const controller = new AbortController();
    let refreshing = false;
    let queuedRead: { retry: boolean } | undefined;
    let retryTimer: number | undefined;

    async function refresh(retry: boolean) {
      window.clearTimeout(retryTimer);
      queuedRead = { retry: retry || queuedRead?.retry === true };
      if (refreshing) return;

      refreshing = true;
      while (queuedRead && !controller.signal.aborted) {
        const read = queuedRead;
        queuedRead = undefined;
        try {
          const ticket = await readWithTimeout(controller.signal, (signal) => fetchCustomerTicket(ticketId, credential, signal));
          if (controller.signal.aborted) return;
          if (!ticket) throw new Error("Ticket unavailable");
          setRefreshFailed(false);
          setView((current) => {
            if (current.status !== "ready" || olderThan(current.ticket, ticket) || sameConversation(current.ticket, ticket)) {
              return current;
            }
            return { status: "ready", ticket };
          });
        } catch {
          if (controller.signal.aborted) return;
          if (queuedRead) continue;
          if (read.retry) {
            retryTimer = window.setTimeout(() => void refresh(false), 1000);
          } else {
            setRefreshFailed(true);
          }
        }
      }
      refreshing = false;
      setManualRefreshing(false);
    }

    refreshConversation.current = () => {
      setManualRefreshing(true);
      void refresh(false);
    };
    const unsubscribe = subscribeToCustomerTicket(ticketId, credential, (event) => {
      if (event !== "updated") setConnection(event);
      if (event !== "unavailable") void refresh(true);
    });
    return () => {
      refreshConversation.current = null;
      unsubscribe();
      controller.abort();
      window.clearTimeout(retryTimer);
    };
  }, [ticketId, credential, view.status]);

  useEffect(() => {
    const thread = threadRef.current;
    if (thread) thread.scrollTop = thread.scrollHeight;
  }, [view]);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || view.status !== "ready") return;
    if (!body.trim()) {
      setSubmission({ status: "invalid" });
      messageField.current?.focus();
      return;
    }

    setSubmission({ status: "pending" });
    try {
      const ticket = await appendCustomerMessage(view.ticket.id, view.ticket.credential, body);
      setBody("");
      setSubmission({ status: "idle" });
      // The event-triggered read may already include this message and a newer waiting state.
      setView((current) => current.status === "ready" && current.ticket.messages.length >= ticket.messages.length
        ? current
        : { status: "ready", ticket });
    } catch (error) {
      setSubmission({
        status: "error",
        message: failure(error, "Could not add this message. Check the conversation before trying again."),
      });
    }
  }

  const turns = ticket ? threadTurns(ticket) : [];
  const lastTurn = turns.at(-1);

  return (
    <main className="customer-shell">
      <header className="customer-head">
        <div className="customer-measure">
          <div className="brand">
            <span className="brand-icon"><AudioLines size={18} /></span>
            <strong>Relay Desk</strong>
            <span className="brand-divider" />
            <span className="brand-section">Customer</span>
          </div>
          <h1>{ticket ? ticket.title : "Your ticket"}</h1>
          {ticket && (
            <p className="customer-meta">
              <span className="mono">{ticket.id}</span>
              <span className="separator" />
              <span>{ticket.customer}</span>
              <span className="separator" />
              <span>Save this address to return to your ticket.</span>
            </p>
          )}
        </div>
      </header>

      <div className="customer-thread" ref={threadRef}>
        <div className="customer-measure customer-log" aria-label="Conversation">
          {view.status === "loading" && <p className="customer-status" role="status">Loading your ticket…</p>}
          {view.status === "missing" && <p className="customer-status">This ticket is not open.</p>}
          {view.status === "error" && (
            <div className="customer-status" role="alert">
              <strong>Ticket unavailable</strong>
              <p>Check that the desk is running, then try again.</p>
              <button className="action" type="button" onClick={() => {
                setView({ status: "loading" });
                setLoadAttempt((attempt) => attempt + 1);
              }}>Retry loading ticket</button>
            </div>
          )}
          {turns.map((turn) => (
            turn.role === "customer" ? (
              <div className="message customer" key={turn.key}>
                <p>{turn.body}</p>
              </div>
            ) : (
              <div className="message desk" key={turn.key}>
                <span className="customer-author">{turn.author ?? "Relay Desk"}</span>
                <p>{turn.body}</p>
                <ReplyCitations citation={turn.citation} additional_citations={turn.additional_citations} />
              </div>
            )
          ))}
          <div className="customer-status" role="status">
            {pending ? "Sending…" : awaitingReply
              ? "Message received. Checking official TRTC documentation…"
              : lastTurn?.role === "customer" ? "Message received. You can add more details here." : null}
          </div>
        </div>
      </div>

      {ticket && (
        <form className="customer-dock" onSubmit={send} noValidate aria-busy={pending}>
          <div className="customer-measure">
            <div className="customer-refresh">
              <div className="customer-status" role="status">
                {connection === "unavailable" && <span>Live updates are disconnected.</span>}
                {connection === "connecting" && <span>Connecting to live updates…</span>}
                {manualRefreshing ? <span>Refreshing conversation…</span>
                  : refreshFailed && <span>Could not refresh the conversation.</span>}
              </div>
              {(connection !== "ready" || refreshFailed || manualRefreshing) && (
                <button className="action" type="button" aria-disabled={manualRefreshing} onClick={() => {
                  if (!manualRefreshing) refreshConversation.current?.();
                }}>Refresh conversation</button>
              )}
            </div>
            <div className="customer-compose">
              <label className="visually-hidden" htmlFor="follow-up">Add a message</label>
              <textarea
                id="follow-up" ref={messageField} value={body} rows={1} required disabled={pending}
                placeholder="Add a message"
                aria-invalid={messageInvalid} aria-describedby={messageInvalid ? "follow-up-error" : undefined}
                onChange={(event) => setBody(event.target.value)}
              />
              <button className="customer-send" type="submit" disabled={pending} aria-label={pending ? "Sending…" : "Send message"}>
                <ArrowRight size={18} />
              </button>
            </div>
            {messageInvalid && <p className="error-note" id="follow-up-error">Write your message.</p>}
            {submission.status === "error" && <p className="error-note" role="alert">{submission.message}</p>}
          </div>
        </form>
      )}
    </main>
  );
}
