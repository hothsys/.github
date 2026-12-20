"""The single PR policy advisory context and its narrow gate boundary."""

POLICY_REPO = "hothsys/.github"
CONTEXT = "chief-policy (advisory)"


def readiness_statuses(repo, statuses):
    """This advisory status is neither positive nor negative CI evidence."""
    if repo != POLICY_REPO:
        return statuses
    return [s for s in statuses or [] if s.get("context") != CONTEXT]
