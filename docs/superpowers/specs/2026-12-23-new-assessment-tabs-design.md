# New assessment: two tabs

**Status:** approved 2026-12-23. Frontend only. Amends section E of `2026-12-15-textbook-grounded-generation-design.md`.

## Why

A teacher who already has a marking scheme could not tell where to upload it: the only upload box was labelled for a question paper, and generation was mixed into the same form. The two ways to make an assessment get a tab each.

## What changes

**New assessment** opens with two tabs above one shared form.

| | Upload my own (opens first) | Generate from textbook |
|---|---|---|
| The teacher gives | A document with questions, answers and rubric, or types them in | A paper with only the questions, or types the questions |
| Satyank does | Fills in the form from the document | Writes the missing answers and rubrics from the textbook |
| Generate buttons | None | One per question, and **Generate all missing** |

- **One form.** Switching tabs keeps the title, marks, textbook, questions, answers, criteria and any generation in progress. Only criterion rows nobody has touched (no name, no description, default marks) come and go.
- **Upload my own, with something missing:** the question says what the paper lacks and links to the other tab. The fields stay empty. Nothing is made up, unlike before PR #8, when a paper without a rubric got the question as its model answer and a generic criterion.
- **Generate from textbook, typed questions:** any question without an answer or a rubric can be generated, not only those from an uploaded paper. The question's text and marks are needed first.
- **A paper that already has everything** on the second tab: the form says there is nothing to generate.
- **The tabs stay where they are when switching.** Each tab's description sits below them, so its length can't move them under the pointer.

Two upload boxes over one form make some older gaps easier to hit, so these change too *(found in review)*:

- **Dropping a document on a form that already has content asks first.** It replaces the questions, answers and criteria.
- **A document in which no questions are found** says so and changes nothing. It used to say "Filled in".
- **Uploading keeps the chosen textbook.** It used to go back to "All indexed documents". The choice is locked while questions are being generated.
- **A document still being read when the form is closed is dropped.** It used to land in whichever form was opened next, even a saved assessment being edited.
- **Leaving through the sidebar asks before unsaved edits are lost,** as Close already did, and a grading run that finishes in the background no longer closes the form. The message about a missing textbook names Reference materials and comes before the others.
- **An incomplete criterion** (no name, description or marks) is named as the reason generation can't start, instead of a server error.

## What stays

Editing a saved assessment has no tabs and works as before, apart from the sidebar question above. The parser, the generator, the grader and the API are unchanged. Generating never replaces what the teacher wrote.

## Approaches

- **Tabs over one shared form** (chosen): nothing is lost when switching, and there is one set of save rules.
- **Two separate forms:** a teacher whose paper turns out to lack a rubric would have to start again on the other tab.
- **Only a clearer label on the upload box:** smaller, but generation stays mixed in with uploading.

## Checks

There is no frontend test suite, so these are done by hand in the running app: both tabs with both NLP papers, a typed question generated and saved, switching tabs with text entered and during generation, closing an untouched form, editing a saved assessment, a narrow window, and each of the points found in review.
