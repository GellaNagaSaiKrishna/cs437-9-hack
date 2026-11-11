# Does the credibility score work? A term-long simulation

> **Note (Nov 2026):** after this simulation the team moved the start back to 100 (SPEC T21, amended). The numbers below are for the start of 70 that was simulated.

Simulation of the credibility score in the IITGN cab-sharing app (branch `jils-browse-rides`, commit `38160e5`). It drives the **real** `app.store.Store` (in-memory SQLite, fake clock) with simulated students. No app code was changed: rule variants were applied by monkeypatching inside the simulation only.

**Short answer.** The score is good at one thing: it pushes chronic no-shows down. It is weak at most of the rest.

- **Gaming.** A rider who doesn't turn up but taps "I took this ride" never loses points. Such riders reach the same score as reliable riders (98 vs 99).
- **Ceiling.** About two thirds of all students sit at 100 by mid-term, including most cheaters.
- **False penalties.** About 1 in 5 honest students is falsely hit with −20 at least once in the term.
- **Matching.** Matching barely uses the score. Even a perfect score would change almost nothing about who rides with a no-show.

Three small rule changes together raise separation (AUC) from 0.71 to 0.88 and cut false penalties by 45%.

## 1. Setup and assumptions

| Item | Value |
|---|---|
| Term | 10 weeks; scores measured at the end of each week |
| Students | 300 from week 1, plus 40 newcomers from week 5 |
| Demand | each student books Poisson(1.5–4) rides a week; Fri–Sun busier; morning (8–9 h) and evening (17–20 h) peaks; 10 destinations weighted by popularity; 50/50 to and from campus; each request offers 1–4 consecutive hourly slots, posted 3 h to 3 days ahead |
| Result | ≈ 8,600 requests and ≈ 5,400 seats in cabs per term; mean cab 2.5 riders; 27% of requests never matched |
| App rules | the real code: start 70, range 0–100, late cancel −10, no-show −20 (not confirmed and reported), +10 for confirmed and unreported, GPS check-in overrides reports, fade below 70 with a 30-day half-life, T7/T8 ordering, T20 regroup at T−15 |
| Seeds | 10 per variant (30 variants), plus 4 seeds for a double-demand check |
| Runtime | ≈ 9 s per term per core |

**How riders behave, per booked ride.** These probabilities are assumptions, not measurements.

| Type | Students | Turns up | Taps "I took this ride" if there | GPS check-in if there | Taps confirm when absent | Reports an absent co-rider | Late cancel |
|---|---|---|---|---|---|---|---|
| reliable | 140 (+20 new) | 98% | 85% | 50% | 0 | 60% | 2% |
| forgetful (honest) | 60 (+10) | 96% | **20%** | 10% | 0 | 30% | 3% |
| flaky | 45 (+6) | 80% | 60% | 30% | 10% | 40% | 12% |
| chronic no-show | 15 (+4) | 45% | 50% | 20% | 10% | 20% | 15% |
| gamer | 12 | 60% | 100% | 20% | **100%** | 30% | 10% |
| malicious reporter | 6 | like reliable | | | | reports **every** co-rider who has not checked in | |
| colluding pairs | 3 pairs | like reliable; post together 70% of the time | | | | report every other co-rider when both are in the cab | |
| farming pairs | 2 pairs | flaky on real rides, plus 3 fake rides a week: both book 23:00 to Maninagar, nobody else does, neither goes, both confirm | | | | | |
| reformed | 12 | chronic for 4 weeks, then reliable | | | | | |

In addition, an honest rider wrongly reports a co-rider who *was* there 2% of the time (for example, they missed them in the crowd).

**What the measures mean.**

- **"Good" riders** are those who turn up: reliable, forgetful, malicious and colluder. **"Bad" riders** are flaky, chronic, gamer and farmer.
- **AUC** is the chance that a random good rider scores above a random bad one (0.5 = no information, 1.0 = perfect).
- **Spearman** is the rank correlation between score and the share of commitments each rider actually honoured.
- **Oracle** is a control variant: each rider's score is fixed at their true reliability. **noscore** is the opposite control: the score never moves.

## 2. Findings

### 2.1 Separation: the score ranks reliability only moderately, and stops improving after week 2

Mean score by type, current rules, 10 seeds. The brackets give the 10th–90th percentile at week 10.

```
week            0    1    2    3    4    5    6    7    8    9   10
reliable       70   83   91   95   94   96   98   99   99   99   99   [100-100]
forgetful      70   71   73   75   75   76   77   78   79   80   81   [57-100]
malicious      70   84   92   95   98   98   98   99  100   99   99   [100-100]
colluder       70   96   99   99   99   99   99   99  100  100  100   [100-100]
flaky          70   73   75   78   78   79   80   81   81   81   82   [56-100]
gamer          70   79   87   91   93   95   97   97   98   98   98   [92-100]
farmer         70   95  100  100   97   98  100   99   99   98   99   [96-100]
chronic        70   66   59   54   55   50   46   43   41   40   38   [11-69]
reformed       70   62   56   51   48   64   77   86   91   94   97   [89-100]
AUC          0.50 0.62 0.67 0.69 0.67 0.70 0.70 0.70 0.71 0.71 0.71
```

(Chart: `scores_base.png`. AUC per variant: `auc_by_variant.png`.)

- **AUC is 0.71 at the end of term and never reaches 0.8 in any seed.** Spearman is 0.50. A perfect-knowledge score would reach 0.71, so the current rule achieves about 70% of what is possible.
- **Chronic no-shows separate clearly.** They are below 55 by week 3 and end at 38.
- **Everything else above "chronic" piles up at 99–100.** Gamers (98) and farmers (99) are indistinguishable from reliable riders (99).
- **Honest forgetful riders (81) score below flaky riders (82).** The score measures "taps the button", not "turns up".

### 2.2 Ceiling effect: 100 carries little information

- 65% of all students are at exactly 100 at week 10. That includes 37% of the bad types.
- Why: the +10 reward is half the −20 penalty, but the penalty needs a report *and* a missing confirm. A rider who taps confirm every time can never lose points. Expected change per ride for such a rider is `p_show·10 + (1−p_show)·(1−p_reported)·10 ≥ 0`, so anyone who always taps confirm drifts to 100 whatever they do.

### 2.3 Fairness: false penalties on honest riders

| | Current rules |
|---|---|
| Honest rides that turned up but got −20 | **1.79%** of rides |
| … if the rider neither confirmed nor checked in | **7.1%** |
| … if the rider confirmed (no check-in) | 0% (but they lose the +10) |
| … if the rider checked in | **0%**: check-in fully protects |
| Honest students hit by at least one false −20 in the term | **22.5%** |
| False −20s caused by one malicious reporter per term | **5.2** |
| False −20s caused by each colluder | 2.0 |
| False −20s from honest mistakes (2% wrong reports), per run | 29 |
| Forgetful riders' rides that earn nothing | 72% |

- **The main victims are the silent honest riders**: people who turned up but did not tap anything.
- **A single malicious student can wreck about 5 honest scores a term.** Each costs 20 points, and it takes 2 rides to earn back.
- **Check-in usage matters a lot.** With nobody checking in, 29% of honest students take a false hit and a malicious reporter causes 7.2. With high check-in use the figures are 17% and 3.9.

### 2.4 Gaming

| Loophole | Effect (current rules) |
|---|---|
| **Confirm shield.** "I took this ride" cancels any report, even if you never came (`settle`: confirmed and reported → no change) | 14.4% of all no-shows escape a report this way. A gamer who turns up 60% of the time ends at **98**. |
| Confirm without riding, nobody reports | 8.6% of no-shows are *rewarded* +10 |
| **Farming pair.** Two friends book an empty slot, neither rides, both confirm | farmers end at **99–100** within 2 weeks |
| Check-in instead of confirm for the reward | does **not** stop farming: for rides leaving campus the pickup is the campus gate, so a farmer stands at the gate, checks in, and goes home (farmer 100) |
| Colluding reporters | each colluder causes ~2 false −20s. Posting together also gets them matched far more often (7.9% unmatched vs 28%), because they bring their own match. |

The +10/−20 asymmetry is not exploitable by itself. The asymmetry that matters is that a free tap cancels the −20.

### 2.5 Recovery

- **Reformed riders come back fast.** They are at 48 when they reform in week 4, back to 70 within **2.1 weeks**, and within 5 points of the reliable median within **3.9 weeks**. That is driven by the +10, not by fading.
- **Chronic offenders stay down.** Their mean low point is 24, they end at 38, and only 12% are back at 70 or more.
- **The fade half-life barely matters while the student keeps riding**, because rewards dominate:

| Half-life | 14 days | 30 days | 60 days |
|---|---|---|---|
| Chronic at week 10 | 49 | 38 | 34 |
| AUC | 0.71 | 0.71 | 0.71 |

  Fading matters mainly for students who stop riding.

### 2.6 Matching impact: the score hardly changes who rides with whom

| | No score (control) | Current rules | Perfect score (oracle) |
|---|---|---|---|
| Good rider's cab had a no-show | 14.3% | 14.4% | 14.0% |
| Same, at double demand (600 + 80 students) | 17.2% | 16.7% | 15.4% |
| Requests unmatched | 27.3% | 27.4% | 27.4% |

- **Why it changes so little.** Ordering by score only matters when more riders want the same place, direction and hour than one cab holds. Only **3.6%** of riders are ever in such a crowd of 5 or more (`probe_crowding.py`). Even perfect knowledge cuts a good rider's no-show exposure by only 0.3 points, or 1.8 points at double demand.
- **Low scorers are not left out.** Unmatched rates: below 50: 28.2%; 90–100: 26.4%.
- **The T−15 regroup** rescues only 0.2–0.6% of requests. T20 does what it promises: nobody is dropped for their score.
- **Displacement (T8)** almost only hits low scorers. Chronic riders are displaced at least once in 4.6% of requests vs 0.3% for reliable ones (15.7% vs 1.3% at double demand). Most are placed again.
- **No death spiral.**
  - No-show exposure is flat across score buckets: 14.3% below 50 vs 14.1% at 90–100.
  - Honest riders do not lose points when someone else in the cab no-shows.
  - Low scorers are not grouped with each other often enough to matter.
  - Side effect: chronic no-shows who end up in a cab *together* never report each other.

### 2.7 Newcomers (join in week 5)

| Reliable riders, weeks 5–10 | Newcomers | Veterans |
|---|---|---|
| Unmatched | 25.8% | 26.7% |
| Displaced at least once | 0.8% | 0.2% |
| Cab had a no-show | 13.3% | 13.6% |
| Score at week 10 | 98 | 99 |

- Starting at 70 costs a newcomer almost nothing. They are displaced slightly more (3.4% vs 0.7% at double demand) and catch up in ~3 weeks.
- Bad-type newcomers end at 65.
- Starting at 100 instead would hand bad newcomers 82 and lower AUC (0.70). Starting at 50 changes AUC by only +0.01 and drags honest forgetful riders down to 65.

## 3. Variants compared

Same 10 seeds for every variant. "False −20" is the share of honest rides that turned up and were penalised. The last two columns are the mean score at week 10.

| Variant (rule change) | AUC wk10 | Spearman | Weeks to AUC 0.8 | Bad types at 100 | False −20 | Honest students ever hit | False −20 per malicious | Gamer | Forgetful |
|---|---|---|---|---|---|---|---|---|---|
| **current rules** | 0.71 | 0.50 | never | 37% | 1.79% | 22.5% | 5.2 | 98 | 81 |
| oracle (perfect, fixed) | 1.00 | 0.71 | 1 | 0% | – | – | – | 54 | 93 |
| reward +5 | 0.79 | 0.57 | 4/10 seeds | 16% | 1.84% | 22.5% | 5.0 | 94 | 68 |
| reward +2 | 0.81 | 0.64 | ~8 | 4% | 1.86% | 22.1% | 5.4 | 79 | 59 |
| penalty −25 | 0.71 | 0.51 | never | 34% | 1.80% | 22.5% | 5.6 | 98 | 77 |
| penalty −35 | 0.73 | 0.52 | never | 31% | 1.89% | 23.0% | 5.4 | 98 | 69 |
| start 50 | 0.72 | 0.52 | never | 30% | 1.81% | 21.7% | 5.3 | 96 | 65 |
| start 100 | 0.70 | 0.50 | never | 46% | 1.71% | 21.4% | 5.2 | 99 | 92 |
| fade half-life 14 d | 0.71 | 0.49 | never | 37% | 1.91% | 23.4% | 5.9 | 98 | 82 |
| fade half-life 60 d | 0.71 | 0.50 | never | 39% | 1.89% | 23.1% | 5.5 | 99 | 79 |
| 2 reports needed (cab of 3–4) | 0.69 | 0.47 | never | 46% | 0.79% | 11.5% | 1.7 | 98 | 88 |
| reporter must have checked in | 0.67 | 0.44 | never | 50% | 0.85% | 12.7% | 2.9 | 99 | 88 |
| reports cap: 3 per reporter per 30 d | 0.71 | 0.52 | never | 40% | 1.15% | 15.9% | 1.9 | 98 | 85 |
| confirm no longer shields (only check-in does) | 0.77 | 0.54 | 4/10 seeds | 23% | **4.36%** | **49.6%** | 13.0 | 70 | 78 |
| reward only if someone else confirms | 0.72 | 0.51 | never | 33% | 1.80% | 22.0% | 5.3 | 98 | 78 |
| reward only with GPS check-in | 0.82 | 0.60 | 9/10 seeds | 11% | 1.86% | 23.0% | 5.5 | 75 | **65** (farmer 100) |
| one reward per same group per week | 0.71 | 0.50 | never | 37% | 1.88% | 23.6% | 5.6 | 98 | 80 (farmer 98) |
| rewards fade too (60 d) | 0.71 | 0.44 | never | 19% | 1.82% | 22.7% | 5.3 | 97 | 78 |
| Bayesian ratio `100·(rides+7)/(rides+2·no-shows+late+10)` | 0.80 | 0.61 | 6/10 seeds | 0% | 1.85% | 23.3% | 5.6 | 79 | 67 |
| *behaviour:* confirm reminder (forgetful 20 → 60%) | 0.77 | 0.58 | 3/10 seeds | 38% | 1.14% | 16.1% | 3.6 | 98 | 95 |
| **R1:** no shield + 2 reports + cap 3 | 0.71 | 0.52 | never | 43% | 1.06% | 15.6% | 1.6 | 90 | 89 |
| **R1+R2:** … + reward +5 | 0.82 | 0.61 | 7/10 seeds | 16% | 1.10% | 16.3% | 1.6 | 75 | 80 |
| **R1+R2+R3:** … + reminder | **0.87** | **0.69** | **10/10, median 5** | 15% | **1.01%** | **14.9%** | **1.6** | **74** | **93** |
| … + one reward per same group per week (`fix_all`) | 0.88 | 0.70 | 10/10, median 5 | 14% | 0.99% | 14.9% | 1.7 | 74 | 93 |

Recovery and side effects of the main candidates:

| | Current | R1+R2+R3 | Bayesian |
|---|---|---|---|
| Reformed rider: weeks to within 5 of reliable median | 3.9 | 5.4 | 6.3 |
| Reformed rider at week 10 | 97 | 89 | 70 |
| Chronic at week 10 (share ≥ 70) | 38 (12%) | 42 (10%) | 49 (1%) |
| No-shows that are penalised | 46% | 34% | 44% |
| … that escape by tapping confirm while reported | 14.4% | 5.6% | 15.1% |
| Flaky at week 10 | 82 | 74 | 66 |
| Reliable at week 10 | 99 | 98 | 84 |

Full tables are in `tables.md` (normal demand) and `tables_hd.md` (double demand). At double demand the package gives AUC 0.87 and false −20 0.69%, against 0.71 and 2.08% for the current rules.

## 4. What works and what does not

**Works**

- Pushing chronic no-shows down: they are clearly separated within 3 weeks.
- GPS check-in: a rider who checks in can never be falsely penalised.
- The T20 regroup: nobody is dropped for their score.
- Newcomers at 70 are not disadvantaged.
- Fast recovery for a reformed rider.

**Does not work**

- **Confirming cancels a report**, so liars never lose points. Gamers end at 98.
- **Everyone above "chronic" ends at 100**, so 100 carries little information.
- **Silent honest riders** carry the false penalties: 7% per ride.
- **One malicious reporter** costs about 5 honest students 20 points each per term.
- **Score ordering has almost no effect on who rides with no-shows** at realistic campus demand.
- **Bigger penalties, a different start, or a different fade half-life** change little or make things worse.
- **"Reporter must have checked in"** halves false penalties but also halves the no-shows that get caught (46% → 21%).
- **"Reward only with check-in"** can be farmed at the campus gate, and it hurts honest forgetful riders.

## 5. Recommendations, ranked

**1. A tap on "I took this ride" must no longer cancel a report. Only a GPS check-in does. In the same change, require 2 reports in cabs of 3–4, and count each reporter's reports at most 3 times per 30 days.**

- Rule, in `Store.settle`: a member loses `NO_SHOW_PENALTY` when they did not check in and at least `min(2, members − 1)` distinct co-riders reported them. Only reports from reporters with fewer than 3 counted reports in the last 30 days count. A member gains the reward when they confirmed or checked in and were not penalised.
- Why the safeguards are needed: removing the shield alone pushes false penalties to 4.4% and 50% of honest students. That is why it must come together with the 2-report rule and the cap.
- Measured against the current rules:

  | Measure | Current | With R1 |
  |---|---|---|
  | No-shows escaping by tapping confirm | 14.4% | 6.2% |
  | False −20 per honest ride | 1.79% | 1.06% |
  | Honest students ever falsely hit | 22.5% | 15.6% |
  | False −20s per malicious reporter | 5.2 | 1.6 |
  | Gamer score | 98 | 90 |

  AUC is unchanged on its own (0.71), because the ceiling hides the change. That is why R2 is needed.

**2. Lower the ride reward from +10 to +5 (`RODE_REWARD = 5`).**

- Alone:
  - AUC goes from 0.71 to 0.79.
  - Bad types at 100 go from 37% to 16%.
- With R1:
  - AUC 0.82, Spearman 0.61.
  - Gamer 98 → 75 and flaky 82 → 75, while reliable stays at 98.
- Cost:
  - A reformed rider needs 5.3 instead of 3.9 weeks to catch up.
  - Silent honest riders drift down. R3 fixes this.

**3. Remind riders after every ride to tap "I took this ride" or check in.** For example, a notification at departure + 30 min and again at + 90 min, before settlement at + 2 h.

- Modelled as forgetful riders confirming 60% instead of 20% of the time.
- Alone:
  - Forgetful riders 81 → 95.
  - False −20s 1.79% → 1.14%.
  - AUC 0.71 → 0.77.
- With R1 and R2:
  - **AUC 0.87**, reaching 0.8 by about week 5 in all 10 seeds.
  - **Spearman 0.69**, against a perfect-knowledge ceiling of 0.71.
  - False −20 1.01%; honest students ever hit 14.9%.
  - Gamer 74, flaky 74, forgetful 93, reliable 98.

**4. (Smaller) Limit farming.** Give at most one reward per week for riding with exactly the same group, using `(member, set of co-riders)` as the key. In the package this lowers farmers from 96 to 92, with no cost to anyone else.

- Farming pairs remain the hardest case: they are 92 even with everything on.
- A real fix needs proof the cab actually ran, for example a check-in at the *drop* point, or a weekly cap on rewarded rides. These were not tested.

**5. Be honest about what the score is for.**

- At campus demand it barely changes who rides with a no-show (14.4% vs 14.3% with no score at all).
- Its real value is as a visible record and a deterrent. If you want reliable riders protected, use the score where it bites:
  - warn the co-riders of a rider below some threshold, or
  - limit peak-hour booking for riders below about 30.
- These ideas were not tested.

**Don't:**

- raise the no-show penalty;
- start new students at 100;
- tune the fade half-life;
- require the reporter to have checked in;
- make check-in the only way to earn the reward.

The **Bayesian ratio** (AUC 0.80, no ceiling at all) is a reasonable alternative if you prefer a score that never saturates. It is slower to forgive: a reformed rider is only back to 70 by week 10.

## 6. Caveats

- **Behaviour probabilities are guesses.** That covers turn-up rates, confirm and check-in habits, reporting rates and the 2% wrong-report rate. The direction of the results held across check-in sensitivity runs. The exact numbers depend on these guesses, especially the false-penalty rates, which scale with how often honest riders report each other wrongly.
- **People adapt.** Gamers and farmers were modelled with fixed strategies. Real ones adapt; for example, they would start checking in at the campus gate.
- **No cancellation by rejection.** Riders here never refuse a group. Messaging, acceptance and reveal (T9, T16) were not modelled.
- **Expired requests were cleaned up by the simulation.** Waiting requests whose last slot had passed were set to `cancelled` with a direct SQL update. The app itself never expires them; nothing else touched the database directly.
- **Code oddities seen while reading** (not bugs that change the results):
  - Any score-log entry, including the 0-point `cancel_waiting` and `cancel_early` notes, restarts the fade clock, and the fraction of a point already accrued is lost.
  - A gap of exactly 1 point below 70 snaps back to 70 on the next read.
- **One term, one campus model.** Different demand changes the matching numbers. At double demand the score matters a little more (oracle 15.4% vs 17.2% no-show exposure).

## 7. Reproduce

```
cd /private/tmp/claude-501/-Users-jils-Projects-ai-assisted/5414d636-86c6-402e-9975-265501c646ad/scratchpad
APP_DIR=/path/to/cs437-9-hack python3 credsim/sim.py --seeds 10            # all variants -> credsim/results.jsonl (appends)
python3 credsim/sim.py --seeds 4 --variants base,fix_all --scale 2 --out credsim/results_hd.jsonl
python3 credsim/report.py                      # -> tables.md + PNG charts
python3 credsim/report.py credsim/results_hd.jsonl   # -> tables_hd.md
python3 credsim/probe_crowding.py 1.0          # how often more riders than one cab want a slot
```

- The scripts are not in the repo; `APP_DIR` points them at a checkout. Use a Python that has matplotlib for the charts; the system `python3` (3.9) does.
- Files:
  - `sim.py`: simulation and variants
  - `report.py`: tables and charts
  - `probe_crowding.py`: crowd-size probe
  - `results.jsonl`, `results_hd.jsonl`: raw results per run
  - `tables.md`, `tables_hd.md`: tables
  - `scores_*.png`, `auc_by_variant*.png`: charts
