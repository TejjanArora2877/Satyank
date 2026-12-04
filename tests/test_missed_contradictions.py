"""
Contradictions that forward NLI or the paraphrase guard used to miss.

A misconception worded like the proposition can get high forward-NLI entailment
("moving objects slow down and stop without any external forces" -> "an object remains at
rest ... unless acted upon"). With a misconception cue and a near-certain reverse
contradiction, it counts as a contradiction; correct wordings do not.
"""
from backend.app.services.grading import GradingEngine

PROP = "an object remains at rest or moves with constant velocity unless acted upon by a net external force."


def _fwd_ent(sentence):
    return GradingEngine._predict_nli_batch([(sentence, PROP)])[0]["entailment"]


def test_misconception_with_cue_is_a_conflict():
    s = ("Newton's First Law states that moving objects naturally slow down and stop on their own "
         "without any external forces acting on them.")
    assert GradingEngine._asymmetric_nli_conflict(s, PROP, _fwd_ent(s), None)


def test_correct_statements_are_not_conflicts():
    for s in (
        "Newton's First Law states that an object remains at rest unless acted upon by an external force.",
        "Newton's First Law of Motion, the Law of Inertia, states that an object remains at rest or continues "
        "to move with constant velocity in a straight line unless acted upon by a net external force.",
        # A correct sentence with a cue word
        "An object only changes its velocity when a net external force acts on it.",
    ):
        assert not GradingEngine._asymmetric_nli_conflict(s, PROP, _fwd_ent(s), None)


def test_needs_forward_entailment_and_a_cue():
    s = "Moving objects slow down and stop on their own."  # no cue word
    assert not GradingEngine._asymmetric_nli_conflict(s, PROP, 0.9, None)
    s = "Moving objects slow down and stop without any force."
    assert not GradingEngine._asymmetric_nli_conflict(s, PROP, 0.10, None)


def test_restriction_against_its_removal_is_an_antonym_conflict():
    only = "An INNER JOIN returns only records that have matching values in both tables."
    assert GradingEngine._has_exclusive_antonym_conflict(
        "An INNER JOIN returns all rows from both tables regardless of whether keys match.", only)
    # Both sides restricted, or neither: no conflict
    assert not GradingEngine._has_exclusive_antonym_conflict(
        "An inner join returns only rows where matching values exist in both tables.", only)
    assert not GradingEngine._has_exclusive_antonym_conflict(
        "A FULL OUTER JOIN keeps all rows from both tables.", "A FULL OUTER JOIN preserves all rows.")


def test_same_lead_subject():
    prop = "Confidentiality protects information from unauthorized disclosure."
    assert GradingEngine._same_lead_subject(
        "Confidentiality is not a useful objective because all records should be visible.", prop)
    assert not GradingEngine._same_lead_subject("Integrity is not a useful objective.", prop)
    assert not GradingEngine._same_lead_subject("It is not useful.", "It protects information.")
