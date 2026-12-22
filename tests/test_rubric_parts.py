"""Tests for splitting a question into parts (code only, no LLM)."""
import re

import pytest

from backend.app.services.rubric_generation.parts import (
    QuestionParts,
    needs_llm_split,
    split_question,
)

REAL_Q1 = 'Analyze the mathematical foundations of Formal Language Theory and the Chomsky Hierarchy as presented by Shuly Wintner. Explain the equivalence and closure properties of Regular Languages, Finite State Automata (FSA), and Finite State Transducers (FST), and compare the formal grammar classes summarized in the reference table below across their computational models, closure properties, and adequacy for natural language syntax (including weak versus strong generative capacity and mildly context-sensitive formalisms).\n\nFor Language Class Regular Languages, Grammar Formalism is Right-Linear Grammars, Automaton Model is Finite State Automata, and Recognition Complexity is Linear Time O(n).\nFor Language Class Context-Free Languages, Grammar Formalism is Context-Free Grammars, Automaton Model is Push-Down Automata, and Recognition Complexity is Cubic Time O(n^3).\nFor Language Class Mildly Context-Sensitive Languages, Grammar Formalism is Tree Adjoining Grammars, Automaton Model is Embedded Push-Down Automata, and Recognition Complexity is Polynomial Time O(n^6).\nFor Language Class Context-Sensitive Languages, Grammar Formalism is Context-Sensitive Grammars, Automaton Model is Linear Bounded Turing Machines, and Recognition Complexity is PSPACE-Complete.'

REAL_Q2 = 'Examine the Computational Complexity of Natural Language recognition and semantic inference as formulated by Ian Pratt-Hartmann. Distinguish between the universal recognition\n\nproblem and the fixed-language recognition problem, analyze how grammatical constraints\n\nrestore decidability in Definite Clause Grammars (DCGs), and compare the complexity classes of the grammar and semantic fragments shown in the table below.\n\nFor Formalism or Fragment Non-Deterministic FSA, Linguistic Features is Regular string recognition, Universal / Satisfiability Complexity is NLOGSPACE-Complete, and Fixed-Grammar Complexity is Constant Space SPACE(c).\nFor Formalism or Fragment Context-Free Grammars, Linguistic Features is Recursive phrase structure, Universal / Satisfiability Complexity is PTIME-Complete, and Fixed-Grammar Complexity is SPACE((log n)²).\nFor Formalism or Fragment Consuming DCGs, Linguistic Features is Unification with length-increasing rules, Universal / Satisfiability Complexity is NPTIME-Complete, and Fixed-Grammar Complexity is In NPTIME.\nFor Formalism or Fragment Function-Free DCGs, Linguistic Features is Unification without function symbols, Universal / Satisfiability Complexity is EXPTIME-Complete, and Fixed-Grammar Complexity is In PTIME.\nFor Formalism or Fragment Cop+Rel+TV+RA Fragment, Linguistic Features is Copula, relative clauses, transitive verbs, restricted anaphora, Universal / Satisfiability Complexity is NEXPTIME-Complete, and Fixed-Grammar Complexity is Not Applicable.'

REAL_Q3 = "Synthesize the core architectures of Statistical Language Modeling (Ciprian Chelba) and Tabular Parsing Algorithms (Mark-Jan Nederhof and Giorgio Satta). Explain n-gram Markov equivalence classes, perplexity, smoothing techniques, and the three-module architecture of the Structured Language Model (SLM), and compare the tabular parsing algorithms detailed in the table below.\n\nFor Parsing Algorithm CKY Algorithm, Grammar Input Requirement is Chomsky Normal Form CFG, Time Complexity is O(|G| n³), Space Complexity is O(|G| n²), and Disambiguation or Forest Extraction is Bottom-up chart; tree extraction in O(n) from parse forest.\nFor Parsing Algorithm Earley Algorithm, Grammar Input Requirement is Arbitrary Context-Free Grammar, Time Complexity is O(|G| n³), Space Complexity is O(|G| n²), and Disambiguation or Forest Extraction is Dotted rules with Initializer, Predictor, Scanner, Completer.\nFor Parsing Algorithm Knuth PCFG Search, Grammar Input Requirement is Weighted Parse Forest PCFG, Time Complexity is O(|G| + |N| log |N|), Space Complexity is O(|G|), and Disambiguation or Forest Extraction is Generalizes Dijkstra's shortest-path algorithm to find the most probable parse.\nFor Parsing Algorithm Bilexical 2-LCFG Parser, Grammar Input Requirement is Lexicalized Binary CFG, Time Complexity is O(|V_D|³ n⁴), Space Complexity is O(|V_D|² n³), and Disambiguation or Forest Extraction is Hook items temporarily omit boundary index to save an O(n) factor.\nFor Parsing Algorithm Projective Dependency PPDG, Grammar Input Requirement is Edge-Factored Dependency Model, Time Complexity is O(n³), Space Complexity is O(n²), and Disambiguation or Forest Extraction is Split-head left and right dependents; independent of grammar size."



def test_coordinated_instructions_in_one_sentence_are_separate_parts():
    qp = split_question(
        "Distinguish between the universal and fixed recognition problems, "
        "analyze how unification makes DCG recognition undecidable, and compare "
        "the complexity of fragments of English."
    )
    assert len(qp.parts) == 3
    assert qp.parts[0].startswith("Distinguish")
    assert qp.parts[1].startswith("analyze")
    assert qp.parts[2].startswith("compare")


def test_opening_framing_sentence_becomes_context():
    qp = split_question("Synthesize the core architectures of A and B. Explain X. Compare Y.")
    assert qp.context == "Synthesize the core architectures of A and B."
    assert qp.parts == ["Explain X.", "Compare Y."]


def test_framing_sentence_with_one_following_part_stays_a_part():
    qp = split_question("Analyze A. Explain B.")
    assert qp.context == ""
    assert qp.parts == ["Analyze A.", "Explain B."]


@pytest.mark.parametrize("question", [
    "(a) Define osmosis. (b) Explain why it matters. (c) Describe an experiment.",
    "1. Define osmosis. 2. Explain why it matters. 3. Describe an experiment.",
    "(i) Define osmosis. (ii) Explain why it matters. (iii) Describe an experiment.",
])
def test_lettered_first_part_is_a_part_not_framing(question):
    qp = split_question(question)
    assert qp.context == ""
    assert qp.parts == ["Define osmosis.", "Explain why it matters.", "Describe an experiment."]


def test_leading_non_instruction_sentence_is_context():
    qp = split_question("Hash tables are widely used. Explain chaining. Describe open addressing.")
    assert qp.context == "Hash tables are widely used."
    assert qp.parts == ["Explain chaining.", "Describe open addressing."]


def test_lettered_subparts_are_parts():
    qp = split_question("(a) Define a hash. (b) Give two uses.")
    assert len(qp.parts) == 2
    assert "Define a hash." in qp.parts[0]
    assert "Give two uses." in qp.parts[1]


def test_table_sentences_are_separated():
    rows = ["For Regular Languages, Grammar Formalism is Regular expressions.",
            "For Context-Free Languages, Grammar Formalism is Context-Free Grammars."]
    qp = split_question("Explain X. " + " ".join(rows))
    assert qp.table_sentences == rows
    assert qp.parts == ["Explain X."]


def test_table_sentence_with_verbs_after_commas_is_never_split():
    rows = ["For A, Use is to explain things, and compare them, and Cost is high.", "For B, Use is none, and Cost is low."]
    qp = split_question("Explain X. " + " ".join(rows))
    assert qp.table_sentences == rows
    assert qp.parts == ["Explain X."]


def test_more_than_five_parts_are_merged_to_five():
    q = " ".join(f"Explain topic number {i}." for i in range(8))
    qp = split_question(q)
    assert len(qp.parts) == 5


def test_question_without_instruction_is_one_part():
    qp = split_question("Hashing and collisions.")
    assert qp.parts == ["Hashing and collisions."]
    assert qp.context == ""


def test_question_word_and_question_mark_start_parts():
    qp = split_question("Why is it slow? Which is faster.")
    assert len(qp.parts) == 2


def test_needs_llm_split_only_for_long_single_part():
    long_q = "Explain " + " ".join(["word"] * 45) + "."
    assert needs_llm_split(split_question(long_q), long_q)
    short_q = "Explain hashing."
    assert not needs_llm_split(split_question(short_q), short_q)
    multi = "Explain " + " ".join(["word"] * 45) + ". Compare Y."
    assert not needs_llm_split(split_question(multi), multi)


def _norm(s):
    return re.sub(r"\s+", " ", s)


def test_real_q1():
    qp = split_question(REAL_Q1)
    assert qp.context.startswith("Analyze the mathematical foundations")
    assert len(qp.parts) == 2
    assert qp.parts[0].startswith("Explain the equivalence")
    assert qp.parts[1].startswith("compare the formal grammar")
    assert len(qp.table_sentences) == 4


def test_real_q2():
    qp = split_question(REAL_Q2)
    assert qp.context.startswith("Examine the Computational Complexity")
    assert [p.split()[0] for p in qp.parts] == ["Distinguish", "analyze", "compare"]
    assert len(qp.table_sentences) == 5


def test_real_q3():
    qp = split_question(REAL_Q3)
    assert qp.context.startswith("Synthesize the core architectures")
    assert len(qp.parts) == 2
    assert qp.parts[0].startswith("Explain n-gram")
    assert qp.parts[1].startswith("compare the tabular")
    assert len(qp.table_sentences) == 5


def test_parts_are_substrings_of_the_question():
    for q in (REAL_Q1, REAL_Q2, REAL_Q3):
        n = _norm(q)
        qp = split_question(q)
        for p in [qp.context] + qp.parts + qp.table_sentences:
            if p:
                assert p in n


def test_numbered_subparts_with_dot():
    qp = split_question("1. Explain X. 2. Describe Y.")
    assert qp.context == ""
    assert qp.parts == ["Explain X.", "Describe Y."]


def test_numbered_subparts_with_paren():
    for q in ("1) Explain X. 2) Describe Y.", "(1) Explain X. (2) Describe Y."):
        qp = split_question(q)
        assert qp.context == ""
        assert qp.parts == ["Explain X.", "Describe Y."]


def test_verbs_used_as_nouns_do_not_split_lists():
    for q in (
        "Compare the array, list and tree structures.",
        "Explain the process, state transitions and outputs.",
        "Explain hashing (including open addressing, and show examples).",
    ):
        qp = split_question(q)
        assert qp.parts == [q], qp.parts


def test_coordinated_split_still_fires_with_clause_opener():
    qp = split_question("Explain A, compare the B, and show how C works; justify why D.")
    assert [p.split()[0] for p in qp.parts] == ["Explain", "compare", "show", "justify"]


def test_instruction_before_lettered_parts_is_framing():
    qp = split_question("Explain the following terms. (a) Define osmosis. (b) Discuss diffusion.")
    assert qp.parts == ["Define osmosis.", "Discuss diffusion."]
    assert (qp.context, qp.openings) == ("Explain the following terms.", ["Explain the following terms."])


def test_a_question_number_is_not_a_part_letter():
    qp = split_question("1. Examine linear data structures. Explain what a stack is. Discuss what a queue is.")
    assert qp.parts == ["Explain what a stack is.", "Discuss what a queue is."]
    assert qp.context == "Examine linear data structures."


@pytest.mark.parametrize("heading", ["Question 1: Data structures\n", "Answer both parts: "])
def test_heading_without_a_full_stop_is_not_part_of_the_first_part(heading):
    qp = split_question(heading + "(a) Explain stacks.\n(b) Discuss queues.")
    assert qp.parts == ["Explain stacks.", "Discuss queues."]
    assert qp.context == heading.strip()


def test_pieces_are_the_parts_before_merging():
    qp = split_question(" ".join(f"({c}) Explain topic {c}." for c in "abcdef"))
    assert len(qp.parts) == 5
    assert [p for group in qp.pieces for p in group] == [f"Explain topic {c}." for c in "abcdef"]
    assert qp.parts == [" ".join(group) for group in qp.pieces]


ROWS = ["For Scale Nominal, comparison is equality only, and measure is accuracy.",
        "For Scale Ordinal, comparison is relative order, and measure is rank correlation."]


def test_rows_on_lines_of_their_own_are_taken_whole():
    # The app writes each row on its own line; a full stop inside a cell is not the end of the row.
    rows = ["For case Brown v. Board of Education, year is 1954, and holding is segregated schools are unequal.",
            "For case Roe v. Wade, year is 1973, and holding is privacy. Overruled in 2022.",
            "For case Stilk v Myrick, year is 1809."]
    qp = split_question("(a) Define precedent.\n\n(b) Discuss the cases.\n\n" + "\n".join(rows))
    assert qp.table_sentences == rows
    assert qp.parts == ["Define precedent.", "Discuss the cases."]


def test_rows_pasted_on_one_line_are_separate():
    assert split_question(f"Compare the scales. {ROWS[0]} {ROWS[1]}").table_sentences == ROWS
    assert split_question(f"{ROWS[0]} {ROWS[1]}\nCompare the scales.").table_sentences == ROWS


def test_sentence_in_row_form_that_shares_no_header_is_ordinary_text():
    qp = split_question(f"Describe the scales. For each scale, state which comparison is meaningful. {' '.join(ROWS)}")
    assert qp.table_sentences == ROWS
    assert qp.parts == ["Describe the scales. For each scale, state which comparison is meaningful."]
    qp = split_question("For regular languages, membership is decidable. Explain closure.")
    assert (qp.table_sentences, qp.context) == ([], "For regular languages, membership is decidable.")


def test_rows_with_blank_cells_are_still_rows():
    rows = ["For Model A, Speed is 1.", "For Model B, Cost is 2, and Speed is 3.", "For Model C, Cost is 4."]
    assert split_question("Compare the models.\n" + "\n".join(rows)).table_sentences == rows


@pytest.mark.parametrize("a, b", [("(a)", "(b)"), ("a)", "b)"), ("A)", "B)"), ("a.", "b."), ("i)", "ii)"), ("i.", "ii."),
                                  ("(vii)", "(viii)"), ("ix)", "x)"), ("1)", "2)"), ("(1)", "(2)"), ("12.", "13.")])
@pytest.mark.parametrize("between", [" ", "\n"])
def test_every_common_way_to_letter_parts(a, b, between):
    qp = split_question(f"{a} Define a stack.{between}{b} Give two uses of a queue.")
    assert qp.parts == ["Define a stack.", "Give two uses of a queue."]


def test_lettered_lines_need_no_full_stop_or_known_verb():
    qp = split_question("(a) Give two uses of a stack\n(b) Name one queue")
    assert qp.parts == ["Give two uses of a stack", "Name one queue"]
    qp = split_question("Explain the following:\n(a) Stacks\n(b) Queues")
    assert (qp.context, qp.parts) == ("Explain the following:", ["Stacks", "Queues"])


def test_an_initial_or_a_year_is_not_a_part_letter():
    for question in ("Explain the test proposed by A. Turing.", "Explain the law passed in\n1990. It is still used."):
        assert split_question(question).parts == [" ".join(question.split())]


@pytest.mark.parametrize("heading", ["Data Structures", "Question 1: Data Structures", "Answer both questions:"])
def test_heading_line_does_not_swallow_the_first_part(heading):
    qp = split_question(f"{heading}\nExplain stacks.\nDiscuss queues.")
    assert (qp.context, qp.parts) == (heading, ["Explain stacks.", "Discuss queues."])
    qp = split_question(f"{heading}\nExamine lists. Explain stacks. Discuss queues.")
    assert (qp.context, qp.parts) == (f"{heading} Examine lists.", ["Explain stacks.", "Discuss queues."])


def test_a_wrapped_line_is_not_a_heading():
    # The parser keeps a PDF's line ends, and "State", "List" and "Show" are nouns too.
    qp = split_question("Explain the theory of Finite\n\nState Automata, and discuss the queue.")
    assert qp.parts == ["Explain the theory of Finite State Automata", "discuss the queue."]


@pytest.mark.parametrize("stem", ["Consider a stack.", "Consider a stack:", "Stacks", "Explain the following:"])
def test_text_above_an_inner_list_is_not_a_part(stem):
    qp = split_question(f"(a) {stem}\n(i) Explain push.\n(ii) Give one use.\n(b) Discuss queues.")
    assert (qp.context, qp.parts) == (stem, ["Explain push.", "Give one use.", "Discuss queues."])


def test_inner_list_right_after_the_letter():
    qp = split_question("(a) (i) Explain push. (ii) Explain pop. (b) Discuss queues.")
    assert (qp.context, qp.parts) == ("", ["Explain push.", "Explain pop.", "Discuss queues."])


def test_short_parts_are_not_mistaken_for_text_above_a_list():
    # "(i)" after "(h)" is the next letter, not the first numeral
    assert split_question(" ".join(f"({c}) Topic {c}." for c in "fghi")).context == ""
    assert split_question("(a) Stack. (b) Queue. (c) Heap.").parts == ["Stack.", "Queue.", "Heap."]


def test_numbered_question_with_lettered_parts():
    qp = split_question("1. Examine data structures. (a) Explain stacks. (b) Discuss queues.")
    assert (qp.context, qp.parts) == ("Examine data structures.", ["Explain stacks.", "Discuss queues."])
