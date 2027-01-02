# Textbook-Grounded Model Answers and Rubrics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a question paper lacks model answers or a rubric, the parser stops inventing them. The teacher can generate them from the selected textbook, one question part at a time. Every point is checked against the textbook and shown with its pages before saving.

**Architecture:**
- The parser returns missing parts empty and flagged, and never calls Ollama.
- A new `services/rubric_generation/` package handles each question:
  1. splits it into parts (code first, LLM fallback);
  2. retrieves full textbook passages per part;
  3. asks Ollama for one answer paragraph and one criterion per part;
  4. checks every point with the NLI model;
  5. splits the marks.
- `POST /assessments/generate` exposes it.
- Questions store a `generation` record (migration 4).
- The assessment form gets Generate buttons, sources and warnings.

**Tech Stack:** Python 3.12, FastAPI, SQLite migrations, httpx → Ollama `/api/generate`, sentence-transformers MiniLM, DeBERTa NLI cross-encoder, React 18 + Vite, pytest.

**Spec:** `docs/superpowers/specs/2026-12-15-textbook-grounded-generation-design.md`

## Global Constraints

- **Grading is unchanged and deterministic.** No file under `backend/app/services/grading/` changes. `retriever.py` is unchanged.
- **Only generation uses the LLM.** All calls go to `settings.OLLAMA_BASE_URL` / `settings.OLLAMA_MODEL` with options `{"temperature": 0, "seed": 42}`. There is no other provider.
- **Tests never reach a real LLM.** `tests/conftest.py::ollama_offline` must also patch `rubric_generation.llm.httpx`.
- **Part splitting rules:**
  - Instruction verbs: explain, describe, compare, contrast, distinguish, discuss, analyse/analyze, examine, evaluate, define, outline, justify, show, derive, prove, list, state, identify, illustrate, synthesize/synthesise, summarise/summarize, assess.
  - Question words: how, why, what, which.
  - 1–5 parts.
  - The LLM fallback runs only when code finds 1 part and the question has more than 40 words.
- **Retrieval and checks:**
  - Retrieval is `HybridRetriever.retrieve_evidence(query, top_k=5, doc_scope)`.
  - LLM answer paragraphs are 60–180 words.
  - Criteria carry 2–4 points. A criterion name is at most 8 words. The description is the points joined by "; ".
  - Starting thresholds: entailment ≥ 0.5, overlap cosine ≥ 0.85. Coverage starts at `MIN_PART_SCORE`, calibrated in Task 10.
- **Marks:**
  - Split in proportion to the number of points.
  - Rounded to 0.5 by largest remainder, so they sum exactly to the total.
  - Each criterion gets at least 0.5.
- **Each failed check is retried once.** After that it becomes a warning.
- **HTTP errors** from `/assessments/generate`:
  - 503: Ollama not ready.
  - 400: `max_marks` missing or ≤ 0, or no ready document in scope.
  - 422: every part is uncovered.
  - 504: an Ollama call timed out.
- **Git:** commit as hitvenger on `feat/textbook-grounded-generation`. Never push to the `fork` remote. PR #4 is untouched.

## Review Focus

1. **Ollama fails or times out on the 3rd LLM call of a question.** That question gets 504, nothing partial is returned, and other questions still work. Pinned by Task 7 `test_timeout_mid_question_returns_504_and_nothing_partial`.
2. **The LLM returns malformed JSON, or `points` is not a list.** One retry, then the criterion carries a warning; never a 500. Pinned by Task 5 `test_criterion_call_retries_once_on_bad_json` and Task 7 `test_bad_json_twice_gives_warning_not_error`.
3. **The paper already gave the model answer** (or the rubric). Generation never replaces it. Pinned by Task 7 `test_teacher_model_answer_is_returned_unchanged` and `test_existing_criteria_are_returned_unchanged`.
4. **The scope names a document that is processing or failed,** or there are no documents. 400 "Upload a textbook first", with no LLM call. Pinned by Task 8 `test_scope_without_ready_document_is_400`.
5. **A one-line question with no instruction verb** ("Hashing and collisions."). It becomes one part, the whole question, and is still generated. Pinned by Task 3 `test_question_without_instruction_is_one_part`.

---

### Task 1: Parser stops inventing; flags missing parts; reads question marks

**Files:**
- Modify: `backend/app/services/assessment_parser.py`
- Modify: `tests/test_tables_and_autofill.py`: the tests at :245–320 that patch `_call_ollama_parser`
- Test: `tests/test_parser_no_invention.py` (create)

**Interfaces:**
- Produces: `parse_document(filename, file_bytes) -> dict`. Each question has `model_answer: str` (may be ""), `criteria: list` (may be []), `needs_model_answer: bool`, `needs_rubric: bool`, and `max_marks: float | None`.
  - `max_marks` is the criteria sum if there are criteria. Otherwise it is the stated total, or `None`.
  - `stated_marks: float` is present only when the question text states a total.
  - `total_marks` is the sum of the non-null question marks.
  - An empty document gives `{"title", "total_marks": 0.0, "doc_scope": "ALL", "questions": []}`.
- Produces: `AssessmentDocumentParser.stated_question_marks(question_text: str) -> Optional[float]`. It matches "(20 marks)", "[20 marks]", "20 marks", "(20 pts)" or "(20 points)", case-insensitive, and takes the last match.
- Removed: `_call_ollama_parser` and the parser's `httpx` import.

- [ ] **Step 1: Failing tests**:
  - `test_questions_without_rubric_come_back_empty_and_flagged`: a TXT with "Question 1: Explain hashing. (10 marks)\nQuestion 2: Describe encryption." gives:
    - `q1 == {..., "model_answer": "", "criteria": [], "needs_model_answer": True, "needs_rubric": True, "max_marks": 10.0}`;
    - `q2["max_marks"] is None`;
    - `total_marks == 10.0`.
  - `test_parser_never_calls_ollama`: patch `httpx.Client.post` to raise `AssertionError`, parse the same TXT, and expect no error.
  - `test_question_with_model_answer_but_no_rubric`: a TXT with "Model Answer: ..." under Q1 gives `needs_model_answer False`, `needs_rubric True`, and the answer text kept.
  - `test_stated_marks_disagreeing_with_rubric_uses_rubric_sum`: the question says "(20 marks)" and its rubric rows add to 18, so `max_marks == 18.0` and `stated_marks == 20.0`, a new key that is present only when a total is stated.
  - `test_empty_document_has_no_questions`.
- [ ] **Step 2: Run** `../satyank-venv/bin/python -m pytest tests/test_parser_no_invention.py -q`. Expected: all 5 FAIL.
- [ ] **Step 3: Implement.**
  - Delete step 3 of `parse_document` (the LLM fallback) and `_call_ollama_parser`.
  - In `_parse_blocks_deterministically` (:452–476), stop the `m_ans = q_text` copy and the "Core Concept Alignment" criterion. Set the flags and marks as above.
  - Keep `has_real_criteria` internal and popped.
  - Delete the `assessment_parser_module.httpx` patch from `tests/conftest.py` once the import is gone.
- [ ] **Step 4: Update `tests/test_tables_and_autofill.py`.**
  - The test at :259 now asserts `criteria == []`, `needs_rubric is True` and `total_marks == 0.0`, with no patching.
  - The LLM-fallback test at :309 is deleted; `test_parser_never_calls_ollama` replaces it.
- [ ] **Step 5: Run** `tests/test_parser_no_invention.py tests/test_tables_and_autofill.py tests/test_multi_question.py tests/test_assessments.py`. Expected: pass.
- [ ] **Step 6: Commit**: `"Parser: stop inventing model answers and rubrics; flag missing parts; read stated question marks"`

### Task 2: Store generation provenance (migration 4)

**Files:**
- Modify: `backend/app/migrations.py`, `backend/app/models.py`, `backend/app/routers/assessments.py` (the inserts at :163, :225, :349, :416 and `_build_assessment`)
- Test: `tests/test_migrations.py`, `tests/test_generation_provenance.py` (create)

**Interfaces:**
- Produces: `Migration(4, "question generation provenance", _m0004_question_generation)`, which adds `assessment_questions.generation TEXT NULL`.
- Produces: `class QuestionGeneration(BaseModel)` with fields:
  - `model_answer: Literal["generated", "teacher"]`
  - `rubric: Literal["generated", "teacher"]`
  - `edited: bool = False`
  - `model: str`
  - `generated_at: str`
  - `sources: List[Dict[str, Any]] = []`
  - `warnings: List[str] = []`
  - `uncovered_parts: List[str] = []`
- Produces: `AssessmentQuestionCreate.generation: Optional[QuestionGeneration] = None` and the same on `AssessmentQuestionResponse`. Stored as JSON, and read back as `None` when NULL.

- [ ] **Step 1: Failing tests**:
  - `test_migration_4_adds_question_generation_column`: the column exists and is nullable.
  - `test_generation_round_trips_on_create_and_update`: POST an assessment with one question carrying `generation={...}`. GET returns it equal. PUT with `edited=True` changes it to True.
  - `test_question_without_generation_reads_back_none`.
- [ ] **Step 2: Run** them. Expected: FAIL (no column, and the field is ignored).
- [ ] **Step 3: Implement** the migration, the models, and the four insert sites plus the read in `_build_assessment`.
- [ ] **Step 4: Run** `tests/test_migrations.py tests/test_generation_provenance.py tests/test_multi_question.py tests/test_assessments.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Store which question parts were generated (migration 4)"`

### Task 3: Split a question into parts

**Files:**
- Create: `backend/app/services/rubric_generation/__init__.py`, `backend/app/services/rubric_generation/parts.py`
- Test: `tests/test_rubric_parts.py` (create)

**Interfaces:**
- Produces: `@dataclass QuestionParts(context: str, parts: List[str], table_sentences: List[str])`.
- Produces: `split_question(question_text: str) -> QuestionParts`. This is code only; the LLM fallback is in Task 5.
  - Table sentences match `^For [^,]+, .+ (is|are) .+\.$`, the `TableLinearizer` output form.
  - An opening instruction sentence followed by 2 or more parts is moved into `context`.
  - Merging to at most 5 parts joins the shortest adjacent pair repeatedly.
- Produces: `needs_llm_split(qp: QuestionParts, question_text: str) -> bool`. True when there is 1 part and the question has more than 40 words.

- [ ] **Step 1: Failing tests:**
  - `test_coordinated_instructions_in_one_sentence_are_separate_parts`: "Distinguish between the universal and fixed recognition problems, analyze how unification makes DCG recognition undecidable, and compare the complexity of fragments of English." gives 3 parts, starting "Distinguish", "analyze", "compare".
  - `test_opening_framing_sentence_becomes_context`: "Synthesize the core architectures of A and B. Explain X. Compare Y." gives `context == "Synthesize the core architectures of A and B."` and 2 parts.
  - `test_framing_sentence_with_one_following_part_stays_a_part`: "Analyze A. Explain B." gives 2 parts and empty context.
  - `test_leading_non_instruction_sentence_is_context`.
  - `test_lettered_subparts_are_parts`: "(a) Define a hash. (b) Give two uses." gives 2 parts.
  - `test_table_sentences_are_separated`: "Explain X. For Regular Languages, Grammar Formalism is Regular expressions." gives `table_sentences == ["For Regular Languages, Grammar Formalism is Regular expressions."]` and 1 part.
  - `test_more_than_five_parts_are_merged_to_five`.
  - `test_question_without_instruction_is_one_part`: "Hashing and collisions." gives `parts == ["Hashing and collisions."]`.
  - `test_needs_llm_split_only_for_long_single_part`.
  - Real paper: the three question texts from `~/satyank-compare/main52.json["parsed"]`, copied into the test as literals, give Q1 2 parts, Q2 3 parts and Q3 2 parts, with the "Analyze…" / "Examine…" / "Synthesize…" sentence as context.
- [ ] **Step 2: Run.** Expected: ImportError.
- [ ] **Step 3: Implement** with a sentence split on `(?<=[.?!])\s+(?=[A-Z(])` and an in-sentence split on `,\s*(?:and\s+)?(?=(?:VERB)\b)` / `;\s*(?:and\s+)?(?=…)` (case-insensitive verbs).
- [ ] **Step 4: Run** `tests/test_rubric_parts.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Split questions into parts for generation"`

### Task 4: Retrieve full passages per part, with coverage

**Files:**
- Create: `backend/app/services/rubric_generation/passages.py`
- Test: `tests/test_rubric_passages.py` (create; uses real upload and indexing like `tests/test_document_reindex.py`)

**Interfaces:**
- Consumes: `HybridRetriever.retrieve_evidence`, the `document_chunks` table.
- Produces: `@dataclass Passage(document_id: str, document_title: str, page_number: Optional[int], text: str, score: float)`.
- Produces: `MIN_PART_SCORE: float`. It starts at 0.0 on the cross-encoder score scale and is calibrated in Task 10.
- Produces: `ready_documents_in_scope(doc_scope: str) -> List[str]`. "ALL" means every ready document id; otherwise the comma-separated ids that are ready.
- Produces: `passages_for(query: str, doc_ids: List[str], top_k: int = 5) -> List[Passage]`.
  - It maps each citation to its full chunk via `SELECT text FROM document_chunks WHERE document_id=? AND (page_number IS ? ) AND text LIKE ? || '%'`, using the snippet with its trailing "..." removed.
  - If there is no match, it keeps the snippet.
- Produces: `is_covered(passages: List[Passage]) -> bool`, true when `passages` is non-empty and `max(score) >= MIN_PART_SCORE`.

- [ ] **Step 1: Failing tests:**
  - `test_passages_have_full_chunk_text`: upload a TXT with one 150-word paragraph; the passage text equals the full chunk, not the 300-character snippet.
  - `test_ready_documents_in_scope_excludes_processing_and_failed`.
  - `test_all_scope_lists_every_ready_document`.
  - `test_uncovered_when_no_passages`.
- [ ] **Step 2: Run.** Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_rubric_passages.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Retrieve full textbook passages per question part"`

### Task 5: Ollama calls for generation

**Files:**
- Create: `backend/app/services/rubric_generation/llm.py`
- Modify: `tests/conftest.py`, which also patches `rubric_generation.llm.httpx` with `_OfflineHttpx()`
- Modify: `backend/app/routers/health.py`, which uses the shared `model_available`
- Test: `tests/test_rubric_llm.py` (create; patches `llm.httpx.Client.post` / `.get` with canned responses)

**Interfaces:**
- Produces: `class GenerationUnavailable(Exception)` and `class GenerationTimeout(Exception)`.
- Produces: `model_available(model_names: List[str]) -> bool`. This is the existing rule from `health.py:20-22`, moved here; health imports it.
- Produces: `ollama_ready() -> bool`, a sync GET `/api/tags` with a 2 s timeout.
- Produces: `write_part_answer(part: str, context: str, passages: List[Passage], table_sentences: List[str]) -> Optional[str]`.
  - Returns None when the model replies `NOT_COVERED`.
  - Table sentences are included only if the part contains "table", "compare" or "comparison".
- Produces: `write_criterion(part: str, paragraph: str, feedback: Optional[str] = None) -> Optional[Dict[str, Any]]`.
  - It uses Ollama `format: "json"` and returns `{"name": str, "points": List[str]}`.
  - It retries once on invalid JSON or a wrong shape, then returns None.
- Produces: `split_with_llm(question_text: str) -> List[str]`. It keeps only the returned lines that are substrings of the question, ignoring case and surrounding whitespace.
- All calls use `{"temperature": 0, "seed": 42}`. `httpx.TimeoutException` raises `GenerationTimeout`, and a connection error raises `GenerationUnavailable`.

- [ ] **Step 1: Failing tests:**
  - `test_answer_prompt_contains_numbered_passages_and_only_answer_rule`: capture the posted JSON and assert "[P1]" is in the prompt and options equal `{"temperature": 0, "seed": 42}`.
  - `test_not_covered_reply_returns_none`.
  - `test_criterion_call_retries_once_on_bad_json`: the first reply is "not json" and the second is valid, so the result is a dict and there were 2 posts.
  - `test_criterion_returns_none_after_two_bad_replies`.
  - `test_llm_split_drops_lines_not_in_question`.
  - `test_timeout_raises_generation_timeout`.
  - `test_health_still_reports_ollama_ready_with_shared_rule`.
- [ ] **Step 2: Run.** Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_rubric_llm.py tests/test_health.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Ollama calls for answer, criterion and question splitting"`

### Task 6: Checks and marks

**Files:**
- Create: `backend/app/services/rubric_generation/checks.py`
- Test: `tests/test_rubric_checks.py` (create; real NLI and MiniLM models, as the grading tests already load them)

**Interfaces:**
- Produces: `ENTAIL_MIN = 0.5`, `OVERLAP_MAX = 0.85`.
- Produces: `unsupported_points(points: List[str], premises: List[str]) -> List[str]`. These are the points that no premise entails with probability ≥ `ENTAIL_MIN`, using `ModelsLoader.predict_nli_batch([(premise, point)…])[i]["entailment"]`.
- Produces: `has_item_counting_wording(description: str) -> bool`, which is `bool(GradingEngine._extract_enumeration_items(description)[0])`.
- Produces: `overlapping(descriptions: List[str]) -> List[int]`: the indexes of later descriptions whose cosine with an earlier one is ≥ `OVERLAP_MAX`.
- Produces: `split_marks(total: float, weights: List[int]) -> List[float]`.

- [ ] **Step 1: Failing tests:**
  - `test_split_marks_sums_exactly`:
    - `split_marks(20, [3, 3, 2]) == [7.5, 7.5, 5.0]`;
    - `split_marks(7, [1, 1, 1]) == [2.5, 2.5, 2.0]`;
    - `split_marks(1, [1, 1, 1, 1])` raises `ValueError` (it can't give each criterion 0.5);
    - in every case `sum == total`.
  - `test_unsupported_points_flags_point_absent_from_passages`: premise "Regular languages are closed under intersection." Point "Regular languages are closed under intersection" is supported; point "Context-free languages are closed under intersection" is returned.
  - `test_item_counting_wording_detected`: "Identifies uses such as caching, indexing" is True; "Hash tables give O(1) average lookup" is False.
  - `test_overlapping_detects_near_duplicates`.
- [ ] **Step 2: Run.** Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_rubric_checks.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Grounding, coverage, wording, overlap checks and marks split"`

### Task 7: Generate for one question (the four cases)

**Files:**
- Create: `backend/app/services/rubric_generation/generator.py`
- Test: `tests/test_rubric_generator.py` (create; patches the `llm.write_*` and `split_with_llm` functions and `passages.passages_for`, with real checks)

**Interfaces:**
- Consumes: Tasks 3–6.
- Produces: `@dataclass GeneratedCriterion(name: str, description: str, max_marks: float, sources: List[Dict[str, Any]], warnings: List[str])`. A source is `{"document_title", "page_number"}`.
- Produces: `@dataclass GenerationResult(model_answer: str, model_answer_generated: bool, criteria: List[GeneratedCriterion], uncovered_parts: List[str], sources: List[Dict[str, Any]], model: str)`.
- Produces: `class NothingCovered(Exception)` and `class GenerationInputError(Exception)`.
- Produces: `generate_for_question(question_text: str, max_marks: float, doc_scope: str, model_answer: Optional[str] = None, criteria: Optional[List[Dict[str, Any]]] = None) -> GenerationResult`.
  - It raises `GenerationInputError` for bad marks, no ready documents, or a total too small to give each covered part 0.5 ("The question's marks are too few to split across its <n> parts."), and `NothingCovered` when every part is uncovered. It lets `GenerationTimeout` and `GenerationUnavailable` through.
  - **Teacher answer case:** each sentence is assigned to its most similar part by MiniLM cosine, and the per-part paragraph is the joined sentences. Unsupported points are warnings and are never dropped.
  - **Criteria case:** no criterion calls. Each existing criterion description is checked to be entailed by the generated answer; if not, the warning is `"The generated model answer may not cover this criterion"`.
  - **Warning texts (exact):**
    - `"Not backed by the selected textbooks: <point>"`
    - `"The model answer does not state: <point>"`
    - `"Uses 'such as'-style wording, which is marked by counting items"`
    - `"Overlaps with criterion <n>"`
    - `"No sentence of the model answer addresses this part"`

- [ ] **Step 1: Failing tests:**
  - `test_neither_case_builds_one_criterion_per_covered_part_and_joins_answer`.
  - `test_uncovered_part_is_listed_and_gets_no_criterion`.
  - `test_all_parts_uncovered_raises_nothing_covered`.
  - `test_unsupported_point_is_retried_then_dropped`.
  - `test_criterion_with_no_supported_points_is_kept_with_warning`.
  - `test_bad_json_twice_gives_warning_not_error`.
  - `test_teacher_model_answer_is_returned_unchanged`: `model_answer_generated is False`, and unsupported points are kept as warnings.
  - `test_existing_criteria_are_returned_unchanged`: the same names, descriptions and marks; only the model answer is generated.
  - `test_marks_sum_to_question_total`.
  - `test_total_too_small_for_parts_raises_input_error`: 3 covered parts and `max_marks=1`.
  - `test_timeout_mid_question_returns_504_and_nothing_partial`: the 3rd `write_part_answer` raises `GenerationTimeout`, and `generate_for_question` raises it with no partial result. (The 504 is asserted in Task 8.)
  - `test_sources_list_pages_per_criterion`.
- [ ] **Step 2: Run.** Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_rubric_generator.py`. Expected: pass.
- [ ] **Step 5: Commit**: `"Generate a question's model answer and rubric from textbook parts"`

### Task 8: `POST /assessments/generate`

**Files:**
- Modify: `backend/app/routers/assessments.py`, `backend/app/models.py`
- Test: `tests/test_generate_endpoint.py` (create)

**Interfaces:**
- Produces:
  - `class GenerateRequest(BaseModel)`: `question_text: str` (min 1), `max_marks: Optional[float]`, `doc_scope: str = "ALL"`, `model_answer: Optional[str]`, `criteria: Optional[List[RubricCriterionCreate]]`.
  - `class GenerateResponse(BaseModel)`, mirroring `GenerationResult`.
- The route is `@router.post("/generate")` as a plain `def`, declared **before** `/{assessment_id}` routes so it isn't shadowed.
  - It checks `llm.ollama_ready()` first, giving 503 "Generation needs Ollama, which isn't running."
  - Error mapping:
    - `GenerationInputError` → 400, with its message ("Enter the question's total marks first." / "Upload a textbook first.");
    - `NothingCovered` → 422 "The selected textbooks don't cover this question.";
    - `GenerationTimeout` → 504;
    - `GenerationUnavailable` → 503.

- [ ] **Step 1: Failing tests:**
  - `test_ollama_not_ready_is_503`.
  - `test_missing_marks_is_400`.
  - `test_scope_without_ready_document_is_400`: `doc_scope` names a document with status `processing`, and no LLM function is called (assert the patched functions were never called).
  - `test_nothing_covered_is_422`.
  - `test_timeout_is_504`.
  - `test_success_returns_criteria_sources_and_model`.
  - `test_generate_route_not_shadowed_by_assessment_id`.
- [ ] **Step 2: Run.** Expected: 404/405 failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_generate_endpoint.py tests/test_assessments.py`, then the full suite in the background: `../satyank-venv/bin/python -m pytest -q`. Expected: 0 failures.
- [ ] **Step 5: Commit**: `"Add POST /assessments/generate"`

### Task 9: Assessment form

**Files:**
- Modify: `frontend/src/api.js`, which adds `generateQuestion(body)`.
- Modify: `frontend/src/components/AssessmentsRubrics.jsx`.

**Behaviour:**
- **After parsing,** questions keep `needs_model_answer` / `needs_rubric`, `stated_marks` and `generation`. A question with `criteria: []` shows no criterion rows, *not* the old "Core Requirement" placeholder (remove the fallback at :130–135 for parsed questions only; manual new questions keep `newCriterion()`).
- **Flagged questions** show "No model answer or rubric in the paper" (or the one that is missing), with a **Generate from textbook** button. There is also **Generate all missing** at the top, which runs questions one after another.
- **The button is disabled with a tooltip reason** in three cases: `health.ollama_ready === false` ("Generation needs Ollama, which isn't running"); no marks ("Enter the question's total marks first"); no ready document in the scope list ("Upload a textbook first").
- **Generated questions** get a single **Marks** input when they have no criteria. It is pre-filled from `max_marks` / `stated_marks`.
- **On success:**
  - fill `model_answer` (only if it was empty) and the criteria (only if there were none);
  - set `generation` (`model_answer`: generated/teacher; `rubric`: generated/teacher; `model`; `generated_at`; `sources`; `warnings`; `uncovered_parts`);
  - show "Generated from <title>, pp. … Review before saving.", per-criterion warnings, and "Not in the selected textbooks: '<part>' — write it yourself or remove it from the question."
- **On error,** the API's `detail` is shown on that question.
- **Editing** a generated model answer or criterion sets `generation.edited = true`. `generation` is sent on save.
- **When stated marks differ** from the rubric sum, show "The paper says <stated> marks; the rubric adds to <sum>."

- [ ] **Step 1: Build** with `cd frontend && npm run build`. Expected: success, no new warnings.
- [ ] **Step 2: Check in the browser, Ollama off.**
  - Start the backend and the frontend with the dev configuration (`.claude/launch.json`; create it if missing).
  - Upload `Documents/test/NLP_Questions_Only.txt` (created in Task 10 Step 1; create it first if needed).
  - Expected:
    - three flagged questions;
    - each with marks 20;
    - Generate disabled with the Ollama reason;
    - Save blocked with the existing "model answer required" message.
- [ ] **Step 3: Check in the browser, Ollama on** (after Task 10 Step 2). Generate Q2. Expected:
  - fields filled;
  - a sources note with page numbers;
  - editing a criterion then saving persists `generation.edited: true` (check `GET /assessments/{id}`).
- [ ] **Step 4: Commit**: `"Assessment form: generate missing model answers and rubrics from the textbook"`

### Task 10: Calibrate and measure on the NLP paper (no code changes except thresholds)

- [ ] **Step 1: Create `Documents/test/NLP_Questions_Only.txt`.** Write the paper's three question texts exactly as `main52.json["parsed"]` has them, each headed "Question N:" and ending "(20 marks)", with no model answers and no rubric. Commit it with Task 10's commit.
- [ ] **Step 2: Ollama.**
  - Run `ollama list` after starting the installed server with `ollama serve` in the background.
  - If `llama3.2` is not present, **stop and ask the user** before pulling it: it is a ~2 GB download.
- [ ] **Step 3: Calibrate (one pass).** On the PR #6-indexed textbook, log each part's best passage score for the 7 real parts, and for the off-topic part "Explain page replacement in operating systems."
  - Set `MIN_PART_SCORE` to the midpoint between the lowest real part and the off-topic score.
  - Check that `ENTAIL_MIN` keeps at least 2 points per real criterion; lower it in steps of 0.05, but not below 0.35, only if not.
  - Record the values and the scores in a comment next to the constants.
- [ ] **Step 4: Generate and grade.**
  - Write `~/satyank-compare/run_generated.py` with two phases:
    - **Phase `generate`** (Ollama on): upload the textbook, parse the questions-only file, call `/api/assessments/generate` for each question, save the assessment, and dump the generated rubric to JSON.
    - **Phase `grade`:** start the same data folder with `OLLAMA_BASE_URL=http://127.0.0.1:9` and grade `NLP_StudentBatch.zip` with `feedback_mode=none`, like `run_reindexed.py grade`.
  - Run each phase once, one at a time.
- [ ] **Step 5: Report.** Write `~/satyank-compare/GENERATION_REPORT.md` with:
  - the generated model answers and rubrics;
  - per student, per question and total: generated-rubric marks next to main's teacher-rubric marks (`main52.json`), the hand grading, and the blind graders;
  - the groups and the mean absolute gap, against the reference targets (same groups; gap ≤ 6.54);
  - any miss, with its cause. **Do not tune further** (user's decision: report, not gate).
- [ ] **Step 6: Commit** the threshold values and the questions-only file: `"Calibrate generation thresholds on the NLP paper; add questions-only test paper"`
