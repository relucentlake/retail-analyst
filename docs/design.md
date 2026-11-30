# Retail analysis assistant — technical design

## Decision and scope

OpsFleet’s executives need reproducible answers to follow-up questions. A retail analyst must be able to explain which sales counted, whose products were visible, and how each figure was computed. The unit of work is a validated analysis plan with a bounded result set. This also gives a report a definition that can be rerun.

| Assignment requirement | Working implementation | Production design |
|---|---|---|
| Hybrid intelligence | Four illustrative question / SQL / report examples retrieved by keyword for the live planner | Analyst-reviewed, versioned trios, filtered hybrid retrieval, retirement and rollback |
| Analysis scope, product access, PII | Typed plans, pre-aggregation product filter, safe dimensions, output validation, anonymous ranks | SSO, separate broker identity, authorized views, entitlement revocation and privacy review |
| Destructive operations | Owned report preview, explicit expiring confirmation, atomic exact-set delete | Durable challenges, row-level security, idempotent receipts and audit outbox |
| Continuous improvement | Conversation carries the last plan | Editable user preferences and an evaluated system feedback loop |
| Resilience | One model call, bounded parser fallback, timeouts, scan caps, one SQL repair or empty-result recovery | Turn quotas, circuit breakers, admission control, degraded reads |
| Quality and UX | Executable regression suite, numerical reference checks and review script | Held-out analyst tasks, evidence scoring, usability sessions and deployment gates |
| Observability | Per-turn JSON events, query job IDs, template fingerprints, latency, errors and rows | Distributed traces, cost monitoring, privacy-safe debugging and alerts |
| Persona management | Fixed factual report renderer | Editor UI, constrained style schema, preview, versioning and rollback without deployment |

The [architecture diagram](architecture.md) shows the services and communication. The [review guide](verification.md) includes runnable checks and fixture values.

## Metric contract

The source grain is one order item. Join the order on both order and customer key, the product on product ID, and the customer on user ID. Under the dataset’s expected unique dimension keys, an item contributes its sale price once. A product entitlement predicate runs before any aggregation. Thus a mixed-product order contributes only its permitted line items. Counting distinct orders or buyers at this grain avoids double counting within a group. Counts across products or months can overlap.

Sales are USD realized item prices for items currently marked `Complete`, attributed to the UTC creation date of the item. Returned, cancelled and in-flight items are excluded. This is a current-status sales measure. Refund-date accounting, taxes, shipping and historical status snapshots would require additional definitions or sources. Spend per buyer divides completed sales by distinct active buyers in the selected scope. Average unit price divides sales by completed units. Revenue per order divides scoped completed sales by distinct orders containing those items. “Last two months” means the two complete calendar months preceding the current UTC month. Monthly grouping requires a separate request. Dates have an inclusive start and exclusive end internally. The CLI displays both inclusive boundaries.

Supported dimensions are calendar month, product ID, US state, and month crossed with product or state. Country-level requests such as “revenue in US” require clarification. Choose named US states or an all-region total. Non-US and unrecognized regions share the safe label “Other” in a regional breakdown. Customer rankings expose answer-local ranks and spending within a cohort of at least five buyers. Grouped analyses require three distinct buyers. The system discloses truncated result sets and limits monthly gap comparisons to months with both groups. These thresholds are prototype assumptions. Individual spending ranks and repeated overlapping queries require a privacy-policy decision before customer deployment.

For “why,” the prototype reports descriptive differences in price and units. For example, product 101 can earn more revenue with a lower average selling price if it sells enough additional units. Price, units and timing follow from the rows. Claims about marketing, product quality or customer motivation need additional evidence. For “churn,” the agent asks for an inactivity rule and cohort definition. Product filters currently accept numeric catalog IDs. An approved alias resolver could support names while preserving scope.

## Service and framework choices

| Component | Choice and reason |
|---|---|
| Client and orchestration | Click handles terminal input. A compiled LangGraph StateGraph routes each turn through the application’s policy checks, plan validation, query execution and rendering. A bounded query edge handles one repair or coarser aggregate. An interrupt separates the deletion preview from its transactional commit. |
| Planner | Gemini Flash-Lite through the `generateContent` REST interface. Its job is short structured interpretation. The administrator can select another compatible Gemini model and run the same evaluations. The prototype requests JSON mode with `responseMimeType=application/json`. Gemini returns an untrusted JSON candidate. The application checks intent, fields, allowed values, dates, product grants and the requested product set before creating an executable typed plan. Sending a JSON Schema to the provider could reduce malformed candidates. Local validation remains mandatory. |
| Warehouse | BigQuery already hosts the four required tables. A dedicated broker owns parameter binding, data rules, job location, timeouts and scan caps. Production authorized views remove PII columns from the runtime read surface. |
| Compute and identity | Cloud Run hosts stateless API, broker and library services. IAP handles corporate sign-in. Each service has its own identity and narrow permissions. End-user identity comes from a verified assertion. |
| Stateful records | SQLite provides local ACID transactions. Production Cloud SQL for PostgreSQL holds tenant-scoped reports, confirmations, grant revisions, preferences and session state. A single transaction can consume a challenge and record the deletion. |
| Knowledge | Cloud Storage holds immutable reviewed trio revisions. Full-text search and pgvector share the PostgreSQL store at initial scale. Exact keyword matches help with retail terms, embeddings help with paraphrases. Reconsider a separate index when measured load warrants it. |
| Telemetry | OpenTelemetry spans connect the conversation and warehouse job. Cloud Logging, Trace and Monitoring support investigation without collecting customer fields. Audit events have restricted access separate from routine performance metrics. |

### Framework experience

I developed an enterprise RAG system that combined BM25 with dense retrieval, fine-tuned multilingual embeddings and a cross-encoder reranker. Search respected document access controls across several sources. Query rewriting, context optimization and citation validation helped improve retrieval recall by 27 percentage points and user resolution by 23 percentage points. That experience informs the Golden Bucket design here. An example must be eligible before ranking, and its historical figures cannot serve as evidence for today's answer.

For a multilingual voice agent, I used ReAct orchestration, hierarchical tool routing and conversation state tracking. The agent achieved 85% task success and nearly tripled automated call resolution. In this assignment I chose LangGraph to make tool decisions inspectable. A follow-up carries the accepted plan, a query can take one recovery edge, and a deletion pauses for the executive before the commit step. Click exposes those paths through the terminal.

I also built an evaluation platform with a human-calibrated LLM judge, reproducible regression suites and drift detection. For this assistant I use direct SQL as the numerical oracle and deterministic tests for permissions and deletion. Analyst judgment belongs in the held-out evaluation of interpretation and report usefulness. The impact figures above come from my earlier projects.

## Hybrid intelligence and the learning loop

A historical trio stores a question, reference SQL and analyst report plus tenant visibility, metric version, schema revision, creation date, reviewer, and permitted uses. The source bucket has separate drafting and approved prefixes. Only an analyst reviewer can promote a revision. Ingestion validates the SQL against the semantic catalog, checks the report against a snapshot result, removes identifiers and retains the method, definitions and caveats. The worker indexes an approved revision under a stable ID. Replayed events are idempotent. Retiring a revision tombstones its search entry. The API checks the active revision when serving it, including during index lag.

The production encoder is Vertex AI `gemini-embedding-001` with output dimensionality explicitly set to **768**. The worker uses `RETRIEVAL_DOCUMENT` for approved methods. The conversation API embeds the redacted user question with `RETRIEVAL_QUERY`. Both sides normalize vectors for cosine search. An immutable index revision identifies the encoder release, dimension, task pair, normalization and text preprocessing. A query reads one active revision and uses its encoder and index together. [Google text embedding API](https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/text-embeddings-api)

Changing that contract starts a parallel index. Re-embed all active documents from their approved source, apply updates and retirements to both revisions, then verify coverage, ACLs and retrieval quality on held-out queries. Switch the encoder and index together through one atomic active-revision pointer. Retain the prior pair for rollback. If the matching encoder or index is unavailable, use eligible lexical results only.

At query time, filter by tenant, permitted corpus, schema and metric version. Retrieve lexical and vector candidates, merge their rankings and take up to three sufficiently relevant examples within a token budget. Pass the approved methods as reference data. Never execute retrieved SQL. The compiler applies today’s grants and the current query always supplies the numbers. On a retrieval miss, use the metric catalog or clarify an undefined metric. Log selected revisions and retrieve scores for offline evaluation. The prototype ships illustrative seed trios under `retail/examples.json`. Their example results come from the synthetic fixture.

Explicit user preferences take priority. Store tenant, user, output format, depth, origin, confidence, update time and opt-out in PostgreSQL. A user’s choice of tables on repeated occasions can produce a suggested default. Ask before persisting an inferred preference, support reset, and let a per-turn request override it. Never use preferences to change access or metric definitions.

At the system level, aggregate corrections, clarifications and low-rated responses by failure type. Analysts inspect a redacted sample with permission, reproduce the error and propose a reviewed trio, prompt change or metric change. Evaluate on a held-out set, canary the version, compare metrics and promote or roll back. A single user’s feedback cannot directly edit shared instructions, another user’s memory or the approved knowledge base.

## Authorization and PII

**Primary mechanism — delegated end-user BigQuery jobs.** Corporate Google identities sign in through IAP. The conversation API passes the original IAP-signed assertion over an authenticated service-to-service call. The broker verifies the caller service identity, IAP signature, issuer, audience and expiry. It resolves the tenant and immutable subject against its controlled directory. Usernames and product IDs in the prompt cannot select a principal.

At enrollment, the user authorizes a BigQuery-scoped OAuth grant. The credential service verifies the Google identity from that same authorization and binds it to the provisioned tenant and IAP subject. It keeps the refresh credential encrypted. For each job the broker obtains a short-lived access token for that binding. The delegated user has job creation in the billing project and read access to approved views. Put the billing and data projects in a service perimeter that admits these jobs only from the broker environment. This keeps direct console or client access from bypassing aggregate release checks. The broker's own service account has no raw-data access or shared query fallback. Missing, expired or mismatched delegation stops the request. [BigQuery authentication](https://cloud.google.com/bigquery/docs/authentication)

Each tenant's authorized view joins permitted items to a grant table keyed by the tenant, product ID and the warehouse principal returned by `SESSION_USER()`. The directory controls the mapping from verified subject to warehouse principal, including renames. Both the grant table and source tables are private. The compiler intersects explicit filters with the current application grants. The view enforces the product restrictions before grouping even if an application predicate is omitted. [BigQuery authorized views](https://cloud.google.com/bigquery/docs/authorized-views)

On revocation the policy service advances the subject's grant revision, blocks new reads while its BigQuery grant projection is behind, and invalidates scoped reports, sessions and caches. Disable query-result caching for broker jobs. Recheck the current revision before releasing results, discard in-flight responses from an older revision, and request cancellation of outstanding jobs. Remove the warehouse grant and verify the applied revision before reopening access. Disable the delegated credential on account removal. Restrict access to job history and temporary results in the billing project. Revocation governs future access and release. A previously delivered report may already be in the recipient's possession.

The live CLI derives identity from the OS UID and loads a host-administered entitlement file. It rechecks scope before each turn. Demo identities apply only to the synthetic fixture. Both backends use the same compiler. Identifiers and expressions come from a fixed vocabulary and date, scope, filter and limit values are named parameters. Providers can propose a plan, never authorize an identity, run supplied SQL or invoke report writes. Raw customer IDs participate only in joins, distinct counts and internal ranking.

The output boundary reconstructs rows from allowed keys, strict numeric fields, authorized product IDs, known region names and validated calendar-month strings. The presenter and report titles use these fields. Raw query rows, model prose, input prompts, error text and names are excluded from saved reports and traces. Inbound checks catch common identifier requests; production adds approved DLP inspection and redaction of user-entered text before third-party processing. Apply minimum-cohort rules, sensitive dimension restrictions and cross-query differencing controls as agreed with privacy owners. The local thresholds alone do not establish anonymity against reidentification.

## Saved reports

The library owns report bodies and never mutates warehouse data. Locally an immutable record contains report ID, owner, conversation, entitlement fingerprint, title and rendered body. Reads, listing, previews and deletes all constrain owner and scope. A changed entitlement fingerprint hides previously saved results until they can be reauthorized. Demo business labels such as Client X are fixed application values. Literal substring search covers both title and body and treats wildcards literally.

A preview snapshots up to 100 matches and lists every affected ID and title. The one-use random challenge is bound to the owner, conversation, scope and snapshot, and expires after two minutes. A different command, cancellation, invalid code, or process exit invalidates it. Confirmation deletes only those IDs under the same owner and scope. A changed row count rolls back the whole transaction. Reports saved after preview survive. The application never interprets a bare “yes” as approval.

For production, use immutable report revisions, PostgreSQL row-level security and a durable confirmation record. Before returning the preview, commit the tenant, user, conversation, scope revision, exact report IDs and versions, expiry, pending state and a keyed digest of a high-entropy confirmation secret. Keep the HMAC key in the service secret store. Return the secret once. At confirmation, lock the challenge and report rows, compare the digest in constant time and verify all bindings, current grants and versions. Delete the snapshot, check the affected count, mark the challenge consumed and persist the receipt and audit outbox in one transaction. A mismatch rolls back the deletion. Store an idempotency key so a client retry can retrieve the original outcome after a lost response. Limit challenge attempts, expire pending requests, audit actor/count/receipt, and define backup expiry with the client. The prototype’s LangGraph checkpointer is process-local. Only an outstanding approval keeps a checkpoint between turns. A subsequent confirmation resumes the same interrupt, and the report library checks the challenge before opening the deletion transaction. A restart requires a fresh preview.

## Resilience, cost and operations

| Event | Response |
|---|---|
| Gemini rate limit, outage or malformed response | Try the bounded local parser for supported phrases. Keep the live warehouse and label the fallback. If interpretation fails, show the provider failure, the parser’s clarification and a trace reference. Record the original technical outcome. No second model call. |
| Syntax error | Compile an alternate equivalent SQL shape, retaining the same plan, grants and parameters. One repair maximum. A second error ends the turn. |
| Empty or suppressed groups | Attempt an overall aggregate with identical scope, dates, status and filters. Label a successful coarser result. An empty total or anonymous ranking already exhausted the permitted cohort query. Return a neutral no-data message. |
| Access error or scan cap | Stop immediately. A retry cannot grant access or reduce the cap. Query length and result limits are independent of scan cost. |
| Warehouse timeout or uncertain submission | Request best-effort cancellation using the job ID and return a reference. Never resubmit a timed-out job inside the turn. Inspect warehouse job status if completion is uncertain. |
| Report store contention | SQLite uses a bounded busy timeout. Transactions roll back on errors. The session can accept a new request. Production inspects durable receipts before retrying a write. |
| Partial service outage | Production breaks circuits separately for model, retrieval and warehouse. Library reads remain independent. A missing authorization service fails closed. Cached results require the same scope revision and an explicit freshness label. |

The default cap is 100 million billed bytes per job with at most two jobs per turn. Gemini has an 18-second network timeout and a 2,048-token output cap. The warehouse has a 10-second submission timeout and 22-second result timeout. Add per-tenant daily allocation, user-level concurrency limits and a global request deadline in production. A time predicate on an unpartitioned public table may still scan the same bytes. At sustained load, use date-partitioned, product-clustered materializations at consistent item grain.

Deploy in a region compatible with the warehouse location and the customer’s data-residency agreement. Store provider credentials in Secret Manager and use workload identity for service calls. Start with a regional Cloud SQL instance with HA, automated backups and point-in-time recovery. Rebuild the search index from versioned approved objects. Scale Cloud Run with concurrency caps sized to warehouse quotas and the database connection pool. Test restore and report-deletion receipt recovery before launch. Proposed retention for redacted traces is 30 days, session plans 7 days, and reports until owner deletion, subject to client approval.

## Quality assurance and observability

Build held-out tasks from analyst questions, split by analytical pattern and time, and keep reference answers out of prompt retrieval. Freeze a snapshot for evaluation. Score intent fields, date boundaries, entitlements and result values against hand-written SQL. Check each report claim against its cited result cell, distinguish correlation from cause, and have analysts grade relevance and actionability. Include multi-turn scope changes, overlapping orders, empty periods, returned items, rare cohorts, model failures and simultaneous confirmations. Run adversarial content through the same public entry point. Record sample size, version and uncertainty before changing a threshold.

Proposed pre-release gates are zero unauthorized disclosures or unconfirmed deletions in the security suite, exact count agreement and currency agreement within one cent on deterministic fixtures, and at least 90% correct intent on a held-out analyst set. Gate each high-risk slice independently. For UX, observe five representative executives completing a comparison, follow-up, report save and cancel/confirm path. Record unaided completion, time, clarification turns and whether they correctly predict the deletion set. Proposed launch criterion is four of five completing every task unaided and all five accurately identifying what will be deleted. These are targets for a client pilot.

| Signal | Interpretation and investigation |
|---|---|
| Completion and intent correctness | Track answered, clarified, denied, empty and failed turns separately. Pair completion with analyst-reviewed correctness to detect confidently wrong answers. |
| Latency and spend | Track p50/p95 by planning, query and rendering; tokens and billed bytes per successful answer. Investigate budget-denial spikes alongside changes in query shape or data volume. |
| Retrieval and recovery | Track relevant-trio recall@3 on held-out cases, live miss rate, empty rates and repair yield. Segment by schema, model, prompt and metric version. |
| Security and report operations | Audit policy denials, output contract violations, previews, cancellations, expirations and confirmed counts. Page immediately on a detected unauthorized disclosure or deletion without a matching confirmation. |
| Availability | Example initial alert: more than 5% technical failures for 10 minutes with at least 20 turns. Exclude justified policy denials. Break down by dependency and region before changing limits. |

A local trace links conversation, turn and stage under one trace ID. On a failed request, search by the displayed reference prefix, inspect the last successful stage, and use the BigQuery job ID for the operator’s investigation. Production records redacted plan slots, selected trio revisions, model and persona versions, parent-span links, response classification and evidence IDs. These identify the request/tool/response correspondence. Reproduce failures from a safe plan and sanitized fixture. Raw conversations require separate access, consent, redaction and retention controls.

## Weekly tone changes and extensions

An authorized editor selects tone, length and format in an admin console. Draft settings generate previews from saved evaluation evidence. A reviewer publishes a versioned presentation profile in PostgreSQL and advances an active-version pointer. The presenter loads the active version on the next turn, caches it briefly with version invalidation, and records it on every report. Rollback restores a prior pointer. Immutable facts, authorization, evidence requirements, SQL rules and tool permissions are application-owned. Validate a tone change against numeric consistency and accessibility before publication.

A new tool declares input schema, required scope, side effects, cost, timeout and output contract. Chart generation accepts already-validated aggregates. Email delivery requires a recipient policy, a send preview and an idempotency key. A future web-trend connector returns attributed external evidence through its own trust boundary. None of these tools needs warehouse credentials. The first extension to prioritize would be the one supported by measured executive usage.

## Platform references

- Google documents structured Gemini responses, the generation API and the default model’s capabilities. [Structured output](https://ai.google.dev/gemini-api/docs/structured-output) · [Generate content](https://ai.google.dev/api/generate-content) · [Gemini model](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite)
- BigQuery documents query parameters, job execution and authorized views. [Parameters](https://cloud.google.com/bigquery/docs/parameterized-queries) · [Running queries](https://cloud.google.com/bigquery/docs/running-queries) · [Authorized views](https://cloud.google.com/bigquery/docs/authorized-views)
- Google documents authenticated ingress and local credential setup. [Cloud Run and IAP](https://cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run) · [Application Default Credentials](https://cloud.google.com/docs/authentication/set-up-adc-local-dev-environment)

The prototype uses the documented graph and interrupt APIs. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
