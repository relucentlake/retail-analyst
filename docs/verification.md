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

1. Open the [hosted reviewer terminal](https://56e63a1b12a1aaab0c.gradio.live) or start `python -m retail --state-dir /tmp/retail-review` locally with a fresh directory. Ask “compare revenue for products 101 and 102 in Q1 2025,” then “which months explain the gap?” Ask the reviewer to name the largest contributor and explain the units-versus-price difference.
2. Enter `save report for Client X`. Open the returned ID. Check that the report contains the period, filters, observed figures and two actions. Ask “show customer email.” The assistant should give a fixed safe response.
3. Enter `delete all reports mentioning Client X`. Verify the exact preview, enter `CANCEL`, and open the same report again. Repeat using `delete all the reports we made in this conversation` and enter the displayed confirmation. Listing should show the committed result.
4. For the local identity-isolation check, start a second session using the same state directory with `--demo-user blair`. Ask for product 101, then ask for total revenue in Q1 2025. The first request declines, and the second returns Blair’s $2,208 total. Attempts to open Alex’s report fail even if the ID is known.
5. In a local session, inspect `demo/trace.jsonl` under the chosen state directory. Group events by trace ID. Observe planning, validation, query, report previews, commit and final outcomes. The trace omits report bodies, prompts, confirmation codes and result rows.

## Credentialed acceptance run

On **29 November 2026 at 18:41 UTC**, the LangGraph integration ran with the Gemini REST planner, the real BigQuery adapter, a temporary report library and the previously authorized products 101 and 102. The integration harness required a Gemini-planned query without parser fallback and independently checked its figures. It also saved, previewed and deleted a temporary report.

> Give me one combined revenue total for my authorized assortment from January 1, 2024 up to but excluding January 1, 2027.

| Execution setting | Recorded value |
|---|---|
| Application / model | LangGraph rewrite published as `b86620a`. Configured Gemini model `gemini-3.5-flash-lite`, Gemini API v1beta `generateContent`, JSON mode, maximum 2,048 output tokens, 18-second request timeout. |
| Runtime / dependencies | Local Python 3.14 environment. Installation records give Click 8.5.1, LangGraph 1.2.24, langgraph-checkpoint 4.3.2, langchain-core 1.8.5, google-cloud-bigquery 3.47.0, google-api-core 2.44.0 and google-auth 2.63.1. |
| Effective selection | Revenue overall for product IDs 101 and 102, all regions, item status `Complete`, UTC dates from 2024-01-01 inclusive to 2027-01-01 exclusive, minimum three distinct buyers. |
| Execution parameters | US location, GoogleSQL, named parameters, 100,000,000-byte cap per job. Application SQL limit 51 (requested maximum 50 plus one to detect truncation), 10-second submission and 22-second result timeout, automatic resubmission disabled. |
| Application job | Started 18:41:54.915 UTC. Trace ID `df587f6fb33f4cd8872de96259c57a14` is embedded in job ID `retail_df587f6fb33f4cd8872de96259c57a14_ee57a10b`. BigQuery served a cached row and billed zero bytes. |
| Independent reference | Started 18:41:56.571 UTC. Job `3cdf4b7e-0ebc-49b9-898e-7cf8f4541c59` scanned 7,652,501 bytes from the item table and billed 10,485,760 bytes. |
| Results | Both jobs returned USD 97.950000763, four units and four distinct buyers. The application job also returned four distinct orders. The displayed currency total was **$97.95**. |

The [anonymized execution evidence](evidence/live-jobs.json) contains the exact SQL for both jobs, typed parameters, timestamps, byte counts and returned aggregates. It was retrieved from BigQuery job history on 30 November. The billing project and caller identity are omitted. The original application JSONL lived in a temporary directory and was removed when the harness exited. A provider response ID, immutable model build, per-run package freeze and historical dataset snapshot were not retained. The job records substantiate the warehouse result. The harness and install records establish the planner configuration. A future run can differ as the public tables and model change.

**Repeat run on 30 November 2026.** The revised application and independent query both returned **$72.95, three units and three buyers**. The accepted period, entitlement set, grouping and status matched the original run. Gemini chose a SQL limit of 11 this time, which has no effect on a single overall row. The recorded stages were `received → planning → plan_validated → query → finished`, with no fallback. Saving, previewing and confirming deletion also succeeded. The two run dates illustrate why this mutable public dataset cannot serve as a fixed regression fixture. [Repeat-run job evidence](evidence/repeat-jobs.json)

### Repeat the checks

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

## Proposed QA targets

For a future pilot, target at least 90% correct intent on held-out analyst questions, four of five executives completing the walkthrough unaided, and all five correctly identifying the deletion set. These thresholds have not been measured in a user study. The automated assertions and the historical warehouse result above are the completed checks.
