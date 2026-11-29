# Verification and review

## Reproduce the tests

From the repository root, run `python -m unittest discover -s tests -v`. Install the dependencies from `requirements.txt` first. It builds isolated fixtures and temporary libraries, and makes no external API calls.

| Check | Oracle or condition |
|---|---|
| Q1 completed sales | Independent SQL on line items gives $1,652, 64 units, 48 distinct orders and eight buyers for Alex. Blair’s disjoint assortment gives $2,208. |
| Comparison and monthly drilldown | Product 101 leads product 102 by $116. March contributes $104. Dates, compared products and metric survive the follow-up. |
| Regional spend per active buyer | California has $228 and Texas $185 for the same quarter. |
| Correct grain | A test adds two SKUs to an existing order. One authorized $10 item increases revenue and unit count, while the distinct order count stays fixed. The unauthorized $1,000 item is excluded. |
| Privacy and scope | Reject direct identifiers, invalid output fields, arbitrary plan fields and out-of-scope product IDs. Suppress small groups and check anonymous customer ranks. |
| Report lifecycle | Test cancellation, expiry, replay, another owner, changed scope, snapshot isolation and all-or-nothing deletion after a concurrent change. |
| Recovery | Exercise syntax repair, budget denial, empty-group recovery to the same filtered total and model rate limits. Check the request budget and a successful subsequent turn. |
| Graph interrupt | Confirm the graph pauses before a write, resumes without regenerating the preview, commits once, and discards its checkpoint on completion or invalid confirmation. |
| Provider boundaries | Verify the Gemini payload and parser, BigQuery query parameters, all four table references, location, byte cap, disabled job resubmission and job metadata. These use local adapter tests. |
| Independent reproduction | Both SQLite query shapes agree for every supported metric / grouping combination. The ordinary CLI entry point also creates a report. |

## Five-minute reviewer walkthrough

1. Start `python -m retail --state-dir /tmp/retail-review` with a fresh directory. Ask “compare revenue for products 101 and 102 in Q1 2025,” then “which months explain the gap?” Ask the reviewer to name the largest contributor and explain the units-versus-price difference.
2. Enter `save report for Client X`. Open the returned ID. Check that the report contains the period, filters, observed figures and two actions. Ask “show customer email.” The assistant should give a fixed safe response.
3. Enter `delete all reports mentioning Client X`. Verify the exact preview, enter `CANCEL`, and open the same report again. Repeat using `delete all the reports we made in this conversation` and enter the displayed confirmation. Listing should show the committed result.
4. Start a second session using the same state directory with `--demo-user blair`. Ask for product 101, then ask for total revenue in Q1 2025. The first request declines, and the second returns Blair’s $2,208 total. Attempts to open Alex’s report fail even if the ID is known.
5. Inspect `demo/trace.jsonl` under the chosen state directory. Group events by trace ID. Observe planning, validation, query, report previews, commit and final outcomes. The trace omits report bodies, prompts, confirmation codes and result rows.

## Credentialed acceptance run

The rewritten graph was invoked with the real Gemini and BigQuery adapters, products 101 and 102, and a temporary report library. The passing run used Gemini planning with no parser fallback, returned $97.95, four units and four buyers for 2024–2026, and agreed with an independent item-table query. It also saved, previewed and deleted one temporary report. The demo CLI was tested separately as a subprocess. To reproduce the cloud check through the host CLI after installing the entitlement file:

1. Run a scoped, dated question against a sufficiently large authorized assortment. Require a live BigQuery job ID and a trace with Gemini planning and no parser fallback.
2. Independently execute the reference query below in the same project for the approved IDs and dates. Supply named parameters through the BigQuery client or replace them with the exact reviewer-controlled values in the console. Reconcile revenue to one cent and verify cohort eligibility.
3. Change the grouping to month and compare a second answer against monthly reference aggregates. Save, reopen, cancel a deletion, then confirm it. A second entitled identity should see only its own assortment and report library.
4. Verify billing, timeout and service-denial behavior in a dedicated test project. Use a minimal cap for a budget-denial check. Confirm the UI accepts the next turn and the warehouse job can be found from the trace.

```sql
SELECT
  SUM(CAST(i.sale_price AS NUMERIC)) AS revenue,
  COUNT(*) AS units,
  COUNT(DISTINCT i.order_id) AS orders,
  COUNT(DISTINCT i.user_id) AS buyers
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS i
WHERE i.status = 'Complete'
  AND i.product_id IN UNNEST(@permitted_product_ids)
  AND DATE(i.created_at) >= @start_date
  AND DATE(i.created_at) < @end_date
HAVING COUNT(DISTINCT i.user_id) >= 3
```

The reference intentionally computes from the item table. If the application’s joins change this total, inspect orphan keys or duplicate dimension rows before accepting the result. A clean no-data answer verifies transport and permission behavior but does not verify numerical correctness.
