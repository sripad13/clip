"""Grounded clip-candidate discovery from a transcript.

Deterministic and local: no model calls. A candidate is a run of whole
sentences between ``min_seconds`` and ``max_seconds``. Six factors are
scored from the words themselves:

- hook strength       how the first sentence opens (question, "you", number, short, strong phrase)
- standalone value    content words vs filler, complete sentences
- interestingness     vocabulary variety, numbers, names, mode/brief terms
- emotional intensity emotion words and exclamations
- context completeness no dangling opener ("But", "That's why", "He") and a finished last sentence
- clip potential      length near the preferred length, speaking pace, few long pauses

Every reason shown to the user quotes words that are in the transcript, and
the hook is the clip's own first sentence: nothing is invented. Scores rank
candidates; they do not predict views.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .transcript import Transcript, Word

Mode = Literal["best", "opinions", "funny", "controversial", "informative", "emotional", "custom"]
FACTORS = ("hook", "standalone", "interesting", "emotion", "context", "potential")


class DiscoveryOptions(BaseModel):
    count: int = Field(default=6, ge=1, le=10)
    min_seconds: float = Field(default=15, ge=5, le=180)
    max_seconds: float = Field(default=60, ge=10, le=300)
    mode: Mode = "best"
    brief: str = Field(default="", max_length=300)


class Candidate(BaseModel):
    id: str
    start: float
    end: float
    duration: float
    hook: str
    text: str
    score: int
    breakdown: dict[str, int]
    reasons: list[str]
    warnings: list[str]


# --------------------------------------------------------------------------- lexicons

def _ws(s: str) -> set[str]:
    return set(s.split())


STOP = _ws("""a an the and or but so of to in on at for with from by as is are was were be been being it its
this that these those i me my we our you your he she him her they them their his hers there here what which who
whom do does did have has had not no yes just very really then than too also can could would should will
shall may might must if when while because about into over under again more most some any all each other such
only own same up down out off am im i'm it's that's don't doesn't didn't isn't wasn't aren't weren't i've i'll
you're we're they're there's let's""")
FILLERS = _ws("um uh erm er ah hmm uhm mm like basically literally actually kinda sorta")
CONNECT_OPENERS = _ws("and but so because which or also then plus anyway although though")
REFERENCE_OPENERS = _ws("this that these those it he she they him her them his their there")
HOOK_WORDS = _ws("""why how what secret truth mistake mistakes never nobody everyone stop wrong biggest best worst
nothing everything imagine listen problem reason reasons lesson lessons""")
EMOTION = _ws("""love hate afraid scared terrified angry furious sad cried crying happy amazing incredible insane
crazy shocked shocking heartbroken proud ashamed hurt pain beautiful awful terrible horrible fear excited
excitement grateful lonely devastated thrilled worried anxious unbelievable wow""")
MODE_TERMS: dict[str, set[str]] = {
    "opinions": _ws("""think believe opinion should shouldn't must never always wrong right honestly frankly
truth overrated underrated disagree agree convinced"""),
    "funny": _ws("""funny laugh laughing laughed joke joking hilarious ridiculous haha lol weird awkward
embarrassing silly stupid laughter"""),
    "controversial": _ws("""controversial unpopular disagree wrong lie lies myth scam banned debate offensive
problem fight against truth nobody admits"""),
    "informative": _ws("""how step steps because means reason reasons example first second third data study
research percent learn explain works method process tip tips"""),
    "emotional": EMOTION,
}
_TOKEN = re.compile(r"[a-z0-9']+")


def _norm(token: str) -> str:
    m = _TOKEN.findall(token.lower())
    return m[0] if m else ""


# --------------------------------------------------------------------------- sentences

@dataclass
class Sentence:
    words: list[Word]
    start: float = 0
    end: float = 0
    text: str = ""
    tokens: list[str] = field(default_factory=list)
    terminal: bool = False


def sentences(words: list[Word], pause: float = 0.8, max_words: int = 40) -> list[Sentence]:
    out: list[Sentence] = []
    cur: list[Word] = []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        ends = w.t.rstrip("\"')]").endswith((".", "?", "!"))
        gap = (nxt.s - w.e) if nxt else 99
        if ends or gap > pause or len(cur) >= max_words or nxt is None:
            s = Sentence(words=cur)
            s.start, s.end = cur[0].s, cur[-1].e
            s.text = " ".join(x.t for x in cur)
            s.tokens = [t for t in (_norm(x.t) for x in cur) if t]
            s.terminal = ends
            out.append(s)
            cur = []
    return out


# --------------------------------------------------------------------------- scoring

_WEIGHTS: dict[str, dict[str, float]] = {
    "best":          {"hook": .22, "standalone": .18, "interesting": .18, "emotion": .12, "context": .15, "potential": .15},
    "opinions":      {"hook": .20, "standalone": .15, "interesting": .25, "emotion": .10, "context": .15, "potential": .15},
    "funny":         {"hook": .15, "standalone": .10, "interesting": .25, "emotion": .20, "context": .15, "potential": .15},
    "controversial": {"hook": .22, "standalone": .13, "interesting": .25, "emotion": .10, "context": .15, "potential": .15},
    "informative":   {"hook": .15, "standalone": .25, "interesting": .25, "emotion": .05, "context": .15, "potential": .15},
    "emotional":     {"hook": .15, "standalone": .10, "interesting": .15, "emotion": .30, "context": .15, "potential": .15},
    "custom":        {"hook": .15, "standalone": .15, "interesting": .30, "emotion": .10, "context": .15, "potential": .15},
}


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _quote(text: str, n: int = 12) -> str:
    words = text.split()
    return " ".join(words[:n]) + ("…" if len(words) > n else "")


def brief_terms(brief: str) -> set[str]:
    return {t for t in _TOKEN.findall(brief.lower()) if t not in STOP and len(t) > 2}


def score_window(sents: list[Sentence], opts: DiscoveryOptions, terms: set[str]) -> tuple[dict[str, float], list[str], list[str]]:
    reasons: list[str] = []
    warnings: list[str] = []
    first = sents[0]
    tokens = [t for s in sents for t in s.tokens]
    n = max(1, len(tokens))
    content = [t for t in tokens if t not in STOP and t not in FILLERS]
    duration = sents[-1].end - first.start

    # hook
    hook = 0.25
    ftok = first.tokens
    if first.text.rstrip().endswith("?"):
        hook += .3
        reasons.append(f"Opens with a question: “{_quote(first.text)}”")
    if ftok and ftok[0] in ("you", "your", "imagine", "listen", "here's", "stop"):
        hook += .15
    hook_hits = [t for t in ftok if t in HOOK_WORDS]
    if hook_hits:
        hook += .2
        if not first.text.rstrip().endswith("?"):
            reasons.append(f"Strong opening words: “{_quote(first.text)}”")
    if any(ch.isdigit() for ch in first.text):
        hook += .1
    if 3 <= len(ftok) <= 12:
        hook += .1
    if ftok and (ftok[0] in FILLERS or ftok[0] in CONNECT_OPENERS):
        hook -= .3

    # standalone value
    filler_ratio = sum(1 for t in tokens if t in FILLERS) / n
    standalone = _clip01(len(content) / n * 1.6 - filler_ratio * 2 + (0.15 if sents[-1].terminal else 0))
    if filler_ratio > .06:
        warnings.append(f"Lots of filler words ({round(filler_ratio * 100)}% of words).")

    # interestingness
    uniq = len(set(content)) / max(1, len(content))
    numbers = sorted({w.t.strip(".,!?") for s in sents for w in s.words if any(c.isdigit() for c in w.t)})
    names = sorted({w.t.strip(".,!?\"'") for s in sents for w in s.words[1:]
                    if w.t[:1].isupper() and _norm(w.t) not in STOP and len(w.t) > 2})
    interesting = uniq * .55 + min(len(numbers), 3) * .08 + min(len(names), 3) * .05
    if numbers:
        reasons.append(f"Specific numbers: {', '.join(numbers[:4])}")
    mode_set = MODE_TERMS.get(opts.mode, set())
    mode_hits = [t for t in tokens if t in mode_set]
    if mode_hits:
        interesting += min(len(mode_hits), 5) * .07
        label = {"opinions": "Opinion words", "funny": "Humour cues", "controversial": "Contested-claim words",
                 "informative": "Explanatory words", "emotional": "Emotion words"}.get(opts.mode, "Mode words")
        reasons.append(f"{label}: {', '.join(sorted(set(mode_hits))[:5])}")
    if terms:
        brief_hits = [t for t in tokens if t in terms]
        if brief_hits:
            interesting += min(len(brief_hits), 5) * .1
            reasons.append(f"Matches your brief: {', '.join(sorted(set(brief_hits))[:5])}")
        else:
            interesting -= .2
    interesting = _clip01(interesting)

    # emotion
    emo_hits = [t for t in tokens if t in EMOTION]
    bangs = sum(s.text.count("!") for s in sents)
    emotion = _clip01(len(emo_hits) / n * 12 + bangs * .08)
    if emo_hits and opts.mode != "emotional":
        reasons.append(f"Emotion words: {', '.join(sorted(set(emo_hits))[:5])}")

    # context completeness
    context = 1.0
    if ftok and ftok[0] in CONNECT_OPENERS:
        context -= .4
        warnings.append(f"Starts with “{first.words[0].t}”: may depend on what came before.")
    elif ftok and ftok[0] in REFERENCE_OPENERS:
        context -= .3
        warnings.append(f"Starts with “{first.words[0].t}”: check it is clear without the earlier context.")
    if not sents[-1].terminal:
        context -= .25
        warnings.append("Ends mid-sentence.")
    context = _clip01(context)

    # clip potential
    target = (opts.min_seconds + opts.max_seconds) / 2
    closeness = 1 - min(1.0, abs(duration - target) / max(1.0, target))
    pace = len(tokens) / max(1.0, duration)
    pace_ok = 1.0 if 1.8 <= pace <= 3.6 else .5
    gaps = [b.start - a.end for a, b in zip(sents, sents[1:])]
    long_gaps = sum(1 for g in gaps if g > 1.5)
    potential = _clip01(closeness * .6 + pace_ok * .4 - long_gaps * .1)
    if long_gaps:
        warnings.append(f"{long_gaps} long pause{'s' if long_gaps > 1 else ''} inside the clip.")

    factors = {"hook": _clip01(hook), "standalone": standalone, "interesting": interesting,
               "emotion": emotion, "context": context, "potential": potential}
    return factors, reasons, warnings


def _plain_reason(sents: list[Sentence]) -> str:
    words = sum(len(s.tokens) for s in sents)
    dur = max(0.1, sents[-1].end - sents[0].start)
    return f"{len(sents)} sentence{'s' if len(sents) != 1 else ''}, {words} words at {words / dur:.1f} words per second."


def discover(transcript: Transcript, opts: DiscoveryOptions, source_duration: Optional[float] = None) -> list[Candidate]:
    if opts.max_seconds < opts.min_seconds:
        raise ValueError("max_seconds must be at least min_seconds")
    sents = sentences(transcript.words)
    if not sents:
        return []
    weights = _WEIGHTS[opts.mode]
    terms = brief_terms(opts.brief) if opts.mode == "custom" or opts.brief else set()

    windows: list[tuple[float, int, int, dict, list, list]] = []
    for i in range(len(sents)):
        for j in range(i, len(sents)):
            dur = sents[j].end - sents[i].start
            if dur > opts.max_seconds:
                break
            if dur < opts.min_seconds:
                continue
            factors, reasons, warnings = score_window(sents[i:j + 1], opts, terms)
            total = sum(factors[k] * weights[k] for k in weights)
            windows.append((total, i, j, factors, reasons, warnings))

    # Short sources: offer the whole thing once rather than nothing.
    if not windows:
        factors, reasons, warnings = score_window(sents, opts, terms)
        windows.append((sum(factors[k] * weights[k] for k in weights), 0, len(sents) - 1, factors, reasons, warnings))

    windows.sort(key=lambda w: (-w[0], sents[w[1]].start))
    chosen: list[tuple] = []
    for w in windows:
        s, e = sents[w[1]].start, sents[w[2]].end
        if all(e <= sents[c[1]].start or s >= sents[c[2]].end for c in chosen):
            chosen.append(w)
        if len(chosen) >= opts.count:
            break

    out: list[Candidate] = []
    for rank, (total, i, j, factors, reasons, warnings) in enumerate(chosen, 1):
        start = max(0.0, sents[i].start - 0.15)
        end = sents[j].end + 0.25
        if source_duration:
            end = min(end, source_duration)
        hook = sents[i].text if len(sents[i].text) <= 120 else sents[i].text[:117].rsplit(" ", 1)[0] + "…"
        out.append(Candidate(
            id=f"cand_{rank}", start=round(start, 3), end=round(end, 3), duration=round(end - start, 2),
            hook=hook, text=" ".join(s.text for s in sents[i:j + 1]),
            score=round(total * 100), breakdown={k: round(v * 100) for k, v in factors.items()},
            reasons=reasons[:5] or [_plain_reason(sents[i:j + 1])], warnings=warnings[:4],
        ))
    return out
