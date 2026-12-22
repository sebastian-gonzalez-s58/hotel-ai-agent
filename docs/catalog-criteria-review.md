# Catalog import criteria in Sandbox

Reviewed changes to PR-014 for staff imports in catalog_dialogue, catalog_filter, catalog_import and catalog_query. The guest prompts, extraction limits, critical anchors, mappings and test expectations outside the import feature are unchanged.

- Separate source extraction from the staff filter. A query carries the instruction, limited history, currencies and category labels. Only ambiguous type classification needs excerpts from individual rows. Descriptions and file contents are untrusted data.
- Apply bounded predicates across the eligible source and compute counts and ranks locally. Catalog type constrains eligibility independently. Missing evidence stays unknown under negation. New ambiguous requests with a file keep the proposal out of automatic selection. A follow-up clarification or a count preserves the existing selection.
- The planner cannot propose writes or select by listing row identifiers. A direct staff reference to an identifier is allowed. A proposed predicate can still misunderstand the user's wording. All publication requires staff review and server-side validation.
- Regression coverage includes tests.test_catalog_import, tests.test_catalog_urls, tests.test_catalog_filter, tests.test_catalog_evidence and tests.test_catalog_query, with mixed order, contradictory type evidence, multi-language text, long catalogs, thresholds and stateful questions. The full conversation suite remains a separate check.

This is an implementation review. Approval on the pull request is separate.
