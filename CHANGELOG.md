# Changelog

All notable changes to RC Column Checker. Versions follow a semantic-ish scheme while
the tool is in beta: the **minor** number moves when a release changes what is computed
or how the input is shaped, the **patch** number for fixes and cosmetics.

The project `.json` save format carries its own independent version (currently `1`).

---

## [0.6.1] — 2026-12-01

### Fixed

- **Joint confinement with an overhanging transverse beam** (15.5.2.5). With `offset_mm`
  given, the three-quarters checks used the whole beam width, even the part beyond the
  column face. They now use only the covered width. The old result was unconservative.

## [0.6.0] — 2026-11-30

Clauses checked against the text of ACI 318M-25. **Existing results change.** Joint
shear changes for every column, square ones included, and it was unconservative: the
joint ratio of the bundled SMF example goes from 0.29 to 0.48.

### Fixed

- **Joint depth and width were swapped** (15.5.2.2). The X joint used `b` as its depth,
  while flexure, column shear, SCWB and joint confinement use `h` for bending about x.
  Square columns hid it. On a rectangular column one direction could get an Aj larger
  than the column itself, which R15.5.2.2 rules out. The 18.8.2.3 depth check used the
  same wrong dimension.
- **A beam flush with the column face was ignored if the opposite beam was not.**
  `x_mm = 0` was read as "not given". Each beam now has its own effective width, from
  its own `bw` and position, and the smaller width governs. The demand always includes
  both beams, because they load the joint at the same time.
- **Joint column shear was overstated**, and it is subtracted from the demand. It is now
  sum(M)/H, from the same beam moments and sway direction as the beam tension (18.8.4.1),
  with H the mean height of the stories above and below. The result no longer depends
  on the load case.
- **Opposite beams were made to hog at the same time.** Beam Mpr (column shear) and Mn
  (SCWB) now add hogging on one side and sagging on the other, for the worse sway
  direction (R18.7.6.1.1, 18.7.3.2). This lowers Ve and raises the SCWB ratio, which is
  why the slab steel below matters.
- **Ach and bc go to the outside of the hoops**, not to their centerline (Ch. 2). The old
  core was too small, which inflated expression (a) of Table 18.7.5.4 and could fail
  columns that comply.
- **Crossties may be smaller than the hoops** (18.7.5.2(c)). The check required the
  opposite; it now applies the 25.7.2.2 minimum size.
- Help texts and diagrams that had the axes reversed. X beams run parallel to `h`, and
  Vux acts along `h`, in the plane of Mux.

### Added

- Optional beam-slot inputs:
  - `offset_mm`: signed distance from the column centerline to the beam axis. It replaces
    `x_mm`, and with an offset on both sides the checker detects opposite beams that do
    not line up. Beams that do not overlap in plan are checked in their own strips and
    both together, as discontinuous beams, because their bars cannot run straight through.
  - `slab_As_mm2`: developed slab steel within the effective flange width, counted in
    sum(Mnb) (18.7.3.2).
- Optional column inputs: `story_height_mm`, `top_other_story_height_mm`,
  `bottom_other_story_height_mm`, and `beam_moment_share_top` / `beam_moment_share_bottom`.
  The shares are the part of the beam Mpr this column takes, from analysis
  (R18.7.6.1.1). They default to 1.0, an upper bound, and do not affect the joint.
  In every optional input a blank means "not given" and 0 is a real value, so files
  saved by earlier versions still load.
- New checks: joint depth against half the beam depth (18.8.2.3(c)), and the minimum hoop
  size for SMF and gravity columns (25.7.2.2).
- New warnings: opposite beams with different widths or positions, beams that do not line
  up, slab steel not given, and columns whose load cases have no moment or shear.
- `tests/test_joint_shear.py`: hand-checked cases on a 500 x 1200 column, so an axis
  mix-up can no longer pass unnoticed.

---

## [0.5.0] — 2026-08-11

### Fixed

- **`rho_s` counted two tie legs too many per direction.** `_clean_support_lines` seeds
  the support-line list with the two hoop edge lines so that corner bars register as
  laterally supported, and `rho_s` was counting that list. But a hoop corner and the
  corner bar it holds are the same leg, so every face was billed twice for its two
  corners. `rho_s` now counts one leg per laterally supported bar, which is the ACI
  18.7.5.4 definition of Ash.

  **This changes existing results and is not conservative in the old direction**: with
  8 bars on a face the ratio was computed with 10 legs, overstating `rho_s` by 25 %.
  Confinement that previously reported a comfortable margin can now come out short.
  `geometry_utils.compute_geometry` also returns `n_legs_x_eff` / `n_legs_y_eff` so the
  count used is visible.
- The SMF example project `inputs-tests/smf_interior_column.json` needed a Ø14 tie
  instead of Ø12 to keep passing under the corrected count.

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
