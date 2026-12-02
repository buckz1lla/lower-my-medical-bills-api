import json
import re
from pathlib import Path
from typing import Optional

_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "cms_rates.json"

# Load once at import time
with open(_DATA_PATH, "r", encoding="utf-8") as f:
    _CMS_RATES: list[dict] = json.load(f)

_BY_CPT: dict[str, dict] = {row["cpt"]: row for row in _CMS_RATES}

# Amounts come from the CMS Physician Fee Schedule Relative Value File.
_SOURCE = "CMS Physician Fee Schedule Relative Value File, RVU26D (October 2026 release)"

def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def search_procedures(query: str, limit: int = 8) -> list[dict]:
    """Return up to `limit` procedures whose description best matches the query."""
    tokens = _tokenize(query)
    if not tokens:
        return []

    scored = []
    for row in _CMS_RATES:
        desc_tokens = _tokenize(row["description"])
        cat_tokens = _tokenize(row["category"])
        overlap = len(tokens & (desc_tokens | cat_tokens))
        if overlap:
            scored.append((overlap, row))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [row for _, row in scored[:limit]]


def check_fair_price(
    billed_amount: float,
    cpt_code: Optional[str] = None,
    procedure_query: Optional[str] = None,
) -> dict:
    """
    Compare a billed amount with the national Medicare payment amount.

    Provide either `cpt_code` (exact lookup) or `procedure_query` (best-match).
    Returns the amounts and a plain ratio, or raises ValueError if no procedure
    can be found. It deliberately returns no verdict: a Medicare amount alone
    cannot show whether a bill is correct.
    """
    if billed_amount <= 0:
        raise ValueError("billed_amount must be greater than zero.")

    # Resolve procedure
    if cpt_code:
        normalized = cpt_code.strip().lstrip("0") if False else cpt_code.strip()
        procedure = _BY_CPT.get(normalized)
        if procedure is None:
            raise ValueError(f"CPT code '{cpt_code}' not found in our benchmark data. Try searching by procedure name instead.")
    elif procedure_query:
        results = search_procedures(procedure_query, limit=1)
        if not results:
            raise ValueError("No matching procedure found. Try a different description or enter a CPT code.")
        procedure = results[0]
    else:
        raise ValueError("Provide either cpt_code or procedure_query.")

    medicare_rate = procedure["medicare_rate"]
    ratio = round(billed_amount / medicare_rate, 2)

    return {
        "cpt_code": procedure["cpt"],
        "procedure_name": procedure["description"],
        "category": procedure["category"],
        "medicare_rate": medicare_rate,
        "billed_amount": round(billed_amount, 2),
        "ratio": ratio,
        "non_facility_rate": procedure.get("non_facility_rate"),
        "facility_rate": procedure.get("facility_rate"),
        "source": _SOURCE,
        "disclaimer": (
            "National Medicare payment amounts before geographic adjustment. They are what Medicare "
            "pays the doctor or other professional and do not include a hospital or surgery center's "
            "facility charge. Private insurers and self-pay patients are not charged Medicare rates, "
            "so a higher bill is not proof of an error."
        ),
    }
