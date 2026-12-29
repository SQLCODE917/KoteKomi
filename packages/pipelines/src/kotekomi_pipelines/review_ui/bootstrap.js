"use strict";
const statusNode = document.getElementById("status");
const nonce = document.querySelector('meta[name="kotekomi-review-session"]').content;
fetch("/api/workspace", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "X-KoteKomi-Review-Session": nonce,
  },
  body: JSON.stringify({}),
}).then(async response => {
  if (!response.ok) throw new Error("Unable to verify the review workspace.");
  const payload = await response.json();
  const ready = payload.workspace.queue.patch_counts.ready || 0;
  statusNode.textContent = "Verified local workspace: " + ready + " ready patches.";
}).catch(() => {
  statusNode.textContent = "Unable to verify the local review workspace.";
});
