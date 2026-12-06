-- Point-in-time fundamentals store.
-- One row per (fact, filing): the same period appears again in later filings as a
-- comparative or restatement, and we keep every version with the date it became public.

CREATE TABLE IF NOT EXISTS companies (
    cik         integer PRIMARY KEY,
    ticker      text NOT NULL,
    name        text
);
CREATE INDEX IF NOT EXISTS companies_ticker_idx ON companies (ticker);

CREATE TABLE IF NOT EXISTS facts (
    cik           integer NOT NULL REFERENCES companies (cik),
    taxonomy      text    NOT NULL,          -- us-gaap, dei, ...
    concept       text    NOT NULL,          -- e.g. Revenues
    unit          text    NOT NULL,          -- USD, shares, USD/shares
    period_start  date,                      -- NULL for instant facts (balance sheet)
    period_end    date    NOT NULL,
    value         numeric NOT NULL,
    accn          text    NOT NULL,          -- accession number of the filing
    form          text    NOT NULL,          -- 10-Q, 10-K, 10-K/A, ...
    fy            integer,
    fp            text,
    filed         date    NOT NULL,          -- when this value became public
    frame         text,
    duration_days integer GENERATED ALWAYS AS (period_end - period_start) STORED,
    CONSTRAINT facts_natural_key UNIQUE NULLS NOT DISTINCT
        (cik, taxonomy, concept, unit, period_start, period_end, accn)
);

-- The as-of rule: "latest value filed before date D". Every query goes through this index.
CREATE INDEX IF NOT EXISTS facts_asof_idx ON facts (cik, concept, filed);
CREATE INDEX IF NOT EXISTS facts_period_idx ON facts (cik, concept, period_end);

CREATE TABLE IF NOT EXISTS ingest_log (
    id          bigserial PRIMARY KEY,
    cik         integer NOT NULL,
    source      text    NOT NULL,
    fetched_at  timestamptz NOT NULL DEFAULT now(),
    n_rows      integer NOT NULL,
    n_new       integer NOT NULL
);

-- Daily bars. Keyed by source too, so providers can be compared side by side.
-- adj_close is adjusted with today's knowledge of splits/dividends: use it for
-- returns only. Price-level metrics use close.
CREATE TABLE IF NOT EXISTS prices (
    ticker      text    NOT NULL,
    date        date    NOT NULL,
    open        numeric,
    high        numeric,
    low         numeric,
    close       numeric NOT NULL,
    adj_close   numeric NOT NULL,
    volume      bigint,
    source      text    NOT NULL,
    fetched_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (ticker, date, source)
);
-- Index membership intervals, [start_date, end_date). end_date NULL = still a member.
-- Keyed by ticker as it was at the time (FB until 2022-06-09, then META);
-- mapping tickers to companies over time is the CIK layer's job.
CREATE TABLE IF NOT EXISTS index_membership (
    index_name  text NOT NULL,
    ticker      text NOT NULL,
    start_date  date NOT NULL,
    end_date    date,
    source      text NOT NULL,
    PRIMARY KEY (index_name, ticker, start_date),
    CHECK (end_date IS NULL OR end_date > start_date)
);
CREATE INDEX IF NOT EXISTS index_membership_dates_idx ON index_membership (index_name, start_date, end_date);

-- Company metadata from the EDGAR submissions API.
ALTER TABLE companies ADD COLUMN IF NOT EXISTS sic text;
ALTER TABLE companies ADD COLUMN IF NOT EXISTS current_tickers text[];
ALTER TABLE companies ADD COLUMN IF NOT EXISTS former_names jsonb;
ALTER TABLE companies ADD COLUMN IF NOT EXISTS submissions_fetched_at timestamptz;

-- Filing index (all forms) from the submissions API. Used to validate ticker->CIK
-- mappings and, for 8-Ks, as the event stream.
-- accepted_at is EDGAR's acceptanceDateTime as published; check its timezone before
-- using it for intraday visibility.
CREATE TABLE IF NOT EXISTS filings (
    cik          integer NOT NULL,
    accn         text    NOT NULL,
    form         text    NOT NULL,
    filed        date    NOT NULL,
    accepted_at  timestamptz,
    report_date  date,
    items        text,
    primary_doc  text,
    PRIMARY KEY (cik, accn)
);
CREATE INDEX IF NOT EXISTS filings_cik_form_filed_idx ON filings (cik, form, filed);

-- Which company a ticker meant during each index-membership interval. One interval
-- can map to several CIKs in sequence (re-domiciles, merger holdcos), one row each.
-- status: ok | name_mismatch | partial | unresolved | override | no_sec_data
CREATE TABLE IF NOT EXISTS ticker_cik (
    ticker            text NOT NULL,
    start_date        date NOT NULL,
    end_date          date,
    membership_start  date NOT NULL,
    cik               integer,
    status            text NOT NULL,
    method            text,
    evidence          jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (ticker, start_date)
);

-- Which price series stands for each index-membership interval, and why. Bars live in
-- `prices` under `symbol`. status: ok | partial | missing | rejected_reused
CREATE TABLE IF NOT EXISTS price_series (
    ticker            text NOT NULL,
    membership_start  date NOT NULL,
    membership_end    date,
    symbol            text,
    source            text NOT NULL,
    reason            text NOT NULL,
    status            text NOT NULL,
    coverage          real,
    first_date        date,
    last_date         date,
    review            text,
    PRIMARY KEY (ticker, membership_start, source)
);

-- Text of selected filing documents (the 8-K body and EX-99 exhibits), fetched on
-- demand. Lives in Postgres only; never in git.
CREATE TABLE IF NOT EXISTS filing_docs (
    cik         integer NOT NULL,
    accn        text    NOT NULL,
    seq         integer NOT NULL,
    doc_type    text    NOT NULL,
    filename    text,
    text        text    NOT NULL,
    fetched_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cik, accn, seq)
);

-- 8-Ks attributed to index members: a filing belongs to the ticker whose CIK segment
-- covers its filing date.
CREATE OR REPLACE VIEW member_8k AS
SELECT t.ticker, t.membership_start, f.cik, f.accn, f.form, f.filed, f.accepted_at, f.items, f.primary_doc
FROM filings f
JOIN ticker_cik t ON t.cik = f.cik AND f.filed >= t.start_date AND (t.end_date IS NULL OR f.filed < t.end_date)
WHERE f.form IN ('8-K', '8-K/A');

-- LLM labels on filings (T16). One row per (filing, topic, prompt variant, model).
-- visible_at is when the filing became public (acceptance time), so readers apply the
-- same point-in-time rule as for 8-Ks. label is NULL when the quote check discarded it.
CREATE TABLE IF NOT EXISTS filing_labels (
    cik          integer     NOT NULL,
    accn         text        NOT NULL,
    topic        text        NOT NULL,
    variant      text        NOT NULL,   -- defences + masking, e.g. 'separation+structured+quote_check'
    provider     text        NOT NULL,
    model        text        NOT NULL,
    label        text,
    raw_label    text,
    quote        text,
    reason       text,
    status       text        NOT NULL,
    truncated    boolean     NOT NULL,
    visible_at   timestamptz,
    filed        date        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cik, accn, topic, variant, provider, model)
);
CREATE INDEX IF NOT EXISTS filing_labels_lookup_idx ON filing_labels (cik, topic, label, filed);
