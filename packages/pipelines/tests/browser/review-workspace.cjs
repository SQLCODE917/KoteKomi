// Browser contract test; supply the URL of a disposable source-backed review UI.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
assert.equal(require.resolve("playwright/package.json"),path.join(__dirname,"node_modules/playwright/package.json"),
  "Browser contract must use its own npm ci installation");
assert.equal(require("playwright/package.json").version,"1.63.0");

async function visiblePoint(page, selector) {
  const control = page.locator(selector);
  await control.waitFor({ state: "visible" });
  await page.waitForFunction(selector => !document.querySelector(selector)?.disabled, selector);
  const box = await control.boundingBox();
  const viewport = page.viewportSize();
  assert(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width &&
    box.y + box.height <= viewport.height, "Control is outside the viewport: " + selector);
  assert(box.height >= 44, "Decision control below 44px: " + selector);
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  assert(await control.evaluate((node, p) => node.contains(document.elementFromPoint(p.x, p.y)), point),
    "Decision control obscured: " + selector);
  return point;
}
async function clickVisible(page, selector) {
  const point = await visiblePoint(page, selector);
  await page.mouse.click(point.x, point.y);
}

async function responseFor(page, path, action) {
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === "POST"),
    action(),
  ]);
  assert.equal(response.status(), 200, path + " failed");
  return response.json();
}

async function selectPatch(page, id) {
  if (!id) return;
  // Queue scrolling for an explicitly selected later source item is intentional.
  const payload = await responseFor(page, "/api/workspace",
    () => page.locator('#queue-items [data-patch-id="' + id + '"]').click());
  await page.waitForFunction(id => document.querySelector("#selection-title")?.dataset.patchId === id, id);
  return payload.workspace.selection;
}

async function assertEvidence(page, selection) {
  const selectedProof = selection.patch.proofs[0];
  const neighborhood = selectedProof.neighborhood;
  const subject = neighborhood.subject_expression || neighborhood.subject?.span;
  assert(subject, "Qualified source must retain its exact subject expression");
  assert.equal(selectedProof.subject_source.exact_text, subject.text);
  assert.equal(await page.locator("#source-pane p.meta").filter({hasText:"Subject [" + subject.start + ", " + subject.end + "):"}).textContent(),
    "Subject [" + subject.start + ", " + subject.end + "): " + subject.text);
  const contexts = neighborhood.carrier ?
    [neighborhood.carrier.source_context, neighborhood.quote.source_context] : [neighborhood.source_context];
  const blocks = page.locator("#source-pane .source-block");
  assert.equal(await blocks.count(), contexts.length);
  for (const [i, context] of contexts.entries()) {
    const location = context.location;
    const identity = [context.source_id, context.document_id, location.representation_id,
      location.text_view_id, location.start_char, location.end_char];
    assert.deepEqual(JSON.parse(await blocks.nth(i).getAttribute("data-selector")), identity);
    assert.equal(await blocks.nth(i).locator(".exact-source").textContent(), context.exact_text);
  }
}

async function prepare(page) {
  const before = await page.locator("#source-pane").evaluate(el => el.scrollTop);
  const classification = (await page.locator("#predicate").inputValue()).trim() || null;
  const plan = await responseFor(page, "/api/plan", () => clickVisible(page, "#prepare"));
  assert.equal(plan.request.canonical_predicate ?? null, classification);
  if (!classification) {
    const assertion = plan.operations.find(op => op.record_type === "Assertion").accepted_record;
    assert(assertion.relation_label, "Open review must retain its source relation label");
    assert.equal(assertion.predicate, undefined);
  }
  await page.waitForFunction(rev => document.querySelector("#plan-revision")?.dataset.revision === rev,
    plan.revision_sha256);
  assert.equal(await page.locator("#source-pane").evaluate(el => el.scrollTop), before);
  assert.equal(await page.locator("#graph-diff").getAttribute("data-plan-revision"), plan.revision_sha256);
  return plan;
}

async function previewEdit(page) {
  const plan = await responseFor(page, "/api/edit", () => clickVisible(page, "#preview-edit"));
  await page.waitForFunction(rev => document.querySelector("#plan-revision")?.dataset.revision === rev,
    plan.revision_sha256);
  return plan;
}

async function assertEditPreservation(page, quote) {
  await assertEvidence(page, await selectPatch(page, quote));
  await page.locator("#predicate").fill("wrote");
  const original = await prepare(page);
  await clickVisible(page, "#edit-toggle");
  await page.locator("#edit-predicate").fill("reported");
  await page.locator("#edit-reason").fill("Mechanical mapping test");
  const mapped = await previewEdit(page);
  assert.equal(mapped.request.edit.canonical_predicate, "reported");
  await clickVisible(page, "#edit-toggle");
  assert.equal(await page.locator("#edit-predicate").inputValue(), "reported",
    "Reopening a revised plan must preserve the human canonical mapping");
  assert.equal(await page.locator("#edit-connection").count(), 0);
  await page.locator("#edit-reason").fill("Mechanical mapping test, revised reason");
  const composed = await previewEdit(page);
  assert.equal(composed.request.edit.canonical_predicate, "reported");
  const linked = composed.operations.find(op => op.record_type === "Assertion").accepted_record;
  assert.equal(linked.source_relation.exact_text, "wrote");
  assert(linked.subject_source.exact_text, "Exact subject expression survives canonical mapping edits");
  assert.equal(linked.subject_source.evidence_target_id, linked.source_relation.evidence_target_id);
  assert.equal(linked.qualifiers.event_id, composed.operations.find(op => op.record_type === "Event").record_id);
  assert.equal(composed.request.edit.base_plan_revision_sha256, original.revision_sha256);
  assert.deepEqual(await page.locator("#graph-diff .operation[data-proposal-id]").evaluateAll(
    nodes => nodes.map(node => node.dataset.proposalId)), composed.operations.map(op => op.proposal_id));
  return {revisions:[mapped.revision_sha256, composed.revision_sha256],plan:composed};
}

async function commit(page, plan, action) {
  if (action === "reject") await page.locator("#reject-reason").fill("Mechanical disposable test only");
  const receipt = await responseFor(page, "/api/commit", () => clickVisible(page, "#" + action));
  assert.equal(receipt.commit_input.expected_plan_revision_sha256, plan.revision_sha256);
  assert.equal(receipt.commit_input.expected_board_revision_sha256, plan.request.expected_revision_sha256);
  assert.equal(receipt.commit_input.proof_proposal_id, plan.request.proof_proposal_id);
  assert.equal(receipt.commit_input.decision, action);
  await page.locator("#last-receipt").waitFor({state:"visible"});
  assert.equal(await page.locator("#last-receipt").getAttribute("data-receipt"), receipt.receipt_sha256);
  return receipt;
}

async function visibleContent(page, selector, pane) {
  return page.locator(selector).first().evaluate((element, paneSelector) => {
    const rect = element.getBoundingClientRect();
    const clip = document.querySelector(paneSelector).getBoundingClientRect();
    const inside = rect.left >= clip.left && rect.top >= clip.top && rect.right <= clip.right &&
      rect.bottom <= clip.bottom && rect.left >= 0 && rect.top >= 0 &&
      rect.right <= innerWidth && rect.bottom <= innerHeight;
    const part = Array.from(element.getClientRects()).find(r => r.width && r.height);
    const hit = part && element.contains(document.elementFromPoint(
      part.left + part.width / 2, part.top + part.height / 2));
    return {inside, hit: Boolean(hit), x: rect.x, y: rect.y, width: rect.width, height: rect.height};
  }, pane);
}
async function offsets(page) {
  return page.evaluate(() => ({
    page: [scrollX, scrollY],
    source: [document.querySelector("#source-pane").scrollLeft, document.querySelector("#source-pane").scrollTop],
    diff: [document.querySelector("#graph-pane").scrollLeft, document.querySelector("#graph-pane").scrollTop],
  }));
}
async function layout(page, action, compact = true) {
  const viewport = page.viewportSize();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), viewport.width);
  const point = await visiblePoint(page, action);
  const source = await visibleContent(page, "#source-pane .exact-source", "#source-pane");
  const diff = await visibleContent(page, "#graph-diff .graph-relation", "#graph-pane");
  if (compact) {
    assert(source.inside && source.hit, "Exact compact source not visible and unobscured");
    assert(diff.inside && diff.hit, "Changed fact not visible and unobscured");
  }
  const control = await page.locator(action).boundingBox();
  return {viewport, source, diff, control, point, offsets: await offsets(page)};
}
async function scrollEvidence(page) {
  // Deliberate reading, not automation's automatic positioning.
  await page.locator("#source-pane details summary").first().click();
  await page.locator("#source-pane").evaluate(el => {
    el.scrollTop = Math.min(40, el.scrollHeight - el.clientHeight);
  });
  return offsets(page);
}
function assertSameAnchor(before, after) {
  assert.deepEqual(after.page, before.page, "Whole page moved");
  assert.deepEqual(after.source, before.source, "Evidence reading position moved");
}
async function bounded(promise, timeoutMs) {
  let timer;
  try {
    return await Promise.race([promise,new Promise((_,reject) => {
      timer = setTimeout(() => reject(new Error("Timed out waiting for held backend response")),timeoutMs);
    })]);
  } finally { clearTimeout(timer); }
}
async function assertFrozenRaces(page, plan, initialWorkspace) {
  const calls = [];
  let workspaceCalls = 0;
  let planCalls = 0;
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (path === "/api/workspace") workspaceCalls++;
    if (path === "/api/plan") planCalls++;
  });
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  let responseLost;
  const realResult = new Promise(resolve => { responseLost = resolve; });
  let completedReceipt;
  let backendCommitMs;
  await page.route("**/api/commit", async route => {
    calls.push(route.request().postData());
    if (calls.length === 1) {
      // An explicit UI-only conflict injection; backend stale validation has its
      // own real ledger tests. No mutation on this first request.
      await route.fulfill({status:409, contentType:"application/json",
        body:JSON.stringify({code:"review_conflict",message:"Review request cannot be applied."})});
    } else if (calls.length === 2) {
      const started = performance.now();
      const result = await route.fetch();
      backendCommitMs = Math.round(performance.now()-started);
      assert.equal(result.status(), 200);
      completedReceipt = await result.json();
      responseLost();
      await hold;
      await route.abort("failed"); // Real durable write, deliberately lost reply.
    } else await route.continue();
  });
  const patchId = plan.request.patch_id;
  const before = await offsets(page);
  assert(before.source[1] > 0 && before.diff[1] > 0, "Race must exercise actual reading offsets");
  const sourceIdentity = await page.locator("#source-pane .source-block").first().getAttribute("data-selector");
  const point = await visiblePoint(page, "#approve");
  await page.mouse.click(point.x, point.y); // One unchanged decision action.
  await page.locator("#retry").waitFor({state:"visible"});
  await page.waitForFunction(() => document.querySelector("#status").classList.contains("error"));
  assert.equal(calls.length, 1);
  assert.equal(workspaceCalls, 0);
  assert.equal(await page.locator("#selection-title").getAttribute("data-patch-id"), patchId);
  assert.equal(await page.locator("#plan-revision").getAttribute("data-revision"), plan.revision_sha256);
  const afterConflict = await offsets(page);
  assertSameAnchor(before, afterConflict);
  assert.deepEqual(afterConflict.diff,before.diff,"Conflict changed graph reading position");
  assert.equal(await page.locator("#source-pane .source-block").first().getAttribute("data-selector"), sourceIdentity);
  const retryPoint = await visiblePoint(page, "#retry");
  await page.locator("#retry").focus();
  assert.equal(await page.evaluate(() => document.activeElement.id), "retry");
  await page.keyboard.down("Enter"); // Hold the exact retry action.
  try {
    await bounded(realResult,30000); // The backend committed but the response is still held.
    await page.mouse.dblclick(retryPoint.x, retryPoint.y);
    await page.keyboard.down("Enter");
    assert.equal(calls.length, 2, "Repeat input sent an extra decision while response was pending");
    assert.equal(workspaceCalls, 0);
  } finally { release(); }
  await page.waitForFunction(() => document.querySelector("#status").textContent.includes("intent is frozen"));
  const afterLoss = await offsets(page);
  assertSameAnchor(before, afterLoss);
  assert.deepEqual(afterLoss.diff,before.diff,"Lost response changed graph reading position");
  assert.equal(await page.locator("#plan-revision").getAttribute("data-revision"), plan.revision_sha256);
  assert.equal(await page.locator("#selection-title").getAttribute("data-patch-id"), patchId);
  assert.equal(workspaceCalls, 0);
  await page.keyboard.up("Enter");
  const receipt = await responseFor(page, "/api/commit", async () => {
    await visiblePoint(page,"#retry");
    await page.locator("#retry").focus();
    await page.keyboard.down("Enter"); // Keep held across successful receipt and next workspace.
  });
  assert.deepEqual(receipt, completedReceipt);
  assert.equal(receipt.commit_input.expected_plan_revision_sha256, plan.revision_sha256);
  assert.equal(receipt.commit_input.proof_proposal_id, plan.request.proof_proposal_id);
  assert.equal(receipt.commit_input.patch_id, patchId);
  const next = initialWorkspace.workspace.queue.items.find(item =>
    item.patch_id !== patchId && item.preflight_proof_ids.length);
  assert(next, "Compact ordinary fixture must have a second distinct ready patch");
  await page.waitForFunction(id => document.querySelector("#selection-title")?.dataset.patchId === id, next.patch_id);
  await page.locator("#prepare").waitFor({state:"visible"});
  await page.keyboard.down("Enter");
  await page.keyboard.up("Enter");
  await page.waitForTimeout(150);
  assert.equal(calls.length, 3, "Repeat input decided a newly displayed patch");
  assert.equal(planCalls, 0, "Repeat input prepared a new patch");
  assert.equal(workspaceCalls, 1, "Only a durable matching receipt may advance the workspace");
  assert(calls.every(body => body === calls[0]), "Exact decision retry body changed");
  assert.equal(await page.locator("#last-receipt").getAttribute("data-receipt"), receipt.receipt_sha256);
  await page.unroute("**/api/commit");
  return {receipt, requests: calls.length, workspaceCalls, nextPatch: next.patch_id,backendCommitMs,
    offsets:{before,afterConflict,afterLoss}};
}

async function assertRepeatedUnicodeProjection(browser, url, first, second) {
  // Visual-only fixture: the ordinary service is not asked to validate or
  // approve these authored selectors. U+1F9ED is before the second occurrence.
  const phrase = "Beacon remains open.";
  const make = (payload, start, prefix, suffix) => {
    const view = structuredClone(payload);
    const selected = view.workspace.selection;
    const proof = selected.patch.proofs[0];
    const context = proof.neighborhood.source_context;
    const selector = {...context, exact_text: phrase, prefix_text: prefix, suffix_text: suffix,
      location: {...context.location, start_char:start, end_char:start+20}};
    proof.neighborhood.source_context = selector;
    selected.patch.source_contexts = [selector];
    return view;
  };
  const a = make(first, 0, "", " 🧭 Beacon remains open.");
  const b = make(second, 23, "Beacon remains open. 🧭 ", "");
  const page = await browser.newPage({viewport:{width:1440,height:900}});
  let forbidden = 0;
  try {
    await page.route("**/api/**", async route => {
      if (new URL(route.request().url()).pathname !== "/api/workspace") {
        forbidden++;
        await route.abort(); return;
      }
      const chosen = route.request().postDataJSON().patch_id === b.workspace.selection.patch.id ? b : a;
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(chosen)});
    });
    await page.goto(url);
    await page.locator("#source-pane .exact-source").waitFor({state:"visible"});
    await assertEvidence(page, a.workspace.selection);
    const firstIdentity = await page.locator("#source-pane .source-block").getAttribute("data-selector");
    await assertEvidence(page, await selectPatch(page, b.workspace.selection.patch.id));
    const secondIdentity = await page.locator("#source-pane .source-block").getAttribute("data-selector");
    assert.notEqual(firstIdentity, secondIdentity);
    assert.deepEqual(JSON.parse(secondIdentity).slice(-2), [23,43]);
    assert.equal(await page.locator("#source-pane .exact-source").textContent(), phrase);
    assert.equal(await page.locator("#source-pane .context-source").first().textContent(), "Beacon remains open. 🧭 ");
    assert.equal(forbidden,0);
    return {firstIdentity,secondIdentity,exactText:phrase};
  } finally { await page.close(); }
}

async function responsive(page, browser, url, initial, rejectNext = false) {
  const desktop = await layout(page, "#prepare");
  const original = await prepare(page);
  const desktopPlan = await layout(page, "#approve");
  assert.equal(await page.locator("dialog[open]").count(),0);
  assertSameAnchor(desktop.offsets, desktopPlan.offsets);
  await page.setViewportSize({width:1024,height:768});
  const tablet = await layout(page, "#approve");
  await page.locator("#approve").focus();
  assert.equal(await page.evaluate(() => document.activeElement.id), "approve");
  // First compact ready patch: unchanged exact approval with deliberately
  // injected conflict and lost-response, retry only the original intent.
  await scrollEvidence(page);
  await page.locator("#graph-pane details summary").first().click();
  await page.locator("#graph-pane").evaluate(el => {
    el.scrollTop = Math.min(30,el.scrollHeight-el.clientHeight);
  });
  const secondWorkspace = page.waitForResponse(r => new URL(r.url()).pathname === "/api/workspace");
  const race = await assertFrozenRaces(page, original, initial);
  const second = await (await secondWorkspace).json();
  const nextPlan = await prepare(page);
  assert.notEqual(nextPlan.request.patch_id, original.request.patch_id);
  const reading = await scrollEvidence(page);
  const anchor = await page.locator("#source-pane .source-block").first().getAttribute("data-selector");
  await clickVisible(page, "#edit-toggle");
  await page.locator("#edit-predicate").fill("reviewed_association");
  await page.locator("#edit-reason").fill("Mechanical responsive preview only");
  const preview = await previewEdit(page);
  assert.equal(preview.request.edit.canonical_predicate, "reviewed_association");
  assertSameAnchor(reading, await offsets(page));
  assert.equal(await page.locator("#source-pane .source-block").first().getAttribute("data-selector"), anchor);
  const tabletEdit = await layout(page, "#approve", false);
  const repeated = await assertRepeatedUnicodeProjection(browser,url,initial,second);
  const rejection = rejectNext ? await commit(page,preview,"reject") : null;
  if (rejectNext) await page.waitForFunction(() => document.querySelector("#selection-title")?.dataset.patchId === "");
  return {receipt:race.receipt, rejection, race:{requests:race.requests,workspaceCalls:race.workspaceCalls,nextPatch:race.nextPatch,backendCommitMs:race.backendCommitMs,offsets:race.offsets},
    layouts:{desktop,desktopPlan,tablet,tabletEdit},reading,repeated};
}
async function longSource(page, quote) {
  const selected = await selectPatch(page, quote);
  await assertEvidence(page, selected);
  const original = await prepare(page);
  await page.setViewportSize({width:1024,height:768});
  const initial = await layout(page,"#approve",false);
  const quoteBlock = page.locator("#source-pane .source-block").nth(1);
  // Read within the evidence pane while controls stay sticky.
  await quoteBlock.evaluate(el => {
    const pane = el.parentElement;
    pane.scrollTop += el.getBoundingClientRect().top - pane.getBoundingClientRect().top;
  });
  const reading = await offsets(page);
  assert(reading.source[1] > 0, "Long quote requires deliberate within-pane reading");
  const anchor = await quoteBlock.getAttribute("data-selector");
  await clickVisible(page,"#edit-toggle");
  await page.locator("#edit-reason").fill("Mechanical long-source preview only");
  await clickVisible(page,"#cancel-edit");
  assertSameAnchor(reading,await offsets(page));
  assert.equal(await quoteBlock.getAttribute("data-selector"),anchor);
  assert.equal(await page.locator("#plan-revision").getAttribute("data-revision"),original.revision_sha256);
  return {initial,reading,after:await layout(page,"#approve",false),anchor};
}

async function inspectHeldChoices(page, view, anchor, predicate) {
  const filter = page.locator("#show-held-choices");
  const assertDraft = async () => {
    assert.equal(await page.locator("#predicate").inputValue(),predicate);
    assert.equal(await page.locator("#selection-title").getAttribute("data-patch-id"),view.patch.id);
    assert.equal(await page.locator("#source-pane .source-block").first().getAttribute("data-selector"),anchor);
  };
  // Delay only the transport response to the real read-only command.
  let release, arrived;
  const waiting = new Promise(resolve => { release = resolve; });
  const ready = new Promise(resolve => { arrived = resolve; });
  await page.route("**/api/workspace", async route => {
    if (!route.request().postDataJSON().inspect_held_choices) return route.continue();
    const response = await route.fetch();
    arrived();
    await waiting;
    await route.fulfill({response});
  });
  const cancelled = page.waitForResponse(r => new URL(r.url()).pathname === "/api/workspace");
  await filter.check();
  await ready;
  await filter.uncheck();
  release();
  assert.equal((await cancelled).status(),200);
  await page.waitForFunction(() => !document.querySelector("#show-held-choices").disabled);
  await page.unroute("**/api/workspace");
  assert(!(await filter.isChecked()));
  assert(!(await page.locator("#counts").textContent()).includes("held with source choices"));
  await assertDraft();

  // A stale revision must not replace an active draft or its source selection.
  await page.route("**/api/workspace", async route => {
    if (!route.request().postDataJSON().inspect_held_choices) return route.continue();
    const response = await route.fetch();
    const json = await response.json();
    json.workspace.queue.revision_sha256 = "0".repeat(64);
    await route.fulfill({response,json});
  });
  await responseFor(page,"/api/workspace",() => filter.check());
  await page.waitForFunction(() => !document.querySelector("#show-held-choices").checked);
  await page.unroute("**/api/workspace");
  assert((await page.locator("#status").textContent()).includes("board changed"));
  await assertDraft();

  const result = await responseFor(page,"/api/workspace",() => filter.check());
  const summary = result.workspace.queue.held_choice_summary;
  assert.equal(summary.revision_sha256,view.revision_sha256);
  assert.equal(summary.items.find(item=>item.patch_id===view.patch.id).status,"source_choices_available");
  assert.equal(new Set(summary.items.map(item=>item.patch_id)).size,summary.items.length);
  assert(summary.available>0);
  await page.waitForFunction(() => document.querySelector("#counts").textContent.includes("held with source choices"));
  for(const item of summary.items) {
    if (item.status !== "source_choices_available" && item.patch_id !== view.patch.id) {
      assert.equal(await page.locator('#queue-items [data-patch-id="'+item.patch_id+'"]').count(),0);
    }
  }
  await assertDraft();
}

async function heldReview(page, patchId, titleMode = false) {
  await page.locator("#show-held").check();
  const view = await selectPatch(page,patchId);
  assert(view.held_choices.supported);
  const selector=view.patch.source_contexts[0], location=selector.location;
  const block=page.locator("#source-pane .source-block").first();
  const anchor=await block.getAttribute("data-selector");
  assert.deepEqual(JSON.parse(anchor),[selector.source_id,selector.document_id,location.representation_id,location.text_view_id,location.start_char,location.end_char]);
  assert.equal(await block.locator(".exact-source").textContent(),selector.exact_text);
  const identityName = titleMode ? view.held_choices.subject_choices[0].exact_text : "HealthyJoCo";
  const kind = titleMode ? "actor" : "organization";
  const firstPredicate = titleMode ? "signed" : "shared";
  const revisedPredicate = titleMode ? "sign" : "shared_plan";
  const offeredTitle = view.held_choices.object_title_choice;
  await page.locator("#held-subject").selectOption("0");
  await page.locator("#held-kind").selectOption(kind);
  const pending = (view.held_choices.pending_subject_identities || []).find(i =>
    i.start === view.held_choices.subject_choices[0].start &&
    i.end === view.held_choices.subject_choices[0].end && i.identity_kind === kind);
  await page.locator("#held-mode").selectOption(pending ? "pending_identity" : "new_identity");
  if (pending) await page.locator("#held-pending").selectOption(pending.proposal_id);
  else await page.locator("#held-name").fill(identityName);
  await page.locator("#held-authority").selectOption("secondary");
  await page.locator("#predicate").fill(firstPredicate);
  if (titleMode) {
    assert(offeredTitle && offeredTitle.evidence.quoted_title);
    assert((await page.locator("#source-pane").textContent()).includes(offeredTitle.evidence.quoted_title.text));
    assert(await page.locator("#prepare").isDisabled(), "Exact title must be expressly confirmed");
    await page.locator("#held-title").check();
  }
  assert(!view.held_choices.native_literal_choice, "This legacy fixture exercises source-only without a native option");
  if (!titleMode) await inspectHeldChoices(page,view,anchor,firstPredicate);
  await page.locator("#held-native-literal").check();
  const sourceOnly=await prepare(page);
  assert.equal(sourceOnly.request.held_choice.decision.source_statement_only,true);
  assert.equal(sourceOnly.construction.review.reviewed_source_statement_only,true);
  assert(!sourceOnly.prepared_event);
  assert(sourceOnly.construction.prepared_assertion.accepted_record.source_relation.exact_text);
  await page.locator("#graph-diff").getByText("Optional source Event remains pending",{exact:false}).waitFor();
  await clickVisible(page,"#edit-toggle");
  assert(await page.locator("#held-native-literal").isChecked());
  await page.locator("#held-native-literal").uncheck();
  const first=await prepare(page);
  if (pending) {
    assert.equal(first.request.held_choice.pending_subject_proposal_id,pending.proposal_id);
    assert.equal(first.construction.identity.id,pending.record_id);
    assert.equal(first.construction.pending_subject_acceptance.accepted_record.id,pending.record_id);
  } else assert.equal(first.request.held_choice.decision.identity_name,identityName);
  assert.equal(first.prepared_event.accepted_record[titleMode ? "participant_actor_ids" : "participant_organization_ids"][0],first.construction.identity.id);
  if (titleMode) {
    assert.equal(first.construction.review.reviewed_object_title_id,offeredTitle.choice_id);
    assert.equal(first.construction.prepared_assertion.accepted_record.object_value,offeredTitle.evidence.completed_range.text);
  }
  await clickVisible(page,"#edit-toggle");
  if (pending) {
    assert.equal(await page.locator("#held-mode").inputValue(),"pending_identity");
    assert.equal(await page.locator("#held-pending").inputValue(),pending.proposal_id);
  } else assert.equal(await page.locator("#held-name").inputValue(),identityName);
  assert.equal(await page.locator("#held-kind").inputValue(),kind);
  assert.equal(await page.locator("#held-authority").inputValue(),"secondary");
  if (titleMode) assert(await page.locator("#held-title").isChecked(),"Reopening preserves the exact title decision");
  await page.locator("#predicate").fill(revisedPredicate);
  const revised=await prepare(page);
  assert.notEqual(revised.revision_sha256,first.revision_sha256);
  assert.equal(revised.construction.prepared_assertion.accepted_record.predicate,revisedPredicate);
  if (titleMode) {
    assert.equal(revised.request.held_choice.decision.object_title_choice_id,offeredTitle.choice_id);
    assert.equal(revised.construction.prepared_assertion.accepted_record.object_value,offeredTitle.evidence.completed_range.text);
  }
  assert.equal(await block.getAttribute("data-selector"),anchor);
  const receipt = await commit(page,revised,"approve");
  if (!titleMode) await page.waitForFunction(() => !document.querySelector("#show-held-choices").checked);
  return receipt;
}

async function literalSubjectReview(page, patchId, approve, previewOnly = false, attributed = false) {
  await page.locator("#show-held").check();
  const view = await selectPatch(page,patchId);
  const h = view.held_choices, offered = h.native_literal_choice;
  assert(h.supported && offered.option.subject_name === null);
  assert.equal(h.subject_choices.length,0);
  const reporting=offered.option.reporting_origin_identity;
  assert.equal(Boolean(reporting),attributed);
  const source = page.locator("#source-pane");
  if (attributed) {
    const origin=h.reporting_origin_evidence;
    assert(origin && reporting.exact_text===origin.origin.text);
    assert(["pending","accepted"].includes(offered.reporting_origin_disposition));
    assert((await page.locator("#graph-diff").textContent()).includes(origin.carrier.text));
    assert((await page.locator("#held-native-literal").locator("..").textContent()).includes(reporting.exact_text));
    if (!previewOnly) {
      assert.equal(reporting.exact_text,"Gazette");
      assert.equal(offered.option.subject.text,"officials");
      assert.equal(offered.option.predicate_expression.text,"adopted");
      assert.equal(offered.option.object.text,"a policy");
    }
  } else {
    if (!previewOnly) {
      assert.equal(offered.option.subject.text,"The agreement between Mira and Harbor");
      assert.equal(offered.option.predicate_expression.text,"caused");
      assert.equal(offered.option.object.text,"delays");
      assert.equal(offered.option.unasserted_prefix.text,"[7] ");
    }
    assert(offered.option.unasserted_prefix);
    assert((await source.textContent()).includes("Unasserted preceding source"));
    assert((await source.textContent()).includes(offered.option.unasserted_prefix.text));
  }
  assert((await source.textContent()).includes(offered.option.statement.text));
  const anchor = await source.locator(".source-block").first().getAttribute("data-selector");
  for (const control of ["held-subject","held-kind","held-mode","held-name","held-existing","held-pending"])
    assert.equal(await page.locator("#"+control).count(),0,"Literal source does not need "+control);
  await page.locator("#held-authority").selectOption("secondary");
  await page.locator("#predicate").fill(h.source_relation);
  assert(await page.locator("#prepare").isDisabled(),"Literal source statement requires explicit confirmation");
  await page.locator("#held-native-literal").check();
  const first = await prepare(page);
  const exact = first.construction.prepared_assertion.accepted_record;
  assert.equal(first.request.held_choice.decision.identity_decision,"literal_source");
  assert.equal(first.request.held_choice.decision.identity_kind,null);
  assert.equal(first.request.held_choice.decision.native_literal_choice_id,offered.choice_id);
  assert.equal(first.construction.identity,null);
  assert(!first.prepared_event);
  assert.equal(exact.subject_value,offered.option.subject.text);
  assert.equal(exact.source_relation.exact_text,offered.option.predicate_expression.text);
  assert.equal(exact.object_value,offered.option.object.text);
  assert.equal(exact.predicate,h.source_relation);
  if (attributed) {
    assert.deepEqual(first.request.held_choice.decision.reporting_origin_identity,reporting);
    assert.deepEqual(first.construction.reporting_origin_operation.identity,reporting);
    assert.equal(exact.attributed_to_id,reporting.record_id);
    assert.equal(exact.epistemic_scope,"attributed_statement");
    assert.equal(exact.source_authority,"secondary");
    assert.equal(exact.attribution_basis,"reported_by_source");
    assert((await page.locator("#graph-diff").textContent()).includes("Reporting origin identity / "+reporting.exact_text));
    assert(await page.locator("#graph-diff").getByText("Required operations · 2",{exact:true}).isVisible());
    // The source-origin evidence card is inspectable, not a required operation.
    assert.equal(await page.locator("#graph-diff .operation").count(),3);
  } else {
    assert(!first.construction.reporting_origin_operation);
    assert(await page.locator("#graph-diff").getByText("Required operations · 1",{exact:true}).isVisible());
    assert.equal(await page.locator("#graph-diff .operation").count(),1);
  }
  assert.equal(await page.locator("#graph-diff .graph-relation .graph-predicate span").textContent(),offered.option.predicate_expression.text);
  if (previewOnly) return first;
  if (!approve) return await commit(page,first,"reject");
  await clickVisible(page,"#edit-toggle");
  assert(await page.locator("#held-native-literal").isChecked());
  assert.equal(await page.locator("#held-authority").inputValue(),"secondary");
  const classification=attributed ? offered.option.predicate_expression.text : "caused";
  await page.locator("#predicate").fill(classification);
  const revised = await prepare(page);
  assert.notEqual(revised.revision_sha256,first.revision_sha256);
  const edited = revised.construction.prepared_assertion.accepted_record;
  assert.equal(edited.predicate,classification);
  if (attributed) {
    assert.deepEqual(revised.request.held_choice.decision.reporting_origin_identity,reporting);
    assert.equal(edited.attributed_to_id,exact.attributed_to_id);
    assert.equal(edited.epistemic_scope,exact.epistemic_scope);
  }
  assert.deepEqual(edited.subject_source,exact.subject_source);
  assert.deepEqual(edited.source_relation,exact.source_relation);
  assert.deepEqual(edited.literal_object_source,exact.literal_object_source);
  assert.equal(await source.locator(".source-block").first().getAttribute("data-selector"),anchor);
  const receipt = await commit(page,revised,"approve");
  // The commit receipt precedes the asynchronous next-group refresh. Wait for
  // the settled empty ready queue before selecting the pending optional Event.
  await page.waitForFunction(() => document.querySelector("#status").textContent.includes("No next qualified patch"));
  await page.locator("#show-held").check();
  const after = await selectPatch(page,patchId);
  assert(!after.held_choices.supported && !after.held_choices.native_literal_choice);
  assert(after.held_choices.hold_reason.includes("already reviewed"));
  if (attributed) {
    assert.deepEqual(after.held_choices.reviewed_reporting_origin,reporting);
    assert((await page.locator("#graph-diff").textContent()).includes("Reporting origin · reviewed identity"));
  }
  assert.equal(await page.locator("#held-native-literal").count(),0);
  return receipt;
}

async function main() {
  const [url, quote, label, screenshot, scenario = "all"] = process.argv.slice(2);
  assert(url && quote && label, "URL and two exact source-backed patch IDs are required");
  const browser = await chromium.launch({
    headless: true,
    args: scenario === "reporting-origin-preview" || scenario.startsWith("attributed-") || scenario.startsWith("literal-") ? ["--disable-gpu"] : [],
  });
  try {
    const runtime = {node:process.version,playwright:require("playwright/package.json").version,chromium:browser.version()};
    const pinnedChromium = require("./node_modules/playwright-core/browsers.json").browsers.find(item => item.name === "chromium");
    assert.equal(runtime.chromium,pinnedChromium.browserVersion,"Chromium is not the locked browser revision");
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(scenario === "attributed-preview" ? 60000 : 30000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    const receipts = [];
    const requests = [];
    const started = new Map();
    page.on("request", request => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/")) started.set(request, performance.now());
    });
    page.on("requestfinished", request => {
      if (started.has(request)) requests.push({path: new URL(request.url()).pathname,
        elapsed_ms: Math.round(performance.now() - started.get(request))});
    });
    const [initial] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === "/api/workspace"), page.goto(url),
    ]);
    const initialWorkspace = await initial.json();
    if (scenario === "reporting-origin-preview") {
      await page.locator("#show-held").check();
      const selected=await selectPatch(page,quote);
      const held=selected.held_choices;
      const origin=held.reporting_origin_evidence;
      assert(origin && origin.identity_status==="unverified" && !held.supported);
      assert.equal(await page.locator("#graph-diff h3").filter({hasText:"Reporting origin · identity unverified"}).count(),1);
      assert.equal(await page.locator("#graph-diff .source-text").textContent(),origin.origin.text);
      assert((await page.locator("#graph-diff").textContent()).includes(origin.carrier.text+" · attribution remains unresolved"));
      assert(!await page.locator("#prepare-controls").isVisible());
      assert(!await page.locator("#decision-controls").isVisible());
      assert(!requests.some(r=>r.path==="/api/plan" || r.path==="/api/commit"));
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({receipts,origin,requests,runtime}));
      return;
    }
    if (scenario === "literal-preview" || scenario === "attributed-preview") {
      const plan=await literalSubjectReview(page,quote,false,true,scenario === "attributed-preview");
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({receipts,plan,requests,runtime}));
      return;
    }
    if (scenario === "literal-approve-ci" || scenario === "literal-reject-ci" || scenario === "attributed-literal-ci") {
      receipts.push(await literalSubjectReview(page,quote,scenario !== "literal-reject-ci", false, scenario === "attributed-literal-ci"));
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({receipts,requests,runtime}));
      return;
    }
    if (scenario === "held-ci" || scenario === "held-title-ci") {
      receipts.push(await heldReview(page,quote,scenario === "held-title-ci"));
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({receipts,requests,runtime}));
      return;
    }
    await page.locator("#prepare").waitFor({state:"visible"});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 1440);
    assert(await page.locator("#source-pane .exact-source").first().isVisible());
    assert(await page.locator("#graph-diff .graph-relation").isVisible());
    await assertEvidence(page, initialWorkspace.workspace.selection);
    if (screenshot) await page.screenshot({path:screenshot});
    if (scenario === "responsive" || scenario === "responsive-ci") {
      const result = await responsive(page,browser,url,initialWorkspace,scenario === "responsive-ci");
      assert.deepEqual(errors, []);
      const receipts = [result.receipt, result.rejection].filter(Boolean);
      console.log(JSON.stringify({receipts,requests,metrics:result,runtime}));
      return;
    }
    if (scenario === "quote-ci") {
      const result = await assertEditPreservation(page,quote);
      receipts.push(await commit(page,result.plan,"approve"));
      await page.waitForFunction(() => document.querySelector("#selection-title")?.dataset.patchId === "");
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({receipts,requests,revisions:result.revisions,runtime}));
      return;
    }
    if (scenario === "long-source") {
      const metrics = await longSource(page,quote);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({receipts,requests,metrics,runtime}));
      return;
    }
    if (scenario === "edit-preservation") {
      const {revisions} = await assertEditPreservation(page, quote);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({receipts, requests, revisions,runtime}));
      return;
    }
    if (scenario === "all") {
      receipts.push(await commit(page, await prepare(page), "approve"));
      await page.locator("#prepare").waitFor({state:"visible"});
      receipts.push(await commit(page, await prepare(page), "reject"));
      await page.locator("#prepare").waitFor({state:"visible"});
      await assertEvidence(page, await selectPatch(page, quote));
      const source = page.locator("#source-pane .exact-source");
      assert.equal(await source.count(), 2, "Exact quote and carrier remain separate");
      const original = await prepare(page);
      await clickVisible(page, "#edit-toggle");
      assert.equal(await page.locator("#edit-connection").count(), 0);
      const initial = original.operations.find(op => op.record_type === "Assertion").accepted_record;
      assert.equal(initial.source_relation.exact_text, "wrote");
      assert.equal(initial.qualifiers.event_id, original.operations.find(op => op.record_type === "Event").record_id);
      await page.locator("#edit-predicate").fill("reported");
      await page.locator("#edit-reason").fill("Mechanical optional classification test");
      const revised = await previewEdit(page);
      assert.notEqual(revised.revision_sha256, original.revision_sha256);
      assert.equal(revised.request.edit.canonical_predicate, "reported");
      assert.equal(await source.count(), 2);
      receipts.push(await commit(page, revised, "approve"));
      await page.locator("#prepare").waitFor({state:"visible"});
    } else {
      // Independently inspect the exact two-span quote without making a decision.
      await assertEvidence(page, await selectPatch(page, quote));
    }
    await assertEvidence(page, await selectPatch(page, label));
    const labelPlan = await prepare(page);
    await clickVisible(page, "#edit-toggle");
    const choice = page.locator("select[data-label-proposal]").first();
    const value = await choice.locator("option").nth(1).getAttribute("value");
    await choice.selectOption(value);
    await page.locator("#edit-reason").fill("Mechanical exact label test");
    const labelRev = await previewEdit(page);
    assert.notEqual(labelRev.revision_sha256, labelPlan.revision_sha256);
    assert.equal(labelRev.request.edit.labels[0].name, value);
    receipts.push(await commit(page, labelRev, "approve"));
    await page.locator("#prepare").waitFor({state:"visible"});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({receipts, requests,runtime}));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.stack || error.message); process.exitCode = 1; });
