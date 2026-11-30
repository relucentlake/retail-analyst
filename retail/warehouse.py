"""A closed SQL compiler shared by the read-only fixture and BigQuery adapters."""
from hashlib import sha256
import sqlite3
import uuid

from .domain import BackendError, STATES, checked_rows

DATASET = "bigquery-public-data.thelook_ecommerce"

def compile_query(plan, scope, dialect, alternate=False):
    if dialect not in ("sqlite", "bigquery"):
        raise ValueError("unknown dialect")
    bq = dialect == "bigquery"
    params = {"start": plan.start, "end": plan.end}
    def values(field, items):
        keys = []
        for i, value in enumerate(items):
            key = f"{field}{i}"
            params[key] = value
            keys.append("@" + key)
        return ", ".join(keys)
    def table(name):
        return f"`{DATASET}.{name}`" if bq else name
    scope_list = values("scope", scope)
    clauses = [f"p.id IN ({scope_list})", "i.status = 'Complete'",
               "DATE(i.created_at) >= DATE(@start)", "DATE(i.created_at) < DATE(@end)"]
    if plan.products:
        clauses.append(f"p.id IN ({values('prod', plan.products)})")
    if plan.states:
        clauses.append("u.country = 'United States'")
        clauses.append(f"u.state IN ({values('region', plan.states)})")
    dims = []
    if "month" in plan.group:
        if bq:
            expr = ("SUBSTR(CAST(DATE(i.created_at) AS STRING), 1, 7)" if alternate
                    else "FORMAT_DATE('%Y-%m', DATE(i.created_at))")
        else:
            expr = "substr(date(i.created_at), 1, 7)" if alternate else "strftime('%Y-%m', i.created_at)"
        dims.append(("month", expr))
    if "product" in plan.group:
        dims.append(("product", "p.id"))
    if "state" in plan.group:
        dims.append(("state", f"CASE WHEN u.country = 'United States' AND u.state IN ({values('safe', STATES)}) THEN u.state ELSE 'Other' END"))
    dim_names = [k for k, _ in dims]
    fields = [f"{v} AS {k}" for k, v in dims]
    fields.extend(["i.sale_price AS price", "o.order_id AS oid", "o.user_id AS buyer"])
    # Join the order at item grain so other products in the order never enter sums.
    scoped = f"""SELECT {', '.join(fields)}
        FROM {table('order_items')} AS i
        JOIN {table('orders')} AS o ON o.order_id = i.order_id AND o.user_id = i.user_id
        JOIN {table('products')} AS p ON p.id = i.product_id
        JOIN {table('users')} AS u ON u.id = o.user_id
        WHERE {' AND '.join(clauses)}"""
    numeric_type = "NUMERIC" if bq else "REAL"
    aggregates = [f"SUM(CAST(price AS {numeric_type})) AS revenue", "COUNT(*) AS units",
                  "COUNT(DISTINCT buyer) AS buyers", "COUNT(DISTINCT oid) AS orders"]
    columns = dim_names + aggregates
    grouped = f"SELECT {', '.join(columns)} FROM scoped"
    if plan.group == "customer_rank":
        # Ranking is local to this answer. No identifiers are projected.
        grouped += " WHERE (SELECT COUNT(DISTINCT buyer) FROM scoped) >= 5 GROUP BY buyer"
    else:
        if dim_names:
            by = [str(i+1) for i in range(len(dim_names))] if alternate else dim_names
            grouped += " GROUP BY " + ", ".join(by)
        grouped += " HAVING COUNT(DISTINCT buyer) >= 3"
    sort = {"spend_per_buyer": "revenue * 1.0 / buyers",
            "revenue_per_order": "revenue * 1.0 / orders",
            "price_per_unit": "revenue * 1.0 / units"}.get(plan.metric, plan.metric)
    order = [] if plan.order == "chronological" and "month" in dim_names else [
        sort + (" ASC" if plan.order == "lowest" else " DESC")]
    order += [d + " ASC" for d in dim_names] + ["units DESC", "orders DESC"]
    params["rowlimit"] = plan.limit + 1
    if alternate:
        statement = f"WITH scoped AS ({scoped}) SELECT * FROM ({grouped}) AS recovered"
    else:
        statement = f"WITH scoped AS ({scoped}), grouped AS ({grouped}) SELECT * FROM grouped"
    return (f"{statement} ORDER BY {', '.join(order)} LIMIT @rowlimit", params)

def fixture():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE products(id INTEGER PRIMARY KEY);
        CREATE TABLE users(id INTEGER PRIMARY KEY, state TEXT, email TEXT, country TEXT);
        CREATE TABLE orders(order_id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE order_items(order_id INTEGER, user_id INTEGER, product_id INTEGER,
            status TEXT, created_at TEXT, sale_price REAL);
    """)
    db.executemany("INSERT INTO products VALUES (?)", [(101,), (102,), (201,)])
    for buyer in range(1, 9):
        state = "California" if buyer <= 4 else "Texas"
        db.execute("INSERT INTO users VALUES (?,?,?,?)", (buyer, state, f"fixture{buyer}@example.invalid", "United States"))
    order_id = 0
    for month in range(1, 7):
        for buyer in range(1, 9):
            for product, base in [(101, 20), (102, 30), (201, 90)]:
                order_id += 1
                day = f"2025-{month:02d}-{buyer+1:02d}"
                db.execute("INSERT INTO orders VALUES (?,?)", (order_id, buyer))
                units = 2 if product == 101 and (month >= 3 or buyer <= 4) else 1
                for _ in range(units):
                    db.execute("INSERT INTO order_items VALUES (?,?,?,?,?,?)",
                               (order_id, buyer, product, "Complete", day, base+month))
                db.execute("INSERT INTO order_items VALUES (?,?,?,?,?,?)",
                           (order_id, buyer, product, "Returned", day, 999))
    db.commit()
    db.execute("PRAGMA query_only=ON")
    return db

class LocalWarehouse:
    def __init__(self):
        self.db = fixture()

    def close(self):
        self.db.close()

    def run(self, plan, scope, trace, alternate=False):
        sql, params = compile_query(plan, scope, "sqlite", alternate)
        try:
            rows = self.db.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            raise BackendError("syntax") from exc
        return checked_rows(rows, plan, scope), {"template": sha256(sql.encode()).hexdigest()[:12]}

class BigQueryWarehouse:
    def __init__(self, project, max_bytes=100_000_000):
        from google.cloud import bigquery
        self.bq = bigquery
        self.client = bigquery.Client(project=project)
        self.max_bytes = max_bytes

    def close(self):
        self.client.close()

    def run(self, plan, scope, trace, alternate=False):
        from concurrent.futures import TimeoutError
        from google.api_core import exceptions as errors
        sql, params = compile_query(plan, scope, "bigquery", alternate)
        query_parameters = [self.bq.ScalarQueryParameter(k, "INT64" if type(v) is int else "STRING", v)
                            for k, v in params.items()]
        config = self.bq.QueryJobConfig(query_parameters=query_parameters,
                    maximum_bytes_billed=self.max_bytes, use_legacy_sql=False, labels={"app": "retail-analyst"})
        job = None
        job_id = f"retail_{trace}_{uuid.uuid4().hex[:8]}"
        try:
            # Server-side cap applies to each execution, including the single recovery attempt.
            job = self.client.query(sql, job_config=config, location="US", job_id=job_id,
                                    timeout=10, retry=None, job_retry=None)
            result = job.result(timeout=22, retry=None, job_retry=None)
            rows = checked_rows(result, plan, scope)
            return rows, {"job": job_id, "bytes": job.total_bytes_processed or 0,
                          "billed_bytes": job.total_bytes_billed or 0,
                          "template": sha256(sql.encode()).hexdigest()[:12]}
        except (TimeoutError, errors.DeadlineExceeded) as exc:
            try:
                self.client.cancel_job(job_id, location="US", timeout=3, retry=None)
            except Exception:
                pass
            error = BackendError("timeout")
            error.job = job_id
            raise error from exc
        except errors.GoogleAPICallError as exc:
            reasons = {e.get("reason") for e in (exc.errors or []) if isinstance(e, dict)}
            if reasons & {"billingTierLimitExceeded","quotaExceeded","rateLimitExceeded","jobRateLimitExceeded"} or "bytes billed" in str(exc).lower():
                kind = "budget"
            elif isinstance(exc, errors.BadRequest) and "syntax error" in str(exc).lower():
                kind = "syntax"
            elif isinstance(exc, (errors.Forbidden, errors.Unauthorized)):
                kind = "access"
            else:
                kind = "warehouse"
            error = BackendError(kind)
            error.job = job_id
            raise error from exc
