# Recruitment Suite for Odoo

The whole hiring process in **one module** — job descriptions that get signed off, a selection
process per position, online assessments, panel interviews, Google Meet, and optional AI resume
screening. Built to run on a **stock Odoo install**.

| | |
|---|---|
| **Module** | `etp_recruitment_suite` — one install, nothing else to find |
| **Odoo** | 19.0, 18.0, 17.0 — Community and Enterprise |
| **Licence** | LGPL-3 — free to install, use and modify |
| **Depends on** | `hr_recruitment`, `mail`, `calendar`, `base_setup`, `website_hr_recruitment` — all shipped by Odoo |
| **Third-party modules** | none |
| **External services** | none required; Google Meet and AI are optional and use credentials you supply |

> This repository contains **exactly one Odoo module**, so uploading it to the Odoo App Store
> produces a single listing rather than several.

## Pick your branch

| Branch | Odoo | State |
|---|---|---|
| [`19.0`](../../tree/19.0) | 19.0 | Installed and exercised on a clean database |
| [`18.0`](../../tree/18.0) | 18.0 | Ported from 19.0, statically verified; not yet booted on an 18.0 database |
| [`17.0`](../../tree/17.0) | 17.0 | Ported from 19.0, statically verified; not yet booted on a 17.0 database |

`main` tracks the newest supported series (19.0).

## Installation

```bash
git clone -b 19.0 https://github.com/Akky97/odoo-hiring-suite.git
```

Add the checkout to your addons path:

```
addons_path = /path/to/odoo/addons,/path/to/odoo-hiring-suite
```

Restart Odoo, update the apps list, then install **Recruitment Suite**. Or from the command line:

```bash
odoo-bin -d yourdb -i etp_recruitment_suite --stop-after-init
```

Nothing needs configuring before it works.

---

## Everything below works without AI

The suite is a complete recruitment system on its own. AI is a layer you can switch on later
with your own API key — and until you do, none of its buttons are even on the forms.

### 1. Job descriptions that get signed off

Responsibilities, benefits, salary range, recruitment budget and a named approver. The question
paper and the interview rounds stay locked until the approver has signed off, and approving the
description publishes the position to the website — so what candidates see and what HR agreed are
the same thing.

![Job description workflow](etp_recruitment_suite/static/description/screenshot-jd.png)

### 2. A selection process per position

Screening, telephonic, assessment, interview, HR discussion, final approval, offer. Every position
gets all seven and HR switches on the ones it needs — a step that is off produces no progress row
at all, so candidates never wait on it.

The steps are created when a candidate applies, and the walk runs itself: closing one step opens
the next and hands out whatever that step contains, so a passing telephonic call opens the
assessment and issues the attempt without anyone pressing a second button. Failing a mandatory
step refuses the application, reversibly, through an override that asks for a reason.

![Interview rounds and the selection steps on one position](etp_recruitment_suite/static/description/screenshot-rounds.png)
![Applications moving through the pipeline](etp_recruitment_suite/static/description/screenshot-pipeline.png)

### 3. Assessments that score themselves

A question bank written once and reused across papers. Objective questions score themselves on
submit, negative marking included; subjective ones go to the assigned evaluator, and each mark is
its own record carrying who gave it and when, so re-evaluation appends to the history rather than
overwriting it. A mixed paper stays *In Progress* until every written answer is marked, so a
partial score is never reported as final.

![A question paper built from the bank](etp_recruitment_suite/static/description/screenshot-paper.png)
![The question bank](etp_recruitment_suite/static/description/screenshot-bank.png)

Candidates sit the test through a tokenised link, with no Odoo login. The token carries the
database it was minted for, so a router in front of a multi-tenant install can tell which database
a candidate's link belongs to.

**On proctoring:** there is none, deliberately. Integrity is recorded by an invigilator against a
named incident list, and an attempt needs an explicit verdict before its result can be published.
Browser-level controls — fullscreen, tab switching, copy and paste — are deterministic, so those
are kept.

### 4. Interviews with real panels

Rounds configured per position, as many as it needs, each with its own type, mode, duration, panel
and passing rule. Scheduling goes through `calendar.event`, so interviews land in everyone's
calendar and invitations work without this suite reinventing any of it.

Each interviewer files their own evaluation, scored against criteria that are configuration rather
than columns. Submitted evaluations lock, so a panel member cannot revise their view after seeing
a colleague's, and record rules stop them reading each other's before the round closes.

### 5. Google Meet on any calendar event

Ticking *Google Meet* creates a Google Calendar event with a Meet conference attached and writes
the join link back. Untick it, or delete the event, and the Google side is cleaned up too.
Credentials are per company, and only the Calendar scope is requested — creating a meeting does
not need access to anyone's files.

![A Meet link on an Odoo calendar event](etp_recruitment_suite/static/description/screenshot-meet.png)

**Set-up (optional):** create an OAuth 2.0 client in the Google Cloud console, add this server's
redirect URI to it, then fill in the client ID, secret and redirect URI under **Settings →
Companies** and press *Authorise with Google*. Accept the consent screen — skipping it returns an
access token with nothing to renew it with. Interviews work without this; a video round simply
carries whatever meeting URL the calendar event has.

---

## Add AI, if you want it

Bring your own API key. With none saved, the AI buttons are not on the forms and no scoring hook
fires — the suite behaves exactly as it does without this layer.

![How resume screening works](etp_recruitment_suite/static/description/ai_resume_screening.svg)

| | Without an API key *(default)* | With an API key |
|---|---|---|
| **Resume screening** | A recruiter reads the CV | One button scores it 0–100 against the job and your prompts, with the strengths and gaps behind it |
| **Question papers** | Built by hand from the bank | A wizard writes the sections, questions, options and answer key from a job description |
| **Written answers** | Marked by the assigned evaluator | Marked by the model — still re-markable by a person, over the top, at any time |
| **Everything else** | identical | identical |

### How screening works

| | |
|---|---|
| **Reads** | PDF, DOCX, TXT, MD — the newest matching attachment, named on the form before you press the button |
| **PDF text** | via `pypdf`, falling back to `PyPDF2`; neither is pinned as a dependency |
| **DOCX text** | pulled straight out of `word/document.xml`, so no `python-docx` requirement |
| **Sent to the model** | the first 20,000 characters — a 40-page portfolio costs tokens without changing the verdict |
| **Written back** | score, verdict, summary, strengths, gaps, the file screened and when |

**No OCR.** A scanned CV is an image, and the module says so plainly rather than returning a
confident score from an empty page.

### Two prompts, in that order

A **global screening prompt** in Settings says *how* to score and what shape to answer in. Each
job position adds its own **Resume Screening Notes** for what to weigh in that role. The global
prompt goes first, so a single position cannot quietly redefine the scoring contract the rest of
the pipeline depends on.

### The score is the decision

The number is compared against the pass mark you set (default 60). If the model returns a verdict
that disagrees with its own score, the score wins — otherwise a model could silently override the
threshold the company configured.

**Advance on Pass** and **Refuse on Fail** are both off by default, because most companies want a
person to look first. With them off, the screening is simply recorded. When a selection process is
running the candidate, the screening *step* is settled rather than `stage_id` — closing the step
is what opens the next one, so nobody is advanced twice.

### Bring your own provider

| Provider | Wire format | Default endpoint |
|---|---|---|
| Anthropic — Claude | Messages API | `api.anthropic.com/v1` |
| OpenAI — GPT | Chat completions | `api.openai.com/v1` |
| Google — Gemini | `generateContent` | `generativelanguage.googleapis.com/v1beta` |
| xAI — Grok | Chat completions | `api.x.ai/v1` |
| Alibaba — Qwen | Chat completions | `dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| Other, OpenAI-compatible | Chat completions | your own base URL |

The model name and base URL are both editable — model names move faster than this module does.
The key is stored as a system parameter readable only by administrators, and a **Test Connection**
button proves it works before anyone relies on it.

---

## Inside the module

Each feature area keeps its own folder, so where a file lives tells you what it belongs to:

```
etp_recruitment_suite/
  gmeet/       Google Meet on calendar events
  assessment/  question bank, papers, attempts, scoring
  interview/   rounds, scheduling, panel evaluations
  process/     job descriptions and the selection steps
  ai/          resume screening, paper generation, answer marking
```

Import order is dependency order, which is what keeps the process module's bridges overriding the
engines rather than the other way round.

### Extending it

| Hook | Fires when |
|---|---|
| `etp.assessment._on_result_resolved()` | an attempt has a final verdict |
| `etp.interview.schedule.round_passed()` | asked whether a sitting cleared its round |
| `etp.interview.schedule._on_round_completed()` | a sitting has a verdict |

---

## Differences on the older branches

Odoo 19 restructured the job-position form and added features that do not exist earlier, so the
backported branches differ in a few places:

| Change | 18.0 | 17.0 |
|---|---|---|
| `res.groups.privilege` → `category_id` (privileges are 19-only) | yes | yes |
| Job form group `hiring_process` → `recruitment2` | yes | yes |
| Job-position layout polish dropped (reorders groups those versions lack, and places `current_job_skill_ids`, which `hr_skills` only adds to `hr.job` from 19.0) | yes | yes |
| Talent Pool hiding dropped (the feature is 19-only) | yes | yes |
| `<list>` → `<tree>`, `view_mode` `list` → `tree` | — | yes |
| `<chatter/>` → `<div class="oe_chatter">` | — | yes |
| Google Meet xpaths anchored on the `set_discuss_videocall_location` button (17.0 leaves that div unnamed) | — | yes |

Every xpath target and xmlid on those branches was checked against the real `odoo/odoo` sources
for that series, but that is static verification — install once before relying on it.

---

## Publishing to the Odoo App Store

This repository holds one module, so a submission produces one listing.

### What ends up in the download

The App Store distributes **the module directory only**. Everything beside it in this
repository stays here:

| Ships to the user | Stays in the repository |
|---|---|
| `etp_recruitment_suite/` — code, views, data, security, `static/description`, and its own `LICENSE` | `README.md`, the root `LICENSE`, `.gitignore` |

That is why the module carries its own copy of `LICENSE`: once the store has zipped it, the
root one is not travelling with it, and LGPL-3 wants its text to accompany the distribution.

### Building the upload zip

Build it from the committed tree rather than zipping the folder by hand — that way no
`.DS_Store`, `__pycache__` or other untracked local junk can sneak into it:

```bash
git archive --format=zip --prefix=etp_recruitment_suite/ \
    -o etp_recruitment_suite.zip HEAD:etp_recruitment_suite
```

Then upload at <https://apps.odoo.com/apps/upload>, choosing the series matching the branch.

### Pre-submission checklist

These are the things that get a submission bounced, or make the listing look broken:

- [ ] `__manifest__.py` has `name`, `version`, `license`, `author`, `summary`, `category` and `depends`
- [ ] `version` reads `<series>.<major>.<minor>.<patch>` — e.g. `19.0.1.0.0`; the store takes the series from the first two parts
- [ ] `license` is one the store accepts — `LGPL-3` here
- [ ] no `price` or `currency` key, or the app will not list as free
- [ ] `author` is a real name, not a placeholder
- [ ] `static/description/icon.png` exists, 280x280
- [ ] `static/description/index.html` exists, and every `src` in it points at a file inside the module
- [ ] every path in `images` exists inside the module
- [ ] every path in `data` exists, or the module will not install
- [ ] the module contains its own `LICENSE`
- [ ] no `.DS_Store`, `__pycache__` or `.pyc` anywhere inside the module

The `git archive` command above takes care of the last one on its own, since it only ever
includes committed files.

## Licence

LGPL-3. See [LICENSE](LICENSE).
