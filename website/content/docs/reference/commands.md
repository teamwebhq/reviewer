---
title: Commands
description: Everything you can ask for in a comment on a pull request.
weight: 1
---

Write a command in a comment on the pull request itself, on one line. You need push access to the repository. The reviewer reacts with 👀 when it sees it.

| Command | What it does |
|---|---|
| `/reviewer review` | review the current commit again, even if the pull request is a draft |
| `/reviewer fix` | fix the open findings, at most 10 at a time |
| `/reviewer fix T1 I2 [note]` | fix what has these names on the report, with a note if you like |
| `/reviewer fix problems` | fix what went wrong when it tried out the app |
| `/reviewer fix ideas` | build the interface ideas |
| `/reviewer fix <what to do>` | do something else, in your own words |
| `/reviewer try [what to look at]` | try out the app again, and update the report |
| `/reviewer resolve [how]` | resolve merge conflicts, with a hint if you like |
| `/reviewer init` | write a `.reviewer.yml`, try it out, and propose it in a pull request |
| `/reviewer help` | list the commands |

## Names

The [report](../../guide/report/) gives everything a name:

| Name | What |
|---|---|
| `F1` | a finding of a review |
| `T1` | a problem from trying out the app |
| `I1` | an interface idea |

## On the command line

You can have a pull request reviewed from a checkout of the reviewer, also in a repository that is switched off. See [Development](../../contributing/#review-a-pull-request-by-hand).
