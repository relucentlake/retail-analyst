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
                     last_quarter, month_shift, validate)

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

# Match complete lists and separate mentions ("product 101 in May vs product 102").
PRODUCT_LIST = re.compile(
    r"\bproducts?\s+(?:ids?\s*[:=]?\s*)?#?\d+"
    r"(?:(?:\s*,\s*(?:and\s+)?|\s+(?:and|or|vs\.?|versus|with|compared (?:to|with))\s+|\s*&\s*)"
    r"(?:products?\s+)?#?\d+)*", re.I)
STATE_NAME = re.compile(r"\b(?:" + "|".join(sorted(STATES, key=len, reverse=True)) + r")\b", re.I)
STATE_CASE = {state.casefold(): state for state in STATES}
COUNTRY_SCOPE = re.compile(
    r"\b(?:u\.?s(?:\.?a)?|united\s+states|america|american|countr(?:y|ies)|nationwide)\b",
    re.I,
)
US_PRONOUN = re.compile(r"(?i:\b(?:give|show|tell|list)\s+)us\b(?!\.)")


def check_country_scope(text):
    # A plan can express named US states. An empty state list covers all countries.
    if COUNTRY_SCOPE.search(US_PRONOUN.sub(" ", text)):
        raise Problem("Country-level filters and breakdowns are unsupported. "
                      "Please name one or more US states, or ask for all regions.")


def product_ids(text):
    return tuple(dict.fromkeys(int(n) for match in PRODUCT_LIST.finditer(text)
                               for n in re.findall(r"\d+", match[0])))


def requested_products(text, previous):
    ids = product_ids(text)
    selection = re.sub(r"\bup to but excluding\s+(?=\d{4}-|[a-z]+\s+\d)", "", text, flags=re.I)
    if ids and re.search(r"\b(except|excluding|exclude|without|not|other than|add|remove)\b", selection, re.I):
        raise Problem("Please list the complete set of product IDs to include.")
    if ids and re.search(r"\bproducts?\s+(?:ids?\s*)?#?\d+\s*(?:[-–/]\s*|(?:to|through)\s+#?)\d+\b", text, re.I):
        raise Problem("Please list each product ID to include.")
    if re.search(r"\b(?:all (?:authorized )?products|(?:whole|entire) assortment)\b", text, re.I):
        if ids:
            raise Problem("Please specify a single product set for this analysis.")
        return ()
    if ids:
        return ids
    return previous.products if previous and previous.products and followup(text) else None


MONTHS = {label.lower(): n for n in range(1, 13)
          for label in (calendar.month_name[n], calendar.month_abbr[n])}
COUNTS = dict(one=1, two=2, three=3, four=4, five=5, six=6, seven=7, eight=8,
              nine=9, ten=10, eleven=11, twelve=12)
PERIOD = re.compile(
    r"\b(?:(?P<iso>\d{4}-\d{2}-\d{2}\s+(?:through|to)\s+\d{4}-\d{2}-\d{2})"
    r"|q(?P<quarter>[1-4])(?:\s+(?P<qy>20\d\d))?"
    r"|(?P<month>" + "|".join(MONTHS) + r")(?:\s+(?P<my>20\d\d))?"
    r"|last\s+(?P<count>\d+|" + "|".join(COUNTS) + r")\s+months?"
    r"|(?P<relative>last|this|current)\s+(?P<unit>month|quarter|year)"
    r"|(?P<year>20\d\d))\b")


def parse_period(text, previous, today):
    matches = list(PERIOD.finditer(text))
    rest = PERIOD.sub(" ", text)
    if re.search(r"\b(?:next|this|\d+|" + "|".join(COUNTS) + r")\s+months?\b", rest):
        raise Problem("Please specify the month or a number of complete months, such as the last two months.")
    if (len(matches) > 1 or re.search(r"\b(q\d*|last|this (?:period|year)|current|quarter|years?)\b|\d{4}-", rest)):
        raise Problem("Please choose one period, such as Q1 2025 or the last two months.")
    if not matches:
        start, end = ((date.fromisoformat(previous.start), date.fromisoformat(previous.end))
                      if previous else last_quarter(today))
    else:
        m = matches[0]
        if m["iso"]:
            first, last = re.split(r"\s+(?:through|to)\s+", m["iso"])
            try:
                start, end = date.fromisoformat(first), date.fromisoformat(last) + timedelta(days=1)
            except (ValueError, OverflowError):
                raise Problem("Use valid calendar dates.")
        elif m["quarter"]:
            start = date(int(m["qy"] or today.year), 3 * int(m["quarter"]) - 2, 1)
            end = month_shift(start, 3)
        elif m["month"]:
            start = date(int(m["my"] or today.year), MONTHS[m["month"]], 1)
            end = month_shift(start, 1)
        elif m["year"]:
            start = date(int(m["year"]), 1, 1)
            end = month_shift(start, 12)
        elif m["count"]:
            n = int(m["count"]) if m["count"].isdigit() else COUNTS[m["count"]]
            if not 1 <= n <= 120:
                raise Problem("Choose a period from one to 120 complete calendar months.")
            start, end = month_shift(today, -n), today.replace(day=1)
        else:
            months = {"month": 1, "quarter": 3, "year": 12}[m["unit"]]
            boundary = date(today.year, ((today.month - 1) // months) * months + 1, 1)
            if m["relative"] == "last":
                start, end = month_shift(boundary, -months), boundary
            else:
                start, end = boundary, today + timedelta(days=1)
    return start, end, rest


# Consume compound metrics before looking for individual measures. A leftover
# denominator, qualifier or second measure needs clarification.
MEASURES = (
    ("revenue_per_order", r"(?:average\s+)?(?:sales|revenue|spend)\s+per\s+order|average order value"),
    ("spend_per_buyer", r"(?:average\s+)?(?:sales|revenue|spend(?:ing)?) per (?:active )?(?:buyer|customer)|underspend(?:ing)?"),
    ("price_per_unit", r"(?:average )?unit price|(?:average )?(?:sales|revenue|price) per unit"),
    ("orders", r"orders?"), ("units", r"units?"), ("buyers", r"buyers?"),
    ("revenue", r"sales|revenue|spend(?:ing)?"),
)


def parse_metric(text, carry):
    metrics = set()
    for metric, pattern in MEASURES:
        text, n = re.subn(r"\b(?:" + pattern + r")\b", " ", text)
        if n:
            metrics.add(metric)
    if len(metrics) > 1 or re.search(r"\b(average|per|price|value)\b", text):
        raise Problem("Please choose one supported metric, such as revenue, revenue per order or spend per buyer.")
    if metrics:
        return metrics.pop()
    if carry:
        return carry.metric
    if re.search(r"\b(report|performance|compare|customers?)\b", text):
        return "revenue"
    raise Problem(REFUSE)


def followup(text):
    return bool(re.search(r"\b(break (?:that|it|down)|those|same|them|that gap|the gap|instead|what about|why do they|how about|split (?:it|that)|and by)\b|^(by |monthly[?.! ]*$)", text, re.I))

def offline(text, previous, today, scope):
    low = text.lower()
    if SCHEMA_QUESTION.search(low):
        return "schema", None
    check_country_scope(text)
    # The fixture parser has a deliberately small vocabulary. Unknown qualifiers
    # (for instance an unsupported brand, geography or financial metric) fail closed.
    words = set(re.findall(r"[a-z]+", STATE_NAME.sub(" ", low)))
    vocab = set(("what was were is are our the for of in on from to and or with a an me show give list please compare comparison compared "
                 "between vs versus why do did they differ differently by break that down it those same them how about instead "
                 "which months month monthly explain explains most gap sales sell revenue spend spending total per buyer buyers active "
                 "customer customers top highest lowest bottom products product id ids units price average orders order performance perform now "
                 "states state region regional users user underspend underspending q quarter last this current year all my report create generate "
                 "prepare make write include including insights findings actions action items recommendations next as at through "
                 "jan january feb february mar march apr april may june jun july jul august aug september sep october oct "
                 "november nov december dec much earned each did more less sold us sales trend trends across split two").split())
    vocab.update(COUNTS)
    vocab.update({"unit", "value", "combined", "only"})
    if re.search(r"\b(churn|profit|margin|forecast|inventory|discount|tax)\b", low) or words - vocab:
        raise Problem("Please clarify the metric, period and filters. For example, ask “compare revenue for products 101 and 102 in Q1 2025”.")
    carry = previous if followup(low) else None
    if followup(low) and not previous:
        raise Problem("Choose a metric and period first so I can resolve that follow-up.")
    products = requested_products(low, carry) or ()
    start, end, qualifiers = parse_period(PRODUCT_LIST.sub(" ", low), carry, today)
    if re.search(r"\d", re.sub(r"\b(?:top|bottom|highest|lowest)\s+\d+\b|\b2 action items\b", "", qualifiers)):
        raise Problem("Please clarify the dates, product IDs or requested ranking.")
    metric = parse_metric(low, carry)
    states = tuple(STATE_CASE[m[0].casefold()] for m in STATE_NAME.finditer(low)) or (carry.states if carry else ())
    group = carry.group if carry else "total"
    dimensions = set()
    for match in re.finditer(r"\bby\s+(\w+)(?:\s+and\s+(months?|products?|states?|regions?)\b)?", low):
        dimensions.update(word.rstrip("s") for word in match.groups() if word)
    if dimensions - {"product", "month", "state", "region"}:
        raise Problem("Please choose a breakdown by product, month or state.")
    combined = bool(re.search(r"\b(?:combined|total for (?:the )?products)\b", low))
    by_product = "product" in dimensions or (not combined and re.search(r"\bproducts?\b", low)
                                               and (len(products) > 1 or not products))
    by_state = bool({"state", "region"} & dimensions) or (len(states) > 1 and not combined)
    if by_product and by_state:
        raise Problem("Please choose either a product or a state breakdown for this analysis.")
    if by_product:
        group = "product"
    elif by_state:
        group = "state"
    elif combined:
        group = "total"
    if "month" in dimensions or re.search(r"\b(monthly|months|trend|trends)\b", qualifiers):
        group = "month_product" if "product" in group else "month_state" if "state" in group else "month"
    if group == "total" and "report" in low and not carry:
        group = "month"
    if re.search(r"\b(top|bottom|highest|lowest)\s*(?:\d+\s*)?customers?", low):
        if metric != "revenue" or group != "total":
            raise Problem("Customer ranks support total spending for one selection. Please clarify the ranking.")
        group = "customer_rank"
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
                  "including churn, product names without an ID mapping, country-level filters or breakdowns, "
                  "non-US regional comparisons and causal claims "
                  "without measurable components. For 'why' compare descriptive units and price or spend per buyer. "
                  "Every query plan must contain metric, group, start, end, products (array of integer IDs), "
                  "states (array of spelled US states), limit (1 to 50), order (highest, lowest, chronological). "
                  f"Metrics: {METRICS}. Groups: {GROUPS}. Use customer_rank with revenue only. "
                  "Dates are ISO with exclusive end. Default to last complete quarter. Retain previous filters and metric "
                  "for follow-ups; reset for new independent questions. A quarter in a comparison sets the date filter. "
                  "For a comparison of products over one quarter, use group=product and one total per product. "
                  "A last-N-months window covers the last N complete UTC months. It does not imply monthly grouping. Use month_product for a monthly product breakdown. "
                  "Select the grouping from the current question even when a retrieved example has a different grouping. "
                  "Order time series chronologically. Preserve the exact explicitly selected product set and states. "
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
            check_country_scope(text)
            plan = validate(data["plan"], scope)
            explicit = requested_products(text, previous)
            if explicit is not None:
                exact = set(plan.products) == set(explicit)
                if not explicit:
                    exact = set(plan.products or scope) == set(scope)
                if not exact:
                    raise Problem("The product selection could not be verified. Please repeat the product IDs.")
            return "query", plan
        except HTTPError as exc:
            raise BackendError("model_limit" if exc.code == 429 else "model_unavailable") from exc
        except (URLError, OSError) as exc:
            raise BackendError("model_unavailable") from exc
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            raise BackendError("model_format") from exc
