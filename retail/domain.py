"""Validated analysis vocabulary. No part of a prompt becomes SQL text."""
from dataclasses import asdict, dataclass
from datetime import date
import math
import re

METRICS = ("revenue", "orders", "units", "buyers", "spend_per_buyer", "price_per_unit", "revenue_per_order")
GROUPS = ("total", "month", "product", "state", "month_product", "month_state", "customer_rank")
STATES = tuple("""Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming""".split("|"))
LABELS = dict(revenue="Completed sales (USD)", orders="Orders", units="Units",
              buyers="Buyers", spend_per_buyer="Spend per buyer (USD)",
              price_per_unit="Average unit price (USD)", revenue_per_order="Revenue per order (USD)")
MONEY = {"revenue", "spend_per_buyer", "price_per_unit", "revenue_per_order"}
SCHEMA = ("I can analyze completed item sales, order counts, units, buyers, spend per buyer, revenue per order and average unit price. "
          "Order items supply prices and dates, orders identify purchases, products define your assortment, "
          "and users supply US state for regional comparisons. Ask for totals, trends, product comparisons "
          "or anonymous customer spending ranks. Only approved aggregate fields are displayed.")
REFUSE = "I can help with retail analysis and your saved reports. Try monthly revenue or a comparison of two authorized product IDs."

class Problem(Exception):
    """Safe, fixed user-facing message."""

class BackendError(Exception):
    def __init__(self, kind, *, clarification: Problem | None = None):
        super().__init__(kind)
        self.kind = kind
        self.clarification = clarification

@dataclass(frozen=True)
class Plan:
    metric: str
    group: str
    start: str
    end: str
    products: tuple = ()
    states: tuple = ()
    limit: int = 12
    order: str = "highest"

    def wire(self):
        return asdict(self)

def validate(data, allowed):
    required = set(Plan.__dataclass_fields__)
    if not isinstance(data, dict) or set(data) != required:
        raise Problem("The analysis request was incomplete. Please specify the metric and period.")
    try:
        metric, group = data["metric"], data["group"]
        start, end = (date.fromisoformat(data[k]) for k in ("start", "end"))
        products, states = data["products"], data["states"]
        valid = (metric in METRICS and group in GROUPS and start < end
                 and start.year >= 1900 and (end-start).days <= 3660
                 and type(data["limit"]) is int and 1 <= data["limit"] <= 50
                 and data["order"] in ("highest", "lowest", "chronological")
                 and isinstance(products, (list, tuple)) and len(products) <= 100
                 and all(type(p) is int for p in products)
                 and isinstance(states, (list, tuple)) and all(s in STATES for s in states)
                 and (group != "customer_rank" or metric == "revenue"))
    except (ValueError, TypeError, KeyError):
        valid = False
    if not valid:
        raise Problem("That combination of dates, metric, filters or grouping is unsupported.")
    if set(products) - set(allowed):
        raise Problem("The requested product selection is outside your permitted assortment.")
    return Plan(metric, group, start.isoformat(), end.isoformat(), tuple(sorted(set(products))),
                tuple(sorted(set(states))), data["limit"], data["order"])

def month_shift(day, months):
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)

def last_quarter(today):
    end = date(today.year, (today.month-1)//3*3+1, 1)
    return month_shift(end, -3), end

def metric_value(row, metric):
    revenue, units, buyers, orders = (row[k] for k in ("revenue", "units", "buyers", "orders"))
    return {"revenue": revenue, "units": units, "buyers": buyers, "orders": orders,
            "spend_per_buyer": revenue/buyers, "revenue_per_order": revenue/orders, "price_per_unit": revenue/units}[metric]

def checked_rows(raw, plan, scope):
    # Strict output contract even if a provider or future query template misbehaves.
    rows = []
    for source in raw:
        def count(key):
            n = source[key]
            if type(n) is not int or n <= 0:
                raise ValueError("invalid count")
            return n
        row = {k: count(k) for k in ("units", "buyers", "orders")}
        value = float(source["revenue"])
        if not math.isfinite(value) or value < 0:
            raise ValueError("invalid amount")
        row["revenue"] = value
        if "product" in plan.group:
            product = source["product"]
            if type(product) is not int or product not in (plan.products or scope):
                raise ValueError("invalid product")
            row["product"] = product
        if "state" in plan.group:
            state = source["state"]
            if state not in (plan.states or (*STATES, "Other")):
                raise ValueError("invalid region")
            row["state"] = state
        if "month" in plan.group:
            month = source["month"]
            if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
                raise ValueError("invalid month")
            row["month"] = month
        if plan.group != "customer_rank" and row["buyers"] < 3:
            raise ValueError("small cohort")
        rows.append(row)
    return rows
