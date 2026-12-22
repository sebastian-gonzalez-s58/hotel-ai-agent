# Catalog and spa promotion review

Applied the agent changes from b2d699f to 3544b77 on the shared Telware and Cristalino tree 9497abf. The only runtime overlap was v2_turn_planner.py. Its existing room-service draft continuity, location changes, cancellation behavior and tests remain in place. Purchase requests for physical products use a separate order catalog from reservable services. Existing digital orders and bookings still use their own sessions.

The offline comparison against the previous target includes 143 changed documents. All 62 scope prompts add promotions guidance, 62 schemas add promotionQuery, and three downstream captures include the default NONE. The remaining changes are 15 source snapshots and the guest order test input for store orders in Spanish and English. No anchors, manifest, gate rules or regression fixtures changed. Six image-related source snapshots were stale on Sandbox and were regenerated from the merged implementation. The six target-specific room-service scope contexts still differ from Sandbox.

The importer applies staff criteria, associates image references with source items and prepares approved images through the internal API. Catalog publication, prices, tenant storage and guest deliveries remain outside these offline checks. This records an implementation review only.
