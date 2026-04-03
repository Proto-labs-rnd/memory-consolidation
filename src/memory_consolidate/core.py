"""Core extraction, scoring, grouping, and diff logic.

All file I/O is wrapped with explicit error handling.
Scoring and grouping are pure functions (no side effects).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)


# ── sentinel ────────────────────────────────────────────────────────────

MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MiB safety limit


class ConsolidationError(Exception):
    """Base exception for memory-consolidate."""


class FileReadError(ConsolidationError):
    """Raised when a source file cannot be read."""


class CorruptedMemoryError(ConsolidationError):
    """Raised when MEMORY.md is corrupted or unreadable."""

# ── regexes ──────────────────────────────────────────────────────────────
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
BULLET_RE = re.compile(r"^(?:[-*]|\d+[.)])\s+")
PATHLIKE_RE = re.compile(r"(?:[\w.-]+/)+[\w.-]+")
TABLE_RE = re.compile(r"^\|.*\|$")

VAGUE_PATTERNS_RE = re.compile(
    r"\b(need to (?:investigate|look into|review|check|explore)"
    r"|something (?:interesting|important|useful|to consider)"
    r"|more (?:work|testing|investigation) (?:is )?needed"
    r"|should (?:probably|maybe|likely)"
    r"|(?:seems|appears|might|maybe|perhaps)"
    r"|work in progress|wip|todo|tbd"
    r"|keep in mind|known degradation pattern)\b",
    re.IGNORECASE,
)

GENERIC_META_HINTS_RE = re.compile(
    r"\b(candidate|candidates|candidat|candidats|generic|générique|génériques|"
    r"meta|m[ée]ta|taxonomy|taxonomie|abstract|abstrait|abstraits)\b",
    re.IGNORECASE,
)

# ── term sets ────────────────────────────────────────────────────────────
ASSERTION_HINTS = frozenset({
    "is", "are", "was", "were", "becomes", "become", "capture", "captures",
    "reveals", "reveal", "means", "avoid", "prefer", "always", "never",
    "must", "should", "need", "needs", "keep", "verify", "detect",
    "requires", "require", "suffit", "revele", "révèle", "devient",
    "toujours", "jamais", "faut", "garder", "verifier", "vérifier",
})

HEADING_HINTS = frozenset({
    "learning", "learnings", "learn", "lesson", "lessons", "finding", "findings",
    "discovery", "discoveries", "decouverte", "découverte", "decision", "decisions",
    "décision", "décisions", "pattern", "patterns", "anti-pattern", "anti-patterns",
    "pitfall", "pitfalls", "guard", "guardrail", "verdict", "summary", "synthese",
    "synthèse", "observation", "observations", "risque", "risques", "key", "durable",
})

SKIP_HEADINGS = frozenset({
    "next steps", "prochaine etape", "prochaine étape", "nouvelles idees",
    "nouvelles idées", "backlog", "files created / changed", "what was implemented",
    "validation réelle", "real validation", "promote gate", "tools added to tools.md",
})

DURABLE_TERMS = frozenset({
    "always", "never", "must", "should", "avoid", "prefer", "pattern", "anti-pattern",
    "pitfall", "guard", "guardrail", "lesson", "learning", "decision", "discover",
    "drift", "reliable", "reliability", "durable", "reusable", "critical", "important",
    "truth", "verify", "fallback", "healthcheck", "observability", "consolidation",
    "toujours", "jamais", "eviter", "éviter", "prefere", "préfère", "leçon", "dérive",
    "derive", "fiable", "garde-fou", "garde", "vérifier", "verifier", "anti",
})

REVISION_TERMS = frozenset({
    "replace", "replaced", "instead", "pivot", "deprecated", "obsolete",
    "supersede", "superseded", "switched", "switch", "moved", "now",
    "désormais", "remplace", "remplacé", "pivoté", "fallback",
})

EPHEMERAL_TERMS = frozenset({
    "created", "copied", "moved", "renamed", "executed", "ran", "launch", "launched",
    "minutes", "file", "files", "command", "output", "stdout",
    "json", "yaml", "docker compose up", "curl", "python3", "tools/", "experiments/",
    "memory/", "result.md", "plan.md", "test suite", "passed", "failed", "usage:",
    "créé", "créée", "commande", "sortie", "fichier", "fichiers",
})

BUSINESS_TERMS = frozenset({
    "business", "commercial", "pricing", "price", "revenue", "sales", "marketing",
    "customer", "gumroad", "products", "bundle", "lead magnet", "store",
    "market", "mrr", "profit", "vente", "ventes", "commerciales", "prix", "revenu",
})

TECHNICAL_PRIORITY_TERMS = frozenset({
    "artifact", "drift", "runtime", "memory", "verify", "truth", "healthcheck",
    "observability", "guard", "guardrail", "contract", "stdio", "loopback",
    "reconcile", "consolidation", "context", "router", "planner", "dedup",
    "anti-pattern", "pattern", "fallback",
})

STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "into", "then", "than", "are",
    "was", "were", "have", "has", "had", "but", "not", "you", "your", "our", "their",
    "its", "sur", "dans", "avec", "pour", "plus", "moins", "une", "des", "les", "ces",
    "est", "sont", "pas", "par", "via", "que", "qui", "aux", "ses", "leur", "leurs",
    "comme", "tout", "tous", "toutes", "sans", "mais", "car", "donc", "ainsi", "when",
    "where", "will", "can", "could", "should", "must", "être", "avoir", "fait", "faire",
    "ce", "cet", "cette", "cela", "leurs", "nous", "vous", "ils", "elles", "dans",
    "de", "du", "la", "le", "un", "une", "et", "or", "to", "on", "in", "of", "a",
})

# ── data classes ─────────────────────────────────────────────────────────

@dataclass
class SourceFile:
    path: str
    kind: str
    source_date: str


@dataclass
class Candidate:
    text: str
    normalized: str
    tokens: list[str]
    source_path: str
    source_kind: str
    source_date: str
    line: int
    heading: str
    learning_type: str
    heading_signal: bool
    durable_hits: int
    ephemeral_hits: int
    base_score: float


@dataclass
class Group:
    representative: str
    normalized: str
    tokens: list[str]
    learning_type: str
    members: list[Candidate] = field(default_factory=list)
    score: float = 0.0
    theme: str = ""
    accepted: bool = False
    rejection_reason: str | None = None


@dataclass
class MemoryEntry:
    section: str
    text: str
    normalized: str
    tokens: list[str]
    line: int


# ── text helpers ─────────────────────────────────────────────────────────

def clean_inline(text: str) -> str:
    """Strip markdown formatting from inline text."""
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    text = re.sub(r"\[(.*?)\]\([^)]*\)", r"\1", text)
    text = text.replace("→", " ").replace("=>", " ")
    text = text.replace("✅", " ").replace("❌", " ").replace("⚠️", " ")
    text = re.sub(r"^>+\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_text(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace."""
    text = clean_inline(text).lower()
    text = re.sub(r"[^\w\s-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def stem_token(token: str) -> str:
    """Light English/French suffix stemmer."""
    if len(token) < 5:
        return token
    if token.endswith("ies") and len(token) > 5:
        return token[:-3] + "y"
    for suffix in (
        "ations", "ments", "ences", "ances", "izers", "isers", "izing", "ising",
        "ation", "ement", "ment", "ence", "ance", "izer", "iser", "able", "ible",
        "ally", "ical", "ized", "ised", "less", "ness", "tion", "sion", "ship",
        "ings", "ingly", "edly", "ing", "ers", "ied", "ful", "ous", "ive", "ity",
        "ism", "ist", "ant", "ent", "est", "ed", "es", "s",
    ):
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def content_tokens(text: str) -> list[str]:
    """Tokenize, stop-filter, and stem."""
    tokens: list[str] = []
    for token in normalize_text(text).split():
        if len(token) < 3 or token in STOPWORDS or token.isdigit():
            continue
        tokens.append(stem_token(token))
    return tokens


# ── term hit counters ───────────────────────────────────────────────────

def _count_terms(text: str, terms: frozenset[str]) -> int:
    lowered = normalize_text(text)
    return sum(1 for t in terms if re.search(rf"\b{re.escape(t)}\b", lowered))


def durable_hits(text: str) -> int:
    return _count_terms(text, DURABLE_TERMS)


def ephemeral_hits(text: str) -> int:
    hits = _count_terms(text, EPHEMERAL_TERMS)
    hits += len(PATHLIKE_RE.findall(text))
    return hits


def business_hits(text: str) -> int:
    return _count_terms(text, BUSINESS_TERMS)


def technical_hits(text: str) -> int:
    return _count_terms(text, TECHNICAL_PRIORITY_TERMS)


def assertion_hits(text: str) -> int:
    return _count_terms(text, ASSERTION_HINTS)


# ── classification helpers ───────────────────────────────────────────────

def heading_is_relevant(heading: str) -> bool:
    normalized = normalize_text(heading)
    if not normalized:
        return False
    if any(skip in normalized for skip in SKIP_HEADINGS):
        return False
    return any(hint in normalized for hint in HEADING_HINTS)


def classify_learning(text: str, heading: str, source_kind: str) -> str:
    lowered = normalize_text(f"{heading} {text}")
    if any(t in lowered for t in ("anti-pattern", "pitfall", "avoid", "jamais", "never", "drift", "dérive", "derive")):
        return "pitfall"
    if any(t in lowered for t in ("decision", "décision", "rule", "règle", "guard", "guardrail", "always", "toujours")):
        return "rule"
    if "pattern" in lowered:
        return "pattern"
    if any(t in lowered for t in ("discovery", "decouverte", "découverte", "finding", "learn")):
        return "finding"
    return "finding" if source_kind == "result" else "learning"


def has_concrete_signal(text: str) -> bool:
    return bool(
        PATHLIKE_RE.search(text)
        or re.search(r"\d+[a-z%]*\b", text)
        or re.search(r"\b[A-Z]{2,}[A-Z0-9-]*\b", text)
        or any(marker in text for marker in ("`", ":", "=", "->", "/"))
    )


def has_revision_signal(text: str) -> bool:
    normalized = normalize_text(text)
    return any(t in normalized for t in REVISION_TERMS) or "no longer" in normalized


# ── noise / penalty checks ──────────────────────────────────────────────

def looks_like_noise(text: str, heading: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("Command:") or stripped.startswith("Output:"):
        return True
    if TABLE_RE.match(stripped):
        return True
    if stripped.startswith("{") or stripped.startswith("["):
        return True
    if len(stripped.split()) < 5:
        return True
    if business_hits(f"{heading} {stripped}") > 0:
        return True
    if any(skip in normalize_text(heading) for skip in SKIP_HEADINGS):
        return True
    if stripped.count("`") >= 2 and PATHLIKE_RE.search(stripped):
        return True
    if ephemeral_hits(stripped) >= 3 and durable_hits(stripped) == 0:
        return True
    return False


def vagueness_penalty(text: str) -> float:
    normalized = normalize_text(text)
    words = normalized.split()
    penalty = 0.0
    if VAGUE_PATTERNS_RE.search(text):
        penalty += 0.10
    if not has_concrete_signal(text) and len(words) <= 12:
        penalty += 0.05
    return min(penalty, 0.15)


def generic_meta_penalty(text: str, heading: str) -> float:
    normalized = normalize_text(f"{heading} {text}")
    bucket_hits = sum(
        1 for t in (
            "decision", "decisions", "pattern", "patterns", "anti-pattern", "anti-patterns",
            "observation", "observations", "theme", "themes", "term", "terms",
        )
        if t in normalized
    )
    penalty = 0.0
    if GENERIC_META_HINTS_RE.search(text):
        penalty += 0.12
    if " / " in text and bucket_hits >= 2:
        penalty += 0.18
    if re.search(r"\betc\b", normalized) and ("(" in text or "/" in text):
        penalty += 0.08
    words = normalized.split()
    if len(words) <= 10 and ("(" in text or "/" in text) and bucket_hits >= 1 and not has_concrete_signal(text):
        penalty += 0.10
    return min(penalty, 0.28)


# ── similarity ──────────────────────────────────────────────────────────

def jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    left_set = set(left)
    right_set = set(right)
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def contains_overlap(normalized_a: str, normalized_b: str) -> float:
    left = {stem_token(t) for t in normalized_a.split() if len(t) >= 4 and t not in STOPWORDS}
    right = {stem_token(t) for t in normalized_b.split() if len(t) >= 4 and t not in STOPWORDS}
    if not left or not right:
        return 0.0
    smaller, larger = (left, right) if len(left) <= len(right) else (right, left)
    return len(smaller & larger) / len(smaller)


def similar(candidate: Candidate, group: Group) -> bool:
    sim = jaccard(candidate.tokens, group.tokens)
    if sim >= 0.62:
        return True
    if candidate.normalized in group.normalized or group.normalized in candidate.normalized:
        return True
    if contains_overlap(candidate.normalized, group.normalized) >= 0.66:
        return True
    return False


# ── scoring ─────────────────────────────────────────────────────────────

def score_candidate(text: str, heading: str, source_kind: str, heading_signal: bool) -> float:
    words = len(text.split())
    score = 0.08 if source_kind == "memory" else 0.14
    if heading_signal:
        score += 0.10
    score += min(durable_hits(text), 3) * 0.07
    score += min(technical_hits(f"{heading} {text}"), 2) * 0.08
    if any(t in normalize_text(f"{heading} {text}") for t in (
        "pattern", "anti-pattern", "decision", "guard", "pitfall",
        "rule", "always", "never", "toujours", "jamais",
    )):
        score += 0.10
    if 7 <= words <= 28:
        score += 0.08
    elif 5 <= words <= 40:
        score += 0.04
    score -= min(ephemeral_hits(text), 3) * 0.08
    score -= min(business_hits(f"{heading} {text}"), 2) * 0.20
    score -= vagueness_penalty(text)
    score -= generic_meta_penalty(text, heading)
    return max(0.0, min(score, 1.0))


# ── source collection ───────────────────────────────────────────────────

def parse_date_from_path(path: Path) -> date | None:
    match = DATE_RE.search(str(path))
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y-%m-%d").date()


def within_lookback(path_date: date | None, today: date, days: int) -> bool:
    if path_date is None:
        return False
    return 0 <= (today - path_date).days <= days


def collect_sources(
    workspace: Path,
    today: date,
    memory_days: int,
    result_days: int,
    max_memory_files: int,
    max_result_files: int,
) -> list[SourceFile]:
    """Scan workspace for memory logs and experiment results within lookback."""
    memory_sources: list[SourceFile] = []
    result_sources: list[SourceFile] = []

    memory_dir = workspace / "memory"
    if memory_dir.is_dir():
        for path in sorted(memory_dir.glob("*.md")):
            if path.name == "MEMORY.md":
                continue
            path_date = parse_date_from_path(path)
            if within_lookback(path_date, today, memory_days):
                memory_sources.append(SourceFile(str(path.relative_to(workspace)), "memory", path_date.isoformat()))

    experiments_dir = workspace / "experiments"
    if experiments_dir.is_dir():
        for path in sorted(experiments_dir.glob("*/RESULT.md")):
            if "archive" in path.parts:
                continue
            path_date = parse_date_from_path(path)
            if within_lookback(path_date, today, result_days):
                result_sources.append(SourceFile(str(path.relative_to(workspace)), "result", path_date.isoformat()))

    memory_sources = sorted(memory_sources, key=lambda s: (s.source_date, s.path), reverse=True)[:max_memory_files]
    result_sources = sorted(result_sources, key=lambda s: (s.source_date, s.path), reverse=True)[:max_result_files]
    return sorted(memory_sources + result_sources, key=lambda s: (s.source_date, s.path), reverse=True)


# ── candidate extraction ────────────────────────────────────────────────

def _safe_read_text(path: Path) -> str:
    """Read file with size check and encoding fallback."""
    if not path.exists():
        raise FileReadError(f"File not found: {path}")
    size = path.stat().st_size
    if size > MAX_FILE_SIZE_BYTES:
        raise FileReadError(f"File too large ({size} bytes): {path}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        logger.warning("UTF-8 decode failed for %s, trying latin-1", path)
        return path.read_text(encoding="latin-1")


def extract_candidates(workspace: Path, source: SourceFile) -> list[Candidate]:
    """Extract durable learning candidates from a single source file."""
    path = workspace / source.path
    try:
        lines = _safe_read_text(path).splitlines()
    except (OSError, FileReadError) as exc:
        logger.warning("Skipping source %s: %s", source.path, exc)
        return []
    current_heading = ""
    heading_signal = False
    in_code = False
    candidates: list[Candidate] = []

    for index, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not stripped:
            continue

        heading_match = HEADING_RE.match(stripped)
        if heading_match:
            current_heading = clean_inline(heading_match.group(1))
            heading_signal = heading_is_relevant(current_heading)
            continue

        if TABLE_RE.match(stripped):
            continue

        line_text = BULLET_RE.sub("", stripped)
        line_text = clean_inline(line_text)
        if looks_like_noise(line_text, current_heading):
            continue
        if not heading_signal and durable_hits(line_text) == 0:
            continue

        candidate = Candidate(
            text=line_text,
            normalized=normalize_text(line_text),
            tokens=content_tokens(line_text),
            source_path=source.path,
            source_kind=source.kind,
            source_date=source.source_date,
            line=index,
            heading=current_heading,
            learning_type=classify_learning(line_text, current_heading, source.kind),
            heading_signal=heading_signal,
            durable_hits=durable_hits(line_text),
            ephemeral_hits=ephemeral_hits(line_text),
            base_score=score_candidate(line_text, current_heading, source.kind, heading_signal),
        )
        if len(candidate.tokens) < 3:
            continue
        candidates.append(candidate)

    return candidates


# ── grouping ────────────────────────────────────────────────────────────

def theme_from_group(group: Group) -> str:
    counts = Counter()
    for member in group.members:
        counts.update(member.tokens)
    top = [token for token, _ in counts.most_common(3)]
    return "-".join(top) if top else group.learning_type


def heading_restatement(group: Group) -> bool:
    if not group.members:
        return False
    heading = normalize_text(group.members[0].heading)
    if not heading:
        return False
    text = group.normalized
    if text == heading:
        return True
    shorter, longer = (text, heading) if len(text) <= len(heading) else (heading, text)
    return len(shorter) >= 16 and shorter in longer


def finalise_group(group: Group) -> Group:
    unique_days = len({m.source_date for m in group.members})
    source_kinds = {m.source_kind for m in group.members}
    base = max(m.base_score for m in group.members)
    score = base
    score += min(len(group.members) - 1, 3) * 0.12
    score += min(unique_days - 1, 2) * 0.08
    if len(source_kinds) > 1:
        score += 0.10
    if group.learning_type in {"rule", "pattern", "pitfall"}:
        score += 0.06
    group.score = round(min(score, 1.0), 2)
    group.theme = theme_from_group(group)
    meta_penalty = generic_meta_penalty(group.representative, "")
    if meta_penalty >= 0.18 and not has_concrete_signal(group.representative) and group.score < 0.90:
        group.accepted = False
        group.rejection_reason = "generic_meta"
    elif group.score >= 0.50:
        group.accepted = True
    else:
        group.accepted = False
        if len(group.members) == 1 and group.members[0].ephemeral_hits >= 2:
            group.rejection_reason = "weak_operational_signal"
        else:
            group.rejection_reason = "low_confidence"
    return group


def group_candidates(candidates: list[Candidate]) -> list[Group]:
    """Group similar candidates into deduplicated clusters."""
    groups: list[Group] = []
    for candidate in sorted(candidates, key=lambda c: c.base_score, reverse=True):
        matched: Group | None = None
        best_similarity = 0.0
        for group in groups:
            sim = jaccard(candidate.tokens, group.tokens)
            if similar(candidate, group) and sim >= best_similarity:
                matched = group
                best_similarity = sim
        if matched is None:
            groups.append(Group(
                representative=candidate.text,
                normalized=candidate.normalized,
                tokens=list(candidate.tokens),
                learning_type=candidate.learning_type,
                members=[candidate],
            ))
            continue

        matched.members.append(candidate)
        token_counts = Counter()
        for member in matched.members:
            token_counts.update(set(member.tokens))
        if len(matched.members) >= 3:
            consensus_tokens = {t for t, c in token_counts.items() if c >= 2}
            matched.tokens = sorted(consensus_tokens or token_counts)
        else:
            matched.tokens = sorted(token_counts)
        if candidate.base_score > max(m.base_score for m in matched.members[:-1]) or len(candidate.text) > len(matched.representative):
            matched.representative = candidate.text
            matched.normalized = candidate.normalized
            matched.learning_type = candidate.learning_type

    return [finalise_group(g) for g in groups]


# ── acceptance linter ───────────────────────────────────────────────────

def acceptance_lint_reason(group: Group, kept_groups: list[Group]) -> str | None:
    text = group.representative
    normalized = group.normalized
    bucket_hits = sum(
        1 for t in (
            "decision", "decisions", "pattern", "patterns", "anti-pattern", "anti-patterns",
            "observation", "observations", "theme", "themes", "term", "terms",
        )
        if t in normalized
    )
    comma_segments = [s.strip() for s in text.split(",") if s.strip()]
    slash_inventory = text.count(" / ") >= 2
    paren_inventory = False
    if "(" in text and ")" in text:
        inner = text[text.find("(") + 1 : text.rfind(")")]
        inner_segments = [s.strip() for s in re.split(r"[,/]", inner) if s.strip()]
        paren_inventory = len(inner_segments) >= 3

    if (
        (len(comma_segments) >= 3 or slash_inventory or paren_inventory)
        and assertion_hits(text) == 0
        and not any(marker in text for marker in ("=", "->"))
    ):
        return "generic_enumeration"

    if (
        any(t in normalized for t in ("candidate", "candidates", "candidat", "candidats", "accepted", "deferred"))
        and (GENERIC_META_HINTS_RE.search(text) or bucket_hits >= 2)
    ):
        return "self_referential_meta"

    if "memory log" in normalized or "memory logs" in normalized:
        return "self_referential_meta"

    if heading_restatement(group):
        return "heading_restatement"

    if (
        not has_concrete_signal(text)
        and technical_hits(text) == 0
        and durable_hits(text) == 0
        and assertion_hits(text) == 0
        and len(normalized.split()) <= 8
    ):
        return "weak_abstraction"

    for kept in kept_groups:
        sim = jaccard(group.tokens, kept.tokens)
        overlap = contains_overlap(group.normalized, kept.normalized)
        if sim >= 0.85 or overlap >= 0.90:
            return "duplicate_accepted"

    return None


def lint_accepted_groups(groups: list[Group]) -> list[Group]:
    kept_groups: list[Group] = []
    for group in groups:
        if not group.accepted:
            continue
        reason = acceptance_lint_reason(group, kept_groups)
        if reason:
            group.accepted = False
            group.rejection_reason = reason
            continue
        kept_groups.append(group)
    return groups


# ── MEMORY.md parsing ───────────────────────────────────────────────────

def parse_memory_entries(workspace: Path) -> list[MemoryEntry]:
    """Parse existing MEMORY.md into structured entries."""
    memory_path = workspace / "MEMORY.md"
    if not memory_path.exists():
        return []

    try:
        raw_text = _safe_read_text(memory_path)
    except (OSError, FileReadError) as exc:
        raise CorruptedMemoryError(f"Cannot read MEMORY.md: {exc}") from exc

    if not raw_text.strip():
        return []

    entries: list[MemoryEntry] = []
    current_heading = ""
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        heading_match = HEADING_RE.match(line)
        if heading_match:
            current_heading = clean_inline(heading_match.group(1))
            continue
        if line.startswith("```"):
            continue
        if not BULLET_RE.match(line):
            continue
        text = clean_inline(BULLET_RE.sub("", line, count=1))
        if not text:
            continue
        entries.append(MemoryEntry(
            section=current_heading,
            text=text,
            normalized=normalize_text(text),
            tokens=content_tokens(text),
            line=line_no,
        ))
    return entries


# ── diff against MEMORY.md ──────────────────────────────────────────────

def diff_against_memory(groups: list[Group], memory_entries: list[MemoryEntry], max_items: int) -> dict:
    """Compare accepted groups against existing MEMORY.md entries."""
    diff: dict = {
        "enabled": True,
        "memory_entries": len(memory_entries),
        "add": [],
        "modify": [],
        "stale": [],
        "defer": [],
    }
    stale_keys: set[tuple[int, str]] = set()

    accepted = [g for g in groups if g.accepted][:max_items]
    deferred = [g for g in groups if not g.accepted][:max_items]

    for group in accepted:
        payload = serialise_group(group)
        best_index = -1
        best_entry: MemoryEntry | None = None
        best_similarity = 0.0
        for idx, entry in enumerate(memory_entries):
            similarity = jaccard(group.tokens, entry.tokens)
            if group.normalized in entry.normalized or entry.normalized in group.normalized:
                similarity = max(similarity, 0.95)
            if similarity > best_similarity:
                best_similarity = similarity
                best_entry = entry
                best_index = idx

        if best_entry is not None and best_similarity >= 0.82:
            continue

        if best_entry is not None and best_similarity >= 0.38:
            reason = "partial_overlap"
            shared_tokens = sorted(set(group.tokens) & set(best_entry.tokens))
            is_stale_candidate = (
                has_revision_signal(group.representative)
                and best_similarity >= 0.45
                and len(shared_tokens) >= 3
            )
            if is_stale_candidate:
                reason = "supersedes_or_refines"
                stale_key = (best_index, group.representative)
                if stale_key not in stale_keys:
                    diff["stale"].append({
                        "existing_text": best_entry.text,
                        "existing_section": best_entry.section,
                        "existing_line": best_entry.line,
                        "matched_by": group.representative,
                        "confidence": round(best_similarity, 2),
                        "shared_tokens": shared_tokens,
                    })
                    stale_keys.add(stale_key)
            diff["modify"].append({
                "existing": best_entry.text,
                "existing_section": best_entry.section,
                "existing_line": best_entry.line,
                "proposed": group.representative,
                "learning_type": group.learning_type,
                "confidence": round(max(group.score, best_similarity), 2),
                "reason": reason,
                "sources": payload["sources"],
            })
            continue

        diff["add"].append(payload)

    for group in deferred:
        payload = serialise_group(group)
        diff["defer"].append({
            "text": payload["text"],
            "confidence": payload["confidence"],
            "learning_type": payload["learning_type"],
            "reason": group.rejection_reason,
            "sources": payload["sources"],
        })

    return diff


# ── serialisation ───────────────────────────────────────────────────────

def serialise_group(group: Group) -> dict:
    members = sorted(group.members, key=lambda m: (m.source_date, m.source_path, m.line), reverse=True)
    unique_days = sorted({m.source_date for m in members}, reverse=True)
    source_kinds = sorted({m.source_kind for m in members})
    return {
        "text": group.representative,
        "confidence": group.score,
        "learning_type": group.learning_type,
        "theme": group.theme,
        "source_count": len(members),
        "unique_days": unique_days,
        "source_kinds": source_kinds,
        "sources": [
            {
                "path": m.source_path,
                "line": m.line,
                "date": m.source_date,
                "heading": m.heading,
                "text": m.text,
            }
            for m in members
        ],
    }
