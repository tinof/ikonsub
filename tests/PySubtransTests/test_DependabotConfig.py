from pathlib import Path

import regex

from PySubtrans.Helpers.TestCases import LoggedTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / ".github" / "dependabot.yml"


def _groups() -> dict[str, str]:
    """Return the text of each update group (6 spaces deep), keyed by its name."""
    text = CONFIG.read_text(encoding="utf-8")
    return {
        match.group(1): match.group(2)
        for match in regex.finditer(
            r"^ {6}([\w-]+):\n((?:^ {8,}\S.*\n?)+)", text, regex.M
        )
    }


class DependabotConfigTests(LoggedTestCase):
    """Guard which updates Dependabot bundles into one pull request."""

    def test_major_updates_are_not_grouped(self) -> None:
        """A group without update-types would bundle major updates with small ones."""
        groups = _groups()
        self.assertLoggedEqual(
            "groups",
            {"github-actions", "llm-sdks", "python-packages"},
            set(groups),
        )
        for name, body in groups.items():
            with self.subTest(group=name):
                _, _, update_types = body.partition("update-types:")
                self.assertLoggedEqual(
                    "update types",
                    {"minor", "patch"},
                    set(regex.findall(r'- "(\w+)"', update_types)),
                )
