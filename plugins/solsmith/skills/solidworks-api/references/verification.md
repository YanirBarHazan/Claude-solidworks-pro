# Verify every part and assembly - never report success without numbers

Run these after each part, print the results, and stop on any failure:
1. `rebuild_errors()` empty and exactly one solid body (unless intended).
2. Bounding box equals the design to 0.001 mm; volume equals a hand calculation (exact for prismatic
   parts; numpy grid integration for curved profiles).
3. **Edit test**: change a global variable, rebuild, check the geometry moved as expected, restore.
4. `save()` = save, close, reopen, rebuild → zero errors (catches session-only artefacts).
5. In assemblies: `check_interference(asm, expected)` with an explicit list of *designed* overlaps
   (press fits, crush ribs, detent preload, a plug tip in its socket). Anything else is a bug —
   and an absent expected overlap is also a bug (e.g. a snap hook not in its groove).
   Sweep moving parts through every position (`comp.Transform2`, rebuild, check).
6. **Held by mates** (gate, 2026-11-19): `check_held(asm_doc)` after every assembly and sub-assembly - it raises
   when more than one component is Fixed or any component floats, in every sub-assembly file too. `place()` /
   `place_many()` insert components FIXED at their transform: mate them, then `fix_only` the skeleton, then the
   gate. Only when the user approved computed-transform placement (assemblies.md table: 700+ repeats on 2019)
   pass `fixed_ok="<reason>"` and say so in the report. `audit.py` exits 1 on the same condition.
7. **Mechanisms move, or they are not done** (2026-12-09: a planetary gearbox was shown as built while its planets
   cut into the ring and nothing could turn - every part was locked by plane mates and no gear mate existed):
   - every part that should move has only the mates that hold it on its path (concentric + one face for a gear or
     shaft), never plane / angle / distance mates that lock it; gears are coupled with `asmtools.mate_gear`;
   - `asm_check --interference --motion DRIVER:FOLLOWER=RATIO,...` (or `asmtools.motion_check`) turns the driver
     to 2+ angles: every follower turns by its ratio (`planetary_ratios` for a planetary train) and nothing
     interferes at any angle except the designed overlaps; a driver that turns alone (nothing follows) is
     retried from a part on the same line and the result's "note" says so - prefer a carrier / shaft as driver;
   - what was not run is reported as "not checked: ...", never folded into "done".
8. **Acceptance values are gates, not prints**: assert them in the script before `save` (volume within 1 % of the
   hand calculation, bbox, instance count). The ring above printed "diff % 13.3" and saved; nothing stopped it.
   A circular pattern gets `pb.pattern_circular(..., seed_delta=)`, which raises when instances fall outside the
   body; an axis gets `pb.axis(name, "z")`, which checks its direction.
9. Look at the pictures (`picture()`), and question what you see — the automatic checks once passed
   a leg joined to its wheel by a 1 mm sliver; only the side view showed it.

## Fully defined sketches (gate in `verify`, 2026-11-11)
`PartBuilder.verify` now fails when any sketch is not fully defined (`pb.open_sketches()` lists them; pass
`sketches=False` only for an imported / hand-made sketch you report to the user). An under-defined sketch is why a
model "explodes" when someone else changes a value. `scripts/audit.py` reports the same for any existing part.
