---
title: Troubleshooting
description: What to check when there is no review, when a review fails, or when your app doesn't start.
weight: 4
---

The reviewer's log is the first place to look. In the Railway dashboard, open your project and then the `reviewer` service. Leave out the line with the sign-in link before you share it.

The report of a pull request has a list of **What I did**, with times.

## The installation

**It stops halfway.** Run it again. It goes on from where it was. The end of its message names a file with the details.

**"GitHub didn't answer".** GitHub limits how often an address may ask it things. Try again in an hour, or [start from a checkout](../../getting-started/install/#read-it-before-you-run-it).

## The sign-in link

**"That token isn't right."** Without `SETUP_TOKEN`, each start makes a new link. Take the last one from the log.

**"Too many wrong tokens."** After 30 wrong tokens in a minute, nobody can sign in for the rest of that minute. People who are signed in already stay so. If you didn't do this yourself, someone is guessing: look at the log.

**The link starts with `http://localhost`, or the address is wrong.** The service started before it had an address. Give it one in Railway, under **Settings** → **Networking**, with port 8000. Then redeploy it.

## Nothing happens on a pull request

Check these in order:

1. **Is the repository switched on** under **Repositories**? If it isn't in the list, install the GitHub App on it.
2. **Is it a draft?** Comment `/reviewer review`.
3. **Do you have push access?** Commands from others are ignored.
4. **Do webhooks arrive?** On GitHub, open the App's settings → **Advanced** → **Recent Deliveries**. If they fail, compare the webhook URL with your reviewer's address. See [If you change the address](../../reference/github-app/#if-you-change-the-address). You can send a delivery again from there.
5. **Was the App created from a local address?** Then it has no webhook. Create it again from a public address, or through [a tunnel](../../contributing/#get-webhooks-on-your-computer).

## The check says "The review failed"

It tries up to three times. If it still fails, the log says why. The usual reasons are:

| In the log | What to do |
|---|---|
| Claude has no credential yet | save one under **Connections** |
| an authentication error or a usage limit of Claude | save a new token or key, or wait until the limit resets |
| an error from Railway about the token | make a new token for the `sandboxes` environment |
| an error about the size of a sandbox | lower `resources` in `.reviewer.yml`, or use a higher Railway plan |

Then comment `/reviewer review`.

## The app doesn't start

The comment on the pull request shows the end of the output, and says whether the app starts without the change.

- **It never starts:** look at **Running the app** on the repository's page. If setup failed, the output is there. Fix the cause, and press **Set it up again with the next pull request**.
- **It misses a value:** add it under [Variables](../../your-app/variables/).
- **"didn't answer within 120 seconds":** raise `ready.timeout`, and check that the app listens on the port in `ready.url`.
- **It runs out of memory:** raise `resources.memory_gb`.

## A fix isn't pushed

The reviewer always answers with the reason. The most common ones:

- the tests for the fix fail, or take longer than 30 minutes. The output is in the answer;
- the pull request comes from a fork. The App can't push there;
- a rule on GitHub doesn't let the App push to the branch.

## There are no pictures

- `preview.screenshots.routes` lists no pages, or no page looks different.
- Pictures need `PUBLIC_URL`, because GitHub fetches them from the reviewer.
- The pull request has been closed for more than 30 days.

## Something else

[Open an issue](https://github.com/teamwebhq/reviewer/issues). Leave out tokens, links from the log and anything private in the output.
