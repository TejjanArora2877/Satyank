"""
Mathematical-equivalence checks (backend/app/services/grading/math_equivalence.py).

Pure tests: no models, no database. Each case is a reference answer, a student answer
and, where it matters, the retrieved passage that says which symbols are constants.
"""
import time

import pytest

from backend.app.services.grading.math_equivalence import (
    EQUIVALENT,
    NOT_EQUIVALENT,
    UNIT_ISSUE,
    UNPARSABLE,
    best_match,
    build_math_context,
    declared_parameters,
    extract_math,
    has_substantive_math,
    normalize_notation,
    parse_unit,
    safe_parse,
)

GRADIENT_PASSAGE = "The equation of a straight line is y = mx + c, where m is the gradient and c is the y-intercept."


def check(reference, student, passage="", question=""):
    ctx = build_math_context(
        question=question, criterion_description=reference, citation_snippets=[passage] if passage else []
    )
    return best_match(extract_math(reference), extract_math(student), ctx)


EQUIVALENT_CASES = [
    # The problem statement's case: other names for the line's constants
    ("y = mx + c", "y = ax + b", GRADIENT_PASSAGE),
    ("y = mx + c", "The line is y = ax + b, where a is the gradient.", ""),
    ("y = mx + c", "f(x) = ax + b", GRADIENT_PASSAGE),
    # Rearranged, scaled and reparametrised forms
    ("y = mx + c", "y - c = mx", ""),
    ("y = mx + c", "2y = 2mx + 2c", ""),
    ("y = mx + c", "y = k(x - h)", ""),
    ("v = u + at", "v = at + u", ""),
    ("v = u + at", "v = v0 + at", "where u is the initial velocity"),
    ("y = ax^2 + bx + c", "y = px^2 + qx + r", ""),
    ("F = ma", "F = m a", ""),
    ("PV = nRT", "P = nRT/V", ""),
    ("P = IV", "P = VI", ""),
    ("E = mc^2", "E = m c²", ""),
    # Algebraic identities and notation
    ("(x+1)^2", "x^2 + 2x + 1", ""),
    (r"\frac{x}{2}", "0.5x", ""),
    (r"$\frac{x^{2} - 1}{x - 1}$", "x + 1", ""),
    (r"\(\sqrt{9x}\)", "3sqrt(x)", ""),
    ("sin^2 x + cos^2 x", "1", ""),
    ("y = 3x^2 + 2", "y = 2 + 3x²", ""),
    # Numbers: rounding, exact values, units, scientific notation
    ("1/3", "0.333", ""),
    ("pi", "3.14", ""),
    ("x = -1/2", "x = -0.5", ""),
    ("2.5 m", "250 cm", ""),
    ("9.8 m/s^2", "980 cm/s^2", ""),
    ("a = 2.5 m/s^2", "the acceleration is 2.50 m/s²", ""),
    (r"3.0 \times 10^{8} m/s", "3e8 m/s", ""),
    ("12.5%", "0.125", ""),
    ("x = 4", "x = 4.0", ""),
    ("x = 2 and x = 3", "x = 3, x = 2", ""),
]


@pytest.mark.parametrize("reference,student,passage", EQUIVALENT_CASES)
def test_equivalent_forms_are_accepted(reference, student, passage):
    result = check(reference, student, passage)
    assert result.status == EQUIVALENT, (reference, student, result)


NOT_EQUIVALENT_CASES = [
    ("y = 2x + 3", "y = 3x + 2"),        # a specific line must match by value
    ("y = mx + c", "y = x^2"),           # not a straight line
    ("y = mx + c", "y = mx"),            # a narrower family: every line through the origin
    ("v = u + at", "v = a + ut"),        # names the reference uses keep their meaning
    ("y = mx + c", "y = cx + m"),
    ("x = 4", "x = 5"),
    ("x = 2 and x = 3", "x = 2"),        # every expected root is needed
    ("2.5 m", "25 cm"),
    ("pi", "3.1"),                       # two figures is not enough to show pi
    # Several answers to one unknown: the last one counts
    ("x = 3.5", "x = 2 or x = 3.5 or x = 7"),
    # Equal only for positive values: sqrt(x^2 + 2x + 1) is |x + 1|
    (r"\(\sqrt{x^{2} + 2x + 1}\)", "x + 1"),
]


@pytest.mark.parametrize("reference,student", NOT_EQUIVALENT_CASES)
def test_different_answers_are_rejected(reference, student):
    result = check(reference, student, GRADIENT_PASSAGE)
    assert result.status == NOT_EQUIVALENT, (reference, student, result)


@pytest.mark.parametrize("reference,student", [
    ("F = ma", "F = mv"),
    ("E = mc^2", "E = mv^2"),
    ("v = u + at", "v = u + bt"),
    ("v = u + at", "v = v0 + at"),       # without "u is the initial velocity"
])
def test_physics_symbols_are_not_renamed_on_a_guess(reference, student):
    # No passage declares these letters constants, so each one keeps its meaning
    assert check(reference, student).status == NOT_EQUIVALENT


def test_renamed_parameters_report_the_mapping():
    result = check("y = mx + c", "y = ax + b", GRADIENT_PASSAGE)
    assert result.method == "renamed parameters"
    assert result.mapping == {"a": "m", "b": "c"}


def test_reparametrised_family_reports_how():
    result = check("y = mx + c", "y = k(x - h)")
    assert result.method == "same family of forms"
    # Student symbol -> reference expression, the direction renamed parameters use (a->m)
    assert result.mapping == {"k": "m", "h": "-c/m"}


def test_missing_unit_is_a_unit_issue():
    result = check("2.5 m", "2.5")
    assert result.status == UNIT_ISSUE
    assert "unit m" in result.note


def test_wrong_dimension_with_right_number_is_a_unit_issue():
    assert check("2.5 m", "2.5 s").status == UNIT_ISSUE


def test_rounding_instruction_from_the_question():
    ctx = build_math_context(question="Give your answer to 2 s.f.", criterion_description="x = 3.14159")
    assert best_match(extract_math("x = 3.14159"), extract_math("x = 3.1"), ctx).status == EQUIVALENT
    ctx = build_math_context(question="Give your answer to 2 decimal places.")
    assert best_match(extract_math("x = 3.14159"), extract_math("x = 3.14"), ctx).status == EQUIVALENT
    assert best_match(extract_math("x = 3.14159"), extract_math("x = 3.15"), ctx).status == NOT_EQUIVALENT


def test_symbol_roles_come_from_the_retrieved_passage():
    assert declared_parameters([GRADIENT_PASSAGE]) == {"m", "c"}
    assert declared_parameters(["for constants a and b"]) == {"a", "b"}
    # A specific line stays specific unless a passage says its letter is a constant
    assert check("y = 2x + c", "y = 2x + d").status == NOT_EQUIVALENT
    assert check("y = 2x + c", "y = 2x + d", "where c is a constant").status == EQUIVALENT


def test_prose_numbers_are_not_compared_with_an_equation():
    result = check("y = mx + c", "Students in 1990 used 5 in total")
    assert result.status == UNPARSABLE


def test_detection_ignores_counts_and_big_o():
    assert not has_substantive_math("Lists 3 examples of normalisation")
    assert not has_substantive_math("Explains why merge sort is O(n log n)")
    assert extract_math("Time complexity is O(n log n)") == []
    assert has_substantive_math("States that y = mx + c")
    assert has_substantive_math("The answer is 2.5 m")


def test_latex_and_unicode_notation():
    assert normalize_notation(r"\frac{a}{b}").replace(" ", "") == "((a)/(b))"
    assert safe_parse(normalize_notation("3 × 4 − 2")) == 10
    assert safe_parse(normalize_notation("x²")) == safe_parse("x^2")
    assert safe_parse(normalize_notation("sin^2 x")) == safe_parse("sin(x)^2")


def test_compound_units():
    factor, dims = parse_unit("km/h")
    assert factor == pytest.approx(1000 / 3600)
    assert dims == (1, 0, -1, 0, 0, 0, 0)
    assert parse_unit("apples") is None


@pytest.mark.parametrize("hostile", [
    "__import__('os').system('echo hi')",
    "().__class__.__bases__",
    "x.__class__",
    "lambda: 1",
    "open('secrets.txt')",
    "x" * 10_000,
])
def test_hostile_input_is_never_evaluated(hostile):
    assert safe_parse(hostile) is None


@pytest.mark.parametrize("huge", ["10^10^10", "9^9^9^9", "x^(10^100)", "(x+1)^1000000", "10^1000000"])
def test_huge_powers_are_refused_quickly(huge):
    t0 = time.perf_counter()
    assert safe_parse(huge) is None
    assert time.perf_counter() - t0 < 0.5


def test_checks_are_fast():
    t0 = time.perf_counter()
    for reference, student, passage in EQUIVALENT_CASES:
        check(reference, student, passage)
    assert time.perf_counter() - t0 < 10


def test_a_corrected_final_answer_counts():
    assert check("x = 3.5", "x = 7, no wait, x = 3.5").status == EQUIVALENT
    assert check("x = 2 and x = 3", "x = 3, x = 2").status == EQUIVALENT
    # Working before the answer is not a competing answer
    assert check("v = 10 m/s", "u = 0 so v = 0 + 2(5) = 10 and v = 1000 cm/s").status == EQUIVALENT


def test_stray_numbers_in_prose_are_no_verdict():
    assert check("2.5%", "In 1990 the economy grew in 3 sectors").status == UNPARSABLE


def test_physics_wording_is_not_a_rounding_instruction():
    ctx = build_math_context(question="A ball falls for 1 s from rest. Find its speed.")
    assert ctx.sig_figs is None and ctx.decimal_places is None
    assert check("v = 9.8 m/s", "v = 14 m/s", question="A ball falls for 1 s from rest.").status == NOT_EQUIVALENT
    for phrase, sf in [("to 3 s.f.", 3), ("to 3 sf", 3), ("to 2 sig figs", 2), ("to 4 significant figures", 4)]:
        assert build_math_context(question=phrase).sig_figs == sf, phrase
    assert build_math_context(question="to 2 d.p.").decimal_places == 2
    assert build_math_context(question="taking 2 dps of data").decimal_places is None


@pytest.mark.parametrize("huge", [
    "(a+b+c+d+e+f+g+h+k)^30",
    "(a+b+c)^20 * (d+e+f)^20",
    "1/(a+b+c+d+e)^25",
])
def test_expansion_blowups_are_refused_quickly(huge):
    t0 = time.perf_counter()
    assert safe_parse(huge) is None
    assert check("y = 2x + 3", f"The answer is {huge}").status == UNPARSABLE
    assert time.perf_counter() - t0 < 2



# ---------------------------------------------------------------------------
# Second review: each case reproduces a reported bug
# ---------------------------------------------------------------------------

def test_a_later_example_in_another_sentence_is_not_the_final_answer():
    # Bug 1: a correct answer followed by an example used to score 0
    assert check("y = mx + c", "The line is y = mx + c. For example y = 2x + 1 has gradient 2.").status == EQUIVALENT
    assert check("2.5 m", "The rope is 2.5 m long, leaving a 0.5 m offset.").status == EQUIVALENT
    # Hedging inside one sentence is still the last answer that counts
    assert check("x = 3.5", "x = 2 or x = 3.5 or x = 7").status == NOT_EQUIVALENT


def test_unrelated_math_is_no_verdict():
    # Bug 2: E = mc^2 is no attempt at y = mx + c, so the worded answer goes to NLI
    result = check("y = mx + c", "the equation is y equals m times x plus c. Separately E = mc^2.")
    assert result.status == UNPARSABLE
    # An attempt at the same unknown is still a wrong answer
    assert check("y = mx + c", "y = x^2").status == NOT_EQUIVALENT


@pytest.mark.parametrize("text,expected_kind", [
    ("y = 5h", "equation"),        # a coefficient and a symbol, not 5 hours
    ("A = 2m", "equation"),
    ("v = 9.8m/s", "number"),       # compound units may be written without a space
    ("d = 250cm", "number"),
    ("t = 5 h", "number"),
])
def test_one_letter_units_need_a_space(text, expected_kind):
    # Bug 5
    assert [it.kind for it in extract_math(text)] == [expected_kind]


def test_algebra_is_not_matched_against_a_unit_conversion():
    assert check("A = 2m", "A = 200 cm").status != EQUIVALENT
    assert check("d = 3h", "d = 10800 s").status != EQUIVALENT


def test_coordinate_pairs_keep_their_commas():
    # Bug 6
    values = [it.quantity.value for it in extract_math("coordinates (2,100) and (3,400)")]
    assert 2100 not in values and 3400 not in values
    assert [it.quantity.value for it in extract_math("It cost 1,000,000 dollars")] == [1_000_000]


def test_an_implicit_equation_is_solved_for_its_label():
    # Bug 7: y = (y + 2x)/2 means y = 2x
    assert check("y = (y + 2x)/2", "2x").status == EQUIVALENT
    assert check("y = (y + 2x)/2", "y = 2x").status == EQUIVALENT


@pytest.mark.parametrize("reference,student", [
    ("y = 2x", "y = 2sqrt(x^2)"),
    ("y = x^2 - 1", "y = (x - 1)abs(x + 1)"),
])
def test_forms_equal_only_for_positive_values_are_rejected(reference, student):
    # Bug 8
    assert check(reference, student).status == NOT_EQUIVALENT


@pytest.mark.parametrize("reference,student", [
    ("y = log(x^2)", "y = 2log(x)"),
    ("z = ln(xy)", "z = ln(x) + ln(y)"),
])
def test_log_laws_are_still_accepted(reference, student):
    assert check(reference, student).status == EQUIVALENT


# ---------------------------------------------------------------------------
# Third review
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("huge", [
    "9^(30*30*30*30*30)",
    "((((9^30)^30)^30)^30)^30",
    "9^-(30*30*30*30*30)",
])
def test_computed_exponents_are_refused_quickly(huge):
    t0 = time.perf_counter()
    assert safe_parse(huge) is None
    # The way a student's answer reaches the parser, once per criterion
    extract_math(f"The answer is {huge} here")
    assert time.perf_counter() - t0 < 2


@pytest.mark.parametrize("text", ["x^(n+1)", "x^(2n+1)", "x^(1/2)", "e^(-0.5x)", "6.02*10^23", "10^(30)", "2^(1/2)"])
def test_ordinary_exponents_still_parse(text):
    assert safe_parse(text) is not None


@pytest.mark.parametrize("reference, student", [
    ("x = 3.5", "x = 3.54"),
    ("x = 0.5", "x = 0.54"),
    ("x = 2.5", "x = 2.45"),
])
def test_a_short_decimal_reference_is_taken_as_exact(reference, student):
    assert check(reference, student).status == NOT_EQUIVALENT


@pytest.mark.parametrize("reference, student", [
    ("x = 3.14", "x = 3.142"),
    ("x = 2.50", "x = 2.501"),
    ("x = 3.5", "x = 3.50"),
])
def test_a_reference_written_to_three_figures_may_be_rounded(reference, student):
    assert check(reference, student).status == EQUIVALENT


def test_subscripts_parse():
    assert safe_parse("x_1 + 2") is not None
    assert check("y = x_1 + 2", "y = 2 + x_1").status == EQUIVALENT
    assert check("y = x_1 + 2", "y = x_2 + 2").status == NOT_EQUIVALENT
    assert safe_parse("x_a + 2") is None


# ---------------------------------------------------------------------------
# Fourth review
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("reference, student", [
    ("y = mx + c", "y = a^13 b^7 x + b^11 a^3 + a^2"),
    ("y = ax^3 + bx^2 + cx + d", "y = p^7 q x^3 + q^5 x^2 + r^9 s^3 x + p^4 s^6"),
    ("y = ax^3 + bx^2 + cx + d", "y = p^2 q x^3 + q^2 r x^2 + r^2 s x + s^2 p + p q r"),
    ("y = ax^2 + bx + c", "y = p^3 x^2 + q^3 x + r^3 + p q r"),
])
def test_crafted_parameter_families_finish_quickly(reference, student):
    t0 = time.perf_counter()
    check(reference, student)
    assert time.perf_counter() - t0 < 3


@pytest.mark.parametrize("reference, student", [
    ("y = mx + c", "y = k(x - h)"),
    ("y = ax^2 + bx + c", "y = a(x - h)^2 + k"),
    ("y = ax^2 + bx + c", "y = a(x - p)(x - q)"),
])
def test_real_parameter_families_are_still_equivalent(reference, student):
    assert check(reference, student).status == EQUIVALENT


def test_a_list_of_guesses_is_marked_by_its_last_value():
    result = check("3.5", "The answer is 3.2, 3.5, 3.8 or 4.1.")
    assert result.status == NOT_EQUIVALENT
    assert "4.1" in result.note
    assert check("2.5 m/s", "The speed was 3 m/s and later 2.5 m/s").status == EQUIVALENT
    assert check("2.5 m", "The rope is 2.5 m long, leaving a 0.5 m offset.").status == EQUIVALENT


@pytest.mark.parametrize("reference, student, question", [
    ("x = 0.125", "x = 0.13", "Give your answer to 2 d.p."),
    ("x = 2.675", "x = 2.68", "Give your answer to 2 d.p."),
    ("x = 1.45", "x = 1.5", "Give your answer to 2 s.f."),
])
def test_halves_round_up(reference, student, question):
    assert check(reference, student, question=question).status == EQUIVALENT


def test_a_word_before_equals_is_not_a_label():
    assert check("Area = 12 cm^2", "A = 12 cm^2").status == EQUIVALENT
    assert check("Speed = 5 m/s", "d = 100 m").status == UNPARSABLE


def test_different_answers_on_other_lines_are_credited_but_reported():
    result = check("x = 3.5", "x = 2.\nx = 3.5.\nx = 7.")
    assert result.status == EQUIVALENT
    assert result.conflicting == ["x = 2", "x = 7"]
    assert result.as_dict()["conflicting_answers"] == ["x = 2", "x = 7"]
    example = check("y = mx + c", "y = mx + c. For example y = 2x + 1.")
    assert example.status == EQUIVALENT and example.conflicting == []
    assert check("x = 3.5", "x = 3.5").conflicting == []
