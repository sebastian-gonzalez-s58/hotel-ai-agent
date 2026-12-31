# Document evidence review

The retrieval and verification prompts now distinguish separate session times from intervals, explicit supplemental charges from unlabelled rates and copied descriptions from uncontested details. No hotel names or fixed page positions are part of the decision.

The document reader keeps parallel lists separate. If a table is incomplete, it can request one independent transcription of the structured facts on that page. It rejects a recovery that would lose previously detected quantities or entire list entries and keeps staff warnings. New extraction requires a new revision of a document.

The answer checks cover repeated heading labels, private group ranges and adjacent supplements. Follow-up questions use earlier service headings as a cross-check while a newly named service can replace the prior one. The model still receives competing sources and must verify citations.

The mock coverage in tests/test_document_job.py and tests/test_knowledge_answers.py exercises the extraction and decision contracts, including real opening intervals, disputed names, independent prices and incomplete evidence. Confidence thresholds, the independent verification stage, source isolation and the single retry limit remain in force.

This is an implementation review. Deployment scope is the Sandbox agent.
