---
title: Get a first review
description: Switch a repository on, open a pull request, and see what the reviewer does with it.
weight: 4
---

{{% steps %}}

### Switch a repository on

Open **Repositories** and switch one on. If one is missing, the GitHub App isn't installed on it yet. Follow **Install it on GitHub** at the bottom of the page, choose it there, then press **Refresh list**.

{{< pic name="repositories" alt="The Repositories page: three repositories are reviewed, the others are switched off" >}}

### Open a pull request

Open one that isn't a draft, or push to one that is already open. A check called **Review By Robot** appears on it, and says that the review is running.

For a pull request that is already open, you can also comment:

```text
/reviewer review
```

The reviewer reacts to a command with 👀 within seconds.

### Read what it found

After a few minutes you have:

- a comment on each line where it found something;
- one comment that links to the **report**;
- a check that turns green once no finding is open.

If it finds nothing, it posts a short summary and the check is green.

### Answer

Reply to one of its comments. Try "why is that a problem?", or "yes, fix it".

{{< thread where="`stockroom/orders.py`, line 16" >}}
{{< say >}}**With `ORDER_EXTRA=0`, items at their reorder level can't be ordered.** The quantity comes out as 0, so `place()` treats the item as recovered, although it is still on the low stock list.{{< /say >}}
{{< say who="alice" >}}Yes, fix it. Always order at least one.{{< /say >}}
{{< /thread >}}

{{% /steps %}}

## What next

{{< cards >}}
  {{< card link="../../your-app/" title="Have it run your app" subtitle="The step that makes the biggest difference. Comment /reviewer init to begin." icon="play" >}}
  {{< card link="../../guide/settings/" title="Tell it what matters" subtitle="How picky to be, what to look for, and your own instructions" icon="adjustments" >}}
  {{< card link="../../guide/replies/" title="Learn what you can ask" subtitle="Replies and commands" icon="chat-alt-2" >}}
{{< /cards >}}
