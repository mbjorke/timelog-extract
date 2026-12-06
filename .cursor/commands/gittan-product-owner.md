---
description: Gittan product-owner planning skill — turn fuzzy product work into an ordered, behavior-ready backlog (no code)
---

# `/gittan-product-owner` (gittan / planning)

Thin wrapper. The canonical workflow lives in
**`docs/skills/gittan-product-owner.md`** — read and follow it.

**Use when:** prioritizing, shaping a backlog, slicing a feature, deciding "X
before Y?", or writing acceptance criteria. This is a **planning** pass: produce
ordered backlog items + Gherkin where useful, **not** code.

**Mechanics:**
- Attach the relevant docs/specs with `@`; start from
  `docs/product/vision-documents.md` for product framing.
- Output backlog items in the shape defined in the canonical doc; mark each
  `now` / `next` / `later` / `do not build yet`.

**Current direction (Dec 2026):** read the *Current direction* section of the
canonical doc first (hours → approved basis → invoice, one small PR per weekday,
every `now` item has an automated test on existing mock data).

Policy (branches, safety, tests, PR language): **`AGENTS.md`**.
