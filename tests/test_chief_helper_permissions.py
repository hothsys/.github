"""Offline checks for model tool limits and job token scope (#706, #710)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
fails = []


def check(name, got, want=True):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


def read(rel):
    return (ROOT / rel).read_text()


# #706: every model run in the comment, triage, and sweep helper jobs carries
# a deny-by-default tool setting. Only file reads and named read-only gh
# commands are allowed, so shell and network tools stay off.
expected_bash = {
    ".github/workflows/reusable-chief-respond.yml": [
        "gh issue view *",
        "gh issue list *",
        "gh pr view *",
        "gh pr list *",
        "gh pr diff *",
        "gh pr checks *",
    ],
    ".github/workflows/reusable-chief-triage.yml": [
        "gh issue view *",
        "gh issue list *",
        "gh pr view *",
        "gh pr list *",
    ],
    ".github/workflows/reusable-chief-sweep.yml": [
        "gh issue view *",
        "gh pr view *",
    ],
}
for rel, commands in expected_bash.items():
    text = read(rel)
    check(f"{rel} denies tools by default", '"*": "deny"' in text)
    check(f"{rel} denies shell by default", 'bash: {"*": "deny"' in text)
    check(f"{rel} keeps env files unreadable", '"*.env": "deny"' in text)
    for command in commands:
        check(f"{rel} allows {command}", f'"{command}": "allow"' in text)
    # Check the model config line itself, not an earlier permission block.
    config = next(
        line for line in text.splitlines() if 'permission: {"*": "deny", read:' in line
    )
    for banned in ("webfetch", "websearch", '"edit": "allow"', "gh api", "curl"):
        check(f"{rel} does not allow {banned}", f'"{banned}' not in config)
    # Output filters can print the job environment, and shell syntax can
    # chain or redirect past an allowed prefix. Deny rules come after the
    # allows because the last matching rule wins.
    for denied in ("*--jq*", "*--template*", "*--web*", "* -q*", "* -t*", "*>*", "*|*", "*;*"):
        check(f"{rel} denies {denied}", f'"{denied}": "deny"' in config)
        check(
            f"{rel} deny {denied} follows the allows",
            config.rindex('"allow"') < config.index(f'"{denied}": "deny"'),
        )

# The sweep recovery step keeps its stricter deny-all setting.
sweep = read(".github/workflows/reusable-chief-sweep.yml")
check("sweep recovery stays deny-all", 'permission: {"*":"deny"}' in sweep)

# #710: tokens that only work in one repo (or the caller plus .github for the
# digest) name those repos instead of covering the whole org.
check(
    "sweep token is limited to the caller repo",
    "owner: hothsys\n          repositories: ${{ github.event.repository.name }}" in sweep,
)
# #780: both sweep jobs that write Priority need to read the org issue field.
check(
    "sweep tokens can read the Priority field",
    sweep.count("permission-issue-fields: read") == 2,
)
digest = read(".github/workflows/reusable-chief-digest.yml")
# #771: one digest job reads every repo, so its reading token cannot write and
# its writing token reaches only .github.
reader, writer = digest.split("- id: writer")
reader = reader.split("- id: chief")[1]
check("digest reading token cannot write", ": write" not in reader)
check(
    "digest writing token names .github only",
    "repositories: .github\n          permission-issues: write\n" in writer,
)
board_item = read(".github/workflows/reusable-board-item-sync.yml")
check(
    "board item token is limited to the caller repo",
    "repositories: ${{ github.event.repository.name }}" in board_item,
)
check(
    "board item token keeps org project access",
    "permission-organization-projects: write" in board_item,
)

move_tag = read(".github/workflows/move-tag.yml")
check(
    "move-tag token is limited to this repo",
    "owner: hothsys\n          repositories: .github\n          permission-contents: write"
    in move_tag,
)

# The Worker only starts workflows, so its token asks for Actions write only.
worker = read("worker/worker.js")
check(
    "worker token asks for actions write only",
    'body: JSON.stringify({ permissions: { actions: "write" } })' in worker,
)

if fails:
    print("\n".join(fails))
    raise SystemExit(1)
print("helper permission checks passed")
