# Guest promotions in Sandbox

The existing V2 scope classifier identifies hotel promotion questions, distinguishes today from right now and flags unsupported dates. The planner reads the authenticated hotel endpoint for those questions only. The backend supplies amounts, applicability and hotel-local schedules. Empty results and service failures have distinct replies. Guests can open eligible digital order or booking sessions via the standard service buttons.

The implementation review compared 131 documents in the generated proposal. All 62 classifier prompts included the same routing guidance. The corresponding 62 JSON schemas changed only by adding the required promotionQuery enum. Three downstream prompt captures gained the default NONE value. Four source snapshots matched the changed agent files. The manifest, anchors, synthetic inputs and CI gates were unchanged.

Offline tests in tests/test_guest_promotions.py use synthetic scope decisions and simulated endpoint data. They cover available services, active times, exclusions, button routing, unsupported dates, empty or failed lookups and ordinary FAQ routing. No live model or messaging calls were made. Semantic classification across languages still needs live evaluation. This records an implementation review. Independent approval remains subject to repository rules.
