"""search_nodes — the entry point: keyword -> ranked nodes across labels.

Matching is two-tier because users rarely phrase a topic the way the data
names it:

1. **Phrase tier** — case-insensitive substring match of the whole keyword
   (plus configured synonyms of it) against each label's search properties.
2. **Token tier** (only when the phrase tier finds nothing) — split the
   keyword into tokens, expand synonyms, strip trailing Korean particles
   (josa), and rank candidates by how many tokens they contain. Exact-substring
   matching alone missed most real keywords in the project this sample came
   from; the token tier is what makes "checkout api errors" find
   ``checkout-api``.

Results are ranked (name hits above description hits), paginated, and
summarized with each label's display properties. Retired records are excluded.
"""

from __future__ import annotations

import re

from strands import tool

from ._common import Ctx, dumps, error, page_meta, props_of, q, trim, where

_PAGE = 10
_PER_LABEL = 50
_TOKEN_SPLIT = re.compile(r"[\s,./\\()\[\]{}:;!?\"'`|·~+*=<>-]+")
_HANGUL = re.compile(r"[가-힣]")
# Trailing Korean particles; stripping one lets "결제의" match "결제".
_JOSA = ("에서", "으로", "에게", "까지", "부터", "의", "을", "를", "이", "가", "은", "는", "에", "로", "와", "과", "도", "만")
_STOPWORDS = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "with", "is", "are",
    "what", "which", "who", "how", "service", "services",
}


def _strip_josa(token: str) -> str:
    if not _HANGUL.search(token):
        return token
    for josa in _JOSA:
        if token.endswith(josa) and len(token) - len(josa) >= 2:
            return token[: -len(josa)]
    return token


def tokenize(keyword: str, synonyms: dict | None = None) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN_SPLIT.split(keyword.lower()):
        tok = _strip_josa(raw.strip())
        if len(tok) < 2 or tok in _STOPWORDS:
            continue
        for t in [tok, *((synonyms or {}).get(tok, []))]:
            if t not in tokens:
                tokens.append(t)
    return tokens


def _separator_variants(phrase: str) -> list[str]:
    """'checkout api' <-> 'checkout-api' <-> 'checkout_api' (names often use separators)."""
    base = re.sub(r"[\s_-]+", " ", phrase).strip()
    if " " not in base:
        return []
    return [v for v in (base, base.replace(" ", "-"), base.replace(" ", "_")) if v != phrase]


def _snippet(text: str, needle: str, width: int = 140) -> str:
    low = text.lower()
    i = low.find(needle)
    if i < 0 or len(text) <= width:
        return trim(text)
    start = max(0, i - width // 3)
    piece = text[start : start + width]
    return ("…" if start else "") + piece + ("…" if start + width < len(text) else "")


def make_search_tool(ctx: Ctx):
    spec = ctx.spec

    def _search_props(label: str) -> list[str]:
        node = spec.node(label)
        if not node:
            return []
        props = list(node.search_properties) or ([node.name_property] if node.name_property else [])
        return [p for p in props if p]

    def _query(label: str, props: list[str], needles: list[str], limit: int):
        ors = " OR ".join(
            f"toLower(n.{q(p)}) CONTAINS $k{j}" for p in props for j in range(len(needles))
        )
        query = (
            f"MATCH (n:{q(label)}){where(f'({ors})', spec.node_active('n', label))} "
            f"RETURN n AS props LIMIT {limit}"
        )
        params = {f"k{j}": t for j, t in enumerate(needles)}
        return ctx.run("search_nodes", query, params, row_limit=limit)

    @tool
    def search_nodes(keyword: str, label: str = "", page_offset: int = 0) -> str:
        """Find nodes by keyword. START HERE whenever the question names a thing.

        Case-insensitive match of the keyword against each label's searchable
        text properties (names, titles, descriptions — see the schema). If the
        whole phrase matches nothing, falls back to matching individual words,
        so "checkout api errors" still finds `checkout-api`. Results are ranked
        (name matches first) and paginated. Retired records are excluded.

        Pass a SHORT keyword (an entity name or topic, not a sentence). Prefer one
        good keyword over many retries; narrow with `label` when you know the type.

        Args:
            keyword: Entity name or topic, e.g. "checkout", "kafka lag", "Minji Park".
            label: Optional node label to restrict the search to (see the schema).
            page_offset: Rank index to start from; use `page.next_page_offset`
                from a previous call to see lower-ranked matches.

        Returns:
            JSON {keyword, matches: [{_id, label, name, matched_on, snippet?, ...display
            properties}], by_label: {label: count}, page: {...}, tier}. Pass a match's
            `_id` to get_node / get_neighbors / traverse / count_nodes.
        """
        phrase = (keyword or "").strip().lower()
        if not phrase:
            return error("keyword is required")
        if label and not spec.node(label):
            return error(f"Unknown label {label!r}.", labels=spec.labels)
        labels = [label] if label else [n.label for n in spec.nodes if _search_props(n.label)]

        def _collect(needles: list[str]) -> list[tuple[str, dict]]:
            hits = []
            for lbl in labels:
                props = _search_props(lbl)
                if not props:
                    continue
                r = _query(lbl, props, needles, _PER_LABEL)
                if r.error:
                    raise RuntimeError(r.error)
                for rec in r.records:
                    hits.append((lbl, props_of(rec.get("props"))))
            return hits

        try:
            phrases = [phrase, *_separator_variants(phrase), *spec.synonyms.get(phrase, [])]
            hits, tier = _collect(phrases), "phrase"
            tokens: list[str] = []
            if not hits:
                tokens = tokenize(phrase, spec.synonyms)
                if tokens:
                    hits, tier = _collect(tokens), "tokens"
        except RuntimeError as e:
            return error(str(e))

        ranked = []
        for lbl, props in hits:
            name = spec.display_name(lbl, props)
            lname = name.lower()
            other = [p for p in _search_props(lbl) if props.get(p) and str(props[p]) != name]
            if tier == "phrase":
                needle = next((p for p in phrases if p in lname), None)
                if needle is not None:
                    score = 100 if lname == needle else 60 if lname.startswith(needle) else 40
                    matched_on, snip = spec.node(lbl).name_property or "name", None
                else:
                    score, matched_on, snip = 20, None, None
                    for p in other:
                        val = str(props[p])
                        hit = next((x for x in phrases if x in val.lower()), None)
                        if hit:
                            matched_on, snip = p, _snippet(val, hit)
                            break
            else:
                in_name = [t for t in tokens if t in lname]
                score = 10 * len(in_name)
                matched_on, snip = (spec.node(lbl).name_property or "name") if in_name else None, None
                for p in other:
                    val = str(props[p])
                    found = [t for t in tokens if t in val.lower() and t not in in_name]
                    if found:
                        score += 4 * len(found)
                        if not matched_on:
                            matched_on, snip = p, _snippet(val, found[0])
                if score == 0:
                    continue
            ranked.append((score, len(name), labels.index(lbl), lbl, props, matched_on, snip))

        # Same node can match on several needles; keep its best row.
        ranked.sort(key=lambda x: (-x[0], x[1], x[2]))
        seen, rows = set(), []
        for score, _ln, _li, lbl, props, matched_on, snip in ranked:
            nid = props.get(spec.id_property)
            if nid in seen:
                continue
            seen.add(nid)
            item = ctx.summary(lbl, props)
            if matched_on:
                item["matched_on"] = matched_on
            if snip:
                item["snippet"] = snip
            rows.append(item)

        offset = max(int(page_offset or 0), 0)
        page = rows[offset : offset + _PAGE]
        by_label: dict[str, int] = {}
        for r in rows:
            by_label[r["label"]] = by_label.get(r["label"], 0) + 1
        out = {
            "keyword": keyword,
            "tier": tier,
            "matches": page,
            "by_label": by_label,
            "page": page_meta(offset, len(page), len(rows)),
        }
        if tier == "tokens":
            out["note"] = f"No exact phrase match; ranked by word overlap on {tokens}."
        if not rows:
            out["note"] = (
                "No matches. Try a shorter or different keyword, another label, or "
                "run_readonly_cypher if you know the property to filter on."
            )
        return dumps(out)

    return search_nodes

