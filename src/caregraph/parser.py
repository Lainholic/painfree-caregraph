"""Bilingual (EN/KO) free-text health journal parser for open-ended logging."""

from __future__ import annotations

import re
from typing import Any

SYMPTOM_PATTERNS: list[tuple[str, str, list[str]]] = [
    ("Tinnitus", "Neurological", ["tinnitus", "ear ringing", "ringing in ears", "이명", "귀울림", "귀 울림", "귀가 먹먹", "귀먹먹"]),
    ("Neck & Shoulder Pain", "Musculoskeletal", ["neck pain", "shoulder pain", "stiff neck", "목 통증", "어깨 통증", "어깨 결림", "어깨뭉침", "어깨가 뭉", "목결림", "목이 뻐근"]),
    ("Lower Back Pain", "Musculoskeletal", ["lower back pain", "back pain", "허리 통증", "허리가 아", "요통"]),
    ("Headache", "Neurological", ["headache", "migraine", "두통", "편두통", "머리아픔", "머리 아픔", "머리가 아", "머리 아"]),
    ("Dizziness", "Neurological", ["dizziness", "dizzy", "vertigo", "어지럼", "어지러움", "어지럽", "현기증"]),
    ("Indigestion", "Digestive", ["indigestion", "heartburn", "stomachache", "acid reflux", "소화불량", "소화 불량", "속쓰림", "속이 쓰", "속 쓰", "위통", "더부룩"]),
    ("Dry Eyes", "Sensory", ["dry eyes", "eye strain", "눈 뻑뻑", "눈이 뻑뻑", "안구건조", "눈 피로"]),
    ("Brain Fog", "Cognitive", ["brain fog", "unfocused", "멍함", "집중력 저하", "브레인포그"]),
    ("Joint Swelling", "Musculoskeletal", ["joint swelling", "joint pain", "붓기", "관절통", "부종"]),
]

TRIGGER_PATTERNS: list[tuple[str, str, list[str]]] = [
    ("Caffeine", "Diet", ["coffee", "coffees", "caffeine", "espresso", "americano", "커피", "카페인", "아메리카노"]),
    ("Overwork", "Workload", ["overwork", "late night work", "overtime", "야근", "과로", "무리"]),
    ("Rain / Low Pressure", "Weather", ["rain", "rainy", "low pressure", "humid", "비", "비가", "비는", "비 오", "비오", "저기압", "습함", "장마"]),
    ("Late Screen Time", "Lifestyle", ["late screen", "screen work", "doomscroll", "폰 오래", "야간 모니터", "늦게까지 화면"]),
    ("Alcohol", "Diet", ["alcohol", "beer", "wine", "soju", "음주", "술", "술을", "술이", "술 마", "맥주", "소주"]),
    ("Skipped Meal", "Diet", ["skipped meal", "fasting", "공복", "식사 거름", "끼니 거름"]),
    ("High Stress", "Mental", ["stressed", "stress", "anxious", "스트레스", "긴장", "불안"]),
]

CARE_PATTERNS: list[tuple[str, str, list[str]]] = [
    ("Ibuprofen (NSAID)", "Medication", ["ibuprofen", "advil", "nsaid", "이부프로펜", "소염진통제"]),
    ("Acetaminophen", "Medication", ["tylenol", "acetaminophen", "타이레놀", "아세트아미노펜"]),
    ("Magnesium", "Supplement", ["magnesium", "마그네슘"]),
    ("Vitamin B12", "Supplement", ["b12", "vitamin b12", "vitamin b", "비타민b", "비타민 b"]),
    ("Omega-3", "Supplement", ["omega-3", "omega 3", "오메가3"]),
    ("Physical Therapy", "Therapy", ["physical therapy", "physio", "stretching", "물리치료", "스트레칭", "도수치료"]),
    ("Warm Compress / Rest", "Self-Care", ["rest", "nap", "warm compress", "휴식", "낮잠", "온찜질"]),
    ("Clinic Visit", "Medical", ["clinic", "doctor", "hospital", "ent", "병원", "진료", "이비인후과", "정형외과"]),
]

_EN_NEGATION_RE = re.compile(r"(?:^|\b)(?:no|without|not|did not|didn't|never)\s+(?:(?:take|taking|use|using|have|having|drink|drinking|eat|eating)\s+)?$")
_KO_NEGATION_RE = re.compile(r"^[은는이가을를도]?\s*(?:없음|없고|없다|안\s*함|안\s*먹|안먹|복용\s*안|하지\s*않)")


def _find_unnegated_match(text_lower: str, kw: str) -> re.Match[str] | None:
    """Match keyword with word boundaries for ASCII and reject negated phrases."""
    if re.fullmatch(r"[a-z0-9\s\-]+", kw):
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])")
    elif len(kw) == 1 and re.fullmatch(r"[가-힣]", kw):
        pattern = re.compile(rf"(?<![가-힣]){re.escape(kw)}(?![가-힣])")
    else:
        pattern = re.compile(re.escape(kw))

    for m in pattern.finditer(text_lower):
        prefix = text_lower[max(0, m.start() - 20):m.start()]
        suffix = text_lower[m.end():min(len(text_lower), m.end() + 16)]
        if _EN_NEGATION_RE.search(prefix) or _KO_NEGATION_RE.search(suffix):
            continue
        return m
    return None


def _extract_severity(text_lower: str, match_end: int, default: int = 5) -> int:
    """Extract an explicit 1-10 severity right after the matched symptom, ignoring sleep hours."""
    window = text_lower[match_end:min(len(text_lower), match_end + 16)]
    m = re.match(r"\s*[:=]?\s*(\d{1,2})(?!\d|\s*(?:h|hr|hrs|시간))\s*(?:/10|점)?", window)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 10:
            return val
    return default


def compute_states(sleep_hours: float | None, fatigue: int | None) -> list[dict[str, Any]]:
    """Compute threshold State nodes from final numeric sleep and fatigue metrics."""
    states: list[dict[str, Any]] = []
    if sleep_hours is not None and sleep_hours < 6.0:
        states.append({"name": "Low Sleep (<6h)", "value": f"{sleep_hours}h"})
    elif sleep_hours is not None and sleep_hours >= 7.5:
        states.append({"name": "Good Sleep (>=7.5h)", "value": f"{sleep_hours}h"})
    if fatigue is not None and fatigue >= 7:
        states.append({"name": "High Fatigue", "value": f"{fatigue}/10"})
    return states


def parse_journal_entry(note: str) -> dict[str, Any]:
    """Parse a free-text EN/KO health journal note into graph-ready entities."""
    text_lower = note.lower()

    sleep_hours: float | None = None
    m_sleep = re.search(r"(?:slept|sleep|수면|잠)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|시간)", text_lower)
    if not m_sleep:
        m_sleep = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|시간)\s*(?:sleep|slept|수면|잠|잤)", text_lower)
    if m_sleep:
        sleep_hours = float(m_sleep.group(1))

    fatigue: int | None = None
    m_fat = re.search(r"(?:fatigue|tired|피로도?|피곤)\s*[:=]?\s*(\d{1,2})(?:\s*/10)?", text_lower)
    if m_fat:
        fatigue = min(10, max(1, int(m_fat.group(1))))
    elif any(_find_unnegated_match(text_lower, k) for k in ["exhausted", "very tired", "극심한 피로", "녹초", "피곤"]):
        fatigue = 8

    condition: int | None = None
    m_cond = re.search(r"(?:condition|컨디션)\s*[:=]?\s*(\d{1,2})(?:\s*/10)?", text_lower)
    if m_cond:
        condition = min(10, max(1, int(m_cond.group(1))))

    symptoms: list[dict[str, Any]] = []
    seen_sym: set[str] = set()
    for name, cat, kws in SYMPTOM_PATTERNS:
        for kw in kws:
            m = _find_unnegated_match(text_lower, kw)
            if m and name not in seen_sym:
                seen_sym.add(name)
                symptoms.append({
                    "name": name,
                    "category": cat,
                    "severity": _extract_severity(text_lower, m.end(), default=6),
                })
                break

    tags: list[str] = []
    seen_tags: set[str] = set()
    for tag in re.findall(r"#([A-Za-z0-9가-힣_\-]+)", note):
        clean = tag.replace("_", " ").strip()
        if clean and clean.lower() not in seen_tags:
            seen_tags.add(clean.lower())
            tags.append(clean)

    triggers: list[dict[str, Any]] = []
    seen_trig: set[str] = set()
    for name, cat, kws in TRIGGER_PATTERNS:
        for kw in kws:
            if _find_unnegated_match(text_lower, kw) and name not in seen_trig:
                seen_trig.add(name)
                triggers.append({"name": name, "category": cat, "intensity": "noted"})
                break

    care_items: list[dict[str, Any]] = []
    seen_care: set[str] = set()
    for name, kind, kws in CARE_PATTERNS:
        for kw in kws:
            if _find_unnegated_match(text_lower, kw) and name not in seen_care:
                seen_care.add(name)
                care_items.append({"name": name, "kind": kind, "note": "logged in journal"})
                break

    return {
        "sleep_hours": sleep_hours,
        "fatigue": fatigue,
        "condition": condition,
        "symptoms": symptoms,
        "triggers": triggers,
        "care_items": care_items,
        "states": compute_states(sleep_hours, fatigue),
        "tags": tags,
    }


def extract_with_optional_llm(note: str) -> tuple[dict[str, Any] | None, str]:
    """Optionally extract extra entities via Gemini REST API if GEMINI_API_KEY is set."""
    import json
    import os
    import urllib.request

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "no_api_key"

    model = os.environ.get("CAREGRAPH_GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
        return None, "invalid_model"
    prompt = (
        "Extract health journal entities as strict JSON with keys: "
        "symptoms ([{name, category, severity(1-10)}]), "
        "triggers ([{name, category}]), care_items ([{name, kind}]). "
        f"Note: {note}"
    )
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }).encode("utf-8")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text), "applied"
    except Exception:
        return None, "failed"


def parse_journal_with_optional_ai(note: str, *, use_ai: bool = False) -> dict[str, Any]:
    """Run local deterministic parser, and only call LLM when explicitly opted in."""
    base = parse_journal_entry(note)
    base["ai_status"] = "disabled"
    if not use_ai:
        return base
    extra, ai_status = extract_with_optional_llm(note)
    base["ai_status"] = ai_status
    if not isinstance(extra, dict):
        return base

    try:
        seen_sym = {s["name"].lower() for s in base["symptoms"]}
        for s in extra.get("symptoms", []) or []:
            name = str(s.get("name", "")).strip()
            if name and name.lower() not in seen_sym:
                seen_sym.add(name.lower())
                base["symptoms"].append({
                    "name": name,
                    "category": str(s.get("category", "AI Extracted")),
                    "severity": min(10, max(1, int(s.get("severity", 5)))),
                })

        seen_trig = {t["name"].lower() for t in base["triggers"]}
        for t in extra.get("triggers", []) or []:
            name = str(t.get("name", "")).strip()
            if name and name.lower() not in seen_trig:
                seen_trig.add(name.lower())
                base["triggers"].append({
                    "name": name,
                    "category": str(t.get("category", "Lifestyle")),
                    "intensity": "ai_extracted",
                })

        seen_care = {c["name"].lower() for c in base["care_items"]}
        for c in extra.get("care_items", []) or []:
            name = str(c.get("name", "")).strip()
            if name and name.lower() not in seen_care:
                seen_care.add(name.lower())
                base["care_items"].append({
                    "name": name,
                    "kind": str(c.get("kind", "Self-Care")),
                    "note": "ai_extracted",
                })
    except Exception:
        base["ai_status"] = "failed"
    return base


def normalize_painfree_records(payload: Any) -> list[dict[str, Any]]:
    """Convert PainFree JSON export records (list or {records/logs: [...]}) into log_episode kwargs."""
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("records") or payload.get("logs") or []
    else:
        raise ValueError("PainFree JSON payload must be a list or object with 'records'/'logs'")
    normalized: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, dict):
            continue
        from datetime import date as dt_date
        date_str = str(item.get("date") or item.get("timestamp", ""))[:10].strip()
        if not date_str:
            raise ValueError("PainFree record is missing 'date'")
        dt_date.fromisoformat(date_str)
        area = str(item.get("area") or item.get("part") or item.get("bodyPart") or "").strip()
        sev = item.get("severity") or item.get("intensity") or item.get("level")
        note = str(item.get("note") or item.get("memo") or "").strip()
        if area and area not in note:
            note = f"{area} {sev}/10. {note}".strip() if sev else f"{area}. {note}".strip()
        parsed = parse_journal_entry(note)
        if area:
            if sev is not None:
                explicit_sev = int(sev)
                if not (1 <= explicit_sev <= 10):
                    raise ValueError("PainFree severity must be between 1 and 10")
            else:
                explicit_sev = 5
            matched = [s for s in parsed["symptoms"] if area.lower() in s["name"].lower() or s["name"].lower() in area.lower()]
            if matched:
                for s in matched:
                    s["severity"] = explicit_sev
            else:
                parsed["symptoms"].append({
                    "name": area,
                    "category": "PainFree Import",
                    "severity": explicit_sev,
                })
        normalized.append({
            "date": date_str,
            "raw_note": note or f"PainFree record ({date_str})",
            "sleep_hours": float(item["sleep_hours"]) if item.get("sleep_hours") is not None else parsed["sleep_hours"],
            "fatigue": int(item["fatigue"]) if item.get("fatigue") is not None else parsed["fatigue"],
            "condition": int(item["condition"]) if item.get("condition") is not None else parsed["condition"],
            "symptoms": parsed["symptoms"],
            "triggers": parsed["triggers"],
            "care_items": parsed["care_items"],
            "tags": parsed["tags"],
            "states": compute_states(
                float(item["sleep_hours"]) if item.get("sleep_hours") is not None else parsed["sleep_hours"],
                int(item["fatigue"]) if item.get("fatigue") is not None else parsed["fatigue"],
            ),
        })
    return normalized


EMBEDDING_DIM = 32

_CONCEPT_AXES: list[tuple[str, list[str]]] = [
    ("tinnitus", ["tinnitus", "ear ringing", "ringing in ears", "이명", "귀울림", "귀 울림", "귀먹먹", "귀가 먹먹", "귀에서 삐", "삐 소리"]),
    ("neck_shoulder", ["neck pain", "shoulder pain", "stiff neck", "목 통증", "목결림", "목이 뻐근", "어깨 통증", "어깨 결림", "어깨뭉침", "어깨가 뭉"]),
    ("lower_back", ["lower back", "back pain", "허리 통증", "허리가 아", "요통"]),
    ("headache", ["headache", "migraine", "두통", "편두통", "머리아픔", "머리 아픔", "머리가 아"]),
    ("dizziness", ["dizziness", "dizzy", "vertigo", "어지럼", "어지러움", "어지럽", "현기증"]),
    ("indigestion", ["indigestion", "heartburn", "stomachache", "acid reflux", "소화불량", "소화 불량", "속쓰림", "속이 쓰", "위통", "더부룩"]),
    ("dry_eyes", ["dry eyes", "eye strain", "눈 뻑뻑", "눈이 뻑뻑", "안구건조", "눈 피로"]),
    ("brain_fog", ["brain fog", "unfocused", "멍함", "집중력 저하", "브레인포그"]),
    ("joint_swelling", ["joint swelling", "joint pain", "관절통", "부종", "붓기"]),
    ("low_sleep", ["low sleep", "poor sleep", "insomnia", "수면 부족", "잠 부족", "불면", "밤샘"]),
    ("good_sleep", ["good sleep", "deep sleep", "숙면", "꿀잠"]),
    ("fatigue", ["fatigue", "tired", "exhausted", "피로", "피곤", "녹초"]),
    ("caffeine", ["coffee", "coffees", "caffeine", "espresso", "americano", "커피", "카페인", "아메리카노"]),
    ("overwork", ["overwork", "late night work", "overtime", "deadline", "야근", "과로"]),
    ("weather", ["rain", "rainy", "low pressure", "humid", "비가", "비는", "비 오", "저기압", "습함", "장마"]),
    ("screen", ["late screen", "screen work", "doomscroll", "폰 오래", "야간 모니터", "늦게까지 화면"]),
    ("alcohol", ["alcohol", "beer", "wine", "soju", "음주", "술을", "술이", "술 마", "맥주", "소주"]),
    ("skipped_meal", ["skipped meal", "empty stomach", "fasting", "공복", "식사 거름", "끼니 거름"]),
    ("stress", ["stress", "stressed", "anxious", "스트레스", "긴장", "불안"]),
    ("nsaid", ["ibuprofen", "advil", "nsaid", "이부프로펜", "소염진통제"]),
    ("acetaminophen", ["tylenol", "acetaminophen", "타이레놀", "아세트아미노펜"]),
    ("magnesium", ["magnesium", "마그네슘"]),
    ("vitamin_b12", ["b12", "vitamin b12", "vitamin b", "비타민b", "비타민 b"]),
    ("omega3", ["omega-3", "omega 3", "오메가3"]),
    ("physio", ["physical therapy", "physio", "stretching", "물리치료", "스트레칭", "도수치료"]),
    ("rest_care", ["warm compress", "rest", "nap", "휴식", "낮잠", "온찜질"]),
    ("clinic", ["clinic", "doctor", "hospital", "ent", "병원", "진료", "이비인후과", "정형외과"]),
    ("sleep_general", ["sleep", "slept", "수면", "잤"]),
    ("pain_general", ["pain", "ache", "통증", "아픔", "결림"]),
    ("medication_general", ["medication", "medicine", "took", "복용", "진통제"]),
    ("supplement_general", ["supplement", "vitamin", "영양제", "보충제"]),
    ("condition_recovery", ["steady", "stable", "condition", "컨디션", "회복", "호전"]),
]


def _match_concept_term(text_lower: str, term: str) -> bool:
    if re.fullmatch(r"[a-z0-9\s\-]+", term):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text_lower))
    return term in text_lower


def compute_episode_embedding(text: str) -> list[float]:
    """Compute a deterministic 32-dim L2-normalized bilingual health concept vector."""
    import math

    low = (text or "").lower()
    vec = [0.0] * EMBEDDING_DIM
    if not low.strip():
        return vec

    for idx, (_axis, kws) in enumerate(_CONCEPT_AXES):
        hits = sum(1 for kw in kws if _match_concept_term(low, kw))
        if hits > 0:
            vec[idx] = 1.0 + 0.15 * min(3, hits - 1)

    m_sleep = re.search(r"(?:slept|sleep|수면|잠)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|시간)", low)
    if m_sleep:
        sh = float(m_sleep.group(1))
        if sh < 6.0:
            vec[9] = max(vec[9], 1.0)
        elif sh >= 7.5:
            vec[10] = max(vec[10], 1.0)

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [round(v / norm, 6) for v in vec]


_AMBIGUOUS_INDEX_TERMS = {"귀가 먹먹", "비가", "비는", "비 오", "술을", "술이", "술 마", "속이 쓰", "속 쓰", "머리가 아", "머리 아", "목이 뻐근", "어깨가 뭉", "허리가 아", "눈이 뻑뻑", "귀에서 삐", "삐 소리"}


def build_search_terms(
    note: str,
    *,
    symptoms: list[dict[str, Any]] | None = None,
    triggers: list[dict[str, Any]] | None = None,
    care_items: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | None = None,
    tags: list[str] | None = None,
) -> str:
    """Build bilingual search terms indexed by Relate FULLTEXT INDEX."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(val: str) -> None:
        v = val.strip()
        if v and v not in _AMBIGUOUS_INDEX_TERMS and len(v) >= 2 and v.lower() not in seen:
            seen.add(v.lower())
            terms.append(v)

    alias_map: dict[str, list[str]] = {}
    for group in (SYMPTOM_PATTERNS, TRIGGER_PATTERNS, CARE_PATTERNS):
        for name, _cat, kws in group:
            alias_map[name] = kws

    for item in (symptoms or []):
        name = item["name"]
        add(name)
        for kw in alias_map.get(name, []):
            add(kw)
    for item in (triggers or []):
        name = item["name"]
        add(name)
        for kw in alias_map.get(name, []):
            add(kw)
    for item in (care_items or []):
        name = item["name"]
        add(name)
        for kw in alias_map.get(name, []):
            add(kw)
    for item in (states or []):
        add(item["name"])
    for tg in (tags or []):
        add(tg)

    low = (note or "").lower()
    for _axis, kws in _CONCEPT_AXES:
        if any(_match_concept_term(low, kw) for kw in kws):
            for kw in kws[:6]:
                add(kw)

    return " ".join(terms)


def semantic_similarity(text_a: str, text_b: str) -> float:
    """Compute zero-cost bilingual concept-vector cosine + token similarity (0..1)."""
    va = compute_episode_embedding(text_a)
    vb = compute_episode_embedding(text_b)
    cos = sum(a * b for a, b in zip(va, vb))

    ta = set(re.findall(r"[a-z0-9가-힣]{2,}", (text_a or "").lower()))
    tb = set(re.findall(r"[a-z0-9가-힣]{2,}", (text_b or "").lower()))
    jacc = (len(ta & tb) / len(ta | tb)) if (ta and tb) else 0.0

    if cos == 0.0:
        return round(jacc, 3)
    return round(min(1.0, 0.75 * cos + 0.25 * jacc), 3)
