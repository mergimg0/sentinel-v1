# Orange Team: Ryan McCarthy Call — Adversarial Analysis

**Date:** 2026-03-30 | **Analyst:** Sentinel Orange Team
**Sources:** 510 claims (ryan_mccarthy_claims.json), pre-call analysis, competitive research, PEAR scraped data (308 teams), Tim cross-reference
**Classification:** Internal — pre-decisional

---

## Risk Register (Sorted by Risk Score)

| # | Risk | L | I | Score | Category |
|---|------|---|---|-------|----------|
| 1 | TAM is $500K not $5M — market too small to sustain a business | 4 | 5 | **20** | Market |
| 2 | "The equation" doesn't transfer from trading to baseball outcomes | 3 | 5 | **15** | Technical |
| 3 | DII/DIII data quality makes all-division coverage impossible | 4 | 4 | **16** | Technical |
| 4 | No one on the team is a full-time builder | 4 | 4 | **16** | Team |
| 5 | Betting company builds this as a feature, not a product | 3 | 5 | **15** | Competitive |
| 6 | NCAA scraping breaks 1-2x/year, maintenance burden accumulates | 4 | 3 | **12** | Technical |
| 7 | Ryan's engagement decays after novelty wears off (PE attention cycle) | 3 | 4 | **12** | Partnership |
| 8 | 64 Analytics raises money, hires 5 engineers, locks the market | 3 | 4 | **12** | Competitive |
| 9 | Model validation impossible — no ground truth for "correct" ratings | 3 | 4 | **12** | Technical |
| 10 | College baseball betting gets regulated/restricted | 2 | 5 | **10** | Regulatory |
| 11 | Transfer portal demand is cyclical — product has dead months | 4 | 2 | **8** | Market |
| 12 | PEAR's anonymous founder monetizes before we ship | 2 | 3 | **6** | Competitive |
| 13 | ESPN builds this internally | 2 | 3 | **6** | Competitive |
| 14 | 643 Charts locks API after seeing our traffic | 3 | 2 | **6** | Data |
| 15 | PE-style governance introduced prematurely | 2 | 3 | **6** | Partnership |

---

## Top 5 Risks — Deep Mitigation Plans

### RISK 1: TAM is $500K/year, not $5M (Score: 20)

**The assumption:** KenPom does ~$5M/year ($25 x 200K subscribers) for college basketball. The strategy assumes college baseball can approach similar numbers.

**Why it might be wrong:**
- College basketball is a **vastly** larger market. March Madness generates $1.15B in ad revenue. The College World Series generates ~$80M. That's a 14:1 ratio.
- KenPom's 200K subscribers took **15+ years** to accumulate (launched 2002, reached scale ~2017).
- College baseball fan engagement is heavily concentrated in SEC/ACC/Big 12. Outside those conferences, casual fan interest drops precipitously.
- Ryan himself said on the call: "Baseball is not as big a revenue generating sport." He identified the problem but didn't quantify how much it constrains the addressable market.
- The **betting market** inflates the TAM estimate — but college baseball betting volume is a tiny fraction of college basketball and football. Most sportsbooks don't even offer lines for DII/DIII games.
- PEAR has ~6,750 Twitter followers after 12-18 months. 64 Analytics reportedly had 80+ programs reach out — but that's programs, not subscribers. Neither has disclosed paying subscriber counts.

**What breaks if wrong:** At $500K TAM, even 20% market share = $100K/year. That's a hobby project, not a business. It can't support multiple co-founders, can't attract investment, and can't justify ongoing engineering maintenance.

**How to test before committing:**
1. **Bottom-up TAM calculation:** Count actual college baseball fans who pay for analytics. How many 64 Analytics subscribers exist? How many people pay for D1Baseball premium? Ask Ryan to estimate from his PE lens — he evaluates markets for a living.
2. **Survey 100 college baseball fans** on willingness to pay. $25/year vs $50/year vs $100/year. What features would they pay for?
3. **Check betting volume:** Contact a sportsbook data provider (Action Network, VegasInsider) and ask for college baseball handle data. If total college baseball betting volume is <$500M/year nationally, the betting-analytics TAM is trivially small.
4. **KenPom trajectory research:** How many subscribers did KenPom have at year 1? Year 3? If it took 10 years to reach 100K, our year-1 projection needs to reflect that ramp.

**Decision gate:** If bottom-up TAM is <$1M/year, this should be a side project (passion + portfolio piece), not a startup. Reframe the pitch to Ryan accordingly.

---

### RISK 2: "The Equation" Doesn't Transfer (Score: 15)

**The assumption:** A mathematical equation built for trading/alpha generation can be adapted to predict college baseball outcomes.

**What was actually said:**
- Tim (call 1): "a mathematical equation that can deterministically prove an outcome" — built for trade organization and alpha generation.
- Mergim (call 2): "It's really interesting to plug these equations into a reinforcement learning AI agent" and "it essentially learns on the market as you go along."
- The equation was described as working well "in coding" — meaning it was validated in a software/trading context, not sports.

**Why it might not transfer:**
1. **Financial markets vs. sports outcomes are structurally different.** Markets are continuous, liquid, and driven by rational actors. Baseball games are discrete events with massive variance (a bad bounce, a wind gust, an umpire's strike zone). The signal-to-noise ratio in college baseball is dramatically worse than in financial markets.
2. **"Deterministically prove an outcome"** is a dangerous phrase applied to sports. Financial determinism means you can prove a portfolio allocation is optimal given constraints. Sports outcomes are inherently stochastic. If the equation expects deterministic inputs, college baseball data will break it.
3. **Overfitting risk is extreme.** With only 56 games per team per season and ~300 DI teams, you have ~8,400 DI games/year. That's a tiny dataset by ML standards. An equation tuned to financial data (millions of trades/day) will need radical adaptation to avoid fitting to noise.
4. **No validation benchmark exists.** How do you know if the equation "works" for baseball? In trading, you have P&L. In baseball, you'd need to backtest against historical game outcomes — but our historical data is the same noisy NCAA data we're trying to model. Circular validation.
5. **Ryan hasn't seen the equation.** He doesn't know if it's applicable. The claim that it transfers is coming from the builder, not from someone who understands both the equation AND baseball deeply.

**What breaks if wrong:** The entire "technical differentiation" narrative collapses. Without the equation edge, this is just "another team building KenPom-style ratings for baseball" — and 64 Analytics has a 2-year head start on exactly that.

**How to test before committing:**
1. **Paper test:** Before writing any code, take the equation's mathematical framework and manually apply it to 10 historical college baseball games where you already know the outcome. Does it produce meaningful output, or garbage?
2. **Define success criteria:** What prediction accuracy would make the equation "better" than PEAR/64 Analytics? 55%? 60%? Against what baseline? (Random = 50% for binary win/loss; home team wins ~54% in college baseball.)
3. **Ask Ryan to evaluate.** He works in PE — he evaluates analytical models professionally. Show him the equation, explain the adaptation theory, and get his honest assessment. If he's skeptical, listen.
4. **Build two models in parallel:** One with the equation, one with standard Bayesian methods (like EvanMiya). Compare prediction accuracy after 100 games. If Bayesian wins, the equation story needs revision.

**Decision gate:** If the equation can't beat a simple Bayesian model by >2% on game prediction accuracy after 1 season of data, it's not a differentiator. Pivot the value proposition to data infrastructure + UX instead.

---

### RISK 3: DII/DIII Data Quality (Score: 16)

**The assumption:** The platform can cover all NCAA divisions. Ryan said "start with team metrics" and the research mentions DI/DII/DIII coverage.

**What the data actually shows:**
- Our PEAR scrape returned 308 teams across 30 conferences — that's **DI only**. PEAR claims multi-division but the data we scraped is DI.
- The pre-call analysis explicitly states: "D2/D3 PBP: skip in v1, quality too low."
- Stats are entered by student SIDs (often unpaid) using PrestoStats/StatCrew. The NCAA itself acknowledged "uptick in incorrect statistics being reported."
- DI Power conference data quality is acceptable. DII/DIII data quality is described as "dramatically worse."
- There are ~1,700 NCAA baseball programs total. Only ~300 are DI. If you can only serve DI reliably, you've cut your addressable market by 82%.

**The specific data quality failures:**
- Missing games (games played but not reported)
- Duplicate entries
- Inconsistent team names ("UNC" vs "North Carolina" vs "North Carolina-Chapel Hill")
- Pitcher stats that don't match team totals
- ~10-20% of DI games have incomplete play-by-play
- Player identity ambiguity across seasons/transfers (no universal player ID)

**What breaks if wrong:** If you promise all-division coverage and can't deliver, you lose credibility with the exact audience that values comprehensive data. If you scope to DI only, the TAM shrinks further and you lose the "we cover everyone" differentiator vs PEAR (which claims DII/DIII/NAIA).

**How to test before committing:**
1. **Scrape 100 DII and 100 DIII box scores.** Measure: what percentage are complete? What percentage have play-by-play? What percentage have correct pitcher assignments? If <50% are usable, DII/DIII is a dead zone.
2. **Estimate the AI cleaning cost.** If AI can fix 80% of data quality issues, what does it cost in API calls per season? At 24,000 games/year across all divisions, entity resolution and anomaly detection at $0.01/game = $240/season. At $0.10/game = $2,400. Model this.
3. **Talk to someone who's done it.** The PEAR founder manually validates data. The 64 Analytics team has solved cross-divisional coverage. Find out how many person-hours DII/DIII cleaning requires per week.

**Decision gate:** V1 must be DI only. Don't promise multi-division until you've proven the cleaning pipeline works. Explicitly set this expectation with Ryan.

---

### RISK 4: No Full-Time Builder on the Team (Score: 16)

**The team as it stands:**
| Person | Day Job | Availability | Role in This |
|--------|---------|-------------|-------------|
| Ryan McCarthy | PE professional at HIG Capital ($65B AUM) | Nights/weekends | Domain + business |
| Mergim | ForgeStream, law firm pitches, multiple projects | Fragmented | Technical lead |
| Tim McCarthy | Director at Wellington | Advisory only | Network + domain |
| Connor McCarthy | Coach (active) | Minimal | Domain expertise |

**Why this is a problem:**
1. **Nobody is full-time.** Ryan is evaluating deals at a PE firm. Mergim is pitching law firms, building ForgeStream, and juggling multiple concurrent projects. Tim is advisory. Connor is coaching.
2. **Ryan explicitly said:** "I'm a big fan of not trying to sink in any money into anything and just push as far as we can until we really get to a block." This is the mindset of an evaluator, not a builder. He's keeping optionality open, which is smart for PE but deadly for product momentum.
3. **The action items from the call are all research tasks**, not build tasks: "let these scrapers keep ingesting," "cross-reference the data," "do a research on what's missing." There are no commitments to ship anything.
4. **Tim said: "It's almost like doing a research project, right? It's almost for next year."** Tim himself framed this as a long-horizon, low-commitment exploration. If the senior stakeholder sees it this way, urgency is low.
5. **Ryan said:** "I need to go in and understand the terminology a lot deeper." The PE partner on the project doesn't yet understand baseball analytics terminology. He's learning the domain while also evaluating whether to commit.

**What breaks if wrong:** Without a dedicated builder spending 20+ hours/week, the project stalls at the research phase. A V0 that takes "one week" becomes one month. The season ends. Momentum dies. Ryan moves on to the next deal.

**How to test before committing:**
1. **Set a hard deadline.** "We ship a V0 by April 10." If nobody can commit the hours to hit that deadline, the team isn't real yet.
2. **Define minimum hours/week.** Mergim: 15 hrs/week? Ryan: 5 hrs/week? Write it down. If the hours don't add up to what a V0 requires, the timeline is fiction.
3. **Assign owners to deliverables.** Not "we should research X" but "Ryan delivers competitive analysis by April 3, Mergim delivers data pipeline by April 7." Names on tasks.
4. **Test Ryan's follow-through.** He said he'd send baseball background and research. Did he? Within 48 hours? If not, that's a leading indicator.

**Decision gate:** If by April 10 there isn't a working scraper ingesting data and a skeleton UI rendering team ratings, the project isn't going to ship. Re-evaluate as a casual research project, not a product.

---

### RISK 5: Betting Company Builds This as a Feature (Score: 15)

**The assumption:** The betting/analytics opportunity exists as a standalone product.

**The threat:** DraftKings, FanDuel, BetMGM, and ESPN Bet collectively have $30B+ in market cap and millions of active users. College baseball betting is small today, but if it grows, they have every incentive to build analytics in-house.

**Why this is dangerous:**
1. **They have the distribution.** DraftKings has 5M+ monthly active users. We'd have to build an audience from zero. They'd just add a "College Baseball Insights" tab.
2. **They have the data budget.** DraftKings can license data from 643 Charts, TruMedia, and Trackman providers at institutional scale. They can afford to pay $500K/year for data that we'd need to scrape.
3. **They have the odds lines.** Sportsbooks literally produce the market-implied probabilities we'd be trying to beat. They have the closing line data, the handle data, the sharp money data. Our model would be competing against their own internal models.
4. **ESPN already has relationships.** ESPN broadcasts college baseball, has the NCAA data rights, and launched ESPN Bet. If college baseball betting grows, ESPN adding an analytics dashboard is a weekend project for their data team.
5. **Timing:** The user said "Especially the gambling aspect of this, I think that angle is where really that revenue multiplier lives." If our revenue model depends on betting, we're building on someone else's battlefield.

**What breaks if wrong:** The betting angle — framed as the "revenue multiplier" — gets commoditized by platforms with 1000x our distribution. We're left with a $25/year fan subscription product in a market of maybe 50,000 serious fans. That's $1.25M at 100% market share. Realistically $200K.

**How to test before committing:**
1. **Search for existing sportsbook analytics features.** Do DraftKings/FanDuel already offer college baseball analytics? If yes, how good is it? If no, why not — is it because the market is too small (bad for us) or because nobody's built good tools yet (good for us)?
2. **Talk to a sportsbook product manager.** (Ryan's PE network might help here.) Ask: "Is college baseball betting growing? Would you pay for better models? Would you build in-house?"
3. **Define the wedge that sportsbooks can't easily replicate.** If it's "team ratings from public data," they can replicate in weeks. If it's "expert domain knowledge from coaches encoded in AI" — that's harder to copy. The wedge matters.
4. **Consider being the data provider TO sportsbooks** rather than competing with them as a consumer product. B2B2C instead of direct-to-consumer.

**Decision gate:** If the revenue model depends on the betting angle, validate that sportsbooks aren't already building this. If they are, pivot to B2B data licensing (sell the engine, not the UI).

---

## 1. Assumption Audit

### Data Availability Assumptions

| # | Assumption | Confidence | What Breaks | How to Test |
|---|-----------|------------|-------------|-------------|
| A1 | NCAA box score data is freely scrapable at scale without legal issues | **Plausible** | NCAA sends C&D, or implements anti-scraping measures (they already rate-limit). Legal exposure for a commercial product scraping NCAA data. | Review NCAA terms of service. Check if 64 Analytics/PEAR have had legal issues. Consult a sports data IP attorney for 2 hours ($500). |
| A2 | Python scraping packages (collegebaseball, baseballr) are maintained and reliable | **Plausible** | Packages go unmaintained (common for niche open-source). NCAA changes page structure and packages break. | Check last commit date on each package. Run each scraper against current NCAA pages. Identify single points of failure. |
| A3 | 643 Charts has a public API we can use commercially | **Untested** | API is "public" but TOS prohibit commercial use. They notice our traffic and block us. They charge enterprise pricing ($10K+/year). | Read 643 Charts API TOS. Send an inquiry about commercial licensing. Check if any other product uses their API publicly. |
| A4 | AI can automate data cleaning that PEAR does manually | **Plausible** | AI cleaning introduces its own errors (false positives, overcorrection). Entity resolution across seasons/transfers is harder than it looks (player name + school + year is not a unique key when transfers happen mid-season). | Build a cleaning pipeline for 500 games. Manually audit 50 of the AI-cleaned results. Measure error rate. Compare to manual cleaning cost. |
| A5 | Trackman/pitch-tracking data will become more accessible (regulatory tailwind) | **Untested** | MLB rule change only applies to showcase data, not program-owned data. Programs with Trackman have no incentive to share. The "haves/have-nots" gap persists. | Interview 3 college baseball coaches about data sharing willingness. Research whether any aggregation platform has succeeded in getting programs to share Trackman data. |

### Market Size Assumptions

| # | Assumption | Confidence | What Breaks | How to Test |
|---|-----------|------------|-------------|-------------|
| A6 | 200K subscribers is achievable (KenPom analog) | **Dangerous** | College baseball's fan base is 5-10x smaller than college basketball. KenPom took 15 years. Even 20K subscribers would be optimistic in year 3. | Bottom-up sizing: count Twitter followers of all college baseball analytics accounts. Survey 100 fans on WTP. |
| A7 | Bettors will pay $50-100/month for college baseball edges | **Untested** | College baseball betting volume is tiny. Sharp bettors already have their own models. The lines are thin enough that edges get arbitraged away quickly. | Check Action Network or CG Technology for college baseball handle data. Interview 5 sports bettors who bet college baseball. |
| A8 | Institutional/program sales ($2K-$5.5K) are a meaningful revenue stream | **Plausible** | 64 Analytics already sells Portal Pass to 80+ programs. Programs have limited analytics budgets. Switching costs are low. | Survey 10 coaching staffs: do you use analytics tools? What do you pay? Would you switch? |
| A9 | Transfer portal creates ongoing demand (not just seasonal) | **Partially verified** | Transfer portal is hot now but activity is concentrated in offseason (Nov-Jan, May-Jul). Product value during active season is "team ratings" — a commoditized feature. | Map transfer portal activity by month. Identify what features drive engagement during the season vs offseason. |

### Technical Feasibility Assumptions

| # | Assumption | Confidence | What Breaks | How to Test |
|---|-----------|------------|-------------|-------------|
| A10 | A V0 can be built in "one week" | **Dangerous** | Data pipeline (scrape → clean → model → display) has four separate engineering challenges. Even with existing packages, "one week" assumes no debugging, no data quality surprises, no model calibration. More realistic: 3-4 weeks. | Time-box a spike: build a scraper for 50 games in one day. If that takes more than a day, the timeline is wrong. |
| A11 | RL/self-learning model will outperform static Bayesian models | **Untested** | RL requires massive training data. College baseball has ~8,400 DI games/year. RL models can diverge, overfit, or learn the wrong signal from noisy data. EvanMiya uses Bayesian (not RL) and it's the gold standard. | Literature review: has anyone successfully applied RL to sports prediction? What dataset sizes were required? Compare RL vs Bayesian on a synthetic dataset. |
| A12 | Monte Carlo simulation is "computationally straightforward" | **Verified** | The computation is easy. The INPUT DISTRIBUTIONS are the hard part. Garbage distributions = garbage simulations. Building college-specific run expectancy tables from noisy PBP data is a research project, not a weekend task. | Build a simple MC sim for one game using MLB run expectancy tables. Then rebuild using college data. Measure how different the outputs are. |
| A13 | Starting pitcher data is reliably available | **Untested** | Ryan identified this as a key gap: PEAR shows same win probability regardless of starter. But starting pitcher identity isn't always in box scores, especially for mid-major programs. | Scrape 100 random DI box scores and check: what percentage include starting pitcher identification? What percentage include pitch counts? |

### Team Capability Assumptions

| # | Assumption | Confidence | What Breaks | How to Test |
|---|-----------|------------|-------------|-------------|
| A14 | Mergim can build the technical stack while running ForgeStream and pitching law firms | **Dangerous** | Attention fragmentation. Law firm pitches (Wednesday), ForgeStream development, Sentinel system, and now college baseball analytics. Each context switch costs 30-60 minutes. 15 hrs/week on baseball requires dropping something else. | Honest time audit: how many productive hours/week are available for baseball after other commitments? |
| A15 | Ryan brings "decades of experience" on baseball | **Untested** | Ryan is a PE professional who is a fan. He described himself as needing "to go in and understand the terminology a lot deeper." His experience is consuming analytics (KenPom subscriber), not building them. | Ask Ryan: have you ever built a quantitative model? What's the most complex spreadsheet/model you've built? Can you define wRC+ without looking it up? |
| A16 | Connor (the coach) will be available as a domain expert | **Untested** | Connor has a day job as a coach. His availability is constrained by the baseball season (Feb-June) — exactly when we need him most. | Ask Connor: how many hours/week can you commit? During the season? Is your program data available to us? |

---

## 2. Competitor Threat Modeling

### Scenario A: 64 Analytics raises money and hires 5 engineers

**Probability:** Medium (30%). They have product-market fit (80+ programs reached out unprompted), real revenue, and a first-mover advantage in the transfer portal space.

**What happens:**
- They solve every gap we're targeting: pitch-tracking integration, better UI, API, team ratings (currently weak)
- They expand from DI to DII/DIII before us (they already claim all divisions)
- They build the gambling layer we're planning
- Our differentiation window closes from "12 months" to "3 months"

**Our response:**
- **Speed:** Ship V0 before they can execute a roadmap pivot. Our advantage is agility, not resources.
- **Wedge:** Focus on the features they CAN'T easily add — AI-powered domain knowledge extraction, coach/scout encoding, the equation (if it validates).
- **Worst case:** Become a data provider to 64 Analytics rather than competing with them head-on. They have distribution; we could have a better data engine.

### Scenario B: PEAR monetizes

**Probability:** Low (15%). Anonymous founder, no visible commercial ambition, appears to be a passion project. But PEAR has ~6,750 Twitter followers and real grassroots credibility.

**What happens:**
- PEAR adds a $25/year paywall. They're the trusted incumbent with the community.
- PEAR adds player-level data (closing the gap with 64 Analytics)
- We launch as "another PEAR" instead of "the first real platform"

**Our response:**
- PEAR's competitive advantage is trust, not tech. Their data pipeline is manual and doesn't scale. Even if they monetize, the product quality ceiling is low without engineering investment.
- We build a fundamentally better infrastructure (automated cleaning, ML-driven ratings) that PEAR can't match with manual processes.
- The PEAR relationship is still worth cultivating — their ratings serve as a validation benchmark for our model.

### Scenario C: ESPN builds this internally

**Probability:** Low (10%). ESPN has the data (they broadcast college baseball), the distribution (ESPN.com + ESPN+), and the engineering team. But college baseball is a small sport for ESPN's business.

**What happens:**
- ESPN adds an analytics dashboard to their college baseball coverage (similar to their NFL Win Probability model)
- Free at point of use, subsidized by ESPN+ subscription
- Instant credibility and distribution to millions of users
- Our consumer product becomes irrelevant overnight

**Our response:**
- ESPN would build a shallow analytics layer (team ratings, basic predictions) — not a deep platform. They don't build KenPom-level tools; they license them.
- If ESPN enters, **become the data provider ESPN licenses.** ESPN partnered with KenPom for basketball. The same model could work for baseball.
- Hedge: build the institutional/B2B product alongside consumer. Even if ESPN kills the consumer market, programs will still pay for deeper analytics.

### Scenario D: Betting company builds this as a feature

**Probability:** Medium-High (40%). If college baseball betting grows, DraftKings/FanDuel will want in-house analytics.

**See Risk 5 above for full analysis.**

### Scenario E: 643 Charts locks API

**Probability:** Medium (25%). If they see commercial traffic from a competitor, they have every incentive to lock it down.

**What happens:**
- We lose our planned source for Trackman-derived metrics
- The "physics data layer" roadmap item (Phase 3) becomes much harder
- We're stuck with box-score-only analytics — same as PEAR

**Our response:**
- 643 Charts API should NOT be a critical dependency. Use it as a nice-to-have data enrichment, not a core pipeline component.
- Build direct relationships with individual programs for Trackman data (slower but more defensible)
- The Pixellot/TruMedia partnership suggests there will be multiple Trackman data paths emerging over the next 2 years

### Summary: Competitor Most Dangerous Moves

| Competitor | Most Dangerous Move | Timeline | Our Counter |
|-----------|---------------------|----------|-------------|
| 64 Analytics | Raises $2M seed, adds team ratings + gambling layer | 6-12 months | Ship faster, differentiate on AI/equation |
| PEAR | Adds paywall + player data | 3-6 months | Build better pipeline; use PEAR as benchmark only |
| ESPN | Adds analytics dashboard to college baseball coverage | 12-18 months | Position as data provider, not consumer product |
| DraftKings/FanDuel | Builds in-house college baseball analytics | 6-12 months | Pivot to B2B data licensing |
| 643 Charts | Locks API | Immediate | Don't depend on it; build direct program relationships |

---

## 3. Technical Risks — Specific

### NCAA Website Scraping

**The claim:** "Scraping is a weekend project for a good developer."

**Reality:**
- The NCAA website has changed structure 1-2x per year historically. Each change breaks scrapers.
- Rate limiting exists (henrygd/ncaa-api notes 5 req/s limit)
- 24,000 games/year across all divisions at polite scraping rate = 6-13 hours per full scrape
- **Maintenance burden:** Every structural change requires 2-8 hours of scraper repair. At 2 changes/year, that's 4-16 hours of unplanned maintenance. Multiply by "how frustrating is debugging a scraper at midnight during tournament week."
- The `collegebaseball` Python package: what's the last commit date? What happens when it breaks and the maintainer doesn't respond?
- **Legal risk:** NCAA Terms of Service likely prohibit commercial scraping. 64 Analytics and PEAR exist, which suggests enforcement is lax — but a cease-and-desist is always possible if we become visible enough.

**Mitigation:** Build scraper abstraction layer that can swap between NCAA direct, unofficial APIs, and third-party packages. Invest in automated testing that detects when scraped data stops matching expected formats.

### DII/DIII Data Quality

**The claim:** We can cover all divisions.

**Reality from the data:**
- Our PEAR scrape returned 308 teams across 30 conferences. That's DI only — despite PEAR claiming multi-division coverage.
- The pre-call analysis says: "D2/D3 PBP: skip in v1, quality too low."
- Student SIDs (often volunteers) enter stats. Quality control is minimal or absent at small programs.
- **Specific failure modes:** Pitcher stats that don't add up. Runs scored that don't match innings summary. Games that were played but never reported. Team names that vary between systems.

**The honest assessment:** DII/DIII coverage is a nice-to-have for marketing ("we cover 1,700+ programs!") but the data makes it unreliable for analytics. A model trained on bad data produces bad predictions. Users who discover bad data lose trust in the entire platform.

**Mitigation:** V1 = DI only, explicitly. V2 = DII/DIII with heavy data quality warnings. Never promise what you can't deliver.

### Model Validation

**The claim:** "Our ratings should produce similar-ish rankings if the methodology is sound" (from pre-call analysis).

**The problem with "similar-ish":**
- PEAR's NET #1 is UCLA. 64 Analytics' #1 is Mississippi State. These systems already disagree significantly on the same data.
- There is no objective ground truth for "correct" team ratings. The NCAA tournament results are one signal, but they're a 64-team sample with single-elimination randomness.
- If our model disagrees with PEAR and 64 Analytics, how do we know if we're MORE right or LESS right? We need at least one full season of predictions before we can claim accuracy.
- **Ryan said:** "I would say that compared to other college basketball or Major League Baseball models, this will always be somewhat more imperfect." He already set low expectations. That's realistic but it undermines the "our model is better" pitch.

**Mitigation:**
1. Define success metrics BEFORE building. Prediction accuracy (win/loss), calibration (does 70% confidence = 70% outcomes), and tournament bracket accuracy are all measurable.
2. Run backtests on 3 previous seasons. If you can't beat PEAR's historical bracket predictions, you don't have a better model yet.
3. Ship the model WITH confidence intervals and transparency about methodology. Trust comes from honesty, not from claiming superiority.

### The Equation Adaptation

**What was claimed:** The equation "deterministically proves outcomes" in trading, can be adapted to baseball.

**Specific technical risks of adaptation:**
1. **Feature space is completely different.** Trading: price, volume, volatility, correlation. Baseball: runs, hits, errors, pitcher performance, park factors, weather, umpire tendencies. The equation needs to be rebuilt, not tweaked.
2. **Temporal dynamics differ.** Trading: continuous market with feedback loops. Baseball: discrete games with week-long gaps. An equation designed for continuous inputs may not handle the irregular cadence of a college baseball schedule.
3. **The "deterministic" framing is concerning.** If the equation works by deterministic optimization (e.g., linear programming for portfolio allocation), baseball's stochastic nature means the "deterministic proof" framework may be fundamentally wrong for this domain. You'd need to reformulate as a probabilistic model.
4. **Sample size.** Trading models can train on millions of data points per day. College baseball provides ~8,400 games per year across DI. If the equation requires large-N training, it will overfit on college baseball data.

---

## 4. Partnership Risks — Ryan as Co-Founder

### PE Attention Cycle

Ryan works at HIG Capital, a $65B AUM PE firm. PE professionals manage multiple deals simultaneously with strict timelines. Their work pattern is: intense diligence → decision → move on.

**Risk pattern:**
1. **Month 1 (now):** High enthusiasm. "This is amazing. Let me research everything." The novelty of building something (vs. evaluating deals) is exciting.
2. **Month 2-3:** Reality sets in. Scraping breaks. Model doesn't work as expected. Data is messy. The fun of research fades into the grind of debugging.
3. **Month 4-6:** PE workload spikes (deal season, board meetings). Baseball becomes "that side project I need to get back to." Responses slow. Meetings get postponed.
4. **Month 7-12:** Silent withdrawal. Never formally says "I'm out" — just stops engaging. The project dies not from a decision but from entropy.

**Evidence from the call:**
- "I'm a big fan of not trying to sink in any money into anything and just push as far as we can until we really get to a block." — This is PE dealmaking language. He's preserving optionality, not committing.
- "I don't need to spend a ton of time with it" — he's managing expectations for his own time commitment.
- "catching up again and seeing if it's like something that could be worth pursuing" — conditional language. He hasn't decided this IS worth pursuing.

**The "fresh eyes" question:**
- **Strength:** Ryan brings structured analytical thinking from PE. He knows how to evaluate market size, competitive landscape, and business models. His questions were well-structured.
- **Risk:** He doesn't know baseball analytics deeply enough to identify subtle modeling errors. "I need to go in and understand the terminology a lot deeper" is a months-long learning curve for someone doing this nights and weekends.
- **Comparison:** KenPom was built by a mathematics professor who was also a lifelong basketball nerd. EvanMiya was built by a stats PhD who understood basketball deeply. Domain + math is the winning combo. Ryan has neither (yet).

### Tim's Role

Tim is a connector, not a builder. He:
- Set up the call (value: high)
- Can make introductions (value: high)
- Offered to fund/bootstrap (value: medium — depends on amount)
- Cannot contribute to product development (value: zero)
- Called it "almost like a research project" and "almost for next year" — signaling low urgency

Tim's value is front-loaded: introductions, initial domain knowledge, credibility. After month 1, his contribution approaches zero unless he's actively selling the product to his network.

### Connor's Role

Connor is a coach with a day job. During baseball season (February-June), he's unavailable. The season is exactly when we need domain expertise most (live testing, model validation, data issues). In the offseason, his value spikes (transfer portal insights, player development data) — but that's 6 months away.

### The "Working Team"

| Task | Who Does It | Reality Check |
|------|------------|---------------|
| Data pipeline (scrape/clean/store) | Mergim | Mergim is also running ForgeStream, pitching law firms, building Sentinel |
| Model development (ratings, predictions) | Mergim + Ryan (review) | Ryan can review but not build. Mergim needs to learn baseball analytics deeply. |
| Frontend/UI | Mergim | "I can literally plug it in in a few hours" — famous last words |
| Domain expertise | Ryan + Tim + Connor | Ryan is learning. Tim is advisory. Connor is coaching. |
| Business/monetization | Ryan | PE lens is valuable, but he hasn't committed to this as a business yet |
| Marketing/distribution | Nobody | This is the biggest gap. Who acquires users? Who builds the Twitter presence? Who does content? |

**Marketing/distribution gap:** KenPom built an audience over 15 years through blogging, Twitter, and word-of-mouth. PEAR has 6,750 Twitter followers from organic engagement. Nobody on this team has a college baseball audience. Building one from zero is a multi-year investment that nobody has volunteered for.

### PE-Style Governance Risk

If Ryan gets serious, he may want:
- Formal equity splits before the product proves out
- Board structure with milestones and reporting
- Investor-style metrics (MRR, CAC, LTV) on a product that doesn't exist yet
- Professional valuations and cap table management

This is premature structure that kills velocity. A product that hasn't shipped doesn't need a board. It needs someone writing code.

---

## 5. Market Timing Risks

### Market Size Reality

| Metric | College Basketball | College Baseball | Ratio |
|--------|-------------------|-----------------|-------|
| NCAA Tournament TV viewers | ~10M per game (March Madness) | ~2M (CWS finals) | 5:1 |
| Programs (DI) | 362 | 306 | ~1:1 |
| Betting handle (est.) | $15B+/year | $500M-$1B/year | 15-30:1 |
| KenPom subscribers | ~200K | N/A (doesn't exist) | — |
| Fan analytics demand (est.) | Very high | Moderate | 3-5:1 |

Applying the 5:1 ratio to KenPom's 200K subscribers → ~40K subscribers max for baseball. At $25/year = $1M/year at full market saturation. Realistically, capturing 20% in year 3 = $200K/year.

The gambling premium could multiply this — but college baseball betting is a fraction of basketball. And the overlap between "people who bet on college baseball" and "people who would pay for an analytics subscription" is small; serious bettors build their own models.

### Cyclical Demand

| Month | Transfer Portal | Season | Product Value |
|-------|----------------|--------|---------------|
| Jan-Feb | High (spring portal window) | Preseason | Portal analytics HIGH, predictions MEDIUM |
| Mar-May | Low | Regular season | Predictions HIGH, portal LOW |
| Jun | Low → High | CWS + summer portal | Both HIGH |
| Jul-Aug | High (summer portal) | Offseason | Portal HIGH, predictions ZERO |
| Sep-Dec | Low | Complete offseason | Both VERY LOW |

September through January is a 5-month dead zone where the product provides minimal value. KenPom has the same problem (college basketball has a similar offseason) but college basketball's offseason is shorter (April-October) and March Madness hype carries engagement through summer.

### Betting Regulation

Several states are considering restrictions on college sports betting (prop bets specifically). If college baseball betting gets restricted:
- The "revenue multiplier" disappears
- The product is just a team-ratings site competing with PEAR (free) and 64 Analytics (established)
- The business case collapses to a hobby project

---

## 6. Our Blind Spots

### Questions We Should Have Asked Ryan

1. **"What's your personal timeline and commitment level?"** We never asked how many hours/week he's willing to invest, or at what point he'd consider this "not working" and move on.

2. **"Have you built a quantitative model before?"** His PE background means evaluating models, not building them. Understanding his technical ceiling helps scope what he can actually contribute vs. what falls on Mergim.

3. **"What's the minimum viable outcome that makes this worthwhile for you?"** Is it a working product? Is it learning about a new domain? Is it a fun side project with friends? These lead to very different architectures and commitment levels.

4. **"Do you know any college baseball coaches personally?"** Coaching staff access is the data moat. Programs that share data with you won't share with competitors. If Ryan has no coaching contacts, Tim/Connor's network is the only path, and that's thin.

5. **"What does HIG Capital think about side projects?"** Some PE firms have strict IP clauses. If Ryan builds this on nights/weekends using HIG's resources (even a work laptop), HIG might have a claim.

6. **"Have you talked to any college baseball bettors?"** He referenced the gambling angle but didn't cite any specific bettor conversations. The assumption that bettors want this hasn't been validated with a single customer interview.

### Questions Ryan Asked That We Didn't Have Good Answers For

1. **"What would you want to see as a V0?"** — Ryan asked this directly. The response was vague ("keep it at team metrics," "runs scored and runs allowed"). A V0 should be specified precisely: what data, what model, what output, by when.

2. **"Where do you see us starting first?"** — The response was "start with data." This is correct but noncommittal. Ryan wanted a specific, time-bound deliverable and didn't get one.

3. **"Is there anything in mind, any idea?"** — Ryan asked three times in different ways for a specific plan. He's a PE professional used to investment memos and clear deliverables. He didn't get one.

### What a Skeptical Investor Would Ask

1. **"What's your unfair advantage?"** Not "we have AI" (everyone says that). Not "we're smart" (everyone thinks that). What specifically can you do that 64 Analytics, PEAR, ESPN, and DraftKings cannot? If the answer is "the equation" — prove it works for baseball first.

2. **"Who is your customer and how will you reach them?"** Zero plan for customer acquisition was discussed. No marketing strategy, no content plan, no distribution channel. "Build it and they will come" is not a strategy.

3. **"What are you giving up to do this?"** Opportunity cost: Mergim's time on ForgeStream, law firm pitches, and other revenue-generating work. Ryan's time on PE deals (which generate real money). Is this the highest-value use of both people's time?

4. **"What happens if you're wrong?"** If the TAM is small, the equation doesn't transfer, and 64 Analytics locks the market — what have you learned? What's the salvage value of the work?

5. **"Why now?"** College baseball analytics has been a gap for years. PEAR and 64 Analytics started 12-18 months ago. What changed that makes now the right time? (Answer: transfer portal growth + betting legalization — but both favor incumbents with existing products.)

---

## Summary Matrix

| Category | Critical Risks | Warning Risks | Info |
|----------|---------------|---------------|------|
| **Market** | TAM too small (#1) | Cyclical demand (#11) | — |
| **Technical** | Equation transfer (#2), DII/DIII data (#3), Model validation (#9) | NCAA scraping maintenance (#6) | MC sim inputs, starter data |
| **Team** | No full-time builder (#4) | Ryan engagement decay (#7) | Tim/Connor availability |
| **Competitive** | Betting company (#5), 64 Analytics growth (#8) | PEAR monetization (#12) | ESPN, 643 API |
| **Regulatory** | — | Betting regulation (#10) | NCAA scraping legality |
| **Partnership** | — | PE governance (#15) | IP clause risk |

## Recommended Next Actions (Before Investing More Time)

1. **TAM validation (2 hours):** Ryan does a PE-style market sizing. Bottom-up, not top-down. How many people actually bet on college baseball? How many would pay for analytics?

2. **Equation paper test (4 hours):** Apply the equation framework to 10 historical games. Does it produce meaningful output? Define the specific adaptation required.

3. **V0 scope lock (1 hour):** Write a one-page spec: input data (source, format, frequency), model (algorithm, output), UI (what users see), timeline (date, not "soon"). Ship or kill.

4. **Commitment contract (30 minutes):** Each person states: hours/week for the next 30 days, specific deliverable they own, and the condition under which they'd walk away.

5. **Customer interview (3 hours):** Talk to 5 people: 2 college baseball fans, 1 college coach, 1 bettor, 1 potential competitor. Ask: "Would you pay $X for Y?"

**Total pre-commitment investment: ~10 hours across the team.** If these 5 tests come back negative on 3+ dimensions, this project shouldn't advance past the research phase.

---

*[SENTINEL:ORANGE_TEAM] Analysis complete. Classification: pre-decisional. Not for external distribution.*
