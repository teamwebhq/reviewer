"""The report as Markdown, for the coding agent of whoever opens it."""

from __future__ import annotations

from reviewbyrobot.domain import PullRequestRef
from reviewbyrobot.findings import OPEN
from reviewbyrobot.items import FINDING, IDEA, PROBLEM, Item

HEADINGS = {
    FINDING: "Findings of the review",
    PROBLEM: "What went wrong, or wasn't clear, when the reviewer tried out the app",
    IDEA: "Ideas for the interface (none of these is needed to merge)",
}


def as_markdown(
    ref: PullRequestRef, about: dict[str, str], items: list[Item], names: list[str], base: str
) -> str:
    """The items with these names, or without names all that are open."""
    chosen = [i for i in items if (i.name in names if names else i.status == OPEN)]
    where = f"{ref.repo.full_name}#{ref.number}"
    text = f"# What to do on {where}: {about.get('title', '')}\n\n"
    text += f"- Pull request: {about['url']}\n" if about.get("url") else ""
    if about.get("head_branch"):
        text += f"- Branch: `{about['head_branch']}`, into `{about['base_branch']}`\n"
    text += f"""
An automated reviewer wrote this. {"The user chose these items for you." if names else ""}

1. Check out the pull request's branch, and pull: the reviewer pushes to it too.
2. For each item, first check that it is real. Then solve all of it, not only the example that is
   given. If an item is wrong or needs a decision, change nothing for it and tell the user.
3. Make one commit per item. Run the project's tests.
4. When you have the user's permission to push, push to the same branch. The reviewer reviews every
   push, and closes the findings that are solved.

To dismiss a finding, a person replies to its comment on the pull request with the reason.
"""
    if not chosen:
        return text + "\nNothing is open.\n"
    for kind, heading in HEADINGS.items():
        of_kind = [i for i in chosen if i.kind == kind]
        text += f"\n## {heading}\n" if of_kind else ""
        for item in of_kind:
            text += f"\n### {item.name}: {item.title}\n\n"
            text += f"Where: `{item.where}`\n\n" if item.where else ""
            if item.status != OPEN:
                text += f"Already {item.status}"
                text += f" in {item.fixed_in}.\n\n" if item.fixed_in else ".\n\n"
            text += f"{item.detail}\n"
            if item.row and item.row.origin is None and item.row.proposed_fix:
                text += f"\nSuggested fix: {item.row.proposed_fix}\n"
            if item.picture:
                text += f"\nPicture: {base}/screenshots/{item.picture}.png\n"
    return text
