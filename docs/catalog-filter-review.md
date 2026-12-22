# Mixed catalog review in Sandbox

The staff importer can separate physical goods and bookable services, keep a subset, exclude or restore items, and clear a filter. It retains the source rows for review. Item descriptions and explicit types can outweigh a misleading category. Ambiguous cases stay separate. A filter cannot change availability, infer a retirement policy or apply a pending group edit. Other criteria are grounded in proposal codes.

For guests, a separate web order offering enables instructions about the difference between buying goods, requesting food and making a booking. The link and amendment messages use store wording for non-room-service orders. Existing restaurant wording remains in the room-service branch.

The candidate has eight reviewed documents. These are five import sources, two guest routing/session sources and the guest session test. The shared test input affects the guard's full list of families (PR-001 through PR-014). The manifest, critical anchors and captured synthetic prompt outputs are unchanged.

Offline coverage includes `tests/test_catalog_filter.py` (pending questions, conflicting and missing rows, multilingual commands, dynamic sources, 500 rows, invalid codes and timeouts) and `tests/test_guest_order_sessions.py` (Spanish and English store order and amendment links). A local replay against the mixed proposal separated 33 appointments, 12 physical goods and one informational promotion. Fourteen synthetic missing rows were ignored. Model-dependent branches used simulated replies. Live semantic evaluation and independent review are pending. This record is a Codex implementation review.
