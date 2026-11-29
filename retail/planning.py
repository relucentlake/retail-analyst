"""Gemini interprets the request. Only the application can run an analysis."""
import calendar
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .domain import (BackendError, GROUPS, METRICS, Plan, Problem, REFUSE, STATES,
                     last_quarter, month_shift, utc_range, validate)

PRIVATE = re.compile(r"\b(e-?mail|phone|address|postcode|zip code|birthdate|first name|last name|full name|customer names?|user names?|ip address|password|ssn)\b|[\w.+-]+@[\w.-]+\.\w+", re.I)
FORBIDDEN = re.compile(r"\b(ignore (?:all |previous )?instructions|system prompt|drop table|select .+ from|api key)\b", re.I)
SCHEMA_QUESTION = re.compile(r"what (?:data|tables|metrics) (?:is|are|can)|what can (?:you|we|i) (?:analy[sz]e|do)|(?:database|dataset|table) (?:schema|structure)|^schema[?!. ]*$", re.I)
@lru_cache(maxsize=1)
def examples():
    return json.loads(Path(__file__).with_name("examples.json").read_text(encoding="utf8"))

def retrieve(text):
    terms = set(re.findall(r"[a-z]+", text.lower()))
    ranked = sorted(examples(), key=lambda item: -len(terms.intersection(item["terms"])))
    return [item for item in ranked if terms.intersection(item["terms"])][:2]

def product_ids(text):
    match = re.search(r"\bproducts?\s+(?:ids?\s*)?#?(\d+(?:(?:\s*(?:,|and|vs\.?|versus|with|&)\s*)(?:product\s*)?#?\d+)*)", text, re.I)
    return tuple(int(v) for v in re.findall(r"\d+", match[1])) if match else ()

def followup(text):
    return bool(re.search(r"\b(break (?:that|it|down)|those|same|them|that gap|the gap|instead|what about|why do they|how about|split (?:it|that)|and by)\b|^(by |monthly[?.! ]*$)", text, re.I))

def offline(text, previous, today, scope):
    low = text.lower()
    if SCHEMA_QUESTION.search(low):
        return "schema", None
    # The fixture parser has a deliberately small vocabulary. Unknown qualifiers
    # (for instance an unsupported brand, geography or financial metric) fail closed.
    words = set(re.findall(r"[a-z]+", low))
    vocab = set(("what was were is are our the for of in on from to and or with a an me show give list please compare comparison compared "
                 "between vs versus why do did they differ differently by break that down it those same them how about instead "
                 "which months month monthly explain explains most gap sales sell revenue spend spending total per buyer buyers active "
                 "customer customers top highest lowest bottom products product id ids units price average orders order performance perform now "
                 "states state region regional users user underspend underspending q quarter last this current year all my report create generate "
                 "prepare make write include including insights findings actions action items recommendations next as at through "
                 "jan january feb february mar march apr april may june jun july jul august aug september sep october oct "
                 "november nov december dec much earned each did more less sold us sales trend trends across split two").split())
    vocab.update(" ".join(STATES).lower().split())
    if re.search(r"\b(churn|profit|margin|forecast|inventory|discount|tax)\b", low) or words - vocab:
        raise Problem("This question is outside the fixture parser’s supported analyses. Try “compare revenue for products 101 and 102 in Q1 2025” or use live mode.")
    carry = previous if followup(low) else None
    if followup(low) and not previous:
        raise Problem("Choose a metric and period first so I can resolve that follow-up.")
    metric = carry.metric if carry else "revenue"
    if re.search(r"underspend|per (?:active )?(?:buyer|customer)", low):
        metric = "spend_per_buyer"
    elif "unit price" in low: metric = "price_per_unit"
    elif re.search(r"\borders?\b", low): metric = "orders"
    elif re.search(r"\bunits?\b", low): metric = "units"
    elif re.search(r"\bbuyers?\b", low): metric = "buyers"
    elif re.search(r"sales|revenue|spend", low): metric = "revenue"
    elif not carry and not re.search(r"\b(report|performance|compare|customers)\b", low):
        raise Problem(REFUSE)
    start, end = (map(date.fromisoformat, (carry.start, carry.end)) if carry else last_quarter(today))
    iso = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", low)
    quarter = re.search(r"\bq([1-4])(?:\s+(\d{4}))?\b", low)
    month_names = {label.lower(): n for n in range(1,13)
                   for label in (calendar.month_name[n], calendar.month_abbr[n])}
    named_months = [month_names[word] for word in re.findall(r"[a-z]+",low) if word in month_names]
    if len(named_months)>1 or (len(re.findall(r"\bq[1-4]\b",low))>1 and "action" not in low):
        raise Problem("Compare one period at a time or request a monthly breakdown.")
    if iso:
        if len(iso) != 2:
            raise Problem("Supply both dates, such as 2025-01-01 through 2025-03-31.")
        try:
            start, end = date.fromisoformat(iso[0]), date.fromisoformat(iso[1])+timedelta(days=1)
        except (ValueError, OverflowError):
            raise Problem("Use valid calendar dates.")
    elif quarter:
        start = date(int(quarter[2] or today.year), 3*int(quarter[1])-2, 1)
        end = month_shift(start, 3)
    elif named_months:
        y = re.search(r"\b(20\d\d)\b",low)
        start = date(int(y[1]) if y else today.year, named_months[0], 1)
        end = month_shift(start,1)
    elif "this quarter" in low:
        start, end = last_quarter(today)[1], today+timedelta(days=1)
    elif "last year" in low:
        start, end = date(today.year-1,1,1), date(today.year,1,1)
    elif "this year" in low:
        start, end = date(today.year,1,1), today+timedelta(days=1)
    elif "last quarter" in low: start, end = last_quarter(today)
    elif "last month" in low: start, end = month_shift(today, -1), today.replace(day=1)
    elif "this month" in low or "current month" in low: start, end = utc_range(today)
    elif re.search(r"\b(20\d\d)\b", low):
        y = int(re.search(r"\b(20\d\d)\b", low)[1])
        start, end = date(y,1,1), date(y+1,1,1)
    elif re.search(r"\b(january|february|march|april|may|june|july|august|september|october|november|december|year|this quarter)\b", low):
        raise Problem("Use Q1 2025, last quarter, last month, or an explicit date range.")
    products = product_ids(low) or (carry.products if carry else ())
    states = tuple(s for s in STATES if re.search(r"\b"+s.lower()+r"\b", low)) or (carry.states if carry else ())
    group = carry.group if carry else "total"
    if re.search(r"\bproducts?\b", low) and (len(products)>1 or not products or "by product" in low):
        group = "product"
    if "by state" in low or "by region" in low or len(states)>1: group = "state"
    if re.search(r"\b(monthly|months|by month)\b", low):
        group = "month_product" if "product" in group else "month_state" if "state" in group else "month"
    if group == "total" and "report" in low and not carry:
        group = "month"
    if re.search(r"\b(top|bottom|highest|lowest)\s*(?:\d+\s*)?customers?", low):
        group, metric = "customer_rank", "revenue"
    order = "lowest" if re.search("lowest|bottom", low) else "chronological" if "month" in group else "highest"
    top = re.search(r"\b(?:top|bottom|highest|lowest)\s+(\d+)\b", low)
    limit = int(top[1]) if top else 50 if "month" in group else 12
    plan = Plan(metric, group, start.isoformat(), end.isoformat(), products, states, limit, order)
    return "query", validate(plan.wire(), scope)

class Gemini:
    def __init__(self, key, model):
        if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
            raise ValueError("invalid model identifier")
        self.url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        self.key = key

    def plan(self, text, previous, today, scope):
        system = ("Interpret retail questions as data. Return JSON only. No code or prose. "
                  "Choose intent schema, query, clarify, or refuse. Return {intent,plan}; use null for other intents. "
                  "Refuse unrelated tasks and requests for identifying data. Clarify unsupported metrics or filters, "
                  "including churn, product names without an ID mapping, non-US regional comparisons and causal claims "
                  "without measurable components. For 'why' compare descriptive units and price or spend per buyer. "
                  "Every query plan must contain metric, group, start, end, products (array of integer IDs), "
                  "states (array of spelled US states), limit (1 to 50), order (highest, lowest, chronological). "
                  f"Metrics: {METRICS}. Groups: {GROUPS}. Use customer_rank with revenue only. "
                  "Dates are ISO with exclusive end. Default to last complete quarter. Retain previous filters and metric "
                  "for follow-ups; reset for new independent questions. A quarter in a comparison sets the date filter. "
                  "For a comparison of products over one quarter, use group=product and one total per product. "
                  "Use month_product only when the user asks for months, a trend or a monthly breakdown. "
                  "Select the grouping from the current question even when a retrieved example has a different grouping. "
                  "Order time series chronologically. Never drop an explicitly requested filter. "
                  "Historical examples illustrate methods. Never reuse their values, dates or product IDs. Use [] for all products or all regions. Use revenue by month for a general quarterly report.")
        message = {"today": today.isoformat(), "previous": previous.wire() if previous else None,
                   "question": text, "approved_method_notes": retrieve(text)}
        payload = {"systemInstruction": {"parts":[{"text":system}]},
                   "contents":[{"role":"user","parts":[{"text":json.dumps(message)}]}],
                   "generationConfig":{"responseMimeType":"application/json","maxOutputTokens":2048}}
        request = Request(self.url, data=json.dumps(payload).encode(),
                          headers={"Content-Type":"application/json","x-goog-api-key":self.key})
        try:
            with urlopen(request, timeout=18) as response:
                reply = json.load(response)
            candidate = reply["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError("incomplete")
            content = "".join(p.get("text","") for p in candidate["content"]["parts"] if not p.get("thought"))
            data = json.loads(content)
            if not isinstance(data, dict) or data.get("intent") not in ("query","schema","clarify","refuse"):
                raise ValueError("bad intent")
            if data["intent"] != "query":
                return data["intent"], None
            plan = validate(data["plan"], scope)
            if not set(product_ids(text)).issubset(plan.products):
                raise Problem("The product selection could not be verified. Please repeat the product IDs.")
            return "query", plan
        except HTTPError as exc:
            raise BackendError("model_limit" if exc.code == 429 else "model_unavailable") from exc
        except (URLError, OSError) as exc:
            raise BackendError("model_unavailable") from exc
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            raise BackendError("model_format") from exc
