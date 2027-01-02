# Satyank for students

Your teacher uses Satyank to give you coding problems, written assignments and timed tests.
You write and run your code in Satyank, submit it, and see how many tests it passes.

## Signing in

1. Open the Satyank app. The first time, it asks which Satyank you use:
   - **Individual → I'm a student** if your teacher hosts the class on their own computer.
     Type the **address** and **classroom code** from your teacher's screen. You need to be on
     the same network. The app remembers both.
   - **School** if your school has its own Satyank. Type the address your school gave you.
2. If your teacher hasn't given you a sign-in, choose **Ask to join a class**. Pick your class, type
   your name, and choose a username and password. At a school you also need the **join code**
   your teacher gives out. Your teacher approves the request; until then, signing in says that
   it is waiting.
3. Otherwise your teacher gives you a **username** and a **one-time code**, or a printed sign-in sheet.
   Choose **Use a code from your teacher**, enter your username and the code, then
   **Set your password**. The code works only once, and only for 14 days.
4. Next time, open the app and sign in with your username and password. If your college has set it up, you can
   use **Sign in with Google** or **Sign in with Microsoft** instead.

Forgot your password? Ask your teacher for a new code.

**"Can't reach your teacher's computer"** means your teacher isn't hosting yet or you are on
another network. If your teacher's address has changed, type the new one; the code is the same.

### Changing classroom

**Switch classroom** (at a school, **Use another Satyank**), on the sign-in page and under **Your
account**, lists the classrooms and
schools you used before. Open one, **Remove** one, or **Add another**. You sign in again each time
you switch.

## Your home page

- **Home** shows what to do next, what is due soon, your latest grades and your classes. To join
  another class, choose **Ask to join** beside it; your teacher approves the request.
- **Assignments** lists all your work: **Open**, **Coming up** and **Closed**, each with its due date.
- **Grades** shows your marks once your teacher lets you see them.
- **Playground** runs any code with your own input. Nothing there is graded, and your code is kept
  for next time. It is closed while you take a timed test.
- **Your account** is where you change your password.

## Solving a coding problem

Open an assignment, then a problem. On a small screen, switch between **Problem** and **Code** at the top.

1. **Read the problem.** It describes the input and output, and the limits on the values.
   The sample tests at the bottom show what your program will be given and what it should print.
2. **Choose your language** and write your code. Your code saves as you type.
3. **Run** (Ctrl+Enter) checks it on the sample tests only. It doesn't count as a submission.
   **Run with my own input** lets you try any input you like.
4. **Submit** checks it on the hidden tests too. That is what's graded. Your teacher may limit
   how many times you can submit.

For a **function problem** (LeetCode style), write only the method inside `class Solution`;
Satyank calls it for you. Don't read input or print the answer yourself. Anything you print
shows up separately, for debugging.

For a **web page problem**, you edit several files (HTML, CSS, JavaScript, or React) and see a
live preview. Each test opens your page in a browser and follows a list of steps, such as "Click
#add" and "Check that the text of #total is 3". The sample tests list those steps.

### What the results mean

| Result | What happened | What to try |
|---|---|---|
| Accepted | Your output was right | Done! |
| Wrong answer | Your output was different from the answer | Check edge cases: smallest and largest values, empty input, ties |
| Time limit exceeded | Your program took too long | A faster algorithm, or faster input reading. If it says it may be waiting for input, you may be reading more than the test gives |
| Memory limit exceeded | It used too much memory | Smaller arrays, or don't keep everything at once |
| Runtime error | It crashed | Read the message: dividing by zero, an index out of range, too-deep recursion |
| Compilation error | It didn't compile | The message points at the line |
| Output limit exceeded | It printed far too much | Look for a print inside a loop that never ends |

Unless your teacher has chosen otherwise, you only see how many hidden tests you passed, not
what they are.

## Timed tests

- Press **Start the test** when you're ready. The timer starts then, and you can't pause it.
- Your code saves as you type and is **submitted for you when the time is up**.
- To end early, press **Finish the test**, then **Finish**. You can't change your code after that.
- Your teacher may ask you to stay in full screen. If you leave it, press **Return to full screen**.
- Pasting from outside the editor may be blocked.

If your teacher keeps an activity log, the test says so. The log records when you leave the
tab or the window, when you paste, and when you leave full screen. Nothing is recorded from your
camera or screen. Your teacher reads it; it never takes marks off on its own.

## Written assignments

Choose **Type it** or **Upload a file** (PDF, Word or text), then **Hand in**. Once it's graded,
your marks and feedback appear when your teacher releases them.

## Late work

After the due date an assignment may still accept work until it closes, with a penalty per day
late. The assignment shows both dates and the penalty.
