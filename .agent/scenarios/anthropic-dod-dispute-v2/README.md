# December PDF intake regression

Use this scenario for current local PDF intake checks. Its separate lock covers the eight-page PDF already deposited by the user and selected for this regression in December 2026. The source URL records the deposited document's identity. The runner uses the local bytes.

Place a private copy of the locked PDF at the ignored path raw/fixtures/anthropic-dod-dispute-v2.pdf in the checkout being tested. Compare the copy to the exact digest in scenario.json. Keep the original deposit and both fixture locks intact.

Run the existing intake entry point with an explicit fresh, private state root.

    uv run kotekomi-agent test-ingest anthropic-dod-dispute-v2 --state-root "$fresh_state_root"

Use a distinct state root for every independent capture or parser comparison. The runner replaces prior state owned by the selected scenario under the given root.

The older anthropic-dod-dispute-v1 scenario remains the August historical regression. Its locked bytes are currently unavailable. Its suites and previous receipts retain that identity. December v2 covers deposited-source intake and exact lexical anchors. It does not inherit August query suites or replace the separately frozen semantic extraction evaluation.
