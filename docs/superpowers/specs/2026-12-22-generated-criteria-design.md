# Generated criteria that mark like the teacher's: design

Status: **approved by the user on 2026-12-22**, then built. What changed while building is listed under "Changed while building"; the text there wins over the sections above it. Plan: `docs/superpowers/plans/2026-12-22-generated-criteria.md`.

This changes how criteria are generated when a paper has **no model answer and no rubric**. It amends `2026-12-15-textbook-grounded-generation-design.md`; the section "What this replaces" lists the exact lines. Everything else in that document stands.

Two earlier generators are mentioned below. **"PR #8 now"** is `f547fc2`, the head of the pull request. **"The version before"** is `51f19a1`, five commits older, which is what the app on the Mac mini runs. "Today" means PR #8 now.

## Why

Satyank already writes a model answer and rubric from the textbook when a paper has none. The model answer is good enough. The criteria are not. In PR #8 now they are the answer's own sentences: long, some of them only repeating the question, with marks split by how many llama happened to write. A good student who words them differently loses marks, and a confidently wrong one earns some.

The goal is that grading with a generated rubric lands as close to the teacher's hand marks as it can with the same small local model (llama3.2). A bigger model is not an option.

## What the teacher sees

```
Q2  Compare the measurement scales shown in the table ...   Marks [ 20 ]

    Rubric
    Explain how precision and recall judge a system          10
        Recall measures the fraction of relevant documents ...; ...
    Scale Nominal                                             2.5
        For Scale Nominal, Meaningful comparison is equality only, ...
        ⚠ These 4 criteria come from the table in the question. A student who
          copies the table can earn their 10 marks.
    Scale Ordinal                                             2.5
    ...
    ⓘ Generated from NLP Clark Wiley, pp. ... Review before saving.
```

The fields stay editable. The page list stays where it is now, once per question. The warnings use the per-criterion warning lines the form already has.

## Goals

- A generated rubric grades closer to the hand marks than today's generator, on papers it was not designed on.
- Every criterion point is backed by the selected textbook, or carries a visible warning.
- Every automatic decision a teacher could disagree with is visible: a criterion resting on one fact, a table marked or not marked, a part with nothing backed.
- Generation stays well inside a minute per question on the Mac mini. (It is slower than today; see section 6.)

## Non-goals

- Any change to grading, to the retriever, or to how a criterion is marked.
- The cases where the teacher supplied something. If the paper has a model answer, the teacher's sentences stay the facts and the marks are split as now. If it has a rubric, the rubric is untouched. Four shared steps do change for them: how passages are found (section 1), which part's answer prompt shows the table (section 2), a safety limit on the naming call (section 3), and marks tokens being taken out of the question's text (section 4).
- Calculation questions. No test covers them, and the textbook check cannot confirm a computed number.
- Flagging off-topic submissions (deferred by the user).
- Tables in other sentence shapes. Only rows the app already writes as "For X, Y is Z." are recognised; any other table is treated as ordinary text, as today.

## Anti-goals (failure even if the scores improve)

- **Hand-picked rules.** No fixed number of facts, no lists of words or headings, nothing fitted to one paper or one textbook.
- **Using marking data.** Generation never reads the teacher's rubric, hand marks or student answers.
- A point from the model's own knowledge that reaches the rubric without a warning.
- A teacher's own point dropped or reworded.

## Approaches considered

1. **Clean design (chosen).** Described below. It beat PR #8 now in 12 of 12 runs, with no hand-picked rules.
2. **Clean design plus voting.** llama also writes three practice answers, and only facts most of them contain are kept. It scored about 0.8 marks better on the same 11 runs, for about 2.5 times the llama calls, and one of its runs hit the 60-second limit. Too little gain for the cost and risk.
3. **The first strong design ("v6").** On one wording per paper it averaged 10.1 against 11.7 for the clean design. It depends on a list of front-matter headings, the word "table" and fixed sentence counts, and it gave marks for repeating an experiment's readings. Ruled out by the no-hand-picked-rules requirement.

Also tried and dropped: listing facts straight from the textbook, model-written wrong answers as a filter, one search per topic, and a relevance cut-off. Results are in `~/satyank-compare/BRANCH_NOTES.md`.

## Design

### 1. Finding passages

- **Search with the part's own words.** Today the question's opening sentence is put in front of every part, which pulls in the wrong pages when that sentence names chapters or authors.
- **If that finds nothing** (best score under the existing `MIN_PART_SCORE`), search again with the previous part in front, then with the opening sentence in front. The first search that finds something is used. This keeps "state the manual work it still requires" and "Consider the French Revolution. Explain its causes." working.
- **If none does,** the part is uncovered and is reported as today.
- `MIN_PART_SCORE` stays at -3.5. With the new searches, the parts on all four test papers score between -0.6 and 9.5 once found, and off-topic questions score -9.3 or lower when searched with their own words. *(Added: with an on-topic part in front they can pass; see "Known weak spots".)* The comment beside the constant is updated with these figures.
- **The front-matter filter is removed** (`is_front_matter`, its two patterns and the 3x candidate request, added in `44ba1bd`). It is a word list fitted to one textbook, and every result below was measured without it.
- These rules also apply when only the model answer is generated, and when passages are looked up for a teacher's answer. For a teacher's answer, passages only decide warnings and page numbers. Neither case was measured.

### 2. The table in the question

- **Whose table it is.** The table belongs to one part: the one the cross-encoder scores closest to the table's rows. The word "table" plays no role, and rows are never marked twice. Only the owning part's answer prompt shows the table. Today that depends on finding "table" or "compar" in the part (`write_part_answer`).
- **Extra passages.** That part also gets the best passage for each row, if it isn't already there.
- **Is it subject knowledge?** Each row is checked against the passages found for it. A row is supported when the textbook states the whole row, or more than half of its cells (a cell is one "Header is Value"). The table is marked only when more than half of its rows are supported.
  - Marked: each row is its own criterion, named after the row ("Scale Nominal"). An unsupported row is kept, with the existing "Not backed by the selected textbooks" warning. Its pages are not added to the question's page list.
  - If the table is marked but its part gets no answer from the textbook, the rows are still marked, and they stand in for that part in the model answer. The part is then not reported as uncovered. *(My call; this never happened in the runs.)*
  - Not marked: the part gets an ordinary criterion from its answer. This is what happens to experiment data and blank templates. *(Corrected: tables with planted mistakes were listed here too. They can be marked; see "Known weak spots".)*
- **Why one criterion per row.** The grader takes half a criterion away for each contradiction it finds. With the whole table in one criterion, one misread cell halves the marks for every row.
- **For this check only,** the textbook is read in longer stretches: consecutive sentences, up to 190 tokens. That leaves room for the row itself inside the 256 tokens the language-check model can take. Otherwise rows whose facts are spread over a paragraph look unsupported.

### 3. The facts of an ordinary part

- **Listing.** llama writes the part's answer paragraph as today. A second call lists every separate fact in it, one per line, each a complete sentence that stands on its own. There is no minimum or maximum. The prompt asks for the answer's own technical words, names, dates and numbers, and forbids "such as", "including", "e.g." and "for example".
- **Tidying.** Inside a fact, a full stop followed by a space ("et al.", "v.") is removed and "; " becomes ", ", because the grader would cut the fact in two there.
- **A fact is kept only if all of these hold:**
  1. the answer paragraph states it;
  2. a textbook passage states it;
  3. the grader would not mark it by counting listed items;
  4. the question doesn't already say it. Two checks: the question's text entails it, or the real grader would give the question's own wording at least half marks for it;
  5. it doesn't say the same as a fact already kept (each entails the other).
- "States" and "entails" mean the existing language check at the existing 0.5 line. "The question" here means its context and parts, without the table rows.
- **If no fact is kept,** the criterion uses the facts that failed only check 2, each with a "Not backed" warning. If there are none of those either, the criterion is blank with the existing "write this criterion by hand" message, which blocks saving.
- The description is the kept facts joined with "; ". The criterion is named with the first 8 words of the part. The naming call is dropped for this case.
- **The naming call gets a length limit where it is still used** (a teacher's own answer). On the Mac mini it sometimes never stops: llama keeps writing until the 60-second limit, and the whole question fails with "Ollama took too long to answer". That happened in 3 of 12 runs of PR #8 now, and the same three failed again when repeated. With a limit of 48 tokens all three finished, and an unusable reply falls back to the part's own words, as the code already does.

### 4. Marks

- **Between parts.** If every part states its marks ("(8 marks)") and they add up to the question's total, each part gets exactly those marks. If they don't add up, they are used as weights. If any part states none, all parts are worth the same. Today a part's marks depend on how many points the generator happened to keep.
- **Reading stated marks.** They are read from the question as written, before anything is removed from it. A part's marks are the first marks token between its words and the next part's words. A further token after the last part is the question's total, and so is a single token on a question whose other parts have none. Tokens are the bracketed form the app already recognises, with a unit ("(8 marks)", "[8 marks]").
- **All marks tokens are taken out before the question is split,** searched or put in a prompt. Left in, "(a) Explain X. (8 marks) (b) Discuss Y. (12 marks)" is not split at all.
- **An uncovered part that states its marks keeps them,** as a blank criterion the teacher must write, which blocks saving. Otherwise an "(8 marks)" part could end up worth all 20. When marks aren't stated, the covered parts share the total, as today. *(My call; it never happened in the runs.)*
- **Inside a table part,** the rows share the part's marks equally. If there are too few marks for 0.5 per row, the rows become a single criterion.
- `split_marks` itself is unchanged and still does every split that isn't given by the question.

### 5. Warnings

| When | Text |
|---|---|
| An ordinary criterion has exactly one fact | "Rests on one fact: a student gets all of its marks or none. Consider adding more." |
| The question's table is marked (shown on the first row's criterion) | "These N criteria come from the table in the question. A student who copies the table can earn their M marks." |
| The question's table is not marked (shown on that part's criterion) | "The table in the question is not marked: the textbook doesn't back most of its rows." |
| An unsupported row or fact is kept | existing "Not backed by the selected textbooks: ..." |
| Nothing usable is left | existing "No factual point was left after the checks; write this criterion by hand" |

- The overlap warning stays for ordinary criteria. It skips table rows, which are alike by nature.
- Criterion names are made unique within a question ("... (2)"). Saved warnings and the grader both look criteria up by name.

No API, database or form change is needed. These all use fields that exist on the PR branch.

### 6. Speed

The new checks are heavier than today's, so two things are part of the design, not later tuning:

- Generation's own language checks are sent sorted by length. This happens in the generation code; the shared model code and the grader don't change.
- The table check stops as soon as a row's result is certain, and tries short stretches of text before long ones.

Neither changes a result: the rubrics came out identical. Without them the checks alone would take about 40 s per question.

It is still slower than today. Measured end to end on the Mac mini, three-question NLP paper, nothing cached:

| | Whole paper | Per question | llama's part of the whole paper |
|---|---|---|---|
| PR #8 now | 60 s | 20 s | 35 s |
| The version before | 78 s | 26 s | 55 s |
| This design | 106 s | 35 s | 70 s |

The extra time is the second llama call, which lists the facts, and the table check.

## What was measured

Average gap between Satyank's total and the hand marks, out of 60 (lower is better). Generator columns are the mean of three runs, one at the normal settings and two with llama's wording varied.

| Paper | Teacher's rubric | PR #8 now | The version before | This design |
|---|---|---|---|---|
| NLP | 6.5 | 12.9 | 9.9 | 7.6 |
| Law, biology, history | 9.4 | 20.8 | 16.0 | 14.8 |
| Other textbook chapters, set 1 | 10.1 | 20.8 | 20.3 | 12.5 |
| Other textbook chapters, set 2 | 8.7 | 19.5 | 18.0 | 12.1 |
| **Average** | **8.7** | **18.5** | **16.0** | **11.8** |

- **Against PR #8 now:** better in 12 of 12 runs. The three runs that timed out were scored with the naming limit from section 3, so they count for PR #8, not against it.
- **Against the version before:** better in 11 of 12. The exception is one law, biology and history run (17.6 against 10.7).
- **The confidently wrong student** averages 8.8 marks, against 18.4 for PR #8 now and 22.9 for the version before. The right figure is 0.
- **A student who only copies out the NLP questions** gets 28.7 at the normal settings (34.0 and 32.2 with llama's wording varied). That is worse than PR #8 now (24.6), and better than the version before (45.2) and the teacher's own rubric (31.0). The marks come from the tables.

**Limits of this evidence**

- Only the NLP paper has real students. AI agents wrote the students for the other papers, and the law, biology and history chapters.
- The design was chosen after seeing results on all four papers, so none is a fully unseen test.
- **It was measured only on the Mac mini.** llama's output differs between machines. On the user's laptop, the version before scored 6.6 on the NLP paper and PR #8 now 15.8; on the mini they scored 9.2 to 10.7 and 10.0 to 16.8. The gain is not yet shown on the laptop, where 6.6 is the figure to beat.

## Known weak spots

- **Short questions lose central facts.** The grader gives full marks for just repeating a short question ("Define tokenization." earns "Tokenization is the process of dividing a text into units"), so check 4 drops the fact. In 4 of 12 short questions the definition itself was lost. Without that check, good short answers get 3.3 of 5 instead of 2.9, but repeating the question gets 0.8 instead of 0. On the four long papers the check makes no difference on average (11.8 with, 11.6 without), but copying out the NLP questions would earn 37.7 instead of 28.7. The check stays, and the teacher is told which facts it left out.
- **A table with wrong values can be marked.** Only the whole row or most of its cells have to be found, and a row with one wrong cell can pass both. A warning per unsupported cell doesn't help: in the NLP paper's correct tables, 21 of 44 cells aren't stated word for word. The table's warning asks the teacher to check the values.
- **The table can go to the wrong part.** "(a) Define a measurement scale. (b) Compare the scales in the table." gives it to (a). Five rules were tried on 40 made-up questions: the approved one is right in 22, the part before the table in 21, the part closest to the column names in 22, or to the column and row names in 26, and plain text similarity in 14. None is reliable, so the approved rule stays, and the warning names the part.
- **A copied table with a question mark in a column title** ("Stable?") gets almost nothing, because the grader cuts the student's rows at the question mark. Prose answers are marked right. Only the grader or the paper reader can fix that.
- **An off-topic part after an on-topic one passes the coverage check,** because the words in front find pages. llama then writes from its own knowledge or about the pages it was given. Scores don't separate this from a real follow-up ("Explain its main limitations"), so such a part carries a warning. It appears on 3 of 135 criteria in the test papers, all the same genuine follow-up.
- **Thin criteria.** Sometimes only one fact survives (5 of 72 ordinary criteria). The 12-mark law criterion rested on one fact in all three runs, and in two of them the confidently wrong student earned all 12. The design warns about this; it doesn't prevent it.
- **Table marks reward copying.** So does a teacher's rubric that marks the table. The design makes it visible.
- **A marked table's part is marked on its rows only.** If one sentence asks for the comparison and for something else, the something else isn't marked. The table warning is the teacher's cue.
- **The model answer, the facts and the checks share the same passages.** A passage that misleads llama can mislead the checks too.

## Changed while building

Found by building, by an independent review of the branch, and by the checks above. On the four test papers these change only two descriptions (a "; " inside a table cell) and no score.

- **Marks tokens cover more layouts.** A token gives its marks to all parts since the one before it, so "(a) Define X and explain Y. (8 marks)" gives 4 and 4. "Explain X. (2 marks) Give an example. (8 marks)" is one part with 10. A total or subtotal is recognised wherever it stands ("(Total: 20 marks)" too), marks may be written before the parts, "(8 pts.)" is read, and parts merged to the limit of five add their marks. Where a paper can be read in more than one way, the reading whose numbers add up wins.
- **What counts as a part.** A lettered first part is a part, not an introduction. "a)", "a.", "i)" and numerals up to x are letters too, and a lettered line needs no full stop and no known verb. A marks token ends a sentence. A title line isn't glued to the first part. An opening with marks of its own is a part ("Give two uses. (4 marks) Explain Y. (8 marks) ..."), and text above an inner list isn't one ("(a) Consider a stack. (i) ... (ii) ..."). These also apply when the teacher supplied an answer or a rubric. Of 6,000 made-up questions with known parts and marks, all are read right except 78 where the approved rule takes an opening instruction without marks as the introduction.
- **What counts as a table:** two or more rows that share a column header, in upper or lower case. Rows are read line by line first, so "Roe v. Wade" doesn't cut one in two. Any other sentence in that form is ordinary text, and gets no "not marked" warning. Checking stops as soon as too many rows have failed.
- **llama's split into parts** is asked for only when the question is long without its table, and a line it copies from the table is no part.
- **A row is one fact for the grader:** "; ", full stops and question marks inside it are removed, as in ordinary facts. It gets the existing "such as" warning when the grader would mark it by counting items.
- **Rows the grader mixes up are worded differently.** It takes "For Merge sort, ..." and "For Quick sort, ..." (a table without a title above its first column) for two rows about "sort" that contradict each other, so a perfect copy of the table got 0 of 12. Such rows become "For Item Merge sort, ...". Rows with the same name lose their "For". A perfect table answer then gets 12 of 12 in the five tables tried, and so do prose answers. With the values swapped between the rows it gets 4 to 9 instead of 0.
- **Facts are joined with full stops instead of "; "** in the rare case where the grader would read the joined text differently. This never happened in the runs.
- **New or longer warnings:**

| When | Text |
|---|---|
| Added to the two table warnings | "Check the table's values: most of them were found in the textbook, maybe not all." With a criterion per row also: "They mark the part "..."." |
| Check 4 dropped a backed fact because the question's wording earns it (20 of 72 ordinary criteria) | "Left out, because the grader would give a student who only repeats the question the marks for it: .... Add it back if you want it marked." |
| The part's own words found nothing and the search needed the text before it | "The textbooks were found to cover this part only when it was searched together with the text before it. Check that these facts answer it." |
| A part with stated marks isn't covered | "The selected textbooks don't cover this part; write this criterion by hand" |

- **A question without any text** is refused with "Enter the question's text first."

## Acceptance

Result on the Mac mini, 2026-12-22: points 1 to 3 are met. All 12 recorded rubrics are reproduced (two table descriptions differ as described above, same scores). The NLP paper took 104 s through the app's endpoint with nothing cached, 35 s per question. Point 4, the laptop, is open.

1. **The built version reproduces the experiment.** On the Mac mini at the normal settings, generated names, descriptions and marks (not warnings, which the experiment didn't write) match the recorded rubrics (`~/satyank-compare/runs/{nlp,su,ho,fi}_cg.json`) on all four papers. Any difference is explained before going on. (llama can change a word between two identical runs, so a small wording difference alone is not a failure.)
2. The full test suite passes, and tests never call a real LLM.
3. The time per question is measured in the app itself.
4. **Before PR #8 is merged,** the NLP paper is generated and graded on the laptop with this design, PR #8 now and the version before. The result is reported as it is. If this design does worse than either, the user decides what happens.

As in the earlier design, scores are measured and reported, not a gate. The exception is point 4, which is the user's decision.

## Where it is built

- **On top of `f547fc2`,** the current head of PR #8, as new commits on `feat/textbook-grounded-generation`. The laptop's unpushed `e56eb7a` is not used: it reverts the same criterion step this design replaces, so it should not be pushed as well.
- In a separate worktree, so the app running from `~/Satyank` isn't disturbed.
- **PR #8's description is corrected when this is pushed.** It says the model answer is the limit; the swap test showed the criteria are.
- Pushing needs `hitvenger` signed in on the machine that pushes, and the user's go-ahead.

## What this replaces in the 2026-12-15 design

| There | Now |
|---|---|
| Non-goal "Generating table-style (comparison) criteria. Generated criteria are prose." | A table the textbook supports is marked row by row (section 2) |
| Goal "one criterion per part" | One per part, or one per row for the part that owns a marked table |
| B.1 "Context is prepended to every part's search query" | Part's own words first, context only as a fallback. Context still goes into the answer prompt |
| B.1 table sentences "are left out of search queries" | Still left out of the part's query; each row gets its own search |
| B.2 "Front matter is skipped" | Removed |
| B.4 facts are the answer's sentences, plus a naming call | Listed facts with the checks in section 3, no naming call. For a teacher's answer, unchanged except for the naming limit |
| B.5 marks "in proportion to their number of facts" | Section 4. Unchanged for a teacher's answer |

## Left to the builder

- Function boundaries inside `rubric_generation/`. The question, its parts and its rows are passed as arguments, not kept in module state, because requests run in parallel threads.
- Prompt wording, starting from the tested prompts in `~/satyank-compare/spikes/w.py`. A changed prompt means acceptance point 1 can no longer match and the papers must be graded again.
- Which existing tests change with which step.
