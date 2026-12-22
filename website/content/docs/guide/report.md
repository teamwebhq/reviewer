---
title: The report
description: Every reviewed pull request has a page that explains the change, shows how it looks and lets you act on it.
weight: 4
---

The reviewer adds one comment to each pull request, with a link to its report. The page keeps itself up to date while you read.

{{< pic name="report-top" alt="The top of a report: what is open, the change in a few sentences, before and after, and what to check yourself" >}}

## The change explained

A guided tour for the person who has to approve the change: what it was like before, what is different, and what is worth checking yourself. Then it goes through the change step by step, in an order that makes sense, next to the code.

{{< pic name="report-step" alt="One step of the tour, with its explanation on the left and the code on the right" >}}

## Findings

All findings with their status, and the commit or the reason that closed them.

{{< pic name="report-findings" alt="The list of findings. One is open and unfolded, the others are fixed" >}}

## How it looks

Your app's pages without and with the change, side by side. Pages that look the same are left out. This needs [screenshots](../../your-app/#pictures-of-your-pages) in `.reviewer.yml`.

{{< pic name="report-looks" alt="The low stock page before the change and with it, side by side" >}}

## Trying it out

The agent uses the running app in a browser like a user would, and writes down what it did, what broke, and what it saw. Enter what it should look at and press **Try it out again** to repeat this.

{{< pic name="report-tried" alt="What the agent tried in the browser, with a picture for each" >}}

**Interface ideas** come from the same session. They are suggestions, never comments on the pull request, and don't change the check.

## Structure

What changed in dependencies, services, environment variables, and, if you [set it up](../../your-app/projections/), routes, database tables and anything else you can list with a command. Programs read this from the code. No model is involved.

{{< pic name="report-structure" alt="The structure section: a new database table with its columns, and new routes" >}}

## Do something about it

Tick what you want done. A bar appears:

{{< pic name="report-ask" alt="Two ideas are ticked. The bar offers Have the reviewer fix this and Copy for your coding agent" >}}

- **Have the reviewer fix this** makes a commit for each. You need push access to the repository. The answer appears on the pull request too.
- **Copy for your coding agent** hands them to [an agent of your own](../coding-agents/).

## Who can read it

The report shows code, so people sign in with GitHub, and need read access to the repository there. People who are signed in to the reviewer's web UI can read every report.

{{< callout type="warning" >}}
The pictures are different: whoever has the address of a picture can open it, because GitHub shows them in comments. The addresses are random.
{{< /callout >}}

Pictures of a closed pull request are deleted after 30 days. Change that with [`KEEP_PICTURES_DAYS`](../../reference/configuration/).

## Leave parts out

The explanation and the browser session are extra agent runs. Switch each off under **Report**, in **Defaults** or for one repository. Neither runs again for the commits that the reviewer pushes itself. The page says which commit each part is about.
