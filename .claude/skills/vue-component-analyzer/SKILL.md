---
name: vue-component-analyzer
description: Analyze Vue 3 component structure and produce a prioritized report of performance optimizations and code-reuse opportunities (duplicated helpers, copy-pasted markup and CSS, components to extract, composables to create, render-cost issues, eager route loading). Use this whenever the user asks to audit, review, analyze, profile, or clean up Vue components or the frontend in client/src, asks why a view is slow or re-renders too much, wants to find duplicated code across .vue files, asks what should become a shared component or composable, or asks "how can I make the frontend better/faster/DRYer" — even if they don't say "analyze". Report-only: it writes findings, it does not edit components.
---

# Vue Component Analyzer

Produce an evidence-backed report of where a Vue 3 codebase is paying unnecessary render cost and where it repeats itself. The reader is a developer deciding what to fix next, so every finding needs a location, a reason it matters, and a concrete suggested change — and the list has to be ranked, because a 60-item flat list is not actionable.

This skill is **report-only**. Do not edit `.vue` files. In this project, changes to `.vue` files go through the `vue-expert` subagent; the report should end by offering that hand-off rather than doing it.

## Workflow

### 1. Scope

Default scope is `client/src`. If the user names a file, view, or folder, analyze that, but still run the scanner on all of `client/src` — cross-file duplication can only be detected with the whole tree, and you then keep only findings that touch the requested scope.

### 2. Run the scanner

```bash
python3 .claude/skills/vue-component-analyzer/scripts/scan_vue.py client/src --format md
```

(Use `--format json` if you want to post-process.) It reports:

- **Components table** — lines per block, API style (`script-setup` / `setup()` / `options`), counts of ref/computed/watch, child components. Files over 400 lines are marked LARGE.
- **Heuristic findings** — v-for without key or keyed by index, v-for over a function call, v-if with v-for, array ops in template expressions, long inline expressions, deep watchers, watch-that-should-be-computed, timers/listeners without cleanup, eagerly imported route views.
- **Functions defined in multiple files** — `identical` means copy-paste; `divergent` means the same name was reimplemented differently (often a worse problem: inconsistent behavior across pages). "already in X" means a shared version exists and is being shadowed.
- **CSS rule bodies repeated across files** and **repeated markup blocks** (8+ similar template lines).

The scanner is regex-based and its output is a list of *candidates*. It saves you from grepping, but it can be wrong in both directions.

### 3. Verify and look deeper

Open the files behind the candidates and confirm each one before it goes in the report. Typical false positives: a `formatDate` that differs on purpose (date-only vs. date-time), an index key on a static list that never reorders (low impact, not zero), markup "duplication" that is really a repeated `<option>` list.

Then do the review the scanner can't. Read the largest components and the views, and check against `references/patterns.md`, which catalogs what to look for and what to recommend. Pay special attention to:

- functions called from the template that do real work (filter/sort/reduce) — these rerun on every render of the component;
- the same data fetch or filter-watch boilerplate repeated across views (composable candidate);
- big components that mix several independent sections (extraction candidate — say which sections and what props they'd take);
- the same UI shell repeated (modals, stat cards, tables, badges) — base component candidate;
- shared helpers that exist but are bypassed (e.g. a util in `utils/` reimplemented locally).

Read code rather than guessing. When a suggestion depends on how a function is used, check the call sites.

### 4. Rank

Assign each finding a priority:

- **High** — measurable runtime cost on a common path (work in render on large lists, missing keys on dynamic lists, leaks, eager loading of all routes), or duplication that has already diverged and produces inconsistent behavior.
- **Medium** — duplication across 3+ files that is still identical, oversized components that are hard to change, watch-as-computed.
- **Low** — style consistency, small duplicates, cosmetic template cleanup.

Estimate effort as S (< 30 min, local), M (a few files), L (new shared component/composable touching many files). Group related findings — "5 modals share the same overlay/header/close button markup and ~40 lines of CSS each" is one finding with five locations, not five findings.

### 5. Write the report

Write to `docs/vue-analysis.md` unless the user gives another path. Use this structure:

```markdown
# Vue Component Analysis — <scope>

_Generated <YYYY-MM-DD> · <N> components scanned · <total lines> lines_

## Summary
<3-5 sentences: overall health, the biggest wins, rough size of duplication removable>

| Priority | Performance | Reuse | Total |
|---|---|---|---|
| High | n | n | n |
| Medium | ... |
| Low | ... |

## Top recommendations
<numbered list of the 3-5 highest-value changes, one line each, linking to the findings below>

## Performance findings
### P1. <short title> — High · Effort S
**Where:** `client/src/views/Demand.vue:21`, `:40`, `:59`
**Problem:** <what happens at runtime and why it costs something>
**Suggestion:** <concrete change>
```js
// before → after snippet, short
```

## Reuse findings
### R1. <short title> — Medium · Effort M
**Where:** ...
**Duplicated:** <approx lines / what exactly repeats; note if copies have diverged and how>
**Suggestion:** <name the new component/composable/util, its API (props, emits, return values), and where it lives>

## Component metrics
<the scanner's components table, trimmed to the useful columns>

## Not flagged / checked and fine
<brief: things that looked suspicious but are OK, so the reader knows they were considered>
```

Conventions:
- Paths relative to the repo root with line numbers (`client/src/views/Orders.vue:104`) so they're clickable.
- Snippets short — show the shape of the fix, not a full rewrite.
- Name proposed shared pieces concretely (`BaseModal.vue` with `title` prop, `close` emit, default + footer slots; `useFilteredFetch(fetchFn)` returning `{ data, loading, error }`).
- Follow the project's conventions in suggestions: Composition API, unique `:key`s (`sku`, `id`, `month`), computed for derived data, no emojis in UI, slate/gray palette.

### 6. Finish

In chat, give a short summary: the report path, counts by priority, and the top 3 recommendations. Then offer to hand selected findings to `vue-expert` for implementation. Don't apply fixes yourself.
