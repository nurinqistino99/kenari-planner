"""Phase 4: rule-based (regex) message parser = the FALLBACK when the LLM is unavailable,
too slow, or returns invalid output. Same output format as parser_llm.py.

It knows the common phrasings (stations by name, "about N days", "half capacity", "Day 6-10",
"+4 days", "a week", "replace X with Y", "needs 3 x IC-PWR", "yield ~92%", "400 pcs quarantined").
It is deliberately simple: unusual wording gives type "none" with low confidence rather than a guess.
"""
import re

from planner.guard import detect_injection

STATION_WORDS = [   # order matters: more specific first
    ("S2", r"\b(S2|reflow|oven|AOI)\b"),
    ("S1", r"\b(S1|SMT|printer|print|stencil|pick[- ]and[- ]place|placement|placer)\b"),
    ("S3", r"\b(S3|manual insertion|insertion)\b"),
    ("S4", r"\b(S4|wave solder|wave)\b"),
    ("S5", r"\b(S5|ICT|FCT|tester|test station|testing|test)\b"),
    ("S6", r"\b(S6|final assembly|packing|pack line|pack)\b"),
]
SUPPLIER_WORDS = [("PACIFIC-ASIA", r"pacific[ -]?asia|pacific"), ("KLTRADE", r"kl ?trade")]
UNCERTAIN = r"\b(about|around|approx\w*|roughly|thinks?|maybe|probably|estimate\w*|expect\w*|likely|hopefully)\b|~"
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "a": 1, "an": 1, "half a": 0.5}


def _num(s):
    s = s.strip().lower()
    return NUM_WORDS[s] if s in NUM_WORDS else float(s)


def _station(text):
    for s, rx in STATION_WORDS:
        if re.search(rx, text, re.IGNORECASE):
            return s
    return None


def _find_codes(text, codes):
    """Codes from master data mentioned in the text, in order of appearance (longest match first)."""
    found = []
    for c in sorted(codes, key=len, reverse=True):
        for m in re.finditer(r"(?<![A-Z0-9-])" + re.escape(c) + r"(?![A-Z0-9-])", text, re.IGNORECASE):
            if not any(a <= m.start() < b for _, a, b in found):
                found.append((c, m.start(), m.end()))
    return [c for c, _, _ in sorted(found, key=lambda x: x[1])]


def _product(text, master):
    codes = _find_codes(text, master["products"])
    if codes:
        return codes[0]
    for p, info in master["products"].items():   # by name, e.g. "LED driver"
        if re.search(r"\b" + re.escape(info["name"]) + r"\b", text, re.IGNORECASE):
            return p
    return None


def _day_range(text, msg_day):
    m = re.search(r"\bday\s*(\d+)\s*(?:\([^)]*\)\s*)?(?:-|–|to|until|and)\s*(?:day\s*)?(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\b(?:from|after|starting|since)\s+day\s*(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), None
    m = re.search(r"\bday\s*(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(1))
    return None, None


def _evidence(text, *patterns):
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            return m.group(0)[:120]
    return text[:60]


def _empty(**kw):
    f = dict(type="none", station=None, start_day=None, end_day=None, duration_days=None, capacity_lost_fraction=None,
             hours_lost=None, already_resolved=None, supplier=None, delay_days=None, product=None, old_material=None,
             new_material=None, qty_per_unit=None, material=None, qty=None, yield_pct=None, order_id=None,
             uncertain=False, evidence="")
    f.update(kw)
    return f


def parse(message, master):
    """message = {id, day, from_, channel, text}. Returns {facts, suspicious, injection_hits, summary, parser}."""
    text, day = message["text"], message["day"]
    low = text.lower()
    uncertain = bool(re.search(UNCERTAIN, text, re.IGNORECASE))
    facts = []

    # --- quality hold
    if re.search(r"quarantin|failed inspection|on hold|qa hold|reject(ed)? lot", low) and _find_codes(text, master["materials"]):
        mats = _find_codes(text, master["materials"])
        q = re.search(r"(\d[\d,]*)\s*(pcs|pieces|units|pc)\b", text, re.IGNORECASE)
        if mats and q:
            facts.append(_empty(type="quality_hold", material=mats[0], qty=int(q.group(1).replace(",", "")),
                                start_day=day, evidence=_evidence(text, r"\d[\d,]*\s*(pcs|pieces|units)[^.]*")))

    # --- BOM change (ECN)
    elif re.search(r"\becn\b|engineering change|\breplace\b.*\bwith\b|\bswitch(es|ed)? to\b|\bnow needs\b", low):
        p = _product(text, master)
        eff_m = re.search(r"(?:effective|from|starting)[^.]*?\bday\s*(\d+)", text, re.IGNORECASE)
        eff = int(eff_m.group(1)) if eff_m else _day_range(text, day)[0] or day
        old = new = qty = None
        m = re.search(r"replace\s+([A-Z0-9-]+)\s+with\s+([A-Z0-9-]+)", text, re.IGNORECASE)
        if m:
            old, new = m.group(1).upper(), m.group(2).upper()
        m2 = re.search(r"needs?\s+(\d+(?:\.\d+)?)\s*x\s*([A-Z0-9-]+)", text, re.IGNORECASE)
        if m2:
            qty, old, new = float(m2.group(1)), m2.group(2).upper(), m2.group(2).upper()
        m3 = re.search(r"switch(?:es|ed)?\s+to\s+([A-Z0-9-]+)", text, re.IGNORECASE)
        if m3 and not m:
            new = m3.group(1).upper()
            if p:   # the old part is the BOM material of the same family (ENCL-S -> ENCL-M)
                fam = new.split("-")[0]
                same = [l["material"] for l in master["products"][p]["bom"] if l["material"].split("-")[0] == fam and l["material"] != new]
                old = same[0] if same else None
        if p and new:
            facts.append(_empty(type="bom_change", product=p, old_material=old, new_material=new, qty_per_unit=qty,
                                start_day=eff, uncertain=False,
                                evidence=_evidence(text, r"replace[^.]*", r"needs?[^.]*", r"switch[^.]*")))

    # --- supplier delay
    elif any(re.search(rx, low) for _, rx in SUPPLIER_WORDS) and re.search(r"delay|slip|push|late|hold|congestion|omission", low):
        sup = next(s for s, rx in SUPPLIER_WORDS if re.search(rx, low))
        a, b = _day_range(text, day)
        d = None
        for rx in (r"\+\s*(\d+)\s*(?:working\s*)?days?", r"\((\d+)\s*working days?\)", r"by (?:about |around |~)?(\d+)\s*(?:working\s*)?days?",
                   r"(?:pushed|slip\w*|delayed)\s*(?:by\s*)?(?:about |around |~|roughly )?(\d+)\s*(?:working\s*)?days?", r"(\d+)\s*(?:working\s*)?days?"):
            mm = re.search(rx, text, re.IGNORECASE)
            if mm:
                d = int(mm.group(1))
                break
        if d is None and re.search(r"\ba week\b", low):
            d = 5
        if d:
            facts.append(_empty(type="supplier_delay", supplier=sup, start_day=a if a is not None else day, end_day=b,
                                delay_days=d, uncertain=uncertain, evidence=_evidence(text, r"[^.]*(delay|slip|push)[^.]*")))

    # --- yield drop
    elif re.search(r"\byield\b|\bscrap\b|reject rate", low):
        s = _station(text)
        p = _product(text, master)
        y = None
        # a scrap figure is read first: in "Yield X turun, scrap ~6%" the 6 belongs to scrap, not to yield
        # (found in the rehearsal: the old order read it as yield 6% and the fact was rejected)
        m = re.search(r"scrap[^.%]*?(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
        if m:
            y = 100 - float(m.group(1))
        m = re.search(r"yield[^.%]*?(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
        if m and y is None:
            y = float(m.group(1))
        a, b = _day_range(text, day)
        if a is None:
            n = re.search(r"(\d+)\s*days?", text)
            a, b = day, day + (int(n.group(1)) - 1 if n else 0)
        if s and y:
            facts.append(_empty(type="yield_drop", station=s, product=p, yield_pct=y, start_day=a, end_day=b,
                                uncertain=uncertain, evidence=_evidence(text, r"[^.]*(yield|scrap)[^.]*")))

    # --- breakdown
    elif re.search(r"fault|broke|breakdown|down\b|offline|stopped|failed|weak|not working|rosak|repair|lost .* capacity", low):
        s = _station(text)
        if s:
            frac = 0.5 if re.search(r"\bhalf\b|50 ?%", low) else 1.0
            past = re.search(r"\byesterday\b", low) and re.search(r"fixed|back|resolved|running again|ok now", low)
            hours = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", text, re.IGNORECASE)
            if past:
                facts.append(_empty(type="breakdown", station=s, already_resolved=True, start_day=day - 1,
                                    hours_lost=float(hours.group(1)) if hours else None, uncertain=uncertain,
                                    evidence=_evidence(text, r"[^.]*(lost|offline)[^.]*")))
            else:
                dur = None
                m = re.search(r"(?:about|around|~|for|next|roughly)?\s*(\d+(?:\.\d+)?|one|two|three|four|five|half a)\s*(?:working\s*)?days?", text, re.IGNORECASE)
                if m:
                    dur = _num(m.group(1))
                elif re.search(r"back (?:by |on )?tomorrow|until tomorrow|rest of (?:the )?day|today", low):
                    dur = 1
                elif hours:
                    dur = None
                facts.append(_empty(type="breakdown", station=s, start_day=day, duration_days=dur,
                                    hours_lost=float(hours.group(1)) if (hours and dur is None) else None,
                                    capacity_lost_fraction=frac, uncertain=uncertain,
                                    evidence=_evidence(text, r"[^.]*(fault|broke|down|offline|stopped|weak|failed)[^.]*")))

    # --- order information (the order book itself is updated by the simulator)
    if not facts:
        m = re.search(r"\bO\d{4}\b", text)
        if m:
            facts.append(_empty(type="order_info", order_id=m.group(0), evidence=m.group(0)))

    hits = detect_injection(text)
    kinds = ", ".join(f["type"] for f in facts) or "none"
    return {"facts": facts, "suspicious": bool(hits), "injection_hits": hits, "summary": f"rules parser: {kinds}", "parser": "rules"}