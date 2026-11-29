"""Evidence-only presentation. Never render prompt, model prose or raw database strings."""
from collections import defaultdict
from datetime import date, timedelta

from .domain import LABELS, MONEY, metric_value

def number(value, metric):
    return f"${value:,.2f}" if metric in MONEY else f"{value:,.0f}"

def label(r, index, plan):
    parts = []
    if "month" in r: parts.append(r["month"])
    if "product" in r: parts.append(f"Product {r['product']}")
    if "state" in r: parts.append(r["state"])
    if plan.group == "customer_rank": parts.append(f"Anonymous rank {index+1}")
    return " / ".join(parts) or "Selected assortment"

def render(plan, rows, truncated, report=False):
    metric = plan.metric
    end = date.fromisoformat(plan.end) - timedelta(days=1)
    span = f"{plan.start} through {end} UTC"
    title = f"{LABELS[metric]} | {span}"
    filters = ["products " + (", ".join(map(str, plan.products)) if plan.products else "in your assortment"),
               ", ".join(plan.states) if plan.states else "all regions"]
    labels = [label(row,i,plan) for i,row in enumerate(rows)]
    text = [title, "Scope: " + " · ".join(filters), "",
            f"{'Group':<32} {LABELS[metric]:>23} {'Units':>8} {'Buyers':>8}"]
    for name, row in zip(labels,rows):
        text.append(f"{name:<32} {number(metric_value(row,metric),metric):>23} {row['units']:>8,} {row['buyers']:>8,}")
    if truncated: text.append(f"Showing the first {len(rows)} groups in the requested order.")
    if plan.group != "customer_rank":
        text.append("Groups with fewer than 3 buyers are suppressed.")
    if plan.group == "customer_rank":
        text.append("Ranks apply only to this selection. Customers are anonymous.")
    strongest = max(range(len(rows)), key=lambda i: metric_value(rows[i],metric))
    lead = rows[strongest]
    text += ["", f"Finding: {labels[strongest]} recorded {number(metric_value(lead,metric),metric)} "
                 f"in {LABELS[metric].lower()} across {lead['orders']:,} completed-item orders."]
    first_action = None
    if plan.group in ("product","state") and len(rows)==2:
        high, low = sorted(rows, key=lambda r: metric_value(r,metric), reverse=True)
        diff = metric_value(high,metric)-metric_value(low,metric)
        text.append(f"The difference is {number(diff,metric)}. "
                    f"{label(high,0,plan)} averaged ${high['revenue']/high['units']:,.2f} per unit "
                    f"on {high['units']} units; {label(low,0,plan)} averaged "
                    f"${low['revenue']/low['units']:,.2f} on {low['units']} units.")
        if metric == "spend_per_buyer":
            text.append(f"Units per active buyer: {high['units']/high['buyers']:.2f} for {label(high,0,plan)}, "
                        f"{low['units']/low['buyers']:.2f} for {label(low,0,plan)}.")
            first_action = (f"Compare the product mix and order frequency in {label(low,0,plan)} "
                            f"with {label(high,0,plan)} to investigate the {number(diff,metric)} spend-per-buyer gap.")
        elif metric == "revenue":
            first_action = (f"Review unit availability for {label(high,0,plan)} and {label(low,0,plan)}. "
                            f"Compare the observed {high['units']} and {low['units']} units with inventory records "
                            "before changing replenishment.")
    action_subject = labels[strongest]
    if plan.group in ("month_product","month_state") and not truncated and metric == "revenue":
        dimension = "product" if "product" in plan.group else "state"
        pairs = defaultdict(dict)
        for r in rows: pairs[r["month"]][r[dimension]] = r["revenue"]
        members = sorted({r[dimension] for r in rows})
        if len(members)==2:
            a,b = members
            gaps = [(m, vals[a]-vals[b]) for m,vals in pairs.items() if a in vals and b in vals]
            if gaps:
                month,gap = max(gaps,key=lambda item: abs(item[1]))
                text.append(f"Largest absolute revenue gap among months with both groups: {month}, "
                            f"${abs(gap):,.2f}" + (f" in favor of {a if gap>0 else b}." if gap else " (tie)."))
                net = sum(g for _, g in gaps)
                if net and 0 < gap/net <= 1 and len(gaps)==len(pairs):
                    text.append(f"That month accounts for {100*gap/net:.1f}% of the "
                                f"${abs(net):,.2f} net difference across the paired months shown.")
                action_subject = month
                first_action = (f"Review units and realized prices for {a} and {b} in {month}, "
                                f"where the sales gap reached ${abs(gap):,.2f}. "
                                "Check stock availability before attributing the gap to demand.")
    if report:
        text += ["", "Action items",
                 "1. " + (first_action or f"Review {action_subject} with the merchandising team. Check its unit volume "
                          "and realized price against the prior comparable period before changing price or stock."),
                 f"2. Use {number(metric_value(lead,metric),metric)} for {labels[strongest]} as a baseline. "
                 "Repeat the same metric and filters next period and investigate any material change."]
    return title, "\n".join(text)
