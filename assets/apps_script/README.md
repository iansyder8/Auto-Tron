# Apps Script templates

- `repoint_TEMPLATE.gs` — one-off when cloning last event's AI Input: swaps the
  IMPORTRANGE sources (Tournament_information, Coaching, Cooper), clears the
  old event's COI / Ref Unavailable rows and the Lock setting. DRY_RUN first.
- `allow_access_TEMPLATE.gs` — grants the IMPORTRANGE "Allow access" for each
  donor sheet without clicking through the UI.
- The **live-write** script is GENERATED per build by `build_all.py`
  (`<stem>_live_write.gs`); there is no hand template. Paste it over the
  "Appts" file of the director's Apps Script project (replace everything) and
  run `writeAll()`. `HELD_DAYS`/`DRY_RUN` are at the top.
- `example_water_write.gs` — what `scripts/gen_water_write.py` emits (Day 3,
  gold games excluded). Lives in its OWN file (WaterCarriers.gs).
- `example_fix_verify_day.gs` — what `scripts/gen_fix_verify.py` emits.
Grep for `<...>` placeholders before running anything.
