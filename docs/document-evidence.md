# Document evidence review

The retrieval and verification prompts now distinguish separate session times from intervals, explicit supplemental charges from unlabelled rates and copied descriptions from uncontested details. No hotel names or fixed page positions are part of the decision.

The document reader preserves row and column labels. A second view of the heading comes from the same page in the same visual request. Original documents and existing review versions remain unchanged. Existing excerpts receive structural checks at answer time.

The mock coverage in tests/test_document_job.py and tests/test_knowledge_answers.py exercises the extraction and decision contracts, including real opening intervals, disputed names, independent prices and incomplete evidence. Confidence thresholds, the independent verification stage, source isolation and the single retry limit remain in force.

This is an implementation review. Deployment scope is the Sandbox agent.
