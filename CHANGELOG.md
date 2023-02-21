# Changelog

All notable changes to Vetora are recorded here. The format follows
Keep a Changelog, and versions follow semantic versioning.

## [Unreleased]

## [0.1.0] - 2026-12-22

### Added

- Owner, animal, staff and room registry with validation and audit log.
- Appointment booking with veterinarian/room/animal conflict detection,
  a checked status machine, daily listing and per-veterinarian summary.
- Typed errors with stable codes and a 0/1/2 exit-status contract.
- Exact money parsing in integer USD cents.
- SQLite storage with append-only migrations, `0600` database files and
  one transaction boundary per multi-row write.
