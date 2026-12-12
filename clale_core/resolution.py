"""RHE-02 Entity Resolution (RHE 1.0, oddíl IV).

EMS = 0,30 ID + 0,20 NAME + 0,15 ADDRESS + 0,15 OWNERSHIP + 0,10 DOMAIN + 0,10 ACTIVITY (0–100).
Přesná shoda právního identifikátoru má přednost před názvem. Konfliktní identifikátor (stejný typ,
jiná hodnota) u podobných záznamů (EMS ≥ 65) dá BLOCKED a sloučení se neprovede nikdy, ani tranzitivně.
"""
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

EMS_WEIGHTS = {"id": 0.30, "name": 0.20, "address": 0.15, "ownership": 0.15, "domain": 0.10, "activity": 0.10}
ID_TYPES = ("lei", "ico", "vat", "eori")  # pořadí = identifikační hierarchie
LEGAL_FORMS = ("s r o", "spol s r o", "a s", "k s", "v o s", "se", "gmbh", "ltd", "sro", "as")

AUTO_MERGE, PROBABLE, CANDIDATE, NO_MERGE, BLOCKED = "AUTO_MERGE", "PROBABLE", "CANDIDATE", "NO_MERGE", "BLOCKED"


def normalize_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    for form in sorted(LEGAL_FORMS, key=len, reverse=True):
        s = re.sub(rf"(^| ){form}$", "", s).strip()
    return s


def normalize_address(addr: str) -> str:
    s = unicodedata.normalize("NFKD", addr or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass(frozen=True)
class Match:
    ems: float
    decision: str
    conflicts: tuple[str, ...]
    exact_id: str | None


def id_conflicts(a: dict, b: dict) -> tuple[str, ...]:
    return tuple(t for t in ID_TYPES if a.get(t) and b.get(t) and a[t] != b[t])


def exact_id(a: dict, b: dict) -> str | None:
    for t in ID_TYPES:
        if a.get(t) and a.get(t) == b.get(t):
            return t
    return None


def ems(a: dict, b: dict) -> float:
    comp = {
        "id": 1.0 if exact_id(a, b) else 0.0,
        "name": _similar(normalize_name(a.get("name", "")), normalize_name(b.get("name", ""))),
        "address": _similar(normalize_address(a.get("address", "")), normalize_address(b.get("address", ""))),
        "ownership": 1.0 if a.get("parent") and a.get("parent") == b.get("parent") else 0.0,
        "domain": 1.0 if a.get("domain") and a.get("domain") == b.get("domain") else 0.0,
        "activity": 1.0 if a.get("nace") and a.get("nace") == b.get("nace") else 0.0,
    }
    return 100 * sum(EMS_WEIGHTS[k] * v for k, v in comp.items())


def match(a: dict, b: dict) -> Match:
    score = ems(a, b)
    conflicts = id_conflicts(a, b)
    ex = exact_id(a, b)
    if score < 65:
        decision = NO_MERGE          # různé subjekty: rozdílné IČO u nepodobných firem je normální stav
    elif conflicts:
        decision = BLOCKED           # podobné záznamy s konfliktním identifikátorem se nikdy neslučují
    elif score >= 95:
        decision = AUTO_MERGE
    elif score >= 85:
        decision = PROBABLE
    else:
        decision = CANDIDATE
    return Match(score, decision, conflicts, ex)


def resolve(records: list[dict]) -> tuple[dict[str, str], list[tuple[str, str, Match]]]:
    """Sloučí jen AUTO_MERGE páry (union-find). Vrací mapu záznam → kanonický klíč a seznam všech
    párů s rozhodnutím nad pásmem NO_MERGE nebo s konfliktem (k ruční kontrole a auditu)."""
    parent = {r["key"]: r["key"] for r in records}
    # identifikátory každé skupiny; sloučení dvou skupin s různou hodnotou stejného typu ID se odmítne,
    # takže konflikt neprojde ani tranzitivně (A~B, B~C, ale A a C mají různé IČO)
    group_ids = {r["key"]: {t: r[t] for t in ID_TYPES if r.get(t)} for r in records}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    pairs = []
    for i, a in enumerate(records):
        for b in records[i + 1:]:
            m = match(a, b)
            if m.decision != NO_MERGE:
                pairs.append((a["key"], b["key"], m))
            if m.decision == AUTO_MERGE:
                ra, rb = find(a["key"]), find(b["key"])
                ia, ib = group_ids[ra], group_ids[rb]
                if ra != rb and not any(t in ib and ib[t] != v for t, v in ia.items()):
                    keep, drop = min(ra, rb), max(ra, rb)
                    parent[drop] = keep
                    group_ids[keep] = {**ia, **ib}
    return {k: find(k) for k in parent}, pairs
