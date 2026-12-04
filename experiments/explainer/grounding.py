"""Grounding guard for explanation text (template or LLM).

Checks that an alert only states numbers that exist in the stored role outputs, uses safe
wording, and agrees with the item it explains (confidence band, review flag, next step).
Pure Python, no dependencies, so the backend can import it as-is.

    report = check_alert(text_en, text_bn, item, roles, level="G2")
    report["ok"], report["problems"]
"""
from __future__ import annotations

import re

BN_TO_ASCII = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

# IDs and timestamps carry digits that are not readings: strip them before extracting numbers
ID_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z?)?")
CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
NUM_RE = re.compile(r"(?<![\w.])[+-]?\d+(?:\.\d+)?")

BANNED = ["theft", "illegal", "stolen", "fraud", "steal", "culprit", "excavate immediately",
          "চুরি", "অবৈধ", "জালিয়াতি"]

STEP_EN = {
    "acoustic_survey_verify": "Acoustic crew - verify before excavation",
    "pressure_survey": "Pressure survey in the area",
    "call_back_reporters": "Call back reporters to confirm before sending a crew",
    "data_billing_review": "Check meter and billing data - not a field job",
    "monitor": "Keep monitoring",
}


def numbers_in(text: str) -> list[str]:
    t = text.translate(BN_TO_ASCII)
    t = TS_RE.sub(" ", ID_RE.sub(" ", t))
    t = CLOCK_RE.sub(" ", t)
    return [m.group(0) for m in NUM_RE.finditer(t)]


def _walk(obj, out, key="", strings=False):
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, str):
        # numbers written by a role into its own evidence / caveat lines ("25 of 28 days")
        if strings and not key.startswith(("alert", "text")):
            out += [float(t) for t in numbers_in(obj)]
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
        if "minutes" in key:                     # "3 h 28 min" is shown from stale_minutes
            out += [float(int(obj) // 60), float(int(obj) % 60)]
        if key.endswith("share"):                # "80% of reports from social media" from social_share 0.8
            out.append(100.0 * float(obj))
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk(v, out, str(k), strings)
    elif isinstance(obj, (list, tuple)):
        out.append(float(len(obj)))              # counts of listed things ("2 open orders")
        for v in obj:
            _walk(v, out, key, strings)


def stored_values(item: dict, roles: dict, strings: bool = True) -> list[float]:
    """Numeric fields of the item and role outputs. strings=True also accepts numbers that a
    role wrote into its own text fields (evidence, caveats, conflicts), but never the alert text."""
    vals: list[float] = []
    _walk(item, vals, strings=strings)
    _walk(roles, vals, strings=strings)
    return vals


def _decimals(tok: str) -> int:
    return len(tok.split(".")[1]) if "." in tok else 0


def grounded(tok: str, values, tol_units: float = 0.0) -> bool:
    """A displayed number is grounded if some stored value rounds to it at the shown precision
    (sign optional: '+18%' and '18%' both match 18.2). tol_units widens the match by that many
    units of the last shown digit (0 = exact display match)."""
    x = abs(float(tok))
    d = _decimals(tok)
    unit = 10 ** -d
    for v in values:
        r = round(abs(v), d)
        if abs(r - x) <= tol_units * unit + 1e-9:
            return True
    return False


def resolve(path: str, roles: dict, key: str):
    """Value of a cited field like 'temporal.night_flow_pct' or
    'hydraulic.open_work_orders.age_days' (keyed by the cited id). None if not resolvable."""
    parts = path.split(".")
    if parts[0] not in roles:
        return None
    obj = roles[parts[0]]
    for p in parts[1:]:
        if "[" in p:
            return None                          # a derivation, not a stored field
        if isinstance(obj, list):
            match = [o for o in obj if isinstance(o, dict) and key in o.values()]
            if not match:
                return None
            obj = match[0]
        if not isinstance(obj, dict) or p not in obj:
            return None
        obj = obj[p]
    return obj


def cited_values(item: dict, roles: dict) -> list[float]:
    vals: list[float] = []
    for key, path in (item.get("cited_fields") or {}).items():
        v = resolve(path, roles, key)
        if v is not None:
            _walk(v, vals, path)
    return vals


def check_alert(text_en: str, text_bn: str, item: dict, roles: dict, level: str = "G2",
                tol_units: float = 0.0, strings: bool = True) -> dict:
    """G1 = every number is a stored value. G2 = G1 + safe wording + agreement with the item."""
    problems = []
    values = stored_values(item, roles, strings)
    for lang, text in (("en", text_en), ("bn", text_bn)):
        for tok in numbers_in(text or ""):
            if not grounded(tok, values, tol_units):
                problems.append(f"ungrounded number {tok} ({lang})")
    if level == "G2":
        low = ((text_en or "") + " " + (text_bn or "")).lower()
        for w in BANNED:
            if w in low:
                problems.append(f"unsafe wording: {w}")
        band = item.get("confidence_band")
        m = re.search(r"Confidence: (\w+)", text_en or "")
        if m and m.group(1) != band:
            problems.append(f"confidence band says {m.group(1)}, item is {band}")
        says_review = "review required" in (text_en or "")
        if bool(item.get("review_required")) != says_review:
            problems.append("review flag in text does not match item")
        m = re.search(r"Next step: (.+)", text_en or "")
        want = STEP_EN.get(item.get("next_step"), item.get("next_step"))
        if m and m.group(1).strip() != want:
            problems.append(f"next step text does not match item ({item.get('next_step')})")
    return {"ok": not problems, "problems": problems}
