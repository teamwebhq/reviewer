---
title: GitHub App
description: What the GitHub App may do, which events it gets, and how to set one up by hand.
weight: 4
---

The reviewer creates the App for you, with exactly these settings. The App is private, and only yours.

## Permissions

| Permission | Access | For |
|---|---|---|
| Contents | read and write | reading the code, and pushing fixes and merges |
| Pull requests | read and write | reviews and comments, and the pull request that adds `.reviewer.yml` |
| Issues | read and write | comments on the pull request itself, and 👀 |
| Checks | read and write | the check on each pull request |
| Metadata | read | required by GitHub |

The reviewer keeps the App's private key, encrypted. A sandbox only gets a token that can read the one repository, and that expires after an hour.

## Events

Pull request, Pull request review, Pull request review comment, Issue comment, and Push.

## People who sign in

The App also signs people in who want to read a [report](../../guide/report/#who-can-read-it). The reviewer checks on GitHub whether they can read the repository, and keeps only their account name, for a week.

{{< callout type="warning" >}}
If the App has no client ID and secret, there is no sign-in, and **anyone with a report's address can read it**. An App that the reviewer created always has them.
{{< /callout >}}

## If you change the address

After you move the reviewer to another domain, set `PUBLIC_URL` and update two settings of the App on GitHub:

- the webhook URL: `<address>/webhooks/github`
- the callback URL: `<address>/auth/callback`
