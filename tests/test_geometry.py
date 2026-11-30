"""
Unit tests for geometry_utils.py.

The reference section is a 300x300 mm column with 40 mm cover, 10 mm ties,
and 20 mm longitudinal bars — simple enough to compute by hand.
"""

import math
import pytest

from geometry_utils import (
    compute_geometry,
    perimeter_bar_layout,
    parse_mm_list,
    steel_area_mm2,
    _bar_spacing_mm,
    _supported_gap_mm,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _row_300x300():
    """300x300 column with 4 bars per face (3 unique per side after corners)."""
    return {
        'b_mm': 300.0, 'h_mm': 300.0,
        'cover_mm': 40.0, 'tie_db_mm': 10.0, 'bar_db_mm': 20.0,
        'n_bars_x_top': 3, 'n_bars_x_bottom': 3,
        'n_bars_y_left': 3, 'n_bars_y_right': 3,
        'tie_spacing_lo_mm': 100.0,
        'support_lines_top_mm': '80;150;220',
        'support_lines_bottom_mm': '80;150;220',
        'support_lines_left_mm': '80;150;220',
        'support_lines_right_mm': '80;150;220',
    }


# ---------------------------------------------------------------------------
# parse_mm_list
# ---------------------------------------------------------------------------

class TestParseMmList:
    def test_semicolon_separator(self):
        assert parse_mm_list('10;20;30') == [10.0, 20.0, 30.0]

    def test_comma_separator(self):
        assert parse_mm_list('10,20,30') == [10.0, 20.0, 30.0]

    def test_empty_string(self):
        assert parse_mm_list('') == []

    def test_none_input(self):
        assert parse_mm_list(None) == []

    def test_single_value(self):
        assert parse_mm_list('150') == [150.0]


# ---------------------------------------------------------------------------
# _bar_spacing_mm
# ---------------------------------------------------------------------------

class TestBarSpacing:
    def test_evenly_spaced(self):
        # 3 bars at 0, 100, 200 -> max gap = 100
        assert _bar_spacing_mm([0.0, 100.0, 200.0]) == pytest.approx(100.0)

    def test_single_bar(self):
        assert _bar_spacing_mm([150.0]) == pytest.approx(0.0)

    def test_empty_list(self):
        assert _bar_spacing_mm([]) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# _supported_gap_mm
# ---------------------------------------------------------------------------

class TestSupportedGap:
    def test_all_bars_supported(self):
        # positions [0, 50, 100], all supported -> max gap between supports = 50
        assert _supported_gap_mm([0.0, 50.0, 100.0], [0, 1, 2]) == pytest.approx(50.0)

    def test_only_endpoints_supported(self):
        # positions [0, 50, 100], only 0 and 2 supported -> gap = 100
        assert _supported_gap_mm([0.0, 50.0, 100.0], [0, 2]) == pytest.approx(100.0)

    def test_single_support(self):
        # Single supported index -> falls back to max gap between consecutive bars
        # positions [0, 50, 100]: max consecutive gap = 50
        result = _supported_gap_mm([0.0, 50.0, 100.0], [1])
        assert result == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# perimeter_bar_layout
# ---------------------------------------------------------------------------

class TestPerimeterBarLayout:
    def test_corner_bars_not_duplicated(self):
        # 3+3+3+3 bars with shared corners -> 8 unique bars
        row = _row_300x300()
        bars, _ = perimeter_bar_layout(row)
        assert len(bars) == 8

    def test_bar_area(self):
        row = _row_300x300()
        bars, _ = perimeter_bar_layout(row)
        expected_As = math.pi * 20.0 ** 2 / 4.0
        for bar in bars:
            assert bar['As_mm2'] == pytest.approx(expected_As)

    def test_bar_offset_from_cover(self):
        # Bar centreline = cover + tie_db (full diameter) + bar_db/2
        # Cover is measured to the OUTER face of the hoop.
        # = 40 + 10 + 10 = 60 mm from outer edge
        row = _row_300x300()
        bars, _ = perimeter_bar_layout(row)
        expected_offset = 40.0 + 10.0 + 20.0 / 2.0
        top_bars = [b for b in bars if b['face'] == 'top']
        for bar in top_bars:
            assert bar['y_mm'] == pytest.approx(expected_offset)


# ---------------------------------------------------------------------------
# compute_geometry
# ---------------------------------------------------------------------------

class TestComputeGeometry:
    def test_gross_area(self):
        geom = compute_geometry(_row_300x300())
        assert geom['Ag_mm2'] == pytest.approx(300.0 * 300.0)

    def test_confined_core_area(self):
        # ACI 318-25 Ch. 2: Ach and bc go to the OUTSIDE edges of the hoops,
        # b - 2*cover = 300 - 2*40 = 220 (not to their centerline, 210)
        geom = compute_geometry(_row_300x300())
        assert geom['core_dim_x_mm'] == pytest.approx(220.0)
        assert geom['core_dim_y_mm'] == pytest.approx(220.0)
        assert geom['Ach_mm2'] == pytest.approx(220.0 * 220.0)

    def test_steel_area(self):
        # 8 unique bars, each 20mm diameter
        geom = compute_geometry(_row_300x300())
        expected_As = 8 * steel_area_mm2(20.0)
        assert geom['As_mm2'] == pytest.approx(expected_As, rel=1e-5)

    def test_rho_long_in_valid_range(self):
        geom = compute_geometry(_row_300x300())
        assert 0.01 <= geom['rho_long'] <= 0.08

    def test_hx_not_zero(self):
        geom = compute_geometry(_row_300x300())
        assert geom['hx_mm'] > 0.0

    def test_rho_s_positive(self):
        geom = compute_geometry(_row_300x300())
        assert geom['rho_s_x'] > 0.0
        assert geom['rho_s_y'] > 0.0


# ---------------------------------------------------------------------------
# rho_s leg count  —  Ash = one leg per laterally supported bar
# ---------------------------------------------------------------------------

class TestRhoSLegCount:
    """The hoop corner and the corner bar it holds are the same leg.

    `_clean_support_lines` seeds the list with the two hoop edges so corner bars
    register as supported; counting those lines in rho_s would bill each corner
    twice and overstate Ash by two legs per direction.
    """

    def _row(self, n_face=4, tie_db=12.0, s=100.0, b=600.0, h=600.0, cover=40.0, bar_db=25.0):
        from io_utils import bar_positions, support_lines_from_legs
        return {
            'b_mm': b, 'h_mm': h, 'cover_mm': cover,
            'fc_MPa': 35.0, 'fy_long_MPa': 420.0, 'fy_trans_MPa': 420.0,
            'n_bars_x_top': n_face, 'n_bars_x_bottom': n_face,
            'n_bars_y_left': n_face, 'n_bars_y_right': n_face,
            'bar_db_mm': bar_db, 'tie_db_mm': tie_db, 'crosstie_db_mm': tie_db,
            'tie_spacing_lo_mm': s, 'tie_spacing_outside_lo_mm': s,
            'support_lines_top_mm': support_lines_from_legs(n_face, n_face, b, cover, tie_db, bar_db),
            'support_lines_bottom_mm': support_lines_from_legs(n_face, n_face, b, cover, tie_db, bar_db),
            'support_lines_left_mm': support_lines_from_legs(n_face, n_face, h, cover, tie_db, bar_db),
            'support_lines_right_mm': support_lines_from_legs(n_face, n_face, h, cover, tie_db, bar_db),
        }

    def test_legs_equal_supported_bars_not_support_lines(self):
        from geometry_utils import compute_geometry
        g = compute_geometry(self._row(n_face=4))
        assert g['n_legs_x_eff'] == 4
        # the seeded hoop edges make the raw line list longer; rho_s must ignore them
        assert len(str(g['support_lines_top_mm']).split(';')) > g['n_legs_x_eff']

    def test_rho_s_matches_the_hand_calculation(self):
        import math
        from geometry_utils import compute_geometry
        row = self._row(n_face=4, tie_db=12.0, s=100.0)
        g = compute_geometry(row)
        a_tie = math.pi * 12.0 ** 2 / 4.0
        core = 600.0 - 2 * 40.0                  # to the outside of the hoops
        assert g['core_dim_x_mm'] == pytest.approx(core)
        assert g['rho_s_x'] == pytest.approx(a_tie * 4 / (100.0 * core))

    def test_rho_s_scales_linearly_with_leg_count(self):
        from geometry_utils import compute_geometry
        four = compute_geometry(self._row(n_face=4))
        six = compute_geometry(self._row(n_face=6))
        assert six['n_legs_x_eff'] == 6
        assert six['rho_s_x'] / four['rho_s_x'] == pytest.approx(6 / 4, rel=1e-6)

    def test_rho_s_scales_inversely_with_spacing(self):
        from geometry_utils import compute_geometry
        a = compute_geometry(self._row(s=100.0))
        b = compute_geometry(self._row(s=200.0))
        assert a['rho_s_x'] / b['rho_s_x'] == pytest.approx(2.0, rel=1e-6)
