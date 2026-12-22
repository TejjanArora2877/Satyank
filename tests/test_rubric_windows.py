"""The stretches of textbook (or answer) text that facts are checked against."""
from backend.app.services.models_loader import ModelsLoader
from backend.app.services.rubric_generation import windows
from backend.app.services.rubric_generation.windows import long_windows, premise_units, sentences

SIX = " ".join(f"Sentence number {w} is here." for w in ("one", "two", "three", "four", "five", "six"))


def _tokens(text):
    return len(ModelsLoader.get_nli_tokenizer()(text, add_special_tokens=False)["input_ids"])


def test_premise_units_are_sentences_and_adjacent_pairs():
    text = "A stack is LIFO. Items are pushed. Items are popped."
    assert sentences(text) == ["A stack is LIFO.", "Items are pushed.", "Items are popped."]
    assert premise_units([text]) == ["A stack is LIFO.", "Items are pushed.", "Items are popped.",
                                     "A stack is LIFO. Items are pushed.", "Items are pushed. Items are popped."]


def test_long_windows_stop_at_the_token_limit(monkeypatch):
    per_sentence = _tokens("Sentence number one is here.")
    monkeypatch.setattr(windows, "WINDOW_TOKENS", per_sentence * 4)
    got = long_windows([SIX])
    ss = sentences(SIX)
    assert got == [" ".join(ss[0:4]), " ".join(ss[1:5]), " ".join(ss[2:6]), " ".join(ss[3:6])]
    assert all(_tokens(w) <= per_sentence * 4 for w in got)


def test_long_windows_need_three_sentences():
    assert long_windows(["A stack is LIFO. Items are pushed."]) == []  # premise_units has these already
    assert long_windows([""]) == []
    assert long_windows([]) == []


def test_long_windows_never_join_two_texts():
    assert long_windows(["One is here. Two is here.", "Three is here. Four is here."]) == []


def test_the_window_leaves_room_for_the_fact():
    assert windows.WINDOW_TOKENS == 190  # of the 256 the NLI model reads
