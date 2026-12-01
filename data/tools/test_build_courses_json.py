"""Tests for build_courses_json.py. Run from backend/: uv run pytest ../data/tools"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import build_courses_json  # noqa: E402
from build_courses_json import _resolve_unknown_refs  # noqa: E402


def test_bug_056_free_text_notes_show_each_courses_own_prerequisite_text(tmp_path, monkeypatch):
    # build() also writes the frontend's inferred-equivalents file; keep the test from touching the repo.
    monkeypatch.setattr(build_courses_json, "INFERRED_JSON", tmp_path / "inferredEquivalents.json")
    own = {
        r["course_number"].strip(): " ".join(r["prerequisites"].split())
        for r in build_courses_json.merge(build_courses_json.load_rows(), build_courses_json.defaultdict(list))
    }
    _, notes, _ = build_courses_json.build()
    items = notes["free-text prerequisites"]
    assert items
    wrong = []
    for item in items:
        head, text = item.split(": ", 1)
        code = head.removesuffix(" (mixed)")
        if text != own[code]:
            wrong.append(code)
    assert wrong == []


def test_bug_045_single_leading_term_marker():
    assert build_courses_json.terms_and_years("(I) Topics in...") == (["fall"], None)
    assert build_courses_json.terms_and_years("(II) Topics in...") == (["spring"], None)
    assert build_courses_json.terms_and_years("(S) Topics in...") == (["summer"], None)


def test_bug_045_multi_term_marker_sorts_fall_spring_summer():
    assert build_courses_json.terms_and_years("(S, I) Topics in...") == (["fall", "summer"], None)
    assert build_courses_json.terms_and_years("(I, II, S) Pilot course...") == (["fall", "spring", "summer"], None)


def test_bug_045_marker_after_an_equivalent_with_prefix():
    # CBEN511's real shape.
    assert build_courses_json.terms_and_years("Equivalent with CBEN411, (II) This course relates...")[0] == ["spring"]


def test_bug_045_explicit_even_or_odd_years():
    assert build_courses_json.terms_and_years("Offered in even years.") == (None, "even")
    assert build_courses_json.terms_and_years("Taught every other year. Offered in odd years.") == (None, "odd")


def test_bug_045_ambiguous_year_phrasing_is_left_unset():
    # "every other year"/"alternate years"/"every two years" never say which years, unlike "even"/"odd years".
    for text in ("Taught every other year.", "Offered in alternate years.", "Offered every two years."):
        assert build_courses_json.terms_and_years(text) == (None, None)


def test_bug_045_term_and_year_combo_with_no_leading_marker():
    # ROBO529/ROBO567's real shape: no "(I)"/"(II)" marker at all, only this sentence.
    assert build_courses_json.terms_and_years("Some description. Offered Spring semester of odd years.") == (["spring"], "odd")
    assert build_courses_json.terms_and_years("Offered fall semester, even years. 3 hours lecture.") == (["fall"], "even")


def test_bug_045_combo_phrasing_does_not_match_an_unrelated_mention_of_a_semester():
    # GEOL521's real shape: "a seminar in the spring semester" is part of the course, not a term restriction, and
    # the course's real year restriction ("alternate years") states no parity, so nothing is set from either phrase.
    terms, years = build_courses_json.terms_and_years(
        "(I, S) Field study ... Course involves a seminar in the spring semester that focuses on the geology ... "
        "Offered alternate years when student demand is sufficient."
    )
    assert terms == ["fall", "summer"]  # from the leading marker, not the unrelated "spring semester" mention
    assert years is None


def test_bug_045_no_signal_at_all():
    assert build_courses_json.terms_and_years("Introduction to widgets. 3 hours lecture; 3 semester hours.") == (None, None)


KNOWN = {"CSCI128", "CSCI102", "HASS100", "HASS327"}


def c(code):
    return {"type": "course", "code": code}


def AND(*of):
    return {"type": "AND", "of": list(of)}


def OR(*of):
    return {"type": "OR", "of": list(of)}


def exc(label):
    return {"type": "exception", "label": label}


def test_known_code_is_untouched():
    req = c("CSCI128")
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert resolved == req
    assert valid is True


def test_none_is_untouched():
    assert _resolve_unknown_refs(None, KNOWN) == (None, True)


def test_unknown_code_with_a_known_or_sibling_is_left_as_a_literal():
    # MATH225's real shape: OR(CSC128, CSCI102). CSC128 is harmless here because CSCI102 already
    # satisfies the OR, so it stays a dead-but-harmless course reference rather than becoming an
    # exception (which would make the validator raise exception_claimed even though the OR is met).
    req = OR(c("CSC128"), c("CSCI102"))
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert resolved == req
    assert valid is True


def test_unknown_code_alone_in_an_and_becomes_an_exception():
    # HASS330's real shape for one of its branches: a bare, required reference with no fallback.
    req = AND(c("HASS100"), c("CSM192"))
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert valid is True
    assert resolved["of"][0] == c("HASS100")
    assert resolved["of"][1]["type"] == "exception"
    assert "CSM192" in resolved["of"][1]["label"]


def test_or_with_no_known_branch_turns_every_branch_into_an_exception():
    req = OR(c("CSM191"), c("CSM192"))
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert valid is True
    assert all(child["type"] == "exception" for child in resolved["of"])


def test_existing_exception_is_already_valid_and_untouched():
    req = AND(c("HASS100"), exc("instructor consent"))
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert resolved == req
    assert valid is True


def test_nested_or_inside_and_resolves_independently():
    # AND( OR(unknown, known), bare unknown ): the inner OR is safe on its own and stays a
    # literal; the bare unknown sibling has no fallback and becomes an exception.
    req = AND(OR(c("CSC128"), c("CSCI102")), c("CSM192"))
    resolved, valid = _resolve_unknown_refs(req, KNOWN)
    assert valid is True
    assert resolved["of"][0] == OR(c("CSC128"), c("CSCI102"))
    assert resolved["of"][1]["type"] == "exception"
