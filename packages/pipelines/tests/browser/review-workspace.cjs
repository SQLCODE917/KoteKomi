// Browser contract test; supply the URL of a disposable source-backed review UI.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

async function clickVisible(page, selector) {
  const control = page.locator(selector);
  await control.waitFor({ state: "visible" });
  await page.waitForFunction(selector => !document.querySelector(selector)?.disabled, selector);
  const box = await control.boundingBox();
  assert(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= 1440 &&
    box.y + box.height <= 900, "Control is outside the desktop viewport: " + selector);
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  assert(await control.evaluate((node, p) => node.contains(document.elementFromPoint(p.x, p.y)), point),
    "Decision control obscured: " + selector);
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
  const neighborhood = selection.patch.proofs[0].neighborhood;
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
  const plan = await responseFor(page, "/api/plan", () => clickVisible(page, "#prepare"));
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
  await page.locator("#edit-connection").check();
  const composed = await previewEdit(page);
  assert.equal(composed.request.edit.canonical_predicate, "reported");
  assert.equal(composed.request.edit.subject_connection.present, true);
  assert.equal(composed.request.edit.base_plan_revision_sha256, original.revision_sha256);
  assert.deepEqual(await page.locator("#graph-diff .operation[data-proposal-id]").evaluateAll(
    nodes => nodes.map(node => node.dataset.proposalId)), composed.operations.map(op => op.proposal_id));
  return [mapped.revision_sha256, composed.revision_sha256];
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

async function main() {
  const [url, quote, label, screenshot, scenario = "all"] = process.argv.slice(2);
  assert(url && quote && label, "URL and two exact source-backed patch IDs are required");
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(30000);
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
  try {
    const [initial] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === "/api/workspace"), page.goto(url),
    ]);
    const initialWorkspace = await initial.json();
    await page.locator("#prepare").waitFor({state:"visible"});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 1440);
    assert(await page.locator("#source-pane .exact-source").first().isVisible());
    assert(await page.locator("#graph-diff .graph-relation").isVisible());
    await assertEvidence(page, initialWorkspace.workspace.selection);
    if (screenshot) await page.screenshot({path:screenshot});
    if (scenario === "edit-preservation") {
      const revisions = await assertEditPreservation(page, quote);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({receipts, requests, revisions}));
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
      await page.locator("#edit-connection").check();
      await page.locator("#edit-reason").fill("Mechanical source-bound connection test");
      const revised = await previewEdit(page);
      assert.notEqual(revised.revision_sha256, original.revision_sha256);
      assert.equal(revised.request.edit.subject_connection.present, true);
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
    console.log(JSON.stringify({receipts, requests}));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
