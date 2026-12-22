---
title: Skills
description: Longer instructions that the reviewer loads only when a change calls for them.
weight: 7
---

A skill is a longer set of instructions with a description of when to use it, for example how you write migrations. The agent sees the descriptions, and loads a skill when a change calls for it. So you can have many without distracting it.

{{< pic name="skills" alt="The Skills page with two skills, and a form to upload more" >}}

## Add one

- **Write it** in the web UI: press **Write a skill**, and give it a name, a description and the instructions.
- **Upload it**: a `SKILL.md`, or a zip with one or more skill folders. Scripts and other files in the folders come along. A skill with the same name is replaced.

These are the same skills that Claude Code uses, so you can upload those you already have.

A good description says *when* to use the skill:

```text
Use when a change adds or edits a database migration
```

## Switch it on

Choose for each skill whether it is on by default. Under **Skills** on a repository's page, you can switch it on or off for that repository.

## Limits

A skill's instructions can have 50,000 characters. An upload can be 10 MB, with at most 200 files and 20 MB when unpacked.

{{< callout type="info" >}}
Skills that are in the repository itself, in `.claude/skills`, work without any of this. The agent runs in the checkout and finds them there.
{{< /callout >}}
