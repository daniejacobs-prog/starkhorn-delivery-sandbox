# Humaniser audit rules (merged rule set)

Purpose: one audit rule set for Daniel's drafts. It combines Daniel's own absolute rules with the word tiers and structural patterns from conorbronsdon/avoid-ai-writing (MIT licence, v3.39.0, read 22 November 2026). Daniel's rules always win where the two clash.

Use as a detector. Report findings, then Daniel or the drafting skill edits. Do not auto-rewrite, because rewrite passes flatten voice.

Evidence status: Daniel's rules are fact (his instruction). The imported tiers are inherited from the source repo, whose own documentation says the "more common in AI text" ratios are not measured and that flags are signals, not proof. Treat a hit as a prompt to look.

## 1. Daniel's rules (override everything below)

| Check | Rule | Severity |
|---|---|---|
| Em dash | Zero. The source repo allows one per 1,000 words; that allowance is removed. Applies to dash-led asides and list-item dash separators too. | P0 |
| Spelling | British English. Flag -ize endings (organize, prioritize, utilize), color, favor, program (non-software), center, license (noun), analyze, behavior. | P0 |
| Currency | GBP unless the source says otherwise. | P0 |
| "Helpdesk" | One word everywhere, including slugs and keywords. | P0 |
| Byline | Daniel J. Jacobs. Never Starkhorn or a company voice. | P0 |
| Voice | First person singular. No "we" in a company voice. | P0 |
| Invented facts | Any number, source, client, benchmark, cost or timeline not traceable to supplied evidence. | P0 |
| Emojis | None in advisory output. | P0 |
| Existing banned list | Throat-clearing openers; furthermore, moreover, additionally, notably; it is important to note, in order to, leverage, robust; pivotal, landscape, transformative, testament, groundbreaking; innovative, world-class, boasts, vibrant; at its core, the real question is, fundamentally; let's dive in; stacked hedges; sycophancy; upbeat generic endings. | P0 |

## 2. Imported word and phrase lists

### 2.1 P0: flag every match (Tier 1A, new additions beyond Daniel's list)

delve, tapestry, realm, paradigm, embark, beacon (metaphor), underscores, meticulous, seamless, game-changer, hit differently, watershed moment, the future looks bright, only time will tell, nestled, thriving, showcasing, deep dive, unpack, bustling, intricate, intricacies, complexities, ever-evolving, enduring, daunting, holistic, actionable, impactful, learnings, best practices, synergy, interplay, keen (intensifier), genuinely or genuine (intensifier), symphony, embrace (metaphor), load-bearing (metaphor), cutting-edge, comprehensive.

Domain exemption: none. If a literal sense is needed (for example "comprehensive insurance"), Daniel overrides at review.

Note: "thought leader" and "thought leadership" are flagged only as a self-descriptor or filler, not when naming the content category.

### 2.2 P1: clarity edits (Tier 1B)

utilize, due to the fact that, serves as, features (verb), presents (inflated), commence, ascertain, endeavor.

### 2.3 P1: flag when two or more appear in one paragraph (Tier 2)

harness, navigate, foster, elevate, unleash, streamline, empower, bolster, spearhead, resonate, revolutionize, facilitate, underpin, nuanced, crucial, multifaceted, ecosystem (metaphor), myriad, plethora, encompass, catalyze, reimagine, galvanize, augment, cultivate, illuminate, elucidate, juxtapose, cornerstone, paramount, poised to, burgeoning, nascent, quintessential, overarching, quietly, deeply (significance collocations).

Domain exemption: "transformation" and "transform" are allowed where they name a defined programme (for example "the ERP transformation programme"). Flag them as inflation otherwise.

### 2.4 P2: flag on density only (Tier 3)

significant, effective, dynamic, scalable, compelling, unprecedented, exceptional, remarkable, sophisticated, instrumental, state-of-the-art, best-in-class. Threshold: the same word used at least max(3, 3% of word count) times.

Phrases flagged at two or more uses: the integration of, the intersection of, long-term sustainability, user engagement, emerging space.

Dropped as crypto-specific: decentralized compute, reward emissions, tokenized incentive structures, community-driven.

### 2.5 P0: transitions and stock phrases

When it comes to; at the end of the day; in today's [X]; in an era where; that said; that being said; in conclusion; in summary; to summarise; it's worth noting; here's what's interesting; here's what caught my eye; here's what stood out; in terms of; the reality is that; the truth is; make no mistake; this matters because (with no consequence named); interestingly; surprisingly; importantly; undoubtedly; without a doubt; Whether you're [X] or [Y]; Imagine a world where; Picture a future in which.

### 2.6 P0: chatbot and sycophancy

Certainly; Absolutely; Great question; Excellent point; You're absolutely right; I hope this helps; Feel free to reach out; Let me know if you need anything else; As of my last update; I don't have access to real-time data; To answer your question; cold-outreach flattery ("I'd value your take", "I'd love your perspective", "Curious to hear your thoughts").

### 2.7 P1: hollow intensifiers and vague endorsement

truly, quite frankly, to be honest, let's be clear, actually (when only emphatic), real (as in "a real improvement"), worth reading, worth a look, worth exploring, worth your time.

### 2.8 P1: narrated candour and performed insight

I want to be upfront; to be fully transparent; rather than bury this; I could have left this out; being honest about the limitations; sit with that; that's not nothing; the punchline is; that's the whole point; the only metric that matters; that's the part nobody mentions; turns out; the real story was; X is dead, long live X.

### 2.9 P1: lingering attention and stock reaction

I can't stop thinking about this; still thinking about this one; the line I keep coming back to; rattling around in my head; what surprised me most; what struck me was; I was fascinated to discover; the most interesting part.

Daniel exemption (LinkedIn, newsletter, book work only): a reaction is allowed if the next sentence gives the specific reason. Flag only when no reason follows.

### 2.10 P1: infomercial hooks, fake-casual props, social closers

The catch? The kicker? The best part? The result? Plot twist. Honestly? Real talk. Look,; stage directions (*checks notes*, *chef's kiss*, *mic drop*); wink asides ("(yes, really)", "(no, seriously)"); label openers (hot take, fun fact, pro tip, PSA, unpopular opinion); verdict closers (wild, insane); because of course it does; save this for later; bookmark this; don't sleep on this; thank me later; this one's a must-read; Enter [Product]; Meet [Product], your new favourite; Say hello to; Think X meets Y.

Daniel exemption (LinkedIn, newsletter, book work only): his own dry one-liners and parenthetical asides are allowed. The test is whether the aside carries information or a joke that belongs to him, not whether it is parenthetical.

### 2.11 P1: vague attribution and authority

Experts believe; studies show; research suggests; industry leaders agree; analysts agree; independent testing confirms. These also breach the "every claim sourced" rule: name the source or delete the claim.

### 2.12 P1: dramatised contrast and novelty inflation

while everyone else was still debating; while the industry wrote thinkpieces; the call most leaders won't make; a concept nobody's naming; a failure mode nobody talks about; the insight everyone's missing; what nobody tells you about; he introduced a term; she coined the phrase.

### 2.13 P2: formulaic and boilerplate

Section headers that are labels only (Overview, Key Points, Summary, Conclusion, Introduction); numbered inflation ("Three key takeaways", "Five things to know") where the count is not real; generic conclusions (one thing is certain, as we move forward); future-narrative closers (could become the defining trend of the coming decade); aphorism formulas (X is the language of Y; X is the currency of Z; the architecture of trust); formulaic challenges (despite challenges, continues to thrive); dev-blog boilerplate (it just works, zero config, sane defaults, batteries included).

### 2.14 P0: leaks to strip

Unfilled placeholders ([Your Name], [INSERT SOURCE URL], 2025-XX-XX); citation markup (citeturn, contentReference, oai_citation); AI-tool URL parameters (utm_source=chatgpt.com, utm_source=openai, utm_source=claude.ai, utm_source=perplexity.ai, referrer=grok.com).

### 2.15 P1: hashtags

Flag at six or more on a short post, and as a soft flag at five or more on LinkedIn. Daniel to confirm his own norm.

## 3. Imported structural checks

| Pattern | What to flag | Severity | Daniel adjustment |
|---|---|---|---|
| Negative parallelism ("It's not X, it's Y"), tailing negation, negation chains | A negation corrected by a positive claim | P1 | Maximum one per piece. |
| Compulsive rule of three | Ornamental triads where fewer or more real items exist | P1 | Keep only where three real items exist. |
| Bold overuse | More than one bolded phrase per major section | P2 | Does not apply to table headers or the "so what" line. |
| Excess bullets | Bullet sections whose content is prose reasoning | P1 | Aligns with his rule: bullets for parallel items only. |
| Copula avoidance | "serves as", "features", "boasts", "presents", "represents" replacing "is" or "has" | P1 | Overlaps existing "boasts" ban. |
| Colon into a triple | A colon introducing exactly three items | P2 | Check the items are real. |
| Same-opener runs | Three or more consecutive sentences with the same opening word or skeleton | P1 | None. |
| Stacked rhetorical questions; rhetorical question openers | Questions that stall before the point | P1 | "The deliberately naive question" is allowed in LinkedIn and newsletter work, once per piece. |
| False concession | "While X is impressive, Y remains a challenge" | P1 | None. |
| Repeated empty concessions | "Not always. Not perfectly." | P2 | None. |
| Manufactured punchlines, staccato drama | Three or more same-shape fragments built for drama | P1 | Single fragments that earn their place are allowed in LinkedIn and newsletter work. |
| Stranded auxiliary contrast | "The tool died; the data didn't." | P2 | None. |
| Self-labelling significance | "That's the contrarian one", "the real story" | P1 | None. |
| Significance inflation | Routine events called historic or a watershed | P0 | None. |
| Consequence-free explanation | "This matters because" with no consequence | P0 | Daniel's "so what" rule makes this a hard fail in advisory output. |
| Vague attribution; vague third-party validation; notability name-dropping | Unnamed experts, benchmarks or stacked prestigious names | P0 | Fails the "traceable source" rule. |
| Speculative gap-filling | Guesses stated as background facts | P0 | Fails the "label evidence" rule. |
| False agency; agentless passives | An accountable actor hidden behind an abstraction | P1 | Matches his "name the actor and the action" rule. |
| Synonym cycling | Rotating labels for one referent | P2 | Prefer the clearest term, repeated. |
| Invented labels | Coined terms never defined ("the supervision paradox") | P1 | Allowed only if defined in the same piece. |
| Historical analogy stacking | A list of past technologies standing in for an argument | P2 | None. |
| Superficial -ing analyses | Participial strings adding vague significance | P2 | None. |
| Missing bridge sentences; paragraph-reshuffle test | Paragraphs that could be reordered unnoticed | P1 | Matches his pyramid structure rule. |
| Treadmill effect | Paragraphs that restate the premise | P1 | Matches "say each thing once". |
| Formulaic openings | Broad throat-clearing before the point | P0 | Matches "lead with the answer". |
| Generic or hedge-stacked prediction | "could potentially", "may eventually" | P0 | Matches "no stacked hedges". |
| Real/actual adjective inflation | "real on-chain utility", "genuine value" | P1 | None. |
| Transformation crutch | Repeated unexplained relabelling | P2 | None. |
| Title case headings | Where the document uses sentence case | P2 | None. |

## 4. Deliberately not imported

| Item | Reason |
|---|---|
| Rewrite mode and its two editing passes | Risks flattening voice. Detect only. |
| Em dash allowance of one per 1,000 words | Conflicts with Daniel's zero rule. |
| Rules that cut "Let's" and first-person framings | Daniel writes in first person singular and allows personality in LinkedIn, newsletter and book work. Only the specific phrases in 2.8 and 2.9 are kept. |
| "Suspiciously clean grammar", "over-polishing", "immaculate typography" | These push towards roughness. Daniel's standard is clean British English with earned fragments. |
| Curly quotes, uniform paragraph length, vocabulary diversity (type-token ratio) | Not reliable authorship evidence, and the source repo says so. |
| Crypto and tokenomics terms | Not relevant to his audience. |
| Context profiles and voice profiles (casual, blunt, warm and so on) | Daniel's register-by-context rules already cover this. |
| The detector's 0 to 100 score | Not calibrated to British English or his house style. |

## 5. Output format when running an audit

1. Verdict in one line: pass, pass with edits, or fail, with the count of P0 and P1 hits.
2. P0 table: quote, location, rule, suggested fix.
3. P1 and P2 table in the same format, grouped by pattern.
4. Items needing Daniel's judgement (exemptions in 2.1, 2.3, 2.9, 2.10).
5. Unverified claims: any number, source or case study without a traceable origin.

Do not rewrite the text unless Daniel asks. If asked, make minimal in-place edits only.

## 6. Provenance

Word tiers and structural categories adapted from https://github.com/conorbronsdon/avoid-ai-writing (MIT licence). Source version read: 3.39.0. Items were selected and adjusted for Daniel's rules; the source repo remains the reference for any pattern not listed here.

Open validation: run this rule set against three or four of Daniel's published pieces that he considers good. Any P0 or P1 hit on those pieces indicates a false positive, and the rule should be relaxed or exempted.
