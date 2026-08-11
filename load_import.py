"""
load_import.py
==============
Batch import of load combinations for a column instance.

Two shapes are understood:

* **native** — the checker's own columns (``load_case``, ``Pu_kN``, ``Mux_kNm``, …),
  i.e. what the app itself writes out.
* **etabs**  — a raw "Element Forces - Columns" export, pasted or uploaded straight
  from ETABS with no manual re-arranging.

Everything here is plain Python so it can be unit tested and reused from both the
Streamlit app and the command line.

ETABS axis convention
---------------------
In ETABS the moment and shear acting in the same plane are ``(M3, V2)`` and
``(M2, V3)``.  This was verified numerically against the project exports: for the
1000x1400 column M3 runs 1292 -> 278 kN-m over 1.8 m, so dM/L = 563 kN, matching
V2max = 551 kN; while M2 runs 222 -> 15 kN-m, giving 115 kN against V3max = 112 kN.

The solver measures axis ``x`` with ``d = h - cover`` (see
``section_capacity.shear_capacity_base``), so ``Mux``/``Vux`` bend about the depth
``h``.  Following the standard ETABS convention that M3 is major-axis bending, the
default mapping is::

    Pu = -P      Mux = |M3|   Vux = |V2|      Muy = |M2|   Vuy = |V3|

``swap_axes=True`` flips which plane is called x, always keeping the M-V pair together.
"""
from __future__ import annotations

import csv
import io
import math
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

ETABS_SHEET = 'Element Forces - Columns'
ETABS_COLUMNS = ['Story', 'Column', 'UniqueName', 'Combo', 'Station',
                 'P', 'V2', 'V3', 'T', 'M2', 'M3']
# ETABS xlsx exports carry three header rows: table title, field names, units.
ETABS_HEADER_ROWS = 3

NATIVE_NUMERIC = ['Pu_kN', 'Mux_kNm', 'Muy_kNm', 'Vux_kN', 'Vuy_kN']
DAMAGE_STATES = ('IO', 'LS', 'CP')

CASE_TEMPLATE: Dict[str, Any] = {
    'load_case': 'U1', 'Pu_kN': 0.0, 'Mux_kNm': 0.0, 'Muy_kNm': 0.0,
    'Vux_kN': 0.0, 'Vuy_kN': 0.0, 'RotX': 0.0, 'RotY': 0.0, 'damage_state': 'CP',
}


class LoadImportError(ValueError):
    """Raised with a message meant to be shown straight to the user."""


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------

def _norm(name: object) -> str:
    return re.sub(r'[^a-z0-9]', '', str(name).strip().lower())


def detect_format(headers: Sequence[object]) -> str:
    """``'etabs'`` or ``'native'``; raises with a helpful message otherwise."""
    seen = {_norm(h) for h in headers}

    etabs_forces = {'p', 'v2', 'v3', 'm2', 'm3'}
    if etabs_forces <= seen and ({'combo', 'story', 'station'} & seen):
        return 'etabs'
    if {'pukn', 'loadcase'} & seen:
        return 'native'

    raise LoadImportError(
        'Unrecognised table. Expected either the checker columns '
        '(load_case, Pu_kN, Mux_kNm, Muy_kNm, Vux_kN, Vuy_kN) or a raw ETABS '
        '"Element Forces - Columns" export (Story, Combo, Station, P, V2, V3, M2, M3). '
        f'Found: {", ".join(str(h) for h in headers) or "no header row"}'
    )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _sniff_delimiter(text: str) -> str:
    """Excel copies as TSV; files are usually CSV. Pick whichever wins on line 1."""
    first = next((ln for ln in text.splitlines() if ln.strip()), '')
    counts = {d: first.count(d) for d in ('\t', ';', ',')}
    best = max(counts, key=counts.get)
    return best if counts[best] else ','


def parse_text(text: str) -> List[Dict[str, object]]:
    """Parse pasted or uploaded delimited text into a list of dicts.

    Handles the ETABS xlsx-to-clipboard shape too: if the first line is the table
    title rather than a header row, it is skipped, and a units row right below the
    header is dropped.
    """
    text = text.replace('\r\n', '\n').replace('\r', '\n').strip('\n')
    if not text.strip():
        raise LoadImportError('Nothing to import — the text is empty.')

    lines = [ln for ln in text.split('\n') if ln.strip()]

    # An ETABS paste often starts with "TABLE:  Design Forces"; the real header follows.
    # Drop it before sniffing the delimiter, since the title line has none.
    if lines and _norm(lines[0]).startswith('table'):
        lines = lines[1:]
    if not lines:
        raise LoadImportError('The table has a title but no rows.')

    body = '\n'.join(lines)
    rows = list(csv.DictReader(io.StringIO(body), delimiter=_sniff_delimiter(body)))
    if not rows:
        raise LoadImportError('The table has a header but no data rows.')

    # ETABS puts a units row ("m", "kN", "kN-m") right under the header. Only look for
    # it on ETABS-shaped tables: on a native table a stray non-numeric value is a data
    # error the user needs to hear about, not a row to silently swallow.
    if _has_etabs_force_columns(rows[0]) and _looks_like_units_row(rows[0]):
        rows = rows[1:]
    if not rows:
        raise LoadImportError('The table has a header but no data rows.')
    return rows


def _has_etabs_force_columns(row: Dict[str, object]) -> bool:
    return {'p', 'v2', 'v3', 'm2', 'm3'} <= {_norm(k) for k in row}


def _looks_like_units_row(row: Dict[str, object]) -> bool:
    """True when none of the force columns hold a number — i.e. it is a units caption."""
    numeric_like = text_like = 0
    for key, value in row.items():
        if _norm(key) not in {'p', 'v2', 'v3', 'm2', 'm3', 'station'}:
            continue
        raw = str(value or '').strip()
        if not raw:
            continue
        try:
            float(raw.replace(',', ''))
            numeric_like += 1
        except ValueError:
            text_like += 1
    return text_like > 0 and numeric_like == 0


def parse_xlsx(data: bytes) -> List[Dict[str, object]]:
    """Read an ETABS .xlsx export. Needs openpyxl (listed in requirements.txt)."""
    try:
        import openpyxl
    except ImportError as exc:                                  # pragma: no cover
        raise LoadImportError(
            'Reading .xlsx needs the openpyxl package. Install it, or export the '
            'table to .csv and upload that instead.'
        ) from exc

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = ETABS_SHEET if ETABS_SHEET in wb.sheetnames else wb.sheetnames[0]
        ws = wb[sheet]
        if sheet == ETABS_SHEET:
            rows = []
            for i, r in enumerate(ws.iter_rows(values_only=True)):
                if i < ETABS_HEADER_ROWS or r[0] is None:
                    continue
                rows.append(dict(zip(ETABS_COLUMNS, r[:len(ETABS_COLUMNS)])))
            if not rows:
                raise LoadImportError(f"Sheet '{sheet}' has no data rows.")
            return rows

        # Unknown sheet: treat the first non-empty row as the header.
        grid = [r for r in ws.iter_rows(values_only=True) if any(c is not None for c in r)]
        if len(grid) < 2:
            raise LoadImportError(f"Sheet '{sheet}' has no data rows.")
        header = [str(c) if c is not None else '' for c in grid[0]]
        return [dict(zip(header, r)) for r in grid[1:]]
    finally:
        wb.close()


def parse_table(data: bytes | str, filename: str = '') -> List[Dict[str, object]]:
    """Entry point: bytes from an upload or text from the paste box -> list of dicts."""
    if isinstance(data, bytes):
        if filename.lower().endswith(('.xlsx', '.xlsm')):
            return parse_xlsx(data)
        try:
            data = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            data = data.decode('latin-1')
    return parse_text(data)


# ---------------------------------------------------------------------------
# Conversion — native
# ---------------------------------------------------------------------------

def _pick(row: Dict[str, object], *aliases: str) -> object:
    """Fetch a value by any of its accepted header spellings."""
    lookup = {_norm(k): v for k, v in row.items()}
    for alias in aliases:
        if _norm(alias) in lookup:
            return lookup[_norm(alias)]
    return None


def _to_float(value: object, field: str, row_no: int, default: float | None = None) -> float:
    raw = str(value if value is not None else '').strip().replace(',', '')
    if not raw:
        if default is not None:
            return default
        raise LoadImportError(f'Row {row_no}: {field} is empty.')
    try:
        out = float(raw)
    except ValueError:
        raise LoadImportError(f"Row {row_no}: {field} is not a number ('{value}').") from None
    if not math.isfinite(out):
        raise LoadImportError(f'Row {row_no}: {field} is not a finite number.')
    return out


def _unique_names(cases: List[Dict[str, Any]]) -> int:
    """Force unique load_case names in place; returns how many had to be renamed."""
    taken: set[str] = set()
    renamed = 0
    for case in cases:
        name = str(case['load_case']).strip() or 'CASE'
        if name in taken:
            n = 2
            while f'{name}__{n}' in taken:
                n += 1
            name = f'{name}__{n}'
            renamed += 1
        taken.add(name)
        case['load_case'] = name
    return renamed


def native_rows_to_cases(rows: Iterable[Dict[str, object]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Rows already using the checker's column names -> load cases."""
    cases: List[Dict[str, Any]] = []
    for i, row in enumerate(rows, start=2):
        name = str(_pick(row, 'load_case', 'Combo', 'case') or f'U{i - 1}').strip()
        damage = str(_pick(row, 'damage_state', 'damage') or 'CP').strip().upper() or 'CP'
        if damage not in DAMAGE_STATES:
            raise LoadImportError(
                f"Row {i}: damage_state must be one of {', '.join(DAMAGE_STATES)}, got '{damage}'."
            )
        case = dict(CASE_TEMPLATE)
        case.update(
            load_case=name or f'U{i - 1}',
            Pu_kN=_to_float(_pick(row, 'Pu_kN', 'Pu'), 'Pu_kN', i, 0.0),
            Mux_kNm=_to_float(_pick(row, 'Mux_kNm', 'Mux'), 'Mux_kNm', i, 0.0),
            Muy_kNm=_to_float(_pick(row, 'Muy_kNm', 'Muy'), 'Muy_kNm', i, 0.0),
            Vux_kN=_to_float(_pick(row, 'Vux_kN', 'Vux'), 'Vux_kN', i, 0.0),
            Vuy_kN=_to_float(_pick(row, 'Vuy_kN', 'Vuy'), 'Vuy_kN', i, 0.0),
            # Same rotation aliases io_utils.read_loads_csv already tolerates.
            RotX=_to_float(_pick(row, 'RotX', 'RotX_rad'), 'RotX', i, 0.0),
            RotY=_to_float(_pick(row, 'RotY', 'RotY_rad', 'RotZ', 'RotZ_rad'), 'RotY', i, 0.0),
            damage_state=damage,
        )
        cases.append(case)

    if not cases:
        raise LoadImportError('No rows to import.')
    renamed = _unique_names(cases)
    return cases, {'format': 'native', 'rows_read': len(cases), 'cases': len(cases),
                   'duplicates_dropped': 0, 'renamed': renamed, 'stories': []}


# ---------------------------------------------------------------------------
# Conversion — ETABS
# ---------------------------------------------------------------------------

def story_tags(stories: Sequence[str]) -> Dict[str, str]:
    """Short, unique tag per story to prefix the load-case name.

    ETABS distinguishes mezzanines with primes ("SUBSUELO 1", "SUBSUELO 1'",
    "SUBSUELO 1''"), so the quotes cannot simply be stripped — all three would
    collapse onto the same tag. Each quote becomes a 'P' (for prime).
    """
    tags: Dict[str, str] = {}
    used: set[str] = set()
    for story in sorted({str(s) for s in stories}):
        base = str(story).replace('PISO', 'P').replace("'", 'P')
        tag = ''.join(ch for ch in base if ch.isalnum()) or 'ST'
        candidate, n = tag, 2
        while candidate in used:
            candidate, n = f'{tag}_{n}', n + 1
        used.add(candidate)
        tags[str(story)] = candidate
    return tags


def etabs_rows_to_cases(rows: Iterable[Dict[str, object]], *, ends_only: bool = False,
                        swap_axes: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Raw ETABS element forces -> load cases.

    ``ends_only`` keeps just the first and last station of each story: the moment
    varies linearly between them and the axial barely moves, so the intermediate
    stations never govern and only inflate the case count.
    """
    raw = list(rows)
    if not raw:
        raise LoadImportError('No rows to import.')

    # Some exports repeat identical rows (the element appears twice in the selection).
    # Drop only rows identical across every field; rows sharing a key but differing in
    # forces are kept and disambiguated by name below.
    seen: set[tuple] = set()
    unique: List[Dict[str, object]] = []
    for row in raw:
        key = tuple(str(_pick(row, c)) for c in ETABS_COLUMNS)
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    dropped = len(raw) - len(unique)

    stations_by_story: Dict[str, set] = {}
    for i, row in enumerate(unique, start=2):
        story = str(_pick(row, 'Story') or '')
        stations_by_story.setdefault(story, set()).add(
            round(_to_float(_pick(row, 'Station'), 'Station', i, 0.0), 4))

    keep: Dict[str, set] = {}
    for story, sts in stations_by_story.items():
        ordered = sorted(sts)
        keep[story] = {ordered[0], ordered[-1]} if ends_only else set(ordered)

    tags = story_tags(list(stations_by_story))
    multi_story = len(stations_by_story) > 1

    cases: List[Dict[str, Any]] = []
    for i, row in enumerate(unique, start=2):
        story = str(_pick(row, 'Story') or '')
        station = round(_to_float(_pick(row, 'Station'), 'Station', i, 0.0), 4)
        if station not in keep[story]:
            continue

        m3 = abs(_to_float(_pick(row, 'M3'), 'M3', i, 0.0))
        m2 = abs(_to_float(_pick(row, 'M2'), 'M2', i, 0.0))
        v2 = abs(_to_float(_pick(row, 'V2'), 'V2', i, 0.0))
        v3 = abs(_to_float(_pick(row, 'V3'), 'V3', i, 0.0))
        mux, vux, muy, vuy = (m2, v3, m3, v2) if swap_axes else (m3, v2, m2, v3)

        combo = str(_pick(row, 'Combo') or f'C{i - 1}').strip()
        prefix = f'{tags[story]}_' if multi_story else ''
        case = dict(CASE_TEMPLATE)
        case.update(
            load_case=f'{prefix}{combo}_st{station:g}',
            # ETABS reports compression as negative axial; the checker wants it positive.
            Pu_kN=round(-_to_float(_pick(row, 'P'), 'P', i, 0.0), 1),
            Mux_kNm=round(mux, 1), Muy_kNm=round(muy, 1),
            Vux_kN=round(vux, 1), Vuy_kN=round(vuy, 1),
        )
        cases.append(case)

    if not cases:
        raise LoadImportError('Every row was filtered out — nothing to import.')

    renamed = _unique_names(cases)
    return cases, {
        'format': 'etabs', 'rows_read': len(raw), 'cases': len(cases),
        'duplicates_dropped': dropped, 'renamed': renamed,
        'stations_per_story': {s: len(v) for s, v in stations_by_story.items()},
        'stories': sorted(stations_by_story),
    }


# ---------------------------------------------------------------------------
# Front door
# ---------------------------------------------------------------------------

def import_load_cases(data: bytes | str, filename: str = '', *, ends_only: bool = False,
                      swap_axes: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Parse a file or a pasted block and convert it to load cases.

    Returns ``(cases, report)``; ``report`` carries the counts and notes worth
    showing to the user before they commit the import.
    """
    rows = parse_table(data, filename)
    fmt = detect_format(list(rows[0].keys()))
    if fmt == 'etabs':
        return etabs_rows_to_cases(rows, ends_only=ends_only, swap_axes=swap_axes)
    return native_rows_to_cases(rows)
