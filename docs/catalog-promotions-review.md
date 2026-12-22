# Catalog promotion proposals in Sandbox

The PR-014 staff import prompt distinguishes a regular catalog price from a promotional price, percentage or fixed discount. The proposal preserves an explicit all-day schedule separately from missing conditions. The existing staff-only tool and publication restrictions remain in place. The agent produces proposals for staff review.

The implementation review compared five source files in the candidate. The changes cover structured file parsing, table mappings, dialogue context, import orchestration and offer validation. The manifest, anchors, synthetic inputs, guest prompts and gate policy are unchanged.

The offline regressions in `tests/test_catalog_import_promotions.py` exercise spreadsheet percentages, JSON amounts and schedules, CSV and TSV headers, duplicate codes across file orders, different sales channels and a saved mapping when a previously empty column starts carrying prices. The two-channel regression initially missed a saved mapping and the Spanish header test missed the start date. Both passed after matching optional columns per channel and normalizing headers. Word and chat scenarios use synthetic model replies. No live model evaluation or guest communication was performed for this review.

This records a Codex implementation review. Independent approval remains subject to the repository's review rules.
