"""
Unit tests for load_import.py — batch import of load combinations.

The ETABS axis convention under test is (M3, V2) -> one plane and (M2, V3) -> the
other, with compression reported as negative axial.
"""

import pytest

from load_import import (
    LoadImportError,
    detect_format,
    etabs_rows_to_cases,
    import_load_cases,
    native_rows_to_cases,
    parse_table,
    parse_text,
    story_tags,
)

NATIVE_TSV = (
    'load_case\tPu_kN\tMux_kNm\tMuy_kNm\tVux_kN\tVuy_kN\n'
    'Comb1\t1500.5\t120\t80\t45\t30\n'
    'Comb2\t-200\t60\t40\t20\t15\n'
)

ETABS_TSV = (
    'Story\tColumn\tUniqueName\tCombo\tStation\tP\tV2\tV3\tT\tM2\tM3\n'
    '\t\t\t\tm\tkN\tkN\tkN\tkN-m\tkN-m\tkN-m\n'
    "PISO 2\tC16\t1_1\tComb3D-5\t0\t-38547.5\t408.8\t404.9\t7.9\t222.3\t899.4\n"
    "PISO 2\tC16\t1_1\tComb3D-5\t3.3\t-38400.0\t408.8\t404.9\t7.9\t15.4\t278.4\n"
)


# ---------------------------------------------------------------------------
# detect_format
# ---------------------------------------------------------------------------

class TestDetectFormat:
    def test_native_by_pu(self):
        assert detect_format(['load_case', 'Pu_kN', 'Mux_kNm']) == 'native'

    def test_native_by_load_case_alone(self):
        assert detect_format(['load_case', 'Mux_kNm']) == 'native'

    def test_etabs(self):
        assert detect_format(['Story', 'Combo', 'Station', 'P', 'V2', 'V3', 'M2', 'M3']) == 'etabs'

    def test_detection_ignores_case_and_punctuation(self):
        assert detect_format([' story ', 'COMBO', 'Station', 'p', 'v2', 'v3', 'm2', 'm3']) == 'etabs'
        assert detect_format(['Load Case', 'PU_KN']) == 'native'

    def test_unknown_headers_explain_what_is_expected(self):
        with pytest.raises(LoadImportError) as exc:
            detect_format(['foo', 'bar'])
        assert 'Pu_kN' in str(exc.value) and 'ETABS' in str(exc.value)

    def test_etabs_forces_without_combo_is_not_etabs(self):
        # P/V2/M3 alone could be anything; the Story/Combo/Station context is required
        with pytest.raises(LoadImportError):
            detect_format(['P', 'V2', 'V3', 'M2', 'M3'])


# ---------------------------------------------------------------------------
# parse_text
# ---------------------------------------------------------------------------

class TestParseText:
    def test_tab_separated_paste(self):
        rows = parse_text(NATIVE_TSV)
        assert len(rows) == 2
        assert rows[0]['load_case'] == 'Comb1'

    def test_comma_separated(self):
        rows = parse_text('load_case,Pu_kN\nC1,100\nC2,200\n')
        assert [r['Pu_kN'] for r in rows] == ['100', '200']

    def test_semicolon_separated(self):
        rows = parse_text('load_case;Pu_kN\nC1;100\n')
        assert rows[0]['Pu_kN'] == '100'

    def test_skips_etabs_table_title_line(self):
        rows = parse_text('TABLE:  Design Forces\n' + NATIVE_TSV)
        assert len(rows) == 2
        assert rows[0]['load_case'] == 'Comb1'

    def test_drops_units_row_under_the_header(self):
        rows = parse_text(ETABS_TSV)
        assert len(rows) == 2                     # units row gone
        assert rows[0]['Combo'] == 'Comb3D-5'

    def test_windows_line_endings(self):
        rows = parse_text(NATIVE_TSV.replace('\n', '\r\n'))
        assert len(rows) == 2

    def test_blank_text_rejected(self):
        with pytest.raises(LoadImportError):
            parse_text('   \n  \n')

    def test_header_without_rows_rejected(self):
        with pytest.raises(LoadImportError):
            parse_text('load_case\tPu_kN\n')


# ---------------------------------------------------------------------------
# native_rows_to_cases
# ---------------------------------------------------------------------------

class TestNative:
    def test_values_and_defaults(self):
        cases, report = native_rows_to_cases(parse_text(NATIVE_TSV))
        assert report['format'] == 'native'
        assert len(cases) == 2
        assert cases[0]['Pu_kN'] == pytest.approx(1500.5)
        assert cases[0]['damage_state'] == 'CP'      # defaulted
        assert cases[0]['RotX'] == 0.0

    def test_tension_stays_negative(self):
        """Native input is already in the checker's sign convention — do not flip it."""
        cases, _ = native_rows_to_cases(parse_text(NATIVE_TSV))
        assert cases[1]['Pu_kN'] == pytest.approx(-200.0)

    def test_rotation_aliases_accepted(self):
        rows = parse_text('load_case,Pu_kN,RotX_rad,RotZ\nC1,100,0.005,0.007\n')
        cases, _ = native_rows_to_cases(rows)
        assert cases[0]['RotX'] == pytest.approx(0.005)
        assert cases[0]['RotY'] == pytest.approx(0.007)

    def test_missing_optional_columns_default_to_zero(self):
        cases, _ = native_rows_to_cases(parse_text('load_case,Pu_kN\nC1,100\n'))
        assert cases[0]['Muy_kNm'] == 0.0 and cases[0]['Vuy_kN'] == 0.0

    def test_thousands_separator_is_tolerated(self):
        cases, _ = native_rows_to_cases(parse_text('load_case,Pu_kN\nC1,"38,547.5"\n'))
        assert cases[0]['Pu_kN'] == pytest.approx(38547.5)

    def test_bad_number_names_the_row_and_field(self):
        with pytest.raises(LoadImportError) as exc:
            native_rows_to_cases(parse_text('load_case,Pu_kN\nC1,abc\n'))
        assert 'Pu_kN' in str(exc.value) and 'Row 2' in str(exc.value)

    def test_invalid_damage_state_rejected(self):
        with pytest.raises(LoadImportError) as exc:
            native_rows_to_cases(parse_text('load_case,Pu_kN,damage_state\nC1,100,XX\n'))
        assert 'damage_state' in str(exc.value)

    def test_duplicate_names_are_disambiguated(self):
        cases, report = native_rows_to_cases(parse_text('load_case,Pu_kN\nC1,100\nC1,200\n'))
        assert [c['load_case'] for c in cases] == ['C1', 'C1__2']
        assert report['renamed'] == 1


# ---------------------------------------------------------------------------
# etabs_rows_to_cases
# ---------------------------------------------------------------------------

class TestEtabs:
    def test_axis_mapping_and_sign(self):
        cases, report = etabs_rows_to_cases(parse_text(ETABS_TSV))
        assert report['format'] == 'etabs'
        c = cases[0]
        assert c['Pu_kN'] == pytest.approx(38547.5)     # -P -> compression positive
        assert c['Mux_kNm'] == pytest.approx(899.4)     # M3 pairs with V2
        assert c['Vux_kN'] == pytest.approx(408.8)
        assert c['Muy_kNm'] == pytest.approx(222.3)     # M2 pairs with V3
        assert c['Vuy_kN'] == pytest.approx(404.9)

    def test_swap_axes_keeps_the_m_v_pair_together(self):
        plain, _ = etabs_rows_to_cases(parse_text(ETABS_TSV))
        swapped, _ = etabs_rows_to_cases(parse_text(ETABS_TSV), swap_axes=True)
        assert swapped[0]['Mux_kNm'] == plain[0]['Muy_kNm']
        assert swapped[0]['Vux_kN'] == plain[0]['Vuy_kN']
        assert swapped[0]['Muy_kNm'] == plain[0]['Mux_kNm']
        assert swapped[0]['Vuy_kN'] == plain[0]['Vux_kN']

    def test_case_name_carries_station(self):
        cases, _ = etabs_rows_to_cases(parse_text(ETABS_TSV))
        assert cases[0]['load_case'] == 'Comb3D-5_st0'
        assert cases[1]['load_case'] == 'Comb3D-5_st3.3'

    def test_single_story_export_gets_no_story_prefix(self):
        cases, _ = etabs_rows_to_cases(parse_text(ETABS_TSV))
        assert not cases[0]['load_case'].startswith('P2_')

    def test_multi_story_export_prefixes_the_story(self):
        two = ETABS_TSV + "PISO 3\tC16\t1_2\tComb3D-5\t0\t-30000\t100\t100\t0\t50\t60\n"
        cases, report = etabs_rows_to_cases(parse_text(two))
        assert report['stories'] == ['PISO 2', 'PISO 3']
        assert {c['load_case'] for c in cases} == {
            'P2_Comb3D-5_st0', 'P2_Comb3D-5_st3.3', 'P3_Comb3D-5_st0'}

    def test_identical_duplicate_rows_are_dropped(self):
        dup = ETABS_TSV + ETABS_TSV.splitlines()[2] + '\n'
        cases, report = etabs_rows_to_cases(parse_text(dup))
        assert report['duplicates_dropped'] == 1
        assert len(cases) == 2

    def test_ends_only_drops_intermediate_stations(self):
        mid = (ETABS_TSV.rstrip('\n') + '\n'
               "PISO 2\tC16\t1_1\tComb3D-5\t1.65\t-38470\t408.8\t404.9\t7.9\t100\t500\n")
        allst, _ = etabs_rows_to_cases(parse_text(mid))
        ends, _ = etabs_rows_to_cases(parse_text(mid), ends_only=True)
        assert len(allst) == 3 and len(ends) == 2
        assert {c['load_case'] for c in ends} == {'Comb3D-5_st0', 'Comb3D-5_st3.3'}

    def test_rotations_default_to_zero(self):
        """ETABS element forces carry no plastic rotations, so they come in at zero."""
        cases, _ = etabs_rows_to_cases(parse_text(ETABS_TSV))
        assert cases[0]['RotX'] == 0.0 and cases[0]['RotY'] == 0.0


# ---------------------------------------------------------------------------
# story_tags  —  the prime-collision problem
# ---------------------------------------------------------------------------

class TestStoryTags:
    def test_primes_do_not_collapse_onto_each_other(self):
        tags = story_tags(['SUBSUELO 1', "SUBSUELO 1'", "SUBSUELO 1''"])
        assert len(set(tags.values())) == 3
        assert tags['SUBSUELO 1'] == 'SUBSUELO1'
        assert tags["SUBSUELO 1'"] == 'SUBSUELO1P'
        assert tags["SUBSUELO 1''"] == 'SUBSUELO1PP'

    def test_piso_is_abbreviated(self):
        assert story_tags(['PISO 2'])['PISO 2'] == 'P2'

    def test_spaces_and_symbols_are_stripped(self):
        assert story_tags(['Planta baja'])['Planta baja'] == 'Plantabaja'

    def test_empty_story_name_gets_a_placeholder(self):
        assert story_tags([''])[''] == 'ST'


# ---------------------------------------------------------------------------
# import_load_cases — front door
# ---------------------------------------------------------------------------

class TestFrontDoor:
    def test_routes_native_text(self):
        cases, report = import_load_cases(NATIVE_TSV)
        assert report['format'] == 'native' and len(cases) == 2

    def test_routes_etabs_text(self):
        cases, report = import_load_cases(ETABS_TSV)
        assert report['format'] == 'etabs' and len(cases) == 2

    def test_accepts_bytes_from_an_upload(self):
        cases, _ = import_load_cases(NATIVE_TSV.encode('utf-8'), 'cargas.csv')
        assert len(cases) == 2

    def test_accepts_utf8_bom(self):
        cases, _ = import_load_cases(NATIVE_TSV.encode('utf-8-sig'), 'cargas.csv')
        assert cases[0]['load_case'] == 'Comb1'

    def test_every_case_has_the_full_schema(self):
        """The grid and the CSV writer both assume all nine keys are present."""
        for payload in (NATIVE_TSV, ETABS_TSV):
            cases, _ = import_load_cases(payload)
            for case in cases:
                assert set(case) == {'load_case', 'Pu_kN', 'Mux_kNm', 'Muy_kNm',
                                     'Vux_kN', 'Vuy_kN', 'RotX', 'RotY', 'damage_state'}
