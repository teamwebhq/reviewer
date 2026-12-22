---
title: Replies and commands
description: Talk to the reviewer in a comment's thread, or give it a command on the pull request.
weight: 2
---

## Reply to a finding

Reply in the comment's thread, in your own words. You don't need to mention the reviewer or use a command.

### Ask or argue

It looks at the code again and answers. The finding stays open until you dismiss it or it is fixed.

{{< thread where="`stockroom/orders.py`, line 40" >}}
{{< say >}}**The orders page loads every order ever placed.** It has no limit, so it gets slower with each order.{{< /say >}}
{{< say who="alice" >}}How many would it take before anyone notices?{{< /say >}}
{{< say >}}I tried it with 20,000 orders on the test database: the page took 1.9 seconds, and most of that was the template. Below 2,000 you won't notice.{{< /say >}}
{{< /thread >}}

### Dismiss

Say why it doesn't apply. It resolves the thread and takes your reason into account in later reviews of this repository.

{{< thread >}}
{{< say who="alice" >}}Orders are archived every month, so this page never lists more than a few hundred.{{< /say >}}
{{< say >}}Dismissed. Noted for later reviews of this repository: Orders are archived every month, so the page never lists more than a few hundred.{{< /say >}}
{{< /thread >}}

The repository's page lists these reasons under **What it has learned**. It uses the latest 30, and you can make it forget each.

### Fix

Say "yes, fix it", or say how. It pushes one commit to the pull request's branch, answers with what it did, and resolves the thread. See [Fixes and conflicts](../fixes/).

Everyone can ask. Only people who can push to the repository can dismiss a finding or have it fixed.

## Give it a command

Write a comment on the pull request itself, on one line:

```text
/reviewer fix T1 I2 keep the button where it is
```

The names are those on the [report](../report/): `F` for findings, `T` for problems from trying out the app, `I` for interface ideas. You can also say what you want in your own words:

```text
/reviewer fix show the date in the reader's time zone
```

It reacts with 👀 as soon as it sees the command, and answers when it is done, with the commit of each fix.

{{< thread where="The conversation on the pull request" >}}
{{< say who="alice" >}}`/reviewer fix T4 I3`{{< /say >}}
{{< say >}}Both are done, in one push:

- **T4** Press Received after signing out in another tab: you now get the sign-in page, and come back afterwards. `480c755`
- **I3** Offer a way to undo: an order can be cancelled until it is received. `996a192`{{< /say >}}
{{< /thread >}}

[Commands](../../reference/commands/) lists all of them. They need push access to the repository.
