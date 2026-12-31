# Document-backed FAQ answers in Sandbox

The existing FAQ selector stays in place for SEMANTIC_V1. RAG_V1 uses the same complete FAQ set and a bounded set of document excerpts provided by the backend. Only the backend chooses the hotel's active sources. Staff can preview a draft through the isolated simulator.

The selector considers all supplied evidence, including contradictions. It returns exact quotes tied to source ordinals. The agent validates the excerpts, identities, version consistency, literal numbers and quotes. A separate model pass checks the whole answer for unsupported facts, ambiguity, current status, contradictory sources, language and missing conditions. An unverifiable answer is withheld. A successful reply is bound to the trigger, hotel, language, evidence and revision before the planner can render it.

The prompt review adds synthetic captures of selection and verification, two anchors, the document transcription and embedding sources, and tests for PR-006 and PR-007. Previous FAQ instructions and anchors remain in force. The offline tests use synthetic text and model receipts. They validate orchestration, failure handling, and the simulator's separation from conversation tools. Live retrieval quality against hotel PDFs must be checked separately through the simulator.
