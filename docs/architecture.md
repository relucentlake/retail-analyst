# Production architecture

The executive signs in through the company identity provider. The conversation API interprets the request, the query broker authorizes and executes the read, and the report library owns writes. Solid arrows show data or control flow. The Google Cloud services below describe the proposed production deployment.

```mermaid
flowchart TB
    user["Executive · chat or CLI"] -->|company SSO| iap["Identity-Aware Proxy"]
    iap -->|signed end-user assertion| app["Conversation API · Cloud Run / LangGraph"]
    app -->|session, current grants, style| pg[("Cloud SQL · PostgreSQL")]
    app -->|redacted question · RETRIEVAL_QUERY| emb["Vertex AI embeddings · gemini-embedding-001"]
    emb -->|query vector · active index version| search["ACL-filtered vector search"]
    app -->|lexical query and eligible corpus| hybrid["Hybrid ranking"]
    search --> idx[("PostgreSQL · pgvector + full-text index")]
    idx --> hybrid
    hybrid -->|reviewed method examples| app
    app -->|question, prior plan, approved methods| gem["Gemini planner"]
    gem --> candidate["JSON candidate"]
    candidate --> validate["Application validation · types, scope, explicit filters"]
    validate --> typed["Typed plan"]
    typed --> broker

    subgraph control["Trusted identity and query boundary"]
        broker["Query broker · verify IAP assertion and API workload identity"]
        broker -->|tenant + subject| grants["Current grant and revision check"]
        grants --> pg
        broker -->|verified subject| vault["Credential vault · matching end-user OAuth grant"]
        vault -->|short-lived end-user token| broker
    end
    app -->|authenticated RPC + original signed assertion| broker
    subgraph warehouse["BigQuery access boundary"]
        job["Job principal = delegated end user"]
        view["Authorized view · tenant and product grants keyed to SESSION_USER()"]
        raw[("Private source tables + entitlement projection")]
        job --> view
        view --> raw
    end
    broker -->|parameterized job · user token| job
    job -->|scoped aggregates| broker
    broker -->|recheck revision and validate rows| app
    app -->|save, preview or confirm| lib["Report library"]
    lib -->|owned transaction + audit outbox| pg
    app -->|answer, preview or receipt| user

    analyst["Analyst review"] --> bucket[("Golden Bucket · approved trio revisions")]
    bucket -->|Eventarc| worker["Indexing worker"]
    worker -->|approved method · RETRIEVAL_DOCUMENT| emb
    emb -->|document vector| worker
    worker -->|trio ID, revision, ACL and index version| idx
    editor["Tone editor"] --> admin["Admin console · preview, publish, roll back"]
    admin --> pg
    app -.-> obs["OpenTelemetry · Trace / Logging / Monitoring"]
    broker -.-> obs
    lib -.-> obs
```

The broker accepts the forwarded signed IAP assertion only on an authenticated call from the conversation service. Its workload identity can request the bound user credential and read policy. BigQuery sees the delegated user as the job principal. The authorized view joins the current warehouse principal to the tenant and product grants before aggregation. The broker checks the grant revision again before releasing rows. The [design](design.md#authorization-and-pii) specifies credential binding and revocation.

## Executable prototype workflow

```mermaid
flowchart LR
    start([CLI turn]) --> route{Command and policy}
    route -->|analysis or data question| plan["Interpret intent and validate"]
    plan -->|Gemini unavailable or malformed| fallback["Try local parser once"]
    fallback -->|valid query| query["Query warehouse"]
    plan -->|valid query| query
    query -->|one permitted repair or coarser result| query
    query -->|validated rows or empty selection| render["Render answer"]
    route -->|list, read or save| library["Report library"]
    route -->|delete| preview["Preview exact matches"]
    preview -->|matches| approval["Interrupt for confirmation"]
    approval -->|resume with code| commit["Validate challenge and commit"]
    approval -->|cancel| done([Finish turn])
    preview -->|no matches| done
    plan -->|schema answer| done
    fallback -->|schema answer| done
    route -->|session command| done
    route -->|policy rejection| safe["Safe response or clarification"]
    plan -->|invalid selection or unsupported intent| safe
    fallback -->|no safe interpretation| safe
    query -->|denied or recovery exhausted| safe
    approval -->|invalid confirmation| safe
    commit -->|expired or changed| safe
    safe --> done
    commit -->|deleted count| done
    render --> done
    library --> done
```

Each CLI process owns a compiled graph. A new turn gets a fresh run ID. Only a confirmation or cancellation resumes the pending run. Preview generation, the interrupt and the SQLite commit occupy separate nodes. An intervening question discards the pending challenge. The CLI reports the deleted count on success. Durable receipts belong to the production flow below.

## Production deletion sequence

```mermaid
sequenceDiagram
    actor U as Executive
    participant API as Conversation API
    participant R as Report library
    participant DB as PostgreSQL
    U->>API: Delete reports mentioning Client X
    API->>R: Verified tenant, user, conversation and selection
    R->>DB: Begin preview transaction and find owned visible matches
    DB-->>R: Report IDs, titles and immutable versions
    R->>DB: Insert pending challenge with tenant, user, conversation, scope revision, IDs and versions, expiry, state and HMAC of random secret
    DB-->>R: Commit snapshot and confirmation record
    R-->>API: Exact preview, expiry, challenge ID and one-use secret
    API-->>U: Display preview and confirmation command
    U->>API: Confirm challenge
    API->>R: Bound identity, conversation, challenge ID and secret
    R->>DB: Begin transaction and lock challenge and snapshot rows
    R->>DB: Verify secret, pending state, expiry, owner, conversation, grants and every version
    alt Valid and unchanged
        R->>DB: Delete exact rows, check count, consume challenge, insert idempotent receipt and audit outbox
        DB-->>R: Commit all changes atomically
        R-->>API: Receipt and deleted count
    else Authenticated retry of committed request
        DB-->>R: Return existing bound receipt
        R-->>API: Original outcome
    else Invalid, expired or changed
        R->>DB: Roll back without deleting reports
        R-->>API: Request a new preview
    end
    API-->>U: Outcome
```

## Deployment boundary

The review terminal runs the synthetic CLI on a local machine. Each browser connection gets a private temporary report library. The live CLI uses the same application on an administrator-managed workstation and executes its scoped queries against the public theLook dataset. The production diagram adds corporate identity, warehouse-enforced isolation, a reviewed retrieval index and durable multi-user state.
