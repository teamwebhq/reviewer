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

If the repository says how to run its [tests](../../your-app/), they run before each push. If a fix breaks them, the reviewer tries once more with their output. If they still fail, it doesn't push, and shows you the output.

It never force-pushes, and it can't push to a pull request from a fork.

## Fixes without being asked

This is off until you switch it on, under **Defaults** or for one repository.

| Choice | It fixes by itself |
|---|---|
| Never (default) | nothing |
| Serious problems it is sure about | findings with a severity of 60 or more |
| Everything it is sure about | findings of any severity |

"Sure" means a confidence of 85 or more. If there is more than one sensible way to fix something, it asks you instead. It stops after 20 automatic fixes on a pull request.

## Merge conflicts

Comment `/reviewer resolve`, with a hint if you have one:

```text
/reviewer resolve keep our version of the prices table
```

It merges the base branch into the pull request's branch, resolves the conflicts and runs the tests. If it isn't sure, it pushes nothing and says what you have to decide.

You can also have it do this by itself when a push makes a pull request conflict: switch on **Resolve merge conflicts**. If it can't, it doesn't try again until the branch changes.

## It reviews its own commits

Whatever it pushes gets the same review as anyone's commits. The check on the pull request waits for it, and you only hear about it if something is wrong.

{{< callout type="info" >}}
If it finds a problem in its **own** commits, it corrects that without asking, even where fixes without being asked are off. It first checks whether the problem is real. After three rounds in a row it stops and leaves the rest to you.
{{< /callout >}}
