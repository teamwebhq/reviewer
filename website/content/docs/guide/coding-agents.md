---
title: Coding agents
description: Hand the reviewer's findings to Claude Code, Codex or another coding agent on your computer.
weight: 5
---

Would you rather fix things yourself, with your own agent and your own checkout? Let it read the report.

{{% steps %}}

### Choose what to hand over

On the [report](../report/), tick findings, problems and ideas. If you tick nothing, the agent gets everything that is open.

### Copy the prompt

Press **Copy for your coding agent**.

### Paste it

Paste it into Claude Code, Codex, Cursor or another agent, in your checkout of the branch. The prompt has an address where the agent reads the details as Markdown.

{{% /steps %}}

After you push, the reviewer looks at the new commits and closes what they solve.

{{< callout type="warning" >}}
Whoever has that address can read those parts of the report, for 7 days and for as long as you can read the repository. It can't change anything. Don't post it in public.
{{< /callout >}}
