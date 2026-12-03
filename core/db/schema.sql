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
