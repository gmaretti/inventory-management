# Vue 3 optimization patterns

What to look for during the manual pass, why it matters, and what to recommend. Not every item applies to every codebase; only report what you actually find.

## Contents
1. Render cost
2. Reactivity
3. Loading and bundle
4. Lifecycle and leaks
5. Reuse: helpers and composables
6. Reuse: components
7. Reuse: styles
8. Structure and maintainability

---

## 1. Render cost

| Look for | Why it costs | Recommend |
|---|---|---|
| Method call in template that filters/sorts/maps (`getItemsBy(x)`, `items.filter(...)`) | Runs on every re-render of the component, uncached, even when its inputs haven't changed | `computed` per variant, or one computed returning a grouped object |
| `v-for` over a call or chained `.slice()` | Same as above, plus new array identity every render | computed |
| `:key="index"` on lists that can be filtered, sorted, or edited | Vue patches by position: wrong DOM/state reuse, more patching | stable domain key (`id`, `sku`, `month`) |
| `v-if` + `v-for` on the same element | `v-if` has higher priority in Vue 3; confusing and evaluates per item | filter in a computed, or wrap in `<template v-for>` |
| Large inline expressions (formatting, ternaries with math) | Re-evaluated every render and duplicated across templates | computed or a formatter util |
| Big static blocks (SVG axes, legends) re-rendered with dynamic siblings | Wasted vdom diffing | `v-once` for truly static parts; `v-memo` for list rows with few changing deps |
| Long tables/lists rendered in full | DOM size | pagination or virtual scrolling (only if lists are actually large) |

## 2. Reactivity

| Look for | Recommend |
|---|---|
| `watch(src, () => { x.value = f(src) })` | `const x = computed(() => f(src))` |
| `deep: true` watchers on large objects | watch specific getters, or restructure |
| Large API payloads stored in `ref` and never mutated item-by-item | `shallowRef` (avoids deep proxying); replace the whole value on refresh |
| `reactive` objects destructured (losing reactivity) | `toRefs` or keep as refs |
| Several watchers on the same filter set each triggering a fetch | one watcher on the combined filter state / a composable |
| Derived data duplicated in multiple refs kept in sync manually | single source + computed |

## 3. Loading and bundle

| Look for | Recommend |
|---|---|
| Router imports every view statically | `component: () => import('./views/X.vue')` (route-level code splitting) |
| Heavy modals imported eagerly but rarely opened | `defineAsyncComponent` |
| Whole-library imports where a function is used | named imports |

## 4. Lifecycle and leaks

| Look for | Recommend |
|---|---|
| `setInterval` / `addEventListener` / global listeners without cleanup | clear in `onUnmounted` (or a composable that owns both) |
| Fetches that can resolve after unmount or out of order on fast filter changes | guard with a request id / AbortController |

## 5. Reuse: helpers and composables

- **Same-name function in several files.** If the copies diverged, report what differs (e.g. one includes time, one doesn't; one handles invalid dates, one doesn't) — the inconsistency is part of the finding. Recommend one util in `client/src/utils/` with options for legitimate variants.
- **Shared helper bypassed.** A local function wrapping or reimplementing something in `utils/` or `composables/`.
- **Repeated data-loading boilerplate.** `loading`/`error` refs + `try/catch` + `watch(filters, load)` + `onMounted(load)` in each view → composable such as `useAsyncData(fetcher, deps)` returning `{ data, loading, error, reload }`.
- **Repeated translation/mapping helpers** (`translateCategory`, `translatePriority`, status → class maps) → a single module, ideally next to the i18n composable.
- **Repeated UI-behavior logic** (dropdown toggle + blur-to-close) → `useDropdown()`.

## 6. Reuse: components

- **Modal shell** (overlay, container, header with title and close button, body, footer) repeated → `BaseModal.vue` with `modelValue`/`open` prop, `title`, `close` emit, default + `footer` slots; handles Escape and overlay click once.
- **Stat/KPI cards, badges, section cards, data tables** with the same markup across views → small presentational components with props; list their props explicitly.
- **Repeated sibling blocks in one file** (e.g. three identical columns differing only by a parameter) → `v-for` over a config array or a local child component.
- **Oversized views** (> ~400 template+script lines, several independent sections) → name the sections to extract (e.g. `RevenueChart`, `TopProductsTable`), the props each needs, and what stays in the parent.

When proposing an extraction, check that it would actually be reused or would make the parent meaningfully simpler. Don't propose an abstraction for a single use.

## 7. Reuse: styles

- Identical scoped CSS blocks in multiple components (modal chrome, buttons, badges) → move with the shared component, or into a global stylesheet (in this project global styles live in `client/src/App.vue`).
- Repeated literal colors/spacing → CSS custom properties.
- Quantify: approximate lines of CSS removable.

## 8. Structure and maintainability

- Mixed API styles (`<script setup>`, `setup()` returning dozens of bindings, Options API) — note it; recommend `<script setup>` for new/extracted components, migration is low priority unless the file is being touched anyway.
- `setup()` returning a very large object is a sign the component is doing too much.
