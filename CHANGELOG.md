# Changelog

Notable changes to ikonsub, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### Changed

- **The package now reports its real version.** `PySubtrans.__version__` reads the installed ikonsub version instead of the old `v1.5.6` label. A source tree that is not installed reports `0.0.0+unknown`.
- **Saved settings files keep `v1.5.6`.** The settings-file version stays pinned, so an existing `settings.json` loads without a migration after the upgrade.
- **A resume file from an older version starts over.** The resume fingerprint carries the package version, so a `.resume.json` written by older code translates the file again in full.
