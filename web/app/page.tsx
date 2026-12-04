"use client";

import {
  Activity, ArrowRight, Check, ChevronRight, CircleHelp,
  Headset, Inbox, Route, ScanLine, Wrench,
} from "lucide-react";
import { type FormEvent, type ReactNode, type Ref, useEffect, useRef, useState } from "react";
import { DeskFrame } from "./frame";
import { ReplyCitations } from "./reply-citation";
import {
  createHandoff, fetchTicket, handBack as requestHandBack, LetterSubmissionError, listTickets, owners, readWithTimeout,
  ReplyContextChanged, sendReply, signIn, submitLetter,
  withdrawHandoff,
  supportName, supportToken, SupportSignInRequired, type EvidenceSpan, type Owner, type Reply, type Ticket,
} from "../lib/tickets";

const kindLabels = {
  mixed: "Opportunity",
  support: "Support only",
  clarify: "Needs context",
};

const pendingLabels = {
  "stopped-waiting": "Stopped waiting",
  "documentation-unopened": "No documentation page",
};

const activityLabels = {
  takeover: "Took over",
  "hand-back": "Handed back",
  confirm: "Confirmed handoff",
  withdraw: "Withdrew handoff",
};

function QueueBadges({ ticket }: { ticket: Ticket }) {
  const badges: { key: string; className: string; label: string }[] = [];
  if (ticket.pending) {
    badges.push({
      key: "pending",
      className: "badge pending",
      label: `${pendingLabels[ticket.pending.reason]} · ${formatWait(ticket.pending.waiting_seconds)}`,
    });
  }
  if (ticket.taken_over) {
    badges.push({ key: "takeover", className: "badge takeover", label: "With support" });
  }
  if (ticket.handoff) {
    badges.push({ key: "handoff", className: "badge mixed", label: "Handoff assigned" });
  } else if (ticket.withdrawn_by) {
    badges.push({ key: "withdrawn", className: "badge withdrawn", label: "Handoff withdrawn" });
  }
  if (badges.length === 0) {
    badges.push({
      key: "reading",
      className: "badge " + (ticket.triage?.kind ?? ""),
      label: ticket.triage ? kindLabels[ticket.triage.kind] : "Open",
    });
  }
  return (
    <span className="queue-badges">
      {badges.map((badge) => <span key={badge.key} className={badge.className}>{badge.label}</span>)}
    </span>
  );
}

type InboxState =
  | { status: "loading" }
  | { status: "signed-out" }
  | { status: "error" }
  | { status: "ready"; tickets: Ticket[]; name: string };

function TicketList({ tickets, selectedId, onSelect }: {
  tickets: Ticket[];
  selectedId: string;
  onSelect: (id: string) => void;
}) {
  const [filter, setFilter] = useState<"all" | "pending">("all");
  const visible = filter === "pending" ? tickets.filter((ticket) => ticket.pending) : tickets;
  return (
    <aside className="queue" aria-labelledby="queue-heading">
      <div className="queue-header">
        <span className="queue-title"><Inbox size={17} /><h2 id="queue-heading">Ticket queue</h2></span>
        <span className="queue-tools">
          <select
            className="queue-filter"
            aria-label="Queue filter"
            value={filter}
            onChange={(event) => setFilter(event.target.value === "pending" ? "pending" : "all")}
          >
            <option value="all">All</option>
            <option value="pending">Needs a person</option>
          </select>
          <span className="count">{visible.length}</span>
        </span>
      </div>
      <ul className="queue-list">
        {visible.length === 0 && <li className="queue-empty">No tickets need a person.</li>}
        {visible.map((ticket) => (
          <li key={ticket.id}>
            <button
              className="queue-item"
              type="button"
              aria-pressed={ticket.id === selectedId}
              onClick={() => onSelect(ticket.id)}
            >
              <span className="queue-meta">
                <span className="mono">{ticket.id}</span>
                <ChevronRight size={15} />
              </span>
              <strong>{ticket.title}</strong>
              <span className="queue-customer">{ticket.customer}</span>
              <QueueBadges ticket={ticket} />
            </button>
          </li>
        ))}
      </ul>
    </aside>
  );
}

type LetterSubmission =
  | { status: "idle" | "invalid" | "pending" }
  | { status: "error"; message: string };

function NewLetterForm({ onCreated }: { onCreated: (ticket: Ticket) => void }) {
  const [customer, setCustomer] = useState("");
  const [body, setBody] = useState("");
  const [submission, setSubmission] = useState<LetterSubmission>({ status: "idle" });
  const disclosure = useRef<HTMLDetailsElement>(null);
  const customerField = useRef<HTMLInputElement>(null);
  const messageField = useRef<HTMLTextAreaElement>(null);
  const pending = submission.status === "pending";
  const customerInvalid = submission.status === "invalid" && !customer.trim();
  const messageInvalid = submission.status === "invalid" && !body.trim();

  async function analyze(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    if (!customer.trim() || !body.trim()) {
      setSubmission({ status: "invalid" });
      (customer.trim() ? messageField : customerField).current?.focus();
      return;
    }

    setSubmission({ status: "pending" });
    try {
      const ticket = await submitLetter({ customer: customer.trim(), body });
      setCustomer("");
      setBody("");
      setSubmission({ status: "idle" });
      if (disclosure.current) disclosure.current.open = false;
      onCreated(ticket);
    } catch (error) {
      setSubmission({
        status: "error",
        message: error instanceof LetterSubmissionError
          ? error.message
          : "Could not confirm the result. Check the ticket queue before trying again.",
      });
    }
  }

  return (
    <details className="letter-intake" ref={disclosure}>
      <summary><ScanLine size={17} /><strong>New letter</strong><ChevronRight size={16} /></summary>
      <form className="letter-form" onSubmit={analyze} noValidate aria-busy={pending}>
        <label htmlFor="letter-customer">Customer name</label>
        <input
          id="letter-customer" ref={customerField} value={customer} required disabled={pending}
          aria-invalid={customerInvalid} aria-describedby={customerInvalid ? "letter-customer-error" : undefined}
          onChange={(event) => setCustomer(event.target.value)}
        />
        {customerInvalid && <p className="error-note" id="letter-customer-error">Enter the customer's name.</p>}
        <label htmlFor="letter-message">Customer message</label>
        <textarea
          id="letter-message" ref={messageField} value={body} rows={5} required disabled={pending}
          aria-invalid={messageInvalid} aria-describedby={messageInvalid ? "letter-message-error" : undefined}
          onChange={(event) => setBody(event.target.value)}
        />
        {messageInvalid && <p className="error-note" id="letter-message-error">Paste the customer's original message.</p>}
        <button className="action" type="submit" disabled={pending}>
          <span>{pending ? "Analyzing…" : "Analyze letter"}</span>
          <ArrowRight size={16} />
        </button>
        {submission.status === "error" && <p className="error-note" role="alert">{submission.message}</p>}
      </form>
    </details>
  );
}

function HandoffForm({ ticket, onUpdated }: {
  ticket: Ticket;
  onUpdated: (ticket: Ticket) => void;
}) {
  const engineers = owners.filter((name) => name !== supportName());
  const [owner, setOwner] = useState<Owner | "">("");
  const [submission, setSubmission] = useState<"idle" | "pending" | "error">("idle");
  const result = useRef<HTMLDivElement>(null);
  const shouldFocus = useRef(false);
  const pending = submission === "pending";

  useEffect(() => {
    if (!shouldFocus.current || (!ticket.handoff && !ticket.withdrawn_by)) return;
    shouldFocus.current = false;
    result.current?.focus();
  }, [ticket.handoff, ticket.withdrawn_by, ticket.confirmed_by]);

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!owner || pending) return;

    shouldFocus.current = true;
    setSubmission("pending");
    try {
      onUpdated(await createHandoff(ticket.id, owner));
      setSubmission("idle");
    } catch {
      shouldFocus.current = false;
      setSubmission("error");
    }
  }

  async function withdraw() {
    if (pending) return;
    shouldFocus.current = true;
    setSubmission("pending");
    try {
      onUpdated(await withdrawHandoff(ticket.id));
      setOwner("");
      setSubmission("idle");
    } catch {
      shouldFocus.current = false;
      setSubmission("error");
    }
  }

  if (ticket.handoff) {
    return (
      <div className="handoff-result" role="status" tabIndex={-1} ref={result}>
        <Check size={17} />
        <div>
          <strong>Follow-up assigned to {ticket.handoff.owner}</strong>
          {ticket.confirmed_by && <p>Confirmed by {ticket.confirmed_by}</p>}
          <p>Support ticket {ticket.id} stays open.</p>
        </div>
        <button className="action" type="button" onClick={withdraw} disabled={pending}>
          {pending ? "Withdrawing…" : "Withdraw handoff"}
        </button>
        {submission === "error" && (
          <p className="error-note" role="alert">Could not withdraw the handoff. Try again.</p>
        )}
      </div>
    );
  }

  return (
    <>
      {ticket.withdrawn_by && (
        <div className="handoff-result" role="status" tabIndex={-1} ref={result}>
          <div>
            {ticket.confirmed_by && <strong>Confirmed by {ticket.confirmed_by}</strong>}
            <p>Withdrawn by {ticket.withdrawn_by}</p>
          </div>
        </div>
      )}
      <form className="handoff-form" onSubmit={confirm} noValidate aria-busy={pending}>
        <label htmlFor="handoff-owner">Solutions engineer</label>
        <select
          id="handoff-owner"
          value={owner}
          disabled={pending}
          onChange={(event) => {
            const selectedOwner = engineers.find((name) => name === event.target.value);
            setOwner(selectedOwner ?? "");
            setSubmission("idle");
          }}
        >
          <option value="">Select an assignee</option>
          {engineers.map((name) => <option key={name}>{name}</option>)}
        </select>
        <button className="action" type="submit" disabled={!owner || pending}>
          <span>{pending ? "Confirming…" : "Confirm handoff"}</span>
          <ArrowRight size={16} />
        </button>
        {submission === "error" && (
          <p className="error-note" role="alert">Could not confirm the handoff. Try again.</p>
        )}
      </form>
    </>
  );
}

function highlightMessage(characters: string[], evidence: EvidenceSpan[]) {
  const spans: EvidenceSpan[] = [];
  for (const span of [...evidence].sort((a, b) => a.start - b.start)) {
    const last = spans.at(-1);
    if (last && span.start < last.end) {
      last.end = Math.max(last.end, span.end);
    } else {
      spans.push({ ...span });
    }
  }

  const segments: ReactNode[] = [];
  let cursor = 0;
  for (const { start, end } of spans) {
    segments.push(
      characters.slice(cursor, start).join(""),
      <mark key={start}>{characters.slice(start, end).join("")}</mark>,
    );
    cursor = end;
  }
  segments.push(characters.slice(cursor).join(""));
  return segments;
}

function formatWait(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  if (minutes <= 0) return `${rest}s`;
  return rest === 0 ? `${minutes}m` : `${minutes}m ${rest}s`;
}

function sentAt(value: string | null | undefined) {
  if (!value) return null;
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : time;
}

function formatWhen(value: string) {
  const time = sentAt(value);
  if (time === null) return value;
  return new Intl.DateTimeFormat("en", {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(time);
}

type ConversationTurn =
  | { key: string; role: "customer"; index: number; at: number | null; body: string }
  | { key: string; role: "reply"; index: number; at: number | null; reply: Reply };

function conversationTurns(ticket: Ticket): ConversationTurn[] {
  const turns: ConversationTurn[] = [
    ...ticket.messages.map((message, index) => ({
      key: "message-" + index,
      role: "customer" as const,
      index,
      at: sentAt(message.spoken_at),
      body: message.body,
    })),
    ...ticket.replies.map((reply, index) => ({
      key: "reply-" + index,
      role: "reply" as const,
      index,
      at: sentAt(reply.sent_at),
      reply,
    })),
  ];
  return turns.sort((left, right) => {
    if (left.at !== null && right.at !== null && left.at !== right.at) return left.at - right.at;
    // A sample message has no spoken time. It happened before any dated reply.
    if (left.at === null && right.at !== null) return -1;
    if (left.at !== null && right.at === null) return 1;
    if (left.role !== right.role) return left.role === "customer" ? -1 : 1;
    return left.index - right.index;
  });
}

function Takeover({ ticket, onUpdated }: {
  ticket: Ticket;
  onUpdated: (ticket: Ticket) => void;
}) {
  const [submission, setSubmission] = useState<"idle" | "pending" | "error">("idle");
  const pending = submission === "pending";
  if (!ticket.taken_over && !ticket.handed_back_by) return null;

  async function handBack() {
    if (pending) return;
    setSubmission("pending");
    try {
      onUpdated(await requestHandBack(ticket.id));
      setSubmission("idle");
    } catch {
      setSubmission("error");
    }
  }

  return (
    <div className="takeover-note" role="status">
      {ticket.taken_over
        ? <strong>With support</strong>
        : <strong>Handed back by {ticket.handed_back_by}</strong>}
      {ticket.taken_over && (
        <button className="action" type="button" onClick={handBack} disabled={pending}>
          {pending ? "Handing back…" : "Hand back"}
        </button>
      )}
      {submission === "error" && (
        <p className="error-note" role="alert">Could not hand this back. Try again.</p>
      )}
    </div>
  );
}

function ReplyForm({ ticket, onUpdated }: {
  ticket: Ticket;
  onUpdated: (ticket: Ticket) => void;
}) {
  const revision = ticket.reply_revision;
  const [edit, setEdit] = useState<{ revision: number; body: string }>();
  const [conflictRevision, setConflictRevision] = useState<number>();
  const [submission, setSubmission] = useState<"idle" | "pending" | "error">("idle");
  const pending = submission === "pending";
  const waitingForRefresh = conflictRevision === revision;
  const discarded = conflictRevision !== undefined || (edit !== undefined && edit.revision !== revision);
  const body = waitingForRefresh ? "" : (edit?.revision === revision ? edit.body : ticket.reply_draft ?? "");
  const fieldId = "reply-" + ticket.id;

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || waitingForRefresh || !body.trim()) return;
    setSubmission("pending");
    try {
      onUpdated(await sendReply(ticket.id, body, revision));
      setEdit(undefined);
      setConflictRevision(undefined);
      setSubmission("idle");
    } catch (error) {
      if (error instanceof ReplyContextChanged) {
        setConflictRevision(revision);
        setSubmission("idle");
      } else {
        setSubmission("error");
      }
    }
  }

  return (
    <form className="reply-form" onSubmit={send}>
      <label htmlFor={fieldId}>Reply to the customer</label>
      {ticket.reply_draft && !waitingForRefresh && (
        <p className="reply-draft-note" id={fieldId + "-draft"}>Suggested draft · Only visible to support</p>
      )}
      <textarea
        id={fieldId}
        aria-describedby={ticket.reply_draft && !waitingForRefresh ? fieldId + "-draft" : undefined}
        value={body}
        rows={3}
        disabled={pending || waitingForRefresh}
        onChange={(event) => {
          setEdit({ revision, body: event.target.value });
          setConflictRevision(undefined);
          setSubmission("idle");
        }}
      />
      <button className="action" type="submit" disabled={pending || waitingForRefresh || !body.trim()}>
        <span>{pending ? "Sending…" : "Send reply"}</span>
        <ArrowRight size={16} />
      </button>
      {discarded && (
        <p className="reply-draft-note" role="status">
          {waitingForRefresh
            ? "The conversation changed. Waiting for the latest messages."
            : "The conversation changed. Review the latest messages before replying."}
        </p>
      )}
      {submission === "error" && !discarded && (
        <p className="error-note" role="alert">Could not send that reply. Try again.</p>
      )}
    </form>
  );
}

function TicketDetail({ ticket, onUpdated, headingRef }: {
  ticket: Ticket;
  onUpdated: (ticket: Ticket) => void;
  headingRef: Ref<HTMLHeadingElement>;
}) {
  const triage = ticket.triage;
  const isMixed = triage?.kind === "mixed";
  const isClarify = triage?.kind === "clarify";

  return (
    <article className="detail" aria-labelledby="ticket-heading">
      <section className="ticket-source" aria-labelledby="message-heading">
        <div className="ticket-meta">
          <span className="mono">{ticket.id}</span>
          <span className="separator" />
          <span>{ticket.customer}</span>
          <span className="open-label"><i />{ticket.status === "open" && "Support open"}</span>
        </div>
        <h2 id="ticket-heading" ref={headingRef} tabIndex={-1}>{ticket.title}</h2>
        <div className="conversation">
          {conversationTurns(ticket).map((turn) => {
            if (turn.role === "reply") {
              return (
                <div className="message" key={turn.key}>
                  <h3 className="eyebrow">{turn.reply.author ?? "Relay Desk"}</h3>
                  <p>{turn.reply.body}</p>
                  <ReplyCitations
                    citation={turn.reply.citation}
                    additional_citations={turn.reply.additional_citations}
                  />
                </div>
              );
            }
            const evidence = triage?.kind === "mixed"
              ? triage.evidence.filter((span) => span.message === turn.index)
              : [];
            return (
              <div className="message" key={turn.key}>
                <h3 className="eyebrow" id={turn.index === 0 ? "message-heading" : undefined}>
                  {ticket.messages.length === 1 ? "Customer message" : `Customer message ${turn.index + 1}`}
                </h3>
                <p>{triage && evidence.length > 0 ? highlightMessage(Array.from(turn.body), evidence) : turn.body}</p>
              </div>
            );
          })}
        </div>
        {ticket.pending && (
          <p className="pending-note">
            <strong>{pendingLabels[ticket.pending.reason]}</strong>
            <span>Waiting {formatWait(ticket.pending.waiting_seconds)} since the customer's last message.</span>
          </p>
        )}
        <Takeover ticket={ticket} onUpdated={onUpdated} />
        {ticket.operations.length > 0 && (
          <section className="activity" aria-labelledby="activity-heading">
            <h3 id="activity-heading">Support activity</h3>
            <ol>
              {ticket.operations.map((operation, index) => (
                <li key={operation.kind + operation.at + index}>
                  <span>
                    {activityLabels[operation.kind]} · {operation.actor}
                    {operation.engineer ? ` · ${operation.engineer}` : ""}
                  </span>
                  <time dateTime={operation.at}>{formatWhen(operation.at)}</time>
                </li>
              ))}
            </ol>
          </section>
        )}
        <ReplyForm key={ticket.id} ticket={ticket} onUpdated={onUpdated} />
      </section>

      {triage && <section className="triage" aria-labelledby="triage-heading">
        <div className="triage-heading">
          <h3 id="triage-heading"><ScanLine size={17} /> Triage review</h3>
          <span className="mono">{ticket.origin === "live" ? "Live analysis" : "Sample assessment"}</span>
        </div>
        <p className="triage-summary">{triage.summary}</p>

        <div className="tracks">
          {(triage.support_steps.length > 0 || triage.kind === "support") && (
            <section className="track track-support" aria-labelledby="support-heading">
              <p className="track-tag"><Wrench size={15} /> Support track</p>
              <h4 id="support-heading">Technical support</h4>
              <ul className="track-list">
                {triage.support_steps.map((step) => <li key={step}>{step}</li>)}
              </ul>
              {triage.kind === "support" && (
                <p className="track-note"><Headset size={15} /> Continue in technical support.</p>
              )}
            </section>
          )}

          {isMixed && (
            <section className="track track-opportunity" aria-labelledby="opportunity-heading">
              <p className="track-tag"><Route size={15} /> Opportunity track</p>
              <h4 id="opportunity-heading">Commercial follow-up</h4>
              {triage.evidence.map(({ message, start, end }) => (
                <blockquote key={`${message}:${start}:${end}`}>
                  {Array.from(ticket.messages[message]?.body ?? "").slice(start, end).join("")}
                </blockquote>
              ))}
              {triage.questions.length > 0 && (
                <><p className="track-label">Questions for the handoff</p>
                <ul className="track-list">
                  {triage.questions.map((question) => <li key={question}>{question}</li>)}
                </ul></>
              )}
              <HandoffForm key={ticket.id} ticket={ticket} onUpdated={onUpdated} />
            </section>
          )}

          {isClarify && (
            <section className="track track-clarify" aria-labelledby="clarify-heading">
              <p className="track-tag"><CircleHelp size={15} /> Clarification track</p>
              <h4 id="clarify-heading">Questions to ask</h4>
              <ul className="track-list">
                {triage.questions.map((question) => <li key={question}>{question}</li>)}
              </ul>
              <p className="track-note">Ask for context before routing this request.</p>
            </section>
          )}
        </div>
      </section>}
    </article>
  );
}

function SignInForm({ onSignedIn }: { onSignedIn: () => void }) {
  const [token, setToken] = useState("");
  const [submission, setSubmission] = useState<"idle" | "pending" | "error">("idle");
  const pending = submission === "pending";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || !token.trim()) return;
    setSubmission("pending");
    try {
      await signIn(token.trim());
      onSignedIn();
    } catch {
      setSubmission("error");
    }
  }

  return (
    <form className="sign-in" onSubmit={submit}>
      <label htmlFor="support-token">Access token</label>
      <input
        id="support-token"
        type="password"
        autoComplete="current-password"
        value={token}
        disabled={pending}
        onChange={(event) => setToken(event.target.value)}
      />
      <button className="action" type="submit" disabled={pending || !token.trim()}>
        <span>{pending ? "Signing in…" : "Sign in"}</span>
        <ArrowRight size={16} />
      </button>
      {submission === "error" && (
        <p className="error-note" role="alert">That access token was not recognized.</p>
      )}
    </form>
  );
}

function withUpdatedTicket(inbox: InboxState, updated: Ticket): InboxState {
  if (inbox.status !== "ready") return inbox;
  return {
    ...inbox,
    tickets: inbox.tickets.map((ticket) =>
      ticket.id === updated.id && ticket.reply_revision <= updated.reply_revision ? updated : ticket,
    ),
  };
}

function mergeListedTickets(current: Ticket[], listed: Ticket[], openId: string | undefined) {
  const local = new Map(current.map((ticket) => [ticket.id, ticket]));
  return listed.map((remote) => {
    const existing = local.get(remote.id);
    if (!existing) return remote;
    if (existing.reply_revision > remote.reply_revision) return existing;
    // The open ticket is refreshed on its own. A list response at the same
    // revision can be older than a draft or pending state already on screen.
    if (existing.id === openId && existing.reply_revision === remote.reply_revision) return existing;
    return remote;
  });
}

export default function InboxPage() {
  const [inbox, setInbox] = useState<InboxState>({ status: "loading" });
  const [selectedId, setSelectedId] = useState<string>();
  const [loadAttempt, setLoadAttempt] = useState(0);
  const ticketHeading = useRef<HTMLHeadingElement>(null);
  const addedTicket = useRef<string>(undefined);
  const ticketWrites = useRef(0);
  const openTicketRef = useRef<string | undefined>(undefined);

  useEffect(() => {
    if (!supportToken()) {
      setInbox({ status: "signed-out" });
      return;
    }
    const controller = new AbortController();
    void readWithTimeout(controller.signal, listTickets).then(
      (tickets) => {
        if (!controller.signal.aborted) setInbox({ status: "ready", tickets, name: supportName() });
      },
      (error) => {
        if (controller.signal.aborted) return;
        setInbox(error instanceof SupportSignInRequired ? { status: "signed-out" } : { status: "error" });
      },
    );
    return () => controller.abort();
  }, [loadAttempt]);

  function updateTicket(updated: Ticket) {
    ticketWrites.current++;
    setInbox((current) => withUpdatedTicket(current, updated));
  }

  function addTicket(ticket: Ticket) {
    ticketWrites.current++;
    setInbox((current) => current.status === "ready"
      ? { ...current, tickets: [...current.tickets, ticket] }
      : current,
    );
    addedTicket.current = ticket.id;
    setSelectedId(ticket.id);
  }

  useEffect(() => {
    if (addedTicket.current && addedTicket.current === selectedId) {
      addedTicket.current = undefined;
      ticketHeading.current?.focus();
    }
  }, [selectedId]);

  const ready = inbox.status === "ready";

  useEffect(() => {
    if (!ready) return;
    const controller = new AbortController();
    let timer = 0;

    async function refreshList() {
      const writes = ticketWrites.current;
      try {
        if (document.visibilityState === "hidden") return;
        const listed = await readWithTimeout(controller.signal, listTickets);
        if (controller.signal.aborted || writes !== ticketWrites.current) return;
        setInbox((current) => current.status === "ready"
          ? { ...current, tickets: mergeListedTickets(current.tickets, listed, openTicketRef.current) }
          : current);
      } catch (error) {
        if (!controller.signal.aborted && error instanceof SupportSignInRequired) {
          setInbox({ status: "signed-out" });
        }
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refreshList, 1500);
      }
    }

    timer = window.setTimeout(refreshList, 1500);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [ready]);

  const tickets = inbox.status === "ready" ? inbox.tickets : [];
  const selected = tickets.find((ticket) => ticket.id === selectedId) ?? tickets[0];
  openTicketRef.current = selected?.id;

  const openTicketId = selected?.id;

  useEffect(() => {
    if (!openTicketId) return;
    const ticketId = openTicketId;
    const controller = new AbortController();
    let timer = 0;

    async function refresh() {
      const writes = ticketWrites.current;
      try {
        if (document.visibilityState === "hidden") return;
        const updated = await readWithTimeout(controller.signal, (signal) => fetchTicket(ticketId, signal));
        if (controller.signal.aborted || writes !== ticketWrites.current || !updated) return;
        setInbox((current) => withUpdatedTicket(current, updated));
      } catch (error) {
        if (!controller.signal.aborted && error instanceof SupportSignInRequired) {
          setInbox({ status: "signed-out" });
        }
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 1500);
      }
    }

    void refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [openTicketId]);

  return (
    <DeskFrame section="RTC workspace">
      <main className="frame workspace">
        <div className="page-intro">
          <div>
            <p className="eyebrow"><Activity size={14} /> Support operations</p>
            <h1>Ticket inbox</h1>
            <p>Review RTC requests, continue troubleshooting, and route opportunities.</p>
            {inbox.status === "ready" && <p className="signed-in">Signed in as {inbox.name}.</p>}
          </div>
        </div>

        {inbox.status === "loading" && <div className="notice" role="status">Loading tickets…</div>}
        {inbox.status === "error" && (
          <div className="notice" role="alert">
            <strong>Ticket queue unavailable</strong>
            <p>Check that the API is running, then try again.</p>
            <button className="action" type="button" onClick={() => {
              setInbox({ status: "loading" });
              setLoadAttempt((attempt) => attempt + 1);
            }}>Retry loading tickets</button>
          </div>
        )}
        {inbox.status === "signed-out" && (
          <SignInForm onSignedIn={() => {
            setInbox({ status: "loading" });
            setLoadAttempt((attempt) => attempt + 1);
          }} />
        )}
        {inbox.status === "ready" && <NewLetterForm onCreated={addTicket} />}
        {inbox.status === "ready" && !selected && <p className="notice">No tickets in the queue.</p>}
        {selected && (
          <div className="workspace-grid">
            <TicketList tickets={tickets} selectedId={selected.id} onSelect={setSelectedId} />
            <TicketDetail ticket={selected} onUpdated={updateTicket} headingRef={ticketHeading} />
          </div>
        )}
      </main>
    </DeskFrame>
  );
}
