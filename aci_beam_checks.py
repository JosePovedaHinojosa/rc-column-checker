"""
aci_beam_checks.py
==================
Flexural-reinforcement checks for the beams framing into a column.

The beam library only carries section data (no span, no continuity), so every check
here is one that ACI states at section level: the minimum and maximum flexural
reinforcement ratios and, for special moment frames, the positive/negative strength
balance at the joint face.

The same helpers back the live feedback panel in the Streamlit beam tab, so the GUI
and the solver can never disagree about what As,min is.
"""
from __future__ import annotations

import math
from typing import Dict, List

from constants import (
    ACI_BEAM_AS_MIN_FLAT_COEFF,
    ACI_BEAM_AS_MIN_SQRT_COEFF,
    ACI_BEAM_MIN_CONTINUOUS_BARS,
    ACI_BEAM_MPOS_OVER_MNEG,
    ACI_BEAM_RHO_MAX,
)
from frame_types import SMF, frame_class
from section_capacity import BEAM_PREFIXES, beam_tension_geometry

BEAM_SIDES = ['side1', 'side2']


def add_check(results, column_id, load_case, check_name, ok, provided, required, message, code_ref=''):
    results.append({
        'column_id': column_id,
        'load_case': load_case,
        'check_name': check_name,
        'status': 'OK' if ok else 'NG',
        'provided': provided,
        'required': required,
        'code_ref': code_ref,
        'message': message,
    })


def add_info(results, column_id, load_case, check_name, provided, message, code_ref=''):
    results.append({
        'column_id': column_id,
        'load_case': load_case,
        'check_name': check_name,
        'status': 'INFO',
        'provided': provided,
        'required': '-',
        'code_ref': code_ref,
        'message': message,
    })


def as_min_mm2(bw_mm: float, d_mm: float, fc_MPa: float, fy_MPa: float) -> float:
    """ACI 9.6.1.2 — As,min = max(0.25*sqrt(f'c)*bw*d/fy, 1.4*bw*d/fy)."""
    if bw_mm <= 0.0 or d_mm <= 0.0 or fy_MPa <= 0.0:
        return 0.0
    sqrt_branch = ACI_BEAM_AS_MIN_SQRT_COEFF * math.sqrt(max(fc_MPa, 0.0)) * bw_mm * d_mm / fy_MPa
    flat_branch = ACI_BEAM_AS_MIN_FLAT_COEFF * bw_mm * d_mm / fy_MPa
    return max(sqrt_branch, flat_branch)


def beam_face_summary(bw_mm: float, h_mm: float, cover_mm: float, stirrup_db_mm: float,
                      fc_MPa: float, fy_MPa: float,
                      layers: List[tuple[float, float]]) -> Dict[str, float]:
    """As, d, rho and the As,min demand for one face (top or bottom) of a beam.

    ``layers`` is ``[(n1, db1), (n2, db2)]`` measured outwards-in; a face with no
    second layer simply passes zeros for it.
    """
    as_prov, d = beam_tension_geometry(h_mm, cover_mm, stirrup_db_mm, layers)
    req = as_min_mm2(bw_mm, d, fc_MPa, fy_MPa)
    return {
        'As_mm2': as_prov,
        'd_mm': d,
        'As_min_mm2': req,
        'rho': as_prov / (bw_mm * d) if bw_mm > 0.0 and d > 0.0 else 0.0,
        'n_bars': sum(n for n, db in layers if n > 0.0 and db > 0.0),
        'ok_min': as_prov >= req - 1e-6,
    }


def beam_section_summary(bsec: Dict[str, object]) -> Dict[str, Dict[str, float]]:
    """Top/bottom summaries straight from a beam-section dict (GUI or CSV shape)."""
    bw = float(bsec.get('bw_mm', 0.0) or 0.0)
    h = float(bsec.get('h_mm', 0.0) or 0.0)
    cover = float(bsec.get('cover_mm', 0.0) or 0.0)
    stir = float(bsec.get('stirrup_db_mm', 0.0) or 0.0)
    fc = float(bsec.get('fc_MPa', 0.0) or 0.0)
    fy = float(bsec.get('fy_long_MPa', 0.0) or 0.0)

    def _layers(a: str, b: str, a2: str, b2: str):
        return [(float(bsec.get(a, 0.0) or 0.0), float(bsec.get(b, 0.0) or 0.0)),
                (float(bsec.get(a2, 0.0) or 0.0), float(bsec.get(b2, 0.0) or 0.0))]

    return {
        'top': beam_face_summary(bw, h, cover, stir, fc, fy,
                                 _layers('n_bars_top', 'db_top_mm', 'n_bars_top2', 'db_top2_mm')),
        'bottom': beam_face_summary(bw, h, cover, stir, fc, fy,
                                    _layers('n_bars_bot', 'db_bot_mm', 'n_bars_bot2', 'db_bot2_mm')),
    }


def _side_checks(results: List[Dict[str, object]], cid: str, load_case: str,
                 tag: str, side_data: Dict[str, object], is_smf: bool) -> None:
    """Emit the checks for one beam side already resolved by compute_beam_actions."""
    bw = float(side_data['bw_mm'])
    fc = float(side_data['fc_MPa'])
    fy = float(side_data['fy_long_MPa'])

    for face_name, as_key, d_key, n_key, n2_key in (
        ('top', 'As_top_mm2', 'd_top_mm', 'n_bars_top', 'n_bars_top2'),
        ('bot', 'As_bot_mm2', 'd_bot_mm', 'n_bars_bot', 'n_bars_bot2'),
    ):
        as_prov = float(side_data[as_key])
        d = float(side_data[d_key])
        req = as_min_mm2(bw, d, fc, fy)
        rho = as_prov / (bw * d) if bw > 0.0 and d > 0.0 else 0.0
        n_bars = float(side_data[n_key]) + float(side_data[n2_key])

        add_check(results, cid, load_case, f'{tag}_{face_name}_as_min',
                  as_prov >= req - 1e-6, round(as_prov, 1), f'>= {req:.1f} mm2',
                  f'Minimum flexural reinforcement on the {face_name} face '
                  f'(d = {d:.1f} mm from the tension-steel centroid).', 'ACI 9.6.1.2')
        add_check(results, cid, load_case, f'{tag}_{face_name}_rho_max',
                  rho <= ACI_BEAM_RHO_MAX, round(rho, 5), f'<= {ACI_BEAM_RHO_MAX}',
                  f'Maximum flexural reinforcement ratio on the {face_name} face.',
                  'ACI 18.6.3.1' if is_smf else 'ACI 18.6.3.1 (applied as project rule)')
        if is_smf:
            add_check(results, cid, load_case, f'{tag}_{face_name}_min_continuous_bars',
                      n_bars >= ACI_BEAM_MIN_CONTINUOUS_BARS, int(n_bars),
                      f'>= {ACI_BEAM_MIN_CONTINUOUS_BARS}',
                      f'At least two continuous bars along the {face_name} face.',
                      'ACI 18.6.3.1')

    if is_smf:
        mn_pos = float(side_data['Mn_pos_kNm'])
        mn_neg = float(side_data['Mn_neg_kNm'])
        req_pos = ACI_BEAM_MPOS_OVER_MNEG * mn_neg
        add_check(results, cid, load_case, f'{tag}_mpos_over_mneg',
                  mn_pos >= req_pos - 1e-6, round(mn_pos, 1), f'>= {req_pos:.1f} kNm',
                  'Positive moment strength at the joint face must be at least half the '
                  'negative moment strength at that face.', 'ACI 18.6.3.2')


def beam_checks(row: Dict[str, object], beam_actions: Dict[str, object]) -> List[Dict[str, object]]:
    """Flexural checks for every beam side actually framing into this column.

    Inactive faces are skipped entirely, so a column with two beams produces two
    blocks of checks rather than eight mostly-zero ones.
    """
    cid = str(row['column_id'])
    load_case = str(row.get('load_case', 'ALL'))
    is_smf = frame_class(row) == SMF
    results: List[Dict[str, object]] = []

    any_active = False
    for face in BEAM_PREFIXES:
        for side in BEAM_SIDES:
            prefix = f'{face}_{side}'
            if not beam_actions.get(f'{prefix}_active', False):
                continue
            any_active = True
            side_data = {k[len(prefix) + 1:]: v for k, v in beam_actions.items()
                         if k.startswith(f'{prefix}_')}
            _side_checks(results, cid, load_case, prefix, side_data, is_smf)

    if not any_active:
        add_info(results, cid, load_case, 'beam_flexure_no_beams', 'none',
                 'No beam frames into this column, so no beam flexural checks apply.',
                 'ACI 9.6.1.2 / 18.6.3')
    return results
