# Changelog

All notable changes to RC Column Checker. Versions follow a semantic-ish scheme while
the tool is in beta: the **minor** number moves when a release changes what is computed
or how the input is shaped, the **patch** number for fixes and cosmetics.

The project `.json` save format carries its own independent version (currently `1`).

---

## [0.4.0] — 2026-08-11

### Added

- **Batch import of load combinations** (`load_import.py`). Upload a `.csv`, `.txt` or
  `.xlsx`, or paste a table copied from Excel, in the **📋 Load Cases** sub-tab. Two
  layouts are detected automatically:
  - the checker's own columns (`load_case`, `Pu_kN`, `Mux_kNm`, …);
  - a **raw ETABS** *Element Forces - Columns* export, applying `Pu = −P` and keeping each
    moment with the shear in its own plane — `(M3, V2) → (Mux, Vux)` and `(M2, V3) → (Muy, Vuy)`.

  Options for *replace* vs *append*, member-end stations only, and swapping which plane is
  called `x`. Duplicate rows in the export are dropped and case names are made unique.
- **Beam reinforcement in two layers** per face. Four optional beam-section fields
  (`n_bars_top2`, `db_top2_mm`, `n_bars_bot2`, `db_bot2_mm`); absent means a single layer.
- **ACI beam flexural checks** (`aci_beam_checks.py`), run for every beam side framing into
  the column: `as_min` (ACI 9.6.1.2), `rho_max` and `min_continuous_bars` (18.6.3.1), and
  `mpos_over_mneg` (18.6.3.2). A live panel in the Beam Sections tab shows As,min, ρ and
  `d` from the same helpers the solver uses, so the two cannot disagree.
- **Duplicate (⧉) and remove (🗑)** for column sections, beam sections and column
  instances. Duplicating an instance copies its beam faces and every load case.
- `--version` on the CLI; the release number now appears in the GUI footer and on both
  PDF report footers.

### Changed

- Load cases are edited in a **spreadsheet-style grid** instead of one expander per case,
  with the force diagram drawn for a single selected case. A project with ~5 900 load
  cases now renders in about 2 s; previously it would have drawn one matplotlib figure per
  case and stalled. This also removes roughly 53 000 per-case session-state keys.
- **Beam effective depth is now measured to the centroid of the tension steel** —
  `d = h − (cover + stirrup_db + …)` over all layers, with layers separated by
  `max(25 mm, db)` per ACI 25.2.2. Previously `d = h − cover`, which overstated `d` by
  about 3 % for a typical single-layer beam.

  **This changes existing results.** On a 5-column, 5 895-case project the beam
  `Mn`/`Mpr` dropped ~3.1 %, SCWB ratios improved ~3.2 % (a weaker beam makes the column
  relatively stronger) and joint shear ratios rose ~2.9 %. No check changed verdict.
- `openpyxl` added to `requirements.txt` (needed to read `.xlsx` imports on Streamlit Cloud).

### Fixed

- **Deleting an item from the middle of a list scrambled the values of the ones after it.**
  Widget keys are indexed, so when the list shifted the browser replayed the previous
  neighbour's value; three sections of 100 / 200 / 300 mm became 100 / 200 after deleting
  the middle one. Every add, duplicate and delete now re-seeds the widget keys.
- **Deleting a beam section broke the next run.** Beam faces kept pointing at the deleted
  `section_id` and `assemble_column_properties` raised `ValueError`; the affected faces are
  now released to `none`.
- Corrected the code edition referenced in `tests/test_aci_transverse.py` — ACI 318-22 does
  not exist; the clauses cited are ACI 318-25.

---

## [0.3.0] — 2026-07-20

- Theme-aware header logo (white artwork in dark mode, black in light mode) with a
  fallback to the colour logo when the themed assets are missing.
- Net-tension companion checks: `Vc = 0` shear, splice/development and uplift warnings.
- Expected-strength basis per ASCE 41 (f'ce = 1.5·f'c, fye = 1.25·fy, φ = 1.0) selectable
  per assembly, plus the ACI 22.4.2.1 axial cap 0.80·φ·Po.
- Optional `lu_mm` carried through project JSON assemblies.

## [0.2.0] — 2026-07-13

- IMF, OMF and gravity-column (18.14) check paths alongside SMF, with SMF and gravity
  corrected against an ACI 318-25 audit.
- Per-frame-type example projects under `inputs-tests/`, replacing the sample CSVs.

## [0.1.0] — 2026-06

- Streamlit GUI, ReportLab summary and detailed PDF reports, cross-section sketches.
- `constants.py` with every normative constant tied to its code clause, and the pytest
  suite.
- Initial CLI checker: P-M interaction, seismic shear, SCWB, joint shear and ASCE 41
  plastic rotations.
