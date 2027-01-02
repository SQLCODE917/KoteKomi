"use strict";

// Transport and projection only: proof eligibility, exact allowed edits, prepared
// operations and durable decisions are all supplied by the review command service.
const $ = id => document.getElementById(id);
const nonce = document.querySelector('meta[name="kotekomi-review-session"]').content;
const state = {
  workspace: null, reviewer: "", proofId: null, original: null, plan: null,
  editing: false, busy: false, pending: null, conflict: false, completed: false,
  heldSummary: null, heldScan: null,
};
const label = value => String(value ?? "").replaceAll("_", " ");
const short = value => value ? value.slice(0, 12) : "unavailable";

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}
function add(parent, tag, text, className) {
  const element = node(tag, text, className);
  parent.append(element);
  return element;
}
function details(parent, title, value) {
  const element = add(parent, "details");
  add(element, "summary", title);
  add(element, "pre", JSON.stringify(value, null, 2));
}
function badge(parent, value) {
  return add(parent, "span", label(value), "state " + value);
}
function status(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}
async function request(path, value) {
  const response = await fetch("/api/" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-KoteKomi-Review-Session": nonce },
    body: typeof value === "string" ? value : JSON.stringify(value),
  });
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.message || "The local review command did not complete.");
    error.code = body.code;
    throw error;
  }
  return body;
}
function reportError(error) {
  status(error.message || "Unable to reach the local review workspace.", true);
}
const selection = () => state.workspace?.selection;
const proof = () => selection()?.patch.proofs.find(p => p.proposal_id === state.proofId);
const choice = () => selection()?.proof_choices.find(p => p.proof_proposal_id === state.proofId);
const member = id => selection()?.members.find(m => m.proposal_id === id);
const record = m => m?.proposed_body.record || {};
const currentRecord = m => m?.current_body.record || {};
const selectedRoot = () => member(state.proofId);
const held = () => selection()?.held_choices;
const readyToPrepare = () => Boolean(choice()?.preflight_eligible || held()?.supported);

function controls() {
  const eligible = readyToPrepare();
  const prepared = Boolean(state.plan);
  const completed = state.completed;
  const heldEditing = Boolean(held()?.supported && state.editing);
  $("prepare-controls").hidden = !eligible || (prepared && !heldEditing) || completed;
  $("cancel-held-edit").hidden = !heldEditing;
  $("prepare").textContent = heldEditing ? "Preview revised choice" : "Prepare decision";
  $("decision-controls").hidden = !prepared || heldEditing || Boolean(state.pending) || completed;
  $("edit-controls").hidden = !prepared || !state.editing || heldEditing || Boolean(state.pending) || completed;
  $("retry-controls").hidden = !state.pending;
  for (const control of document.querySelectorAll("button, input, select")) {
    const inRetry = control.id === "retry";
    const refresh = control.id === "refresh";
    control.disabled = state.busy || (Boolean(state.pending) && !inRetry && !(refresh && state.conflict));
  }
  if (state.heldScan && !state.heldScan.cancelled) $("show-held-choices").disabled = false;
  for (const [i, offer] of (held()?.native_literal_choice?.participants || []).entries()) {
    const input = $("held-native-role-" + i);
    if (input) input.disabled ||= offer.disposition === "held" || !$("held-native-literal")?.checked;
  }
  $("prepare").disabled ||= Boolean(held()?.supported) && (!$("predicate").value.trim() || !heldDecision());
  $("reject").disabled ||= !$("reject-reason").value.trim() || state.editing;
  $("approve").disabled ||= state.editing;
  $("preview-edit").disabled ||= !$("edit-reason").value.trim();
  $("edit-toggle").disabled ||= (!choice()?.edit_choices && !held()?.supported) || state.editing;
  $("edit-toggle").textContent = held()?.supported ? "Edit human choice" : "Edit plan";
}
function busy(value) {
  state.busy = value;
  controls();
}

function renderQueue() {
  const queue = state.workspace.queue;
  const {patch_counts: patches, member_counts: members} = queue;
  const count = value => value || 0;
  $("counts").textContent = count(patches.ready) + " ready groups · " +
    count(patches.held) + " held groups · " + count(patches.history) + " history groups · " +
    count(members.held) + " held candidate records · " +
    count(members.dependency) + " dependency records · " +
    Object.values(members).reduce((a, b) => a + b, 0) + " total records";
  const summary = state.heldSummary?.revision_sha256 === queue.revision_sha256 ? state.heldSummary : null;
  const heldItems = new Map((summary?.items || []).map(item => [item.patch_id,item]));
  const filter = $("show-held-choices").checked && summary;
  if (summary) $("counts").textContent += " | " + summary.available +
    " held with source choices (" + summary.checked + " checked, " + summary.not_checked + " not checked)";
  $("reviewer").textContent = state.reviewer;
  const container = $("queue-items");
  const scroll = container.scrollTop;
  container.replaceChildren();
  for (const item of queue.items) {
    const available = heldItems.get(item.patch_id);
    if (filter && item.source_kind === "unqualified" && item.status === "held") {
      if (available?.status !== "source_choices_available" && selection()?.patch.id !== item.patch_id) continue;
    } else if (!$("show-held").checked && !item.preflight_proof_ids.length && item.status !== "ready") continue;
    const button = add(container, "button", "", "queue-item");
    button.type = "button";
    button.dataset.patchId = item.patch_id;
    button.setAttribute("aria-current", String(selection()?.patch.id === item.patch_id));
    add(button, "strong", item.relation_label || label(item.source_kind));
    badge(button, item.status);
    if (available?.status === "source_choices_available") add(button, "span", "Source choices available; review required", "meta");
    else if (available?.hold_reason) add(button, "span", available.hold_reason, "meta");
    if (item.proof_count > 1) add(button, "span", " · " + item.proof_count + " proofs", "meta");
    add(button, "span", item.source_preview, "preview");
    button.addEventListener("click", () => loadWorkspace(item.patch_id));
  }
  container.scrollTop = scroll;
  const current = container.querySelector('[aria-current="true"]');
  if (current) {
    const itemBox = current.getBoundingClientRect();
    const queueBox = container.getBoundingClientRect();
    if (itemBox.top < queueBox.top) container.scrollTop -= queueBox.top - itemBox.top;
    else if (itemBox.bottom > queueBox.bottom) container.scrollTop += itemBox.bottom - queueBox.bottom;
  }
}
function renderProofChoice() {
  const panel = $("proof-choice");
  panel.replaceChildren();
  const view = selection();
  if (!view) return;
  if (view.proof_choices.length > 1) {
    const field = add(panel, "label", "Exact proof");
    const select = add(field, "select");
    select.id = "proof-select";
    const empty = add(select, "option", "Select a retained proof");
    empty.value = "";
    for (const entry of view.proof_choices) {
      const option = add(select, "option", entry.proof_proposal_id + " · " + label(entry.status));
      option.value = entry.proof_proposal_id;
    }
    select.value = state.proofId || "";
    select.addEventListener("change", () => selectProof(select.value || null));
  } else {
    add(panel, "p", view.proof_choices.length === 1 ? "One retained proof" : "No qualified proof", "meta");
  }
  if (held()) add(panel, "p", held().hold_reason || "Explicit human construction required", "meta");
  for (const reason of choice()?.blocked_reasons || view.patch.blocked_reasons) {
    add(panel, "p", reason, "meta");
  }
}
function sourceBlock(parent, title, selector, witness = {}) {
  if (!selector) return;
  const section = add(parent, "article", "", "source-block");
  add(section, "h3", title);
  const loc = selector.location;
  section.dataset.selector = JSON.stringify([selector.source_id, selector.document_id,
    loc.representation_id, loc.text_view_id, loc.start_char, loc.end_char]);
  add(section, "p", "Exact characters [" + loc.start_char + ", " + loc.end_char + ") · " +
    loc.text_view_id, "meta");
  const text = add(section, "p", "", "source-text");
  add(text, "span", selector.prefix_text || "", "context-source");
  add(text, "mark", selector.exact_text, "exact-source");
  add(text, "span", selector.suffix_text || "", "context-source");
  details(section, "Exact source and evidence identifiers", {
    source_id: selector.source_id, document_id: selector.document_id, location: loc, ...witness,
  });
}
function renderSource() {
  const view = selection();
  const pane = $("source-pane");
  pane.replaceChildren();
  $("selection-title").textContent = view ? "Source · " + label(view.patch.source_kind) : "Source evidence";
  $("selection-title").dataset.patchId = view?.patch.id || "";
  if (!view) {
    add(pane, "p", "No exact selected review patch.");
    return;
  }
  const n = proof()?.neighborhood;
  if (n?.carrier && n?.quote) {
    for (const [name, witness] of [["Reporting carrier", n.carrier], ["Authored quotation", n.quote]]) {
      sourceBlock(pane, name, witness.source_context, {
        evidence_target_id: witness.evidence_target_id, validation_attempt_id: witness.validation_attempt_id,
      });
    }
  } else if (n?.source_context) {
    sourceBlock(pane, "Exact supporting excerpt", n.source_context, {
      evidence_target_id: n.evidence_target_id, validation_attempt_id: n.evidence_validation_attempt_id,
    });
  } else {
    for (const selector of view.patch.source_contexts) sourceBlock(pane, "Retained patch context", selector);
  }
  if (held()) {
    const h = held();
    add(pane, "h3", "Retained source expressions");
    for (const [key,value] of [["Subject",h.source_subject],["Relation label",h.source_relation],
      ["Object",h.source_object],["Time",h.source_time]]) {
      if (value) add(pane,"p",key + ": " + value,"meta");
    }
    if (h.subject_reference_choice) {
      const reference = h.subject_reference_choice;
      const antecedent = reference.evidence.antecedent;
      add(pane,"p","Controller: " + reference.controller.text,"meta");
      add(pane,"p","Exact earlier antecedent [" + antecedent.start_char + ", " +
        antecedent.end_char + "): " + antecedent.text + " · identity unverified","meta");
      details(pane,"Exact source reference proof",reference);
    }
    if (h.native_literal_choice) {
      const offer = h.native_literal_choice.option;
      add(pane,"h3","Complete native source offer");
      for (const [name,span] of [["Literal subject",offer.subject_name === null ? offer.subject : null],
        ["Verb expression",offer.predicate_expression],
        ["Complete literal",offer.object],["Outer time",offer.time],["Manner",offer.manner],
        ["Unasserted preceding source",offer.unasserted_prefix]]) {
        if (span) add(pane,"p",name+" ["+span.start+", "+span.end+"): "+span.text,"meta");
      }
      add(pane,"p","Exact statement: "+offer.statement.text,"meta");
      details(pane,"Verified native role source",h.native_literal_choice);
    }
    if (h.object_title_choice) {
      const offer = h.object_title_choice.evidence;
      add(pane,"p","Exact offered title [" + offer.quoted_title.start + ", " + offer.quoted_title.end + "): " + offer.quoted_title.text,"meta");
      add(pane,"p","Completed source object: " + offer.completed_range.text,"meta");
      details(pane,"Exact offered title source proof",h.object_title_choice);
    }
    add(pane,"p","Human construction is not a machine-qualified assertion.","meta");
  }
  if (n) {
    add(pane, "h3", "Bound source expressions");
    const slots = [
      ["Subject", n.subject_expression || n.subject?.span],
      ["Predicate", n.predicate_expression || n.relation_expression],
      ["Object", n.literal_object || n.object?.span], ["Role", n.role_title],
      ["Time", n.time], ["Manner", n.manner],
      ["Report recipient", n.addressed_report?.recipient.span],
      ["Reported content (not independently asserted)", n.addressed_report?.content.span],
      ["Reported predicate", n.addressed_report?.content.predicate],
      ["Reported modal expression", n.addressed_report?.content.modality_expression],
      ["Reported time expression", n.addressed_report?.content.time_expression],
    ];
    for (const [name, span] of slots) {
      if (span?.text !== undefined) {
        const row = add(pane, "p", "", "meta");
        add(row, "strong", name + " [" + span.start + ", " + span.end + "): ");
        add(row, "span", span.text);
      }
    }
    details(pane, "Retained qualification and proof", n);
  }
  pane.scrollTop = 0;
}
function recordNames(records) {
  return new Map(records.filter(Boolean).map(r => [r.id, r.name || r.id]));
}
function nameFor(names, id, value) {
  return value ?? names.get(id) ?? id ?? "Unbound";
}
function graphNode(parent, role, value, literal) {
  const box = add(parent, "div", "", "graph-node" + (literal ? " literal" : ""));
  add(box, "small", role);
  add(box, "strong", typeof value === "object" ? JSON.stringify(value) : String(value));
}
function graphRelation(parent, body, names) {
  const relation = add(parent, "div", "", "graph-relation");
  relation.setAttribute("aria-label", "Assertion subject, predicate and object");
  graphNode(relation, "Subject", nameFor(names, body.subject_entity_id, body.subject_value), !body.subject_entity_id);
  const edge = add(relation, "div", "", "graph-predicate");
  add(edge, "small", "Predicate");
  add(edge, "span", body.source_relation?.exact_text ?? body.relation_label ?? body.predicate ?? "Unspecified");
  if (body.relation_label && body.predicate) add(edge, "small", "Classification: " + body.predicate);
  graphNode(relation, "Object", nameFor(names, body.object_entity_id, body.object_value), !body.object_entity_id);
  if (body.epistemic_scope === "attributed_statement" && body.attributed_to_id) {
    add(parent,"p","Reporting origin: "+nameFor(names,body.attributed_to_id)+" · source attribution, not a participant","meta");
  }
  const quals = add(parent, "div", "", "qualifiers");
  const fields = { epistemic_scope: body.epistemic_scope, attribution_basis: body.attribution_basis,
    source_authority: body.source_authority, status: body.status, ...body.qualifiers };
  for (const [key, value] of Object.entries(fields)) {
    if (value !== undefined && value !== null && value !== "") {
      add(quals, "span", label(key) + ": " + (typeof value === "object" ? JSON.stringify(value) : String(value)),
        "qualifier");
    }
  }
}
function operationRow(parent, m, op, names) {
  const action = op ? op.action : m.review_status;
  const box = add(parent, "article", "", "operation" +
    (op?.action === "reuse_accepted" ? " accepted" : m.disposition === "held" ? " held" : ""));
  box.dataset.proposalId = m.proposal_id;
  const head = add(box, "div", "", "operation-title");
  badge(head, action);
  const body = op?.accepted_record || currentRecord(m);
  add(head, "strong", m.record_type + " · " + (body.name || body.source_relation?.exact_text || body.relation_label || body.predicate || m.record_id));
  if (body.name && body.name !== record(m).name) {
    add(box, "p", "Original label: " + record(m).name + " → " + body.name, "meta");
  }
  if (body.source_relation && body.relation_label !== body.source_relation.exact_text) {
    add(box, "p", "Original relation label: " + body.relation_label, "meta");
  }
  if (body.relation_label && body.predicate) {
    add(box, "p", "Canonical classification: " + body.predicate, "meta");
  }
  for (const field of ["participant_actor_ids", "participant_organization_ids"]) {
    if (Array.isArray(body[field])) {
      add(box, "p", label(field) + ": " + (body[field].map(id => nameFor(names, id)).join(", ") || "none recorded"), "meta");
    }
  }
  if (m.held_reason) add(box, "p", m.held_reason, "meta");
  add(box, "p", "Original " + short(m.proposed_body_sha256) + " · current " +
    short(m.current_body_sha256) + " · " + m.current_updated_at, "meta");
  details(box, "Exact original, current and planned records", {
    proposal_id: m.proposal_id, source_receipt_ids: m.source_receipt_ids,
    original_sha256: m.proposed_body_sha256, current_sha256: m.current_body_sha256,
    original: record(m), current: currentRecord(m), planned: op || null,
  });
}
function heldDecision() {
  const h = held();
  if (!h?.supported) return null;
  const native = h.native_literal_choice;
  if (native?.option.subject_name === null) {
    const subject = native.option.subject;
    const reporting = native.option.reporting_origin_identity;
    const authority = $("held-authority")?.value;
    if (!authority || !$("held-native-literal")?.checked ||
        (reporting && !["pending","accepted"].includes(native.reporting_origin_disposition))) return null;
    return {
      candidate_start:subject.start, candidate_end:subject.end, exact_text:subject.text,
      identity_kind:null, identity_decision:"literal_source", identity_name:null,
      existing_identity_id:null, predicate:$("predicate").value.trim(),
      assertion_type:h.assertion_type, source_authority:authority,
      attribution_basis:h.attribution_basis, reviewer:state.reviewer,
      native_literal_choice_id:native.choice_id,
      reporting_origin_identity:reporting || undefined,
    };
  }
  const pick = $("held-subject")?.value;
  const candidate = pick !== undefined && pick !== "" ? h.subject_choices[Number(pick)] : null;
  const kind = $("held-kind")?.value;
  const mode = $("held-mode")?.value;
  const name = $("held-name")?.value.trim();
  const pending = (h.pending_subject_identities || []).find(choice =>
    choice.proposal_id === $("held-pending")?.value);
  const identity = mode === "pending_identity" ? pending?.record_id : $("held-existing")?.value;
  const authority = $("held-authority")?.value;
  const reference = h.subject_reference_choice;
  const anchor = pending?.subject_reference_choice_id ? reference?.controller : pending;
  const pendingMatches = pending && candidate && anchor && pending.identity_kind === kind &&
    anchor.start === candidate.start && anchor.end === candidate.end &&
    (anchor.exact_text ?? anchor.text) === candidate.exact_text &&
    (!pending.subject_reference_choice_id || pending.subject_reference_choice_id === reference?.choice_id);
  if (!candidate || !kind || !mode || !authority ||
      (mode === "pending_identity" && !pendingMatches) ||
      (mode === "new_identity" ? !name : !identity) ||
      (h.subject_reference_choice && !$("held-reference")?.checked) ||
      (h.object_title_choice && !$("held-title")?.checked) ||
      (h.native_literal_choice?.option.native_inventory_required && !$("held-native-literal")?.checked)) return null;
  return {
    candidate_start:candidate.start, candidate_end:candidate.end, exact_text:candidate.exact_text,
    identity_kind:kind, identity_decision:mode === "pending_identity" ? "existing_identity" : mode,
    identity_name:mode === "new_identity" ? name : null,
    existing_identity_id:mode === "new_identity" ? null : identity,
    predicate:$("predicate").value.trim(), assertion_type:h.assertion_type,
    source_authority:authority, attribution_basis:h.attribution_basis, reviewer:state.reviewer,
    subject_reference_choice_id:h.subject_reference_choice?.choice_id,
    object_title_choice_id:h.object_title_choice?.choice_id,
    source_statement_only:!h.native_literal_choice && $("held-native-literal")?.checked
      ? true : undefined,
    native_literal_choice_id:h.native_literal_choice && $("held-native-literal")?.checked
      ? h.native_literal_choice.choice_id : undefined,
    native_literal_participants:h.native_literal_choice && $("held-native-literal")?.checked
      ? (h.native_literal_choice.participants || []).filter((offer,i)=>
          offer.disposition !== "held" && $("held-native-role-"+i)?.checked).map(offer=>offer.identity)
      : undefined,
  };
}
function heldForm(parent) {
  const h = held();
  const previousChoice = state.plan?.request.held_choice;
  const previous = previousChoice?.decision;
  const fields = add(parent,"div","","held-form");
  fields.id = "held-form";
  add(fields,"h3","Explicit manual source decision");
  const nativeChoice=h.native_literal_choice;
  const literalSubject=nativeChoice?.option.subject_name === null;
  const reporting=nativeChoice?.option.reporting_origin_identity;
  const originAction=nativeChoice?.reporting_origin_disposition === "accepted" ? "reuse the approved" : "approve the exact pending";
  add(fields,"p",literalSubject
    ? (reporting
      ? "Review the complete attributed statement and its reporting origin. No named subject or Event will be created."
      : "Review the exact literal subject and statement. No named identity or Event will be created.")
    : "Choose the exact subject and identity, source authority, and canonical predicate. You can review the bounded source statement without accepting the optional Event.","meta");
  const sourceOnly=add(fields,"label",nativeChoice
    ? (reporting
      ? "Confirm complete attributed statement and "+originAction+" reporting origin "+reporting.exact_text+" (not a participant; Event remains pending)"
      : nativeChoice.option.native_inventory_required ? "Confirm required complete native source statement (Event remains pending)" : "Review complete source statement only (Event remains pending)")
    : "Review this bounded source statement only (Event remains pending; other source content unasserted)");
  const sourceCheck=add(sourceOnly,"input"); sourceCheck.type="checkbox"; sourceCheck.id="held-native-literal";
  sourceCheck.checked=nativeChoice
    ? previous?.native_literal_choice_id===nativeChoice.choice_id &&
      (!reporting || previous?.reporting_origin_identity?.mention_id===reporting.mention_id)
    : Boolean(previous?.source_statement_only);
  sourceCheck.addEventListener("change",controls);
  if (nativeChoice) {
    for (const [i,offer] of (nativeChoice.participants || []).entries()) {
      const role=offer.identity;
      const action=offer.disposition==="pending" ? "Approve exact pending identity" :
        offer.disposition==="accepted" ? "Reuse approved identity" : "Identity held";
      const field=add(fields,"label",action+" / "+role.exact_text+" ["+role.start+","+role.end+")");
      const input=add(field,"input"); input.type="checkbox"; input.id="held-native-role-"+i;
      input.checked=Boolean(previous?.native_literal_participants?.some(p=>p.mention_id===role.mention_id));
      input.addEventListener("change",controls);
    }
  }
  function selectField(id,title,options,value="") {
    const field = add(fields,"label",title);
    const select = add(field,"select"); select.id=id;
    const blank = add(select,"option","Select explicitly"); blank.value="";
    for (const [key,text] of options) {const opt=add(select,"option",text); opt.value=key;}
    select.value=value; select.addEventListener("change",controls);
    return select;
  }
  if (!literalSubject) {
    const chosen = previous ? h.subject_choices.findIndex(c => c.start === previous.candidate_start && c.end === previous.candidate_end && c.exact_text === previous.exact_text) : -1;
    selectField("held-subject","Exact subject occurrence",
      h.subject_choices.map((c,i)=>[String(i),c.exact_text+" ["+c.start+","+c.end+")"]),chosen >= 0 ? String(chosen) : "");
    if (h.subject_reference_choice) {
      const reference = h.subject_reference_choice;
      const field = add(fields,"label","Confirm exact subject reference");
      const control = add(field,"input");
      control.type="checkbox"; control.id="held-reference";
      control.checked=previous?.subject_reference_choice_id === reference.choice_id;
      control.addEventListener("change",controls);
      add(field,"span","Review “" + reference.controller.text + "” as referring to “" +
        reference.evidence.antecedent.text + "”. Identity must still be chosen explicitly.");
    }
    if (h.object_title_choice) {
      const title = h.object_title_choice;
      const field = add(fields,"label","Confirm exact object title");
      const control = add(field,"input");
      control.type="checkbox"; control.id="held-title";
      control.checked=previous?.object_title_choice_id === title.choice_id;
      control.addEventListener("change",controls);
      add(field,"span","Review the full source object: " + title.evidence.completed_range.text);
    }
    selectField("held-kind","Identity type",h.identity_kinds.map(k=>[k,label(k)]),previous?.identity_kind || "");
    const pendingChoices = h.pending_subject_identities || [];
    const modes = [["new_identity","Create new identity"],["existing_identity","Use accepted identity"]];
    if (pendingChoices.length) modes.push(["pending_identity","Approve exact pending source identity"]);
    selectField("held-mode","Identity decision",modes,
      previousChoice?.pending_subject_proposal_id ? "pending_identity" : previous?.identity_decision || "");
    if (pendingChoices.length) selectField("held-pending","Exact pending source identity",
      pendingChoices.map(i=>[i.proposal_id,i.name+" · "+label(i.identity_kind)+(i.subject_reference_choice_id ? " (exact antecedent: "+i.exact_text+")" : "")]),
      previousChoice?.pending_subject_proposal_id || "");
    const name = add(add(fields,"label","New identity name"),"input"); name.id="held-name"; name.type="text";
    name.value=previous?.identity_name || ""; name.addEventListener("input",controls);
    selectField("held-existing","Existing accepted identity",h.accepted_identities.map(i=>[i.id,i.name+" · "+label(i.identity_kind)]),previous?.existing_identity_id || "");
  }
  selectField("held-authority","Source authority",h.source_authorities.map(a=>[a,label(a)]),
    previous?.source_authority || (h.source_authorities.length===1 ? h.source_authorities[0] : ""));
  add(fields,"p","Assertion type: "+label(h.assertion_type)+" · Attribution: "+label(h.attribution_basis),"meta");
}
function renderHeldGraph(target,view) {
  const h = held();
  const reporting=h.native_literal_choice?.option.reporting_origin_identity;
  add(target,"p",h.supported ? (h.native_literal_choice?.option.subject_name === null
    ? (reporting
      ? "Review the exact attributed source statement with its reporting origin, without creating a named subject or Event. No source meaning is accepted yet."
      : "This exact source statement can be reviewed without creating an identity or Event. No source meaning is accepted yet.")
    : "This exact held Event can be manually constructed. No source meaning is accepted yet.") :
    h.hold_reason || "Manual construction unavailable.", "meta");
  const origin=h.reporting_origin_evidence;
  if (origin) {
    const section=add(target,"article","","operation");
    const reviewed=h.reviewed_reporting_origin;
    add(section,"h3",reviewed ? "Reporting origin · reviewed identity"
      : reporting && h.supported ? "Reporting origin · explicit identity choice"
      : "Reporting origin · identity unverified");
    add(section,"p",origin.origin.text,"source-text");
    add(section,"p",origin.carrier.text+(reviewed ? " · exact reviewed source attribution"
      : reporting && h.supported ? " · publisher attribution, not a participant"
      : " · attribution remains unresolved"),"meta");
    details(section,"Exact reporting carrier, governed clause and evidence",origin);
  }
  if (h.supported && (!state.plan || state.editing)) heldForm(target);
  if (!state.plan?.construction) {
    operationRow(target,member(view.patch.root_proposal_ids[0]),null,new Map());
    return;
  }
  const c=state.plan.construction;
  const roles=c.native_participant_operations || [];
  const publisher=c.reporting_origin_operation;
  const names=recordNames([c.identity,publisher?.accepted_record,...roles.map(op=>op.accepted_record)]);
  add(target,"h3","Human-prepared source Assertion");
  graphRelation(target,c.prepared_assertion.accepted_record,names);
  const pending = c.pending_subject_acceptance;
  add(target,"h3","Required operations · "+(1+(c.identity ? 1 : 0)+(pending ? 1 : 0)+roles.length+(publisher ? 1 : 0)+(state.plan.prepared_event ? 1 : 0)));
  if (publisher) {
    const node=add(target,"article","","operation");
    badge(node,publisher.prepared_acceptance ? "approve" : "reuse_accepted");
    add(node,"strong"," Reporting origin identity / "+publisher.identity.exact_text);
    add(node,"p","Source attribution only, not a participant.","meta");
    details(node,"Reviewed publisher identity and exact source role",publisher);
  }
  if (pending) {
    const sourceIdentity=add(target,"article","","operation");
    badge(sourceIdentity,"approve"); add(sourceIdentity,"strong"," Existing pending source identity · "+pending.accepted_record.name);
    details(sourceIdentity,"Exact pending proposal and prepared approval",pending);
  }
  for (const role of roles) {
    const node=add(target,"article","","operation");
    badge(node,role.prepared_acceptance ? "approve" : "reuse_accepted");
    add(node,"strong"," Exact object participant / "+role.identity.exact_text);
    details(node,"Reviewed identity operation and exact source role",role);
  }
  if (c.identity) {
    const identity=add(target,"article","","operation");
    badge(identity,"approve"); add(identity,"strong"," Exact identity occurrence · "+c.identity.name);
    details(identity,"Exact reviewed occurrence and source",{identity:c.identity,occurrence:c.occurrence,evidence:c.identity_evidence,review:c.review});
  }
  const assertion=add(target,"article","","operation");
  badge(assertion,"approve"); add(assertion,"strong"," Source Assertion");
  details(assertion,"Exact prepared Assertion and evidence",c.prepared_assertion);
  if (state.plan.prepared_event) {
    operationRow(target,member(view.patch.root_proposal_ids[0]),{
      action:"edit", accepted_record:state.plan.prepared_event.accepted_record,
      ...state.plan.prepared_event
    },names);
  } else add(target,"p","Optional source Event remains pending; the exact statement is reviewed independently.","meta");
  details(target,"Exact selected source, proposal and revision",state.plan);
}
function renderGraph() {
  const view = selection();
  const target = $("graph-diff");
  target.replaceChildren();
  target.dataset.planRevision = state.plan?.revision_sha256 || "";
  $("plan-revision").textContent = state.plan ? "Reviewed plan " + short(state.plan.revision_sha256) : "Unprepared · no write";
  $("plan-revision").dataset.revision = state.plan?.revision_sha256 || "";
  if (!view) {
    add(target, "p", "No next qualified patch. Held and historical groups remain inspectable from the queue.");
    return;
  }
  badge(target, view.patch.status);
  add(target, "p", "Board " + short(view.revision_sha256) + " · pinned base " +
    short(view.pinned_base_sha256) + " · current head " + short(view.current_head_sha256), "meta");
  if (held()) {renderHeldGraph(target,view); return;}
  const p = proof();
  if (!p) {
    add(target, "p", view.patch.proofs.length ? "Choose the exact proof to inspect its own dependencies." :
      "This group has no qualified proof. It is not an actionable patch.");
    for (const id of view.patch.root_proposal_ids) operationRow(target, member(id), null, new Map());
    return;
  }
  const root = selectedRoot();
  const deps = p.dependency_proposal_ids.map(member);
  const operations = new Map((state.plan?.operations || []).map(op => [op.proposal_id, op]));
  const accepted = view.accepted_context.filter(r => p.accepted_context_record_ids.includes(r.id));
  const names = recordNames([root, ...deps].map(m => operations.get(m.proposal_id)?.accepted_record || record(m)).concat(accepted));
  const body = operations.get(root.proposal_id)?.accepted_record || record(root);
  add(target, "h3", state.plan?.request.edit ? "Human-edited prepared assertion" :
    state.plan ? "Prepared assertion" : root.proposed_body_sha256 !== root.current_body_sha256 ?
      "Retained original assertion (current proposal changed)" : "Proposed assertion");
  graphRelation(target, {...body, source_relation: body.source_relation || p.source_relation}, names);
  if (p.event_attachment_proposal_id) {
    add(target, "p", "Optional source-qualified Event context: its exact subject is included in the reviewed operations.", "meta");
  } else if (p.event_attachment_omission) {
    add(target, "p", "Event attachment unavailable: " + label(p.event_attachment_omission) + ". The qualified statement can still be reviewed.", "meta");
  }
  if (p.neighborhood.object_participants?.length) {
    const context = add(target, "article", "", "operation");
    add(context, "strong", "Named participants of this same literal statement");
    for (const participant of p.neighborhood.object_participants) {
      const approved = (p.object_participants || []).find(candidate =>
        candidate.start_char === participant.span.start && candidate.end_char === participant.span.end);
      graphNode(context, approved ? "Included in review" : "Identity held or unavailable", participant.span.text, true);
    }
    add(context, "p", "Exact source roles, not separate claims between these participants.", "meta");
  }
  if (p.neighborhood.addressed_report) {
    const report = p.neighborhood.addressed_report;
    const included = (p.object_participants || []).some(candidate =>
      candidate.role === "recipient" && candidate.start_char === report.recipient.span.start &&
      candidate.end_char === report.recipient.span.end);
    const context = add(target, "article", "", included ? "operation" : "operation held");
    add(context, "strong", "Addressed report · same source statement");
    graphNode(context, included ? "Recipient included in review" : "Recipient identity held or unavailable",
      report.recipient.span.text, true);
    add(context, "p", "Identity: " + label(report.recipient.identity_authority || report.recipient.binding_status), "meta");
    graphNode(context, "Reported content (not independently asserted)", report.content.span.text, true);
    if (report.content.modality_expression) add(context, "p", "Reported modality: " + report.content.modality_expression.text, "meta");
    if (report.content.time_expression) add(context, "p", "Reported time: " + report.content.time_expression.text, "meta");
  }
  if (state.plan?.request.edit) {
    add(target, "p", "Human edit: " + state.plan.request.edit.reason +
      ". Original source proof remains unchanged; edited meaning is not a new model qualification.", "meta");
  }
  add(target, "h3", "Reviewed operations · " + (deps.length + 1));
  const ordered = state.plan ? state.plan.operations.map(op => member(op.proposal_id)) : [...deps, root];
  for (const m of ordered) operationRow(target, m, operations.get(m.proposal_id), names);
  add(target, "h3", "Accepted context · " + accepted.length);
  for (const r of accepted) {
    const box = add(target, "article", "", "operation accepted");
    badge(box, "accepted");
    add(box, "strong", " " + (r.name || r.predicate || r.id));
    add(box, "p", "Existing context; not a new decision.", "meta");
    details(box, "Exact accepted record", r);
  }
  if (!accepted.length) add(target, "p", "No accepted context in this selected proof.", "meta");
  details(target, "Exact review identity and revisions", {
    patch_id: view.patch.id, proof: p.proposal_id, parent: p.parent_proposal_id,
    board_revision: view.revision_sha256, pinned_base: view.pinned_base_sha256,
    current_head: view.current_head_sha256, current_head_status: view.current_head_status,
    proof_status: p.status, blocked_reasons: p.blocked_reasons,
    plan_revision: state.plan?.revision_sha256, read_preconditions: state.plan?.read_preconditions,
  });
}
function resetDraft() {
  state.original = null;
  state.plan = null;
  state.editing = false;
  $("reject-reason").value = "";
  $("edit-reason").value = "";
}
function selectProof(id) {
  state.proofId = id;
  resetDraft();
  $("predicate").value = "";
  $("predicate").placeholder = choice()?.canonical_predicate_suggestion || "Optional classification";
  renderProofChoice();
  renderSource();
  renderGraph();
  controls();
  if (held()?.supported) status("Choose the exact source-bound human construction before preparing.");
  else if (!id) status("Select an exact retained proof before preparing a decision.");
  else if (readyToPrepare()) status("Review the source and proposed graph. Classification is optional.");
  else status("This proof is held or historical. No patch decision is available.");
}
async function loadWorkspace(patchId = null) {
  if (state.busy) return;
  busy(true);
  try {
    const value = await request("workspace", patchId ? {patch_id: patchId} : {});
    state.workspace = value.workspace;
    if (state.heldSummary?.revision_sha256 !== value.workspace.queue.revision_sha256) {
      state.heldSummary = null;
      $("show-held-choices").checked = false;
    }
    state.reviewer = value.reviewer;
    state.pending = null;
    state.conflict = false;
    state.completed = false;
    renderQueue();
    const choices = selection()?.proof_choices || [];
    selectProof(held() ? selection().patch.root_proposal_ids[0] : choices.length === 1 ? choices[0].proof_proposal_id : null);
    $("graph-pane").scrollTop = 0;
    if (!selection()) status("No next qualified patch. Inspect held or historical groups in the queue.");
  } catch (error) {
    reportError(error);
  } finally {
    busy(false);
  }
}
async function inspectHeldChoices() {
  const filter = $("show-held-choices");
  if (!filter.checked) {
    if (state.heldScan) {
      state.heldScan.cancelled = true;
      status("Scan cancelled for display; the current decision is unchanged.");
      controls();
    }
    if (state.workspace) renderQueue();
    return;
  }
  if (state.busy || state.pending || !state.workspace) { filter.checked = false; return; }
  const revision = state.workspace.queue.revision_sha256;
  if (state.heldSummary?.revision_sha256 === revision) { renderQueue(); controls(); return; }
  const scan = {revision, cancelled: false};
  state.heldScan = scan;
  busy(true);
  status("Checking held source choices; this may take a minute. Your current patch is unchanged.");
  try {
    const value = await request("workspace", {
      patch_id: selection()?.patch.id ?? null, inspect_held_choices: true
    });
    if (scan.cancelled) return;
    const summary = value.workspace.queue.held_choice_summary;
    if (!summary || summary.revision_sha256 !== scan.revision ||
        value.workspace.queue.revision_sha256 !== scan.revision) {
      filter.checked = false;
      status("The board changed during the scan. Refresh explicitly before checking again.", true);
      return;
    }
    state.heldSummary = summary;
    renderQueue();
    status(summary.available + " held groups have source choices; each still requires explicit review.");
  } catch (error) {
    filter.checked = false;
    if (!scan.cancelled) reportError(error);
  } finally {
    state.heldScan = null;
    busy(false);
  }
}
async function prepare() {
  if (state.busy || state.completed || !readyToPrepare() || (state.plan && !(held()?.supported && state.editing))) return;
  const canonical = $("predicate").value.trim() || null;
  if (held()?.supported && !canonical) return;
  const view = selection();
  const input = { ingestion_run_id: view.ingestion_run_id, patch_id: view.patch.id,
    proof_proposal_id: state.proofId, expected_revision_sha256: view.revision_sha256,
    reviewer: state.reviewer, reviewed_at: state.original?.request.reviewed_at || new Date().toISOString(), canonical_predicate: canonical };
  if (held()?.supported) {
    const decision=heldDecision(); if (!decision) return;
    input.held_choice={packet_sha256:held().packet_sha256,decision};
    if ($("held-mode")?.value === "pending_identity")
      input.held_choice.pending_subject_proposal_id=$("held-pending").value;
  }
  busy(true);
  try {
    const plan = await request("plan", input);
    if (plan.request.proof_proposal_id !== input.proof_proposal_id || plan.request.patch_id !== input.patch_id ||
        plan.request.expected_revision_sha256 !== input.expected_revision_sha256) throw new Error("Prepared plan does not match the selected proof.");
    if (!state.original) state.original = plan;
    state.plan = plan; state.editing = false;
    renderGraph();
    status("Review the prepared graph and required operations. Approve this exact plan or reject the selected proof.");
  } catch (error) { reportError(error); }
  finally { busy(false); }
}
function openEdit() {
  if (!state.plan || state.busy) return;
  if (held()?.supported) {
    state.editing=true; $("predicate").value=state.plan.request.canonical_predicate;
    renderGraph(); controls(); status("Edit the explicit human choice and preview the new revision."); return;
  }
  if (!choice()?.edit_choices) return;
  state.editing = true;
  const fields = $("edit-fields");
  fields.replaceChildren();
  const allowed = choice().edit_choices;
  const existing = state.plan.request.edit;
  if (allowed.canonical_predicate_mapping) {
    const field = add(fields, "label", "Canonical classification (optional)");
    const input = add(field, "input");
    input.id = "edit-predicate";
    input.type = "text";
    input.value = existing?.clear_canonical_predicate ? "" : (existing?.canonical_predicate ?? state.original.request.canonical_predicate ?? "");
  }
  const labels = new Map();
  for (const entry of allowed.labels) {
    if (!labels.has(entry.proposal_id)) labels.set(entry.proposal_id, []);
    labels.get(entry.proposal_id).push(entry.name);
  }
  for (const [id, names] of labels) {
    const field = add(fields, "label", "Label · " + record(member(id)).name);
    const select = add(field, "select");
    select.dataset.labelProposal = id;
    const original = add(select, "option", "Keep original");
    original.value = "";
    for (const value of names) {
      const option = add(select, "option", value); option.value = value;
    }
    select.value = existing?.labels.find(entry => entry.proposal_id === id)?.name || "";
  }
  if (allowed.subject_connection) {
    const field = add(fields, "label", "", "check");
    const input = add(field, "input");
    input.id = "edit-connection";
    input.type = "checkbox";
    input.checked = Boolean(existing?.subject_connection?.present);
    const event = record(member(allowed.subject_connection.event_proposal_id)).name;
    const subject = record(member(allowed.subject_connection.subject_proposal_id)).name;
    add(field, "span", "Add optional source-bound participant: " + subject + " → " + event);
  }
  $("edit-reason").value = existing?.reason || "";
  status("Choose supported source-backed edits. Preview does not accept anything.");
  controls();
}
async function previewEdit() {
  if (state.busy || !state.editing || !state.original) return;
  const allowed = choice().edit_choices;
  const predicate = $("edit-predicate")?.value.trim();
  const reason = $("edit-reason").value.trim();
  if (!reason) return;
  const edit = {
    base_plan_revision_sha256: state.original.revision_sha256, reason,
    canonical_predicate: predicate && predicate !== state.original.request.canonical_predicate ? predicate : null,
    clear_canonical_predicate: allowed.canonical_predicate_mapping && !predicate && Boolean(state.original.request.canonical_predicate),
    labels: Array.from(document.querySelectorAll("select[data-label-proposal]"))
      .filter(select => select.value).map(select => ({proposal_id: select.dataset.labelProposal, name: select.value})),
    subject_connection: $("edit-connection")?.checked ? allowed.subject_connection : null,
    remove_proposal_ids: [],
  };
  busy(true);
  try {
    const plan = await request("edit", {original_plan: state.original, edit});
    if (plan.request.patch_id !== state.original.request.patch_id ||
        plan.request.proof_proposal_id !== state.original.request.proof_proposal_id ||
        plan.request.edit?.base_plan_revision_sha256 !== state.original.revision_sha256) {
      throw new Error("Revised plan does not match the original selected proof.");
    }
    state.plan = plan;
    state.editing = false;
    renderGraph();
    status("Revised plan prepared. Review the human edits and approve the exact shown revision.");
  } catch (error) { reportError(error); }
  finally { busy(false); }
}
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") return Object.fromEntries(
    Object.keys(value).sort().map(key => [key, canonical(value[key])]));
  return value;
}
function same(a, b) { return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b)); }
async function sendDecision() {
  if (state.busy || !state.pending) return;
  const payload = state.pending;
  busy(true);
  let committed = false;
  try {
    const receipt = await request("commit", payload.serialized);
    if (!receipt.receipt_sha256 || !same(receipt.commit_input, payload.decision) ||
        !same(receipt.review_request, payload.plan.request)) {
      throw new Error("Receipt did not match the frozen decision. Retry the exact request.");
    }
    committed = true;
    state.completed = true;
    state.pending = null;
    state.conflict = false;
    $("last-receipt").hidden = false;
    $("last-receipt").dataset.receipt = receipt.receipt_sha256;
    $("last-receipt").textContent = "Recorded " + label(receipt.commit_input.decision) + " · " +
      receipt.results.length + " operation(s) · receipt " + short(receipt.receipt_sha256);
    // No next decision is triggered. Only a durable matching receipt advances the view.
    status("Decision recorded. Loading the next review group…");
  } catch (error) {
    state.conflict = error.code === "review_conflict";
    status((error.message || "Decision response unavailable.") +
      (state.conflict ? " Review the new revision explicitly or retry this exact decision." :
        " The displayed intent is frozen; retry the exact decision."), true);
  } finally {
    busy(false);
  }
  if (committed) await loadWorkspace();
}
function decide(action) {
  if (state.busy || state.completed || state.pending || !state.plan || state.editing) return;
  const plan = state.plan;
  const reason = action === "reject" ? $("reject-reason").value.trim() : null;
  if (action === "reject" && !reason) return;
  const decision = {patch_id: plan.request.patch_id, proof_proposal_id: plan.request.proof_proposal_id,
    expected_board_revision_sha256: plan.request.expected_revision_sha256,
    expected_plan_revision_sha256: plan.revision_sha256, decision: action, reason};
  state.pending = {plan, decision, serialized: JSON.stringify({displayed_plan: plan, decision})};
  sendDecision();
}

$("show-held").addEventListener("change", () => { if (state.workspace) { renderQueue(); controls(); } });
$("show-held-choices").addEventListener("change", inspectHeldChoices);
$("refresh").addEventListener("click", () => loadWorkspace(state.completed ? null : selection()?.patch.id));
$("predicate").addEventListener("input", controls);
$("reject-reason").addEventListener("input", controls);
$("edit-reason").addEventListener("input", controls);
$("prepare").addEventListener("click", prepare);
$("edit-toggle").addEventListener("click", openEdit);
$("cancel-edit").addEventListener("click", () => { state.editing = false; controls(); });
$("cancel-held-edit").addEventListener("click", () => { state.editing=false; $("predicate").value=state.plan.request.canonical_predicate; renderGraph(); controls(); });
$("preview-edit").addEventListener("click", previewEdit);
$("approve").addEventListener("click", () => decide("approve"));
$("reject").addEventListener("click", () => decide("reject"));
$("retry").addEventListener("click", sendDecision);
loadWorkspace();
