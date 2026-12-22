---
title: Review By Robot
description: A self-hosted pull request reviewer that runs your app, shows you what changed, and fixes what you tell it to.
layout: hextra-home
toc: false
---

<div class="home not-prose">

<h1>A reviewer that runs your app</h1>
<p class="lead">Review By Robot reads every pull request, starts your app with the change, and clicks through it like a user would. You get findings to answer in your own words, and a report that explains the change.</p>
<div class="actions"><a class="go" href="docs/getting-started/">Install it on Railway</a><a class="go quiet" href="docs/">How it works</a></div>

<div class="hero-pic">
{{< pic name="report-top" eager="true" alt="The report of a pull request: what it changes, before and after in words, and what is worth checking yourself" >}}
</div>

<section class="split">
<div>
<h2>Argue with it, or tell it to fix it</h2>
<p class="body">Reply to a finding as you would to a colleague. It looks at the code again and answers, takes your reason and remembers it, or pushes one commit with the fix.</p>
<p class="body"><a href="docs/guide/replies/">Replies and commands</a></p>
</div>
{{< thread where="`stockroom/orders.py`, line 25" >}}
{{< say >}}**An order can be received more than once, adding its stock each time.** `receive()` never checks `received_at`, so a second press adds the quantity again.{{< /say >}}
{{< say who="alice" >}}Good catch. Yes, fix it.{{< /say >}}
{{< say note="pushed `f6ef49e`" >}}Fixed. The row is locked and skipped when it was already received. I added a test that receives the same order twice, and all tests pass.{{< /say >}}
{{< /thread >}}
</section>

<section class="split flip">
{{< pic name="report-tried" alt="The report's section Trying it out: each thing the agent did in the browser, whether it worked, and a picture" >}}
<div>
<h2>It tries the change before you do</h2>
<p class="body">The app runs in a sandbox of its own for each pull request. The agent uses it in a real browser, writes down what broke, and suggests improvements to the interface. Pages that look different are shown side by side.</p>
<p class="body"><a href="docs/your-app/">Running your app</a></p>
</div>
</section>

<section class="split">
<div>
<h2>Pick what you want done</h2>
<p class="body">Tick findings, problems and ideas on the report, and have the reviewer make a commit for each. Or copy a prompt that hands the same list to Claude Code, Codex or another coding agent.</p>
<p class="body"><a href="docs/guide/report/">The report</a></p>
</div>
{{< pic name="report-ask" alt="Two interface ideas are ticked, and a bar offers to have the reviewer fix them or to copy them for a coding agent" >}}
</section>

<section>
<h2>Give it a name and a face</h2>
<p>The setup suggests names that are unlikely to be taken, such as K7-X4 Inspector or Rusty QV-38. Pick one of twelve robots to go with it, and it is easy to spot between your colleagues.</p>
<div class="robots">{{< robots >}}</div>
</section>

<section>
<h2>Yours, from end to end</h2>
<dl class="facts">
<div><dt>It runs in your accounts</dt><dd>One small service on your Railway project, your own GitHub App, and your own Claude subscription or API key. Nobody else is in between.</dd></div>
<div><dt>It pushes when you say so</dt><dd>Nothing is reviewed until you switch a repository on, and it fixes only what you ask for unless you let it do more. It never force-pushes.</dd></div>
<div><dt>You can swap the parts</dt><dd>The code host, the sandbox, the agent and the storage are <a href="docs/contributing/plugins/">plugins</a>. The source is open, under the MIT license.</dd></div>
</dl>
</section>

<section class="start">
<h2>From nothing to a first review</h2>
<p>You need a Railway account, a GitHub account and a Claude subscription or API key. The guide has every command and every form.</p>
<div class="actions"><a class="go" href="docs/getting-started/">Start the installation</a><a class="go quiet" href="https://github.com/teamwebhq/reviewer">Source on GitHub</a></div>
</section>

</div>
