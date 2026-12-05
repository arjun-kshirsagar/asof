"""Fundamental line items -> XBRL concepts, in priority order.

Filers change tags over time (ASC 606 moved most revenue to
RevenueFromContractWithCustomerExcludingAssessedTax in 2018), so each item is a
fallback list. Extend this as coverage gaps show up; don't guess per company.
"""

CONCEPTS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "RevenuesNetOfInterestExpense",  # banks' total net revenue
    ],
    "operating_income": ["OperatingIncomeLoss"],
    # Many filers (Target until 2019, Thermo Fisher until 2022) tagged net income only as
    # "available to common stockholders". It differs from NetIncomeLoss by preferred
    # dividends, which is immaterial for most S&P 500 companies but is still a difference.
    "net_income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "cfo": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PaymentsForCapitalImprovements",
    ],
    "total_assets": ["Assets"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    # Post-2018 filers often tag only the total including restricted cash (usually small).
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    # LongTermDebt includes the current portion; the fallbacks may exclude it or include
    # finance leases. Close enough for leverage ratios, not for exact EV.
    "long_term_debt": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtNoncurrent"],
    "shares_outstanding": ["CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"],
    # Weighted average, so only directly reported quarters are usable (not additive).
    # Fallback share count for filers that only tag per-class shares (e.g. Meta).
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense"],
}
