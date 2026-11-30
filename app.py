"""
rc-column-checker – Streamlit GUI

Didactic interface for ACI 318-25 / ASCE 41 RC column verification.
Fills in CSV inputs interactively, runs main.py, and displays colour-coded results.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import math
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import matplotlib.patches as mpatches
import matplotlib.pyplot as plt

import streamlit as st

from aci_beam_checks import beam_section_summary
from constants import ACI_BEAM_RHO_MAX, ACI_LAYER_CLEAR_SPACING_MM
from io_utils import OPTIONAL_INSTANCE_FIELDS, OPTIONAL_SLOT_FIELDS, optional_column_beam_fields
from load_import import CASE_TEMPLATE as _DEFAULT_LC, LoadImportError, import_load_cases
from section_capacity import beam_tension_geometry
from version import __version__

ROOT = Path(__file__).parent

BEAM_FACES = ['beam_top_x', 'beam_bottom_x', 'beam_top_y', 'beam_bottom_y']
FACE_LABELS = {
    'beam_top_x':    'Top-X  — joint above, bending about x-axis (beams run parallel to h)',
    'beam_bottom_x': 'Bottom-X — joint below, bending about x-axis (beams run parallel to h)',
    'beam_top_y':    'Top-Y  — joint above, bending about y-axis (beams run parallel to b)',
    'beam_bottom_y': 'Bottom-Y — joint below, bending about y-axis (beams run parallel to b)',
}

# Session-state keys that hold project data (not widget state).
# Everything outside this set is a widget key and gets wiped on project load.
_DATA_KEYS: frozenset[str] = frozenset({
    'column_sections', 'beam_sections', 'assemblies',
    'report_requested', 'report_detailed_requested', 'project_name', 'report_columns',
    '_results', '_checks', '_failures', '_stdout',
    '_csv_results', '_csv_checks', '_csv_failures',
    '_tex_content', '_tex_filename', '_pdf_bytes', '_pdf_compiled',
    '_pdf_det_bytes', '_pdf_det_filename',
    '_loaded_hash',
})


def _none_or_float(value: object) -> float | None:
    """Optional inputs: blank stays None ("not given"); zero is a real value."""
    return None if value is None or value == '' else float(value)


def _sync_widget_keys(data: dict) -> None:
    """Pre-populate every widget's session-state key with the just-loaded values.

    Streamlit sends the browser's current widget values back on every rerun.
    If a key is merely deleted, the browser restores the old value before the
    widget renders, so the input still shows stale data.  Setting the key
    explicitly here (before any widget renders) forces the correct value.
    """
    ss = st.session_state

    for i, sec in enumerate(data['column_sections']):
        ss[f'csec_id_{i}']    = sec.get('section_id', '')
        ss[f'csec_cov_{i}']   = float(sec.get('cover_mm', 40.0))
        ss[f'csec_b_{i}']     = float(sec.get('b_mm', 400.0))
        ss[f'csec_h_{i}']     = float(sec.get('h_mm', 400.0))
        ss[f'csec_fc_{i}']    = float(sec.get('fc_MPa', 28.0))
        ss[f'csec_fy_{i}']    = float(sec.get('fy_long_MPa', 420.0))
        ss[f'csec_fyt_{i}']   = float(sec.get('fy_trans_MPa', 420.0))
        ss[f'csec_nxt_{i}']   = int(sec.get('n_bars_x_top', 3))
        ss[f'csec_nxb_{i}']   = int(sec.get('n_bars_x_bottom', 3))
        ss[f'csec_nyl_{i}']   = int(sec.get('n_bars_y_left', 3))
        ss[f'csec_nyr_{i}']   = int(sec.get('n_bars_y_right', 3))
        ss[f'csec_db_{i}']    = float(sec.get('bar_db_mm', 16.0))
        ss[f'csec_ttype_{i}'] = sec.get('tie_type', 'rectilinear')
        ss[f'csec_tdb_{i}']   = float(sec.get('tie_db_mm', 10.0))
        ss[f'csec_slo_{i}']   = float(sec.get('tie_spacing_lo_mm', 100.0))
        ss[f'csec_solo_{i}']  = float(sec.get('tie_spacing_outside_lo_mm', 150.0))
        ss[f'csec_ctdb_{i}']  = float(sec.get('crosstie_db_mm', 10.0))
        ss[f'csec_hook_{i}']  = float(sec.get('hook_angle_deg', 135.0))
        ss[f'csec_alt_{i}']   = bool(sec.get('crosstie_alt_anchorage', True))
        ss[f'csec_olap_{i}']  = bool(sec.get('overlapping_hoops', False))
        ss[f'csec_spir_{i}']  = bool(sec.get('spiral_provided', False))
        ss[f'csec_nlx_{i}']   = int(sec.get('n_legs_x', 2))
        ss[f'csec_nly_{i}']   = int(sec.get('n_legs_y', 2))
        ss[f'csec_spl_{i}']   = bool(sec.get('asce_splice_controlled', False))
        ss[f'csec_spl2_{i}']  = bool(sec.get('asce_splice_two_tie_groups', False))
        ss[f'csec_anch_{i}']  = bool(sec.get('asce_ties_adequately_anchored', True))

    for i, bsec in enumerate(data['beam_sections']):
        ss[f'bsec_id_{i}'] = bsec.get('beam_section_id', '')
        ss[f'bw_{i}']      = float(bsec.get('bw_mm', 300.0))
        ss[f'bh_{i}']      = float(bsec.get('h_mm', 500.0))
        ss[f'bcov_{i}']    = float(bsec.get('cover_mm', 40.0))
        ss[f'bstir_{i}']   = float(bsec.get('stirrup_db_mm', 10.0))
        ss[f'bfc_{i}']     = float(bsec.get('fc_MPa', 28.0))
        ss[f'bfy_{i}']     = float(bsec.get('fy_long_MPa', 420.0))
        ss[f'bfyt_{i}']    = float(bsec.get('fy_trans_MPa', 420.0))
        ss[f'ntop_{i}']    = int(bsec.get('n_bars_top', 3))
        ss[f'dbtop_{i}']   = float(bsec.get('db_top_mm', 16.0))
        ss[f'nbot_{i}']    = int(bsec.get('n_bars_bot', 3))
        ss[f'dbbot_{i}']   = float(bsec.get('db_bot_mm', 16.0))
        # Second layer: absent in projects saved before layered beams existed.
        ss[f'ntop2_{i}']   = int(bsec.get('n_bars_top2', 0) or 0)
        ss[f'dbtop2_{i}']  = float(bsec.get('db_top2_mm', 0) or bsec.get('db_top_mm', 16.0))
        ss[f'nbot2_{i}']   = int(bsec.get('n_bars_bot2', 0) or 0)
        ss[f'dbbot2_{i}']  = float(bsec.get('db_bot2_mm', 0) or bsec.get('db_bot_mm', 16.0))

    sec_ids  = [s['section_id'] for s in data['column_sections']]
    adj_opts = ['same', 'none'] + sec_ids
    beam_ids = [b['beam_section_id'] for b in data['beam_sections']] + ['none']

    for i, asm in enumerate(data['assemblies']):
        ss[f'asm_{i}_col_id'] = asm.get('col_id', '')
        _sec = asm.get('col_section_id', sec_ids[0] if sec_ids else '')
        ss[f'asm_{i}_sec_sel'] = _sec if _sec in sec_ids else (sec_ids[0] if sec_ids else '')
        ss[f'asm_{i}_story']   = asm.get('story', '')
        ss[f'asm_{i}_ftype']   = asm.get('frame_type', 'SMF')
        ss[f'asm_{i}_height']  = float(asm.get('clear_height_mm', 3000.0))
        _top = asm.get('top_other_col_id', 'same')
        ss[f'asm_{i}_top_sel'] = _top if _top in adj_opts else 'same'
        _bot = asm.get('bottom_other_col_id', 'same')
        ss[f'asm_{i}_bot_sel'] = _bot if _bot in adj_opts else 'same'
        ss[f'asm_{i}_jt']      = bool(asm.get('joint_top', True))
        ss[f'asm_{i}_jb']      = bool(asm.get('joint_bottom', True))
        for name in OPTIONAL_INSTANCE_FIELDS:
            ss[f'asm_{i}_{name}'] = _none_or_float(asm.get(name))
        ss[f'asm_{i}_yield']   = bool(asm.get('yielding_region_expected', True))
        _basis = str(asm.get('analysis_type', 'linear')).lower()
        ss[f'asm_{i}_analysis'] = _basis if _basis in ('linear', 'nonlinear') else 'linear'
        _sdc = str(asm.get('seismic_design_category', 'D')).upper()
        ss[f'asm_{i}_sdc'] = _sdc if _sdc in ('A', 'B', 'C', 'D', 'E', 'F') else 'D'

        for k, face in asm.get('beam_faces', {}).items():
            _bid = face.get('section_id', 'none')
            ss[f'asm_{i}_bf_{k}_sec']  = _bid if _bid in beam_ids else 'none'
            ss[f'asm_{i}_bf_{k}_ln']   = float(face.get('ln_mm', 0.0))
            ss[f'asm_{i}_bf_{k}_wu']   = float(face.get('wu_kN_per_m', 0.0))
            ss[f'asm_{i}_bf_{k}_x']    = float(face.get('x_mm', 0.0))
            ss[f'asm_{i}_bf_{k}_ext']  = float(face.get('ext_mm', 0.0))
            ss[f'asm_{i}_bf_{k}_cont'] = bool(face.get('continuous', False))
            for name in OPTIONAL_SLOT_FIELDS:
                ss[f'asm_{i}_bf_{k}_{name}'] = _none_or_float(face.get(name))

        # Load cases are edited in a single st.data_editor grid, not one widget per
        # case, so there are no per-case keys to seed here. Seeding them was also what
        # made a project with a few thousand combinations carry tens of thousands of
        # session-state keys.


def _resync_libraries() -> None:
    """Re-seed every widget key from the current session data.

    Widget keys are indexed (`csec_b_3`, `asm_2_lc_5_pu`, …), so as soon as a list
    grows, shrinks, or has an item inserted in the middle, the widgets after that
    point are bound to the wrong element and the browser replays the previous
    neighbour's value.  Wiping the widget keys and re-seeding them from the data —
    the same thing `_apply_project_data` does on project load — is what keeps
    add / duplicate / delete from scrambling the forms.

    Call this before `st.rerun()` on any mutation of the three libraries.
    """
    for k in [k for k in list(st.session_state.keys()) if k not in _DATA_KEYS]:
        del st.session_state[k]
    _sync_widget_keys({
        'column_sections': st.session_state['column_sections'],
        'beam_sections':   st.session_state['beam_sections'],
        'assemblies':      st.session_state['assemblies'],
    })


def _unique_id(base: str, existing: list[str]) -> str:
    """`COL_SEC_1` -> `COL_SEC_1_copy` -> `COL_SEC_1_copy2` …

    IDs are how the three tabs reference each other, so a duplicate must never
    reuse one.  An existing `_copy` suffix is stripped first so repeatedly
    duplicating the same item does not build `_copy_copy_copy`.
    """
    stem = re.sub(r'_copy\d*$', '', str(base).strip()) or 'ITEM'
    taken = set(existing)
    candidate = f'{stem}_copy'
    n = 2
    while candidate in taken:
        candidate = f'{stem}_copy{n}'
        n += 1
    return candidate


def _apply_project_data(data: dict) -> None:
    """Replace session state with loaded project data, clearing all widget keys."""
    for k in [k for k in list(st.session_state.keys()) if k not in _DATA_KEYS]:
        del st.session_state[k]
    # Clear stale results from any previous run so the new project starts fresh.
    for k in (
        '_results', '_checks', '_failures', '_stdout',
        '_csv_results', '_csv_checks', '_csv_failures',
        '_tex_content', '_tex_filename', '_pdf_bytes', '_pdf_compiled',
        '_pdf_det_bytes', '_pdf_det_filename',
    ):
        st.session_state.pop(k, None)
    # Projects saved before layered beams existed have no second-layer keys; fill them
    # in so the widgets and the CSV writer always see a complete beam section.
    for bsec in data.get('beam_sections') or []:
        for key, fallback in (('n_bars_top2', 0), ('db_top2_mm', bsec.get('db_top_mm', 16.0)),
                              ('n_bars_bot2', 0), ('db_bot2_mm', bsec.get('db_bot_mm', 16.0))):
            bsec.setdefault(key, fallback)

    st.session_state['column_sections'] = data['column_sections']
    st.session_state['beam_sections']   = data['beam_sections']
    st.session_state['assemblies']      = data['assemblies']
    st.session_state['project_name']    = data.get('project_name', '')
    st.session_state['report_columns']  = []
    _sync_widget_keys(data)


def _project_io_panel() -> None:
    """Save / load panel rendered above the main tabs."""
    col_dl, col_up = st.columns(2)

    with col_dl:
        st.markdown('**Save project**')
        project_data = {
            'version': 1,
            'project_name':    st.session_state.get('project_name', ''),
            'column_sections': st.session_state['column_sections'],
            'beam_sections':   st.session_state['beam_sections'],
            'assemblies':      st.session_state['assemblies'],
        }
        fname = (st.session_state.get('project_name') or 'rc_project').replace(' ', '_') + '.json'
        st.download_button(
            '⬇ Download project (.json)',
            data=json.dumps(project_data, indent=2, ensure_ascii=False),
            file_name=fname,
            mime='application/json',
            help=(
                'Saves all column sections, beam sections, assemblies, and load cases '
                'to a JSON file. Re-open it with **Load project** to restore the session.'
            ),
        )

    with col_up:
        st.markdown('**Load project**')
        uploaded = st.file_uploader(
            'Select .json file', type='json',
            key='_proj_uploader', label_visibility='collapsed',
        )
        if uploaded is not None:
            content   = uploaded.getvalue()
            file_hash = hashlib.md5(content).hexdigest()
            if st.session_state.get('_loaded_hash') == file_hash:
                st.caption('✅ Project already loaded.')
            else:
                if st.button('📂 Apply', key='_proj_apply',
                             help='Replace the current session with the contents of this file.'):
                    try:
                        data = json.loads(content.decode('utf-8'))
                        if data.get('version') not in (1,):
                            st.error('Unsupported file version.')
                        else:
                            _apply_project_data(data)
                            st.session_state['_loaded_hash'] = file_hash
                            st.rerun()
                    except Exception as exc:
                        st.error(f'Failed to load project: {exc}')


# ─────────────────────────────────────────────────────────────────────────────
# Default factories
# ─────────────────────────────────────────────────────────────────────────────

def _default_beam_section(section_id: str = 'BEAM_1', bw_mm: float = 300.0, h_mm: float = 500.0,
                          n_top: int = 4, n_bot: int = 3) -> dict:
    """A beam section with an empty second layer (n = 0 means the layer is absent)."""
    return {
        'beam_section_id': section_id,
        'bw_mm':           bw_mm,
        'h_mm':            h_mm,
        'cover_mm':        40.0,
        'fc_MPa':          28.0,
        'fy_long_MPa':     420.0,
        'fy_trans_MPa':    420.0,
        'n_bars_top':      n_top,
        'db_top_mm':       16.0,
        'n_bars_top2':     0,
        'db_top2_mm':      16.0,
        'n_bars_bot':      n_bot,
        'db_bot_mm':       16.0,
        'n_bars_bot2':     0,
        'db_bot2_mm':      16.0,
        'stirrup_db_mm':   10.0,
    }


def _default_column_section(section_id: str = 'COL_SEC_1') -> dict:
    return {
        'section_id':                    section_id,
        'b_mm':                          400.0,
        'h_mm':                          400.0,
        'cover_mm':                      40.0,
        'fc_MPa':                        28.0,
        'fy_long_MPa':                   420.0,
        'fy_trans_MPa':                  420.0,
        'n_bars_x_top':                  3,
        'n_bars_x_bottom':               3,
        'n_bars_y_left':                 3,
        'n_bars_y_right':                3,
        'bar_db_mm':                     20.0,
        'tie_type':                      'rectilinear',
        'tie_db_mm':                     10.0,
        'tie_spacing_lo_mm':             100.0,
        'tie_spacing_outside_lo_mm':     200.0,
        'crosstie_db_mm':                10.0,
        'hook_angle_deg':                135.0,
        'crosstie_alt_anchorage':        True,
        'overlapping_hoops':             False,
        'spiral_provided':               False,
        'asce_splice_controlled':        False,
        'asce_splice_two_tie_groups':    True,
        'asce_ties_adequately_anchored': True,
        'n_legs_x':                      3,
        'n_legs_y':                      3,
    }


def _default_beam_slot(section_id: str = 'none', ln_mm: float = 0.0,
                       wu: float = 0.0, continuous: bool = False) -> dict:
    return {'section_id': section_id, 'ln_mm': ln_mm, 'wu_kN_per_m': wu,
            'x_mm': 0.0, 'ext_mm': 0.0, 'continuous': continuous}


def _default_assembly(col_id: str = 'COL_1', col_section_id: str = 'COL_SEC_1') -> dict:
    # Corner column: one beam in x-direction and one in y-direction,
    # both at the top joint only (side1).  All other slots = none.
    empty = _default_beam_slot()
    beam_faces: dict = {
        # top joint — x-direction: one beam (side1), nothing on side2
        'beam_top_x_side1': _default_beam_slot('BEAM_X', ln_mm=6000.0, wu=20.0, continuous=False),
        'beam_top_x_side2': _default_beam_slot(),
        # top joint — y-direction: one beam (side1), nothing on side2
        'beam_top_y_side1': _default_beam_slot('BEAM_Y', ln_mm=5000.0, wu=20.0, continuous=False),
        'beam_top_y_side2': _default_beam_slot(),
        # bottom joint — no beams (column sits on foundation or below first floor)
        'beam_bottom_x_side1': _default_beam_slot(),
        'beam_bottom_x_side2': _default_beam_slot(),
        'beam_bottom_y_side1': _default_beam_slot(),
        'beam_bottom_y_side2': _default_beam_slot(),
    }
    return {
        'col_id':                   col_id,
        'col_section_id':           col_section_id,
        'story':                    '1',
        'frame_type':               'SMF',
        'analysis_type':            'linear',
        'seismic_design_category':  'D',
        'clear_height_mm':          3200.0,
        'top_other_col_id':         'same',
        'bottom_other_col_id':      'none',    # base column
        'joint_top':                True,
        'joint_bottom':             False,     # footing, no beam-column joint
        'yielding_region_expected': True,
        'beam_faces':               beam_faces,
        'load_cases': [
            # Typical corner column: lower axial, significant biaxial moments
            {'load_case': 'U1',  'Pu_kN': 800.0,  'Mux_kNm': 150.0, 'Muy_kNm': 120.0,
             'Vux_kN': 55.0, 'Vuy_kN': 45.0, 'RotX': 0.0, 'RotY': 0.0, 'damage_state': 'CP'},
            {'load_case': 'RSX', 'Pu_kN': 650.0,  'Mux_kNm': 210.0, 'Muy_kNm':  80.0,
             'Vux_kN': 80.0, 'Vuy_kN': 30.0, 'RotX': 0.0, 'RotY': 0.0, 'damage_state': 'CP'},
            {'load_case': 'RSY', 'Pu_kN': 680.0,  'Mux_kNm':  70.0, 'Muy_kNm': 190.0,
             'Vux_kN': 28.0, 'Vuy_kN': 75.0, 'RotX': 0.0, 'RotY': 0.0, 'damage_state': 'CP'},
        ],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Session-state initialisation
# ─────────────────────────────────────────────────────────────────────────────

def _init_state() -> None:
    if 'column_sections' not in st.session_state:
        st.session_state['column_sections'] = [_default_column_section('COL_SEC_1')]

    if 'beam_sections' not in st.session_state:
        st.session_state['beam_sections'] = [
            _default_beam_section('BEAM_X', bw_mm=300.0, h_mm=500.0, n_top=4, n_bot=3),
            _default_beam_section('BEAM_Y', bw_mm=300.0, h_mm=450.0, n_top=3, n_bot=2),
        ]

    if 'assemblies' not in st.session_state:
        first_sec = st.session_state['column_sections'][0]['section_id']
        st.session_state['assemblies'] = [_default_assembly('COL_1', first_sec)]

    for key, val in {'report_requested': False, 'report_detailed_requested': False,
                     'project_name': '', 'report_columns': []}.items():
        if key not in st.session_state:
            st.session_state[key] = val


# ─────────────────────────────────────────────────────────────────────────────
# Geometry helpers
# ─────────────────────────────────────────────────────────────────────────────

# Shared with the CLI project-JSON converter (io_utils.write_project_csvs).
from io_utils import bar_positions as _bar_positions
from io_utils import support_lines_from_legs as _support_lines_from_legs


def _hx_from_legs(n_legs: int, n_bars: int, dim_mm: float,
                  cover_mm: float, tie_db_mm: float, bar_db_mm: float) -> float:
    positions = _bar_positions(n_bars, dim_mm, cover_mm, tie_db_mm, bar_db_mm)
    if len(positions) <= 1:
        return 0.0
    n_legs = max(2, min(n_legs, len(positions)))
    m = len(positions) - 1
    indices = sorted({round(i * m / (n_legs - 1)) for i in range(n_legs)})
    pts = [positions[i] for i in indices]
    return max((b - a) for a, b in zip(pts[:-1], pts[1:]))


# ─────────────────────────────────────────────────────────────────────────────
# Cross-section sketch helpers
# ─────────────────────────────────────────────────────────────────────────────

def _draw_column_section(sec: dict) -> plt.Figure:
    b      = float(sec['b_mm'])
    h      = float(sec['h_mm'])
    cover  = float(sec['cover_mm'])
    tie_db = float(sec['tie_db_mm'])
    bar_db = float(sec['bar_db_mm'])
    n_top  = int(sec['n_bars_x_top'])
    n_bot  = int(sec['n_bars_x_bottom'])
    n_lft  = int(sec['n_bars_y_left'])
    n_rgt  = int(sec['n_bars_y_right'])
    n_lx   = max(2, min(int(sec['n_legs_x']), n_top))
    n_ly   = max(2, min(int(sec['n_legs_y']), n_lft))

    bar_off = cover + tie_db + bar_db / 2.0
    tie_off = cover + tie_db / 2.0
    bar_r   = bar_db / 2.0
    hoop_lw = max(1.0, tie_db / 5.0)

    xs_top = _bar_positions(n_top, b, cover, tie_db, bar_db)
    xs_bot = _bar_positions(n_bot, b, cover, tie_db, bar_db)
    ys_lft = _bar_positions(n_lft, h, cover, tie_db, bar_db)
    ys_rgt = _bar_positions(n_rgt, h, cover, tie_db, bar_db)

    y_top_bar = h - bar_off
    y_bot_bar = bar_off
    x_lft_bar = bar_off
    x_rgt_bar = b - bar_off

    def _intermediate_ct(n_legs: int, bar_pos: list) -> list:
        if len(bar_pos) < 2:
            return []
        n = max(2, min(n_legs, len(bar_pos)))
        m = len(bar_pos) - 1
        idx = sorted({round(k * m / (n - 1)) for k in range(n)})
        return [bar_pos[j] for j in idx if 0 < j < m]

    ct_x = _intermediate_ct(n_lx, xs_top)
    ct_y = _intermediate_ct(n_ly, ys_lft)

    fig_w = 4.0
    fig_h = max(3.0, min(fig_w * h / b + 0.6, 7.5))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    ax.set_aspect('equal', adjustable='datalim')

    pad = max(b, h) * 0.22
    ax.set_xlim(-pad, b + pad)
    ax.set_ylim(-pad * 1.4, h + pad * 0.5)
    ax.axis('off')

    ax.add_patch(mpatches.Rectangle(
        (0, 0), b, h, facecolor='#d4c8b3', edgecolor='#555555', linewidth=1.5, zorder=1,
    ))
    ax.add_patch(mpatches.Rectangle(
        (tie_off, tie_off), b - 2 * tie_off, h - 2 * tie_off,
        facecolor='none', edgecolor='#1a1a8c', linewidth=hoop_lw, zorder=2,
    ))

    for cx in ct_x:
        ax.plot([cx, cx], [y_bot_bar, y_top_bar],
                color='#1a1a8c', lw=hoop_lw * 0.7, solid_capstyle='round', zorder=2)
    for cy in ct_y:
        ax.plot([x_lft_bar, x_rgt_bar], [cy, cy],
                color='#1a1a8c', lw=hoop_lw * 0.7, solid_capstyle='round', zorder=2)

    bc, be = '#1a1a1a', '#999999'
    for x in xs_top:
        ax.add_patch(mpatches.Circle((x, y_top_bar), bar_r, fc=bc, ec=be, lw=0.5, zorder=3))
    for x in xs_bot:
        ax.add_patch(mpatches.Circle((x, y_bot_bar), bar_r, fc=bc, ec=be, lw=0.5, zorder=3))
    for y in ys_lft[1:-1]:
        ax.add_patch(mpatches.Circle((x_lft_bar, y), bar_r, fc=bc, ec=be, lw=0.5, zorder=3))
    for y in ys_rgt[1:-1]:
        ax.add_patch(mpatches.Circle((x_rgt_bar, y), bar_r, fc=bc, ec=be, lw=0.5, zorder=3))

    arr_kw = dict(arrowstyle='<->', color='#444444', lw=0.8)
    txt_kw = dict(fontsize=7, color='#444444')

    y_ann = -pad * 0.75
    ax.annotate('', xy=(b, y_ann), xytext=(0, y_ann),
                arrowprops=arr_kw, annotation_clip=False)
    ax.text(b / 2, y_ann - pad * 0.3, f'b = {b:.0f} mm',
            ha='center', va='top', **txt_kw)

    x_ann = -pad * 0.75
    ax.annotate('', xy=(x_ann, h), xytext=(x_ann, 0),
                arrowprops=arr_kw, annotation_clip=False)
    ax.text(x_ann - pad * 0.2, h / 2, f'h = {h:.0f} mm',
            ha='right', va='center', rotation=90, **txt_kw)

    fig.tight_layout(pad=0.2)
    return fig


def _draw_beam_section(bsec: dict) -> plt.Figure:
    bw      = float(bsec['bw_mm'])
    h       = float(bsec['h_mm'])
    cover   = float(bsec['cover_mm'])
    stir_db = float(bsec['stirrup_db_mm'])
    n_top   = int(bsec['n_bars_top'])
    db_top  = float(bsec['db_top_mm'])
    n_bot   = int(bsec['n_bars_bot'])
    db_bot  = float(bsec['db_bot_mm'])
    n_top2  = int(bsec.get('n_bars_top2', 0) or 0)
    db_top2 = float(bsec.get('db_top2_mm', 0) or db_top)
    n_bot2  = int(bsec.get('n_bars_bot2', 0) or 0)
    db_bot2 = float(bsec.get('db_bot2_mm', 0) or db_bot)

    stir_off  = cover + stir_db / 2.0
    y_top_bar = h - (cover + stir_db + db_top / 2.0)
    y_bot_bar = cover + stir_db + db_bot / 2.0
    # Second layer sits one clear gap inside the first (ACI 25.2.2).
    gap_top = db_top / 2.0 + max(ACI_LAYER_CLEAR_SPACING_MM, db_top) + db_top2 / 2.0
    gap_bot = db_bot / 2.0 + max(ACI_LAYER_CLEAR_SPACING_MM, db_bot) + db_bot2 / 2.0
    y_top_bar2 = y_top_bar - gap_top
    y_bot_bar2 = y_bot_bar + gap_bot
    stir_lw   = max(1.0, stir_db / 5.0)

    xs_top = _bar_positions(n_top, bw, cover, stir_db, db_top)
    xs_bot = _bar_positions(n_bot, bw, cover, stir_db, db_bot)
    xs_top2 = _bar_positions(n_top2, bw, cover, stir_db, db_top2) if n_top2 > 0 else []
    xs_bot2 = _bar_positions(n_bot2, bw, cover, stir_db, db_bot2) if n_bot2 > 0 else []

    _, d_top = beam_tension_geometry(h, cover, stir_db, [(n_top, db_top), (n_top2, db_top2)])
    _, d_bot = beam_tension_geometry(h, cover, stir_db, [(n_bot, db_bot), (n_bot2, db_bot2)])

    fig_w = 4.0
    fig_h = max(3.0, min(fig_w * h / bw + 0.6, 7.5))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    ax.set_aspect('equal', adjustable='datalim')

    pad = max(bw, h) * 0.22
    ax.set_xlim(-pad, bw + pad)
    ax.set_ylim(-pad * 1.4, h + pad * 0.5)
    ax.axis('off')

    ax.add_patch(mpatches.Rectangle(
        (0, 0), bw, h, facecolor='#d4c8b3', edgecolor='#555555', linewidth=1.5, zorder=1,
    ))
    ax.add_patch(mpatches.Rectangle(
        (stir_off, stir_off), bw - 2 * stir_off, h - 2 * stir_off,
        facecolor='none', edgecolor='#1a1a8c', linewidth=stir_lw, zorder=2,
    ))

    bc, be = '#1a1a1a', '#999999'
    for x in xs_top:
        ax.add_patch(mpatches.Circle((x, y_top_bar), db_top / 2, fc=bc, ec=be, lw=0.5, zorder=3))
    for x in xs_bot:
        ax.add_patch(mpatches.Circle((x, y_bot_bar), db_bot / 2, fc=bc, ec=be, lw=0.5, zorder=3))
    for x in xs_top2:
        ax.add_patch(mpatches.Circle((x, y_top_bar2), db_top2 / 2, fc=bc, ec=be, lw=0.5, zorder=3))
    for x in xs_bot2:
        ax.add_patch(mpatches.Circle((x, y_bot_bar2), db_bot2 / 2, fc=bc, ec=be, lw=0.5, zorder=3))

    arr_kw = dict(arrowstyle='<->', color='#444444', lw=0.8)
    txt_kw = dict(fontsize=7, color='#444444')

    # d to the tension-steel centroid — the depth the capacity actually uses.
    d_kw = dict(arrowstyle='<->', color='#b3261a', lw=0.8)
    x_d = bw * 0.5
    ax.annotate('', xy=(x_d, h), xytext=(x_d, h - d_bot),
                arrowprops=d_kw, annotation_clip=False)
    ax.text(x_d + bw * 0.03, h - d_bot / 2, f'd⁺ = {d_bot:.0f}',
            ha='left', va='center', fontsize=7, color='#b3261a')
    if n_top2 > 0 or n_bot2 > 0:
        ax.text(bw / 2, h + pad * 0.15, f'd⁻ = {d_top:.0f} mm',
                ha='center', va='bottom', fontsize=7, color='#b3261a')

    y_ann = -pad * 0.75
    ax.annotate('', xy=(bw, y_ann), xytext=(0, y_ann),
                arrowprops=arr_kw, annotation_clip=False)
    ax.text(bw / 2, y_ann - pad * 0.3, f'bw = {bw:.0f} mm',
            ha='center', va='top', **txt_kw)

    x_ann = -pad * 0.75
    ax.annotate('', xy=(x_ann, h), xytext=(x_ann, 0),
                arrowprops=arr_kw, annotation_clip=False)
    ax.text(x_ann - pad * 0.2, h / 2, f'h = {h:.0f} mm',
            ha='right', va='center', rotation=90, **txt_kw)

    fig.tight_layout(pad=0.2)
    return fig


# ─────────────────────────────────────────────────────────────────────────────
# CSV writers
# ─────────────────────────────────────────────────────────────────────────────

def _write_column_sections_csv(path: Path) -> None:
    sections = st.session_state['column_sections']
    rows = []
    for sec in sections:
        n_lx = max(2, min(int(sec['n_legs_x']), sec['n_bars_x_top']))
        n_ly = max(2, min(int(sec['n_legs_y']), sec['n_bars_y_left']))
        sl_top = _support_lines_from_legs(n_lx, sec['n_bars_x_top'],    sec['b_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
        sl_bot = _support_lines_from_legs(n_lx, sec['n_bars_x_bottom'], sec['b_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
        sl_lft = _support_lines_from_legs(n_ly, sec['n_bars_y_left'],   sec['h_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
        sl_rgt = _support_lines_from_legs(n_ly, sec['n_bars_y_right'],  sec['h_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
        rows.append({
            'column_section_id':              sec['section_id'],
            'b_mm':                           sec['b_mm'],
            'h_mm':                           sec['h_mm'],
            'cover_mm':                       sec['cover_mm'],
            'fc_MPa':                         sec['fc_MPa'],
            'fy_long_MPa':                    sec['fy_long_MPa'],
            'fy_trans_MPa':                   sec['fy_trans_MPa'],
            'n_bars_x_top':                   sec['n_bars_x_top'],
            'n_bars_x_bottom':                sec['n_bars_x_bottom'],
            'n_bars_y_left':                  sec['n_bars_y_left'],
            'n_bars_y_right':                 sec['n_bars_y_right'],
            'bar_db_mm':                      sec['bar_db_mm'],
            'tie_type':                       sec['tie_type'],
            'tie_db_mm':                      sec['tie_db_mm'],
            'tie_spacing_lo_mm':              sec['tie_spacing_lo_mm'],
            'tie_spacing_outside_lo_mm':      sec['tie_spacing_outside_lo_mm'],
            'crosstie_db_mm':                 sec['crosstie_db_mm'],
            'hook_angle_deg':                 int(sec['hook_angle_deg']),
            'crosstie_alt_anchorage':         sec['crosstie_alt_anchorage'],
            'overlapping_hoops':              sec['overlapping_hoops'],
            'spiral_provided':                sec['spiral_provided'],
            'support_lines_top_mm':           sl_top,
            'support_lines_bottom_mm':        sl_bot,
            'support_lines_left_mm':          sl_lft,
            'support_lines_right_mm':         sl_rgt,
            'asce_splice_controlled':         sec['asce_splice_controlled'],
            'asce_splice_two_tie_groups':     sec['asce_splice_two_tie_groups'],
            'asce_ties_adequately_anchored':  sec['asce_ties_adequately_anchored'],
            'asce_fye_factor':                sec.get('asce_fye_factor', 1.25),
            'asce_fyte_factor':               sec.get('asce_fyte_factor', 1.25),
            'asce_fce_factor':                sec.get('asce_fce_factor', 1.50),
        })
    with path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _write_beam_sections_csv(path: Path) -> None:
    rows = [dict(b) for b in st.session_state['beam_sections']]
    if not rows:
        rows = [dict(beam_section_id='_NONE', bw_mm=200, h_mm=400, cover_mm=40,
                     fc_MPa=28, fy_long_MPa=420, fy_trans_MPa=420,
                     n_bars_top=2, db_top_mm=12, n_bars_bot=2, db_bot_mm=12,
                     stirrup_db_mm=8)]
    # The header comes from the first row, so every row needs the same key set even
    # if some sections predate the second reinforcement layer.
    for r in rows:
        for key, fallback in (('n_bars_top2', 0), ('db_top2_mm', r.get('db_top_mm', 16.0)),
                              ('n_bars_bot2', 0), ('db_bot2_mm', r.get('db_bot_mm', 16.0))):
            r.setdefault(key, fallback)
    with path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _write_column_beam_csv(path: Path) -> None:
    assemblies = st.session_state['assemblies']
    rows = []
    for asm in assemblies:
        row: dict = {
            'column_id':                      asm['col_id'],
            'story':                          asm['story'],
            'frame_type':                     asm['frame_type'],
            'column_section_id':              asm['col_section_id'],
            'clear_height_mm':                asm['clear_height_mm'],
            'top_other_column_section_id':    asm['top_other_col_id'],
            'bottom_other_column_section_id': asm['bottom_other_col_id'],
            'joint_top':                      asm['joint_top'],
            'joint_bottom':                   asm['joint_bottom'],
            'yielding_region_expected':       asm['yielding_region_expected'],
            'seismic_design_category':        asm.get('seismic_design_category', 'D'),
            'analysis_type':                  asm.get('analysis_type', 'linear'),
            'lu_mm':                          asm.get('lu_mm', ''),  # blank -> clear_height_mm
        }
        for face in BEAM_FACES:
            for side in ('side1', 'side2'):
                k = f'{face}_{side}'
                bfd = asm['beam_faces'][k]
                row[f'{k}_section_id']  = bfd['section_id']
                row[f'{k}_ln_mm']       = bfd['ln_mm']
                row[f'{k}_wu_kN_per_m'] = bfd['wu_kN_per_m']
                row[f'{k}_x_mm']        = bfd['x_mm']
                row[f'{k}_ext_mm']      = bfd['ext_mm']
                row[f'{k}_continuous']  = bfd['continuous']
        row.update(optional_column_beam_fields(asm))
        rows.append(row)
    with path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _write_loads_csv(path: Path) -> None:
    rows = []
    for asm in st.session_state['assemblies']:
        for lc in asm['load_cases']:
            rows.append({'column_id': asm['col_id'], **lc})
    if not rows:
        return
    with path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


# ─────────────────────────────────────────────────────────────────────────────
# Tab 1 – Column Sections (library)
# ─────────────────────────────────────────────────────────────────────────────

def tab_section() -> None:
    st.markdown(
        """
        <style>
        /*
         * Sticky section sketch: works in Streamlit 1.58+
         *
         * Two changes needed:
         * 1. Correct testid — Streamlit 1.30+ uses "stColumn", not "column"
         * 2. The expander container has overflow:hidden by default, which
         *    traps position:sticky inside it.  Override to visible so the
         *    sticky propagates to the page-level scroll container.
         */
        [data-testid="stExpanderDetails"],
        [data-testid="stExpanderDetails"] > div[data-testid="stVerticalBlock"] {
            overflow: visible !important;
        }

        /* Sticky column — covers both old ("column") and new ("stColumn") testids */
        [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:last-child,
        [data-testid="stHorizontalBlock"] > [data-testid="column"]:last-child {
            position: -webkit-sticky;
            position: sticky;
            top: 3.5rem;
            align-self: flex-start;
            z-index: 10;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.subheader('Column Section Library')
    st.caption(
        'Define one or more column cross-sections. '
        'In the **Assembly** tab you select which section belongs to each column instance '
        'and which sections represent adjacent columns above/below for the SCWB check.'
    )

    sections: list[dict] = st.session_state['column_sections']

    for i, sec in enumerate(sections):
        label = sec.get('section_id', f'Section {i + 1}')
        with st.expander(f'**{label}**', expanded=(i == 0)):

            sec['section_id'] = st.text_input(
                'Section ID', value=sec['section_id'], key=f'csec_id_{i}',
                help=(
                    'Unique identifier. Referenced in the Assembly tab as '
                    '"Column section", "Adjacent above", or "Adjacent below".'
                ),
            )

            _col_form, _col_sketch = st.columns([3, 1])
            with _col_form:
                with st.expander('📐 Geometry', expanded=True):
                    c1, c2, c3 = st.columns(3)
                    sec['cover_mm'] = c1.number_input(
                        'Clear cover [mm]', value=float(sec['cover_mm']),
                        min_value=10.0, step=5.0, key=f'csec_cov_{i}',
                        help='**ACI 20.6.1.3** — Clear cover to outer face of hoop/tie. Typically 40 mm.',
                    )
                    sec['b_mm'] = c2.number_input(
                        'b — width [mm]', value=float(sec['b_mm']),
                        min_value=100.0, step=25.0, key=f'csec_b_{i}',
                        help='**ACI 18.7.2.1** — Section width. It is the flexural depth for bending about **y**, and the joint depth for the Y beams.',
                    )
                    sec['h_mm'] = c3.number_input(
                        'h — depth [mm]', value=float(sec['h_mm']),
                        min_value=100.0, step=25.0, key=f'csec_h_{i}',
                        help='**ACI 18.7.2.1** — Section depth. It is the flexural depth for bending about **x**, and the joint depth for the X beams.',
                    )

                with st.expander('🧱 Materials', expanded=True):
                    c1, c2, c3 = st.columns(3)
                    sec['fc_MPa'] = c1.number_input(
                        "f'c [MPa]", value=float(sec['fc_MPa']),
                        min_value=17.0, step=5.0, key=f'csec_fc_{i}',
                        help=(
                            "**ACI 19.2.1** — Specified compressive strength. "
                            "f'c ≥ 21 MPa required for SMF. "
                            "f'c > 69 MPa triggers additional checks (ACI 18.7.2.3)."
                        ),
                    )
                    sec['fy_long_MPa'] = c2.number_input(
                        'fy longitudinal [MPa]', value=float(sec['fy_long_MPa']),
                        min_value=200.0, step=10.0, key=f'csec_fy_{i}',
                        help='**ACI 20.2.2.4** — Yield strength of longitudinal bars. fye = 1.25 fy for Mpr/SCWB.',
                    )
                    sec['fy_trans_MPa'] = c3.number_input(
                        'fy transverse [MPa]', value=float(sec['fy_trans_MPa']),
                        min_value=200.0, step=10.0, key=f'csec_fyt_{i}',
                        help='**ACI 18.7.5.3** — Yield strength of hoops/crossties. Capped at 550 MPa in Ash equations.',
                    )

                with st.expander('🔩 Longitudinal Reinforcement', expanded=True):
                    st.markdown(
                        'Bars per face — **corner bars are shared**: '
                        'total = n_top + n_bottom + n_left + n_right − 4.'
                    )
                    c1, c2, c3, c4 = st.columns(4)
                    sec['n_bars_x_top'] = c1.number_input(
                        'Bars – top', value=int(sec['n_bars_x_top']),
                        min_value=2, step=1, key=f'csec_nxt_{i}',
                        help='Bars on top face (b-direction), including shared corner bars.',
                    )
                    sec['n_bars_x_bottom'] = c2.number_input(
                        'Bars – bottom', value=int(sec['n_bars_x_bottom']),
                        min_value=2, step=1, key=f'csec_nxb_{i}',
                    )
                    sec['n_bars_y_left'] = c3.number_input(
                        'Bars – left', value=int(sec['n_bars_y_left']),
                        min_value=2, step=1, key=f'csec_nyl_{i}',
                        help='Bars on left face (h-direction).',
                    )
                    sec['n_bars_y_right'] = c4.number_input(
                        'Bars – right', value=int(sec['n_bars_y_right']),
                        min_value=2, step=1, key=f'csec_nyr_{i}',
                    )
                    sec['bar_db_mm'] = st.number_input(
                        'Bar diameter db [mm]', value=float(sec['bar_db_mm']),
                        min_value=6.0, step=2.0, key=f'csec_db_{i}',
                        help='**ACI 20.2.1** — All longitudinal bars share one diameter. Common: 12, 16, 20, 25, 32 mm.',
                    )
                    n_bars = (sec['n_bars_x_top'] + sec['n_bars_x_bottom']
                              + sec['n_bars_y_left'] + sec['n_bars_y_right'] - 4)
                    As_mm2 = n_bars * math.pi * sec['bar_db_mm'] ** 2 / 4.0
                    rho = As_mm2 / (sec['b_mm'] * sec['h_mm'])
                    cm1, cm2, cm3 = st.columns(3)
                    cm1.metric('Total bars', n_bars)
                    cm2.metric('As [mm²]', f'{As_mm2:,.0f}')
                    cm3.metric('ρ_long', f'{rho:.4f}',
                               help='**ACI 18.7.4.1 / 10.6.1.1** — SMF and gravity (SDC D-F) columns: '
                                    '0.01 ≤ ρ ≤ 0.06. IMF/OMF columns: 0.01 ≤ ρ ≤ 0.08.')
                    if rho < 0.01:
                        st.warning('⚠️ ρ < 0.01 — below ACI minimum (1 %).')
                    elif rho > 0.08:
                        st.error('❌ ρ > 0.08 — exceeds ACI 10.6.1.1 maximum (8 %).')
                    elif rho > 0.06:
                        st.warning('⚠️ ρ > 0.06 — exceeds the ACI 18.7.4.1 maximum (6 %) for SMF '
                                   'and gravity (SDC D-F) columns; only valid for IMF/OMF.')

                with st.expander('🔗 Transverse Reinforcement', expanded=True):
                    c1, c2 = st.columns(2)
                    tie_options = ['rectilinear', 'spiral']
                    tie_idx = tie_options.index(sec['tie_type']) if sec['tie_type'] in tie_options else 0
                    sec['tie_type'] = c1.selectbox(
                        'Tie type', tie_options, index=tie_idx, key=f'csec_ttype_{i}',
                        help='**ACI 18.7.5.2** — *rectilinear*: rectangular hoops ± crossties. *spiral*: continuous circular.',
                    )
                    sec['tie_db_mm'] = c2.number_input(
                        'Hoop/tie diameter dbt [mm]', value=float(sec['tie_db_mm']),
                        min_value=6.0, step=2.0, key=f'csec_tdb_{i}',
                        help='**ACI 18.7.5.1** — Min ≥ No.3 (9.5 mm) for longitudinal bars ≤ No.10.',
                    )
                    c3, c4 = st.columns(2)
                    sec['tie_spacing_lo_mm'] = c3.number_input(
                        'Spacing in lo zone [mm]', value=float(sec['tie_spacing_lo_mm']),
                        min_value=25.0, step=25.0, key=f'csec_slo_{i}',
                        help=(
                            '**ACI 18.7.5.3** — Spacing within lo. '
                            'Must not exceed min(b/4, 6db_long, so_eq, 150 mm). '
                            'lo = max(h, ℓclear/6, 450 mm).'
                        ),
                    )
                    sec['tie_spacing_outside_lo_mm'] = c4.number_input(
                        'Spacing outside lo [mm]', value=float(sec['tie_spacing_outside_lo_mm']),
                        min_value=25.0, step=25.0, key=f'csec_solo_{i}',
                        help='**ACI 18.7.5.5** — Must not exceed 6db_long or 150 mm.',
                    )
                    c5, c6 = st.columns(2)
                    sec['crosstie_db_mm'] = c5.number_input(
                        'Crosstie diameter [mm]', value=float(sec['crosstie_db_mm']),
                        min_value=6.0, step=2.0, key=f'csec_ctdb_{i}',
                        help='**ACI 25.7.2** — 135° seismic hook at one end, 90° standard hook at other.',
                    )
                    hook_options = [90.0, 135.0]
                    hook_idx = hook_options.index(sec['hook_angle_deg']) if sec['hook_angle_deg'] in hook_options else 1
                    sec['hook_angle_deg'] = c6.selectbox(
                        'Hook angle [°]', hook_options, index=hook_idx, key=f'csec_hook_{i}',
                        help='**ACI 18.6.4 / 25.3.4** — 135° seismic hook required for SMF.',
                    )
                    c7, c8, c9 = st.columns(3)
                    sec['crosstie_alt_anchorage'] = c7.checkbox(
                        'Alternate anchorage', value=bool(sec['crosstie_alt_anchorage']),
                        key=f'csec_alt_{i}',
                        help=(
                            '**ACI 18.7.5.2(e)** — Crossties alternate 90° hook ends on successive hoops. '
                            'Allows hx ≤ 350 mm (otherwise 200 mm when Pu > 0.3f\'c·Ag).'
                        ),
                    )
                    sec['overlapping_hoops'] = c8.checkbox(
                        'Overlapping hoops', value=bool(sec['overlapping_hoops']),
                        key=f'csec_olap_{i}',
                        help='**ACI 18.7.5.2(b)** — Two single-leg hoops overlapping to enclose section.',
                    )
                    sec['spiral_provided'] = c9.checkbox(
                        'Spiral provided', value=bool(sec['spiral_provided']),
                        key=f'csec_spir_{i}',
                    )

                    st.markdown('---')
                    st.markdown('**Extra legs (crossties)**')
                    st.caption(
                        'The perimeter hoop always provides **2 corner legs** per face. '
                        'Controls: (1) **hx** — max unsupported bar gap; '
                        '(2) **Ash** = n_legs × tie_area; '
                        '(3) **kn** = n_supported/(n_supported − 2).'
                    )
                    cx1, cx2 = st.columns(2)
                    max_lx = max(2, sec['n_bars_x_top'])
                    max_ly = max(2, sec['n_bars_y_left'])
                    n_lx = max(2, min(int(sec['n_legs_x']), max_lx))
                    n_ly = max(2, min(int(sec['n_legs_y']), max_ly))
                    sec['n_legs_x'] = cx1.number_input(
                        'Legs on top/bottom faces  (= 2 corners + n crossties in h-dir)',
                        min_value=2, max_value=max_lx, value=n_lx, step=1,
                        key=f'csec_nlx_{i}',
                        help=(
                            '**ACI 18.7.5.2(e)/(f)** — Total tie legs on top/bottom face. '
                            '2 = hoop only (no crossties). Max = n_bars on that face. '
                            'Determines hx on top/bottom and Ash,x.'
                        ),
                    )
                    sec['n_legs_y'] = cx2.number_input(
                        'Legs on left/right faces  (= 2 corners + n crossties in b-dir)',
                        min_value=2, max_value=max_ly, value=n_ly, step=1,
                        key=f'csec_nly_{i}',
                        help='Total tie legs on left/right face. Determines hx on left/right and Ash,y.',
                    )

                    n_lx_cur = max(2, min(int(sec['n_legs_x']), sec['n_bars_x_top']))
                    n_ly_cur = max(2, min(int(sec['n_legs_y']), sec['n_bars_y_left']))
                    tie_area = math.pi * sec['tie_db_mm'] ** 2 / 4.0
                    hx_top = _hx_from_legs(n_lx_cur, sec['n_bars_x_top'],  sec['b_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
                    hx_lft = _hx_from_legs(n_ly_cur, sec['n_bars_y_left'], sec['h_mm'], sec['cover_mm'], sec['tie_db_mm'], sec['bar_db_mm'])
                    hx_max = max(hx_top, hx_lft)
                    ash_x = n_lx_cur * tie_area
                    ash_y = n_ly_cur * tie_area

                    fm1, fm2, fm3, fm4 = st.columns(4)
                    fm1.metric('hx_max [mm]', f'{hx_max:.0f}',
                               help='Max gap between consecutive supported bars across all faces.')
                    fm2.metric('so_eq [mm]', f'{max(100, min(150, 100 + (350 - hx_max) / 3)):.0f}',
                               help='ACI 18.7.5.3 — so = 100 + (350−hx)/3, clamped [100, 150] mm.')
                    fm3.metric('Ash,x [mm²]', f'{ash_x:.0f}')
                    fm4.metric('Ash,y [mm²]', f'{ash_y:.0f}')

                    if hx_max > 350.0:
                        st.error(f'❌ hx = {hx_max:.0f} mm > 350 mm — fails ACI 18.7.5.2(e). Add more crossties.')
                    elif hx_max > 200.0:
                        trigger_axial = 0.3 * sec['fc_MPa'] * sec['b_mm'] * sec['h_mm'] / 1e3
                        st.warning(
                            f'⚠️ hx = {hx_max:.0f} mm. If Pu > **{trigger_axial:.0f} kN** '
                            f'(= 0.3f\'cAg), ACI 18.7.5.2(f) requires hx ≤ 200 mm '
                            f'and **all** perimeter bars laterally supported.'
                        )
                    else:
                        st.success(f'✅ hx = {hx_max:.0f} mm ≤ 200 mm — satisfies 18.7.5.2(e) and (f).')

                    n_bars_total = (sec['n_bars_x_top'] + sec['n_bars_x_bottom']
                                    + sec['n_bars_y_left'] + sec['n_bars_y_right'] - 4)
                    n_sup = n_lx_cur + (n_lx_cur - 2) + n_ly_cur + (n_ly_cur - 2) - 4
                    st.caption(
                        f'Approx. {min(n_sup, n_bars_total)}/{n_bars_total} perimeter bars laterally supported. '
                        f'ACI 18.7.5.2(f) requires ALL when Pu > 0.3f\'cAg.'
                    )

                with st.expander('📏 ASCE 41 Splice / Anchorage Parameters', expanded=False):
                    st.caption('Control the plastic rotation model in ASCE 41 Table 10-8.')
                    c1, c2, c3 = st.columns(3)
                    sec['asce_splice_controlled'] = c1.checkbox(
                        'Splice-controlled', value=bool(sec['asce_splice_controlled']),
                        key=f'csec_spl_{i}',
                        help='**ASCE 41 Table 10-8** — Lap splices in hinge zone → uses lower-capacity splice branch.',
                    )
                    sec['asce_splice_two_tie_groups'] = c2.checkbox(
                        'Two tie groups at splice', value=bool(sec['asce_splice_two_tie_groups']),
                        key=f'csec_spl2_{i}',
                        help='**ASCE 41 note (e)** — ≥ 2 tie groups overlap the splice length.',
                    )
                    sec['asce_ties_adequately_anchored'] = c3.checkbox(
                        'Ties adequately anchored', value=bool(sec['asce_ties_adequately_anchored']),
                        key=f'csec_anch_{i}',
                        help='**ASCE 41 note (c)** — True if ALL tie hooks are 135°.',
                    )

            with _col_sketch:
                st.caption('Preview')
                _fig = _draw_column_section(sec)
                st.pyplot(_fig, use_container_width=True)
                plt.close(_fig)

            _c_dup, _c_del = st.columns(2)
            if _c_dup.button('⧉ Duplicate section', key=f'dup_csec_{i}',
                             use_container_width=True,
                             help='Insert a full copy right below, with a new section ID.'):
                clone = copy.deepcopy(sec)
                clone['section_id'] = _unique_id(
                    sec.get('section_id', 'COL_SEC'),
                    [s['section_id'] for s in st.session_state['column_sections']],
                )
                st.session_state['column_sections'].insert(i + 1, clone)
                _resync_libraries()
                st.rerun()

            if len(sections) > 1:
                if _c_del.button(f'🗑 Remove section {i + 1}', key=f'del_csec_{i}',
                                 use_container_width=True):
                    st.session_state['column_sections'].pop(i)
                    remaining = [s['section_id'] for s in st.session_state['column_sections']]
                    for asm in st.session_state['assemblies']:
                        if asm.get('col_section_id') not in remaining:
                            asm['col_section_id'] = remaining[0] if remaining else ''
                        for adj_key in ('top_other_col_id', 'bottom_other_col_id'):
                            if asm.get(adj_key) not in remaining and asm.get(adj_key) not in ('same', 'none'):
                                asm[adj_key] = 'same'
                    _resync_libraries()
                    st.rerun()

    if st.button('➕ Add column section'):
        n = len(sections) + 1
        st.session_state['column_sections'].append(_default_column_section(f'COL_SEC_{n}'))
        _resync_libraries()
        st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
# Tab 2 – Beam Sections (library)
# ─────────────────────────────────────────────────────────────────────────────

def _render_beam_rho_panel(bsec: dict) -> None:
    """Live ACI flexural-reinforcement feedback for the beam being edited.

    Calls straight into `aci_beam_checks`, the same module the solver uses, so the
    numbers shown here and the rows written to column_checks.csv cannot drift apart.
    """
    summary = beam_section_summary(bsec)
    rows = []
    for face_label, face_key in (('Top (hogging)', 'top'), ('Bottom (sagging)', 'bottom')):
        s = summary[face_key]
        over_max = s['rho'] > ACI_BEAM_RHO_MAX
        if not s['ok_min']:
            verdict = f"🔴 NG — short by {s['As_min_mm2'] - s['As_mm2']:,.0f} mm²"
        elif over_max:
            verdict = f'🔴 NG — ρ over {ACI_BEAM_RHO_MAX:.3f}'
        else:
            verdict = '🟢 OK'
        rows.append({
            'Face': face_label,
            'd [mm]': f"{s['d_mm']:,.1f}",
            'As provided [mm²]': f"{s['As_mm2']:,.0f}",
            'As,min [mm²]': f"{s['As_min_mm2']:,.0f}",
            'ρ': f"{s['rho']:.4f}",
            'Status': verdict,
        })

    st.markdown('**ACI flexural reinforcement check**')
    st.dataframe(rows, hide_index=True, use_container_width=True)
    st.caption(
        "As,min = max(0.25·√f'c·bw·d / fy, 1.4·bw·d / fy) per **ACI 9.6.1.2**; "
        f"ρ ≤ {ACI_BEAM_RHO_MAX:.3f} per **ACI 18.6.3.1**. "
        'd is measured to the centroid of the tension steel, so a second layer reduces it.'
    )


def tab_beams() -> None:
    st.subheader('Beam Section Library')
    st.caption(
        'Define beam cross-sections. Each section ID can be assigned to one or more '
        'beam faces inside each assembly.'
    )
    beam_sections: list[dict] = st.session_state['beam_sections']

    for i, bsec in enumerate(beam_sections):
        label = bsec.get('beam_section_id', f'Beam {i+1}')
        with st.expander(f'**{label}**', expanded=(i == 0)):
            bsec['beam_section_id'] = st.text_input(
                'Section ID', value=bsec['beam_section_id'], key=f'bsec_id_{i}',
                help='Unique identifier — used in the Assembly tab to assign to beam faces.',
            )
            _col_form, _col_sketch = st.columns([3, 1])
            with _col_form:
                c1, c2, c3, c4 = st.columns(4)
                bsec['bw_mm'] = c1.number_input(
                    'bw [mm]', value=float(bsec['bw_mm']), min_value=100.0, step=25.0, key=f'bw_{i}',
                    help='**ACI 18.6.2.1** — Web width. SMF: ≥ 0.3h, ≥ 250 mm.',
                )
                bsec['h_mm'] = c2.number_input(
                    'h [mm]', value=float(bsec['h_mm']), min_value=100.0, step=25.0, key=f'bh_{i}',
                    help='Total beam depth. SMF clear span/depth ≥ 4.',
                )
                bsec['cover_mm'] = c3.number_input(
                    'Cover [mm]', value=float(bsec['cover_mm']), min_value=10.0, step=5.0, key=f'bcov_{i}',
                    help='**ACI 20.6.1** — Clear cover to outer stirrup face.',
                )
                bsec['stirrup_db_mm'] = c4.number_input(
                    'Stirrup db [mm]', value=float(bsec['stirrup_db_mm']), min_value=6.0, step=2.0, key=f'bstir_{i}',
                )
                c5, c6, c7 = st.columns(3)
                bsec['fc_MPa'] = c5.number_input(
                    "f'c [MPa]", value=float(bsec['fc_MPa']), min_value=17.0, step=5.0, key=f'bfc_{i}',
                )
                bsec['fy_long_MPa'] = c6.number_input(
                    'fy_long [MPa]', value=float(bsec['fy_long_MPa']), min_value=200.0, step=10.0, key=f'bfy_{i}',
                    help='fye = 1.25fy used for Mpr.',
                )
                bsec['fy_trans_MPa'] = c7.number_input(
                    'fy_trans [MPa]', value=float(bsec['fy_trans_MPa']), min_value=200.0, step=10.0, key=f'bfyt_{i}',
                )
                st.markdown('**Top reinforcement** (hogging)')
                ct1, ct2, ct3, ct4 = st.columns(4)
                bsec['n_bars_top'] = ct1.number_input(
                    'n bars top — layer 1', value=int(bsec['n_bars_top']), min_value=2, step=1,
                    key=f'ntop_{i}',
                    help='**ACI 18.6.3.1** — ≥ 2 continuous. Controls Mpr⁻.',
                )
                bsec['db_top_mm'] = ct2.number_input(
                    'db top L1 [mm]', value=float(bsec['db_top_mm']), min_value=6.0, step=2.0,
                    key=f'dbtop_{i}',
                )
                bsec['n_bars_top2'] = ct3.number_input(
                    'n bars top — layer 2', value=int(bsec.get('n_bars_top2', 0) or 0),
                    min_value=0, step=1, key=f'ntop2_{i}',
                    help='0 = single layer. A second layer pulls the centroid in and reduces d.',
                )
                bsec['db_top2_mm'] = ct4.number_input(
                    'db top L2 [mm]', value=float(bsec.get('db_top2_mm', 0) or bsec['db_top_mm']),
                    min_value=6.0, step=2.0, key=f'dbtop2_{i}',
                    disabled=int(bsec.get('n_bars_top2', 0) or 0) == 0,
                )

                st.markdown('**Bottom reinforcement** (sagging)')
                cb1, cb2, cb3, cb4 = st.columns(4)
                bsec['n_bars_bot'] = cb1.number_input(
                    'n bars bottom — layer 1', value=int(bsec['n_bars_bot']), min_value=2, step=1,
                    key=f'nbot_{i}',
                    help='**ACI 18.6.3.2** — Positive Mn at face ≥ ½ max negative Mn along span.',
                )
                bsec['db_bot_mm'] = cb2.number_input(
                    'db bottom L1 [mm]', value=float(bsec['db_bot_mm']), min_value=6.0, step=2.0,
                    key=f'dbbot_{i}',
                )
                bsec['n_bars_bot2'] = cb3.number_input(
                    'n bars bottom — layer 2', value=int(bsec.get('n_bars_bot2', 0) or 0),
                    min_value=0, step=1, key=f'nbot2_{i}',
                    help='0 = single layer.',
                )
                bsec['db_bot2_mm'] = cb4.number_input(
                    'db bottom L2 [mm]', value=float(bsec.get('db_bot2_mm', 0) or bsec['db_bot_mm']),
                    min_value=6.0, step=2.0, key=f'dbbot2_{i}',
                    disabled=int(bsec.get('n_bars_bot2', 0) or 0) == 0,
                )

                _render_beam_rho_panel(bsec)
            with _col_sketch:
                st.caption('Preview')
                _fig = _draw_beam_section(bsec)
                st.pyplot(_fig, use_container_width=True)
                plt.close(_fig)

            _b_dup, _b_del = st.columns(2)
            if _b_dup.button('⧉ Duplicate section', key=f'dup_bsec_{i}',
                             use_container_width=True,
                             help='Insert a full copy right below, with a new section ID.'):
                clone = copy.deepcopy(bsec)
                clone['beam_section_id'] = _unique_id(
                    bsec.get('beam_section_id', 'BEAM'),
                    [b['beam_section_id'] for b in st.session_state['beam_sections']],
                )
                st.session_state['beam_sections'].insert(i + 1, clone)
                _resync_libraries()
                st.rerun()

            if len(beam_sections) > 1:
                if _b_del.button(f'🗑 Remove section {i+1}', key=f'del_bsec_{i}',
                                 use_container_width=True):
                    st.session_state['beam_sections'].pop(i)
                    # Beam faces still pointing at the deleted section would make
                    # assemble_column_properties raise on the next run, so release them.
                    remaining = {b['beam_section_id'] for b in st.session_state['beam_sections']}
                    for asm in st.session_state['assemblies']:
                        for face in asm.get('beam_faces', {}).values():
                            if face.get('section_id') not in remaining:
                                face['section_id'] = 'none'
                    _resync_libraries()
                    st.rerun()

    if st.button('➕ Add beam section'):
        n = len(st.session_state['beam_sections']) + 1
        st.session_state['beam_sections'].append(_default_beam_section(f'BEAM_{n}'))
        _resync_libraries()
        st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
# Tab 3 – Assembly (library of column instances)
# ─────────────────────────────────────────────────────────────────────────────

def _draw_asm_identity_diagram(asm: dict) -> plt.Figure:
    """Elevation sketch: this column + adjacent above/below + joints + clear-height dim."""
    clear_h = max(float(asm.get('clear_height_mm', 3000)), 500.0)
    above   = str(asm.get('top_other_col_id',    'same') or 'same')
    below   = str(asm.get('bottom_other_col_id', 'same') or 'same')
    jt      = bool(asm.get('joint_top',    True))
    jb      = bool(asm.get('joint_bottom', True))
    col_id  = str(asm.get('col_id', ''))
    sec_id  = str(asm.get('col_section_id', ''))

    adj_h = clear_h * 0.28          # height shown for adjacent column stubs
    tot_h = clear_h + 2 * adj_h     # full figure height in model units
    cw    = clear_h * 0.18          # column width (proportional)
    cx    = 0.0                     # column left edge (centred at cw/2)

    fig_h = max(3.2, min(6.0, tot_h / clear_h * 3.2))
    fig, ax = plt.subplots(figsize=(3.0, fig_h))
    ax.set_aspect('equal', adjustable='datalim')
    ax.axis('off')

    y0, y1 = 0.0, clear_h           # bottom and top of this column
    _GRY  = '#d4c8b3'
    _EDGE = '#444444'
    _ADJ  = '#e8e8e8'
    _JNT  = '#1a1a8c'
    _DIM  = '#555555'

    # — adjacent column above ————————————————————
    if above != 'none':
        ax.add_patch(mpatches.Rectangle(
            (cx, y1), cw, adj_h,
            facecolor=_ADJ, edgecolor=_EDGE, linestyle='--', linewidth=0.9,
            hatch='////', zorder=1))
        ax.text(cx + cw / 2, y1 + adj_h * 0.5, above,
                ha='center', va='center', fontsize=5.5, color='#666666', style='italic')
        ax.text(cx + cw / 2, y1 + adj_h + clear_h * 0.04,
                'col above', ha='center', va='bottom', fontsize=5.5, color='#888888')

    # — this column ——————————————————————————————
    ax.add_patch(mpatches.Rectangle(
        (cx, y0), cw, clear_h,
        facecolor=_GRY, edgecolor=_EDGE, linewidth=1.5, zorder=2))
    ax.text(cx + cw / 2, (y0 + y1) / 2 + clear_h * 0.06,
            col_id, ha='center', va='center', fontsize=6.5,
            fontweight='bold', color='#1a1a1a')
    ax.text(cx + cw / 2, (y0 + y1) / 2 - clear_h * 0.06,
            sec_id, ha='center', va='center', fontsize=5.5, color='#555555')

    # — adjacent column below ————————————————————
    if below != 'none':
        ax.add_patch(mpatches.Rectangle(
            (cx, y0 - adj_h), cw, adj_h,
            facecolor=_ADJ, edgecolor=_EDGE, linestyle='--', linewidth=0.9,
            hatch='////', zorder=1))
        ax.text(cx + cw / 2, y0 - adj_h * 0.5, below,
                ha='center', va='center', fontsize=5.5, color='#666666', style='italic')
        ax.text(cx + cw / 2, y0 - adj_h - clear_h * 0.04,
                'col below', ha='center', va='top', fontsize=5.5, color='#888888')

    # — joints ———————————————————————————————————
    r = clear_h * 0.045
    for (yj, filled, label) in [(y1, jt, 'top'), (y0, jb, 'bot')]:
        ax.add_patch(mpatches.Circle(
            (cx + cw / 2, yj), r,
            facecolor=_JNT if filled else 'white',
            edgecolor=_JNT, linewidth=1.5, zorder=5))
        ax.text(cx + cw + clear_h * 0.06, yj,
                f'joint {label}' + (' ✓' if filled else ' —'),
                ha='left', va='center', fontsize=5.5,
                color=_JNT if filled else '#aaaaaa')

    # — clear-height dimension ———————————————————
    dx = cx - clear_h * 0.12
    ax.annotate('', xy=(dx, y1), xytext=(dx, y0),
                arrowprops=dict(arrowstyle='<->', color=_DIM, lw=0.8),
                annotation_clip=False)
    ax.text(dx - clear_h * 0.04, (y0 + y1) / 2,
            f'ℓclear\n{clear_h:.0f} mm',
            ha='right', va='center', fontsize=5.5,
            color=_DIM, rotation=90, multialignment='center')

    pad = clear_h * 0.15
    ax.set_xlim(dx - clear_h * 0.22, cx + cw + clear_h * 0.32)
    ax.set_ylim(y0 - adj_h - pad, y1 + adj_h + pad)
    fig.tight_layout(pad=0.1)
    return fig


def _draw_asm_beams_diagram(asm: dict) -> plt.Figure:
    """
    Axonometric column sketch showing all 8 beam slots.
    X-beams (bending about x, parallel to h) go left/right; Y-beams (parallel to b)
    go at 35° (depth perspective).  The small arrows are the b and h directions.
    Active = solid coloured; none = light dashed.
    """
    clear_h = max(float(asm.get('clear_height_mm', 3000)), 500.0)
    cw    = clear_h * 0.18
    cx    = 0.0
    y0, y1 = 0.0, clear_h
    BL    = clear_h * 0.55          # beam stub length
    _GRY  = '#d4c8b3'
    _EDGE = '#444444'
    _JNT  = '#1a1a8c'

    # beam face → (joint_y, direction, side_sign, label_anchor)
    # direction: 'x' = horizontal, 'y' = 35° perspective
    FACE_CFG = {
        'beam_top_x':    (y1, 'x'),
        'beam_bottom_x': (y0, 'x'),
        'beam_top_y':    (y1, 'y'),
        'beam_bottom_y': (y0, 'y'),
    }
    # colours by face
    FACE_COL = {
        'beam_top_x':    '#c04040',
        'beam_bottom_x': '#2060c0',
        'beam_top_y':    '#20a060',
        'beam_bottom_y': '#d07020',
    }
    import math
    ang = math.radians(35)
    dx_y = math.cos(ang)    # x-component of 'y' direction
    dy_y = math.sin(ang)    # z-component of 'y' direction

    fig, ax = plt.subplots(figsize=(3.2, max(3.2, min(5.5, clear_h / 700 * 3.5))))
    ax.set_aspect('equal', adjustable='datalim')
    ax.axis('off')

    # column body
    ax.add_patch(mpatches.Rectangle(
        (cx, y0), cw, clear_h,
        facecolor=_GRY, edgecolor=_EDGE, linewidth=1.5, zorder=3))

    # joints
    r = clear_h * 0.045
    for yj in (y0, y1):
        ax.add_patch(mpatches.Circle(
            (cx + cw / 2, yj), r,
            facecolor=_JNT, edgecolor=_JNT, linewidth=1.2, zorder=5))

    # axis arrows (legend)
    orig_x = cx + cw + clear_h * 0.04
    orig_y = y0 - clear_h * 0.22
    arl    = clear_h * 0.12
    ax.annotate('', xy=(orig_x + arl, orig_y), xytext=(orig_x, orig_y),
                arrowprops=dict(arrowstyle='->', color='#888', lw=0.7))
    ax.text(orig_x + arl + clear_h * 0.02, orig_y, 'h', ha='left', va='center',
            fontsize=5.5, color='#888')
    ax.annotate('', xy=(orig_x + arl * dx_y, orig_y + arl * dy_y),
                xytext=(orig_x, orig_y),
                arrowprops=dict(arrowstyle='->', color='#888', lw=0.7))
    ax.text(orig_x + arl * dx_y + clear_h * 0.02, orig_y + arl * dy_y,
            'b', ha='left', va='bottom', fontsize=5.5, color='#888')

    # draw beams
    for face, (yj, dirn) in FACE_CFG.items():
        col = FACE_COL[face]
        bf  = asm.get('beam_faces', {})
        mid_x = cx + cw / 2
        mid_y = yj
        # two sides: side1 = positive direction, side2 = negative direction
        side_sign = {'side1': +1, 'side2': -1}
        for side, sgn in side_sign.items():
            k    = f'{face}_{side}'
            bfd  = bf.get(k, {})
            active = bfd.get('section_id', 'none') not in ('none', '', None)
            sec_lbl = bfd.get('section_id', 'none') if active else 'none'
            span    = float(bfd.get('ln_mm', 0)) if active else 0.0

            if dirn == 'x':
                tip_x = mid_x + sgn * BL
                tip_y = mid_y
                lbl_x = mid_x + sgn * (BL + clear_h * 0.04)
                lbl_y = mid_y
                lbl_ha = 'left' if sgn > 0 else 'right'
                lbl_va = 'center'
            else:  # 'y'
                tip_x = mid_x + sgn * dx_y * BL
                tip_y = mid_y + sgn * dy_y * BL
                lbl_x = mid_x + sgn * dx_y * (BL + clear_h * 0.04)
                lbl_y = mid_y + sgn * dy_y * (BL + clear_h * 0.04)
                lbl_ha = 'left' if sgn > 0 else 'right'
                lbl_va = 'bottom' if sgn > 0 else 'top'

            if active:
                ax.plot([mid_x, tip_x], [mid_y, tip_y],
                        color=col, lw=2.2, solid_capstyle='round', zorder=2)
                ax.plot(tip_x, tip_y, 's', color=col, markersize=4, zorder=4)
                span_str = f'{span/1000:.2f}m' if span > 0 else ''
                ax.text(lbl_x, lbl_y,
                        f'{sec_lbl}\n{span_str}' if span_str else sec_lbl,
                        ha=lbl_ha, va=lbl_va, fontsize=5, color=col,
                        multialignment=lbl_ha)
            else:
                ax.plot([mid_x, tip_x], [mid_y, tip_y],
                        color='#cccccc', lw=1.0, linestyle='--', zorder=1)

    # compact legend
    handles = []
    labels  = []
    for face, col in FACE_COL.items():
        short = face.replace('beam_', '').replace('_', ' ')
        handles.append(plt.Line2D([0], [0], color=col, lw=2))
        labels.append(short)
    ax.legend(handles, labels, fontsize=5, loc='upper left',
              framealpha=0.7, ncols=2, handlelength=1.2)

    pad = clear_h * 0.18
    ax.set_xlim(cx - BL * dx_y - pad,  cx + cw + BL * dx_y + pad)
    ax.set_ylim(y0 - BL * dy_y - pad,  y1 + BL * dy_y + pad)
    fig.tight_layout(pad=0.1)
    return fig


def _draw_asm_loads_diagram(asm: dict, lc: dict) -> plt.Figure:
    """
    Two-panel force diagram for one load case.
    Left  — elevation in the plane of bending about x (h-z): Pu, Mux, Vux.
    Right — cross-section plan: axes + Vux/Vuy arrows + Mux/Muy rotation arrows.
    Each shear acts in the plane of its own moment, so Vux runs along h (y on the
    section) and Vuy along b.
    All arrows scaled proportionally; sign drives direction.
    """
    import math as _math
    import matplotlib.patches as _mp

    Pu  = float(lc.get('Pu_kN',   0.0))
    Mux = float(lc.get('Mux_kNm', 0.0))
    Muy = float(lc.get('Muy_kNm', 0.0))
    Vux = float(lc.get('Vux_kN',  0.0))
    Vuy = float(lc.get('Vuy_kN',  0.0))

    # Section dims for cross-section panel
    sec_map = {s['section_id']: s for s in st.session_state.get('column_sections', [])}
    sec     = sec_map.get(asm.get('col_section_id', ''), {})
    b = float(sec.get('b_mm', 300))
    h = float(sec.get('h_mm', 300))

    fig, (ax_el, ax_sec) = plt.subplots(1, 2, figsize=(3.4, 4.0),
                                         gridspec_kw={'width_ratios': [3, 2]})
    for ax in (ax_el, ax_sec):
        ax.set_aspect('equal', adjustable='datalim')
        ax.axis('off')

    # ── helpers ────────────────────────────────────────────────────────────────
    _C = {'Pu': '#1a5fa8', 'Mux': '#c03030', 'Muy': '#1e8c45',
          'Vux': '#e07000', 'Vuy': '#7b22c2'}
    ref = max(abs(Pu)*0.004, abs(Mux)*0.012, abs(Muy)*0.012,
              abs(Vux)*0.015, abs(Vuy)*0.015, 1.0)   # scaling reference

    def _arrow(ax, x0, y0, dx, dy, col, lw=1.6):
        if abs(dx) + abs(dy) < 1e-9:
            return
        ax.annotate('', xy=(x0+dx, y0+dy), xytext=(x0, y0),
                    arrowprops=dict(arrowstyle='->', color=col,
                                   lw=lw, mutation_scale=8),
                    annotation_clip=False)

    def _label(ax, x, y, txt, col, ha='left', va='center', fs=5.5):
        ax.text(x, y, txt, ha=ha, va=va, fontsize=fs, color=col,
                fontweight='bold')

    def _moment_arc(ax, cx, cy, r, start_deg, end_deg, col, sign=1):
        """Draw a curved moment arc with arrowhead at the end."""
        import numpy as _np
        ts = _np.linspace(_math.radians(start_deg),
                          _math.radians(end_deg), 40)
        xs = cx + r * _np.cos(ts)
        ys = cy + r * _np.sin(ts)
        ax.plot(xs, ys, color=col, lw=1.4)
        # arrowhead at the end
        dx_ = xs[-1] - xs[-2]; dy_ = ys[-1] - ys[-2]
        ax.annotate('', xy=(xs[-1]+dx_*0.3, ys[-1]+dy_*0.3),
                    xytext=(xs[-1], ys[-1]),
                    arrowprops=dict(arrowstyle='->', color=col, lw=1.2,
                                   mutation_scale=7),
                    annotation_clip=False)

    # ── LEFT PANEL  —  elevation (x-z) ────────────────────────────────────────
    cw  = 40      # column width in pts (arbitrary units)
    ch  = 140     # column height
    cx0 = 20      # column left edge
    cy0 = 20      # column bottom

    import numpy as np

    # column body
    ax_el.add_patch(_mp.Rectangle((cx0, cy0), cw, ch,
                                   facecolor='#d4c8b3', edgecolor='#444',
                                   linewidth=1.3, zorder=2))

    # joint dots
    jc = '#1a1a8c'
    for yj in (cy0, cy0+ch):
        ax_el.plot(cx0+cw/2, yj, 'o', color=jc, ms=5, zorder=4,
                   mfc=jc, mew=1)

    # axis indicators bottom-left
    orig_x, orig_y = cx0 - 18, cy0 - 20
    ax_el.annotate('', xy=(orig_x+16, orig_y),
                   xytext=(orig_x, orig_y),
                   arrowprops=dict(arrowstyle='->', color='#888', lw=0.8))
    ax_el.text(orig_x+17, orig_y, 'h', ha='left', va='center', fontsize=5, color='#888')
    ax_el.annotate('', xy=(orig_x, orig_y+16),
                   xytext=(orig_x, orig_y),
                   arrowprops=dict(arrowstyle='->', color='#888', lw=0.8))
    ax_el.text(orig_x, orig_y+17, 'z', ha='center', va='bottom', fontsize=5, color='#888')

    top_y = cy0 + ch
    mid_y = cy0 + ch * 0.65
    col_cx = cx0 + cw / 2

    # Pu — vertical arrow at top centre
    if abs(Pu) > 0.01:
        pu_len = min(max(abs(Pu) / ref * 22, 10), 45)
        if Pu > 0:   # compression: arrow points into column (downward)
            _arrow(ax_el, col_cx, top_y + pu_len, 0, -pu_len,
                   _C['Pu'], lw=1.8)
            _label(ax_el, col_cx + 3, top_y + pu_len * 0.55,
                   f'Pu={Pu:.0f} kN\n(comp)', _C['Pu'], ha='left', fs=5)
        else:        # tension: arrow points away (upward)
            _arrow(ax_el, col_cx, top_y, 0, pu_len, _C['Pu'], lw=1.8)
            _label(ax_el, col_cx + 3, top_y + pu_len * 0.55,
                   f'Pu={abs(Pu):.0f} kN\n(tens)', _C['Pu'], ha='left', fs=5)

    # Vux — horizontal arrow at ~2/3 height
    if abs(Vux) > 0.01:
        vu_len = min(max(abs(Vux) / ref * 30, 8), 50)
        sgn_x = 1 if Vux > 0 else -1
        x_start = cx0 + cw if sgn_x > 0 else cx0
        _arrow(ax_el, x_start, mid_y, sgn_x * vu_len, 0, _C['Vux'])
        _label(ax_el,
               x_start + sgn_x * (vu_len + 2), mid_y,
               f'Vux\n{Vux:.0f}', _C['Vux'],
               ha='left' if sgn_x > 0 else 'right', fs=5)

    # Mux — curved moment arc at top and bottom (rotation about x-axis)
    if abs(Mux) > 0.01:
        r_arc = cw * 0.52
        sign_m = 1 if Mux > 0 else -1
        for yj, flip in ((top_y, 1), (cy0, -1)):
            s = sign_m * flip
            _moment_arc(ax_el, col_cx, yj,
                        r_arc,
                        start_deg=20 * s, end_deg=160 * s,
                        col=_C['Mux'], sign=s)
        _label(ax_el, col_cx - r_arc - 6, (top_y + cy0) / 2,
               f'Mux\n{Mux:.0f}', _C['Mux'], ha='right', fs=5)

    ax_el.set_xlim(cx0 - 75, cx0 + cw + 75)
    ax_el.set_ylim(cy0 - 38, top_y + 60)
    ax_el.set_title('Elevation (h–z)', fontsize=5.5, pad=2, color='#555')

    # ── RIGHT PANEL  —  cross-section plan (x-y) ──────────────────────────────
    # draw section scaled to fit panel
    scale = 80 / max(b, h)
    bw = b * scale
    hw = h * scale
    sx0, sy0 = -bw / 2, -hw / 2    # section centred at (0,0)

    ax_sec.add_patch(_mp.Rectangle((sx0, sy0), bw, hw,
                                    facecolor='#d4c8b3', edgecolor='#444',
                                    linewidth=1.2, zorder=2))

    # x-y axis arrows from centroid
    arl = 28
    ax_sec.annotate('', xy=(arl, 0), xytext=(0, 0),
                    arrowprops=dict(arrowstyle='->', color='#555', lw=0.9))
    ax_sec.text(arl + 2, 0, 'x', ha='left', va='center', fontsize=5.5, color='#555')
    ax_sec.annotate('', xy=(0, arl), xytext=(0, 0),
                    arrowprops=dict(arrowstyle='->', color='#555', lw=0.9))
    ax_sec.text(0, arl + 2, 'y', ha='center', va='bottom', fontsize=5.5, color='#555')

    # Vux acts with Mux, along h
    if abs(Vux) > 0.01:
        vl = min(max(abs(Vux) / ref * 20, 6), 35)
        sgn = 1 if Vux > 0 else -1
        _arrow(ax_sec, 0, 0, 0, sgn * vl, _C['Vux'])
        _label(ax_sec, 3, sgn * (vl + 2),
               f'{Vux:.0f}', _C['Vux'], ha='left', fs=4.5)

    # Vuy acts with Muy, along b
    if abs(Vuy) > 0.01:
        vl = min(max(abs(Vuy) / ref * 20, 6), 35)
        sgn = 1 if Vuy > 0 else -1
        _arrow(ax_sec, 0, 0, sgn * vl, 0, _C['Vuy'])
        _label(ax_sec, sgn * (vl + 2), -4,
               f'{Vuy:.0f}', _C['Vuy'], ha='left' if sgn > 0 else 'right', fs=4.5)

    # Mux rotation arrow (around x-axis → rotation in y-z, shown as arc around y-axis in plan)
    if abs(Mux) > 0.01:
        r_s = bw * 0.65
        sgn = 1 if Mux > 0 else -1
        ts = np.linspace(0, _math.pi * 1.4, 40)
        xs = -r_s * 1.0 + r_s * np.cos(ts) * 0.5
        ys = r_s * np.sin(ts) * sgn
        ax_sec.plot(xs, ys, color=_C['Mux'], lw=1.2, linestyle='-')
        dx_ = xs[-1]-xs[-2]; dy_ = ys[-1]-ys[-2]
        ax_sec.annotate('', xy=(xs[-1]+dx_*0.4, ys[-1]+dy_*0.4),
                        xytext=(xs[-1], ys[-1]),
                        arrowprops=dict(arrowstyle='->', color=_C['Mux'],
                                        lw=1.1, mutation_scale=6),
                        annotation_clip=False)
        _label(ax_sec, xs.min() - 4, 0,
               f'Mux\n{Mux:.0f}', _C['Mux'], ha='right', fs=4.5)

    # Muy rotation arrow
    if abs(Muy) > 0.01:
        r_s = hw * 0.65
        sgn = 1 if Muy > 0 else -1
        ts = np.linspace(0, _math.pi * 1.4, 40)
        xs = r_s * np.sin(ts) * sgn
        ys = r_s * 1.0 - r_s * np.cos(ts) * 0.5
        ax_sec.plot(xs, ys, color=_C['Muy'], lw=1.2)
        dx_ = xs[-1]-xs[-2]; dy_ = ys[-1]-ys[-2]
        ax_sec.annotate('', xy=(xs[-1]+dx_*0.4, ys[-1]+dy_*0.4),
                        xytext=(xs[-1], ys[-1]),
                        arrowprops=dict(arrowstyle='->', color=_C['Muy'],
                                        lw=1.1, mutation_scale=6),
                        annotation_clip=False)
        _label(ax_sec, 0, ys.max() + 4,
               f'Muy\n{Muy:.0f}', _C['Muy'], ha='center', va='bottom', fs=4.5)

    # b × h label
    ax_sec.text(0, sy0 - 10, f'b={b:.0f} × h={h:.0f} mm',
                ha='center', va='top', fontsize=4.5, color='#777')

    ax_sec.set_xlim(-80, 80)
    ax_sec.set_ylim(-80, 80)
    ax_sec.set_title('Cross-section (x–y)', fontsize=5.5, pad=2, color='#555')

    fig.suptitle(f'{lc.get("load_case","?")}  ·  Pu={Pu:.0f} kN',
                 fontsize=5.5, color='#333', y=1.01)
    fig.tight_layout(pad=0.3)
    return fig


def _render_asm_identity(asm: dict, i: int, sec_ids: list[str]) -> None:
    adj_opts = sec_ids + ['same', 'none']

    _col_form_id, _col_diag_id = st.columns([3, 1])

    with _col_diag_id:
        st.caption('Geometry diagram')
        _fig_id = _draw_asm_identity_diagram(asm)
        st.pyplot(_fig_id, use_container_width=True)
        plt.close(_fig_id)

    with _col_form_id:
        c1, c2, c3 = st.columns(3)
        asm['col_id'] = c1.text_input(
            'Column ID (instance)', value=asm['col_id'], key=f'asm_{i}_col_id',
            help='Unique identifier for this column instance. Used in the Loads CSV to link demands.',
        )
        cur_sec = asm.get('col_section_id', sec_ids[0] if sec_ids else '')
        if cur_sec not in sec_ids:
            cur_sec = sec_ids[0] if sec_ids else ''
        asm['col_section_id'] = c2.selectbox(
            'Column section', sec_ids,
            index=sec_ids.index(cur_sec) if cur_sec in sec_ids else 0,
            key=f'asm_{i}_sec_sel',
            help='Cross-section assigned to this instance. Defined in the Column Sections tab.',
        )
        asm['story'] = c3.text_input(
            'Story / Level', value=asm['story'], key=f'asm_{i}_story',
            help='Informational label. Not used in calculations.',
        )

        c4, c5, c6 = st.columns(3)
        frame_opts = ['SMF', 'IMF', 'OMF', 'Gravity']
        ft_idx = frame_opts.index(asm['frame_type']) if asm['frame_type'] in frame_opts else 0
        asm['frame_type'] = c4.selectbox(
            'Frame type', frame_opts, index=ft_idx, key=f'asm_{i}_ftype',
            help=(
                '**ACI 318-25 Ch. 18** — SMF: 18.7/18.8 (Mpr shear, SCWB, Table 18.7.5.4 '
                'confinement, joint φ=0.85, ρ ≤ 6%). IMF: 18.4 (Mn shear, 18.4.3.3 hoops, '
                'joint φ=0.75 with fy demand). OMF: 18.3 (Mn shear if lu ≤ 5c1, Ch.10 ties, '
                'Ch.15 joints). Gravity: 18.14 (SDC D-F, full-height ties, Mpr shear, ρ ≤ 6%).'
            ),
        )
        asm['clear_height_mm'] = c5.number_input(
            'Clear height [mm]', value=float(asm['clear_height_mm']),
            min_value=500.0, step=100.0, key=f'asm_{i}_height',
            help='**ACI 18.7.5.1** — Clear height between beams/slabs. lo = max(h, ℓclear/6, 450 mm).',
        )

        top_val = asm.get('top_other_col_id', 'same')
        if top_val not in adj_opts:
            top_val = 'same'
        asm['top_other_col_id'] = c6.selectbox(
            'Adjacent column above', adj_opts,
            index=adj_opts.index(top_val), key=f'asm_{i}_top_sel',
            help=(
                '**ACI 18.7.3.2 (SCWB)** — Section of column above this joint. '
                '"same" = this section; "none" = no column above.'
            ),
        )

        c7, c8, c9, c10 = st.columns(4)
        bot_val = asm.get('bottom_other_col_id', 'same')
        if bot_val not in adj_opts:
            bot_val = 'same'
        asm['bottom_other_col_id'] = c7.selectbox(
            'Adjacent column below', adj_opts,
            index=adj_opts.index(bot_val), key=f'asm_{i}_bot_sel',
            help='"same" = this section; "none" = base column.',
        )
        asm['joint_top'] = c8.checkbox(
            'Joint at top', value=bool(asm['joint_top']), key=f'asm_{i}_jt',
            help='**ACI Table 18.8.4.3** — Checked if the column continues above the top joint. Uncheck it where the column stops (roof).',
        )
        asm['joint_bottom'] = c9.checkbox(
            'Joint at bottom', value=bool(asm['joint_bottom']), key=f'asm_{i}_jb',
            help='Checked if the column continues below the bottom joint. Uncheck it at the base.',
        )
        asm['yielding_region_expected'] = c10.checkbox(
            'Yielding region', value=bool(asm['yielding_region_expected']), key=f'asm_{i}_yield',
            help='**ACI 18.7.5** — True: full confinement at ends required.',
        )

        c11, c12, _sp = st.columns(3)
        basis_opts = ['linear', 'nonlinear']
        basis_val = str(asm.get('analysis_type', 'linear')).lower()
        asm['analysis_type'] = c11.selectbox(
            'Analysis type', basis_opts,
            index=basis_opts.index(basis_val) if basis_val in basis_opts else 0,
            key=f'asm_{i}_analysis',
            help=(
                '**Strength basis for D/C ratios.** linear: nominal materials with ACI φ '
                'factors, plus the ACI 22.4.2.1 axial cap (0.80·φ·Po tied / 0.85 spiral). '
                'nonlinear: demands from nonlinear (e.g. time-history) analysis are checked '
                'against ASCE 41 expected strengths — fce = 1.5·f\'c, fye = 1.25·fy '
                '(Table 10-1, overridable per section) with φ = 1.0.'
            ),
        )
        sdc_opts = ['A', 'B', 'C', 'D', 'E', 'F']
        sdc_val = str(asm.get('seismic_design_category', 'D')).upper()
        asm['seismic_design_category'] = c12.selectbox(
            'Seismic design category', sdc_opts,
            index=sdc_opts.index(sdc_val) if sdc_val in sdc_opts else 3,
            key=f'asm_{i}_sdc',
            help='**ACI 18.2.1.1** — used for the frame-type consistency warning and the 18.14 gravity scope check.',
        )


def _render_asm_optional(asm: dict, i: int) -> None:
    """Story heights and beam-moment shares; a blank keeps the solver default."""
    with st.expander('Story heights and beam-moment share (optional)'):
        cols = st.columns(5)
        height_help = ('**ACI 18.8.4.1** — Floor-to-floor height. The joint column shear is the beam moments '
                       'divided by the mean story height above and below. Blank = clear height plus the '
                       'deepest beam at the joint; adjacent stories are taken as equal to this one.')
        share_help = ('**ACI R18.7.6.1.1** — Share of the beam Mpr taken by this column, from analysis. '
                      'Blank = 1.0, an upper bound for Ve. It does not affect the joint shear.')
        for col, name, label, tip in (
            (cols[0], 'story_height_mm', 'This story [mm]', height_help),
            (cols[1], 'top_other_story_height_mm', 'Story above [mm]', height_help),
            (cols[2], 'bottom_other_story_height_mm', 'Story below [mm]', height_help),
        ):
            asm[name] = col.number_input(label, value=_none_or_float(asm.get(name)), min_value=500.0,
                                         step=100.0, key=f'asm_{i}_{name}', help=tip)
        for col, name, label in ((cols[3], 'beam_moment_share_top', 'Share, top joint'),
                                 (cols[4], 'beam_moment_share_bottom', 'Share, bottom joint')):
            asm[name] = col.number_input(label, value=_none_or_float(asm.get(name)), min_value=0.05,
                                         max_value=1.0, step=0.05, key=f'asm_{i}_{name}', help=share_help)


def _render_asm_beams(asm: dict, i: int) -> None:
    beam_ids = [b['beam_section_id'] for b in st.session_state['beam_sections']] + ['none']

    _col_form_bm, _col_diag_bm = st.columns([3, 1])
    with _col_diag_bm:
        st.caption('Connection diagram')
        _fig_bm = _draw_asm_beams_diagram(asm)
        st.pyplot(_fig_bm, use_container_width=True)
        plt.close(_fig_bm)

    with _col_form_bm:
        for face in BEAM_FACES:
            st.markdown(f'**{FACE_LABELS[face]}**')
            for side in ('side1', 'side2'):
                k = f'{face}_{side}'
                bfd = asm['beam_faces'][k]
                side_label = 'Side 1 (left / near)' if side == 'side1' else 'Side 2 (right / far)'
                cols = st.columns([2, 2, 2, 2, 2, 1])

                cur_id = bfd.get('section_id', 'none')
                if cur_id not in beam_ids:
                    cur_id = 'none'
                bfd['section_id'] = cols[0].selectbox(
                    side_label, beam_ids, index=beam_ids.index(cur_id),
                    key=f'asm_{i}_bf_{k}_sec',
                    help='Beam section from the library. "none" = no beam on this side.',
                )
                bfd['ln_mm'] = cols[1].number_input(
                    'ℓn [mm]', value=float(bfd['ln_mm']), min_value=0.0, step=100.0,
                    key=f'asm_{i}_bf_{k}_ln',
                    help='**ACI 18.6.5.1** — Clear span. Ve = (Mpr⁺+Mpr⁻)/ℓn + wu·ℓn/2.',
                )
                bfd['wu_kN_per_m'] = cols[2].number_input(
                    'wu [kN/m]', value=float(bfd['wu_kN_per_m']), min_value=0.0, step=1.0,
                    key=f'asm_{i}_bf_{k}_wu',
                    help='Factored gravity load per unit length. Typical: 15–50 kN/m.',
                )
                bfd['x_mm'] = cols[3].number_input(
                    'x [mm]', value=float(bfd['x_mm']), min_value=0.0, step=25.0,
                    key=f'asm_{i}_bf_{k}_x',
                    help='**ACI 15.5.2.2** — Distance from the side of the beam to the nearest side face of the column. **0 = flush with the face.** Not used when an offset is given.',
                )
                bfd['ext_mm'] = cols[4].number_input(
                    'ext [mm]', value=float(bfd['ext_mm']), min_value=0.0, step=25.0,
                    key=f'asm_{i}_bf_{k}_ext',
                    help='**ACI 15.5.2.5(c)** — Beam extension beyond far joint face. ≥ h_beam required.',
                )
                bfd['continuous'] = cols[5].checkbox(
                    'Cont.', value=bool(bfd['continuous']),
                    key=f'asm_{i}_bf_{k}_cont',
                    help='**ACI 18.6.3** — True if bars are continuous through joint.',
                )
                if bfd['section_id'] != 'none':
                    opt = st.columns([2, 2, 7])
                    bfd['offset_mm'] = opt[0].number_input(
                        'Offset [mm] (optional)', value=_none_or_float(bfd.get('offset_mm')), step=25.0,
                        key=f'asm_{i}_bf_{k}_offset_mm',
                        help='**ACI 15.5.2.2** — Signed distance from the column centerline to the beam axis, '
                             'measured across the beam. Use the same sign convention on both sides of the joint. '
                             'With an offset on both, the checker also detects opposite beams that do not line up. '
                             'Blank = use x; 0 = centered.',
                    )
                    bfd['slab_As_mm2'] = opt[1].number_input(
                        'Slab As [mm²] (optional)', value=_none_or_float(bfd.get('slab_As_mm2')), min_value=0.0,
                        step=100.0, key=f'asm_{i}_bf_{k}_slab_As_mm2',
                        help='**ACI 18.7.3.2** — Developed slab steel within the effective flange width (6.3.2), '
                             'converted to the beam fy. It counts toward ΣMnb in the SCWB check. '
                             'Blank = not given (the checker warns); 0 = no slab steel.',
                    )
            st.divider()


LC_COLUMNS = ['load_case', 'Pu_kN', 'Mux_kNm', 'Muy_kNm', 'Vux_kN', 'Vuy_kN',
              'RotX', 'RotY', 'damage_state']


def _render_lc_import_panel(asm: dict, i: int) -> None:
    """Upload a file or paste a table to fill the load cases in one go."""
    with st.expander('⬆ Import load cases (file or paste)', expanded=False):
        st.caption(
            'Accepts this app\'s own columns (load_case, Pu_kN, Mux_kNm, Muy_kNm, '
            'Vux_kN, Vuy_kN) **or** a raw ETABS "Element Forces - Columns" export '
            '(Story, Combo, Station, P, V2, V3, M2, M3) — the format is detected '
            'automatically.'
        )

        up = st.file_uploader(
            'File (.csv, .txt, .xlsx)', type=['csv', 'txt', 'xlsx', 'xlsm'],
            key=f'asm_{i}_lc_file',
            help='An ETABS export can be uploaded exactly as it comes out.',
        )
        pasted = st.text_area(
            '…or paste a table copied from Excel / ETABS',
            key=f'asm_{i}_lc_paste', height=120,
            placeholder='load_case\tPu_kN\tMux_kNm\tMuy_kNm\tVux_kN\tVuy_kN\n'
                        '1.2D+1.6L\t1500\t120\t80\t45\t30',
        )

        opt1, opt2, opt3 = st.columns([1.2, 1, 1])
        mode = opt1.radio('On import', ['Replace all', 'Append'], horizontal=True,
                          key=f'asm_{i}_lc_mode')
        ends_only = opt2.checkbox(
            'Member ends only', key=f'asm_{i}_lc_ends',
            help='ETABS only — drop intermediate stations. Moment varies linearly '
                 'between the ends and axial barely moves, so they never govern.',
        )
        swap = opt3.checkbox(
            'Swap x / y axes', key=f'asm_{i}_lc_swap',
            help='ETABS only — use if the section is rotated relative to the model, '
                 'so M3 should drive Muy instead of Mux. The moment always keeps its '
                 'matching shear.',
        )

        payload: bytes | str | None = None
        fname = ''
        if up is not None:
            payload, fname = up.getvalue(), up.name
        elif pasted.strip():
            payload = pasted

        if payload is None:
            return

        try:
            cases, report = import_load_cases(payload, fname, ends_only=ends_only,
                                              swap_axes=swap)
        except LoadImportError as exc:
            st.error(str(exc))
            return
        except Exception as exc:                                # noqa: BLE001
            st.error(f'Could not read the table: {exc}')
            return

        bits = [f"**{report['format'].upper()}** format", f"{report['cases']} load cases"]
        if report['duplicates_dropped']:
            bits.append(f"{report['duplicates_dropped']} duplicate rows dropped")
        if report['renamed']:
            bits.append(f"{report['renamed']} names made unique")
        if report.get('stories'):
            bits.append(f"stories: {', '.join(report['stories'])}")
        st.success(' · '.join(bits))

        st.caption('Preview — first 5 cases')
        st.dataframe([{k: c[k] for k in LC_COLUMNS} for c in cases[:5]],
                     hide_index=True, use_container_width=True)

        verb = 'Replace' if mode == 'Replace all' else 'Append'
        if st.button(f'📥 {verb} {len(cases)} load cases', key=f'asm_{i}_lc_apply',
                     type='primary'):
            if mode == 'Replace all':
                asm['load_cases'] = cases
            else:
                asm['load_cases'] = asm['load_cases'] + cases
                _dedupe_case_names(asm['load_cases'])
            _resync_libraries()
            st.rerun()


def _dedupe_case_names(cases: list[dict]) -> None:
    """Keep load-case names unique after appending onto existing ones."""
    taken: set[str] = set()
    for case in cases:
        name = str(case.get('load_case', '') or 'CASE').strip()
        if name in taken:
            n = 2
            while f'{name}__{n}' in taken:
                n += 1
            name = f'{name}__{n}'
        taken.add(name)
        case['load_case'] = name


def _lc_grid(asm: dict, i: int) -> None:
    """Spreadsheet-style editor for the load cases — scales to thousands of rows."""
    import pandas as pd

    rows = [{k: lc.get(k, _DEFAULT_LC[k]) for k in LC_COLUMNS} for lc in asm['load_cases']]
    df = pd.DataFrame(rows, columns=LC_COLUMNS)

    num = dict(format='%.2f', step=1.0)
    edited = st.data_editor(
        df, key=f'asm_{i}_lc_grid', num_rows='dynamic', use_container_width=True,
        height=min(420, 80 + 35 * max(len(rows), 2)),
        column_config={
            'load_case':    st.column_config.TextColumn('Load case', required=True, width='medium'),
            'Pu_kN':        st.column_config.NumberColumn('Pu [kN]', help='Positive = compression.', **num),
            'Mux_kNm':      st.column_config.NumberColumn('Mux [kN·m]', **num),
            'Muy_kNm':      st.column_config.NumberColumn('Muy [kN·m]', **num),
            'Vux_kN':       st.column_config.NumberColumn('Vux [kN]', **num),
            'Vuy_kN':       st.column_config.NumberColumn('Vuy [kN]', **num),
            'RotX':         st.column_config.NumberColumn('RotX [rad]', format='%.5f', step=0.001),
            'RotY':         st.column_config.NumberColumn('RotY [rad]', format='%.5f', step=0.001),
            'damage_state': st.column_config.SelectboxColumn('Damage', options=['IO', 'LS', 'CP'], width='small'),
        },
    )

    # Write the grid back so Save / Run see the edits. Rows the user just added come
    # back with NaN/None, so every field falls back to its default.
    out: list[dict] = []
    for n, record in enumerate(edited.to_dict('records'), start=1):
        case = dict(_DEFAULT_LC)
        for key in LC_COLUMNS:
            val = record.get(key)
            if val is None or (isinstance(val, float) and math.isnan(val)):
                continue
            case[key] = str(val) if key in ('load_case', 'damage_state') else float(val)
        case['load_case'] = case['load_case'].strip() or f'U{n}'
        if case['damage_state'] not in ('IO', 'LS', 'CP'):
            case['damage_state'] = 'CP'
        out.append(case)
    asm['load_cases'] = out


def _render_asm_loads(asm: dict, i: int) -> None:
    st.caption(
        'Factored demand values per load combination. '
        'RotX / RotY are plastic chord rotations from nonlinear analysis '
        '(compared to ASCE 41 Table 10-8 acceptance criteria).'
    )

    _render_lc_import_panel(asm, i)
    _lc_grid(asm, i)

    load_cases: list[dict] = asm['load_cases']
    st.caption(f'{len(load_cases)} load case(s). Edit cells directly, or use the row '
               'controls to add and delete.')

    # One force diagram for a chosen case: drawing one per case does not scale past a
    # handful, and with an ETABS import there can be over a thousand.
    if load_cases:
        names = [lc['load_case'] for lc in load_cases]
        sel = st.selectbox('Force diagram for', names, key=f'asm_{i}_lc_diag_pick')
        chosen = next((lc for lc in load_cases if lc['load_case'] == sel), load_cases[0])
        _fig_lc = _draw_asm_loads_diagram(asm, chosen)
        st.pyplot(_fig_lc, use_container_width=False)
        plt.close(_fig_lc)


def tab_assembly() -> None:
    st.subheader('Column Instance Library')
    st.caption(
        'Define one or more column instances. Each instance has its own section assignment, '
        'story, frame type, beam connections, and load cases. '
        'All instances are run together when you click **▶ Run Checks**.'
    )

    assemblies: list[dict] = st.session_state['assemblies']
    sec_ids = [sec['section_id'] for sec in st.session_state['column_sections']]

    for i, asm in enumerate(assemblies):
        label = (
            f"**{asm['col_id']}**  —  "
            f"Story {asm['story']}  |  {asm['frame_type']}  |  "
            f"Section: {asm.get('col_section_id', '?')}"
        )
        with st.expander(label, expanded=(i == 0)):
            sub_id, sub_beams, sub_loads = st.tabs([
                '📍 Identity & Geometry',
                '🔗 Connected Beams',
                '📋 Load Cases',
            ])
            with sub_id:
                _render_asm_identity(asm, i, sec_ids)
                _render_asm_optional(asm, i)
            with sub_beams:
                _render_asm_beams(asm, i)
            with sub_loads:
                _render_asm_loads(asm, i)

            _a_dup, _a_del = st.columns(2)
            if _a_dup.button('⧉ Duplicate instance', key=f'dup_asm_{i}',
                             use_container_width=True,
                             help='Copy section assignment, beam faces and every load case.'):
                # deepcopy is essential: beam_faces and load_cases are nested, and a
                # shallow copy would leave the clone sharing the original's loads.
                clone = copy.deepcopy(asm)
                clone['col_id'] = _unique_id(
                    asm.get('col_id', 'COL'),
                    [a['col_id'] for a in st.session_state['assemblies']],
                )
                st.session_state['assemblies'].insert(i + 1, clone)
                _resync_libraries()
                st.rerun()

            if len(assemblies) > 1:
                if _a_del.button(f'🗑 Remove instance {i + 1}', key=f'del_asm_{i}',
                                 use_container_width=True):
                    st.session_state['assemblies'].pop(i)
                    _resync_libraries()
                    st.rerun()

    if st.button('➕ Add column instance'):
        n = len(assemblies) + 1
        first_sec = sec_ids[0] if sec_ids else 'COL_SEC_1'
        st.session_state['assemblies'].append(_default_assembly(f'COL_{n}', first_sec))
        _resync_libraries()
        st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
# Tab 4 – Results
# ─────────────────────────────────────────────────────────────────────────────

STATUS_ICON = {'OK': '🟢', 'NG': '🔴', 'WARNING': '🟡', 'INFO': '🔵'}


def tab_results() -> None:
    st.subheader('Run & Results')

    with st.expander('📄 Report options', expanded=False):
        _ro1, _ro2 = st.columns(2)
        st.session_state['report_requested'] = _ro1.checkbox(
            'Generate summary report',
            value=st.session_state.get('report_requested', False),
            help='Concise report: input summary, capacities, checks, P-M diagrams.',
        )
        st.session_state['report_detailed_requested'] = _ro2.checkbox(
            'Generate detailed report',
            value=st.session_state.get('report_detailed_requested', False),
            help='Step-by-step calculations with equations — for learning and verification.',
        )
        _any_report = st.session_state['report_requested'] or st.session_state['report_detailed_requested']
        if _any_report:
            all_col_ids = [asm['col_id'] for asm in st.session_state['assemblies']]
            stored = [c for c in st.session_state.get('report_columns', []) if c in all_col_ids]
            default_sel = stored if stored else all_col_ids
            st.session_state['report_columns'] = st.multiselect(
                'Generate report for',
                options=all_col_ids,
                default=default_sel,
                help='Select column instances. Applies to both report types.',
            )
        st.session_state['project_name'] = st.text_input(
            'Project name (appears in report header)',
            value=st.session_state.get('project_name', ''),
            help='Optional. Passed as --pry-name.',
        )
        st.caption(
            '⚠️ Report generation includes P-M diagram export (slower). '
            'Uncheck when iterating quickly.'
        )

    run = st.button('▶ Run Checks', type='primary')
    if run:
        with st.spinner('Running calculations…'):
            try:
                _run_pipeline()
            except Exception as exc:
                st.error(f'Error: {exc}')
                return

    if '_results' not in st.session_state:
        st.info(
            'Complete the **Column Sections**, **Beam Sections**, and **Assembly** tabs, '
            'then click **▶ Run Checks**.'
        )
        return

    results  = st.session_state['_results']
    checks   = st.session_state['_checks']
    failures = st.session_state['_failures']

    n_ng   = sum(1 for r in checks if r['status'] == 'NG')
    n_warn = sum(1 for r in checks if r['status'] == 'WARNING')
    n_ok   = sum(1 for r in checks if r['status'] == 'OK')
    n_info = sum(1 for r in checks if r['status'] == 'INFO')
    n_cols = len({r['column_id'] for r in checks}) if checks else 0

    mc1, mc2, mc3, mc4 = st.columns(4)
    mc1.metric('🟢 OK',       n_ok)
    mc2.metric('🔴 NG',       n_ng)
    mc3.metric('🟡 Warnings', n_warn)
    mc4.metric('🔵 Info',     n_info)

    if n_ng > 0:
        st.error(f'{n_ng} FAILED check(s) across {n_cols} column instance(s) — see details below.')
    elif n_warn > 0:
        st.warning(f'All strength checks PASSED with {n_warn} warning(s) across {n_cols} instance(s).')
    else:
        st.success(f'All checks PASSED for all {n_cols} column instance(s).')

    try:
        import pandas as pd
        HAS_PANDAS = True
    except ImportError:
        HAS_PANDAS = False

    with st.expander('📊 Capacity & Demand by Column / Load Case', expanded=True):
        key_cols = [
            'column_id', 'load_case', 'damage_state',
            'phiPn0_kN', 'rho_long',
            'phiMn_x_kNm', 'phiMn_y_kNm',
            'phiVn_x_kN', 'phiVn_y_kN',
            'pm_ratio_x', 'pm_ratio_y',
            'shear_ratio_x', 'shear_ratio_y',
            'probable_shear_ratio_x', 'probable_shear_ratio_y',
            'asce41_rot_ratio_x', 'asce41_rot_ratio_y',
        ]
        if HAS_PANDAS:
            df = pd.DataFrame(results)
            avail = [c for c in key_cols if c in df.columns]
            st.dataframe(df[avail], use_container_width=True)
        else:
            st.json(results)

    if failures:
        with st.expander(f'❌ Failures & Warnings  ({len(failures)} items)', expanded=True):
            if HAS_PANDAS:
                st.dataframe(pd.DataFrame(failures), use_container_width=True)
            else:
                for row in failures:
                    icon = STATUS_ICON.get(row['status'], '⚪')
                    st.markdown(
                        f"{icon} **{row['column_id']} / {row['check_name']}** — "
                        f"provided={row['provided']}  required={row['required']}  "
                        f"({row['code_ref']})"
                    )

    with st.expander('🔍 All Checks (detailed)'):
        if HAS_PANDAS:
            df_all = pd.DataFrame(checks)
            df_all.insert(0, '', df_all['status'].map(lambda s: STATUS_ICON.get(s, '⚪')))
            st.dataframe(df_all, use_container_width=True)
        else:
            st.json(checks)

    st.subheader('Download Results')
    dc1, dc2, dc3 = st.columns(3)
    dc1.download_button(
        '⬇ column_results.csv', data=st.session_state['_csv_results'],
        file_name='column_results.csv', mime='text/csv',
    )
    dc2.download_button(
        '⬇ column_checks.csv', data=st.session_state['_csv_checks'],
        file_name='column_checks.csv', mime='text/csv',
    )
    dc3.download_button(
        '⬇ column_failures.csv', data=st.session_state['_csv_failures'],
        file_name='column_failures.csv', mime='text/csv',
    )

    pdf      = st.session_state.get('_pdf_bytes')
    pdf_name = st.session_state.get('_tex_filename') or 'report_memoria.pdf'
    pdf_det      = st.session_state.get('_pdf_det_bytes')
    pdf_det_name = st.session_state.get('_pdf_det_filename') or 'report_detailed.pdf'

    if pdf or pdf_det:
        st.subheader('📄 PDF Reports')
        dl1, dl2 = st.columns(2)
        if pdf:
            is_zip = pdf_name.endswith('.zip')
            dl1.download_button(
                '⬇ Summary report' + (' (.zip)' if is_zip else ' (.pdf)'),
                data=pdf,
                file_name=pdf_name,
                mime='application/zip' if is_zip else 'application/pdf',
                help='Concise report: input summary, capacities, checks, and P-M diagrams.',
            )
        if pdf_det:
            is_zip_det = pdf_det_name.endswith('.zip')
            dl2.download_button(
                '⬇ Detailed report' + (' (.zip)' if is_zip_det else ' (.pdf)'),
                data=pdf_det,
                file_name=pdf_det_name,
                mime='application/zip' if is_zip_det else 'application/pdf',
                help='Step-by-step calculations with equations — intended for learning and verification.',
            )
    elif st.session_state.get('report_requested'):
        st.warning('Report was requested but no PDF was generated. Check the calculation log.')

    with st.expander('🖥 Calculation log'):
        st.code(st.session_state.get('_stdout', ''))


# ─────────────────────────────────────────────────────────────────────────────
# Pipeline helpers
# ─────────────────────────────────────────────────────────────────────────────

def _run_pipeline() -> None:
    generate_report          = bool(st.session_state.get('report_requested', False))
    generate_detailed_report = bool(st.session_state.get('report_detailed_requested', False))
    project_name             = str(st.session_state.get('project_name', '')).strip()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        col_sec  = tmp / 'col_sections.csv'
        beam_sec = tmp / 'beam_sections.csv'
        col_beam = tmp / 'col_beam.csv'
        loads_f  = tmp / 'loads.csv'
        outdir   = tmp / 'out'
        outdir.mkdir()

        # Pre-generate section PNGs from live session state so the PDF report
        # contains exactly the sketch shown in the Column Sections preview tab.
        # pm_diagram.export_section_sketch will skip regenerating if the file exists.
        _sec_lookup = {s['section_id']: s for s in st.session_state['column_sections']}
        _sections_dir = outdir / 'sections'
        _sections_dir.mkdir(parents=True, exist_ok=True)
        for _asm in st.session_state['assemblies']:
            _sec = _sec_lookup.get(str(_asm.get('col_section_id', '')))
            if _sec is None:
                continue
            _slug = re.split(
                r'_chain|_st\d+|_story\d+',
                str(_asm['col_id']).strip(), maxsplit=1,
            )[0].replace('_', '')
            _fig = _draw_column_section(_sec)
            _fig.savefig(str(_sections_dir / f'{_slug}.png'), dpi=150, bbox_inches='tight')
            plt.close(_fig)

        _write_column_sections_csv(col_sec)
        _write_beam_sections_csv(beam_sec)
        _write_column_beam_csv(col_beam)
        _write_loads_csv(loads_f)

        cmd = [
            sys.executable, str(ROOT / 'main.py'),
            '--column-sections', str(col_sec),
            '--beam-sections',   str(beam_sec),
            '--column-beam',     str(col_beam),
            '--loads',           str(loads_f),
            '--outdir',          str(outdir),
        ]
        selected_cols = st.session_state.get('report_columns', [])
        all_col_ids   = [asm['col_id'] for asm in st.session_state['assemblies']]
        _all_selected = not selected_cols or set(selected_cols) >= set(all_col_ids)
        if generate_report:
            cmd += ['--report-all'] if _all_selected else ['--report-columns', ','.join(selected_cols)]
        if generate_detailed_report:
            cmd += ['--detailed-report-all'] if _all_selected else ['--detailed-report-columns', ','.join(selected_cols)]
        if (generate_report or generate_detailed_report) and project_name:
            cmd += ['--pry-name', project_name]
        if not generate_report and not generate_detailed_report:
            cmd += ['--skip-pm']

        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT))

        if proc.returncode != 0:
            raise RuntimeError(
                f'main.py exited with code {proc.returncode}.\n'
                f'{proc.stderr or proc.stdout}'
            )

        def _read(p: Path) -> list[dict]:
            with p.open(newline='', encoding='utf-8') as f:
                return list(csv.DictReader(f))

        st.session_state['_results']      = _read(outdir / 'column_results.csv')
        st.session_state['_checks']       = _read(outdir / 'column_checks.csv')
        st.session_state['_failures']     = _read(outdir / 'column_failures.csv')
        st.session_state['_stdout']       = proc.stdout
        st.session_state['_csv_results']  = (outdir / 'column_results.csv').read_text(encoding='utf-8')
        st.session_state['_csv_checks']   = (outdir / 'column_checks.csv').read_text(encoding='utf-8')
        st.session_state['_csv_failures'] = (outdir / 'column_failures.csv').read_text(encoding='utf-8')

        st.session_state['_tex_content']      = None
        st.session_state['_tex_filename']     = None
        st.session_state['_pdf_bytes']        = None
        st.session_state['_pdf_compiled']     = False
        st.session_state['_pdf_det_bytes']    = None
        st.session_state['_pdf_det_filename'] = None

        if generate_report:
            report_dir = outdir / 'latex_reports'
            # Summary reports (*_memoria.pdf)
            summary_pdfs = sorted(report_dir.glob('*_memoria.pdf')) if report_dir.exists() else []
            if len(summary_pdfs) == 1:
                st.session_state['_pdf_bytes']    = summary_pdfs[0].read_bytes()
                st.session_state['_tex_filename'] = summary_pdfs[0].name
                st.session_state['_pdf_compiled'] = True
            elif len(summary_pdfs) > 1:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for pf in summary_pdfs:
                        zf.write(pf, pf.name)
                st.session_state['_pdf_bytes']    = buf.getvalue()
                st.session_state['_tex_filename'] = 'column_reports.zip'
                st.session_state['_pdf_compiled'] = True
            # Detailed step-by-step reports (*_detailed.pdf)
            det_pdfs = sorted(report_dir.glob('*_detailed.pdf')) if report_dir.exists() else []
            if len(det_pdfs) == 1:
                st.session_state['_pdf_det_bytes']    = det_pdfs[0].read_bytes()
                st.session_state['_pdf_det_filename'] = det_pdfs[0].name
            elif len(det_pdfs) > 1:
                buf2 = io.BytesIO()
                with zipfile.ZipFile(buf2, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for pf in det_pdfs:
                        zf.write(pf, pf.name)
                st.session_state['_pdf_det_bytes']    = buf2.getvalue()
                st.session_state['_pdf_det_filename'] = 'column_reports_detailed.zip'


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    _favicon = ROOT / 'assets' / 'logo_browser.PNG'
    st.set_page_config(
        page_title='RC Column Checker',
        page_icon=str(_favicon) if _favicon.exists() else '🏗️',
        layout='wide',
        initial_sidebar_state='collapsed',
    )
    _init_state()

    _col_title, _col_logo = st.columns([3, 1])
    with _col_title:
        st.title('RC Column Checker')
        st.caption('ACI 318-25 / ASCE 41  ·  Interactive verification tool')
    with _col_logo:
        # Theme-aware logo: white artwork on dark mode, black artwork on light
        # mode (st.context.theme reflects the theme actually applied in the
        # browser and reruns the script when it changes).
        try:
            _is_dark = st.context.theme.type == 'dark'
        except Exception:
            _is_dark = False
        logo_path = ROOT / 'assets' / ('logo_white.png' if _is_dark else 'logo_black.png')
        if not logo_path.exists():
            logo_path = ROOT / 'assets' / 'Logo_horizontal_Torrefuerte.png'
        if logo_path.exists():
            st.markdown(
                '<p style="text-align:right; color:#999999; font-size:0.75rem; '
                'margin-bottom:2px;">powered by</p>',
                unsafe_allow_html=True,
            )
            st.image(str(logo_path), use_container_width=True)

    st.warning(
        f'**⚠️ Beta v{__version__} — not extensively validated.**  '
        'This application is under active development and **has not been exhaustively validated**. '
        'Results must be reviewed and verified by a qualified structural engineer '
        'before use in any real project. '
        'Torrefuerte-Estructural assumes no responsibility for the use of this tool.',
    )

    with st.expander('💾 Project file  —  save / load', expanded=False):
        _project_io_panel()

    st.markdown("""
<style>
/* ── Main navigation tabs ─────────────────────────────────────────────── */
.stTabs [data-baseweb="tab-list"] {
    gap: 3px;
    padding: 0 2px;
    border-bottom: 2px solid #d0d0d0;
}
.stTabs [data-baseweb="tab"] {
    height: auto;
    padding: 10px 26px;
    font-size: 1.05rem;
    font-weight: 700;
    letter-spacing: 0.01em;
    color: #666666;
    background-color: #f2f2f2;
    border-radius: 6px 6px 0 0;
    border: 1px solid #d8d8d8;
    border-bottom: none;
    margin-bottom: -2px;
    transition: background-color 0.15s, color 0.15s;
}
.stTabs [data-baseweb="tab"]:hover {
    color: #1a1a1a;
    background-color: #e6e6e6;
}
.stTabs [data-baseweb="tab"][aria-selected="true"] {
    color: #1a1a1a !important;
    background-color: #ffffff !important;
    border-color: #d0d0d0 !important;
    border-bottom: 3px solid #1a1a1a !important;
}
</style>
""", unsafe_allow_html=True)

    tab1, tab2, tab3, tab4 = st.tabs([
        '🏛️ Column Sections',
        '📏 Beam Sections',
        '🏗️ Assembly',
        '📊 Results',
    ])
    with tab1:
        tab_section()
    with tab2:
        tab_beams()
    with tab3:
        tab_assembly()
    with tab4:
        tab_results()

    st.markdown("""
<hr style="margin-top:2.5rem; border:none; border-top:1px solid #e0e0e0;">
<div style="text-align:center; color:#999999; font-size:0.78rem;
            padding:6px 0 20px 0; line-height:2.0;">
    &copy; 2026 &nbsp;<strong style="color:#666666;">Torrefuerte-Estructural</strong>
    &nbsp;&bull;&nbsp;
    <a href="https://www.torrefuerte.ec" target="_blank"
       style="color:#666666; text-decoration:none;">www.torrefuerte.ec</a>
    &nbsp;&bull;&nbsp; All rights reserved
    <br>
    <span style="font-size:0.72rem;">
        RC Column Verification Tool &mdash;
        ACI&nbsp;318-25&nbsp;/&nbsp;ASCE&nbsp;41 &mdash; Beta v""" + __version__ + """
    </span>
</div>
""", unsafe_allow_html=True)


if __name__ == '__main__':
    main()
