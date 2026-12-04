"""Plan movement between digest runs — the delta half of the ecosystem digest.

Checkbox scraping answers "what is open now"; on its own it made two consecutive
daily digests read as the same text (report review 2026-07-26). A snapshot of the
open items, persisted per cadence in Robin's own store, answers the question the
team actually asks: what *moved*.

One snapshot per digest kind (`var/plan-state-<kind>.json`, alongside the existing
`last-<kind>.txt` markers), so a daily run never consumes the weekly baseline.
Items are keyed by file + normalized text rather than by line, so edits elsewhere in
the file do not manufacture a close/open pair; a reworded item does read as one
closed and one opened, which is the honest reading of a checkbox list.

Operational fields are parsed by the shared plan-fields package.  Robin projects
its typed-owner and blocker diagnostics into an explanatory digest; it does not
define a second owner grammar or graph checker.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from plan_fields import (
    ManifestIndex,
    RepoInput,
    check_fleet,
    check_legacy_fleet,
    parse_fleet,
    parse_owner,
    scrape_items,
)

from .config import RobinConfig
from .epic_shadow import load_registry
from .kb import Hit

logger = logging.getLogger("robin.plan_state")

# Same sources as the digest's plan section: team-level plan files only, never
# docs/plans/*.md implementation micro-steps.
PLAN_GLOBS = ("TODO.md", "ROADMAP.md")

STALE_AFTER_DAYS = 30  # an item open this long is a decision, not a task
_MAX_NAMED = 5  # named examples per counter; the counts carry the rest
_MAX_EPIC_ROWS = 10  # epics named per repo; the rest fold into one counted row
_STATE_VERSION = 1

_OWNERSHIP = (
    "human-owned",
    "repo-owned",
    "TBD",
    "missing",
    "invalid-owner",
    "unknown-repo-owner",
)
_MOVEMENT = (
    "actionable",
    "waiting-by-trigger",
    "waiting-by-blocker",
    "stale-condition",
    "malformed-condition",
)
_MALFORMED_CONDITION_CODES = {
    "PF-ID-DANGLING",
    "PF-BLOCKER-DANGLING",
    "PF-BLOCKER-UNRESOLVABLE",
    "PF-BLOCKER-NO-TODO",
    "PF-BLOCKER-REPO-UNKNOWN",
    "PF-LEGACY-AMBIGUOUS",
}

# The syntactic scan — "what is a checkbox item", including the inline tags
# `@owner` / `@blocked_by` / `@trigger` — is the shared plan-fields package
# (ADR-ECO-005 PF-7). Robin keeps only its own snapshot identity (`_key` below)
# and reads the three operational fields it cares about off the scraped tags.


@dataclass(frozen=True)
class PlanItem:
    """One open checklist item, identified independently of its line number.

    `text` is the prose with the tags removed and the fields lifted out: the tags are
    metadata about the item, not part of what the item says."""

    key: str
    repo: str
    path: str  # "<repo>/TODO.md"
    line: int
    heading: str
    text: str
    owner: str | None = None
    blocked_by: str | None = None
    trigger: str | None = None
    epic: str | None = None
    # Field tags found on the item's continuation lines — written by the author,
    # invisible to the line-based parser, so none of the fields above carry them.
    hidden_tags: tuple[str, ...] = ()


def _section(section: str | None) -> str:
    """Robin's heading budget on the shared scraper's section (a `*`-bold heading
    reads as its text; long headings are trimmed to keep the delta line short)."""
    return (section or "").strip("*").strip()[:60]


def _key(path: str, text: str) -> str:
    """Identity of an item: its file and its prose, with tags already stripped
    (by plan-fields `scrape_items` -> `display_text`). Labelling an item, or
    changing who owns it, must not read as the old item closing and a new one
    opening (handoff note 2026-07-26 §4)."""
    return f"{path}::{' '.join(text.lower().split())}"


# The field keys a continuation line can hide. Restricted to the keys consumers
# act on, so an incidental `@word:value` in wrapped prose does not flag the item.
_FIELD_KEYS = frozenset({"owner", "blocked_by", "trigger", "id", "epic"})


def _continuation_tags(lines: list[str], after: int) -> tuple[str, ...]:
    """Field tags on the continuation lines of the item at 1-based line `after`.

    Scanning starts on the line after the item's own: `lines` is 0-indexed, so
    `lines[after:]` with the 1-based `after` is exactly that.

    The shared parser is line-based, so a tag wrapped onto the next line scrapes
    as absent while its author believes the item is labelled — 2 of the 27
    "unowned" items on 2026-08-04 were exactly this (issue #37). Tokenizing is
    delegated to the shared scraper by re-reading each continuation as a one-line
    item, so what counts as a tag cannot drift from plan-fields."""
    found: list[str] = []
    for line in lines[after:]:
        stripped = line.strip()
        if not stripped or not line[0].isspace():
            break  # blank or a new top-level block: the item ended
        if scrape_items(line):
            break  # an indented checkbox is the next item, not a continuation
        probe = scrape_items(f"- [ ] {stripped}")[0]
        found.extend(k for k in probe.tags if k in _FIELD_KEYS and k not in found)
    return tuple(found)


def _plan_files(root: Path) -> Iterator[tuple[Path, str]]:
    """Readable plan files in one mirror, with their text.

    The single definition of "this repo has a plan": unreadable is treated as absent,
    for the scanner and the coverage check alike. Anything less — an existence test in
    one and a read in the other — lets them disagree about the same repo, which is the
    silent hole coverage_hit() exists to close."""
    for pattern in PLAN_GLOBS:
        for path in sorted(root.glob(pattern)):
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            yield path, text


def _scan_plans(
    config: RobinConfig,
) -> tuple[list[PlanItem], dict[str, list[tuple[Path, str]]]]:
    """Read each plan file once, returning open items and the frozen source texts."""
    items: list[PlanItem] = []
    sources: dict[str, list[tuple[Path, str]]] = {}
    for root in [config.vault_path, *config.repo_paths]:
        root_sources = list(_plan_files(root))
        sources[root.name.lower()] = root_sources
        for path, text in root_sources:
            rel = f"{root.name}/{path.relative_to(root)}"
            lines = text.splitlines()
            for item in scrape_items(text):
                if item.checked:
                    continue  # the digest's plan section is open work only
                # `display_text` is the item with every tag stripped: the checkbox
                # marker and the metadata read as noise once the item is quoted in
                # a sentence about movement. Identity is Robin's own (`_key`), not
                # the package's — kept unchanged until the fleet @id backfill.
                plan_text = item.display_text
                items.append(
                    PlanItem(
                        key=_key(rel, plan_text),
                        repo=root.name,
                        path=rel,
                        line=item.line,
                        heading=_section(item.section),
                        text=plan_text,
                        owner=item.tags.get("owner"),
                        blocked_by=item.tags.get("blocked_by"),
                        trigger=item.tags.get("trigger"),
                        epic=item.tags.get("epic"),
                        hidden_tags=_continuation_tags(lines, item.line),
                    )
                )
    return items, sources


def open_items(config: RobinConfig) -> list[PlanItem]:
    """Every open plan item across the mirrors, unbudgeted, in repo-major order.

    The digest's prompt budget is applied downstream (digest.plan_hits); state and
    counters must see the complete set or the delta would report budget artefacts
    as movement."""
    return _scan_plans(config)[0]


def coverage_hit(config: RobinConfig) -> Hit | None:
    """Which mirrors have a plan file at all — silent only with nothing to say.

    A repo without a plan file contributes nothing to the "what remains" section and
    used to do so silently, which made a partial forward-look read as an ecosystem-wide
    one: on 2026-07-26 only 6 of 12 mirrors carried a plan file, 5 of them had anything
    open, and 56 of the 62 items came from two. An all-checked plan file counts as
    covered — that is a maintained plan that happens to be empty, not a missing one.

    Mirrors in `config.plan_exempt` are not expected to keep a plan, so they leave
    the denominator instead of being reported as a gap every run — but applied and
    unknown exemptions are ALWAYS disclosed, including at full coverage: an applied
    exemption that vanished from the digest whenever nothing was missing made the
    honesty marker hide the very denominator shrink it exists to state (PP-101
    stage 6, owner ruling 2026-08-12). Mirror names that did not resolve to a
    directory are disclosed for the same reason: they are absent from the digest
    entirely, and that silence used to be invisible (maestro/libretto, 2026-07).
    None means there is genuinely nothing to disclose: full coverage, no
    exemptions in effect, every configured name resolved."""
    mirrors = [config.vault_path, *config.repo_paths]
    names = {root.name for root in mirrors}
    # Only exemptions that actually matched may be claimed as applied: echoing a typo
    # as "exempt, not counted" while the real repo stays in the gap list would make
    # the honesty marker itself lie.
    applied = [name for name in config.plan_exempt if name in names]
    unknown = [name for name in config.plan_exempt if name not in names]
    expected = [root for root in mirrors if root.name not in applied]
    missing = [root.name for root in expected if next(_plan_files(root), None) is None]
    unresolved = list(config.missing_mirrors)
    if not (missing or applied or unknown or unresolved):
        return None
    covered = len(expected) - len(missing)
    if missing:
        text = (
            f"plan coverage: {covered}/{len(expected)} required mirrors; no plan "
            f"file in: {', '.join(missing)}. Remaining work in those repos is "
            "INVISIBLE to this digest — they contribute nothing to any plan "
            "source, in either cadence, and that silence is not evidence that "
            "they have nothing left to do."
        )
    elif not expected:
        # Exempting every visible mirror leaves nothing the marker vouches for;
        # "0/0" would read like a divide-by-zero rather than the alarm it is.
        text = (
            "plan coverage: no required mirrors remain — every visible mirror "
            "is exempt, so this digest vouches for no plan at all."
        )
    else:
        text = f"plan coverage: {covered}/{len(expected)} required mirrors."
    if applied:
        kept = (
            "Its plan, when present, remains included."
            if len(applied) == 1
            else "Their plans, when present, remain included."
        )
        text += f" Exempt by configuration, not counted: {', '.join(applied)}. {kept}"
    if unknown:
        text += (
            f" Configured exemptions matching no mirror, ignored: {', '.join(unknown)}."
        )
    if unresolved:
        text += (
            " Mirror names not resolved on disk, absent from this digest "
            f"entirely: {', '.join(unresolved)} — check the mirror list and the "
            "clones."
        )
    return Hit("(plan-coverage)", 1, text)


def _fleet_view(
    config: RobinConfig,
    sources: dict[str, list[tuple[Path, str]]],
) -> tuple[ManifestIndex, dict[tuple[str, str, int], set[str]]]:
    """Resolve plan conditions once over Robin's frozen read-only mirror set."""
    roots = [config.vault_path, *config.repo_paths]
    names = frozenset(root.name.lower() for root in roots)
    index = ManifestIndex(names, {})
    inputs: list[RepoInput] = []
    source_lines: dict[tuple[str, int], tuple[str, str, int]] = {}
    for root in roots:
        combined = ""
        for path, text in sources[root.name.lower()]:
            if combined and not combined.endswith(("\n", "\r")):
                combined += "\n"
            next_line = len(combined.splitlines()) + 1
            rel = f"{root.name}/{path.relative_to(root)}"
            for item in scrape_items(text):
                source_lines[(root.name.lower(), next_line + item.line - 1)] = (
                    root.name.lower(),
                    rel,
                    item.line,
                )
            combined += text
        inputs.append(
            RepoInput(
                root.name.lower(),
                todo_text=combined or None,
                available=root.is_dir(),
            )
        )
    snapshot = parse_fleet(inputs, index)
    codes: dict[tuple[str, str, int], set[str]] = {}
    for diagnostic in [*snapshot["diagnostics"], *check_fleet(snapshot)]:
        provenance = diagnostic.get("provenance") or {}
        repo, line = provenance.get("repo"), provenance.get("line")
        if isinstance(repo, str) and isinstance(line, int):
            source = source_lines.get((repo, line))
            if source is not None:
                codes.setdefault(source, set()).add(diagnostic["code"])
    exclude = {
        (ref["provenance"]["repo"], ref["raw_ref"]) for ref in snapshot["references"]
    }
    for diagnostic in check_legacy_fleet(inputs, index, exclude=exclude):
        source = source_lines.get((diagnostic.source_repo, diagnostic.source_line))
        if source is not None:
            codes.setdefault(source, set()).add(diagnostic.code)
    return index, codes


def _ownership_bucket(owner: str | None, index: ManifestIndex) -> str:
    owner_ref, _owner_role, diagnostic = parse_owner(owner)
    if diagnostic == "PF-OWNER-MISSING":
        return "missing"
    if diagnostic is not None:
        return "invalid-owner"
    assert owner_ref is not None
    if owner_ref["kind"] in {"github_user", "github_team"}:
        return "human-owned"
    if owner_ref["kind"] == "tbd":
        return "TBD"
    if owner_ref["kind"] == "repository":
        return (
            "repo-owned"
            if owner_ref["id"] in index.canonical_keys
            else "unknown-repo-owner"
        )
    raise AssertionError(f"unexpected owner kind: {owner_ref['kind']}")


def _movement_bucket(item: PlanItem, codes: set[str]) -> str:
    if codes & _MALFORMED_CONDITION_CODES:
        return "malformed-condition"
    if "PF-BLOCKER-STALE" in codes or (item.blocked_by and "PF-LEGACY-STALE" in codes):
        return "stale-condition"
    if item.blocked_by:
        return "waiting-by-blocker"
    if item.trigger:
        return "waiting-by-trigger"
    return "actionable"


def _movement_row(label: str, states: list[str]) -> str:
    """`label: total=N — bucket=n, …` with the zero buckets left out."""
    counts = ", ".join(
        f"{bucket}={states.count(bucket)}" for bucket in _MOVEMENT if bucket in states
    )
    return f"{label}: total={len(states)} — {counts}"


def _epic_breakdown(
    config: RobinConfig, items: list[PlanItem], states: list[str]
) -> str:
    """Each repo's movement total, split by the `@epic` tag of its items (issue #77).

    One repo line used to read as one backlog even when it was two unrelated
    queues (steward 2026-10: 36 review-kit items and 26 governance items behind a
    single "63 open"). Everything is counted off the tag on the checkbox line — no
    hand lists, no guessing an epic from the prose. Untagged items keep their own
    row, and so does an epic the registry does not know, so neither a missing
    label nor a typo dissolves into a neighbour. With the registry unreadable the
    values cannot be told apart from typos, and the header says so instead of
    presenting every epic as unknown.

    One line, like every other source: a hit is rendered as a single prompt
    bullet, and the epic titles come from another repo, so they are flattened
    rather than trusted not to carry a line break."""
    registry, registry_state = load_registry(config)
    by_repo: dict[str, dict[str | None, list[str]]] = {}
    for item, state in zip(items, states, strict=True):
        by_repo.setdefault(item.repo, {}).setdefault(item.epic, []).append(state)
    verified = (
        "an epic absent from the registry is shown as unknown"
        if registry is not None
        # The class of the failure, not its message: an exception text carries
        # filesystem paths, and "mirror absent" must not read like "typo in the
        # registry" — the reader acts differently on each.
        else f"the epic registry is unavailable ({registry_state.split(':')[0]}), "
        "so epic names are NOT verified against it"
    )
    repos: list[str] = []
    reported = 0
    for repo, epics in by_repo.items():
        tagged = sorted(
            (epic for epic in epics if epic is not None),
            key=lambda epic: (
                registry is not None and epic not in registry,
                -len(epics[epic]),
                epic,
            ),
        )
        rows: list[tuple[str, list[str]]] = []
        for epic in tagged:
            if registry is None:
                label = epic
            elif epic not in registry:
                label = f"unknown epic {epic} (not in the registry)"
            else:
                title = " ".join((registry[epic] or "").split())
                label = f'{epic} "{title}"' if title else epic
            rows.append((label, epics[epic]))
        if len(rows) > _MAX_EPIC_ROWS:
            # Folded, not dropped: the tail stays counted, so the rows still sum
            # to the repo total and the fold itself is on the page.
            tail = rows[_MAX_EPIC_ROWS:]
            folded = [state for _label, group in tail for state in group]
            rows = rows[:_MAX_EPIC_ROWS] + [(f"{len(tail)} more epics", folded)]
        if None in epics:
            rows.append(("no epic", epics[None]))
        total = [state for group in epics.values() for state in group]
        # Checked against the rows actually printed, not against the grouping
        # they were built from: a skipped or doubled row must fail here.
        assert sum(len(group) for _label, group in rows) == len(total)
        reported += len(total)
        split = "; ".join(_movement_row(label, group) for label, group in rows)
        repos.append(f"{_movement_row(repo, total)} [{split}]")
    assert reported == len(items)
    return (
        "Movement by repo, each followed in brackets by its split by @epic tag "
        "(zero buckets omitted; the rows in the brackets sum to the repo total; "
        f"{verified}): " + " | ".join(repos)
    )


def fields_hit(config: RobinConfig, kind: str, *, by_epic: bool = True) -> Hit | None:
    """Typed ownership and independent movement totals for the open fleet plan,
    followed — unless `by_epic` is off — by the same movement buckets per repo
    and per epic."""
    items, sources = _scan_plans(config)
    if not items:
        return None
    index, codes = _fleet_view(config, sources)
    ownership = {bucket: 0 for bucket in _OWNERSHIP}
    movement = {bucket: 0 for bucket in _MOVEMENT}
    matrix = {owner: {state: 0 for state in _MOVEMENT} for owner in _OWNERSHIP}
    states: list[str] = []
    for item in items:
        owner = _ownership_bucket(item.owner, index)
        state = _movement_bucket(
            item, codes.get((item.repo.lower(), item.path, item.line), set())
        )
        ownership[owner] += 1
        movement[state] += 1
        matrix[owner][state] += 1
        states.append(state)
    assert sum(ownership.values()) == len(items)
    assert sum(movement.values()) == len(items)
    missing_actionable = matrix["missing"]["actionable"]
    previous = load_state(config, kind)
    was_missing = ""
    if previous is not None and all("owner" in entry for entry in previous.values()):
        before = sum(
            parse_owner(entry.get("owner"))[2] == "PF-OWNER-MISSING"
            for entry in previous.values()
        )
        was_missing = f" (was missing={before} at the previous {kind} digest)"
    parts = [
        f"Ownership of {len(items)} open plan items: "
        + ", ".join(f"{name}={ownership[name]}" for name in _OWNERSHIP)
        + was_missing
        + ". Movement: "
        + ", ".join(f"{name}={movement[name]}" for name in _MOVEMENT)
        + "."
    ]
    if missing_actionable:
        parts.append(
            f"ACTION: {missing_actionable} item(s) are canonically both missing "
            "an owner and actionable; inspect these unattended next steps."
        )
    hidden = sum(bool(item.hidden_tags) for item in items)
    if hidden:
        parts.append(
            f"WARNING: {hidden} item(s) put field tags on continuation lines; "
            "the canonical line-based parser cannot see them."
        )
    if by_epic:
        parts.append(_epic_breakdown(config, items, states))
    return Hit("(plan-fields)", 1, " ".join(parts))


def _state_path(config: RobinConfig, kind: str) -> Path:
    return config.var_dir / f"plan-state-{kind}.json"


def load_state(config: RobinConfig, kind: str) -> dict[str, dict] | None:
    """The previous snapshot, or None when there is no usable one — the caller must
    say "no baseline", never "nothing moved" (negative-evidence rule)."""
    path = _state_path(config, kind)
    if not path.is_file():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        items = state["items"]
        # Parsing is not validation: a snapshot that loads but has the wrong shape
        # would crash the next delta instead of degrading. A partial write costs one
        # cadence of comparison, which is the cheap failure — a crash is not.
        if state.get("version") != _STATE_VERSION or not isinstance(items, dict):
            raise ValueError(f"unsupported snapshot version/shape in {path}")
        for entry in items.values():
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("first_seen"), int)
                or not isinstance(entry.get("text"), str)
            ):
                raise ValueError(f"malformed snapshot entry in {path}")
        return dict(items)
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("unusable plan snapshot %s; treating as first run", path)
        return None


def record(config: RobinConfig, kind: str, *, now: datetime | None = None) -> Path:
    """Persist the current open items as this cadence's baseline.

    `first_seen` survives re-sighting, so item age is measured from the first digest
    that saw it rather than from the last run."""
    stamp = int(now.timestamp()) if now else int(time.time())
    previous = load_state(config, kind) or {}
    current, sources = _scan_plans(config)
    _index, codes = _fleet_view(config, sources)
    items = {
        item.key: {
            "repo": item.repo,
            "path": item.path,
            "text": item.text,
            # Always written, None included: the presence of the key is how a later
            # run knows this snapshot tracked owners and can be compared against.
            "owner": item.owner,
            # Same contract for the unblocked-since comparison (issue #47): the
            # movement bucket and the blocker edge as of this baseline.
            "movement": _movement_bucket(
                item, codes.get((item.repo.lower(), item.path, item.line), set())
            ),
            "blocked_by": item.blocked_by,
            "first_seen": previous.get(item.key, {}).get("first_seen", stamp),
            "last_seen": stamp,
        }
        for item in current
    }
    config.var_dir.mkdir(parents=True, exist_ok=True)
    path = _state_path(config, kind)
    content = json.dumps(
        {"version": _STATE_VERSION, "updated": stamp, "items": items},
        ensure_ascii=False,
        indent=1,
    )
    path.write_text(content, encoding="utf-8")
    if path.read_text(encoding="utf-8") != content:  # §6.4 read-back verification
        raise RuntimeError(f"read-back verification failed for {path}")
    return path


def _summarize(texts: list[str]) -> str:
    shown = "; ".join(text[:120] for text in texts[:_MAX_NAMED])
    if len(texts) > _MAX_NAMED:
        shown += f"; … and {len(texts) - _MAX_NAMED} more"
    return shown


def delta_hit(
    config: RobinConfig, kind: str, *, now: datetime | None = None
) -> Hit | None:
    """What moved in the plan files since this cadence's previous digest.

    Returned as a source hit so the answer layer grounds the movement line the same
    way it grounds everything else. None when there are no plan files at all."""
    stamp = int(now.timestamp()) if now else int(time.time())
    items = open_items(config)
    previous = load_state(config, kind)
    if not items and previous is None:
        return None
    total = f"{len(items)} open plan item(s) across the mirrors now"
    if previous is None:
        return Hit(
            "(plan-delta)",
            1,
            f"{total}, but no previous snapshot for the {kind} cadence to compare "
            "against — this is a first baseline, NOT evidence that nothing moved.",
        )
    current = {item.key: item for item in items}
    opened = [item.text for key, item in current.items() if key not in previous]
    closed = [entry["text"] for key, entry in previous.items() if key not in current]
    parts = [total]
    if opened or closed:
        if opened:
            parts.append(
                f"{len(opened)} newly opened since the previous {kind} "
                f"digest: {_summarize(opened)}"
            )
        if closed:
            parts.append(
                f"{len(closed)} closed or removed since then: {_summarize(closed)}"
            )
    else:
        parts.append(f"no plan items opened or closed since the previous {kind} digest")
    stale = sorted(
        (
            (stamp - previous[key]["first_seen"]) // 86400,
            current[key].text,
        )
        for key in current
        if key in previous
        and (stamp - previous[key]["first_seen"]) >= STALE_AFTER_DAYS * 86400
    )
    if stale:
        oldest = [f"{text} (open for {days} days)" for days, text in reversed(stale)]
        parts.append(
            f"{len(stale)} item(s) open longer than "
            f"{STALE_AFTER_DAYS} days: {_summarize(oldest)}"
        )
    return Hit("(plan-delta)", 1, ". ".join(parts) + ".")


def _stale_blocker_items(config: RobinConfig) -> list[PlanItem]:
    """Open items currently waiting on a delivered (closed) blocker target."""
    items, sources = _scan_plans(config)
    if not items:
        return []
    _index, codes = _fleet_view(config, sources)
    return [
        item
        for item in items
        if item.blocked_by
        and _movement_bucket(
            item, codes.get((item.repo.lower(), item.path, item.line), set())
        )
        == "stale-condition"
    ]


def unblocked_hit(config: RobinConfig, kind: str) -> Hit | None:
    """Items unblocked since this cadence's previous digest (issue #47).

    "Unblocked" is a transition between snapshots: the item waited on its blocker
    at the previous digest and the target is closed now. Deliberately narrow — a
    wait the author already reacted to (tag dropped, item closed) raises no alarm,
    and an item born with an already-delivered blocker is standing stale, not news;
    both stay visible through the plan-fields stale-condition counter instead.

    Known blind spot (no-silent-caps): the sensor resolves todo-item refs, not
    GitHub issue STATE, so an issue-form `<repo>#<number>` wait whose issue closed
    is only covered once devtools `blocker-issue-state-resolution` lands. The
    findings text says so; silence here is not evidence for issue-form waits.

    None only when the comparison ran and found nothing to report; an unusable
    baseline with candidates present is an explicit UNKNOWN, never a silent drop."""
    stale_now = _stale_blocker_items(config)
    if not stale_now:
        return None
    previous = load_state(config, kind)
    if previous is None or not all("movement" in entry for entry in previous.values()):
        # Two distinct roads to the same honest answer: no snapshot at all
        # (first run, unreadable file) vs a snapshot from before movement
        # tracking. Blaming a missing file on its format would mislead the
        # reader about what actually failed (Copilot, PR #49).
        reason = (
            f"there is no previous snapshot for the {kind} cadence"
            if previous is None
            else f"the previous {kind} snapshot does not track movement"
        )
        return Hit(
            "(plan-unblocked)",
            1,
            f"{len(stale_now)} open plan item(s) currently wait on a blocker whose "
            f"target is already closed, but {reason} — which of them became "
            "unblocked since the previous digest is UNKNOWN. This is a missing "
            "comparison baseline, never evidence that nothing was unblocked.",
        )
    newly = [
        item
        for item in stale_now
        # The same blocker, waiting then and delivered now: a wait retargeted to
        # an already-closed target between snapshots never sat overnight — it is
        # born stale, not delivered (Copilot, PR #49).
        if previous.get(item.key, {}).get("movement") == "waiting-by-blocker"
        and previous.get(item.key, {}).get("blocked_by") == item.blocked_by
    ]
    if not newly:
        return None
    named = [f"{item.text} (was blocked by {item.blocked_by})" for item in newly]
    return Hit(
        "(plan-unblocked)",
        1,
        f"{len(newly)} plan item(s) became unblocked since the previous {kind} "
        f"digest — the blocker target closed and the item still awaits action: "
        f"{_summarize(named)}. Coverage is partial for issue-form "
        "(<repo>#<number>) blockers: their issue state is not resolved by the "
        "sensor yet, so absence from this list says nothing about them.",
    )
