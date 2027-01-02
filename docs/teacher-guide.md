# Satyank for teachers

This guide covers coding problems, classes, assignments and timed tests, and grading code.
Written answers (reference materials, rubrics, *Grade answers*) work as before; the
[README](../README.md) describes them.

The sidebar has three groups:

- **Set up**:
  - **Coding problems**: your problem bank.
  - **Code playground**: run any program yourself.
- **Grading**:
  - **Grade code**: code handed in outside Satyank.
- **Teaching**:
  - **Classes**: your students.
  - **Assignments**: work you give them.

Admins also see **People** and, on a laptop, **Host a classroom**.

---

## 1. Write a coding problem

**Coding problems → New problem.** Choose its kind:

| Kind | Students write | It is checked by |
|---|---|---|
| Standard input | A whole program that reads input and prints output | Comparing the output with each test's answer |
| Function | `class Solution` with one method, as on LeetCode | Calling the method with each test's arguments |
| SQL | One query | Comparing its rows with the expected rows, on tables each test sets up |
| Web page | HTML, CSS and JavaScript files, or React | Opening the page in a browser and following each test's steps |

The problem then has these tabs:

1. **Statement.** Markdown, with `$...$` for math. Describe the input and output, and give the limits on the values.
2. **Settings.** Time and memory limits, the languages allowed, the checker, and starter code:
   - **Time limit.** It is set for C and C++. Slower languages get more time automatically (Java ×2, Python ×5, and so on), and you can change that per language.
   - **Checker.** The default compares words and numbers, ignoring spacing. Other checkers compare floating-point numbers within a tolerance, accept any order, or use your own checker program.
3. **Tests.** Tests come in groups, and each group has points:
   - A *Sample* group is shown to students and used by **Run**; it usually carries 0 points.
   - In an *all-or-nothing* group, judging stops at the first failed test.
   - Add tests one by one, or upload a ZIP: `1.in` with `1.out`, or HackerRank's `input/input01.txt` with `output/output01.txt`.
   - **Generate answers** runs your main solution to write the expected outputs for you.
4. **Solutions.**
   - Add your **Main solution** (it must pass everything).
   - Optionally add *wrong* solutions with the verdict each should get, such as a slow one that should hit the time limit. They prove your tests catch common mistakes.
5. **Validate.** Runs every solution against every test. A problem is used in assignments only when validation passes; then **Mark ready** on the Solutions tab.
6. **Try it.** Solve the problem as a student would.

**Export** saves a problem as a ZIP that another Satyank can **Import**. It is validated again on import, because time limits depend on the computer.

### Web-page tests

Each web test is a list of steps: things to do (`click`, `fill`, `press`, `select`, `check`,
`uncheck`, `hover`, `wait`) and things to check (`exists`, `missing`, `visible`, `hidden`,
`text`, `value`, `attribute`, `style`, `count`, `class`, `no_errors`, `console`). The Tests tab shows each test in plain
words next to its JSON, and has an example to start from. A test can also be a short
script using `test(...)` and `expect(...)`; it earns the share of its checks that pass.
Students see sample tests written out as steps.

---

## 2. Set up a class

1. **Classes → New class.** Give it a name and, optionally, link it to a Google Classroom or Teams class.
2. Add students:
   - one by one;
   - **Import CSV** (a *Name* column; *Roll no* and *Email* are used when present);
   - or from Classroom or Teams.
   - or let them ask: see [Students who ask to join](#students-who-ask-to-join).
3. New students get a **one-time code**. The sign-in sheet lists each student's username and code. Each code works once, for 14 days; **Print** the sheet, or copy it, straight away.
4. A student who forgets a password: select them and **Make codes**. The new code replaces the old one.
   On a school's server, you can make codes only for students you teach in all their classes. For a student who
   is also in another teacher's class, ask an admin (**People**): a code lets whoever holds it
   set the student's password.

Students sign in with their username and code, then choose a password. In Enterprise
mode they can also use the organization's Google or Microsoft sign-in, when the admin has set it up.

---

### Students who ask to join

Students can ask to join a class from the app, and you decide:

- A number beside **Classes** shows how many are waiting. Open the class, then **Approve** or
  **Decline** each one. A new student's account is made only when you approve, with the username
  and password they chose.
- Check the name before you approve: anyone with the code can send a request.
- **Accept requests** turns this off for a class.
- On your own computer, students ask after joining your classroom. At a school, students without
  an account need the school's **join code**: an admin turns it on under **People**, and the class
  page shows it to you.

## 3. Give an assignment

**Assignments → New assignment.**

**Kind:**
- **Coding**: problems from your bank, each with its points.
- **Written**: students upload a PDF, Word or text file, or type their answer. It is graded by the written-grading engine against the assessment you choose.

**Mode:**
- **Homework**:
  - Students work until the due date.
  - Give a later *close* time and a *Penalty per day late (%)*, with a cap, to accept late work.
- **Timed test**:
  - Each student starts when ready and gets the same number of minutes.
  - When time runs out, their latest code is submitted for them.
  - With a finish time, a student who starts late gets less time.

**Options:**

| Setting | What it does |
|---|---|
| Submissions per problem, Best or Last | How many submissions count, and which one is scored |
| After Submit, students see | *Sample tests only*; *How many hidden tests passed*; *Each hidden test's verdict*; or *First failing test in full*, which shows that test's input and answer, so students can collect your tests |
| Students see grades | *As soon as each is graded*, *When the assignment closes*, or *When I release them* |
| Block pasting from outside the editor | Pasting is allowed only for text copied within the same editor |
| Ask students to stay in full screen | Timed tests only. Leaving full screen is logged; the time keeps running |
| Keep an activity log | Records leaving the tab or window, pastes and large insertions. It is for you to read: Satyank never takes marks off for it, and students are told what is logged |

**Publish** makes it visible to the class. While it runs:

- **Live** (timed tests) shows who has started, how long each student has left, and their activity. **Give 10 more minutes** extends one student's time; **End** finishes their attempt.
- **Grades** is the gradebook: students by problems. **Adjust** changes a score, with a reason that is kept. Export it as CSV. With *When I release them*, use **Release grades**.
- **Similarity** compares submissions (see section 5).

**Archive** closes an assignment and keeps its grades.

### Students joining your laptop (Individual mode)

**Host a classroom → Start hosting** lets students on the same network join from their own
Satyank app. The page shows an **address** and a **classroom code**. Students choose
**Individual**, then **I'm a student**, and type both. Their app remembers them, and the code
stays the same even if your address changes. Only student pages are reachable that way.
Students can connect only while you are hosting, so plan labs and timed tests around it.

---

## 4. Grade code handed in elsewhere

**Grade code → New code assessment**: choose the problems and their points. Then on **Grade**:

- **Upload** single files or a ZIP. Satyank matches files to students and problems by name:
  - `<student>_<problem key>.<ext>`, for example `asha_A.cpp`;
  - `<student>/<problem key>.<ext>`;
  - or, for a one-problem assessment, any single file per student.

  Files it can't match wait for you to **assign** them by hand.
- **From Classroom or Teams**: import an assignment's turned-in code files.

**Results** shows each student's score and verdicts, and each submission test by test, with
its compile output. **Rejudge** runs submissions again, for example after you fix a test;
the earlier verdict is kept in the history. **Send grades** writes scores back to Classroom or Teams.

---

## 5. Similarity

**Similarity** (in an assignment or a code assessment) compares each student's latest
submission for a problem with everyone else's.

- **What it ignores:** renamed variables, changed numbers and strings, reformatting, your starter code, and boilerplate common to most of the class.
- **What it shows:** pairs ranked by how much they share, with the matching lines side by side, and whether a submission matches your reference solution.
- **Reviewing:** mark each pair *cleared* or a *concern*, with a note. The review stays with the pair while both submissions are unchanged.
- **Scores:** similarity never changes a score. It points you at what to look at; the decision is yours.

---

## 6. Verdicts

| Verdict | Meaning |
|---|---|
| Accepted | Every test in the group passed |
| Wrong answer | The output differs from the expected answer |
| Time limit exceeded | Too much CPU time, or waiting too long (often for input that isn't there) |
| Memory limit exceeded | More memory than the limit |
| Output limit exceeded | Printed far too much |
| Runtime error | Crashed or exited with an error; the message says why |
| Compilation error | Didn't compile; the compiler's message points at the line |
| Judge error | A problem on Satyank's side. It is retried and never counted against the student; **Rejudge** it |

Every verdict records how it was reached: the language and compiler versions, the limits, and
the sandbox. The same code and tests always give the same verdict.

---

## 7. Languages

`Code playground` lists every language. A language marked *not installed* needs its runtime:
an admin runs `python -m backend.manage runtimes install` (see the README). One marked *not
offered here* can't run on this operating system: Ruby, R and Bash need a Linux or macOS
judge. The playground uses the same sandbox and limits as students, so you can check
there how a program behaves before setting a problem.
