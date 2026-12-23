---
name: factorio-screenshot-design
description: >-
  Design, compose, and visually review Factorio mod documentation and Mod Portal
  screenshots. Use whenever planning, updating, regenerating, or critiquing
  screenshots, hero collages, callouts, pills, or README image captions for a
  Factorio mod.
---

# Factorio Screenshot Design

Guidelines for making Factorio mod screenshots read clearly, look authentic,
and sell the mod from the player's perspective. For off-screen capture plumbing,
use `tools/factorio_virtual.py`.

## 1. Problem-First Storytelling (Universal)

- **Start from real player friction**, not a minimal feature checklist. Each
  image should make a player recognize a problem they actually hit and want the
  mod.
- **Show the story in the factory**, not in overlaid prose. Downstream
  consumers, wires, and Alt-mode icons should communicate why a build or entity
  is configured that way without needing paragraphs stamped over the image.
- **Keep rare or un-battle-tested features off hero shots.** Mention them as
  concise text in the README until they are proven in play.
- **Never leak private context.** Keep personal save names, usernames, and
  local paths out of public screenshots, labels, and README text.

## 2. Factory Build Sanity — Zero Slop (Universal)

Every visible tile must make genuine Factorio gameplay sense — even spaghetti is
fine, nonsense is not:

- **No visible cheat/sandbox entities:** keep `infinity-*`,
  `electric-energy-interface`, and similar harness helpers off camera.
- **Connected, meaningful inserters:** every visible inserter needs valid
  `pickup_target` and `drop_target` entities with filters that serve the build.
- **No deadlock-prone loops:** never show mouth-to-mouth recyclers or filtered
  outputs with nowhere to go.
- **Pure belts and pipes:** avoid accidentally mixed belts (unless the build is
  intentionally mixed, e.g., Fulgora scrap) and verify adjacent outputs cannot
  mix fluids in tanks/pipes.
- **Visible context for partial builds:** if demonstrating pre-connect tuning
  (e.g., a splitter 1 tile ahead of a live belt), show the downstream machines
  or recipes that explain what it will sort.
- **Realistic numbers:** use thresholds and request amounts that reflect real
  gameplay (not arbitrary round placeholders with no link to the visible build).
- **Adversarial review by an independent strong model:** automated Lua build
  assertions (off-camera cheat checks, inserter targets, belt/fluid purity) are
  necessary but not sufficient — lighter models also miss subtle Factorio design
  flaws. After designing each screenshot blueprint, have an independent strong
  model (e.g., a separate review pass/subagent on a top-tier model such as
  Neon/`pro`) adversarially try to break it — looking for deadlocks, pointless
  filters, missing consumers, unrealistic numbers, weak visual storytelling, or
  accidental slop — *in addition* to automated checks before finalizing captures.

## 3. Match Framing to What the Mod Shows

- **Always capture in HiDPI (universal):** use native 200% hi-res rendering
  (`ui-scale-mode=pixels`, `custom-ui-scale=2.0`) and generous world
  zoom/resolution for both entity/build mods and GUI mods so sprites, Alt-mode
  icons, UI text, and thin pipes/wires stay sharp on modern displays.

What occupies the frame — and how much UI vs. factory to show — depends on what
the screenshot is trying to tell:

- **Entity / build mods** (e.g., `compact-fluid-handling`):
  - The build itself is the subject. Show the mod's entities working naturally
    inside real, readable builds (Alt-mode icons, clear pipe/belt routing,
    before/after or footprint contrast where helpful).
  - Keep the view full-contrast and clean; avoid unnecessary UI overlays,
    dimmed backgrounds, or decorative callouts that hide the build.
- **GUI / workflow mods** (e.g., `fewer-clicks`):
  - The goal is linking entities to their mod GUI. Full-screen vanilla entity
    windows waste space and shrink the mod UI.
  - Composite tight cutouts of the mod's panels and native tooltips over
    slightly dimmed factory context, keeping focused entities and immediate
    neighbors unobstructed.
  - Use a tall virtual output (`>= 1920` px height at 200% scale) so tall
    centered vanilla windows never clip panel title bars.
  - Hero collages can group 2–3 distinct panels whose focused entities read
    clearly in Alt-mode with vanilla windows omitted.
  - Size hollow callout rings to hug each focused entity's **periphery**
    (roughly `40–48 px` radius at `1.65–2.0×` zoom by `1×1` vs `1×2`/`2×1`
    footprint), and terminate guide lines strictly at the **circle perimeter**
    (never crossing into the entity center).
  - Give small corner/overlay badges a contrasting framed backing so they stay
    legible on matching-color item icons or gray UI chrome.
- **Persist per-shot intent:** record each mod's specific shot stories, pill
  policy, and build invariants in its capture-script docstring so future
  sessions do not regress the design.

## 4. Labels, Captions & Typography — No LLM-ese (Universal)

- **Minimal pill labels:** add a pill only when multiple entities or distinct
  contexts are tiled in one frame and aren't obvious from the image alone.
  - Use **1–2 plain words** naming *what to look at* (e.g., `Pump`, `Splitter`,
    `Inserter`, `Requester chest`, `Packed items`), never verbose prose or
    em-dash summaries.
  - Omit pills on single-scene or self-titled shots; move descriptions into
    README alt text and/or a short italic caption right below the image.
- **X-height optical centering (when drawing pills):** measure vertical metrics
  against a fixed x-height reference (`"wau"`) rather than per-string
  `textbbox(label)`. That keeps every pill the same height with strictly equal
  space above and below `w`/`a`/`u`, unaffected by ascenders (`l`, `d`) or
  descenders (`g`, `p`).

## 5. High-Res Visual QA Checklist

Inspect every regenerated PNG at high resolution (`MediaResolution: "high"`)
before finishing:

**Universal**
- [ ] Captured in HiDPI (native 200% scale / generous world zoom), sharp and
      free of blur or aliasing.
- [ ] No visible cheat entities, dead/floating inserters, mixed fluids, or
      senseless belts.
- [ ] Passed both automated build assertions and an adversarial review by an
      independent strong model.
- [ ] Framing matches the screenshot's goal (build-first for entity mods;
      entity-linked UI for GUI mods).
- [ ] Pills (where present) are short, uniform in height, and optically centered
      on x-height; redundant pills are omitted.
- [ ] Icons, text, numbers, and overlays are crisp with no clipping or overlap.
- [ ] README alt text and captions match the actual shots and expose no private
      save names.

**When showing mod UI / callouts**
- [ ] Every panel has its complete, unclipped title bar (no top-mask cutoffs).
- [ ] Focused entities and their immediate connected context are unobstructed.
- [ ] Callout rings frame entity peripheries cleanly and guide lines stop at
      the ring edge.
- [ ] Corner badges and mouse/lock icons remain legible over their backgrounds.
