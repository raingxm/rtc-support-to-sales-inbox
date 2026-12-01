import { randomUUID } from "node:crypto";
import { expect, test, type APIRequestContext, type Page, type Request, type Route } from "@playwright/test";

const supportHeaders = { Authorization: "Bearer playwright-support-token" };

async function signIn(page: Page) {
  await page.goto("/");
  await page.getByLabel("Access token").fill("playwright-support-token");
  const tickets = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/tickets" && response.ok(),
  );
  await page.getByRole("button", { name: "Sign in" }).click();
  await tickets;
  return tickets;
}

test("routes three RTC tickets and keeps support open after a confirmed handoff", async ({ page, request }, testInfo) => {
  const ticketsResponse = signIn(page);
  expect(await (await ticketsResponse).json()).toHaveLength(3);

  await page.getByRole("button", { name: /RTC-1040|Cedarline Media/ }).click();
  await expect(page.getByText("Do you have a planned launch date?", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /confirm handoff/i })).toHaveCount(0);

  await page.getByRole("button", { name: /RTC-1041|Northwind Studio/ }).click();
  await expect(page.getByText(/Check the token expiry/)).toBeVisible();
  await expect(page.getByRole("button", { name: /confirm handoff/i })).toHaveCount(0);

  await page.getByRole("button", { name: /RTC-1042|Harborline Labs/ }).click();
  await expect(page.getByText(/Ask for the failure time/)).toBeVisible();
  await expect(page.getByText(/evaluating a move from Twilio Video/i).first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("mixed-ticket.png"), fullPage: true });

  const confirm = page.getByRole("button", { name: /confirm handoff/i });
  await expect(confirm).toBeDisabled();
  await page.getByRole("combobox", { name: /assign|engineer/i }).selectOption({ label: "Maya Chen" });
  const saved = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/tickets/RTC-1042/handoff" &&
    response.request().method() === "POST",
  );
  await confirm.click();
  const response = await saved;
  expect(response.ok()).toBeTruthy();
  const confirmed = await response.json();
  expect(confirmed).toMatchObject({
    status: "open",
    handoff: { owner: "Maya Chen" },
    confirmed_by: "Riley Cho",
    withdrawn_by: null,
    taken_over: false,
  });
  await expect(page.getByText("Follow-up assigned to Maya Chen", { exact: true })).toBeVisible();
  await expect(page.getByText("Confirmed by Riley Cho", { exact: true })).toBeVisible();

  const repeated = await request.post("/api/tickets/RTC-1042/handoff", {
    headers: supportHeaders,
    data: { owner: "Jordan Lee" },
  });
  expect(await repeated.json()).toMatchObject({ status: "open", handoff: { owner: "Maya Chen" } });
  await page.reload();
  await expect(page.getByText("Follow-up assigned to Maya Chen", { exact: true })).toBeVisible();
  await expect(page.getByText(/Ask for the failure time/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("confirmed-handoff.png"), fullPage: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByText("Follow-up assigned to Maya Chen", { exact: true })).toBeVisible();
  const hasOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasOverflow).toBe(false);

  const customer = await page.context().newPage();
  await customer.setViewportSize({ width: 390, height: 844 });
  await customer.goto("/customer/" + confirmed.id + "/" + confirmed.credential);
  await expect(customer.getByText("Maya Chen")).toHaveCount(0);
  await expect(customer.getByText("Riley Cho")).toHaveCount(0);
  await expect(customer.getByText(/confirmed|withdrawn|solutions engineer/i)).toHaveCount(0);

  const withdrawnResponse = page.waitForResponse((reply) =>
    new URL(reply.url()).pathname === "/api/tickets/RTC-1042/withdrawal" &&
    reply.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Withdraw handoff" }).click();
  const withdrawn = await (await withdrawnResponse).json();
  expect(withdrawn).toMatchObject({
    handoff: null,
    confirmed_by: "Riley Cho",
    withdrawn_by: "Riley Cho",
    replies: confirmed.replies,
  });
  await expect(page.getByText("Confirmed by Riley Cho", { exact: true })).toBeVisible();
  await expect(page.getByText("Withdrawn by Riley Cho", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /RTC-1042|Harborline Labs/ })).toContainText("Handoff withdrawn");

  await page.getByRole("combobox", { name: /assign|engineer/i }).selectOption({ label: "Jordan Lee" });
  await page.getByRole("button", { name: /confirm handoff/i }).click();
  await expect(page.getByText("Follow-up assigned to Jordan Lee", { exact: true })).toBeVisible();
  await expect(page.getByText("Confirmed by Riley Cho", { exact: true })).toBeVisible();
  await expect(page.getByText("Withdrawn by Riley Cho")).toHaveCount(0);

  await page.getByLabel("Reply to the customer").fill("I'll check the recording time.");
  await page.getByRole("button", { name: "Send reply" }).click();
  await expect(page.getByRole("heading", { name: "Riley Cho" })).toBeVisible();
  await expect(page.getByText("With support", { exact: true })).toBeVisible();
  await expect(page.getByText(/taken over by/i)).toHaveCount(0);
  await page.getByRole("button", { name: "Hand back" }).click();
  await expect(page.getByText("Handed back by Riley Cho", { exact: true })).toBeVisible();
  await expect(page.getByText("With support", { exact: true })).toHaveCount(0);
  await expect(page.getByText("I'll check the recording time.")).toBeVisible();
  const stillFits = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(stillFits).toBe(false);
});

test("checks a new letter against the source before adding it to the queue", async ({ page, request }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const queue = page.getByRole("complementary", { name: "Ticket queue" });
  const customer = page.getByRole("textbox", { name: "Customer name" });
  const message = page.getByRole("textbox", { name: "Customer message" });
  const analyze = page.getByRole("button", { name: "Analyze letter" });
  const body = "📹 Our recordings sometimes fail.\nWe want to launch a pilot next month.";
  const before = await (await request.get("/api/tickets", { headers: supportHeaders })).json();

  await page.goto("/");
  await page.getByLabel("Access token").fill("playwright-support-token");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByText("New letter", { exact: true }).click();
  await customer.fill("Cypress Video");

  const rejectedBody = "📹 Our recordings sometimes fail.\nWe want to launch a pilot next quarter.";
  await message.fill(rejectedBody);
  const rejected = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/tickets" && response.request().method() === "POST",
  );
  await analyze.click();
  expect((await rejected).status()).toBe(422);
  await expect(page.getByRole("main").getByRole("alert")).toContainText("could not find this quote");
  await expect(message).toHaveValue(rejectedBody);
  expect(await (await request.get("/api/tickets", { headers: supportHeaders })).json()).toEqual(before);
  await expect(queue.getByRole("button")).toHaveCount(before.length);

  await message.fill(body);
  const accepted = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/tickets" && response.request().method() === "POST",
  );
  await analyze.click();
  const saved = await accepted;
  expect(saved.status()).toBe(201);
  const { id } = await saved.json();
  await expect(queue.getByRole("button", { name: new RegExp(id + ".*Cypress Video") }))
    .toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("heading", { name: "Recording failures and pilot" })).toBeVisible();
  await expect(page.getByText("Live analysis", { exact: true })).toBeVisible();
  await expect(page.getByText("Check the recording failures and follow up on the pilot.")).toBeVisible();
  await expect(page.locator("blockquote")).toHaveText("launch a pilot next month");
  await expect(page.locator(".message mark")).toHaveText("launch a pilot next month");
  await expect(page.locator(".message p")).toHaveJSProperty("textContent", body);
  await expect(queue.getByRole("button")).toHaveCount(before.length + 1);
  const hasOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasOverflow).toBe(false);
  await page.screenshot({ path: testInfo.outputPath("live-letter.png"), fullPage: true });
});

test("customer and support show the same conversation", async ({ page, request }) => {
  const first = "We want to launch a pilot next month.";
  const second = "My join call returns an invalid token error.";
  const fallback = "I can't answer this.";

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/customer");
  await expect(page.getByLabel(/password/i)).toHaveCount(0);
  await page.getByRole("textbox", { name: "Your name" }).fill("Lumen Field");
  await page.getByRole("textbox", { name: "Your message" }).fill(first);
  await page.getByRole("button", { name: "Open ticket" }).click();

  await expect(page).toHaveURL(/\/customer\/RTC-/);
  await expect(page.getByLabel(/password/i)).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "Your name" })).toHaveCount(0);
  await expect(page.locator(".message p")).toHaveText([first, fallback]);
  await expect(page.locator("main")).toContainText("Lumen Field");

  await page.getByRole("textbox", { name: "Add a message" }).fill(second);
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.locator(".message p")).toHaveText([first, fallback, second, fallback]);

  const support = await page.context().newPage();
  await support.setViewportSize({ width: 390, height: 844 });
  await signIn(support);
  await support.getByRole("button", { name: /Lumen Field/ }).click();
  await expect(support.locator(".detail")).toContainText("Lumen Field");
  await expect(support.locator(".message p")).toHaveText([first, second, fallback, fallback]);
  await expect(support.locator(".detail").getByText("No documentation page")).toBeVisible();
  const hasOverflow = await support.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasOverflow).toBe(false);

  const ticketId = new URL(page.url()).pathname.split("/")[2];
  const reply = "Cloud recording is available for LiveKit rooms.";
  const sent = await request.post("/api/tickets/" + ticketId + "/replies", {
    headers: supportHeaders,
    data: { body: reply },
  });
  expect(sent.ok()).toBeTruthy();
  await expect(page.locator(".message.desk").last()).toContainText("Riley Cho");
  await expect(page.locator(".message.desk p").last()).toHaveText(reply);

  const later = "The room name is studio-west.";
  await page.getByRole("textbox", { name: "Add a message" }).fill(later);
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.locator(".message p")).toHaveText([first, fallback, second, fallback, reply, later]);
});

test("customer reads across the subscription gap and receives a reply from a second API", async ({ page, request }) => {
  test.skip(!process.env.RTC_PLAYWRIGHT_DATABASE_URL, "Requires a shared PostgreSQL database");
  const created = await request.post("/api/customer-tickets", {
    data: { customer: "Cypress Video", body: "Can you check our room setup?" },
  });
  expect(created.status()).toBe(201);
  const { id, credential } = await created.json();
  const ticketPath = "/api/customer-tickets/" + id + "/" + credential;
  const sendFromSecondApi = (body: string) => request.post("http://127.0.0.1:8101/tickets/" + id + "/replies", {
    headers: supportHeaders,
    data: { body },
  });

  const now = new Date();
  await page.clock.install({ time: now });
  await page.clock.pauseAt(new Date(now.getTime() + 1000));
  const allowSubscription = Promise.withResolvers<void>();
  await page.route("**" + ticketPath + "/events", async (route) => {
    await allowSubscription.promise;
    await route.continue();
  });
  const connecting = page.waitForRequest("**" + ticketPath + "/events", { timeout: 5000 });
  await page.goto("/customer/" + id + "/" + credential);
  await expect(page.getByLabel("Conversation").getByText("Can you check our room setup?")).toBeVisible();
  await connecting;

  // Confirm API A has relayed the gap write before the browser subscribes, so only ready can recover it.
  const gapReply = "The reply sent before the subscription was ready.";
  const witness = await fetch(new URL(ticketPath + "/events", page.url()), { signal: AbortSignal.timeout(10000) });
  expect(witness.ok && witness.body).toBeTruthy();
  const events = witness.body!.pipeThrough(new TextDecoderStream()).getReader();
  let received = "";
  async function waitForEvent(name: string) {
    while (!received.includes("event: " + name + "\n")) {
      const { value, done } = await events.read();
      if (done) throw new Error("Customer stream closed before " + name);
      received += value;
    }
  }
  try {
    await waitForEvent("ready");
    expect((await sendFromSecondApi(gapReply)).ok()).toBeTruthy();
    await waitForEvent("updated");
    await expect(page.getByText(gapReply)).toHaveCount(0);
  } finally {
    await events.cancel();
    allowSubscription.resolve();
  }
  await expect(page.getByText(gapReply)).toBeVisible();

  const reply = "The reply sent after the subscription was ready.";
  const reread = page.waitForResponse((response) =>
    new URL(response.url()).pathname === ticketPath && response.request().method() === "GET" && response.ok(),
  );
  expect((await sendFromSecondApi(reply)).ok()).toBeTruthy();
  await reread;
  await expect(page.locator(".message.desk").last()).toContainText("Riley Cho");
  await expect(page.locator(".message.desk p").last()).toHaveText(reply);
});

async function observeTicketEvents(page: Page) {
  const session = await page.context().newCDPSession(page);
  const events: { eventName: string; data: string }[] = [];
  session.on("Network.eventSourceMessageReceived", ({ eventName, data }) => events.push({ eventName, data }));
  await session.send("Network.enable");
  return events;
}

async function openTicketWithInitialReply(request: APIRequestContext, customer: string, body: string) {
  const created = await request.post("/api/customer-tickets", { data: { customer, body } });
  expect(created.status()).toBe(201);
  const { id, credential } = await created.json();
  const ticketPath = "/api/customer-tickets/" + id + "/" + credential;
  await expect.poll(async () => {
    const ticket = await request.get(ticketPath);
    return (await ticket.json()).replies.at(-1)?.body;
  }).toBe("I can't answer this.");
  return { id, ticketPath, address: "/customer/" + id + "/" + credential };
}

test("an idle customer ticket does not periodically read the conversation", async ({ page, request }) => {
  const { ticketPath, address } = await openTicketWithInitialReply(request, "Idle Ticket", "Can you check our setup?");
  const now = new Date();
  await page.clock.install({ time: now });
  await page.clock.pauseAt(new Date(now.getTime() + 1000));

  const isTicketRead = (request: Request) =>
    new URL(request.url()).pathname === ticketPath && request.method() === "GET";
  let reads = 0;
  let completedReads = 0;
  page.on("request", (request) => {
    if (isTicketRead(request)) reads += 1;
  });
  page.on("requestfinished", (request) => {
    if (isTicketRead(request)) completedReads += 1;
  });

  await page.goto(address);
  await expect(page.locator(".message.desk p")).toHaveText("I can't answer this.");
  await expect.poll(() => completedReads).toBe(2); // Initial read and subscription-ready read.

  // Cross several former polling intervals without reaching the SSE silence timeout.
  await page.clock.runFor(30_000);
  expect(reads).toBe(2);
});

test("customer reconnects and reads replies sent during a browser disconnect in order", async ({ page, request }) => {
  const question = "Can you check our reconnect setup?";
  const { id, ticketPath, address } = await openTicketWithInitialReply(request, "Reconnect", question);
  const events = await observeTicketEvents(page);
  await page.clock.install();
  let connections = 0;
  let available = false;
  await page.route("**" + ticketPath + "/events", (route) => {
    connections += 1;
    return connections === 1 || available ? route.continue() : route.fulfill({ status: 503 });
  });

  let completedReads = 0;
  page.on("requestfinished", (request) => {
    if (new URL(request.url()).pathname === ticketPath && request.method() === "GET") completedReads += 1;
  });
  await page.goto(address);
  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this."]);
  await expect.poll(() => events.some(({ eventName }) => eventName === "ready")).toBe(true);
  await expect.poll(() => completedReads).toBe(2);
  // Move the browser clock beyond the silence timeout before the server sends another frame.
  await page.clock.fastForward(46_000);
  await expect(page.getByText("Live updates are disconnected.", { exact: true })).toBeVisible();
  await expect.poll(() => connections > 1).toBe(true);
  await page.getByRole("textbox", { name: "Add a message" }).fill("Unsent customer details");

  const gapReplies = ["First reply during the disconnect.", "Second reply during the disconnect."];
  for (const body of gapReplies) {
    const sent = await request.post("/api/tickets/" + id + "/replies", { headers: supportHeaders, data: { body } });
    expect(sent.ok()).toBe(true);
  }
  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this."]);
  expect(completedReads).toBe(2);
  available = true;

  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this.", ...gapReplies], { timeout: 12000 });
  await expect(page.getByRole("textbox", { name: "Add a message" })).toHaveValue("Unsent customer details");
  await expect(page.getByRole("button", { name: "Refresh conversation" })).toBeHidden();
});

test("customer can refresh the conversation while live updates and ticket reads temporarily fail", async ({ page, request }) => {
  const question = "Can you check our ticket later?";
  const { id, ticketPath, address } = await openTicketWithInitialReply(request, "Manual Refresh", question);
  await page.route("**" + ticketPath + "/events", (route) => route.fulfill({ status: 503 }));

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(address);
  const refresh = page.getByRole("button", { name: "Refresh conversation" });
  await expect(page.getByText("Live updates are disconnected.", { exact: true })).toBeVisible();
  const failRead = (route: Route) => route.fulfill({ status: 503 });
  await page.route("**" + ticketPath, failRead);

  const reply = "This reply was saved while live updates were unavailable.";
  const sent = await request.post("/api/tickets/" + id + "/replies", { headers: supportHeaders, data: { body: reply } });
  expect(sent.ok()).toBe(true);
  await refresh.click();
  await expect(page.getByRole("status").filter({ hasText: "Could not refresh the conversation" })).toBeVisible();
  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this."]);

  await page.unroute("**" + ticketPath, failRead);
  const read = page.waitForResponse((response) =>
    new URL(response.url()).pathname === ticketPath && response.request().method() === "GET" && response.ok(),
  );
  await refresh.click();
  await read;
  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this.", reply]);
  await expect(refresh).toBeVisible();
});

test("customer keeps a newer conversation and reads again after notifications during a refresh", async ({ page, request }) => {
  const question = "Can you check our response ordering?";
  const { id, ticketPath, address } = await openTicketWithInitialReply(request, "Response Ordering", question);
  const isTicketRead = (url: string, method: string) => new URL(url).pathname === ticketPath && method === "GET";
  const events = await observeTicketEvents(page);
  let completedReads = 0;
  page.on("requestfinished", (request) => {
    if (isTicketRead(request.url(), request.method())) completedReads += 1;
  });
  await page.goto(address);
  await expect(page.locator(".message p")).toHaveText([question, "I can't answer this."]);
  await expect.poll(() => completedReads).toBe(2); // Initial read and the read triggered by ready.
  events.length = 0;

  const firstRead = Promise.withResolvers<void>();
  const releaseFirst = Promise.withResolvers<void>();
  const queuedRead = Promise.withResolvers<void>();
  const releaseQueued = Promise.withResolvers<void>();
  let reads = 0;
  await page.route("**" + ticketPath, async (route) => {
    reads += 1;
    const isFirst = reads === 1;
    const response = await route.fetch();
    (isFirst ? firstRead : queuedRead).resolve();
    await (isFirst ? releaseFirst : releaseQueued).promise;
    await route.fulfill({ response });
  });

  const sendReply = (body: string) => request.post("/api/tickets/" + id + "/replies", {
    headers: supportHeaders, data: { body },
  });
  const firstReply = "The response saved before the held read.";
  const followUp = "These details were saved while that read was held.";
  const finalReply = "The response saved after the held read.";
  try {
    expect((await sendReply(firstReply)).ok()).toBe(true);
    await firstRead.promise;

    await page.getByRole("textbox", { name: "Add a message" }).fill(followUp);
    await page.getByRole("button", { name: "Send message" }).click();
    const throughFollowUp = [question, "I can't answer this.", firstReply, followUp];
    await expect(page.locator(".message p")).toHaveText(throughFollowUp);
    await expect.poll(() => events.filter(({ eventName }) => eventName === "updated").length).toBe(2);
    expect((await sendReply(finalReply)).ok()).toBe(true);
    await expect.poll(() => events.filter(({ eventName }) => eventName === "updated").length).toBe(3);
    expect(reads).toBe(1);

    releaseFirst.resolve();
    await queuedRead.promise;
    await expect(page.locator(".message p")).toHaveText(throughFollowUp);
    releaseQueued.resolve();
    await expect(page.locator(".message p")).toHaveText([...throughFollowUp, finalReply]);
    expect(reads).toBe(2);
  } finally {
    releaseFirst.resolve();
    releaseQueued.resolve();
  }
});

test("another customer tab reads an appended message through SSE without duplicates", async ({ page, request }) => {
  const created = await request.post("/api/customer-tickets", {
    data: { customer: "Two Tabs", body: "Can you check our room setup?" },
  });
  expect(created.status()).toBe(201);
  const { id, credential } = await created.json();
  const address = "/customer/" + id + "/" + credential;
  const other = await page.context().newPage();
  const events = await observeTicketEvents(other);
  const now = new Date();
  await other.clock.install({ time: now });
  await other.clock.pauseAt(new Date(now.getTime() + 1000));
  await other.goto(address);
  await page.goto(address);
  await expect(other.locator(".message.desk p")).toHaveText("I can't answer this.");
  await expect.poll(() => events.some(({ eventName }) => eventName === "ready")).toBe(true);
  events.length = 0;

  const followUp = "The room name is studio-west.";
  const sentIn = (tab: Page) => tab.getByLabel("Conversation").getByText(followUp, { exact: true });
  const reread = other.waitForResponse(async (response) =>
    new URL(response.url()).pathname === "/api/customer-tickets/" + id + "/" + credential
    && response.request().method() === "GET" && response.ok()
    && (await response.json()).messages.some(({ body }: { body: string }) => body === followUp),
  );
  const releasePost = Promise.withResolvers<void>();
  await page.route("**/api/customer-tickets/" + id + "/" + credential + "/messages", async (route) => {
    const response = await route.fetch();
    await releasePost.promise;
    await route.fulfill({ response });
  });
  try {
    await page.getByLabel("Add a message").fill(followUp);
    await page.getByRole("button", { name: "Send message" }).click();
    await reread;
    await expect(sentIn(page)).toHaveCount(1);
  } finally {
    releasePost.resolve();
  }
  await expect(page.getByRole("button", { name: "Send message" })).toBeEnabled();
  await expect.poll(() => events.some(({ eventName }) => eventName === "updated")).toBe(true);
  expect(events.every(({ data }) => data === "{}")).toBe(true);
  await expect(sentIn(other)).toHaveCount(1);
  await expect(sentIn(page)).toHaveCount(1);
  await expect(page.locator(".message.desk")).toHaveCount(2);
});

for (const turn of ["normal", "late", "draft"] as const) {
  test(`customer ticket receives the right updates for a ${turn} document answer`, async ({ page, request }) => {
    const created = await request.post("/api/customer-tickets", {
      data: { customer: "Documents " + turn, body: "We want to launch a pilot next month." },
    });
    expect(created.status()).toBe(201);
    const { id, credential } = await created.json();
    const supportPath = "/api/tickets/" + id;
    const ticketPath = "/api/customer-tickets/" + id + "/" + credential;
    const readSupport = async () => (await request.get(supportPath, { headers: supportHeaders })).json();
    await expect.poll(async () => (await readSupport()).triage?.kind).toBe("mixed");
    expect((await request.post(supportPath + "/handoff", {
      headers: supportHeaders,
      data: { owner: "Maya Chen" },
    })).ok()).toBe(true);

    const events = await observeTicketEvents(page);
    const now = new Date();
    await page.clock.install({ time: new Date(now.getTime() + 120000) });
    await page.clock.pauseAt(new Date(now.getTime() + 121000));
    await page.goto("/customer/" + id + "/" + credential);
    await expect(page.locator(".message.desk p")).toHaveText("I can't answer this.");
    await expect.poll(() => events.some(({ eventName }) => eventName === "ready")).toBe(true);
    const releaseKey = randomUUID();
    const question = "Which parameters does TRTC Web SDK v5 need to join a room? [release-documents:" + releaseKey + "]";
    const messageRead = page.waitForResponse(async (response) =>
      new URL(response.url()).pathname === ticketPath && response.request().method() === "GET" && response.ok()
      && (await response.json()).messages.at(-1)?.body === question,
    );
    await page.getByLabel("Add a message").fill(question);
    await page.getByRole("button", { name: "Send message" }).click();
    await messageRead;
    const waiting = page.getByRole("status").filter({ hasText: "Checking official TRTC documentation" });
    await expect(waiting).toBeVisible();
    const citation = page.getByRole("link", { name: /Official TRTC documentation/ });
    await expect(citation).toHaveCount(0);

    if (turn !== "normal") {
      // The waiting hint has its own deadline even when reads fail and the browser clock is ahead.
      const refuseRead = (route: Route) => route.abort();
      await page.route("**" + ticketPath, refuseRead);
      await page.clock.runFor(3000);
      await expect(waiting).toBeVisible();
      await page.clock.runFor(3100);
      await expect(waiting).toHaveCount(0);
      await expect(citation).toHaveCount(0);
      await expect.poll(async () => (await readSupport()).pending?.reason, { timeout: 10000 }).toBe("stopped-waiting");
      await page.unroute("**" + ticketPath, refuseRead);
    }

    if (turn === "draft") {
      const manual = "I will check your room parameters.";
      expect((await request.post(supportPath + "/replies", {
        headers: supportHeaders,
        data: { body: manual },
      })).ok()).toBe(true);
      await expect(page.getByText(manual, { exact: true })).toBeVisible();
    }

    events.length = 0;
    const failedRead = turn === "normal"
      ? page.waitForEvent("requestfailed", (request) => new URL(request.url()).pathname === ticketPath)
      : undefined;
    if (failedRead) await page.route("**" + ticketPath, (route) => route.abort(), { times: 1 });
    expect((await request.post("http://127.0.0.1:8100/__test__/documents/" + releaseKey)).status()).toBe(204);
    if (failedRead) {
      await failedRead;
      await page.clock.resume();
    }
    if (turn === "draft") {
      await expect.poll(async () => (await readSupport()).reply_draft).toContain("trtc.enterRoom");
      await expect(citation).toHaveCount(0);
      expect(events).toEqual([]);
    } else {
      await expect(citation).toHaveAttribute("href", "https://trtc.io/document/48424");
      await expect(page.locator("blockquote")).toContainText("trtc.enterRoom");
      await expect(waiting).toHaveCount(0);
      expect(events).toContainEqual({ eventName: "updated", data: "{}" });
    }

    const customer = await (await request.get(ticketPath)).json();
    expect(customer.title).toBe("We want to launch a pilot next month.");
    for (const field of ["triage", "handoff", "reply_draft", "pending", "pending_reason", "taken_over", "reply_revision"]) {
      expect(customer).not.toHaveProperty(field);
    }
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("We want to launch a pilot next month.");
    await expect(page.getByText(/Maya Chen|Check the recording failures|stopped waiting|reply draft/i)).toHaveCount(0);
    expect(events.every(({ data }) => data === "{}")).toBe(true);
  });
}

test("retries a TRTC question and resumes with official citations at the same address", async ({ page }) => {
  const release = Promise.withResolvers<void>();
  await page.route("**/api/customer-tickets", async (route) => {
    await release.promise;
    await route.fulfill({ status: 503 });
  }, { times: 1 });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/customer");
  await expect(page.getByText(/Which parameters do I pass/)).toBeVisible();
  await page.getByLabel("Your name").fill("TRTC Pilot");
  const question = page.getByLabel("Your message");
  await question.fill("Web SDK v5 怎么进房？");
  await page.getByRole("button", { name: "Open ticket" }).click();
  try {
    await expect(page.getByRole("button", { name: "Sending…" })).toBeDisabled();
  } finally {
    release.resolve();
  }
  await expect(page.getByRole("main").getByRole("alert")).toContainText("Try again");
  await expect(question).toHaveValue("Web SDK v5 怎么进房？");
  await page.getByRole("button", { name: "Open ticket" }).click();

  const citation = page.getByRole("link", { name: /Official TRTC documentation/ });
  await expect(citation).toHaveAttribute("href", "https://trtc.io/zh/document/48424");
  await expect(citation).toHaveAttribute("rel", "noreferrer");
  await expect(page.locator("blockquote")).toContainText("trtc.enterRoom");
  const address = page.url();
  await page.goto(address);
  await page.getByLabel("Add a message").fill("What if the room ID is a string?");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(citation.last()).toHaveAttribute("href", "https://trtc.io/document/48424");
  await expect(page.locator(".message p").last()).toContainText("strRoomId");
  await expect(page).toHaveURL(address);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test("shares every retrieved citation between the customer and support entrances", async ({ page, browser }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/customer");
  await page.getByLabel("Your name").fill("Web authentication check");
  await page.getByLabel("Your message").fill("Where do I get a temporary UserSig and a production one in the Web SDK?");
  await page.getByRole("button", { name: "Open ticket" }).click();
  const citations = page.locator(".reply-citation");
  await expect(citations).toHaveCount(2);
  await expect(citations.first()).toContainText("TRTC console");
  await expect(citations.last()).toContainText("application server");
  await expect(citations.last().getByRole("link")).toHaveAttribute("href", "https://trtc.io/document/35166");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  const support = await browser.newPage({ baseURL: new URL(page.url()).origin });
  try {
    await signIn(support);
    await support.getByRole("button", { name: /Web authentication check/ }).click();
    await expect(support.locator(".reply-citation")).toHaveCount(2);
  } finally {
    await support.close();
  }
});
