"""2. ANALYSIS - deterministic scorecard + sliced visibility (v2). No LLM vibes."""
import pandas as pd
from collections import Counter

def scorecard(results: list[dict], target: str, competitors: list[str]) -> pd.DataFrame:
    names = [target] + competitors
    denom = len(results) or 1  # = queries x runs, so multi-run rates stay honest
    total_mentions = sum(len(r["ordered_mentions"]) for r in results) or 1
    rows = []
    for n in names:
        hits = [r for r in results if n in r["ordered_mentions"]]
        ranks = [r["ordered_mentions"].index(n) + 1 for r in hits]
        rows.append({"restaurant": n,
                     "mention_rate": round(len(hits) / denom, 2),
                     "mentions": len(hits),
                     "avg_rank": round(sum(ranks) / len(ranks), 1) if ranks else None,
                     "share_of_voice": round(len(hits) / total_mentions, 2)})
    return pd.DataFrame(rows).sort_values("mentions", ascending=False)

def by_category(results: list[dict], target: str) -> pd.DataFrame:
    cats = Counter(r["category"] for r in results)
    hits = Counter(r["category"] for r in results if r["mentioned"])
    return pd.DataFrame([{"category": c, "queries": n, "target_mentions": hits.get(c, 0),
                          "mention_rate": round(hits.get(c, 0) / n, 2)} for c, n in cats.items()])

def by_dimension(results: list[dict], target: str, dim: str = "price_tier") -> pd.DataFrame:
    """Slice target visibility by price_tier or occasion - e.g. cheap-tier
    mention rate is the restaurant's 'cheap eats eligibility' in AI answers."""
    groups = Counter(r.get(dim, "any") for r in results)
    hits = Counter(r.get(dim, "any") for r in results if r["mentioned"])
    return pd.DataFrame([{dim: g, "queries": n, "target_mentions": hits.get(g, 0),
                          "mention_rate": round(hits.get(g, 0) / n, 2)} for g, n in groups.items()])

def competitor_frequency(results: list[dict]) -> pd.DataFrame:
    c = Counter()
    for r in results:
        c.update(r["ordered_mentions"])
    total = sum(c.values()) or 1
    return pd.DataFrame([{"restaurant": n, "appearances": k, "share": round(k / total, 2)}
                         for n, k in c.most_common()])

# Labels AI answers put in bold that are not restaurant names.
_NOT_NAMES = {"why go", "the vibe", "the deal", "quick pick", "walk from penn station", "what to order", "best for",
              "price", "price range", "location", "address", "vibe", "must try", "must-try", "tip", "pro tip",
              "note", "why", "highlights", "the order", "what to get", "budget", "honorable mention",
              "local tip", "insider tip", "bonus", "good to know", "the catch", "bottom line", "summary",
              "my recommendation", "my pick", "my top pick", "top pick", "also worth a look", "worth a look",
              "best overall", "runner-up", "runner up", "quick answer", "short answer", "the short answer"}

def ai_recommended(results: list[dict], known: list[str], place_words: set[str] | None = None) -> list[dict]:
    """Restaurant names the AI answers actually recommend (bold or numbered list items),
    counted by how many answers name them, minus the target + competitors already known.
    Extracted from answer formatting - a list for the owner to check, not ground truth."""
    import re
    from collections import Counter
    from .discovery import name_variants
    from .discovery import _norm
    place_words = {w for p in place_words or set() for w in re.findall(r"[a-z0-9']+", _norm(p))}
    # accents and '&' normalised, so "Cafe Athena" is recognised as "Café Athena"
    known_low = {_norm(v) for n in known for v in name_variants(n)}
    known_keys = {merge_key(v, place_words) for n in known for v in name_variants(n)}

    def is_known(n: str) -> bool:
        low, key = _norm(n), merge_key(n, place_words)
        return (any(k == low or k in low or low in k for k in known_low) or key in known_keys
                or any(len(a.split()) >= 2 and b.startswith(a + " ") for kk in known_keys for a, b in ((key, kk), (kk, key))))

    seen, spellings = Counter(), {}
    for r in results:
        names = set()
        for m in re.finditer(r"\*\*\s*(?:\d+[.)]\s*)?([^*\n]{2,60}?)\s*\*\*|^\s*\d+[.)]\s+([A-Z][^\n:*]{1,50})", r["answer"], re.M):
            raw = (m.group(1) or m.group(2)).strip()
            if raw.endswith(":"):
                continue                         # a heading like "**Best for groups:**"
            n = re.sub(r"\s*\(.*?\)\s*$", "", raw.strip(" -–—.,")).strip(" :-–—.,")
            if (not n or ":" in n or n.lower() in _NOT_NAMES or len(n.split()) > 6
                    or not n[0].isupper()):
                continue
            names.add(n)
        names = {n for n in names if not is_known(n)}
        keys = {n: merge_key(n, place_words) for n in names}
        seen.update(set(keys.values()))           # one answer naming "Zuma" and "Zuma NYC" counts once
        for n, key in keys.items():
            spellings.setdefault(key, Counter())[n] += 1
    groups = _join_groups(list(seen), place_words)
    total, spell = Counter(), {}
    for key, k in seen.items():
        g = groups[key]
        total[g] += k
        spell.setdefault(g, Counter()).update(spellings[key])
    out = []
    for g, k in total.most_common():
        names = sorted(spell[g], key=lambda n: (-spell[g][n], len(n)))   # most used, then shortest spelling
        out.append({"restaurant": names[0], "answers_naming_it": k, "also_written_as": names[1:4]})
    return out


# Words that only say WHERE a restaurant is or WHAT it is ("Zuma New York", "Spitz - Pacific Beach",
# "The Joint Restaurant"), so they don't make it a different restaurant.
_FILLER = {"the", "restaurant", "restaurants", "cafe", "kitchen", "bar", "grill", "and", "nyc", "ny", "sd", "la", "sf",
           "new", "york", "san", "diego", "location", "downtown", "uptown", "midtown", "eatery", "taverna", "co"}


def merge_key(name: str, place_words: set[str] | None = None) -> str:
    """'Zuma New York' / 'Zuma NYC' / 'ZUMA' -> 'zuma'. Accents, '&', punctuation and place words dropped.
    Never empties a name: 'The Kitchen' stays 'kitchen'."""
    import re
    from .discovery import _norm
    words = re.findall(r"[a-z0-9']+", _norm(name).replace("'s", "s"))
    drop = _FILLER | (place_words or set())
    core = [w for w in words if w not in drop]
    return " ".join(core or [w for w in words if w != "the"] or words)


def _join_groups(keys: list[str], place_words: set[str]) -> dict:
    """A key that is the whole start of a longer key joins it only when it is at least 2 words
    ('shawarma shack' + 'shawarma shack mediterranean'), so one word like 'olive' never swallows
    other restaurants."""
    out = {k: k for k in keys}
    for k in sorted(keys, key=len):
        for other in keys:
            if other != k and other.startswith(k + " ") and len(k.split()) >= 2:
                out[other] = out[k]
    return out
