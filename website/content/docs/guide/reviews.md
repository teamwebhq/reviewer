---
title: Reviews
description: When a pull request is reviewed, how thorough a review is, and how findings are closed.
weight: 1
---

## When it reviews

In every repository you switched on, it reviews:

- a new pull request;
- each push to it;
- a pull request that someone with push access asks for with `/reviewer review`.

It skips drafts, unless you ask. After a push it reviews the whole change again, and knows what it found before. Only for [its own commits](../fixes/#it-reviews-its-own-commits) it looks at just those.

If someone pushes while it is reviewing, it stops and starts again on the new commit.

## What it does

The agent has the whole repository in its sandbox, not only the diff. It can follow a function to where it is used, run your tests, and use the running app if there is a [`.reviewer.yml`](../../your-app/). It also reads the instructions that the repository has for Claude, such as `CLAUDE.md`.

One look never finds everything. So it looks again, up to three times, until a look finds nothing new that is worth showing.

## Findings

Each finding is a comment on its line, with what goes wrong, when, and often how to fix it. Behind it are two numbers from 0 to 100, which the [report](../report/) shows:

- **severity**, how bad it would be;
- **confidence**, how sure the reviewer is.

[How picky](../settings/) you want it to be decides which findings you see.

## The check

Every review sets a check on the pull request:

| Check | Meaning |
|---|---|
| green | no finding is open |
| grey, with a number | that many findings are open |
| grey, "The review failed" | something went wrong on the reviewer's side. See [Troubleshooting](../../operate/troubleshooting/) |

It is never red, and it doesn't stop anyone from merging. GitHub counts a grey check as passed, also where you require it for merging. The reviewer advises, and people decide.

## How a finding is closed

| What happens | The finding is |
|---|---|
| Someone pushes a commit that solves it | fixed, after the next review |
| You ask the reviewer to fix it | fixed, with the commit |
| You reply why it doesn't apply | dismissed, and the reason is remembered |

In all three cases the reviewer resolves the thread on GitHub.
