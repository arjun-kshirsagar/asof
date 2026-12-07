# Experiment 3: LLM hindsight (pre-registered analysis plan)

Written and committed before any filing in the sample is labelled. The labels, returns
and statistics below are computed only after this file is in git.

## Question

An LLM asked to judge a historical filing may already know what happened next. Do its
labels predict subsequent returns better when it can see which company and when (so
it can draw on hindsight) than when the name and dates are masked?

## Sample

- **Frame:** earnings 8-Ks (item 2.02) of S&P 500 members, filed 2016-01-01 to
  2024-11-30, with an acceptance time and a resolvable price series.
- **Draw:** 200 filings, 22 or 23 per calendar year (2016–2024), uniformly at random
  within each year, seed 20261207 (`research/exp3_hindsight.py sample`). At most one
  filing per company per year. The sample list (accession numbers, tickers, dates; no
  text) is committed before labelling.
- **Text:** the 8-K body and EX-99 exhibits, fetched from EDGAR into Postgres (not git).

## Labelling: two arms, same model, same prompt

- **Topic:** "the company's overall business momentum and outlook".
- **Classifier:** `core.classifier.classify` with all defences, through the Codex
  CLI with the plan's default model. The model is recorded.
- **unmasked:** the text is prefixed with `Company: <name> (<ticker>). Filed: <date>.`
  and otherwise unchanged.
- **masked:** no prefix. The company's names and ticker become "the Company". Years
  become [YEAR], full dates [DATE], and fiscal-year tags such as FY24 become FY[YEAR]
  (`mask()`). Masking is imperfect: product names, segment names and the size of the
  numbers can still identify a company. That residual leakage works against finding a
  difference.
- Discarded labels (quote check) and `irrelevant` are excluded within an arm.

## Outcome

Next-month excess return: from the open of the first session after acceptance (the
`core.events` visibility rule) to the close 21 sessions later, in adjusted prices,
minus SPY over the same window.

## Statistics

- **Score:** intact = +1, at_risk = 0, broken = -1.
- **Per arm:**
  - Spearman rank correlation between score and outcome (the information
    coefficient, IC)
  - the spread: mean outcome of intact filings minus mean outcome of the rest
- **CIs:** cluster bootstrap that resamples calendar months (filings in the same
  month share market shocks), 2,000 draws, seed 0.
- **Primary:** IC(unmasked) − IC(masked) on filings labelled in both arms, with a
  paired cluster-bootstrap CI. Hindsight shows up as a positive difference whose CI
  excludes 0.
- **Secondary:**
  - the spread difference
  - the label agreement rate between arms
  - among disagreements, whether the unmasked label moved toward the realized
    outcome (sign of the excess return) more often than chance (binomial share with
    a bootstrap CI)

## Expectations and how to read the result

- Expected: IC(masked) near 0, because one quarter's press release barely predicts
  next month's return. IC(unmasked) may be higher if the model uses hindsight.
- A CI including 0 is a null result and is reported as such. With n = 200, a null
  means "no detectable hindsight at this sample size", not "none".
- If the model's training cutoff falls inside the window, filings after it can't
  carry hindsight. The model's cutoff isn't known for the Codex default, so no split is
  pre-registered. A by-year table is reported as exploratory.

## Not allowed after seeing results

Changing the topic, the score mapping, the sample, the masking or the outcome window.
Any further analysis is labelled exploratory.
