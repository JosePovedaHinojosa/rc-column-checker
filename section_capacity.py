from __future__ import annotations

import math
from typing import Dict, List

from constants import (
    ACI_ALPHA1,
    ACI_BETA1_FC_PIVOT, ACI_BETA1_FC_STEP, ACI_BETA1_MAX, ACI_BETA1_MIN, ACI_BETA1_SLOPE,
    ACI_ECU,
    ACI_LAYER_CLEAR_SPACING_MM,
    ACI_ES_MPA,
    ACI_FYE_FACTOR,
    ACI_PHI_COMPRESSION, ACI_PHI_JOINT, ACI_PHI_JOINT_NONSMF, ACI_PHI_SHEAR, ACI_PHI_TENSION, ACI_PHI_TRANSITION_STRAIN,
    ACI_SCWB_FACTOR,
    ACI_VC_COEFF, ACI_VC_ZERO_AXIAL_DIVISOR,
)
from frame_types import IMF, OMF, SMF, frame_class

BEAM_PREFIXES = ['beam_top_x', 'beam_bottom_x', 'beam_top_y', 'beam_bottom_y']


def steel_area_mm2(db_mm: float) -> float:
    return math.pi * db_mm ** 2 / 4.0


def beam_tension_geometry(h_mm: float, cover_mm: float, stirrup_db_mm: float,
                          layers: List[tuple[float, float]]) -> tuple[float, float]:
    """Total tension steel and effective depth for a beam face armed in one or two layers.

    ``layers`` is ordered from the extreme fibre inwards as ``[(n_bars, db_mm), ...]``;
    entries with no bars or no diameter are ignored, so a single-layer face is just
    ``[(n, db), (0, 0)]``.

    The first layer sits at ``cover + stirrup_db + db1/2`` from the face.  Each further
    layer clears the previous one by ``max(25 mm, db_previous)`` per ACI 25.2.2.  The
    effective depth is measured to the centroid of all the tension bars, so a second
    layer correctly pulls ``d`` in.

    Returns ``(As_total_mm2, d_mm)``; ``d`` falls back to ``h - cover`` when there is no
    steel, which keeps callers from dividing by zero.
    """
    base = cover_mm + stirrup_db_mm
    as_total = 0.0
    moment = 0.0          # sum of As_i * y_i, measured from the tension face
    y_prev = 0.0
    db_prev = 0.0

    for n_bars, db in layers:
        if n_bars <= 0.0 or db <= 0.0:
            continue
        area = n_bars * steel_area_mm2(db)
        if as_total == 0.0:
            y = base + db / 2.0
        else:
            y = y_prev + db_prev / 2.0 + max(ACI_LAYER_CLEAR_SPACING_MM, db_prev) + db / 2.0
        as_total += area
        moment += area * y
        y_prev, db_prev = y, db

    if as_total <= 0.0:
        return 0.0, max(h_mm - cover_mm, 0.0)
    return as_total, max(h_mm - moment / as_total, 0.0)


def _opt_float(value: object) -> float | None:
    """None for a missing or blank optional input, otherwise its value (zero is a value)."""
    if value is None or str(value).strip().lower() in {'', 'none', 'nan'}:
        return None
    return float(value)


def is_expected_basis(row: Dict[str, object]) -> bool:
    """True when the column's demands come from nonlinear analysis and capacities
    should use ASCE 41 expected material strengths (fce, fye) with phi = 1.0."""
    return str(row.get('analysis_type', 'linear')).strip().lower().startswith('n')


def expected_strength_row(row: Dict[str, object]) -> Dict[str, object]:
    """Copy of the input row with materials scaled to expected strengths
    (ASCE 41 Table 10-1 factors, overridable per section via asce_*_factor)."""
    out = dict(row)
    out['fc_MPa'] = float(row['fc_MPa']) * float(row.get('asce_fce_factor', 1.50))
    out['fy_long_MPa'] = float(row['fy_long_MPa']) * float(row.get('asce_fye_factor', 1.25))
    out['fy_trans_MPa'] = float(row['fy_trans_MPa']) * float(row.get('asce_fyte_factor', 1.25))
    return out


def beta1(fc_mpa: float) -> float:
    if fc_mpa <= ACI_BETA1_FC_PIVOT:
        return ACI_BETA1_MAX
    val = ACI_BETA1_MAX - ACI_BETA1_SLOPE * ((fc_mpa - ACI_BETA1_FC_PIVOT) / ACI_BETA1_FC_STEP)
    return max(ACI_BETA1_MIN, min(ACI_BETA1_MAX, val))


def phi_from_tensile_strain(eps_t: float, fy_mpa: float) -> float:
    ey = fy_mpa / ACI_ES_MPA
    if eps_t <= ey:
        return ACI_PHI_COMPRESSION
    if eps_t >= ey + ACI_PHI_TRANSITION_STRAIN:
        return ACI_PHI_TENSION
    return ACI_PHI_COMPRESSION + (ACI_PHI_TENSION - ACI_PHI_COMPRESSION) * (eps_t - ey) / ACI_PHI_TRANSITION_STRAIN


def section_response(row: Dict[str, object], geom: Dict[str, object], axis: str, c_mm: float, fy_long_mpa: float, compression_face: str) -> Dict[str, float]:
    b = float(row['b_mm'])
    h = float(row['h_mm'])
    fc = float(row['fc_MPa'])
    bars = geom['bars']

    if axis == 'x':
        section_depth = h
        compression_width = b
        concrete_face_coord = 0.0 if compression_face == 'top' else h
        bar_coord_name = 'y_mm'
        centroid_coord = h / 2.0
        sign = 1.0 if compression_face == 'top' else -1.0
    else:
        section_depth = b
        compression_width = h
        concrete_face_coord = 0.0 if compression_face == 'left' else b
        bar_coord_name = 'x_mm'
        centroid_coord = b / 2.0
        sign = 1.0 if compression_face == 'left' else -1.0

    c_mm = max(min(c_mm, 10.0 * section_depth), 1e-6)
    a_mm = min(beta1(fc) * c_mm, section_depth)
    Cc_N = ACI_ALPHA1 * fc * compression_width * a_mm
    conc_coord = concrete_face_coord + sign * (a_mm / 2.0)

    Pn_N = Cc_N
    Mn_Nmm = Cc_N * (conc_coord - centroid_coord)
    max_tension_strain = 0.0

    for bar in bars:
        coord = float(bar[bar_coord_name])
        dist = sign * (coord - concrete_face_coord)
        eps = ACI_ECU * (1.0 - dist / c_mm)
        stress = max(min(ACI_ES_MPA * eps, fy_long_mpa), -fy_long_mpa)
        force = stress * float(bar['As_mm2'])
        Pn_N += force
        Mn_Nmm += force * (coord - centroid_coord)
        if eps < 0.0:
            max_tension_strain = max(max_tension_strain, -eps)

    phi = phi_from_tensile_strain(max_tension_strain, fy_long_mpa)
    return {
        'Pn_kN': Pn_N / 1e3,
        'Mn_kNm': abs(Mn_Nmm) / 1e6,
        'phiPn_kN': phi * Pn_N / 1e3,
        'phiMn_kNm': phi * abs(Mn_Nmm) / 1e6,
        'phi': phi,
        'eps_t': max_tension_strain,
        'c_mm': c_mm,
        'a_mm': a_mm,
    }


def interaction_points(row: Dict[str, object], geom: Dict[str, object], axis: str, fy_long_mpa: float, compression_face: str, npts: int = 180) -> List[Dict[str, float]]:
    section_depth = float(row['h_mm'] if axis == 'x' else row['b_mm'])
    c_values = [section_depth * (10 ** t) for t in [(-3.0 + i * (4.0 / (npts - 1))) for i in range(npts)]]
    pts = [section_response(row, geom, axis, c_mm=c, fy_long_mpa=fy_long_mpa, compression_face=compression_face) for c in c_values]
    pts.append(section_response(row, geom, axis, c_mm=100.0 * section_depth, fy_long_mpa=fy_long_mpa, compression_face=compression_face))
    return pts


def _interpolate_strength(points: List[Dict[str, float]], target_pu_kN: float, use_phi: bool) -> Dict[str, float]:
    p_key = 'phiPn_kN' if use_phi else 'Pn_kN'
    m_key = 'phiMn_kNm' if use_phi else 'Mn_kNm'
    pts = sorted(points, key=lambda p: p[p_key])

    if target_pu_kN <= pts[0][p_key]:
        best = pts[0]
        return {'P_kN': best[p_key], 'M_kNm': best[m_key], 'phi': best['phi'], 'eps_t': best['eps_t'], 'c_mm': best['c_mm']}
    if target_pu_kN >= pts[-1][p_key]:
        best = pts[-1]
        return {'P_kN': best[p_key], 'M_kNm': best[m_key], 'phi': best['phi'], 'eps_t': best['eps_t'], 'c_mm': best['c_mm']}

    for p1, p2 in zip(pts[:-1], pts[1:]):
        p_lo = p1[p_key]
        p_hi = p2[p_key]
        if p_lo <= target_pu_kN <= p_hi or p_hi <= target_pu_kN <= p_lo:
            denom = p_hi - p_lo
            ratio = 0.0 if abs(denom) < 1e-9 else (target_pu_kN - p_lo) / denom
            return {
                'P_kN': target_pu_kN,
                'M_kNm': p1[m_key] + ratio * (p2[m_key] - p1[m_key]),
                'phi': p1['phi'] + ratio * (p2['phi'] - p1['phi']),
                'eps_t': p1['eps_t'] + ratio * (p2['eps_t'] - p1['eps_t']),
                'c_mm': p1['c_mm'] + ratio * (p2['c_mm'] - p1['c_mm']),
            }

    best = min(pts, key=lambda p: abs(p[p_key] - target_pu_kN))
    return {'P_kN': best[p_key], 'M_kNm': best[m_key], 'phi': best['phi'], 'eps_t': best['eps_t'], 'c_mm': best['c_mm']}


def pure_axial_capacity(row: Dict[str, object], geom: Dict[str, object]) -> Dict[str, float]:
    fc = float(row['fc_MPa'])
    fy = float(row['fy_long_MPa'])
    Ag = float(geom['Ag_mm2'])
    As = float(geom['As_mm2'])
    Pn0_N = ACI_ALPHA1 * fc * (Ag - As) + fy * As
    phi = ACI_PHI_COMPRESSION
    return {'Pn0_kN': Pn0_N / 1e3, 'phiPn0_kN': phi * Pn0_N / 1e3, 'phi_axial': phi}


def pure_flexure_capacity(row: Dict[str, object], geom: Dict[str, object], axis: str) -> Dict[str, float]:
    fy = float(row['fy_long_MPa'])
    face1, face2 = ('top', 'bottom') if axis == 'x' else ('left', 'right')
    pts_pos = interaction_points(row, geom, axis, fy_long_mpa=fy, compression_face=face1)
    pts_neg = interaction_points(row, geom, axis, fy_long_mpa=fy, compression_face=face2)
    pts_prob_pos = interaction_points(row, geom, axis, fy_long_mpa=ACI_FYE_FACTOR * fy, compression_face=face1)
    pts_prob_neg = interaction_points(row, geom, axis, fy_long_mpa=ACI_FYE_FACTOR * fy, compression_face=face2)
    nominal_pos = _interpolate_strength(pts_pos, 0.0, use_phi=False)
    nominal_neg = _interpolate_strength(pts_neg, 0.0, use_phi=False)
    design_pos = _interpolate_strength(pts_pos, 0.0, use_phi=True)
    design_neg = _interpolate_strength(pts_neg, 0.0, use_phi=True)
    probable_pos = _interpolate_strength(pts_prob_pos, 0.0, use_phi=False)
    probable_neg = _interpolate_strength(pts_prob_neg, 0.0, use_phi=False)
    return {
        'Mn_pos_kNm': nominal_pos['M_kNm'], 'Mn_neg_kNm': nominal_neg['M_kNm'],
        'phiMn_pos_kNm': design_pos['M_kNm'], 'phiMn_neg_kNm': design_neg['M_kNm'],
        'Mpr_pos_kNm': probable_pos['M_kNm'], 'Mpr_neg_kNm': probable_neg['M_kNm'],
        'Mn_min_kNm': min(nominal_pos['M_kNm'], nominal_neg['M_kNm']),
        'phiMn_min_kNm': min(design_pos['M_kNm'], design_neg['M_kNm']),
        'Mpr_min_kNm': min(probable_pos['M_kNm'], probable_neg['M_kNm']),
    }


def column_strengths_at_Pu(row: Dict[str, object], geom: Dict[str, object], axis: str) -> Dict[str, float]:
    Pu = float(row['Pu_kN'])
    fy = float(row['fy_long_MPa'])
    face1, face2 = ('top', 'bottom') if axis == 'x' else ('left', 'right')

    pts_pos = interaction_points(row, geom, axis, fy_long_mpa=fy, compression_face=face1)
    pts_neg = interaction_points(row, geom, axis, fy_long_mpa=fy, compression_face=face2)
    nominal_pos = _interpolate_strength(pts_pos, Pu, use_phi=False)
    nominal_neg = _interpolate_strength(pts_neg, Pu, use_phi=False)
    design_pos = _interpolate_strength(pts_pos, Pu, use_phi=True)
    design_neg = _interpolate_strength(pts_neg, Pu, use_phi=True)

    fy_prob = ACI_FYE_FACTOR * fy
    pts_prob_pos = interaction_points(row, geom, axis, fy_long_mpa=fy_prob, compression_face=face1)
    pts_prob_neg = interaction_points(row, geom, axis, fy_long_mpa=fy_prob, compression_face=face2)
    probable_pos = _interpolate_strength(pts_prob_pos, Pu, use_phi=False)
    probable_neg = _interpolate_strength(pts_prob_neg, Pu, use_phi=False)

    return {
        'axis': axis,
        'Mn_pos_kNm': nominal_pos['M_kNm'],
        'Mn_neg_kNm': nominal_neg['M_kNm'],
        'phiMn_pos_kNm': design_pos['M_kNm'],
        'phiMn_neg_kNm': design_neg['M_kNm'],
        'phi_pos': design_pos['phi'], 'phi_neg': design_neg['phi'],
        'eps_t_pos': design_pos['eps_t'], 'eps_t_neg': design_neg['eps_t'],
        'c_pos_mm': design_pos['c_mm'], 'c_neg_mm': design_neg['c_mm'],
        'Mnc_kNm': min(nominal_pos['M_kNm'], nominal_neg['M_kNm']),
        'phiMn_kNm': min(design_pos['M_kNm'], design_neg['M_kNm']),
        'Mpr_pos_kNm': probable_pos['M_kNm'], 'Mpr_neg_kNm': probable_neg['M_kNm'],
        'points_pos': pts_pos, 'points_neg': pts_neg,
        'points_prob_pos': pts_prob_pos, 'points_prob_neg': pts_prob_neg,
    }


def _beam_side_strength(face: str, side: str, row: Dict[str, object]) -> Dict[str, float]:
    prefix = f"{face}_{side}"
    bw = float(row.get(f'{prefix}_bw_mm', 0.0) or 0.0)
    h = float(row.get(f'{prefix}_h_mm', 0.0) or 0.0)
    cover = float(row.get(f'{prefix}_cover_mm', 0.0) or 0.0)
    n_top = float(row.get(f'{prefix}_n_bars_top', 0.0) or 0.0)
    db_top = float(row.get(f'{prefix}_db_top_mm', 0.0) or 0.0)
    n_bot = float(row.get(f'{prefix}_n_bars_bot', 0.0) or 0.0)
    db_bot = float(row.get(f'{prefix}_db_bot_mm', 0.0) or 0.0)
    # Optional second layer; absent in projects saved before layered beams existed.
    n_top2 = float(row.get(f'{prefix}_n_bars_top2', 0.0) or 0.0)
    db_top2 = float(row.get(f'{prefix}_db_top2_mm', 0.0) or 0.0)
    n_bot2 = float(row.get(f'{prefix}_n_bars_bot2', 0.0) or 0.0)
    db_bot2 = float(row.get(f'{prefix}_db_bot2_mm', 0.0) or 0.0)
    fc = float(row.get(f'{prefix}_fc_MPa', row['fc_MPa']) or 0.0)
    fy = float(row.get(f'{prefix}_fy_long_MPa', row['fy_long_MPa']) or 0.0)
    ln_m = float(row.get(f'{prefix}_ln_mm', 0.0) or 0.0) / 1000.0
    wu = float(row.get(f'{prefix}_wu_kN_per_m', 0.0) or 0.0)
    x_mm = float(row.get(f'{prefix}_x_mm', 0.0) or 0.0)
    ext_mm = float(row.get(f'{prefix}_ext_mm', 0.0) or 0.0)
    stirrup_db_mm = float(row.get(f'{prefix}_stirrup_db_mm', 0.0) or 0.0)
    continuous = bool(row.get(f'{prefix}_continuous', False))
    offset_mm = _opt_float(row.get(f'{prefix}_offset_mm'))
    slab_As = _opt_float(row.get(f'{prefix}_slab_As_mm2'))
    section_id = str(row.get(f'{prefix}_section_id', '') or '').strip()
    active = bool(section_id and section_id.lower() not in {'none', 'na', 'null', '0'} and bw > 0.0 and h > 0.0)

    # Effective depth is measured to the centroid of the tension steel, so a second
    # layer reduces d for that face (ACI 25.2.2 governs the gap between layers).
    As_top, d_top = beam_tension_geometry(h, cover, stirrup_db_mm,
                                          [(n_top, db_top), (n_top2, db_top2)])
    As_bot, d_bot = beam_tension_geometry(h, cover, stirrup_db_mm,
                                          [(n_bot, db_bot), (n_bot2, db_bot2)])

    def beam_Mn(As_tension_mm2: float, d: float, fy_eff: float) -> tuple[float, float, float]:
        if bw <= 0.0 or h <= 0.0 or As_tension_mm2 <= 0.0:
            return 0.0, 0.0, 0.0
        a = As_tension_mm2 * fy_eff / max(ACI_ALPHA1 * fc * bw, 1e-9)
        jd = max(d - a / 2.0, 0.0)
        Mn = As_tension_mm2 * fy_eff * jd / 1e6
        T = As_tension_mm2 * fy_eff / 1e3
        return Mn, jd, T

    Mn_pos, jd_pos, T_pos = beam_Mn(As_bot, d_bot, fy)
    Mn_neg, jd_neg, T_neg = beam_Mn(As_top, d_top, fy)
    # Slab steel within the effective flange width counts toward Mnb when the slab is
    # in tension (ACI 18.7.3.2).  It is lumped at the depth of the top bars.
    Mn_neg_slab, _, _ = beam_Mn(As_top + max(slab_As or 0.0, 0.0), d_top, fy)
    Mpr_pos, jd_prob_pos, Tpr_pos = beam_Mn(As_bot, d_bot, ACI_FYE_FACTOR * fy)
    Mpr_neg, jd_prob_neg, Tpr_neg = beam_Mn(As_top, d_top, ACI_FYE_FACTOR * fy)
    joint_Mn = max(Mn_pos, Mn_neg)
    joint_Mpr = max(Mpr_pos, Mpr_neg)
    joint_Tpr = max(Tpr_pos, Tpr_neg)
    if ln_m > 0.0:
        Ve_plus = (joint_Mpr + joint_Mpr) / ln_m + wu * ln_m / 2.0
        Ve_minus = max((joint_Mpr + joint_Mpr) / ln_m - wu * ln_m / 2.0, 0.0)
    else:
        Ve_plus = 0.0
        Ve_minus = 0.0
    return {
        'section_id': section_id, 'active': active,
        'bw_mm': bw, 'h_mm': h, 'cover_mm': cover,
        'n_bars_top': n_top, 'db_top_mm': db_top, 'As_top_mm2': As_top,
        'n_bars_bot': n_bot, 'db_bot_mm': db_bot, 'As_bot_mm2': As_bot,
        'n_bars_top2': n_top2, 'db_top2_mm': db_top2,
        'n_bars_bot2': n_bot2, 'db_bot2_mm': db_bot2,
        'd_top_mm': d_top, 'd_bot_mm': d_bot,
        'fc_MPa': fc, 'fy_long_MPa': fy,
        'Mn_pos_kNm': Mn_pos, 'Mn_neg_kNm': Mn_neg, 'Mn_neg_slab_kNm': Mn_neg_slab,
        'Mpr_pos_kNm': Mpr_pos, 'Mpr_neg_kNm': Mpr_neg,
        'Tn_pos_kN': T_pos, 'Tn_neg_kN': T_neg,
        'Tpr_pos_kN': Tpr_pos, 'Tpr_neg_kN': Tpr_neg,
        'joint_Mn_kNm': joint_Mn, 'joint_Mpr_kNm': joint_Mpr, 'joint_Tpr_kN': joint_Tpr,
        'jd_pos_mm': jd_pos, 'jd_neg_mm': jd_neg,
        'Ve_plus_kN': Ve_plus, 'Ve_minus_kN': Ve_minus,
        'ln_m': ln_m, 'wu_kN_per_m': wu, 'x_mm': x_mm, 'ext_mm': ext_mm,
        'stirrup_db_mm': stirrup_db_mm, 'continuous': continuous,
        'offset_mm': offset_mm, 'slab_As_mm2': slab_As,
    }


def compute_beam_actions(row: Dict[str, object]) -> Dict[str, float]:
    data: Dict[str, float] = {}
    for face in ['beam_top_x', 'beam_bottom_x', 'beam_top_y', 'beam_bottom_y']:
        sides = []
        for side in ['side1', 'side2']:
            sub = _beam_side_strength(face, side, row)
            sides.append(sub)
            for k, v in sub.items():
                data[f'{face}_{side}_{k}'] = v
        active = [s for s in sides if s['active']]
        n_active = len(active)
        data[f'{face}_n_active'] = n_active
        data[f'{face}_section_ids'] = ', '.join([str(s['section_id']) for s in active])
        data[f'{face}_single_sided'] = n_active == 1
        data[f'{face}_continuous'] = (n_active >= 2) or any(bool(s['continuous']) for s in active)
        data[f'{face}_bw_mm'] = max([float(s['bw_mm']) for s in active], default=0.0)
        data[f'{face}_h_mm'] = max([float(s['h_mm']) for s in active], default=0.0)
        data[f'{face}_cover_mm'] = max([float(s['cover_mm']) for s in active], default=0.0)
        data[f'{face}_stirrup_db_mm'] = min([float(s['stirrup_db_mm']) for s in active], default=0.0)
        data[f'{face}_n_bars_top'] = sum(float(s['n_bars_top']) for s in active)
        data[f'{face}_n_bars_bot'] = sum(float(s['n_bars_bot']) for s in active)
        data[f'{face}_n_bars_top2'] = sum(float(s['n_bars_top2']) for s in active)
        data[f'{face}_n_bars_bot2'] = sum(float(s['n_bars_bot2']) for s in active)
        data[f'{face}_d_top_mm'] = min([float(s['d_top_mm']) for s in active], default=0.0)
        data[f'{face}_d_bot_mm'] = min([float(s['d_bot_mm']) for s in active], default=0.0)
        data[f'{face}_As_top_mm2'] = sum(float(s['As_top_mm2']) for s in active)
        data[f'{face}_As_bot_mm2'] = sum(float(s['As_bot_mm2']) for s in active)
        data[f'{face}_Mn_pos_kNm'] = sum(float(s['Mn_pos_kNm']) for s in active)
        data[f'{face}_Mn_neg_kNm'] = sum(float(s['Mn_neg_kNm']) for s in active)
        data[f'{face}_Mpr_pos_kNm'] = sum(float(s['Mpr_pos_kNm']) for s in active)
        data[f'{face}_Mpr_neg_kNm'] = sum(float(s['Mpr_neg_kNm']) for s in active)
        # Sway scenarios.  Under lateral load the beams on opposite sides of a joint bend
        # the same way around it, so one hogs while the other sags (ACI R18.7.6.1.1):
        #   Scenario A — side1 hogging, side2 sagging
        #   Scenario B — side1 sagging, side2 hogging
        # Tension (18.8.4.1), Mpr (18.7.6.1.1) and Mn (18.7.3.2) all use these same pairs,
        # so the joint shear, the column shear and SCWB stay consistent.  Adding the
        # larger strength of BOTH sides would hog them at the same time.
        # One-sided joint: A is hogging and B is sagging.
        def _sway(pos_key: str, neg_key: str) -> tuple[float, float]:
            if n_active == 2:
                s1, s2 = active[0], active[1]
                return (float(s1[neg_key]) + float(s2[pos_key]),
                        float(s1[pos_key]) + float(s2[neg_key]))
            if n_active == 1:
                return float(active[0][neg_key]), float(active[0][pos_key])
            return 0.0, 0.0

        for name, unit, pos_key, neg_key in (
            ('Tpr', 'kN', 'Tpr_pos_kN', 'Tpr_neg_kN'),
            ('Tn', 'kN', 'Tn_pos_kN', 'Tn_neg_kN'),
            ('Mpr', 'kNm', 'Mpr_pos_kNm', 'Mpr_neg_kNm'),
            ('Mn', 'kNm', 'Mn_pos_kNm', 'Mn_neg_kNm'),
            ('Mn_slab', 'kNm', 'Mn_pos_kNm', 'Mn_neg_slab_kNm'),
        ):
            scen_a, scen_b = _sway(pos_key, neg_key)
            data[f'{face}_joint_{name}_{unit}'] = max(scen_a, scen_b)
            data[f'{face}_joint_{name}_scen_a_{unit}'] = scen_a
            data[f'{face}_joint_{name}_scen_b_{unit}'] = scen_b
        data[f'{face}_slab_As_mm2'] = sum(max(float(s['slab_As_mm2'] or 0.0), 0.0) for s in active)
        data[f'{face}_slab_As_given'] = any(s['slab_As_mm2'] is not None for s in active)
        # x = 0 is a real position (beam flush with the column face), not a missing value.
        data[f'{face}_x_mm'] = min([float(s['x_mm']) for s in active], default=0.0)
        # ext only matters for single-sided framing; otherwise not governing for current simplified logic
        data[f'{face}_ext_mm'] = float(active[0]['ext_mm']) if n_active == 1 else 0.0
        data[f'{face}_ln_m'] = max([float(s['ln_m']) for s in active], default=0.0)
        data[f'{face}_wu_kN_per_m'] = max([float(s['wu_kN_per_m']) for s in active], default=0.0)
    return data


def _resolve_other_col_value(raw: object, current_mnc: float) -> float:
    text = str(raw).strip().lower()
    if text in {'same', 'self'}:
        return current_mnc
    if text in {'none', '', '0'}:
        return 0.0
    return float(text)


def probable_shear_for_column(row: Dict[str, object], beam_actions: Dict[str, float], col_x: Dict[str, float], col_y: Dict[str, float]) -> Dict[str, float]:
    """Capacity-design column shear (ACI 18.7.6.1.1).

    Each end moment is the column Mpr, but need not exceed what the beams can deliver.
    The beams deliver hogging + sagging Mpr, split between the columns above and below
    "based on analysis" (R18.7.6.1.1).  `beam_moment_share_top/bottom` is the share
    taken by THIS column; it defaults to 1.0, an upper bound that is safe without one.
    """
    lu_m = float(row['lu_mm']) / 1000.0
    out: Dict[str, float] = {'lu_m': lu_m}
    share = {}
    for joint in ('top', 'bottom'):
        value = _opt_float(row.get(f'beam_moment_share_{joint}'))
        value = 1.0 if value is None else value
        if not 0.0 < value <= 1.0:
            raise ValueError(f"column_id '{row.get('column_id', '')}': beam_moment_share_{joint} must be in (0, 1], got {value}")
        share[joint] = value
        out[f'beam_moment_share_{joint}'] = value
    for axis, col_data in [('x', col_x), ('y', col_y)]:
        top_raw = col_data['Mpr_pos_kNm']
        bot_raw = col_data['Mpr_neg_kNm']
        top_lim = share['top'] * float(beam_actions.get(f'beam_top_{axis}_joint_Mpr_kNm', 0.0))
        bot_lim = share['bottom'] * float(beam_actions.get(f'beam_bottom_{axis}_joint_Mpr_kNm', 0.0))
        top_eff = min(top_raw, top_lim) if top_lim > 0.0 else top_raw
        bot_eff = min(bot_raw, bot_lim) if bot_lim > 0.0 else bot_raw
        Ve_eq = (top_eff + bot_eff) / max(lu_m, 1e-9)
        Vu_analysis = abs(float(row['Vux_kN'] if axis == 'x' else row['Vuy_kN']))
        Ve_design = max(Ve_eq, Vu_analysis)
        out[f'col_Mpr_top_{axis}_calc_kNm'] = top_raw
        out[f'col_Mpr_bot_{axis}_calc_kNm'] = bot_raw
        out[f'beam_joint_top_{axis}_limit_kNm'] = top_lim
        out[f'beam_joint_bot_{axis}_limit_kNm'] = bot_lim
        out[f'col_Mpr_top_{axis}_eff_kNm'] = top_eff
        out[f'col_Mpr_bot_{axis}_eff_kNm'] = bot_eff
        out[f'Ve_col_{axis}_kN'] = Ve_eq
        out[f'Ve_design_{axis}_kN'] = Ve_design
        # IMF/OMF column design shear (ACI 18.4.3.1(a) / 18.3.3(a)): reverse-curvature
        # hinging with NOMINAL moment strengths Mn at each end (no beam-strength cap).
        Mn_top = float(col_data['Mn_pos_kNm'])
        Mn_bot = float(col_data['Mn_neg_kNm'])
        out[f'col_Mn_top_{axis}_kNm'] = Mn_top
        out[f'col_Mn_bot_{axis}_kNm'] = Mn_bot
        out[f'Ve_col_Mn_{axis}_kN'] = (Mn_top + Mn_bot) / max(lu_m, 1e-9)
    return out


def joint_dimensions(row: Dict[str, object], axis: str) -> tuple[float, float]:
    """(h_joint, c_t): column dimension along the joint shear, and the one across it.

    Axis x means bending about x, whose section depth is h.  The beams that cause it
    therefore run parallel to h, and so does their joint shear (ACI 15.5.2.2).  Flexure,
    column shear, SCWB and joint confinement all use this same convention.
    """
    b, h = float(row['b_mm']), float(row['h_mm'])
    return (h, b) if axis == 'x' else (b, h)


def effective_joint_width(bw_mm: float, h_joint_mm: float, c_t_mm: float, edge_mm: float) -> float:
    """Effective joint width for ONE beam (ACI 15.5.2.2).

    ``edge_mm`` runs from the side of the beam to the nearest side face of the column:
    0 is flush, and a negative value means the beam overhangs the column.  ``bw + 2*edge``
    is twice the distance from the beam axis to that face, i.e. limit (b).
    """
    if bw_mm >= c_t_mm:
        return c_t_mm
    return max(min(bw_mm + h_joint_mm, bw_mm + 2.0 * edge_mm, c_t_mm), 0.0)


def _joint_sides(row: Dict[str, object], beam_actions: Dict[str, float], joint: str, axis: str) -> List[Dict[str, object]]:
    """Beams framing into a joint along one axis, each with its own effective width."""
    h_joint, c_t = joint_dimensions(row, axis)
    sides: List[Dict[str, object]] = []
    for side in ('side1', 'side2'):
        p = f'beam_{joint}_{axis}_{side}'
        if not beam_actions.get(f'{p}_active', False):
            continue
        bw = float(beam_actions.get(f'{p}_bw_mm', 0.0))
        offset = _opt_float(beam_actions.get(f'{p}_offset_mm'))
        if offset is None:
            edge, interval = max(float(beam_actions.get(f'{p}_x_mm', 0.0)), 0.0), None
        else:
            edge, interval = c_t / 2.0 - abs(offset) - bw / 2.0, (offset - bw / 2.0, offset + bw / 2.0)
        sides.append({
            'side': side, 'prefix': p, 'bw_mm': bw, 'edge_mm': edge, 'interval': interval,
            'width_mm': effective_joint_width(bw, h_joint, c_t, edge),
            'continuous': bool(beam_actions.get(f'{p}_continuous', False)),
        })
    return sides


def beam_overlap_mm(sides: List[Dict[str, object]]) -> float | None:
    """Plan overlap of two opposite beams; negative is a gap.  None unless both offsets are known."""
    if len(sides) != 2 or any(s['interval'] is None for s in sides):
        return None
    (a0, a1), (b0, b1) = sides[0]['interval'], sides[1]['interval']
    return min(a1, b1) - max(a0, b0)


def joint_column_height_m(row: Dict[str, object], beam_actions: Dict[str, float], joint: str) -> float:
    """Story height over which the beam moments at a joint turn into column shear.

    With inflection points at mid-height, sum(M) = Vcol*(H_above + H_below)/2.  Where the
    column stops at the joint, Vcol = sum(M)/H is used: a low, safe value, because Vcol
    is subtracted from the beam tension.  Without story heights, this story is taken as
    the clear height plus the deepest beam at the joint, and the adjacent one as equal.
    """
    depth = max(float(beam_actions.get(f'beam_{joint}_{a}_h_mm', 0.0)) for a in ('x', 'y'))
    this = _opt_float(row.get('story_height_mm')) or float(row['clear_height_mm']) + depth
    if not bool(row['joint_top'] if joint == 'top' else row['joint_bottom']):
        return this / 1000.0
    other = _opt_float(row.get(f'{joint}_other_story_height_mm')) or this
    return (this + other) / 2000.0


def _beam_face_width(row: Dict[str, object], axis: str) -> float:
    return float(row['b_mm'] if axis == 'x' else row['h_mm'])


def _joint_confined(row: Dict[str, object], beam_actions: Dict[str, float], joint: str, axis: str) -> Dict[str, float | bool]:
    other = 'y' if axis == 'x' else 'x'
    trans_face = f'beam_{joint}_{other}'
    main_face = f'beam_{joint}_{axis}'
    face_width = _beam_face_width(row, other)
    deeper = float(beam_actions.get(f'{main_face}_h_mm', 0.0))
    active_sides = []
    for side in ['side1', 'side2']:
        p = f'{trans_face}_{side}'
        if bool(beam_actions.get(f'{p}_active', False)):
            bw = float(beam_actions.get(f'{p}_bw_mm', 0.0))
            offset = _opt_float(beam_actions.get(f'{p}_offset_mm'))
            if offset is not None:
                # Only the part of the beam that bears on the column face covers it.
                half = face_width / 2.0
                bw = max(0.0, min(offset + bw / 2.0, half) - max(offset - bw / 2.0, -half))
            active_sides.append({
                'bw': bw,
                'h': float(beam_actions.get(f'{p}_h_mm', 0.0)),
                'ext': float(beam_actions.get(f'{p}_ext_mm', 0.0)),
                'n_top': float(beam_actions.get(f'{p}_n_bars_top', 0.0)),
                'n_bot': float(beam_actions.get(f'{p}_n_bars_bot', 0.0)),
                'stirrup_db': float(beam_actions.get(f'{p}_stirrup_db_mm', 0.0)),
            })
    count = len(active_sides)
    cond_a = all(s['bw'] >= 0.75 * face_width for s in active_sides) if count > 0 else False
    cond_b = all((s['bw'] * s['h']) >= 0.75 * face_width * deeper for s in active_sides) if count > 0 and deeper > 0 else False
    if count >= 2:
        cond_c = True
    elif count == 1:
        cond_c = active_sides[0]['ext'] >= active_sides[0]['h']
    else:
        cond_c = False
    cond_d = all(s['n_top'] >= 2 and s['n_bot'] >= 2 and s['stirrup_db'] >= 10.0 for s in active_sides) if count > 0 else False
    confined = count > 0 and cond_a and cond_b and cond_c and cond_d
    return {
        'count': count,
        'cond_a': cond_a, 'cond_b': cond_b, 'cond_c': cond_c, 'cond_d': cond_d,
        'confined': confined,
        'face_width_mm': face_width, 'deeper_beam_h_mm': deeper,
    }


# Joint shear strength coefficients (x sqrt(f'c)*Aj), keyed by
# (column_continuous, beam_continuous, confined):
#  - SMF and IMF joints use ACI Table 18.8.4.3 (IMF per 18.4.4.7.4).
#  - OMF and gravity-frame joints use ACI Table 15.5.2.1 (Chapter 15).
_JOINT_COEFF_18_8_4_3 = {
    (True, True): (1.7, 1.3), (True, False): (1.3, 1.0),
    (False, True): (1.3, 1.0), (False, False): (1.0, 0.7),
}
_JOINT_COEFF_15_5_2_1 = {
    (True, True): (2.0, 1.7), (True, False): (1.7, 1.3),
    (False, True): (1.7, 1.3), (False, False): (1.3, 1.0),
}


def joint_regime(row: Dict[str, object]) -> Dict[str, object]:
    """phi, Vn coefficient table, and demand basis for the joint check by frame type."""
    fclass = frame_class(row)
    if fclass == SMF:
        return {'frame_class': fclass, 'phi': ACI_PHI_JOINT, 'coeff_table': _JOINT_COEFF_18_8_4_3,
                'table_ref': 'ACI Table 18.8.4.3', 'phi_ref': 'ACI 21.2.4.4', 'demand_fy_factor': ACI_FYE_FACTOR}
    if fclass == IMF:
        return {'frame_class': fclass, 'phi': ACI_PHI_JOINT_NONSMF, 'coeff_table': _JOINT_COEFF_18_8_4_3,
                'table_ref': 'ACI Table 18.8.4.3 (18.4.4.7.4)', 'phi_ref': 'ACI 18.4.4.7.3 / 21.2.1', 'demand_fy_factor': 1.0}
    return {'frame_class': fclass, 'phi': ACI_PHI_JOINT_NONSMF, 'coeff_table': _JOINT_COEFF_15_5_2_1,
            'table_ref': 'ACI Table 15.5.2.1', 'phi_ref': 'ACI 15.5.1.2 / 21.2.1', 'demand_fy_factor': 1.0}


def _joint_coefficient(column_continuous: bool, beam_continuous: bool, confined: bool,
                       coeff_table: dict = _JOINT_COEFF_18_8_4_3) -> float:
    pair = coeff_table[(bool(column_continuous), bool(beam_continuous))]
    return pair[0] if confined else pair[1]


def joint_shear_checks(row: Dict[str, object], beam_actions: Dict[str, float], joint: str, axis: str) -> List[Dict[str, object]]:
    """Every joint shear verification needed at one joint and axis; the largest Vu/Vn governs.

    Both beams load the joint at once, so neither one can be left out of the demand.
    ACI 318 gives no rule for opposite beams with different widths or offsets:

    * Beams that overlap in plan: the demand of both beams on the SMALLER of their
      two effective widths.
    * Beams that do not overlap: the bars cannot run straight through, so each beam is
      checked in its own strip as a discontinuous beam; and both together on the
      combined width, capped at the column width, also as discontinuous.
    """
    smf = frame_class(row) == SMF
    t_key, m_key = ('Tpr', 'Mpr') if smf else ('Tn', 'Mn')
    face = f'beam_{joint}_{axis}'
    sides = _joint_sides(row, beam_actions, joint, axis)
    if not sides:
        return []
    h_joint, c_t = joint_dimensions(row, axis)
    H_m = joint_column_height_m(row, beam_actions, joint)
    confined = bool(_joint_confined(row, beam_actions, joint, axis)['confined'])
    column_cont = bool(row['joint_top'] if joint == 'top' else row['joint_bottom'])
    table = joint_regime(row)['coeff_table']
    sqrt_fc = math.sqrt(float(row['fc_MPa']))
    overlap = beam_overlap_mm(sides)
    separate = overlap is not None and overlap <= 0.0

    def _check(label: str, pairs: List[tuple[float, float]], width: float, beam_cont: bool) -> Dict[str, object]:
        T, M = max(pairs, key=lambda tm: tm[0] - tm[1] / max(H_m, 1e-9))
        Vcol = M / max(H_m, 1e-9)
        coeff = _joint_coefficient(column_cont, beam_cont, confined, table)
        Vn = coeff * sqrt_fc * h_joint * width / 1e3
        Vu = max(T - Vcol, 0.0)
        return {'label': label, 'T_kN': T, 'M_kNm': M, 'Vcol_kN': Vcol, 'Vu_kN': Vu, 'width_mm': width,
                'Aj_mm2': h_joint * width, 'beam_continuous': beam_cont, 'coeff': coeff, 'Vn_kN': Vn,
                'demand_over_Vn': Vu / Vn if Vn > 0.0 else (math.inf if Vu > 0.0 else 0.0)}

    both = [(float(beam_actions[f'{face}_joint_{t_key}_scen_{s}_kN']),
             float(beam_actions[f'{face}_joint_{m_key}_scen_{s}_kNm'])) for s in ('a', 'b')]
    if not separate:
        beam_cont = len(sides) == 2 or any(s['continuous'] for s in sides)
        return [_check('both beams' if len(sides) == 2 else sides[0]['side'], both,
                       min(s['width_mm'] for s in sides), beam_cont)]
    checks = [_check('both beams, combined width', both, min(sum(s['width_mm'] for s in sides), c_t), False)]
    for s in sides:
        p = s['prefix']
        checks.append(_check(f"{s['side']} alone", [
            (float(beam_actions[f'{p}_{t_key}_{sign}_kN']), float(beam_actions[f'{p}_{m_key}_{sign}_kNm']))
            for sign in ('neg', 'pos')], s['width_mm'], False))
    return checks


def joint_capacity_static(row: Dict[str, object], beam_actions: Dict[str, float]) -> Dict[str, object]:
    """Governing joint check per joint and axis.  Beam strengths set both the demand and
    the capacity, so the result does not change from one load case to another."""
    regime = joint_regime(row)
    phi_joint = float(regime['phi'])
    out: Dict[str, object] = {
        'phi_joint': phi_joint,
        'joint_frame_class': regime['frame_class'],
        'joint_table_ref': regime['table_ref'],
        'joint_phi_ref': regime['phi_ref'],
    }
    for joint in ['top', 'bottom']:
        for axis in ['x', 'y']:
            key = f'joint_{joint}_{axis}'
            checks = joint_shear_checks(row, beam_actions, joint, axis)
            out[f'{key}_active'] = bool(checks)
            if not checks:
                continue
            gov = max(checks, key=lambda c: float(c['demand_over_Vn']))
            sides = _joint_sides(row, beam_actions, joint, axis)
            widths = [float(s['width_mm']) for s in sides]
            conf = _joint_confined(row, beam_actions, joint, axis)
            overlap = beam_overlap_mm(sides)
            separate = overlap is not None and overlap <= 0.0
            out[f'{key}_checks'] = checks
            out[f'{key}_check_label'] = gov['label']
            out[f'{key}_column_continuous'] = bool(row['joint_top'] if joint == 'top' else row['joint_bottom'])
            out[f'{key}_beam_continuous'] = gov['beam_continuous']
            out[f'{key}_confined'] = bool(conf['confined'])
            out[f'{key}_coeff'] = gov['coeff']
            out[f'{key}_Aj_mm2'] = gov['Aj_mm2']
            out[f'{key}_eff_width_mm'] = gov['width_mm']
            out[f'{key}_h_joint_mm'] = joint_dimensions(row, axis)[0]
            out[f'{key}_Vn_kN'] = gov['Vn_kN']
            out[f'{key}_phiVn_kN'] = phi_joint * float(gov['Vn_kN'])
            for name in ('T_kN', 'M_kNm', 'Vcol_kN', 'Vu_kN'):
                out[f'{key}_{name}'] = gov[name]
            out[f'{key}_H_m'] = joint_column_height_m(row, beam_actions, joint)
            # Opposite beams with different effective widths: the larger one is only a
            # bound on what a joint-specific study could justify, never the check itself.
            out[f'{key}_mixed_width'] = not separate and len(widths) == 2 and max(widths) - min(widths) > 1.0
            out[f'{key}_eff_width_max_mm'] = max(widths)
            out[f'{key}_overlap_mm'] = overlap
            out[f'{key}_separate_beams'] = separate
            out[f'{key}_partial_overlap'] = overlap is not None and overlap < min(float(s['bw_mm']) for s in sides) - 1.0
            for suffix in ['cond_a', 'cond_b', 'cond_c', 'cond_d', 'count', 'face_width_mm', 'deeper_beam_h_mm']:
                out[f'{key}_{suffix}'] = conf[suffix]
    return out


def joint_shear_demand_case(row: Dict[str, object], beam_actions: Dict[str, float], joint_static: Dict[str, object]) -> Dict[str, float]:
    """Demand of the governing joint check: beam tension minus the column shear in
    equilibrium with the same beam moments (18.8.4.1 with 1.25fy and Mpr for SMF;
    18.4.4.7.2 / 18.3.4 / 15.4.2.1(b) with fy and Mn for the other frames)."""
    out: Dict[str, float] = {}
    for joint in ['top', 'bottom']:
        for axis in ['x', 'y']:
            key = f'joint_{joint}_{axis}'
            out[f'{key}_Tpr_kN'] = float(joint_static.get(f'{key}_T_kN', 0.0))
            out[f'{key}_Ve_col_kN'] = float(joint_static.get(f'{key}_Vcol_kN', 0.0))
            out[f'{key}_Vu_kN'] = float(joint_static.get(f'{key}_Vu_kN', 0.0))
    return out


def strong_column_weak_beam(row: Dict[str, object], beam_actions: Dict[str, float], col_x: Dict[str, float], col_y: Dict[str, float]) -> Dict[str, float]:
    checks: Dict[str, float] = {}
    for axis, col_data in [('x', col_x), ('y', col_y)]:
        current = float(col_data['Mnc_kNm'])
        for joint in ['top', 'bottom']:
            other = _resolve_other_col_value(row[f'other_col_{joint}_{axis}_Mnc_kNm'], current)
            # Hogging on one side (with the slab steel) plus sagging on the other, for the
            # worse sway direction (ACI 18.7.3.2).
            beams = float(beam_actions.get(f'beam_{joint}_{axis}_joint_Mn_slab_kNm', 0.0))
            sum_mnc = current + other
            required = ACI_SCWB_FACTOR * beams
            ratio = sum_mnc / required if required > 0.0 else float('inf')
            checks[f'scwb_{joint}_{axis}_this_col_mnc_kNm'] = current
            checks[f'scwb_{joint}_{axis}_other_col_mnc_kNm'] = other
            checks[f'scwb_{joint}_{axis}_sum_mnc_kNm'] = sum_mnc
            checks[f'scwb_{joint}_{axis}_sum_mnb_kNm'] = beams
            checks[f'scwb_{joint}_{axis}_required_kNm'] = required
            checks[f'scwb_{joint}_{axis}_ratio'] = ratio
    return checks


def shear_capacity_base(row: Dict[str, object], geom: Dict[str, object]) -> Dict[str, float]:
    fc = float(row['fc_MPa'])
    fy_t = float(row['fy_trans_MPa'])
    s = float(row['tie_spacing_lo_mm'])
    tie_db = float(row['tie_db_mm'])
    b = float(row['b_mm'])
    h = float(row['h_mm'])
    cover = float(row['cover_mm'])
    d_x = h - cover
    d_y = b - cover
    Av_x = max(2.0, float(geom['n_supported_top'])) * steel_area_mm2(tie_db)
    Av_y = max(2.0, float(geom['n_supported_left'])) * steel_area_mm2(tie_db)
    Vc_x_N = ACI_VC_COEFF * math.sqrt(fc) * b * d_x
    Vc_y_N = ACI_VC_COEFF * math.sqrt(fc) * h * d_y
    Vs_x_N = Av_x * fy_t * d_x / max(s, 1e-9)
    Vs_y_N = Av_y * fy_t * d_y / max(s, 1e-9)
    phi = ACI_PHI_SHEAR
    return {
        'd_x_mm': d_x, 'd_y_mm': d_y,
        'Av_x_mm2': Av_x, 'Av_y_mm2': Av_y,
        'Vc_x_kN': Vc_x_N / 1e3, 'Vc_y_kN': Vc_y_N / 1e3,
        'Vs_x_kN': Vs_x_N / 1e3, 'Vs_y_kN': Vs_y_N / 1e3,
        'Vn_x_kN': (Vc_x_N + Vs_x_N) / 1e3, 'Vn_y_kN': (Vc_y_N + Vs_y_N) / 1e3,
        'phiVn_x_kN': phi * (Vc_x_N + Vs_x_N) / 1e3,
        'phiVn_y_kN': phi * (Vc_y_N + Vs_y_N) / 1e3,
        'phi_shear': phi,
    }


def shear_capacity_case(row: Dict[str, object], geom: Dict[str, object], probable_shear: Dict[str, float]) -> Dict[str, float]:
    base = shear_capacity_base(row, geom)
    fc = float(row['fc_MPa'])
    Ag = float(geom['Ag_mm2'])
    Pu_N = float(row['Pu_kN']) * 1e3
    phi = float(base['phi_shear'])

    # The Vc = 0 rule (ACI 18.7.6.2.1) applies to SMF columns and, through
    # 18.14.3.2(b) -> 18.7.6, to gravity columns in SDC D/E/F. Sections 18.3 (OMF)
    # and 18.4 (IMF) do not invoke it.
    rule_applies = frame_class(row) not in (IMF, OMF)
    out = dict(base)
    out['vc_zero_cond_b'] = Pu_N < Ag * fc / ACI_VC_ZERO_AXIAL_DIVISOR
    # Net axial tension degrades the concrete shear contribution (ACI 22.5.7);
    # conservatively Vc = 0 for the load case, for every frame class.
    out['vc_zero_tension'] = Pu_N < 0.0
    for axis in ['x', 'y']:
        Ve_eq = abs(float(probable_shear[f'Ve_col_{axis}_kN']))
        Vreq = abs(float(probable_shear[f'Ve_design_{axis}_kN']))
        cond_a = Ve_eq >= 0.5 * Vreq if Vreq > 0 else False
        apply = rule_applies and cond_a and out['vc_zero_cond_b']
        Vc = 0.0 if (apply or out['vc_zero_tension']) else float(base[f'Vc_{axis}_kN'])
        Vs = float(base[f'Vs_{axis}_kN'])
        out[f'vc_zero_cond_a_{axis}'] = cond_a
        out[f'vc_zero_applies_{axis}'] = apply
        out[f'Vc_eff_{axis}_kN'] = Vc
        out[f'Vn_eff_{axis}_kN'] = Vc + Vs
        out[f'phiVn_eff_{axis}_kN'] = phi * (Vc + Vs)
    return out
