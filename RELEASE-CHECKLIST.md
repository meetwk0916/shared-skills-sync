# Release checklist

Use one commit for every check. Repeat verification after changing the candidate.

- [ ] Check the version in SKILL.md and CHANGELOG.md, license, attribution and distribution rights.
- [ ] Review all reachable commits, identities, branches, tags and files for private data. Check hosted discussions, logs and artifacts before publication.
- [ ] Test the README installation with a disposable home and verify the preview, links and audit.
- [ ] Run the offline workflow on Linux, macOS and Windows with both configured Python versions. Record skips and cross-drive coverage.
- [ ] Run the [live upgrade test](README.md) from a trusted checkout. Verify the installed tree, link and final comparison. A skipped test leaves this check open.
- [ ] Record results and limitations. Confirm the destination, visibility, tag and release with the maintainer before publishing.
