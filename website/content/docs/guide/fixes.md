---
title: Fixes and conflicts
description: What the reviewer pushes to a pull request, what it does by itself, and where it stops.
weight: 3
---

## Asking for a fix

You can ask in three places:

- reply to a finding: "yes, fix it";
- comment `/reviewer fix`, for all open findings or for some;
- tick them on the [report](../report/) and press **Have the reviewer fix this**.

Each fix is one commit, so you can read or revert it by itself. One request makes at most 10. They are pushed together, to the branch of the pull request.

If the repository says how to run its [tests](../../your-app/), the reviewer tests each fix before it pushes. It runs all of them if that is quick, and otherwise only those that matter for the fix. You can [say which](../../reference/reviewer-yml/#environment). Its answer says which command it ran. If they fail, or take longer than 30 minutes, it tries once more with their output. If that doesn't help, it doesn't push the fix, and shows you the output. If no test covers the fix, it says so.

It never force-pushes, and it can't push to a pull request from a fork.

## Fixes without being asked

You choose whether it may fix problems in people's changes by itself, under **Defaults** or for one repository. This is off until you switch it on. What it gets wrong in its [own commits](#it-reviews-its-own-commits) it always corrects, whatever you choose.

| Choice | It fixes by itself |
|---|---|
| Never (default) | nothing |
| Serious problems it is sure about | findings with at least 85% confidence and a severity of 60 or more |
| Everything it is sure about | findings with at least 85% confidence, whatever the severity |

If there is more than one sensible way to fix something, it asks you instead. It makes at most 10 of these fixes after one review, and 20 on one pull request.

### Where confidence and severity come from

The AI model that does the review gives each finding both scores, from 0 to 100. You see them under its comment.

- **Confidence** is how sure it is that the problem is real, after reading the code around it and running a command where that can settle a doubt. It is the model's own judgement, not a measured success rate: 85% doesn't mean that it is right 85 times out of 100. So before it fixes something that nobody asked for, it checks again that the problem is real.
- **Severity** is how much it matters. It is told to use 90 for data loss or a security hole, 60 for what users will notice, 30 for what is worth fixing before merging, and 10 for a nitpick.

## Who does what next

Each finding's comment ends with what happens now:

- **I'm fixing this now.** It replies there when it is done. If it can't fix it, it says why, and that it is waiting for you.
- **Waiting for you.** Reply "fix it", or say why it is fine.

The review's summary counts both.

## Merge conflicts

Comment `/reviewer resolve`, with a hint if you have one:

```text
/reviewer resolve keep our version of the prices table
```

It merges the base branch into the pull request's branch, resolves the conflicts and runs tests, as for a fix. If they fail, or take longer than 30 minutes, it tries once more with their output. If that doesn't help, it doesn't push the merge. If it isn't sure, it pushes nothing and says what you have to decide.

You can also have it do this by itself when a push makes a pull request conflict: switch on **Resolve merge conflicts**. If it can't, it doesn't try again until the branch changes.

## It reviews its own commits

Whatever it pushes gets the same review as anyone's commits. The check on the pull request waits for it, and you only hear about it if something is wrong.

{{< callout type="info" >}}
If it finds a problem in its **own** commits, it corrects that without asking, even where fixes without being asked are off. It first checks whether the problem is real. After three rounds in a row it stops and leaves the rest to you.
{{< /callout >}}
