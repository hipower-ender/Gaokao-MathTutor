# Gaokao math guided tutor (prototype)

A web app where a student submits a Gaokao math problem and chooses: see the answer
straight away, be led to it one step at a time, or hand in their own written solution to
be marked. Every problem feeds a 错题本 that tracks weak points and writes practice for
them. It runs on DeepSeek and needs nothing but Python 3.9 or newer: no `pip install`,
no build step.

## Run it

1. In a terminal, in this folder, make your settings file:

       cp .env.example .env

2. Open `.env` and paste your DeepSeek API key after `DEEPSEEK_API_KEY=`.
   Keys are created at https://platform.deepseek.com/api_keys. `.env` is listed in
   `.gitignore`, so the key stays out of git.
3. Start it:

       python3 server.py --open

   (Or double-click `start.command` in Finder.) The app opens at http://127.0.0.1:8000.

With no key in `.env` the app starts in **demo mode**: the replies are a fixed script for
the first example problem, so you can click through the whole flow before spending anything.

To try it from a phone on the same Wi-Fi: `python3 server.py --host 0.0.0.0`, then open
`http://<your Mac's IP address>:8000` on the phone.

## The free version: every student uses their own key

    python3 server.py --free

(or `KEY_MODE=user` in `.env`). In this mode the app costs students nothing and costs you no
token fees: each student pastes their own DeepSeek key on the 我的 Key screen, and that key
pays for their problems.

- **Your key is never used.** The server drops the key from `.env` at start-up. A request
  with no student key is refused before anything is sent to DeepSeek.
- **Where a student's key lives.** In that student's browser (local storage). It travels in
  an `X-Api-Key` header with the requests that can reach the model (starting a problem, a
  turn, a photo, a figure, a practice or variant problem), is used for that request and the
  background work it starts, and is never written to disk or to the log.
- **The key screen** checks a key with DeepSeek's free balance call and shows the balance.
  A wrong key (401) or an empty account (402) is reported in plain words, with a way back
  to the key screen; a problem whose hidden solver failed over the key runs again once a
  working key arrives.
- **Before putting it on the internet:** serve it over HTTPS, so keys are not sent in the
  clear, and make sure nothing in front of it (a proxy, a log) records request headers.
- **What it asks of students:** a DeepSeek account with a balance. That is a real hurdle
  for a school student, and it is the price of you paying nothing.

`python3 server.py --free --demo` shows the whole flow with scripted replies: any made-up
string of 8 or more letters and digits is accepted as a key (one starting `bad-` is refused,
`empty-balance` behaves like an account with no money).

## How it works

Each problem passes through these roles. Each is one model call with its own prompt file.

| Role | Model | Prompt | What it does |
|---|---|---|---|
| Reader (optional) | `deepseek-flash` | `prompts/reader_problem.md`, `prompts/reader_work.md` | Turns a photo of a problem, or of handwritten work, into text. The student checks the text before it is used. |
| Solver (hidden) | `deepseek-v4-pro`, thinking on | `prompts/solver.md` | Works the whole problem once and writes a reference solution: topic, key idea, steps, answer, common mistakes, a self-check, and its confidence. The student never sees it and it is never sent to the browser. |
| Draft (hidden) | `deepseek-flash`, light thinking | `prompts/draft.md` | A short solution (key steps and answers) written at the same moment as the solver's. It is ready within seconds, so the tutor has something to check against while the solver is still working. |
| Tutor (visible) | `deepseek-flash`, light thinking | `prompts/tutor.md` | Every turn. Reads the conversation and the best reference available and makes one small move: a question, a check of the student's step, or a hint. |

Smaller calls, each with its own prompt file: `figure.md` (what to draw), `judge.md` (does an
instant answer agree with the solver's), `diagnose.md` (the 错题本 note), `practice.md` (a
problem for a weak point), `variant.md` (a follow-up problem).

The solver is the reason the tutor can say "your second line is wrong" with some authority:
it is comparing against a worked solution, not improvising the mathematics mid-conversation.
The solver and the draft both start the moment the problem is submitted, while the student
is still typing a first reply.

How long a reply waits:

- An ordinary turn (a step or a hint) uses the solver's full solution if it is ready, otherwise
  the draft. It waits at most `REFERENCE_WAIT_SECONDS` (6) for one of them, then goes on with
  neither, with the tutor thinking harder.
- The answer never waits. It is written from the solver's solution if that is ready, and
  otherwise by the fast model at `ANSWER_EFFORT`, followed by the check described above
  (which waits up to `VERIFY_WAIT_SECONDS` for the solver).
- Each saved reply records which reference it used (`"ref": "full"`, `"draft"` or `"none"`) in
  `data/sessions/`, so you can see how often the draft was the one doing the work.

What the student can do:

- **直接看答案 (answer now).** The answer line and a full worked solution start streaming at
  once. If the solver has not finished yet, the fast model writes the answer itself; when the
  solver's solution arrives a judge compares the two. Agreement shows as a line under the
  answer; disagreement adds a corrected solution written from the solver's.
- **带我一步步做 (guide me).** The tutor checks each step the student writes and moves one
  step forward.
- **给点提示 (hint).** Three levels at the current sticking point: direction, then method, then a
  worked start. Writing a step resets the ladder.
- **看答案** is also available at any point in a guided session (set `REVEAL_LOCK=on` to make
  the student write one step or take two hints first).
- **方法总结 (summary)** and **来一道变式题 (variant)** once the problem is finished.
- **批改我的解答 (mark my solution).** The student types or photographs a full worked solution.
  It is marked the way a Gaokao marker would: each scoring point with ✓ / ✗ / 半对, the first
  real error, lost marks for presentation, and an estimated score. Marking waits for the
  solver's solution so the standard is the careful one. Also available as a button inside
  any session.
- **看图像 (the figure), when the student wants it.** A link under the problem turns the graph
  on; the choice is remembered in that browser for later problems, and nothing is prepared for
  a student who has not asked. It covers functions, conics and lines. The
  models only write plotting instructions (`函数 x^3-3x^2-9x+2`, `曲线 x^2/4+y^2/3=1`,
  `点 1 0 F`); `public/plot.js` computes every curve from its formula. What the problem gives
  is drawn in the text colour; what solving found (extrema, intersections, chords) is in blue. While a problem
  is unfinished the figure comes only from a quick description of what the problem gives; the
  solver's fuller one is sent once the problem is finished, so the figure never gives the
  answer away.
- **错题本 (notebook).** Each finished problem is filed under its 考点 with how it ended and a
  short teacher's note (卡点, 错因, 建议). The page ranks weak points, offers 练一道 (a new
  problem written for that point and the student's sticking point), and brings back problems
  that needed help for a re-do after 1 day and again after 4; two unaided solves retire one.

## Change how it teaches

Edit the files in `prompts/`. They are plain Chinese text and are re-read on every call, so
a change takes effect on the next message with no restart. `prompts/tutor.md` is the one
that decides how the product feels.

## Settings (`.env`)

| Name | Default | Meaning |
|---|---|---|
| `DEEPSEEK_API_KEY` | empty | Your key. Empty means demo mode. Ignored in the free version. |
| `KEY_MODE` | `server` | `user` is the free version: each student uses their own key and yours is never used. Same as `--free`. |
| `SOLVER_MODEL` | `deepseek-v4-pro` | Model for the hidden solution and variant problems. |
| `SOLVER_EFFORT` | `high` | `low`, `high` or `max`. |
| `TUTOR_MODEL` | `deepseek-flash` | Model for every tutor reply. |
| `TUTOR_THINKING` | `on` | `off` is faster but checks steps less carefully. |
| `TUTOR_EFFORT` | `low` | `low`, `high` or `max`. |
| `VISION_MODEL` | `deepseek-flash` | Reads photos. The only DeepSeek model that accepts images. |
| `DRAFT` | `on` | `off` removes the draft; replies then wait for the solver or go on without a reference. |
| `DRAFT_MODEL` | same as `TUTOR_MODEL` | Model for the draft. |
| `DRAFT_EFFORT` | `low` | `low`, `high` or `max`. |
| `REFERENCE_WAIT_SECONDS` | `6` | Longest an ordinary reply waits for a reference. |
| `ANSWER_EFFORT` | `low` | Thinking effort when the fast model has to write the answer itself. `high` is slower to start and should be right more often. |
| `VERIFY_WAIT_SECONDS` | `300` | Longest the follow-up check waits for the solver. A check that gives up is retried when the problem is reopened. |
| `REVEAL_LOCK` | `off` | `on` locks the answer in guided sessions until one written step or two hints. |
| `GRADE_EFFORT` | `high` | Thinking effort for marking a written solution. |
| `GRADE_WAIT_SECONDS` | `45` | Longest marking waits for the solver's solution before using the draft. |
| `FIGURE` | `on` | `off` removes the 看图像 link altogether. |
| `REVIEW_INTERVAL_DAYS` | `1,4` | Days before a problem that needed help comes back for a re-do, by unaided solves in a row. |
| `APP_NAME` | `高考数学引导老师` | Name shown in the header. |
| `PORT` | `8000` | |

## Check it

    python3 tests/test_offline.py     # 134 checks, no key, no network, about 40 seconds
    node tests/test_plot.js           # 23 checks of the figure plotter (needs node)
    python3 tests/eval_solver.py      # needs a key: how many of the 10 test problems the solver gets right
    python3 tests/eval_solver.py --model deepseek-flash --effort low    # the same, for the fast model that writes instant answers
    python3 server.py --debug         # then open /api/debug?id=<session id> (the part of the page address after #)

`--debug` shows what the student cannot: the hidden solution, the exact conversation sent
to the model, tokens used per model, and the estimated cost of that problem. Every session
is also saved as JSON in `data/sessions/`, which is the raw material for improving the prompts.

## Files

| Path | What is in it |
|---|---|
| `server.py` | Web server and routes. |
| `tutor/agent.py` | The roles, the wait rules, the hint ladder, the solved marker. Start reading here. |
| `tutor/llm.py` | DeepSeek client (streaming, thinking mode, error messages). |
| `tutor/store.py` | Sessions and saving to disk. |
| `tutor/notebook.py` | 错题本 arithmetic: outcomes, weak points, re-do dates. No model calls. |
| `tutor/config.py` | Settings and the price table used for cost estimates. |
| `tutor/mock_upstream.py` | Stand-in DeepSeek API for demo mode and tests. |
| `prompts/` | The prompt for each role. |
| `public/plot.js` | The figure plotter: formula parser, function and implicit-curve drawing. |
| `public/` | The page: `index.html`, `style.css`, `app.js`, plus KaTeX and marked (both MIT licensed) in `vendor/` so nothing loads from a foreign CDN. |
| `tests/` | Offline test, solver evaluation, test problems with verified answers. |

## What this prototype does not do yet

- **Live testing so far is one problem.** The automated test runs against a stand-in for the
  DeepSeek API. One example problem has been run end to end against the real API (2026-12-05);
  photos, variant problems, the draft, the answer-now path, marking, the figure
  descriptions and the 错题本 notes have not been.
- **No accounts.** A random id in the browser stands in for the student. With your own key in
  `.env`, anyone who can reach the server can use that key's balance, so keep it on `127.0.0.1`
  or your own Wi-Fi. The free version (`--free`) has no such exposure, because it uses no key of yours.
- **The free version has not met the real API.** It is tested against the stand-in only, with
  made-up keys. The balance call follows DeepSeek's documentation and has not been run live.
- **Figures stop at formulas.** Function graphs, conics, lines, points and segments are drawn.
  Solid geometry is not, and a figure in a photo is only described in words by the reader.
- **The 错题本 belongs to a browser.** With no accounts, a student's record lives under a random
  id in that browser and does not follow them to another device.
- **One process, files on disk.** Fine for testing with a handful of students; a real launch needs
  a database, logins, rate limits, and hosting inside mainland China.
