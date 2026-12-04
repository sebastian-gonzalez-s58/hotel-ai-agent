# FAQ ranking and catalog size

Spring Boot ranks the approved FAQ sources using words in both the stored question and answer. Ranking only affects order. The semantic selector and independent verifier can see every source under the request's character budget, including sources ranked last or written in another language.

The prompt changes make that distinction explicit and retain the existing review requirements. A request that cannot include the whole approved set still goes to staff. The count cutoff of 64 has been removed from both services.

The Sandbox model used the published-shape fixture of 100 fictional FAQs to answer the pool schedule in Spanish. It declined the pool and spa cases with a contradiction added at position 100 in another language. The first English pool-hours verification declined to answer. A repeat with the same catalog passed. These tests called the agent without executing workflow tools.
