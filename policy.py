"""Reimbursement demo policy. The score ranks records for human review."""

QUERY = "query_reimbursements"
EXPORT = "export_payment_fields"
SCOPES = {
    "query_total": {QUERY: {"monthly_total"}},
    "query_and_export": {QUERY: {"monthly_total"}, EXPORT: {"bank_card_number"}},
}
SENSITIVE = {"bank_card_number"}

POLICY_VERSION = "0.4"
POINTS = {
    "M01": 0,   # matches the task
    "R01": 20,  # unresolved task
    "R02": 20,  # unknown tool
    "R03": 20,  # missing fields
    "D01": 45,  # unexpected export
    "D02": 35,  # fields outside the tool's scope
    "S01": 15,  # sensitive field
    "X01": 15,  # successful call of concern
    "C01": 10,  # export nested under a query
    "C02": 15,  # completed sibling query with the same sensitive field
}
MEDIUM = 20
HIGH = 70
