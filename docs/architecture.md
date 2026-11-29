# Production architecture

The executive asks a question through an authenticated client. The planner proposes a metric, dates, filters and grouping. A separate service owns the warehouse credentials, checks the caller’s product rights, compiles SQL and releases only permitted aggregates. The report library has its own write path.

```mermaid
flowchart TB
    exec["Executive · chat or CLI"] -->|"HTTPS · company SSO"| iap["Identity-Aware Proxy"]
    iap -->|"signed identity"| app["Cloud Run · LangGraph conversation API"]
    app -->|"read session, rights, style and memory"| pg[("Cloud SQL · PostgreSQL")]
    app -->|"eligible example search"| index[("PostgreSQL · full-text + pgvector")]
    app -->|"question, method examples, prior plan"| gem["Gemini · structured planning"]
    gem -->|"typed plan"| app
    app -->|"authenticated RPC · user + scope version + plan"| query["Cloud Run · query broker"]
    query -->|"verify current product grants"| pg
    query -->|"parameterized job · restricted identity"| views["BigQuery · authorized views"]
    views --> raw[("orders · order_items · products · users")]
    query -->|"validated aggregate evidence"| app
    app -->|"save or preview / confirm"| lib["Cloud Run · report library"]
    lib -->|"owner-bound transaction + audit outbox"| pg
    app -->|"formatted evidence or preview"| exec

    analyst["Analyst review"] -->|"approve versioned trio"| bucket[("Cloud Storage · golden trios")]
    bucket -->|"object event via Eventarc"| worker["Cloud Run · indexing worker"]
    worker -->|"embed methods"| embed["Vertex AI · embeddings"]
    worker -->|"upsert by trio ID and revision"| index
    editor["Authorized tone editor"] -->|"preview / publish / roll back"| admin["Cloud Run · admin console"]
    admin -->|"versioned presentation policy"| pg
    app -.-> obs["OpenTelemetry · Cloud Trace / Logging / Monitoring"]
    query -.-> obs
    lib -.-> obs
```

## Executable prototype workflow

```mermaid
flowchart LR
    start([CLI turn]) --> route{Command and policy}
    route -->|analysis| plan[Plan and validate]
    plan -->|scoped plan| query[Query warehouse]
    query -->|one permitted recovery| query
    query --> render[Render aggregates]
    route -->|list, read or save| library[Report library]
    route -->|delete request| preview[Preview exact matches]
    preview -->|matches| approval[Interrupt for confirmation]
    approval -->|resume with code| commit[Check challenge and commit]
    approval -->|cancel| done([Finish turn])
    preview -->|no matches| done
    plan -->|schema answer| done
    route -->|session command| done
    commit --> done
    render --> done
    library --> done
```

Each CLI process owns one compiled graph. It creates a fresh run ID for a new turn and uses the pending run ID only for a confirmation or cancellation. The approval node can run again on resume. Preview generation and the SQLite transaction are separate nodes, so resuming the interrupt does not repeat either operation. An intervening question discards the checkpoint and the pending challenge.

## One request across the boundary

1. The API verifies the signed identity and resolves tenant, subject, groups and entitlement revision. It fetches the last accepted plan, approved style and eligible method examples. It serializes the current question as data. A follow-up such as “which months explain the gap?” inherits the earlier period and products.
2. Gemini returns a plan. The API validates field types, metric vocabulary, dates, supported dimensions and explicit filters. Ambiguous business definitions trigger a clarification. The query broker checks current entitlements independently. It submits one parameterized Standard SQL job and attaches a turn reference.
3. The broker validates the result schema, cohort sizes, dimension values and numeric types. The presenter derives claims from those rows and displays the period, filters and suppression. The API records the safe plan, evidence reference and response outcome. A request to save writes an immutable report with owner and scope revision.
4. A request to delete enters the library path. A preview resolves owned IDs once. Confirmation revalidates identity, scope, expiration and versions inside one transaction. The model has no deletion capability.

## Deletion sequence

```mermaid
sequenceDiagram
    actor U as Executive
    participant API as Conversation API
    participant R as Report library
    participant DB as PostgreSQL
    U->>API: Delete reports mentioning Client X
    API->>R: Preview with signed user and tenant
    R->>DB: Find owned, visible literal matches
    DB-->>R: IDs, titles and revisions
    R-->>U: Exact preview, challenge and expiration
    U->>API: Confirm challenge
    API->>R: Same authenticated user and conversation
    R->>DB: Lock challenge, verify current grants and match revisions
    alt Valid and unused
        R->>DB: Delete snapshot, consume challenge, commit deletion, receipt and outbox
        R-->>U: Deleted count and receipt
    else Expired, changed or cancelled
        R-->>U: Request a new preview
    end
```

## Deployment boundary

The submitted CLI runs the application, compiler, presenter and library in a single trusted workstation process. Live queries read the public dataset through the compiled, scoped query. The production diagram places the broker and report credentials behind server-side identity checks and adds warehouse-level restrictions. The repository contains the working prototype and the production design.
