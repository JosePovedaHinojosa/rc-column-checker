"""
Unit tests for beam flexural reinforcement: layered effective depth and ACI minimums.

Values are verified against ACI 318-25 clauses cited inline.
"""

import math

import pytest

from aci_beam_checks import as_min_mm2, beam_face_summary, beam_section_summary
from constants import ACI_BEAM_RHO_MAX, ACI_LAYER_CLEAR_SPACING_MM
from section_capacity import beam_tension_geometry, steel_area_mm2


# ---------------------------------------------------------------------------
# beam_tension_geometry  —  ACI 25.2.2 layer spacing
# ---------------------------------------------------------------------------

class TestBeamTensionGeometry:
    def test_single_layer_depth_excludes_cover_stirrup_and_half_bar(self):
        # h=700, cover=40, stirrup=10, 4 D25 -> d = 700 - 40 - 10 - 12.5
        As, d = beam_tension_geometry(700.0, 40.0, 10.0, [(4, 25.0), (0, 0.0)])
        assert As == pytest.approx(4 * steel_area_mm2(25.0))
        assert d == pytest.approx(637.5)

    def test_second_layer_pulls_the_centroid_in(self):
        # Layer 1 at y=62.5, layer 2 one clear gap of max(25, 25)=25 further in:
        #   y2 = 62.5 + 12.5 + 25 + 12.5 = 112.5
        # centroid = (4*A*62.5 + 2*A*112.5) / 6A = 79.166...
        As, d = beam_tension_geometry(700.0, 40.0, 10.0, [(4, 25.0), (2, 25.0)])
        assert As == pytest.approx(6 * steel_area_mm2(25.0))
        assert d == pytest.approx(700.0 - (4 * 62.5 + 2 * 112.5) / 6.0)
        assert d < 637.5           # a second layer always reduces d

    def test_layer_gap_uses_bar_diameter_when_larger_than_25mm(self):
        # db=32 > 25, so the clear gap is 32 mm, not the 25 mm floor
        _, d_32 = beam_tension_geometry(700.0, 40.0, 10.0, [(2, 32.0), (2, 32.0)])
        y1 = 40.0 + 10.0 + 16.0
        y2 = y1 + 16.0 + max(ACI_LAYER_CLEAR_SPACING_MM, 32.0) + 16.0
        assert d_32 == pytest.approx(700.0 - (y1 + y2) / 2.0)

    def test_empty_second_layer_is_ignored(self):
        a = beam_tension_geometry(600.0, 40.0, 10.0, [(3, 20.0), (0, 20.0)])
        b = beam_tension_geometry(600.0, 40.0, 10.0, [(3, 20.0), (2, 0.0)])
        assert a == b == beam_tension_geometry(600.0, 40.0, 10.0, [(3, 20.0)])

    def test_no_steel_falls_back_to_h_minus_cover(self):
        As, d = beam_tension_geometry(600.0, 40.0, 10.0, [(0, 0.0), (0, 0.0)])
        assert As == 0.0
        assert d == pytest.approx(560.0)

    def test_degenerate_section_never_returns_negative_depth(self):
        _, d = beam_tension_geometry(50.0, 40.0, 10.0, [(2, 25.0), (0, 0.0)])
        assert d >= 0.0


# ---------------------------------------------------------------------------
# as_min_mm2  —  ACI 9.6.1.2
# ---------------------------------------------------------------------------

class TestAsMin:
    def test_sqrt_branch_governs_at_high_fc(self):
        # f'c=50 -> 0.25*sqrt(50)=1.7678 > 1.4
        bw, d, fc, fy = 400.0, 640.0, 50.0, 420.0
        expected = 0.25 * math.sqrt(fc) * bw * d / fy
        assert as_min_mm2(bw, d, fc, fy) == pytest.approx(expected)

    def test_flat_branch_governs_at_low_fc(self):
        # f'c=28 -> 0.25*sqrt(28)=1.3229 < 1.4
        bw, d, fc, fy = 300.0, 450.0, 28.0, 420.0
        expected = 1.4 * bw * d / fy
        assert as_min_mm2(bw, d, fc, fy) == pytest.approx(expected)

    def test_branches_cross_at_fc_31_36(self):
        # 0.25*sqrt(f'c) = 1.4  ->  f'c = 31.36 MPa
        bw, d, fy = 300.0, 500.0, 420.0
        assert as_min_mm2(bw, d, 31.36, fy) == pytest.approx(1.4 * bw * d / fy)

    def test_zero_geometry_returns_zero(self):
        assert as_min_mm2(0.0, 500.0, 28.0, 420.0) == 0.0
        assert as_min_mm2(300.0, 0.0, 28.0, 420.0) == 0.0
        assert as_min_mm2(300.0, 500.0, 28.0, 0.0) == 0.0


# ---------------------------------------------------------------------------
# beam_face_summary / beam_section_summary
# ---------------------------------------------------------------------------

class TestFaceSummary:
    def test_adequately_reinforced_face_passes(self):
        s = beam_face_summary(400.0, 700.0, 40.0, 10.0, 28.0, 420.0, [(4, 25.0), (0, 0.0)])
        assert s['ok_min']
        assert s['rho'] == pytest.approx(s['As_mm2'] / (400.0 * s['d_mm']))
        assert s['n_bars'] == 4

    def test_under_reinforced_face_fails(self):
        # 2 D12 in a 400x700 beam is far below As,min
        s = beam_face_summary(400.0, 700.0, 40.0, 10.0, 28.0, 420.0, [(2, 12.0), (0, 0.0)])
        assert not s['ok_min']
        assert s['As_mm2'] < s['As_min_mm2']

    def test_second_layer_raises_As_and_lowers_d(self):
        one = beam_face_summary(400.0, 700.0, 40.0, 10.0, 28.0, 420.0, [(4, 25.0), (0, 0.0)])
        two = beam_face_summary(400.0, 700.0, 40.0, 10.0, 28.0, 420.0, [(4, 25.0), (3, 25.0)])
        assert two['As_mm2'] > one['As_mm2']
        assert two['d_mm'] < one['d_mm']
        # A shallower d lowers the As,min demand too
        assert two['As_min_mm2'] < one['As_min_mm2']

    def test_heavily_reinforced_face_exceeds_rho_max(self):
        s = beam_face_summary(300.0, 500.0, 40.0, 10.0, 28.0, 420.0, [(6, 32.0), (6, 32.0)])
        assert s['rho'] > ACI_BEAM_RHO_MAX


class TestSectionSummary:
    def _section(self, **over):
        base = dict(beam_section_id='B1', bw_mm=400.0, h_mm=700.0, cover_mm=40.0,
                    fc_MPa=28.0, fy_long_MPa=420.0, fy_trans_MPa=420.0,
                    n_bars_top=4, db_top_mm=25.0, n_bars_bot=3, db_bot_mm=25.0,
                    stirrup_db_mm=10.0)
        base.update(over)
        return base

    def test_missing_layer2_keys_are_treated_as_absent(self):
        """A section saved before layered beams existed must still summarise."""
        s = beam_section_summary(self._section())
        assert s['top']['d_mm'] == pytest.approx(637.5)
        assert s['top']['As_mm2'] == pytest.approx(4 * steel_area_mm2(25.0))

    def test_layer2_is_picked_up_when_present(self):
        s = beam_section_summary(self._section(n_bars_top2=2, db_top2_mm=25.0))
        assert s['top']['As_mm2'] == pytest.approx(6 * steel_area_mm2(25.0))
        assert s['top']['d_mm'] < 637.5
        # bottom face untouched
        assert s['bottom']['d_mm'] == pytest.approx(637.5)

    def test_top_and_bottom_are_independent(self):
        s = beam_section_summary(self._section(n_bars_top=6, n_bars_bot=2, db_bot_mm=12.0))
        assert s['top']['ok_min']
        assert not s['bottom']['ok_min']
