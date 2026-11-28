"""Features for the local router.

Text becomes lowercase words, word bigrams and within-word char 4-grams. Ontology concept hits
add `concept:<id>`, `concept_cls:<class>` and a hit-count bucket. Coarse flags mark money,
access and incident vocabulary, and a title phrased as a question. Every feature name is hashed
(crc32, stable across processes) into a fixed dimension, and the binary vector is L2-normalised.
"""
from __future__ import annotations

import math
import re
import zlib
from collections.abc import Iterable

DIM = 1 << 18
FEATURE_VERSION = 1

_WORD = re.compile(r"[a-z0-9]+")

MONEY_TERMS = frozenset("""
    price prices pricing priced repricing discount discounts discounted invoice invoices invoiced
    invoicing payment payments pay paid payout payouts refund refunds refunded tax taxes taxed vat
    gst currency currencies fx credit credits debit ledger gl journal payroll salary salaries wage
    wages commission commissions rebate rebates margin margins cost costs costing billing billed bill
    bills charge charged charges chargeback chargebacks fee fees amount amounts total totals subtotal
    rounding rounded budget budgets revenue coupon coupons loyalty money cent cents dollar dollars usd
    eur gbp finance financial accounting receivable receivables payable payables valuation surcharge
    markup overcharged undercharged checkout quote quotes quotation tariff tariffs deposit deposits
    balance balances outstanding reconciliation settlement settlements penalty penalties
""".split())

ACCESS_TERMS = frozenset("""
    permission permissions permitted role roles access accessible acl rbac privilege privileges
    privileged admin admins administrator authorization authorize authorized unauthorized
    authentication authenticate authenticated auth oauth sso saml login logins logout password
    passwords token tokens mfa 2fa otp approval approvals approve approved approver approvers grant
    granted grants revoke revoked scope scopes impersonate impersonation share sharing shared
    visibility visible restricted restrict session sessions credential credentials secret secrets
    allowlist denylist denied forbidden 401 403 owner ownership superuser sudo leak leaked pii gdpr
    offboarding deactivate deactivated lockout
""".split())

INCIDENT_TERMS = frozenset("""
    outage outages down downtime incident incidents sev0 sev1 sev2 p0 p1 pager paged pagerduty oncall
    500 502 503 504 degraded degradation spike spiking crash crashing crashed crashloop
    crashloopbackoff rollback hotfix alert alerts alerting firing postmortem unavailable timeout
    timeouts latency stuck urgent emergency asap production prod
""".split())

QUESTION_OPENERS = frozenset("how what why where which who when is are can could should does do".split())


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def bigrams(ws: list[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(ws, ws[1:])]


def char_ngrams(word: str, n: int = 4) -> list[str]:
    padded = f"<{word}>"
    return [padded[i:i + n] for i in range(len(padded) - n + 1)]


def concept_ids(hits: Iterable) -> list[str]:
    """Accept concept ids or (id, score) pairs as returned by ontology.query.concepts_for_text."""
    return [h if isinstance(h, str) else str(h[0]) for h in hits]


def label_names(labels: Iterable | str | None) -> list[str]:
    """GitHub labels as plain strings or as `gh --json labels` objects with a name."""
    if isinstance(labels, str):
        labels = [labels]
    return [lab if isinstance(lab, str) else str(lab.get("name", "")) for lab in labels or ()]


def flags(ws: Iterable[str], concepts: Iterable[str] = ()) -> list[str]:
    concepts = list(concepts)
    vocab = set(ws)
    for c in concepts:
        vocab.update(words(c))
    out = []
    if vocab & MONEY_TERMS:
        out.append("money")
    if vocab & ACCESS_TERMS or any(c.startswith("Role:") for c in concepts):
        out.append("access")
    if vocab & INCIDENT_TERMS:
        out.append("incident")
    return out


def question_title(title: str) -> bool:
    """A title phrased as a question: it has a question mark or starts with a question word."""
    tw = words(title)
    return "?" in title or bool(tw and tw[0] in QUESTION_OPENERS)


def feature_names(title: str, body: str = "", labels: Iterable[str] = (),
                  concepts: Iterable[str] = ()) -> list[str]:
    concepts = list(concepts)
    tw, bw = words(title), words(body)
    names = {f"t:{w}" for w in tw}
    names.update(f"w:{w}" for w in tw + bw)
    names.update(f"b:{g}" for g in bigrams(tw) + bigrams(bw))
    names.update(f"c:{g}" for w in set(tw + bw) for g in char_ngrams(w))
    names.update(f"label:{w}" for lab in labels for w in words(lab))
    names.update(f"concept:{c}" for c in concepts)
    names.update(f"concept_cls:{c.split(':', 1)[0]}" for c in concepts)
    hits = len(set(concepts))
    names.add(f"concepts:{hits if hits < 3 else '3+'}")
    names.update(f"flag:{f}" for f in flags(tw + bw, concepts))
    if question_title(title):
        names.add("flag:question")
    return sorted(names)


def hash_feature(name: str, dim: int = DIM) -> int:
    return zlib.crc32(name.encode("utf-8")) % dim


def featurize(work_item: dict, concept_hits: Iterable = (), dim: int = DIM) -> dict[int, float]:
    """Sparse L2-normalised binary vector for a work item dict (title, body, labels)."""
    names = feature_names(work_item.get("title") or "", work_item.get("body") or "",
                          label_names(work_item.get("labels")), concept_ids(concept_hits))
    idx = {hash_feature(n, dim) for n in names}
    value = 1.0 / math.sqrt(len(idx))
    return dict.fromkeys(sorted(idx), value)
