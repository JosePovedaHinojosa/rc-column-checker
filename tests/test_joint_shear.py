"""
Joint shear, column shear and SCWB on a NON-square column (500 x 1200).

Square columns hide axis mix-ups: with b = h, a joint that swaps the two dimensions
still gets the right Aj.  Every test here uses b = 500, h = 1200 and hand-computed
values, so a swap changes the answer.

Conventions: axis x = bending about x, section depth h.  The beams on the X faces run
parallel to h (1200) and those on the Y faces run parallel to b (500).
"""
import math

import pytest

from geometry_utils import compute_geometry
from aci_transverse_checks import required_transverse_ratio, transverse_checks
from section_capacity import (
    beam_overlap_mm,
    column_strengths_at_Pu,
    compute_beam_actions,
    effective_joint_width,
    joint_capacity_static,
    joint_column_height_m,
    joint_dimensions,
    joint_shear_demand_case,
    joint_shear_checks,
    probable_shear_for_column,
    strong_column_weak_beam,
)

FC = 39.2
FY = 412.0
A25 = math.pi * 25.0 ** 2 / 4.0


def beam(row, slot, n_top=8, n_bot=4, bw=450.0, h=750.0, **extra):
    """Put a one-layer D25 beam on a slot such as 'top_y_side1'."""
    p = f'beam_{slot}'
    row.update({
        f'{p}_section_id': 'B', f'{p}_bw_mm': bw, f'{p}_h_mm': h, f'{p}_cover_mm': 40.0,
        f'{p}_fc_MPa': FC, f'{p}_fy_long_MPa': FY, f'{p}_fy_trans_MPa': FY,
        f'{p}_n_bars_top': n_top, f'{p}_db_top_mm': 25.0,
        f'{p}_n_bars_bot': n_bot, f'{p}_db_bot_mm': 25.0,
        f'{p}_stirrup_db_mm': 10.0, f'{p}_ln_mm': 7500.0, f'{p}_wu_kN_per_m': 0.0,
        f'{p}_x_mm': 0.0, f'{p}_ext_mm': 0.0, f'{p}_continuous': False,
    })
    for key, value in extra.items():
        row[f'{p}_{key}'] = value
    return row


def column(**over):
    row = {
        'column_id': 'C', 'frame_type': 'SMF', 'b_mm': 500.0, 'h_mm': 1200.0, 'cover_mm': 40.0,
        'fc_MPa': FC, 'fy_long_MPa': FY, 'fy_trans_MPa': FY, 'bar_db_mm': 25.0, 'tie_db_mm': 12.0,
        'crosstie_db_mm': 12.0, 'n_bars_x_top': 5, 'n_bars_x_bottom': 5, 'n_bars_y_left': 7,
        'n_bars_y_right': 7, 'tie_spacing_lo_mm': 80.0, 'tie_spacing_outside_lo_mm': 80.0,
        'tie_type': 'rectilinear', 'hook_angle_deg': 135.0, 'crosstie_alt_anchorage': True,
        'spiral_provided': False, 'support_lines_top_mm': '', 'support_lines_bottom_mm': '',
        'support_lines_left_mm': '', 'support_lines_right_mm': '',
        'joint_top': True, 'joint_bottom': True, 'clear_height_mm': 2820.0, 'lu_mm': 2820.0,
        'Pu_kN': 1000.0, 'Vux_kN': 0.0, 'Vuy_kN': 0.0,
    }
    row.update(over)
    return row


def moments(n_top=8, n_bot=4, bw=450.0, h=750.0, factor=1.25):
    """Hand rectangular-block strengths (kN, kN·m) for the beam above: T-, T+, M-, M+."""
    d = h - (40.0 + 10.0 + 12.5)
    out = []
    for n in (n_top, n_bot):
        T = factor * FY * n * A25
        a = T / (0.85 * FC * bw)
        out.append((T / 1e3, T * (d - a / 2.0) / 1e6))
    return out[0][0], out[1][0], out[0][1], out[1][1]


class TestJointDimensions:
    def test_joint_depth_is_parallel_to_the_beams_of_that_axis(self):
        # (h_joint, c_t)
        assert joint_dimensions(column(), 'x') == (1200.0, 500.0)
        assert joint_dimensions(column(), 'y') == (500.0, 1200.0)

    def test_joint_depth_matches_the_flexural_depth_of_the_same_axis(self):
        # Bending about x uses the 1200 mm depth, so it is far stronger than about y.
        row = column()
        geom = compute_geometry(row)
        Mx = column_strengths_at_Pu(row, geom, 'x')['Mnc_kNm']
        My = column_strengths_at_Pu(row, geom, 'y')['Mnc_kNm']
        assert Mx > 2.0 * My
        assert joint_dimensions(row, 'x')[0] > joint_dimensions(row, 'y')[0]


class TestEffectiveWidth:
    @pytest.mark.parametrize('bw, h_joint, c_t, edge, expected', [
        (450.0, 500.0, 1200.0, 375.0, 950.0),     # centered: bw + h governs
        (450.0, 500.0, 1200.0, 0.0, 450.0),       # flush: bw + 2*0
        (450.0, 500.0, 1200.0, 50.0, 550.0),      # 50 mm from the face
        (450.0, 1200.0, 500.0, 25.0, 500.0),      # long direction: full column width
        (500.0, 1200.0, 500.0, 0.0, 500.0),       # beam as wide as the column
        (600.0, 1200.0, 500.0, -50.0, 500.0),     # wider beam: overall column width
        (450.0, 500.0, 1200.0, -75.0, 300.0),     # overhangs 75 mm: 2 x (225 - 75)
        (450.0, 500.0, 1200.0, -300.0, 0.0),      # beam axis outside the column
    ])
    def test_width(self, bw, h_joint, c_t, edge, expected):
        assert effective_joint_width(bw, h_joint, c_t, edge) == pytest.approx(expected)

    def test_aj_never_exceeds_the_column_area(self):
        # ACI R15.5.2.2.  Swapping b and h used to give 1200 x 1200 here.
        row = column()
        for slot in ('top_x_side1', 'top_x_side2', 'top_y_side1', 'top_y_side2'):
            beam(row, slot, x_mm=375.0 if '_y_' in slot else 25.0)
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_x_Aj_mm2'] == pytest.approx(1200.0 * 500.0)
        assert static['joint_top_y_Aj_mm2'] == pytest.approx(500.0 * 950.0)
        for axis in 'xy':
            assert static[f'joint_top_{axis}_Aj_mm2'] <= 500.0 * 1200.0


class TestOppositeBeams:
    def test_flush_beam_is_not_ignored_when_the_other_one_is_centered(self):
        # x = 0 is a position.  It used to be dropped as "not given", so the
        # centered beam's 950 mm governed instead of the flush beam's 450 mm.
        row = column()
        beam(row, 'top_y_side1', x_mm=0.0)
        beam(row, 'top_y_side2', x_mm=375.0)
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_y_eff_width_mm'] == pytest.approx(450.0)
        assert static['joint_top_y_eff_width_max_mm'] == pytest.approx(950.0)
        assert static['joint_top_y_mixed_width']

    def test_each_beam_keeps_its_own_width_and_position(self):
        # Narrow beam flush (400) and wide beam centered (500 + 500): never 500 + 2*0.
        row = column()
        beam(row, 'top_y_side1', bw=400.0, x_mm=0.0)
        beam(row, 'top_y_side2', bw=500.0, x_mm=350.0)
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_y_eff_width_mm'] == pytest.approx(400.0)

    def test_both_beams_stay_in_the_demand(self):
        # Dropping one beam would lose its share of the joint shear.
        row = column(story_height_mm=3570.0)
        beam(row, 'top_y_side1', x_mm=0.0)
        beam(row, 'top_y_side2', x_mm=375.0)
        Tn, Tp, Mn, Mp = moments()
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_y_T_kN'] == pytest.approx(Tn + Tp, rel=1e-6)
        assert static['joint_top_y_Vu_kN'] == pytest.approx(Tn + Tp - (Mn + Mp) / 3.57, rel=1e-6)

    def test_offset_gives_the_same_width_as_the_equivalent_x(self):
        a, b = column(), column()
        beam(a, 'top_y_side1', x_mm=50.0)
        beam(b, 'top_y_side1', offset_mm=-325.0)       # 600 - 325 - 225 = 50 mm to the face
        wa = joint_capacity_static(a, compute_beam_actions(a))['joint_top_y_eff_width_mm']
        wb = joint_capacity_static(b, compute_beam_actions(b))['joint_top_y_eff_width_mm']
        assert wa == wb == pytest.approx(550.0)

    def test_offset_zero_means_centered(self):
        row = column()
        beam(row, 'top_y_side1', x_mm=0.0, offset_mm=0.0)
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_y_eff_width_mm'] == pytest.approx(950.0)

    @pytest.mark.parametrize('off1, off2, overlap', [(0.0, 0.0, 450.0), (0.0, 300.0, 150.0),
                                                     (375.0, -125.0, -50.0)])
    def test_plan_overlap(self, off1, off2, overlap):
        sides = [{'interval': (o - 225.0, o + 225.0)} for o in (off1, off2)]
        assert beam_overlap_mm(sides) == pytest.approx(overlap)

    def test_overlap_is_unknown_without_both_offsets(self):
        assert beam_overlap_mm([{'interval': None}, {'interval': (0.0, 1.0)}]) is None

    def test_beams_without_overlap_are_checked_in_their_own_strips_and_together(self):
        # One beam flush with the +y edge (offset 375), the other at -125: 50 mm gap.
        row = column(story_height_mm=3570.0)
        beam(row, 'top_y_side1', offset_mm=375.0)
        beam(row, 'top_y_side2', offset_mm=-125.0)
        ba = compute_beam_actions(row)
        Tn, Tp, Mn, Mp = moments()
        checks = {c['label']: c for c in joint_shear_checks(row, ba, 'top', 'y')}
        assert set(checks) == {'both beams, combined width', 'side1 alone', 'side2 alone'}

        both = checks['both beams, combined width']
        assert both['width_mm'] == pytest.approx(1200.0)              # 450 + 950, capped at c_t
        assert both['Vu_kN'] == pytest.approx(Tn + Tp - (Mn + Mp) / 3.57, rel=1e-6)

        flush = checks['side1 alone']
        assert flush['width_mm'] == pytest.approx(450.0)
        assert flush['Vu_kN'] == pytest.approx(Tn - Mn / 3.57, rel=1e-6)
        # Bars cannot run straight through: "Other" beam row, not confined -> 1.0
        assert flush['coeff'] == both['coeff'] == pytest.approx(1.0)
        assert flush['Vn_kN'] == pytest.approx(1.0 * math.sqrt(FC) * 500.0 * 450.0 / 1e3)

        static = joint_capacity_static(row, ba)
        assert static['joint_top_y_separate_beams']
        assert static['joint_top_y_check_label'] == 'side1 alone'

    def test_governing_demand_matches_the_governing_capacity(self):
        row = column(story_height_mm=3570.0)
        beam(row, 'top_y_side1', offset_mm=375.0)
        beam(row, 'top_y_side2', offset_mm=-125.0)
        ba = compute_beam_actions(row)
        static = joint_capacity_static(row, ba)
        case = joint_shear_demand_case(row, ba, static)
        worst = max(c['demand_over_Vn'] for c in joint_shear_checks(row, ba, 'top', 'y'))
        assert case['joint_top_y_Vu_kN'] / static['joint_top_y_Vn_kN'] == pytest.approx(worst)


class TestJointColumnShear:
    def test_default_story_height_is_clear_height_plus_beam(self):
        row = beam(column(), 'top_y_side1')
        assert joint_column_height_m(row, compute_beam_actions(row), 'top') == pytest.approx(3.57)

    def test_mean_of_both_stories_when_the_column_continues(self):
        row = beam(column(story_height_mm=3570.0, top_other_story_height_mm=3910.0), 'top_y_side1')
        assert joint_column_height_m(row, compute_beam_actions(row), 'top') == pytest.approx(3.74)

    def test_own_story_height_where_the_column_stops(self):
        row = beam(column(story_height_mm=3570.0, joint_top=False), 'top_y_side1')
        assert joint_column_height_m(row, compute_beam_actions(row), 'top') == pytest.approx(3.57)

    def test_joint_shear_does_not_depend_on_the_column_axial_force(self):
        results = []
        for pu in (0.0, 5000.0):
            row = column(Pu_kN=pu)
            beam(row, 'top_y_side1')
            beam(row, 'top_y_side2')
            ba = compute_beam_actions(row)
            results.append(joint_shear_demand_case(row, ba, joint_capacity_static(row, ba))['joint_top_y_Vu_kN'])
        assert results[0] == results[1]

    def test_nonspecial_frames_use_fy_and_nominal_moments(self):
        row = column(frame_type='IMF', story_height_mm=3570.0)
        beam(row, 'top_y_side1')
        beam(row, 'top_y_side2')
        Tn, Tp, Mn, Mp = moments(factor=1.0)
        static = joint_capacity_static(row, compute_beam_actions(row))
        assert static['joint_top_y_Vu_kN'] == pytest.approx(Tn + Tp - (Mn + Mp) / 3.57, rel=1e-6)


class TestSwayConsistentMoments:
    def test_opposite_beams_hog_and_sag_never_hog_twice(self):
        row = column()
        beam(row, 'top_y_side1')
        beam(row, 'top_y_side2')
        _, _, Mn, Mp = moments()
        ba = compute_beam_actions(row)
        assert ba['beam_top_y_joint_Mpr_kNm'] == pytest.approx(Mn + Mp, rel=1e-6)
        assert ba['beam_top_y_joint_Mpr_kNm'] < 2.0 * Mn

    def test_the_worse_sway_direction_is_used(self):
        row = column()
        beam(row, 'top_y_side1', n_top=8, n_bot=4)
        beam(row, 'top_y_side2', n_top=6, n_bot=5)
        _, _, Mn1, Mp1 = moments(8, 4)
        _, _, Mn2, Mp2 = moments(6, 5)
        ba = compute_beam_actions(row)
        assert ba['beam_top_y_joint_Mpr_kNm'] == pytest.approx(max(Mn1 + Mp2, Mp1 + Mn2), rel=1e-6)

    def test_column_shear_share_defaults_to_one_and_scales_the_beam_limit(self):
        def limit(**over):
            row = column(**over)
            beam(row, 'top_y_side1')
            beam(row, 'top_y_side2')
            geom = compute_geometry(row)
            cols = [column_strengths_at_Pu(row, geom, a) for a in 'xy']
            return probable_shear_for_column(row, compute_beam_actions(row), *cols)['beam_joint_top_y_limit_kNm']
        assert limit(beam_moment_share_top=0.5) == pytest.approx(0.5 * limit())

    @pytest.mark.parametrize('share', [0.0, -0.5, 1.5])
    def test_share_outside_zero_to_one_is_rejected(self, share):
        row = beam(column(beam_moment_share_top=share), 'top_y_side1')
        geom = compute_geometry(row)
        cols = [column_strengths_at_Pu(row, geom, a) for a in 'xy']
        with pytest.raises(ValueError, match='beam_moment_share_top'):
            probable_shear_for_column(row, compute_beam_actions(row), *cols)


class TestScwbSlab:
    def _ratio(self, **slot):
        row = column()
        beam(row, 'top_y_side1', **slot)
        beam(row, 'top_y_side2', **slot)
        for joint in ('top', 'bottom'):
            for axis in 'xy':
                row[f'other_col_{joint}_{axis}_Mnc_kNm'] = 'same'
        geom = compute_geometry(row)
        cols = [column_strengths_at_Pu(row, geom, a) for a in 'xy']
        ba = compute_beam_actions(row)
        return strong_column_weak_beam(row, ba, *cols), ba

    def test_without_slab_uses_hogging_plus_sagging(self):
        scwb, _ = self._ratio()
        _, _, Mn, Mp = moments(factor=1.0)
        assert scwb['scwb_top_y_sum_mnb_kNm'] == pytest.approx(Mn + Mp, rel=1e-6)

    def test_slab_steel_raises_only_the_hogging_side(self):
        scwb, _ = self._ratio(slab_As_mm2=1000.0)
        T = FY * (8 * A25 + 1000.0)
        d = 750.0 - 62.5
        Mn_slab = T * (d - T / (0.85 * FC * 450.0) / 2.0) / 1e6
        _, _, _, Mp = moments(factor=1.0)
        assert scwb['scwb_top_y_sum_mnb_kNm'] == pytest.approx(Mn_slab + Mp, rel=1e-6)

    def test_zero_is_a_declared_value_and_blank_is_not(self):
        assert self._ratio(slab_As_mm2=0.0)[1]['beam_top_y_slab_As_given']
        assert not self._ratio()[1]['beam_top_y_slab_As_given']


class TestConfinementCoreAndTies:
    def test_expression_b_governs_a_500x1200_column(self):
        # Ag/Ach = 600000 / (420 x 1120) = 1.2755, so (a) = 0.3 x 0.2755 = 0.083 f'c/fyt
        # is below (b) = 0.09 f'c/fyt.
        # Centerline dimensions (408 x 1108) made (a) govern instead.
        row = column()
        geom = compute_geometry(row)
        assert geom['Ach_mm2'] == pytest.approx(420.0 * 1120.0)
        assert required_transverse_ratio(row, geom) == pytest.approx(0.09 * FC / FY)

    def _status(self, name, **over):
        row = column(**over)
        checks, _ = transverse_checks({**row, 'load_case': 'ALL'}, compute_geometry(row))
        return next(c['status'] for c in checks if c['check_name'] == name)

    def test_crossties_may_be_smaller_than_the_hoops(self):
        # ACI 18.7.5.2(c)
        assert self._status('crosstie_diameter', tie_db_mm=12.0, crosstie_db_mm=10.0) == 'OK'

    def test_crossties_below_the_25_7_2_2_minimum_fail(self):
        assert self._status('crosstie_diameter', tie_db_mm=12.0, crosstie_db_mm=8.0) == 'NG'

    def test_hoops_below_the_25_7_2_2_minimum_fail(self):
        assert self._status('tie_diameter', tie_db_mm=8.0) == 'NG'
        assert self._status('tie_diameter', tie_db_mm=10.0) == 'OK'


# ---------------------------------------------------------------------------
# Optional inputs and warnings through the whole pipeline (project JSON -> CLI)
# ---------------------------------------------------------------------------

def _project(**slots):
    """Bundled SMF example on a 500 x 1200 column, with the given extra Y-beam fields."""
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / 'inputs-tests' / 'smf_interior_column.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    sec, asm = data['column_sections'][0], data['assemblies'][0]
    sec.update(b_mm=500, h_mm=1200, n_bars_y_left=7, n_bars_y_right=7, n_legs_y=7)
    for slot, extra in slots.items():
        asm['beam_faces'][f'beam_{slot}'].update(extra)
    return data


def _run(data, tmp_path):
    import csv
    import json
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    project = tmp_path / 'project.json'
    project.write_text(json.dumps(data), encoding='utf-8')
    run = subprocess.run([sys.executable, str(root / 'main.py'), '--project', str(project),
                          '--outdir', str(tmp_path / 'out'), '--skip-pm', '--detailed-report-all'],
                         capture_output=True, text=True, cwd=str(root))
    assert run.returncode == 0, run.stderr
    assert 'failed' not in run.stdout
    with open(tmp_path / 'out' / 'column_checks.csv', newline='', encoding='utf-8') as f:
        return {r['check_name']: r for r in csv.DictReader(f)}


class TestOptionalInputsRoundTrip:
    def test_zero_survives_and_blank_stays_none(self, tmp_path):
        from io_utils import read_column_beam_csv, write_project_csvs
        data = _project(top_y_side1={'offset_mm': 0.0, 'slab_As_mm2': 0.0})
        data['assemblies'][0]['story_height_mm'] = 3570.0
        row = read_column_beam_csv(write_project_csvs(data, tmp_path)['column_beam'])['SMF-C1']
        assert row['beam_top_y_side1_offset_mm'] == 0.0
        assert row['beam_top_y_side1_slab_As_mm2'] == 0.0
        assert row['beam_top_y_side2_offset_mm'] is None
        assert row['story_height_mm'] == 3570.0
        assert row['beam_moment_share_top'] is None

    def test_files_without_the_new_columns_still_load(self, tmp_path):
        import csv
        from io_utils import OPTIONAL_INSTANCE_FIELDS, OPTIONAL_SLOT_FIELDS, read_column_beam_csv, write_project_csvs
        path = write_project_csvs(_project(), tmp_path)['column_beam']
        with open(path, newline='', encoding='utf-8') as f:
            rows = list(csv.DictReader(f))
        new = [k for k in rows[0] if k in OPTIONAL_INSTANCE_FIELDS or k.endswith(tuple(OPTIONAL_SLOT_FIELDS))]
        assert len(new) == len(OPTIONAL_INSTANCE_FIELDS) + 8 * len(OPTIONAL_SLOT_FIELDS)
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, [k for k in rows[0] if k not in new], extrasaction='ignore')
            w.writeheader()
            w.writerows(rows)
        assert read_column_beam_csv(path)['SMF-C1']['beam_top_y_side1_offset_mm'] is None


class TestPipelineWarnings:
    def test_mixed_positions_are_flagged(self, tmp_path):
        checks = _run(_project(top_y_side1={'x_mm': 0.0}, top_y_side2={'x_mm': 425.0}), tmp_path)
        assert checks['joint_top_y_mixed_beam_width']['status'] == 'WARNING'
        assert 'joint_top_x_mixed_beam_width' not in checks

    def test_beams_that_do_not_line_up_are_flagged(self, tmp_path):
        checks = _run(_project(top_y_side1={'offset_mm': 425.0}, top_y_side2={'offset_mm': 0.0}), tmp_path)
        assert checks['joint_top_y_beams_not_aligned']['status'] == 'WARNING'
        assert 'alone' in checks['joint_top_y_shear_ratio']['message']

    def test_partly_aligned_beams_are_flagged(self, tmp_path):
        checks = _run(_project(top_y_side1={'offset_mm': 100.0}, top_y_side2={'offset_mm': 0.0}), tmp_path)
        assert checks['joint_top_y_beams_partly_aligned']['status'] == 'WARNING'

    def test_missing_slab_steel_is_flagged_and_zero_is_not(self, tmp_path):
        checks = _run(_project(top_x_side1={'slab_As_mm2': 0.0}), tmp_path)
        assert 'scwb_top_x_slab_not_given' not in checks
        assert checks['scwb_top_y_slab_not_given']['status'] == 'WARNING'

    def test_load_cases_without_moment_or_shear_are_flagged(self, tmp_path):
        data = _project()
        for lc in data['assemblies'][0]['load_cases']:
            lc.update(Mux_kNm=0.0, Muy_kNm=0.0, Vux_kN=0.0, Vuy_kN=0.0)
        assert _run(data, tmp_path)['no_moment_or_shear_demands']['status'] == 'WARNING'


class TestTransverseBeamCoverage:
    """15.5.2.5(a) and (b): only the width that bears on the column face counts."""

    @staticmethod
    def confined(offset):
        # x-direction beams cover the 500 mm face and confine the y-direction joint
        row = column(joint_top=True)
        for side in ('side1', 'side2'):
            beam(row, f'top_y_{side}', bw=1000.0)
            beam(row, f'top_x_{side}', bw=450.0, offset_mm=offset)
        return joint_capacity_static(row, compute_beam_actions(row))['joint_top_y_confined']

    @pytest.mark.parametrize('offset, expected', [
        ('', True),         # not given: the full width, as before
        (25.0, True),       # flush, 450 mm covered
        (-100.0, True),     # 375 mm covered = 3/4 of 500
        (101.0, False),     # 374 mm covered
        (-101.0, False),
        (600.0, False),     # the beam misses the column
    ])
    def test_overhang_reduces_the_covered_width(self, offset, expected):
        assert self.confined(offset) is expected
