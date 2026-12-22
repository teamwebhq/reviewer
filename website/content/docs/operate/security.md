---
title: Security
description: What the reviewer protects, what it trusts, and what that means for where you use it.
weight: 3
---

{{< callout type="error" >}}
**The reviewer trusts everyone who can open a pull request.** Use it on your own or your team's repositories, not on public ones that take pull requests from strangers.
{{< /callout >}}

## Why

In the sandbox, the agent follows the repository's own instructions, hooks and MCP servers, and can run any command. It needs your Claude credential to work, so that is in its environment. The code of a malicious pull request could steal the credential or use it up, and could read the [variables](../../your-app/variables/) that you gave the app.

A good setup limits the damage: a Claude key with a spending limit, and test credentials only.

## What is kept apart

| | Reviewer | Sandbox |
|---|---|---|
| Runs code from pull requests | never | yes |
| GitHub App's private key | yes, encrypted | never |
| GitHub access | writes to the installed repositories | reads the one repository |
| Claude credential | yes, encrypted | yes |
| Your app's variables | yes, encrypted | those of the one repository |
| Railway token | yes, encrypted, for `sandboxes` only | never |

The sandboxes run in an environment of their own. Keep it empty: a sandbox can reach what else runs there.

## Who can do what

| Who | Can |
|---|---|
| Whoever has the sign-in link | change every setting, and read every report |
| People who can push to a repository | give commands, dismiss findings, and have things fixed there |
| People who can read a repository | read its reports, and reply to findings |
| Whoever has the address of a picture | see that picture |
| Whoever has the address from **Copy for your coding agent** | read those parts of the report, for 7 days |

To sign everyone out of the web UI, change `SETUP_TOKEN`.

The sign-in link is the only key to the settings, so make `SETUP_TOKEN` long and random. The reviewer takes 30 wrong tokens a minute, and then none for the rest of that minute. Its log leaves out the tokens and codes in the addresses that people open, but not the sign-in link that it prints when it starts without a `SETUP_TOKEN`.

## If something leaked

- **Claude:** revoke the token or key, and save a new one under **Connections**.
- **Railway:** delete the token in the project's settings, and save a new one.
- **GitHub:** create a new App under **Connections** and delete the old one on GitHub.

## Report a problem

Found a security problem in the reviewer itself? Don't describe it in public. [Open an issue](https://github.com/teamwebhq/reviewer/issues) that only asks for a private way to send the details.
