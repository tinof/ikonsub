import tomllib
from pathlib import Path

import regex

from PySubtrans.Helpers.TestCases import LoggedTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def _match(pattern: str, text: str) -> str:
    """Return the first group of a pattern that must be in the text."""
    match = regex.search(pattern, text, regex.M)
    if match is None:
        raise AssertionError(f"nothing matches {pattern}")
    return match.group(1)


class ToolchainConfigTests(LoggedTestCase):
    """Guard toolchain settings that are written down in two files."""

    def test_build_group_matches_the_build_backend(self) -> None:
        """`make build` runs without isolation, so it uses the group and not `requires`."""
        project = tomllib.loads(_read("pyproject.toml"))
        self.assertLoggedEqual(
            "build group",
            project["build-system"]["requires"],
            project["dependency-groups"]["build"],
        )

    def test_dependabot_exempts_the_same_packages_as_uv(self) -> None:
        """Dependabot must not propose a release that uv.toml still keeps out of the lock."""
        exempt = tomllib.loads(_read("uv.toml"))["exclude-newer-package"]
        excluded = _match(r"^ +exclude: \[(.*)\]$", _read(".github/dependabot.yml"))
        self.assertLoggedEqual(
            "exempt packages",
            set(exempt),
            set(regex.findall(r'"([^"]+)"', excluded)),
        )

    def test_ci_checks_the_spelling_of_the_same_paths_as_make(self) -> None:
        """A path in only one of the two lists passes locally and fails in CI, or never runs."""
        self.assertLoggedEqual(
            "codespell paths",
            _match(r"^CODESPELL_PATHS := (.*)$", _read("Makefile")),
            _match(r"--locked codespell (.*)$", _read(".github/workflows/ci.yml")),
        )

    def test_source_package_leaves_out_the_tests(self) -> None:
        """The tests import tools/ and read repository files that the package does not hold."""
        project = tomllib.loads(_read("pyproject.toml"))
        sdist = project["tool"]["hatch"]["build"]["targets"]["sdist"]
        self.assertLoggedNotIn("source package", "/tests", sdist["include"])
