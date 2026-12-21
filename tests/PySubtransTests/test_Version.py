import importlib
import importlib.metadata
import unittest
from unittest.mock import patch

import PySubtrans
import PySubtrans.version
from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.Options import SETTINGS_VERSION, default_settings


class TestVersion(LoggedTestCase):
    """The package reports the installed version, apart from the settings version"""

    def test_version_matches_package_metadata(self):
        expected = importlib.metadata.version("ikonsub")
        self.assertLoggedEqual(
            "PySubtrans.__version__", expected, PySubtrans.__version__
        )
        self.assertLoggedEqual(
            "PySubtrans.version.__version__",
            expected,
            PySubtrans.version.__version__,
        )

    def test_missing_metadata_falls_back_to_unknown(self):
        try:
            with patch(
                "importlib.metadata.version",
                side_effect=importlib.metadata.PackageNotFoundError("ikonsub"),
            ):
                reloaded = importlib.reload(PySubtrans.version)
                fallback = reloaded.__version__
        finally:
            importlib.reload(PySubtrans.version)

        self.assertLoggedEqual("fallback version", "0.0.0+unknown", fallback)

    def test_settings_version_stays_pinned(self):
        self.assertLoggedEqual("SETTINGS_VERSION", "v1.5.6", SETTINGS_VERSION)
        self.assertLoggedEqual(
            "default settings version", "v1.5.6", default_settings["version"]
        )


if __name__ == "__main__":
    unittest.main()
