"""
The NLI prefilter's "neutral" for unrelated pairs is a filter decision, not a model score:
it must not be stored in the shared NLI cache, where a direct ModelsLoader call would read it.
"""
from backend.app.services.grading import GradingEngine
from backend.app.services.models_loader import ModelsLoader


def test_prefilter_result_is_not_cached():
    pair = ("Photosynthesis releases oxygen in green plants.", "SQL joins combine tables by keys.")
    ModelsLoader._nli_cache.pop(pair, None)
    assert GradingEngine._predict_nli_batch([pair])[0] == {"contradiction": 0.0, "entailment": 0.0, "neutral": 1.0}
    assert ModelsLoader._nli_cache.get(pair) is None
