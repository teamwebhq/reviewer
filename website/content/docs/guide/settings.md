---
title: Settings
description: How picky the reviewer is, what it looks for, and what you want it to know.
weight: 6
---

**Defaults** apply to every repository. Open a repository to give it its own settings. What you don't change there follows the defaults.

{{< pic name="repo-settings" alt="A repository's settings: how picky to be on the left, what to look for on the right" >}}

Changes apply from the next review.

## How picky

| Choice | You see |
|---|---|
| Only serious problems | what you would stop a release for, and only when it is sure |
| Balanced (default) | what is worth fixing before merging. No nitpicks |
| Everything | also small things, and things that only might be wrong |

## What to look for

Bugs, security and performance are on by default. You can add tests, maintainability, style and docs.

## Your instructions

Say in your own words what matters, what to leave alone, and how to phrase comments. For example:

```text
Prices are in cents. Every view that changes stock must check that the user is signed in.
Don't comment on the code in legacy/: we are replacing it.
```

A repository's instructions are added to the default ones, unless you leave those out there. For longer instructions that only matter for some changes, write a [skill](../skills/).

## Fixes and conflicts

Whether it may [fix things and resolve conflicts](../fixes/) without being asked. Both are off by default.

## Report

Whether to explain each change and try out the app. Both are on by default. See [The report](../report/).

## Running the app, and variables

For one repository only. See [Running your app](../../your-app/).

## What it has learned

The reasons people gave when they [dismissed a finding](../replies/#dismiss) in this repository. Press **Forget** if one is wrong or no longer true.
