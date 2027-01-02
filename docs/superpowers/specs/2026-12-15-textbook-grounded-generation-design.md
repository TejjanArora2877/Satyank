# Textbook-grounded model answers and rubrics: design

Status: approved design (user decisions: approach A; Ollama required (a); teacher flow; approach 3; acceptance reported (a)). Branch `feat/textbook-grounded-generation`, cut from `fix/textbook-extraction` (PR #6, clean textbook indexing). PR #4 is not touched.

**Amended by `2026-12-22-generated-criteria-design.md`:** how passages are found, and how criteria and marks are made when the paper has no model answer and no rubric. The lines it replaces are marked below.

## Why

A teacher who has a question paper and a textbook, but no marking scheme, should still get sound grading. Satyank marks each student against the rubric criterion descriptions, and uses the model answer as supporting evidence. Without them, grading has nothing to mark against.

Today, when a paper has questions but no rubric, Satyank fills the gap silently (`assessment_parser.py:488-520`, called at `:601-616`):

- **Ollama running:** llama3.2 reads only the first 8,000 characters of the paper and rewrites every question. It invents model answers and criteria (5 marks each by default) without seeing the textbook.
- **Ollama off:** each question gets its own text as the "model answer", plus one criterion, "Accurately explains and addresses the core requirements of: …", worth 5 marks (`assessment_parser.py:452-466`).
- **Either way, nothing tells the teacher.** Students are then graded against that.

## What the teacher gets (decided with the user)

```
Q2  Examine the Computational Complexity of ...        Marks [ 20 ]
    ⚠ No model answer or rubric in the paper.
    [ Generate from textbook ]   uses: NLP Clark Wiley ✓

    → after generating:
    Model answer  [ editable text … ]
    Rubric        Universal vs fixed recognition ...   7
                  DCG undecidability ...               7
                  ...                                  6
    ⓘ Generated from NLP Clark Wiley, pp. 69–74, 91. Review before saving.
```

1. **Nothing is invented at upload.** The parser still finds the questions. A question with no model answer or rubric arrives empty and flagged.
2. **The teacher presses "Generate from textbook"**, either per question or "Generate all missing". It is a button, not automatic, because the teacher first picks which textbooks to use and each question takes the model a while.
3. **Four cases:**
   - The paper has both a model answer and a rubric: nothing is generated.
   - It has a model answer but no rubric: the rubric is built from the teacher's answer and checked against the textbook.
   - It has a rubric but no model answer: only the model answer is generated, from per-part retrieval, and each existing criterion is checked to be covered by it (warning if not). The rubric is untouched. *(Designer's call.)*
   - It has neither: both are generated.
4. **Marks.** If the question text states its marks ("(20 marks)", "[20 marks]", "20 marks"), they are used. Otherwise the teacher enters a total before generating. Generation splits that total across the criteria.
5. **Code checks run before the teacher sees anything:**
   - every rubric point is backed by a retrieved textbook passage;
   - the marks add up to the question total;
   - criteria don't overlap;
   - the model answer covers every rubric point;
   - no accidental item-counting wording.

   A failed check is retried once, then shown as a warning on that criterion. If the textbook doesn't cover a part of the question, Satyank says so and generates nothing for that part.
6. **Generated text lands in the normal editable fields,** with the textbook pages it came from. The saved assessment records which parts were generated.
7. **Ollama is required (user's choice (a)).** When Ollama isn't ready, the button is disabled with a reason, and saving is blocked until those questions are filled in by hand. There is no no-LLM generator.

## Goals
- Every generated rubric point is traceable to textbook pages and passes the grounding check, or carries a visible warning.
- A multi-part question gets one criterion per part, each built from passages retrieved for that part alone. *(Replaced by the 2026-12-22 design, section 2: one per row for a table the textbook supports.)*
- Teachers are always told what was generated, from which pages, and what the textbook didn't cover.
- **Acceptance is measured and reported, not a gate** (user's choice (a)). The NLP test paper, with its model answers and rubric removed, gets generated rubrics, and the 8 test students are graded with them.
  - **Reference targets.** The same groups as the hand grading (A, B, H top; then F, G; then C; then D, E at 0), and a mean absolute gap to the hand grading no larger than main's gap with the teacher's own rubric (6.54 marks out of 60, measured on PR #6).
  - **Calibration.** The thresholds get one calibration pass. Then the result is reported as it is, including any miss and its cause.
  - **The comparison is per question**, because generated criteria don't line up one-to-one with the teacher's nine.
  - **Known handicap.** 21 of the 60 marks are comparison-table criteria in the teacher's rubric, while generated criteria are prose.

## Non-goals
- Generating questions, or a whole paper from a topic.
- Generating table-style (comparison) criteria. Generated criteria are prose. *(Replaced by the 2026-12-22 design, section 2.)*
- Any change to grading, retrieval, or how criteria are marked.
- Flagging off-topic submissions (deferred by the user).
- A no-LLM fallback generator.

## Anti-goals (failure even if it "works")
- Anything reaching students' marks that the teacher was not shown as generated.
- A rubric point that came from the LLM's own knowledge rather than the selected textbook, without a warning.
- Generation silently overwriting what the teacher or the paper provided.
- A part of the question silently left without a criterion.

## Approaches considered
1. **One LLM call per question.** Retrieve once, then ask for the model answer and rubric together as JSON. It is the simplest, but a 3B model is unreliable at structured rubrics with marks, and one search for a multi-part question finds passages for only one part.
2. **Answer first, then rubric by code.** The LLM writes the answer, and code groups its points into criteria. The rubric is guaranteed to match the answer, but this still uses a single search for the whole question.
3. **Split the question into its parts (chosen by the user).** Each part gets its own search, its own answer paragraph and its own criterion. Each LLM call is short and focused, and coverage is per part. It costs roughly 2–4 LLM calls per question.

## Design

### A. Parser: stop inventing (`assessment_parser.py`)
- **Remove the Ollama fallback** (`_call_ollama_parser` and step 3 of `parse_document`), and the placeholders: model answer = question text, the "Core Concept Alignment" / "Accurately explains…" criterion, and the empty-document "Assessment Question" stub.
- **Missing parts come back empty.** A question with no model answer gets `model_answer: ""`. A question with no criteria gets `criteria: []`. Each question gains `needs_model_answer: bool` and `needs_rubric: bool`.
- **Marks.**
  - Only the invented *content* goes: placeholder answers, criteria and questions. A real criterion found in the paper without stated marks still gets the parser's default 5 marks. So do the form's existing defaults. Those marks are visible and editable in the form. *(Designer's call; changing that is out of scope.)*
  - When the question states a total that disagrees with its rubric's sum, the rubric's sum is used, and the form shows the mismatch.
- **Question marks are read from the question text**, using a stated total such as "(20 marks)" or "[20 marks]". `max_marks` is that value, or `null` when there is no rubric and no stated total. `total_marks` is the sum of the known values.
- **Papers the deterministic parser can't structure** now return its best result (or a single empty question) instead of an LLM rewrite. The teacher fills or fixes them in the form.
- Existing tests that assert the placeholders (`tests/test_tables_and_autofill.py`) are updated to the new contract.

### B. Generation service (new `services/rubric_generator.py`)
Input: question text, question total marks, doc scope, and optionally the teacher's model answer. Output: the model answer, criteria, sources, warnings and uncovered parts.

1. **Split into parts (code first).** *(Rules refined after the builder check; designer's call.)*
   - Split the question into sentences.
   - A sentence starts a new *part* if it begins with an instruction verb or a question word, or ends with "?". Instruction verbs: explain, describe, compare, contrast, distinguish, discuss, analyse/analyze, examine, evaluate, define, outline, justify, show, derive, prove, list, state, identify, illustrate, synthesize, summarise, assess. Question words: how, why, what, which.
   - **Inside a sentence, a coordinated instruction verb also starts a new part.** That means one following ", " or ", and " / "; and" (e.g. "Distinguish …, analyze how …, and compare …" gives three parts).
   - Lettered sub-parts ("(a)", "(b)", "i.", "ii.") are always parts.
   - **Context:**
     - Leading sentences that are not instructions are context.
     - So is an opening instruction sentence when two or more parts follow it. That is a framing sentence such as "Synthesize the core architectures of A and B".
     - Context is prepended to every part's search query and LLM prompt, so topics named only in the framing sentence still reach every part. *(Replaced by the 2026-12-22 design, section 1: the search uses the part's own words first; the prompt still gets the context.)*
   - **Tables in the question.** Sentences that come from a table linearised into the question ("For X, Y is Z.") are neither parts nor context. They are left out of search queries. They are given to the LLM, as the table the question refers to, only for a part that mentions a table or comparison. *(Replaced by the 2026-12-22 design, section 2: for the part the table belongs to, and each row is searched for.)*
   - Limit 1–5 parts: adjacent parts are merged, shortest first, until there are 5.
   - **LLM fallback:** only when code finds a single part and the question is longer than 40 words. The LLM is asked to list the separate things the question asks for, one per line, as phrases quoted from the question; lines it returns that are not substrings of the question are rejected.
2. **Retrieve per part.** `HybridRetriever.retrieve_evidence(context + part, top_k=5, doc_scope)`. *(Replaced by the 2026-12-22 design, section 1.)*
   - **Full passages.** The retriever's citation snippet is only the first 300 characters of a chunk. The generator therefore looks up each citation's full chunk text, read-only, in `document_chunks`, matching on `document_id`, `page_number` and the snippet as a text prefix (with any trailing "..." removed). It uses the full text for the LLM and for the checks. Retrieval itself is unchanged. *(Designer's call.)*
   - **Front matter is skipped** *(added after the first runs)*. *(Replaced by the 2026-12-22 design, section 1: removed.)* A table of contents, list of figures or tables, notes on contributors, preface, or an introduction that narrates what each chapter covers ("In Chapter 3 Chelba offers …") names every topic, so it ranks high, but it is about the book, not the subject. A passage is skipped when its page opens with one of those headings or when it narrates a chapter (citations such as "see Chapter 4" or "Chapter 5 of this book" don't count). The generator asks the retriever for 3 × 5 candidates and keeps the first 5 that are not front matter.
   - **Coverage check:** if the best passage's `similarity_score` is below a threshold, the part is *uncovered*. It gets no criterion, and the teacher is told which part it is. The threshold is calibrated on the NLP paper: every real part covered, and an off-topic part (e.g. "Explain page replacement in operating systems") uncovered.
3. **Write the part's answer (LLM call 1).**
   - Input: the part, the context, and the passages numbered [P1]…[P5].
   - Instruction: answer only from the passages, in 60–180 words; reply `NOT_COVERED` if they don't answer it.
   - Settings: temperature 0 with a fixed seed, so repeated runs on the same paper agree.
   - A `NOT_COVERED` reply makes the part uncovered.
   - **With a teacher answer:** no call. The teacher's sentences are assigned to the part they are most similar to (MiniLM embeddings), and those sentences become the part's paragraph. A part with no sentences assigned gets a warning.
4. **Build the criterion from the answer's sentences** *(changed after the first runs)*. *(Replaced by the 2026-12-22 design, section 3; still true for a teacher's answer.)*
   - **Facts:** each sentence of the part's paragraph is one fact. The description is those sentences, in order. The grader marks a criterion fact by fact, so a student who words one fact differently loses only that fact's share of the marks.
     - *Why not ask the LLM for the points:* asked for 2–4 points, llama3.2 gave 1–2, often reworded, so one missed wording cost a whole criterion. Asked for 4–6, it still gave exactly 2, on every call. The number of facts now comes from the answer itself; there is no fixed count.
   - **Name (the only LLM call here):** the LLM names the criterion from the part and its facts (at most 8 words). If it twice returns something unusable, the name is the part's own first 8 words.
5. **Code checks.**
   - *(Replaced by the 2026-12-22 design, section 3.)* **Generated answers:** a sentence is left out of the criterion (it stays in the model answer) when:
     - it is an instruction (opens with an instruction verb or question word) or describes the marking; if nothing else is left, the criterion is blank with "No factual point was left after the checks; write this criterion by hand", so saving is blocked until the teacher writes it;
     - no passage entails it (DeBERTa NLI, `ModelsLoader.predict_nli_batch`, ≥ 0.5) — unless every sentence is unbacked, then all are kept with "Not backed by the selected textbooks" warnings;
     - the grader's own `_extract_enumeration_items` would mark it by counting listed items — unless it is the only fact left, then it is kept with a warning.
   - **Teacher answers:** the teacher's sentences are all kept; unbacked or listing ones only warn.
   - **No overlap:** no two criteria's descriptions may have cosine similarity ≥ 0.85 (MiniLM). Otherwise there is a warning on the later one.
   - **Marks:** the question total is split across criteria in proportion to their number of facts (a generated criterion counts only its backed facts, at least 1). *(Replaced by the 2026-12-22 design, section 4; still true for a teacher's answer.)* Values are rounded to 0.5 by largest remainder, so they sum exactly to the total. Each criterion gets at least 0.5.
   - NLI and similarity thresholds start at 0.5 (entailment) and 0.85 (similarity). The builder calibrates them on the NLP paper.
6. **Assemble.** The model answer is the parts' paragraphs, in order, separated by blank lines. If the teacher gave the model answer, it is unchanged. Criteria follow part order. Each criterion carries `sources` (document title + page numbers of its passages) and `warnings`. The response also lists `uncovered_parts`.

### C. API
- `POST /assessments/generate`, body `{question_text, max_marks, doc_scope, model_answer?, criteria?}`. When `criteria` is given (rubric-only case), only the model answer is generated, and the criteria are returned unchanged with coverage warnings.
- **Textbook scope.** Generation uses the form's existing textbook selection: the same `doc_scope` the assessment is graded with, either "ALL" ready documents or one document. "ALL" is valid; lecture notes count as reference material. The mockup's tick is illustrative, not a new multi-select. *(Designer's call.)*
  - Returns `{model_answer, model_answer_generated, criteria: [{name, description, max_marks, sources, warnings}], uncovered_parts, sources, model}`.
  - It is one question per request. The form calls it once per question for "Generate all missing", so progress shows per question.
- **Errors:**
  - 503 with a plain message when Ollama isn't ready (same check as `/health`).
  - 400 when `max_marks` is missing or ≤ 0.
  - 400 when no ready document is in scope ("Upload a textbook first").
  - 422 when every part is uncovered ("The selected textbooks don't cover this question").
- Requests run in the worker threadpool (plain `def`). Each Ollama call uses `OLLAMA_GENERATION_TIMEOUT_SECONDS`; a timeout returns 504 for that question only.

### D. Persistence (migration 6)
- `assessment_questions.generation TEXT NULL` holds JSON:
  `{"model_answer": "generated" | "teacher", "rubric": "generated", "edited": bool, "model": "...", "generated_at": "...", "sources": [...], "warnings": [...], "uncovered_parts": [...], "criterion_warnings": {"<criterion name>": [...]}}`.
  `criterion_warnings` keeps each criterion's warnings, so they are shown again after saving; it is empty for records saved before it was added.
  It is NULL for questions with nothing generated.
- `AssessmentQuestionCreate` / `Response` gain an optional `generation` object. Create and update store it.
- The form sets `edited: true` when the teacher changes a generated field.

### E. Assessment form (`AssessmentsRubrics.jsx`)
*(Amended by `2026-12-23-new-assessment-tabs-design.md`: a new assessment has two tabs, and questions typed in by hand can be generated too.)*
- **Flagged questions** show "No model answer or rubric in the paper", with a **Generate from textbook** button that uses the form's textbook selection. There is also **Generate all missing** at the top.
- **The button is disabled** when `/health` reports Ollama not ready ("Generation needs Ollama, which isn't running"), when no total marks are entered, or when no ready textbook is selected. `/health` is checked when the form opens and every 10 seconds while it is open, so starting Ollama later enables the button.
- **While generating,** the question shows progress. Afterwards the fields are filled, with the note "Generated from <title>, pp. … Review before saving.", per-criterion warnings (saved with the question and shown again in the form and the assessment view; editing a criterion's description clears its warnings), and any uncovered parts ("Not in the selected textbooks: '<part>' — write it yourself or remove it from the question").
- **Saving is blocked** while any question has an empty model answer or no criteria. The form already validates this (`AssessmentsRubrics.jsx:263-267`); it now actually applies, because the parser no longer fills placeholders.

### F. Evaluation (acceptance)
1. Build a questions-only variant of `Documents/test/NLP_Comprehensive_Assessment.pdf`: its three question texts, each with "(20 marks)", and no model answers or rubric. Store it as `Documents/test/NLP_Questions_Only.txt`.
2. Parse it, generate all three questions with Ollama (llama3.2, temperature 0, fixed seed) on the PR #6 textbook, and save.
3. Grade the 8-student batch deterministically, with no LLM in grading.
4. Report per student and per question against the hand grading and blind graders, and against main's run with the teacher's rubric. Include the generated rubric in the report. Report any miss of the reference targets with its cause; don't tune until it passes.
5. Running Ollama locally means starting the installed `ollama serve` (already installed; nothing new is installed).

## Constraints
- **Grading stays deterministic** and does not use the LLM. Only generation does.
- **All LLM calls go to the configured Ollama** (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`). No other provider.
- **Tests never call a real LLM.** Ollama is mocked at the HTTP boundary. `conftest.ollama_offline` refuses real connections only for the modules it patches by name, so the new `rubric_generator` module is added to it.
- **Based on PR #6.** It needs clean textbook passages.

## Left to the builder
- The exact coverage, NLI and similarity thresholds, calibrated as above and recorded in code.
- Prompt wording, within the rules above.
- The layout details of the form changes.
- Whether "Generate all missing" runs questions one after another or two at a time. Default: one after another, because a local model is the bottleneck.
