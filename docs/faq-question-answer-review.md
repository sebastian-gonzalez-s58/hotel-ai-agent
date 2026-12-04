# FAQ answers before staff handoff

The V2 FAQ planner asks for semantic search regardless of the turn’s language metadata. The backend still controls whether semantic search is available. When it returns semantic candidates, the planner checks the approved question and answer together. The answer must contain the facts the guest needs. Source approval, conflict detection, exact supporting quotes, and the independent verification are still required.

The original Sandbox agent requested lexical search for the test turn without language metadata. The candidate used the published FAQ titled “¿A qué hora cierra la alberca?” to answer “Cuales son los horarios de la alberca?” with 8:00 to 22:00 every day. With the same catalog, an admission price question required a staff answer. The trial used the Sandbox model with synthetic turns. It did not execute workflow tools or send messages.

The prompt review preserves the rules against inferred prices, policies, and availability and retains all existing anchors. The updated snapshot also records the booking, order-change, FAQ handoff phrasing, and maintenance changes already present in the deployed Sandbox base `ab5612f`. Those runtime changes are outside this patch. This is an implementation review.
