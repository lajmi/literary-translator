# Seed data

Global memory shared by all novels, loaded with `uv run engine seed`:

- `style_rules.csv`: global style rules (`position,rule_ar`).
- `phrasebook.csv`: global phrasebook (`phrase_en,phrase_ar,variants,notes`;
  variants separated by ` | `, e.g. `shrug | shrugs | shrugging`).

Files are UTF-8 (a BOM is fine) with a header row, the same format as
`engine phrasebook export --global`. `engine seed` skips a kind whose global
scope already has entries; use `--force` to import anyway (style rules are
then replaced, phrasebook entries added/updated by English phrase).
