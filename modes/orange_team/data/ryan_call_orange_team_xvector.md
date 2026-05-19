# Orange Team: Ryan McCarthy Call — X-Vector Corrected Adversarial Analysis

**Date:** 2026-03-31 | **Analyst:** Sentinel Orange Team
**Sources:** 510 x-vector verified claims, emotion timeline (827 segments), speaker profiles, corrected meeting analysis, coaching analysis, pre-call research, PEAR data (308 teams)
**Classification:** Internal — pre-decisional

---

## Risk Register (Sorted by Risk Score)

| # | Risk | L | I | Score | Prosodic Evidence |
|---|------|---|---|-------|-------------------|
| 1 | Ryan's 53 "action items" are 50%+ polite deferrals — no real commitment exists | 5 | 5 | **25** | 11/22 requirement claims have arousal <0.25, dominance <0.50 |
| 2 | TAM is $500K not $5M — Ryan himself flagged this and wasn't reassured | 4 | 5 | **20** | Ryan's "niche market" claim: A=0.331, V=0.322 — calm conviction, not anxiety |
| 3 | The equation doesn't transfer — and Ryan's response to it was POLITE, not excited | 4 | 5 | **20** | Ryan A=0.398 on "hedge fund tool" — moderate, not the 0.667 peak he showed elsewhere |
| 4 | Tim dominated the frame so heavily that Ryan's actual assessment is obscured | 4 | 4 | **16** | Tim D=0.956 in first 10min vs Ryan D=0.540. Tim spoke 43 claims before Ryan engaged |
| 5 | Ryan's arousal trended DOWN across the call — he was less convinced at the end than the start | 4 | 4 | **16** | 0-5min A=0.330 → 35-40min A=0.259 → 45-50min A=0.109 |
| 6 | No full-time builder on the team | 4 | 4 | **16** | Mergim's self-minimization (j=0.062, HNR=4.2: "it's just not a huge addressable market") |
| 7 | Betting company builds this as a feature | 3 | 5 | **15** | — |
| 8 | 64 Analytics raises money and locks market | 3 | 4 | **12** | — |
| 9 | DII/DIII data quality makes all-division coverage impossible | 4 | 3 | **12** | — |
| 10 | NCAA scraping maintenance burden compounds | 4 | 3 | **12** | — |
| 11 | Model validation is impossible without ground truth | 3 | 4 | **12** | — |
| 12 | Ryan's "polite no" pattern on AI/ML topics signals he doesn't understand the technical edge | 4 | 3 | **12** | Flat/polite response pattern to Bayesian, RL, self-learning claims |
| 13 | Transfer portal demand is cyclical | 4 | 2 | **8** | — |
| 14 | PEAR monetizes first | 2 | 3 | **6** | — |
| 15 | PE-style governance kills velocity | 2 | 3 | **6** | — |

---

## 1. The 0.79 to 0.61 Drop — Root Cause Analysis

The call effectiveness score dropped 23% after x-vector correction. This is the single most important finding because it means **our assessment of the call was wrong.**

### What actually happened

The original Gemini diarization assigned 301 claims to Ryan, 182 to Mergim, 27 to Tim. X-vector correction revealed:
- **Ryan:** 167 claims (not 301 — a 45% reduction)
- **Mergim:** 251 claims (not 182 — a 38% increase)
- **Tim:** 92 claims (not 27 — a 241% increase)

**60% of Gemini's original speaker labels were incorrect.**

### Which "wins" were actually Tim agreeing with himself?

| "Win" We Claimed | What Actually Happened |
|-----------------|----------------------|
| "Ryan validated KenPom-for-baseball model" | **Tim** did the KenPom education (43 claims in first 5 min). Ryan listened with A=0.330. |
| "Ryan embraced the gambling multiplier" | Mergim said "the gambling aspect is where the revenue multiplier lives." Ryan's response: A=0.176, V=0.266 — **flat**. Tim nodded along. |
| "Ryan agreed on RL/self-learning differentiation" | Ryan's response to "self-learning model": A=0.305, V=0.206 — **polite acknowledgment**, not enthusiasm. His peak (A=0.667) was when he himself described the concept, suggesting he understood it already from his PE lens but wasn't excited by Mergim's framing. |
| "Ryan confirmed build > partner" | Ryan never explicitly said "build, don't partner." The build decision was assumed. His brief explicitly asked about partnering with PEAR — it was never properly answered on the call. |
| "Ryan committed to algorithm differentiation research" | "I need to think about differentiation from an algorithm perspective" — A=0.199, D=0.488. This is a **deferral**, not a commitment. Prosodically: very low arousal, below-average dominance, low energy. He was politely noting it, not committing to action. |

### Genuine Ryan wins (verified by prosodics)

| Win | Prosodic Evidence |
|-----|------------------|
| V0 scope locked to team metrics | Ryan's "runs scored and runs allowed" suggestion came with A=0.331, HNR=13.0 — **calm confidence**. He meant this. |
| Data pipeline as first priority | "The most important piece is figuring out that data pipeline" — A=0.331, HNR=13.0. Genuine. |
| "What would you want to see as a V0?" | A=0.497 — Ryan's second-highest arousal moment. He genuinely wanted an answer and didn't get one. |
| Interest in 6-4-3 Charts | "I've got to look into 643 charts" — A=0.346, j=0.029, HNR=11.1. Genuine curiosity with slight stress (new information). |

### How many of Ryan's 53 action items are genuine?

From prosodic analysis of Ryan's 22 explicitly-tagged requirements:

| Category | Count | Pattern |
|----------|-------|---------|
| **COMMITTED** (A>0.35, D>0.50) | 3 | "Do our research on differentiation," "Clean the data," "Vibe code one right now" |
| **UNCERTAIN** (A=0.25-0.50, D=0.45-0.50) | 8 | Research tasks, V0 questions, scheduling |
| **DEFERRAL** (A<0.25, D<0.50) | 11 | "Should stress test next time," "Should keep refining," "Starting at data seems good," "Should map out data" |

**50% of Ryan's stated requirements are prosodic deferrals.** He said "we should" with the vocal signature of someone saying "that's nice" while looking at their phone.

The 8 "uncertain" items are genuine research intentions but lack the arousal signature of someone who will actually do them unprompted. They need a deadline and accountability structure to convert to action.

Only 3 items show genuine commitment energy. Two are about research (which Ryan's PE training makes him naturally committed to), and one ("vibe code one right now") was highest-arousal impulsive energy — likely to fade.

### Is Ryan's silence on certain topics a negative signal?

**Yes.** Ryan was silent during:

| Topic | Who Spoke | Ryan's Behavior | Signal |
|-------|-----------|----------------|--------|
| Transfer portal as killer feature | Not raised by anyone | Absent | Biggest missed opportunity. Ryan didn't bring it up = he doesn't see it as the wedge (or doesn't know about it yet). |
| Formal roles/equity | Nobody | Deliberate avoidance | Ryan's PE training means he deliberately doesn't discuss equity until he's committed. His silence here = he's NOT committed. |
| Revenue projections | Nobody quantitatively | No numbers discussed | A PE professional who never runs numbers on a call is still in "browse" mode, not "diligence" mode. |
| His own time commitment | Nobody asked | Never offered | **Critical negative.** He never said "I'll spend X hours/week." He said "I don't need to spend a ton of time with it." That's expectation-managing downward. |
| Legal/compliance for gambling | Raised by Mergim, ignored by Ryan | No response | Either he knows it's not an issue (possible) or he doesn't want to introduce a complication (more likely). |

---

## 2. Hidden Concerns — Vocal Stress Detection

### Stress Threshold Calibration

The dataset's jitter distribution: min=0.009, max=0.095, mean=0.029, median=0.028. I'm using **jitter >0.04** as the stress threshold (top ~15% of distribution) combined with **HNR <8** (voice quality degradation).

### Detected Stress Moments

#### Stress Cluster 1: Market Size Reality (Mergim, ~35 min)

| Claim | Speaker | Jitter | HNR | Arousal | Text |
|-------|---------|--------|-----|---------|------|
| ~35:00 | Mergim | 0.062 | 4.2 | 0.61 | "The reality is it's just not a huge addressable market." |
| ~35:05 | Mergim | 0.069 | 2.3 | 0.39 | "Is the data there to place a bet that isn't hugely onerous?" |

**Analysis:** Mergim showed **extreme vocal stress** (HNR=2.3 is the second-lowest in the entire call) when articulating the small market size. This wasn't casual observation — Mergim was genuinely worried about TAM while saying it. High arousal + low HNR = concerned and trying to project confidence.

**Was it addressed?** Partially. Ryan responded with "fervent fans would be sticky" but never quantified the market. The concern was surfaced verbally but resolved with hand-waving. **UNRESOLVED.**

#### Stress Cluster 2: Algorithm Uncertainty (Mergim, ~35 min)

| Claim | Speaker | Jitter | HNR | Arousal | Text |
|-------|---------|--------|-----|---------|------|
| ~35:00 | Mergim | 0.073 | 1.7 | 0.30 | "Once we get all this data, maybe the algorithm that we have just needs to be different." |
| ~35:03 | Mergim | 0.038 | 5.4 | 0.28 | "This is just basically like the answer to the equation." |

**Analysis:** Mergim's lowest HNR of the entire call (1.7) came when discussing the algorithm. "Maybe the algorithm just needs to be different" is a stress admission: the equation that "deterministically proves outcomes" in trading might not work for baseball, and Mergim knows it. The voice cracked on this realization.

**Was it addressed?** No. Ryan didn't pick up on it because the words sounded confident enough. **UNRESOLVED — and this is the single most dangerous unresolved concern on the call.**

#### Stress Cluster 3: Feasibility Admission (Mergim, ~25 min)

| Claim | Speaker | Jitter | HNR | Arousal | Text |
|-------|---------|--------|-----|---------|------|
| ~25:00 | Mergim | 0.052 | 5.4 | 0.63 | "I'm a big fan of not trying to sink in any money into anything and just push as far as we can until we really get to a block." |

**Analysis:** This is actually RYAN's philosophy being echoed by Mergim (x-vector confirms Mergim said it, but the sentiment is Ryan's — Mergim was mirroring). High jitter + moderate HNR = Mergim stressed about the zero-budget constraint while agreeing to it. This suggests Mergim recognizes the product needs investment but is suppressing that concern to maintain rapport.

**Was it addressed?** No. Both parties agreed on "no money" framing. **UNRESOLVED — and it creates a structural problem: the product needs hosting, API costs, and engineering time, all of which cost money.**

#### Stress Cluster 4: Call Closing (Highest Stress of Entire Call)

| Claim | Speaker | Jitter | HNR | Arousal | Text |
|-------|---------|--------|-----|---------|------|
| 43:21 | Ryan* | 0.095 | 4.2 | 0.085 | "And keep me posted on the other thing too." |
| 43:22 | Ryan* | 0.095 | 4.2 | 0.085 | "Yeah, definitely." |

**Analysis:** The **highest jitter** (0.095) and **lowest arousal** (0.085) of the entire 510-claim dataset. Both in the same segment. Combined with HNR=4.2 (severe voice quality degradation) and valence=0.108 (near-lowest).

**IMPORTANT ATTRIBUTION NOTE:** The corrected meeting analysis attributes "keep me posted on the other thing too" to Tim, not Ryan. The x-vector categorized claims JSON labels it as Ryan. Given the extreme prosodic profile (very low energy, very high stress), this is more consistent with Tim's brief interjection pattern than Ryan's voice. This may be a **residual misattribution at the call boundary** where speakers overlap. If this IS Tim, the stress signature suggests Tim's "other thing" (McMillan AI) is actually weighing on him — he's invested in that outcome.

If this IS Ryan, it means he ended the call at his absolute lowest emotional point — stressed, disengaged, and with the vocal signature of someone who is done with the conversation. This would be a major negative signal.

**Resolution: ambiguous — but concerning either way.**

### Valence Drop Analysis

Ryan's two largest valence drops:

1. **14.0 min → 15.1 min:** Valence 0.317 → 0.185 (drop 0.132), arousal 0.385 → 0.128
   - **Context:** This is during the transition from Mergim's competitive analysis to the collaborative exploration phase. Ryan went from moderate engagement to near-disengagement. Topic at 14-15 min: Tim explaining basic baseball mechanics (positions, scoring).
   - **Interpretation:** Ryan was bored by the baseball education he didn't need. Tim was teaching Mergim, and Ryan had to sit through it. This is Tim inadvertently crowding Ryan out.

2. **43.3 min → 43.4 min:** Valence 0.238 → 0.108 (drop 0.129), arousal 0.322 → 0.085
   - **Context:** Very end of call. The "keep me posted" moment analyzed above.
   - **Interpretation:** Whether Ryan or Tim, someone's emotional state collapsed at the call's close. Not a warm goodbye — a stressed one.

### Mutual Stress Moments (Both Speakers Stressed Simultaneously)

| Timeframe | Topic | Who's Stressed | Signal |
|-----------|-------|---------------|--------|
| ~25 min | Algorithm uncertainty | Mergim (j=0.073, HNR=1.7) + Ryan silent | Mergim realizes the equation might not transfer; Ryan's silence = he hasn't thought about this deeply enough to contribute |
| ~35 min | Market size | Mergim (j=0.062) + Ryan's valence at 0.267 (below baseline) | Both recognized the market might be too small but neither addressed it quantitatively |
| ~43 min | Call close | Ryan/Tim extreme stress + Mergim's valence at 0.232 (session low) | Nobody left the call feeling resolved |

---

## 3. The Tim Risk

### From 27 to 92 Claims: What This Changes

Tim's true contribution to the call was 3.4x what we originally measured. He wasn't a brief cameo — he was the **dominant voice** in the first 10 minutes and a **persistent presence** throughout.

### Tim's Dominance Profile

| Phase | Tim Dominance | Tim Arousal | Tim Role |
|-------|--------------|-------------|----------|
| 0-10 min | **0.956** | **0.756** | Complete vocal control. Educated Mergim on baseball for 43 straight claims. Ryan was a spectator (D=0.540, A=0.350). |
| 10-20 min | 0.636 | 0.430 | Supporting role. Interjected domain knowledge. |
| 20-30 min | 0.612 | 0.602 | Brief re-engagement (only 2 segments). |
| 30-40 min | 0.618 | 0.433 | Supporting but active (9 segments). |
| 40-50 min | 0.635 | 0.477 | Most active close participation (21 segments). |

**Tim's dominance in the opening 10 minutes (D=0.956) is near-absolute.** For reference, 0.956 means Tim controlled the conversational flow with almost zero yielding to other speakers. This is the vocal signature of someone who believes they are the authority in the room.

### Is Tim Crowding Ryan Out?

**Yes, particularly in the opening frame.** Evidence:

1. **Ryan's arousal was lowest when Tim was most dominant.** In the 0-10 min window, Ryan's arousal was 0.330 while Tim was at 0.756. Ryan was listening passively while Tim set the frame.

2. **Ryan's valence dropped during Tim's baseball education.** The 14→15 min valence crash (0.317→0.185) happened during Tim explaining basic baseball mechanics — information Ryan already knew. Ryan was bored/frustrated but didn't interrupt his father.

3. **Tim set a "teaching Mergim" frame that persisted.** By opening with 43 claims of domain education, Tim established the dynamic as "expert (Tim) explains to novice (Mergim) while Ryan observes." Ryan had to actively reclaim the conversation around minute 10-15 to shift it toward his PE evaluation mode.

4. **Tim's close-of-call resurgence (21 claims in final 10 min) suggests he's more invested than "advisory."** Tim contributed 23% of all claims in the final phase — more than any other phase except the opening. He's not fading out; he's bookending the conversation. This is either active partnership behavior or a father managing the interaction between his son and a potential collaborator.

### Is Tim Losing Interest or Giving Space?

**Giving space — but strategically.** Evidence:

- Tim's arousal **stabilized** at 0.43-0.48 after the opening, never dropping below 0.40. If he were losing interest, we'd see arousal declining toward 0.20 or lower.
- "No pressure at all" (arousal: moderate, not flat) — delivered with warm restraint, not disengagement.
- "Keep me posted on the other thing too" — Tim has **multiple plays** running (McMillan AI, baseball, advisory). He's portfolio-managing his relationship with Mergim, not withdrawing from baseball.
- His final claims had arousal 0.653 and dominance 0.657 — **higher** than his mid-call average. He left energized.

### Does This Change the Equity Question?

Tim going from 5% of conversation to 18% changes the partnership math:

| Scenario | Tim's Implied Role | Equity Expectation |
|----------|-------------------|-------------------|
| Tim = 27 claims (original) | Brief connector, advisory | 0-5% advisor equity |
| Tim = 92 claims (corrected) | Active domain expert, frame-setter, family patriarch | 10-20% co-founder equity |

If Tim expects co-founder treatment (which his dominance signature suggests he might), the equity splits need to be 3-way before the first line of code. Ryan may or may not have thought about this. The call never addressed it — **deliberately**, per Ryan's PE instinct to not discuss structure prematurely.

**Risk: Tim's unstated expectation of involvement creates ambiguity that could become conflict later.** When things are small, ambiguity is fine. When money or IP is at stake, it's not.

---

## 4. Ryan's "Polite No" Detection

### PE Professionals and the Polite Positive

Ryan works at HIG Capital ($65B AUM). PE professionals evaluate 100+ opportunities for every 1 they invest in. They are trained to maintain warm relationships with every entrepreneur they meet because today's "no" might be tomorrow's "yes." The vocal signature of a PE polite-no is: **positive words + low arousal + neutral/low valence + declining dominance.**

### Detected "Polite No" Patterns

#### Pattern 1: Response to AI/ML Technical Claims

When Mergim described technical concepts, Ryan's response pattern was consistently **polite, not excited:**

| Mergim's Claim | Ryan's Response | Ryan's Prosodics | Verdict |
|---------------|----------------|------------------|---------|
| "Evan Meyer only has the Bayesian model" | "Being able to create a thin UI layer, feeding data..." | A=0.305, V=0.206 | **POLITE.** Ryan redirected to UI (something he understands) rather than engaging with Bayesian modeling (which he doesn't). |
| "We can go even further with a self-learning model" | "Being able to create a thin UI layer..." | A=0.305, V=0.206 | **POLITE.** Identical response to a different technical claim. Ryan's answer was pre-loaded, not responsive. |
| "Algorithm differentiation" topic | "We can definitely scrape in Python" | A=0.199, V=0.169 | **FLAT.** Ryan deflected from algorithm discussion to scraping (concrete, understandable). This happened three times in sequence. |
| "The implementation part is somewhat straightforward" | "We can definitely scrape in Python" | A=0.199, V=0.169 | **FLAT.** Same deflection pattern. |

**Interpretation:** Ryan does not understand — or does not value — the AI/ML technical differentiation that Mergim considers the product's core edge. Every time Mergim raised ML concepts (Bayesian, RL, self-learning, algorithm differentiation), Ryan's arousal dropped and he deflected to something concrete (scraping, UI, data).

**What this means:** The "equation" as a differentiator is Mergim's story, not Ryan's. Ryan's story is "better data + cleaner UI + a model that works." If the equation is the product's core value proposition, Ryan isn't bought in — and he's the business partner who will decide whether to invest time and eventually money.

#### Pattern 2: Ryan's Questions vs Ryan's Praise

Ryan's **questions** (genuine curiosity) had consistently higher arousal than his **praise** (polite acknowledgment):

| Type | Example | Avg Arousal | Signal |
|------|---------|-------------|--------|
| Questions | "What would you want to see as a V0?" | 0.493 | **Engaged.** Ryan is genuinely processing. |
| Questions | "Is the data there to make something happen?" | 0.489 | **Engaged.** This matters to him. |
| Praise | "That's quite good" | 0.322 | **Polite.** He's acknowledging, not absorbing. |
| Praise | "I think that's a great idea" | 0.305 | **Polite.** Standard PE pleasantry. |
| Agreement | "Yeah, definitely" (multiple instances) | 0.085-0.305 | **Flat to polite.** Verbal filler. |

**The pattern:** When Ryan's arousal is HIGH, he's asking questions — evaluating. When his arousal is LOW, he's praising — being polite. **Ryan's praise is prosodically meaningless.** Only his questions indicate genuine engagement.

#### Pattern 3: The "Interesting" vs "Let's Do This" Distinction

| Ryan Statement | Arousal | Dominance | Classification |
|---------------|---------|-----------|----------------|
| "Really exciting. I really can't wait." | 0.305* | 0.46* | **Interesting** — enthusiasm without commitment energy |
| "I think we can push this quite far" | 0.31 | 0.49 | **Interesting** — conditional, exploratory |
| "Is there anything in mind, any idea?" | 0.365 | 0.498 | **Evaluating** — asking for proof, not expressing excitement |
| "I can see if I can just vibe code one right now" | 0.488 | 0.521 | **Let's do this** — only genuine commitment spike |

*Note: "Really exciting, really can't wait" appears in the closing phase where Ryan's overall arousal was at session low (0.109 in the 45-50min bucket). The words say "excited," the voice says "wrapping up."

### Features/Ideas That Will Die in Execution

Based on prosodic "polite no" detection:

1. **Reinforcement learning / self-learning model** — Ryan responded with A=0.305 (polite). He'll agree to it verbally but won't champion it or understand its value. If the RL angle requires Ryan's domain input to train the model, it won't get that input.

2. **"Deterministic proof" framing** — When Mergim said "This is basically the answer to the equation," A=0.277, HNR=5.4 (stressed). Mergim wasn't confident saying it, and Ryan has never engaged deeply with this concept. It will quietly disappear from the roadmap.

3. **Gambling as the revenue multiplier** — Mentioned once by Mergim (A=0.176 in response from Ryan). Never quantified. Ryan's PE lens should have asked "what's the market size?" — he didn't. This suggests he doesn't take the gambling angle seriously enough to diligence it.

4. **Multi-division coverage (DII/DIII)** — Never discussed with commitment. Will get deprioritized as soon as data quality issues surface.

---

## 5. Algorithm Differentiation — The Actual Blocker

### Ryan's #1 Unsatisfied Need

The corrected meeting analysis identifies Ryan's primary unsatisfied need: **algorithm differentiation proof.** The prosodic data confirms this is load-bearing:

- "I need to think about differentiation from an algorithm perspective" — A=0.199, D=0.488 (DEFERRAL). Ryan said this but his voice said "I don't have an answer and I'm not sure you do either."
- "That means we really have to do our research and understand what can differentiate us" — A=0.449, D=0.524 (COMMITTED). This is the only algorithm-related claim where Ryan showed genuine commitment energy. He believes the research matters.
- The V0 question ("What would you want to see as a V0?") at A=0.497 was Ryan asking: "Prove to me that the model is differentiated." The answer he got was about data imperfection, not model superiority.

### Adversarial Questions

#### Can we articulate what makes the equation different?

**Current state: No.** On the call:
- Mergim described it as "reinforcement learning" and "self-learning hedge fund tool" — these are process descriptions, not outcome claims.
- Mergim said "This is basically the answer to the equation" with **HNR=5.4 and jitter=0.038** — vocal stress suggesting uncertainty about whether the equation actually applies.
- The equation was described as "proven in coding" and "built for alpha generation" — but no concrete claim was made about baseball prediction accuracy.

**What Ryan actually heard:** "We have a proprietary approach" (hand-waving). Not: "Our model predicts game outcomes 3% better than PEAR because of X."

#### Can we deliver a backtest?

Ryan explicitly asked for this: "I wonder if there'd be a way to look back and say, what were the key drivers? You already know the outcome, right?"

**Current reality:**
- We have no model output to backtest.
- We have PEAR's current ratings (308 teams) but no historical PEAR ratings to compare against past tournament outcomes.
- 64 Analytics has only 2 years of data.
- A meaningful backtest requires: (a) our model's predictions for known games, (b) PEAR/64's predictions for those same games, (c) actual outcomes. We have (c) but not (a) or (b).

**Timeline to deliver:** Minimum 3-4 weeks after model is built. Ryan asked for this implicitly; not delivering it is a risk to the relationship.

#### What if the equation doesn't transfer?

**This is the most dangerous technical risk, and Mergim's voice knows it.**

The equation was built for financial markets:
- Continuous, liquid, driven by rational actors
- Millions of data points per day
- "Deterministic proof" makes sense in portfolio optimization

Baseball is:
- Discrete events, 56 games/season
- ~8,400 DI games/year (tiny dataset)
- Inherently stochastic (bad bounces, wind, umpires)
- "Deterministic proof" is a category error for sports prediction

Mergim's vocal stress when discussing the equation (HNR=1.7, 5.4 across multiple claims) is the prosodic equivalent of saying: "I know this might not work but I'm not ready to say that out loud."

**Fallback if equation fails:**
- Standard Bayesian model (EvanMiya-style) — well-understood, publishable, works with small samples
- But this removes the "we have a proprietary edge" narrative entirely
- The product becomes "KenPom for baseball with better data" — which is table stakes, not a moat

#### What if 64 Analytics replicates our approach?

64 Analytics has:
- 2 years of play-by-play data we don't have
- Institutional relationships with 80+ programs
- A working product with paying customers
- Engineering talent already in the space

If they read about our approach (or independently arrive at similar methods), they could replicate the model layer in 3-6 months. The equation, if published or demonstrated, is a methodology — not a defensible patent.

**The real moat is not the equation — it's the data pipeline + the speed of iteration + the user experience.** But that's a different pitch than "we have a mathematical edge nobody else has."

---

## 6. Competitor Threat Modeling

| Competitor | Most Dangerous Move | Likelihood | Impact | Score | Our Counter |
|-----------|---------------------|:---:|:---:|:---:|-------------|
| **DraftKings/FanDuel** | Build college baseball analytics as a feature | 3 | 5 | **15** | Pivot to B2B data licensing |
| **64 Analytics** | Raise seed round, hire 5 engineers, add team ratings + betting layer | 3 | 4 | **12** | Ship faster; differentiate on AI/domain knowledge encoding |
| **ESPN** | Build analytics dashboard internally (they have data + distribution) | 2 | 5 | **10** | Position as data provider ESPN licenses (KenPom model) |
| **643 Charts** | Lock API after detecting our traffic | 3 | 2 | **6** | Don't build dependency; pursue direct program relationships |
| **PEAR founder** | Add paywall + player data, leverage existing community | 2 | 3 | **6** | Build better infrastructure; PEAR's manual pipeline doesn't scale |

### The DraftKings Scenario (Score: 15)

College baseball betting is small today but growing. If it grows, DraftKings has every incentive to build analytics in-house:
- 5M+ monthly active users vs our zero
- Can license 643 Charts data at institutional scale
- Produces the closing lines our model would compete against
- **Ryan's own framing** ("the gambling aspect is where the revenue multiplier lives") puts us on their battlefield

Ryan's valence during the gambling discussion (V=0.267, below his baseline of 0.29) suggests he already senses this risk subconsciously.

### The 64 Analytics Scenario (Score: 12)

64 Analytics proved product-market fit (80+ programs reaching out unprompted). They're the most dangerous near-term competitor:
- If they add team ratings (their current gap), they cover what we're building as V0
- If they raise money, they can out-engineer us 5:1
- Their transfer portal focus is the killer feature we haven't even surfaced with Ryan yet

**Key finding from prosodics:** When Mergim showed 64 Analytics rankings alongside PEAR rankings and noted the discrepancies, Ryan's arousal was at a moderate 0.322 — he was processing but not alarmed. He doesn't yet perceive 64 Analytics as a serious competitive threat. This is a blind spot.

---

## 7. Partnership Risks — Prosodic Evidence

### Dominance Asymmetry

| Speaker | Overall Dominance | Interpretation |
|---------|------------------|----------------|
| Tim | 0.784 | **Dominant.** Sets frames, controls openings and closings. |
| Mergim | 0.597 | **Moderate-high.** Drives technical discussion, holds floor well. |
| Ryan | 0.497 | **Sub-dominant.** Below the 0.50 neutral line. Asks more than asserts. |

This is **not** the dynamic of an equal partnership. Tim is the authority figure, Mergim is the worker, and Ryan is the evaluator. In a healthy co-founder dynamic, you'd expect the person with the business vision (Ryan) to show D>0.55 and the builder (Mergim) to show D~0.50.

**What this means for the partnership:** Ryan is currently **below** Mergim in conversational dominance. This could mean:
1. He's deliberately deferring to Mergim's technical authority (healthy — Ryan knows he's not the builder)
2. He's not fully engaged or committed (unhealthy — he's watching, not driving)
3. Tim's opening dominance suppressed Ryan's natural level (unhealthy — a dynamic that may not reproduce in a 2-person call)

Given that Ryan's dominance **declined** over the call (0.540 → 0.489), interpretation #2 is most consistent with the data.

### Ryan's Response to Technical Capabilities

| Mergim's Technical Claim | Ryan's Pattern | Signal |
|-------------------------|---------------|--------|
| RL/self-learning engine | A=0.305, V=0.206 | **Polite acknowledgment.** He nodded, didn't probe, didn't ask follow-ups. |
| "People won't be able to beat you" | A=0.667, V=0.237 | **Genuinely engaged!** But this was Mergim's competitive moat claim, not a technical explanation. Ryan got excited about the outcome (being unbeatable), not the method. |
| Claude's research output read aloud | "I agree with what Claude said" A=0.511 | **Moderate engagement.** Ryan was impressed by the research breadth but this is about tool output, not Mergim's personal capability. |
| Live scraper demo | (Strongest engagement phase) | **Genuine interest.** Concrete, visible results > abstract explanations. |

**Pattern: Ryan is excited by OUTCOMES and ARTIFACTS, not by METHODS.** Showing him a working demo will always beat explaining how the model works. This is consistent with PE behavior — they evaluate results, not processes.

### Tim's Disengagement Pattern

Tim is NOT disengaging. His trajectory:

| Phase | Arousal | Dominance | Active? |
|-------|---------|-----------|---------|
| 0-10 min | 0.756 | 0.956 | **Maximum** — 43 claims, controlled conversation |
| 10-20 min | 0.430 | 0.636 | Active supporting role |
| 20-30 min | 0.602 | 0.612 | Brief but energized |
| 30-40 min | 0.433 | 0.696 | Dominance rising back up |
| 40-50 min | 0.477 | 0.635 | Active closer, 21 claims |

Tim's arousal settled from its opening peak but stayed well above disengagement levels (>0.40 throughout). His dominance actually **increased** in the 30-40 min phase (0.696), suggesting he was re-asserting himself during the action-items discussion.

**Tim is not fading.** He's pacing himself. He'll be involved in the next call. The risk isn't Tim's disengagement — it's his over-engagement creating a dynamic where Ryan can hide behind his father's enthusiasm.

---

## 8. Our Blind Spots — Post-Correction

### Questions We Should Have Asked But Didn't

1. **"Ryan, what would make you walk away from this?"** — We never identified his kill criteria. For a PE professional, every opportunity has a point where the evidence says "no." Knowing his kill point lets us avoid it or address it proactively.

2. **"How many hours per week can you realistically commit?"** — Ryan's arousal on time-commitment topics was consistently low (<0.20). He's managing his commitment level downward. We need a concrete number.

3. **"Have you built a quantitative model before?"** — His PE training means evaluating models, not building them. His V0 question was asking Mergim to define the deliverable — a healthy sign he knows he's not the builder, but also a risk that he can't contribute to model development.

4. **"What does HIG Capital think about side projects?"** — PE firms often have strict IP and outside activities clauses. Never raised.

5. **"Who is your first customer — fan, bettor, or coach?"** — The entire call discussed all three audiences without prioritizing. Ryan's arousal spiked on "fans" (0.518 on "bring all the research together") and "tournament prediction" (0.497 on V0 question), not on betting or coaching. His first customer is likely a **fan audience**, but this was never explicitly confirmed.

### Moments Where Ryan's Arousal Spiked But We Didn't Follow Up

1. **"Is the data there to place a bet that isn't hugely onerous?"** — This was a high-arousal question (per the insights analysis, ~36 min, approaching a "go/no-go gate"). Mergim didn't answer it directly. The data availability question was left as a research item rather than being resolved with the information Mergim already had.

2. **"I wonder if there'd be a way to look back and say, what were the key drivers?"** — Ryan's backtesting question. This was a genuine intellectual curiosity spike that Mergim never engaged with. A 30-second answer — "Yes, we can take last year's tournament bracket and see if our model would have predicted it better than PEAR" — would have been powerful.

3. **"What would you want to see as a V0?"** (A=0.497) — The critical moment. Ryan's second-highest arousal in the entire call. He was genuinely leaning in, wanting a concrete answer. The coaching analysis correctly identifies this as the biggest missed opportunity. The answer should have been 60 seconds of concrete deliverable, not philosophical discussion about data imperfection.

### Did Mergim's Technical Depth Alienate Ryan?

**Partially.** Evidence:

- During Mergim's 5-minute solo competitive analysis (Phase 2), Ryan was completely silent. His first claim after this stretch had arousal 0.35 — moderate but not the spike you'd expect from someone who just heard valuable new information.
- Ryan deflected from algorithm/ML topics to scraping/UI three separate times — consistent pattern of redirecting away from things he doesn't understand.
- Ryan's **highest engagement** was when Mergim showed **concrete artifacts** (live scraper, PEAR comparison), not when Mergim explained abstract concepts.

**Recommendation:** For the next call, lead with demos and data, not explanations. Show the model output; don't explain how the model works. Ryan will evaluate the output quality and ask questions if he's curious about the method.

### What Would Ryan's PE Partners Ask?

1. **"What's the revenue per unit of engineering time?"** — If Mergim spends 200 hours building this and it generates $10K/year, that's $50/hour of engineering time. Is that the best use of Mergim's time? (Probably not, given law firm engine pitches that might pay more.)

2. **"Where's the exit?"** — PE professionals think in terms of buy/build/sell. Is this a product that gets acquired by DraftKings in 3 years? Or is it a lifestyle business that generates $200K/year forever? Neither outcome was articulated.

3. **"What's the competitive response time?"** — If we launch and get traction, how long before 64 Analytics copies our features? PEAR adds a paywall? Someone at ESPN notices?

4. **"Who on this team has shipped a consumer product before?"** — Mergim builds AI tools. Ryan evaluates deals. Tim manages bank relationships. Connor coaches baseball. None of them have shipped a consumer subscription product. The go-to-market expertise gap is unaddressed.

---

## Top 5 Risks — Mitigation Plans

### RISK 1: Ryan's "Action Items" Are 50% Polite Deferrals (Score: 25)

**The problem:** 11 of 22 requirement claims have the prosodic signature of polite acknowledgment, not genuine commitment. Ryan's 53 listed action items are mostly research tasks with no deadlines, no owners, and no success criteria. This is the PE "soft pass" pattern: agree to research, never prioritize it, let it fade.

**Prosodic evidence:**
- "We should stress test it together next time" — A=0.179, D=0.498 (deferral)
- "We should just keep refining that" — A=0.246, D=0.491 (deferral)
- "Starting at the data first seems like a good call for me" — A=0.246, D=0.491 (deferral)
- "We should map out the data and then take it from there" — A=0.246, D=0.491 (deferral)

All four "should" statements have near-identical prosodic signatures (A~0.246, D~0.491) — this is Ryan's "polite deferral" baseline, not genuine commitment.

**Mitigation:**
1. Convert 3 highest-commitment items into hard deliverables with dates. Ryan's COMMITTED claims: "research differentiation" (send him a specific research question by Tuesday), "clean the data" (demonstrate clean data on Thursday call), "vibe code one" (he said it impulsively — follow up: "Did you get a chance to try that scraper?").
2. Give Ryan specific homework: "Send me 5 matchups you care about this week." People who do homework are invested.
3. Interpret Thursday/next-week scheduling as a test: if Ryan postpones without proposing an alternative date, that's a soft exit signal. If he proposes an earlier date, he's more invested than the prosodics suggest.

### RISK 2: TAM Too Small (Score: 20)

**Prosodic evidence:** Mergim voiced this concern with extreme stress (j=0.062, HNR=4.2: "it's just not a huge addressable market"). Ryan acknowledged it calmly (A=0.331, HNR=13.0: "niche addressable market... fervent fans would be sticky"). Ryan's calm delivery means he already did this math internally and accepted the small TAM. He's not worried about it — he just has lower expectations than we might assume.

**What this means:** Ryan might be targeting a $200K-$500K/year lifestyle business, not a $5M/year venture. That's a valid outcome but needs to be explicitly aligned. If Mergim is investing 200+ hours expecting venture-scale returns, there's a mismatch.

**Mitigation:**
1. On the next call, ask directly: "If this works perfectly, what does it look like in 3 years? How big?"
2. Bottom-up TAM: count 64 Analytics subscribers, PEAR Twitter followers, D1Baseball premium subscribers, college baseball subreddit size. Triangulate.
3. Price sensitivity test: would 1,000 users pay $50/year? Would 100 users pay $500/year? Which is more realistic?

### RISK 3: Equation Doesn't Transfer (Score: 20)

**Prosodic evidence:** Mergim's HNR=1.7 (lowest of entire call) when discussing the algorithm is the vocal equivalent of a confidence collapse. "Maybe the algorithm just needs to be different" was said with more vocal strain than any other claim in 510. This is the honest signal the words tried to hide.

**Ryan's contribution:** He described the equation as a "hedge fund tool" with moderate arousal (A=0.398) but his response was about the outcome ("self-learning"), not the method. He doesn't deeply understand what the equation does, which means he can't evaluate whether it transfers to baseball. He'll trust Mergim's claim — which is the dangerous dynamic, because Mergim's voice says he's not sure.

**Mitigation:**
1. Paper test before the Thursday call: take the equation framework and apply it to 10 known game outcomes. Does it produce a meaningful signal?
2. Build a parallel Bayesian baseline (EvanMiya-style) immediately. If the equation fails, the Bayesian model is the fallback. Having both models running gives you an honest comparison.
3. Reframe the pitch: instead of "our equation is the differentiator," say "our data quality + model flexibility is the differentiator." The equation becomes one input to the model, not the entire value proposition. This is more honest and more defensible.

### RISK 4: Tim's Dominance Obscures Ryan's True Assessment (Score: 16)

**Prosodic evidence:** Tim at D=0.956 in the first 10 minutes created a frame where Ryan was a spectator (D=0.540, A=0.330). Ryan's biggest valence drop (0.317→0.185 at 14-15 min) happened during Tim's baseball education — he was bored or frustrated.

The risk: we can't tell how much of Ryan's apparent agreement was "I agree" vs "my dad's excited so I'll go along with it." Tim's enthusiasm could be masking Ryan's ambivalence.

**Mitigation:**
1. **Schedule a 1-on-1 call with Ryan without Tim.** This is the single most valuable next step for accurate assessment. In a 1-on-1, Ryan's dominance will naturally rise, and his true engagement level will be unmasked by Tim's enthusiasm.
2. Prepare a structured question for that 1-on-1: "Honestly, where are you on this? Still exploring, or ready to commit time?" His prosodic response to that question will tell you more than any analysis of this call.
3. On the group call, give Ryan the floor first. Don't let Tim set the frame again.

### RISK 5: Ryan's Arousal Trended DOWN (Score: 16)

**Prosodic evidence (emotion timeline):**

| Phase | Ryan Arousal | Ryan Valence | Trend |
|-------|-------------|-------------|-------|
| 0-5 min | 0.330 | 0.279 | Baseline |
| 15-20 min | 0.326 | 0.289 | Stable |
| 25-30 min | 0.299 | 0.276 | **Declining** |
| 35-40 min | 0.259 | 0.286 | **Lowest arousal** |
| 40-45 min | 0.336 | 0.259 | Arousal recovery but **lowest valence** |
| 45-50 min | 0.109 | 0.223 | **Collapsed** (only 2 segments) |

Ryan ended the call less engaged than he started. The 45-50 min collapse (A=0.109, V=0.223) is striking — it's the lowest reading of any speaker at any point in the call (excluding zero-energy filler segments).

**What this means:** The call didn't build to a crescendo. It started with Tim's enthusiasm, held steady through data discussion, then Ryan gradually disengaged. His closing statement "Really exciting, really can't wait" came from a speaker whose voice said the opposite.

**Mitigation:**
1. The next call must be shorter (30 min max) and front-loaded with demos, not discussion.
2. Send the strongest artifact before the call so Ryan's engagement starts high (not during a 10-minute Tim education monologue).
3. End the next call with a specific commitment, not "let's catch up." Ryan's final-minute collapse suggests he doesn't want open-ended check-ins.

---

## Summary: What Actually Happened on This Call

**The narrative we told ourselves:** Ryan was enthusiastic, engaged, and moving toward commitment. Tim was a brief supporter. Mergim delivered research and demonstrated technical capability. Effectiveness: 0.79.

**What the voice data says:** Tim dominated the opening and set a frame that made Ryan a spectator. Mergim drove 49% of the conversation but was vocally stressed when discussing the core technical differentiation (the equation). Ryan asked the right questions but got philosophical answers instead of concrete plans. Ryan's engagement declined steadily throughout the call. His praise was prosodically empty. His action items are 50% polite deferrals. He ended the call at his emotional lowest point. Effectiveness: 0.61.

**The honest assessment:** Ryan is in PE "browse" mode. He has not crossed from "interesting" to "committed." The V0 question was his buying signal, and it was missed. The next interaction needs to deliver a concrete artifact — not more research — or Ryan will drift to his next opportunity.

**The single highest-leverage action:** Schedule a 1-on-1 with Ryan (without Tim). Show him real data. Get a real answer.

---

*[SENTINEL:ORANGE_TEAM] Analysis complete. X-vector prosodic evidence cited for all partnership and engagement assessments. Classification: pre-decisional. Not for external distribution.*
