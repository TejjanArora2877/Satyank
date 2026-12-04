"""
Named variants of the same thing (INNER vs OUTER JOIN, Second vs Third Law): a sentence
about one variant must not count as contradicting, or demonstrating, a proposition about
another. Misconceptions about the same variant must still be compared.
"""
import pytest

from backend.app.services.grading import GradingEngine

DIFFERENT_VARIANTS = [
    ("An inner join returns only rows where matching values exist in both tables.",
     "A FULL OUTER JOIN preserves all rows from both tables, inserting NULLs wherever matches are absent."),
    ("A LEFT OUTER JOIN preserves every tuple from the left relation, adding NULLs when no match exists.",
     "An INNER JOIN returns only records that have matching values in both tables."),
    ("Newton's Second Law relates force, mass, and acceleration through the formula F = ma.",
     "Third Law - Action and Reaction Pairs"),
]

SAME_OR_NO_VARIANT = [
    # Misconceptions about the same variant must still be checked
    ("An INNER JOIN returns all rows from both tables regardless of whether keys match.",
     "An INNER JOIN returns only records that have matching values in both tables."),
    ("A LEFT OUTER JOIN deletes records from the left table that have null values.",
     "A LEFT OUTER JOIN preserves every tuple from the left relation."),
    ("Newton's Third Law says action and reaction act on the same object.",
     "Third Law - Action and Reaction Pairs"),
    ("Omitting join predicates is standard practice because SQL never generates Cartesian products.",
     "Omitting a join predicate results in a Cartesian product."),
    ("Passive attacks are the ones that change the records without being noticed.",
     "Passive attacks are distinguished."),
    # Ordinary adjectives are not variant names
    ("Balanced forces cause objects to accelerate.", "Unbalanced forces cause mass to accelerate."),
    # A verb after a named subject is not a variant head ("MBL uses", "AES protects", "MBL is")
    ("Memory-based learning uses previous examples to help classify new data.",
     "MBL uses stored training examples to help classify new instances."),
    ("AES protects nothing once the key is shared.", "Encryption protects data confidentiality."),
    ("MBL is neither efficient nor versatile, and it cannot serve as an alternative to statistical models.",
     "It is an alternative to statistical language modeling methods."),
    # A variant written as the tail of the other is the same variant
    ("An OUTER JOIN keeps unmatched rows.", "A LEFT OUTER JOIN keeps unmatched rows from the left table."),
]


@pytest.mark.parametrize("sentence,other", DIFFERENT_VARIANTS)
def test_different_named_variants(sentence, other):
    assert GradingEngine._names_different_variant(sentence, other)
    assert GradingEngine._names_different_variant(other, sentence)


@pytest.mark.parametrize("sentence,other", SAME_OR_NO_VARIANT)
def test_same_variant_or_no_variant(sentence, other):
    assert not GradingEngine._names_different_variant(sentence, other)


def test_only_single_sentences_are_excluded():
    prop = "A FULL OUTER JOIN preserves all rows from both tables."
    one = "An INNER JOIN returns only matching rows."
    window = one + " A FULL OUTER JOIN keeps all rows from both tables."
    assert GradingEngine._other_variant_sentence(one, prop, "Outer Joins Comparison")
    # A window that goes on to the right variant is not excluded
    assert not GradingEngine._other_variant_sentence(window, prop, "Outer Joins Comparison")
    assert not GradingEngine._other_variant_sentence(None, prop, "Outer Joins Comparison")
