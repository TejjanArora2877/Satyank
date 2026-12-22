# Generated Criteria Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a paper has no model answer and no rubric, the generated rubric grades about as close to the hand marks as the measured design (average gap 11.8, against 18.5 on PR #8's head).

**Architecture:** The generated-rubric path gets its own steps: read the marks stated in the question, find each part's passages, decide which part owns the question's table and whether the textbook backs it, list the facts of each answer, and keep only facts that pass the checks. Each step is a small module in `services/rubric_generation/`. `generator.py` puts them together. The teacher-answer path keeps its own criterion builder.

**Tech Stack:** Python 3.11, FastAPI, httpx → Ollama, DeBERTa NLI cross-encoder, MiniLM, pytest.

**Spec:** `docs/superpowers/specs/2026-12-22-generated-criteria-design.md`

**Done.** The review of the finished branch changed some of the interfaces below (`marks.part_marks`, `tables.py`, `facts.choose_facts`, new `rows.py`); see "Changed while building" in the spec. The code is the reference.

## Global Constraints

- Nothing under `services/grading/`, `retriever.py`, `models_loader.py`, the API models, the database or the frontend changes.
- No word lists, no fixed number of facts, nothing fitted to one paper. Generation never reads the teacher's rubric, hand marks or student answers.
- Thresholds stay: `ENTAIL_MIN = 0.5`, `OVERLAP_MAX = 0.85`, `MIN_PART_SCORE = -3.5`. New constants: `WINDOW_TOKENS = 190`, `NAME_MAX_TOKENS = 48`.
- Prompts are copied byte for byte from `~/satyank-compare/spikes/w.py` (`LIST_PROMPT`) and the current `write_part_answer`.
- The question, its parts and its table are passed as arguments. No module state: requests run in parallel threads.
- Tests never call a real LLM.
- Commits: author `hitvenger <143741088+hitvenger@users.noreply.github.com>`, on `feat/generated-criteria`. **Nothing is pushed without the user's yes.**

## Review Focus

1. **One ordinary sentence in table form** ("For regular languages, membership is decidable. Explain ..."). It must not become the part's whole rubric. A table is two or more rows that share a column header. Pinned by Task 4 `test_one_sentence_in_row_form_is_not_a_table` and Task 6 `test_lone_row_sentence_is_part_of_the_question_not_a_table`.
2. **More than five parts with stated marks.** Parts are merged to five; a merged part gets the sum of its marks. Pinned by Task 3 `test_merged_parts_add_their_marks`.
3. **Two criteria with the same name** (two parts starting with the same eight words, or two rows with the same label). The grader finds criteria by name, so each must be unique. Pinned by Task 6 `test_criterion_names_are_unique`.
4. **llama lists facts in an unexpected shape** (no numbers, or nothing). The criterion comes back blank with "write this criterion by hand"; never a 500. Pinned by Task 6 `test_no_usable_facts_leaves_a_blank_criterion`.
5. **The naming call never stops** (teacher's answer path). The reply is cut at 48 tokens and the part's own words are used. Pinned by Task 1 `test_name_call_is_limited_in_length`.

---

### Task 1: LLM calls: list facts, limit the naming call

**Files:** Modify `rubric_generation/llm.py`. Test `tests/test_rubric_llm.py`.

**Interfaces (produces):**
- `list_facts(part: str, answer: str) -> List[str]`
- `_generate(prompt: str, json_format: bool = False, max_tokens: Optional[int] = None) -> str`; `max_tokens` is sent as `options.num_predict`, and the key is absent when `None`.

- [ ] **Step 1: Failing tests**
  - `test_name_call_is_limited_in_length`: `options["num_predict"] == 48` on the naming call, and no `num_predict` on `write_part_answer`.
  - `test_list_facts_prompt_carries_part_and_answer`.
  - `test_list_facts_reads_numbered_and_bulleted_lines_only`: `"Here are the facts:\n1. A stack is LIFO.\n2) \"Items are pushed.\"\n- Items are popped.\n\nDone"` → `["A stack is LIFO", "Items are pushed", "Items are popped"]`.
  - `test_list_facts_keeps_each_line_one_fact`: `"1. Mohri et al. showed it; others followed."` → `["Mohri et al showed it, others followed"]`. A decimal ("3.5 bits") is untouched.
  - `test_list_facts_drops_repeats` and `test_list_facts_without_a_list_is_empty`.
- [ ] **Step 2:** Run `pytest tests/test_rubric_llm.py`; the new tests fail.
- [ ] **Step 3:** Implement. A list line is `^\s*(?:\d+[.)]|[-*•])\s+(.*\S)`.
- [ ] **Step 4:** Tests pass. **Step 5:** Commit `Generation: list an answer's facts; stop a naming reply that never ends`.

### Task 2: Drop the front-matter filter; shared text windows; length-sorted checks

**Files:** Modify `passages.py`, `checks.py`, `generator.py` (imports only). Create `windows.py`. Test `tests/test_rubric_passages.py`, `tests/test_rubric_checks.py`, `tests/test_rubric_windows.py`.

**Interfaces (produces):**
- `windows.sentences(text) -> List[str]`, `windows.premise_units(texts) -> List[str]` (moved from `generator.py` unchanged), `windows.long_windows(texts) -> List[str]`: runs of three or more consecutive sentences, from each start as far as `WINDOW_TOKENS` allows.
- `checks.entailments(pairs: List[Tuple[str, str]]) -> List[float]`: sends pairs to `predict_nli_batch` sorted by length, returns them in the caller's order. `unsupported_points` uses it.
- `checks.earned_by(answer: str, fact: str, question: str, model_answer: str) -> bool`: the real grader (`GradingEngine.evaluate_criterion`, `max_marks=1.0`, `citations=[]`, `feedback_mode="none"`) gives `answer` at least half marks for `fact`.
- `passages_for` asks the retriever for exactly `top_k` and keeps every passage. `is_front_matter`, its patterns, `_page_start` and `CANDIDATES_PER_PASSAGE` are gone.

- [ ] **Step 1: Failing tests**
  - `test_passages_keep_the_retrievers_order_and_count`: `top_k=2` asks the retriever for 2 and returns both, a contents page included.
  - `test_entailments_are_sent_by_length_and_returned_in_order`, with a recording fake for `predict_nli_batch`.
  - `test_earned_by_uses_the_grader`: the fact's own words earn it; an unrelated sentence does not; Ollama is never called.
  - `test_long_windows_stop_at_the_token_limit` and `test_long_windows_need_three_sentences`.
- [ ] **Step 2:** They fail. **Step 3:** Implement; delete the front-matter tests; update the comment on `MIN_PART_SCORE` with the spec's figures (-0.6 to 9.5; off-topic -9.3 or lower).
- [ ] **Step 4:** `pytest tests/test_rubric_*.py` passes. **Step 5:** Commit `Generation: remove the front-matter word list; sort checks by length`.

### Task 3: Marks stated in the question

**Files:** Create `marks.py`. Test `tests/test_rubric_marks.py`.

**Interfaces (produces):**
- `read_marks(question_text: str) -> Tuple[str, List[Tuple[int, float]]]`: the whitespace-normalised question without marks tokens, and each bracketed token's position in it and value. Replaces `generator._without_trailing_marks`.
- `part_marks(text: str, tokens: List[Tuple[int, float]], parts: List[str], max_marks: float) -> Optional[List[float]]`: each part's marks, or `None` unless every part states its own.

How `part_marks` decides, in order: a part's tokens lie between its first 60 characters and the next part's. (1) If all tokens add up to `max_marks`, each part gets its own sum. (2) If they do once the last token is left out, that token was the total. (3) Otherwise the first token of each part is its weight in `checks.split_marks`.

- [ ] **Step 1: Failing tests**
  - `test_marks_tokens_are_taken_out`: `"Explain X fully (8 marks). Discuss Y(12 marks)."` → `"Explain X fully. Discuss Y."`; `"Explain X. (20 marks)."` → `"Explain X."`; `"Explain X. 20 marks"` → `"Explain X."`; `"Explain the 20 marks scheme."` unchanged.
  - `test_each_part_gets_exactly_its_marks`, for 5 + 15 (of 20): with no total, with "(20 marks)" at the end, with "(a)/(b)" markers, and with the brackets touching the words → `[5.0, 15.0]`.
  - `test_marks_that_do_not_add_up_are_weights`: 8 and 12 of 10 → `[4.0, 6.0]`.
  - `test_one_unstated_part_means_none_are_used`, `test_a_single_total_is_not_a_parts_marks`, `test_a_single_part_has_no_stated_marks` → `None`.
  - `test_merged_parts_add_their_marks`: six parts of 5 of 30, split by `split_question` → five values adding to 30, one of them 10.
- [ ] **Step 2–4:** Fail, implement, pass. **Step 5:** Commit `Generation: read the marks each part states`.

### Task 4: The question's table

**Files:** Create `tables.py`. Test `tests/test_rubric_tables.py`.

**Interfaces (produces):**
- `@dataclass QuestionTable(rows: List[str], owner: int, is_table: bool, passages: List[List[Passage]])`
- `read_table(parts, rows, doc_ids) -> Optional[QuestionTable]`: `None` without rows. The owner is the part with the highest `ModelsLoader.rerank_passages(part, [" ".join(rows)])`, first one on a tie. Row passages are looked up only when `is_table`.
- `row_name(row) -> str`: "For Scale Nominal, ..." → "Scale Nominal".
- `is_backed(row, passages) -> bool`: some passage window entails the row, or more than half of its cells ("For Scale Nominal, <Header> is <Value>."). Tries `premise_units` before `long_windows`, and stops once the count is decided.
- `backed_rows(table) -> List[bool]`; `is_marked(backed: List[bool]) -> bool`: more than half.

- [ ] **Step 1: Failing tests**
  - `test_owner_is_the_closest_part_whatever_its_words`.
  - `test_row_backed_cell_by_cell`, `test_row_with_wrong_values_is_not_backed`, `test_value_with_commas_is_one_cell` (the Earley row has 4 cells).
  - `test_fact_spread_over_a_paragraph_backs_a_row` (needs `long_windows`).
  - `test_marked_only_when_more_than_half_is_backed`: 1 of 2 is not; 2 of 3 is.
  - `test_one_sentence_in_row_form_is_not_a_table` and `test_rows_without_a_shared_header_are_not_a_table`.
- [ ] **Step 2–4:** Fail, implement, pass. **Step 5:** Commit `Generation: decide whose the question's table is and whether the textbook backs it`.

### Task 5: The facts of a part

**Files:** Create `facts.py`. Test `tests/test_rubric_facts.py`.

**Interfaces (consumes):** `llm.list_facts`, `checks.unsupported_points`, `checks.entailments`, `checks.earned_by`, `windows.premise_units`.
**Interfaces (produces):** `choose_facts(part: str, context: str, asked: str, paragraph: str, passages: List[Passage]) -> Tuple[List[str], bool]`: the kept facts in order, and whether the textbook backs them. `asked` is the question's own text.

- [ ] **Step 1: Failing tests**, with `list_facts` patched and the real models: one test per check in the spec's section 3 (not in the answer; not in the textbook; item counting; the question says it; the question's wording earns it; same as an earlier fact), then `test_unbacked_facts_are_used_only_when_nothing_is_backed` and `test_fallback_still_drops_what_the_question_says`.
- [ ] **Step 2–4:** Fail, implement, pass. **Step 5:** Commit `Generation: keep only facts the textbook backs and the question doesn't give away`.

### Task 6: Build the rubric

**Files:** Modify `generator.py`, `llm.py` (`write_part_answer` shows the table whenever it is given rows), `checks.py` (delete `not_facts`, now unused). Test `tests/test_rubric_generator.py`, `tests/test_rubric_llm.py`, `tests/test_rubric_checks.py`.

**Interfaces:** `generate_for_question` keeps its signature and result type. Searches go through `_find_passages(question, i, doc_ids)`: the part; the previous part + the part; the context + the part; first covered one wins.

- [ ] **Step 1: Failing tests** (`FakeWorld` gains `list_facts`, by default one fact per answer sentence):
  - *Search:* `test_part_is_searched_with_its_own_words`, `test_search_falls_back_to_previous_part_then_context`.
  - *Rubric:* `test_criterion_is_named_after_the_part_without_a_naming_call`, `test_facts_are_joined_with_semicolons`, `test_parts_are_worth_the_same`, `test_stated_part_marks_are_used_exactly`.
  - *Table:* `test_marked_table_gives_one_criterion_per_row`, `test_unbacked_row_is_kept_with_a_warning_and_no_pages`, `test_unmarked_table_gives_an_ordinary_criterion_and_a_warning`, `test_too_few_marks_make_the_rows_one_criterion`, `test_only_the_owning_parts_prompt_shows_the_table`, `test_marked_table_stands_in_for_a_part_without_an_answer`, `test_lone_row_sentence_is_part_of_the_question_not_a_table`.
  - *Warnings and names:* `test_one_fact_warns`, `test_unbacked_facts_warn`, `test_no_usable_facts_leaves_a_blank_criterion`, `test_overlap_warning_skips_table_rows`, `test_criterion_names_are_unique`.
  - *Uncovered:* `test_uncovered_part_with_stated_marks_keeps_them_blank`, `test_uncovered_part_without_stated_marks_gives_them_up`.
  - The teacher-answer, given-criteria and error tests stay as they are, except where the search order shows.
- [ ] **Step 2:** They fail. **Step 3:** Implement, with the warning texts exactly as in the spec's section 5, plus "The selected textbooks don't cover this part; write this criterion by hand" for a blank uncovered part, and "This criterion comes from the table in the question. A student who copies the table can earn its M marks." when the rows are one criterion.
- [ ] **Step 4:** `pytest tests/test_rubric_*.py tests/test_generate_endpoint.py` passes. **Step 5:** Commit `Generation: criteria from checked facts and table rows`.

### Task 7: Acceptance and documents

- [ ] **Step 1:** Run the harness on the built code, no spike, for all four papers and all three wordings. Names, descriptions and marks equal `runs/{nlp,su,ho,fi}_cg{,_s1,_s2}.json`. Explain any difference before going on.
- [ ] **Step 2:** Same for the default wording with no llama cache.
- [ ] **Step 3:** Time the NLP paper through the app's own endpoint, nothing cached.
- [ ] **Step 4:** Full test suite and `ruff check`.
- [ ] **Step 5:** In the 2026-12-15 spec, mark the replaced lines and point to the new spec. Commit `Design docs: generated criteria`.
- [ ] **Step 6:** Independent review of the whole branch; fix what holds up.
