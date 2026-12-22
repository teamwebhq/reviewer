---
title: Costs
description: What uses Claude tokens and Railway time, and how to use less of both.
weight: 2
---

## Claude

A review of a small pull request uses about **$0.40 to $1.00** worth of tokens at API prices with Claude Opus 5.6. Bigger changes use more. With a subscription you don't pay for tokens, but the work counts towards its limits.

Each of these is a run of its own:

| Run | When | Switch it off |
|---|---|---|
| Review | each push | per repository |
| Explaining the change | after a review | **Report** → Explain the change |
| Trying out the app | after a review, if there is a `preview` | **Report** → Try out the app |
| Fix | when asked, or by itself | **Fixes and conflicts** |
| Review of its own fix | after it pushes | |
| Answer to a reply | when someone replies | |

To use fewer tokens:

- choose a smaller model under **Connections**. `sonnet` costs about half, and misses a little more;
- open pull requests as drafts until they are ready. Drafts aren't reviewed;
- switch off the explanation or the browser session where you don't read them.

## Railway

The reviewer itself is one small service with a volume. Sandboxes cost what they use while they run. The size of a sandbox is in [`resources`](../../reference/reviewer-yml/#environment), and most of the time goes into starting the app. So a good [`setup`](../../your-app/#slow-setup-once) saves money too.

{{< callout type="info" >}}
Set a usage limit in Railway and a spending limit in the Claude Console. Then nothing can surprise you.
{{< /callout >}}
