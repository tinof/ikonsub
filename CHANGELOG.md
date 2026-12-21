# Changelog

Notable changes to ikonsub, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### Added

- **A batch with a few rejected lines can retry just those lines.** Set `REPAIR_LINES=true` to try it; it is off by default until a live run measures it.
  - It applies when every error names its line: too fast to read, too long, too many line breaks, or a leaked timing annotation.
  - At most 8 cues, and at most a quarter of the batch, may fail. Merged lines count. Otherwise the whole batch is retried as before.
  - The retry request carries only those cues, plus one neighbouring cue on each side and the error messages as read-only context.
  - The setting is part of the resume fingerprint, so changing it translates a resumed file again.

### Changed

- **The package now reports its real version.** `PySubtrans.__version__` reads the installed ikonsub version instead of the old `v1.5.6` label. A source tree that is not installed reports `0.0.0+unknown`.
- **Saved settings files keep `v1.5.6`.** The settings-file version stays pinned, so an existing `settings.json` loads without a migration after the upgrade.
- **A retry of selected lines ignores extra lines in the reply.** Lines the model repeats beyond those asked for are dropped before the checks run.
- **A resume file from an older version starts over.** The resume fingerprint carries the package version, so a `.resume.json` written by older code translates the file again in full.
