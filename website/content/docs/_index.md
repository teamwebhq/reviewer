---
title: Documentation
linkTitle: Introduction
description: What Review By Robot does, how its parts fit together, and where to start.
weight: 1
---

Review By Robot is a GitHub App that you host yourself. When someone opens or updates a pull request, it checks the code out in a throwaway sandbox and has Claude review it there.

## What it does

- **Reviews** each push, and comments on the lines it is about. A check on the pull request turns green once nothing is open. [Reviews](guide/reviews/)
- **Answers.** Reply to a comment to ask, to disagree or to have it fixed. [Replies and commands](guide/replies/)
- **Fixes** with one commit per problem on the same pull request, and resolves merge conflicts. [Fixes and conflicts](guide/fixes/)
- **Runs your app** with the change, tests its own fixes with your tests, and uses the app in a browser. [Running your app](your-app/)
- **Explains** the change in a report that takes you through it step by step. [The report](guide/report/)

## How it fits together

{{< architecture >}}

The **reviewer** is one small service. It receives webhooks, keeps the queue and the settings, and is the only part that can write to GitHub.

A **sandbox** is a fresh machine. The agent and your code run there and nowhere else. It gets a token that can only read that one repository, and it is deleted afterwards.

## What happens to a pull request

{{% steps %}}

### It is reviewed

The agent reads the change in the context of the whole repository, and looks up to three times until it finds nothing new. This takes one to three minutes on a small pull request.

### The findings are posted

Each is a comment on its line. The pull request also gets one comment that links to the report.

### The app is tried out

If the repository says how its app runs, the reviewer compares its pages with and without the change, and the agent uses it like a user would.

### You reply

Answer on GitHub, or tick what you want on the report. Whatever the reviewer pushes is reviewed like anyone's commits.

{{% /steps %}}

{{< callout type="warning" >}}
Only use it on repositories where you trust everyone who can open a pull request. [Security](operate/security/) explains why.
{{< /callout >}}

## Where to go next

{{< cards >}}
  {{< card link="getting-started/" title="Install it" subtitle="On your own Railway account, step by step" icon="cloud-upload" >}}
  {{< card link="your-app/" title="Have it run your app" subtitle="Tested fixes, before and after pictures, and a browser session" icon="play" >}}
  {{< card link="reference/commands/" title="Commands" subtitle="Everything you can ask for on a pull request" icon="terminal" >}}
{{< /cards >}}
