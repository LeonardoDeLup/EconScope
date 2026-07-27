# Bundled datasets

Provenance of the static data files in this directory.

## `city_cost_data.json` — removed

This file previously held hand-estimated city cost indices. It was removed
because the figures were not measured data and could not be cited.

Cost-of-living comparisons are now computed at country level in
`econscope/price_levels.py` from World Bank International Comparison Program
indicators, which are published under CC BY 4.0 and can be cited and
redistributed. There is no bundled file to maintain; the data is fetched from
the World Bank API and cached.

## `economic_calendar.json`

144 scheduled economic events — data releases and central bank decisions —
with dates, issuing institution, importance and a short description.

Release schedules and the identity of the issuing institution are matters of
public fact. The descriptions were written for this project. Dates are
periodically refreshed by hand and may drift; verify against the issuing
institution before relying on them.
