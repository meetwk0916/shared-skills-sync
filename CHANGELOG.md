# Changelog

## 5.1.0

### Safer upgrades

- Verify the entire batch against fixed upstream revisions before replacing any installation. Reject missing or invalid skill manifests.
- Detect ignored files and edits during staging. Verify backups before forced replacements and preserve independent edits during rollback.
- Keep a recovery plan after an interrupted replacement and block further writes until recovery is complete.

### Version tracking

- Check commit ancestry and paginated tag history. Refuse upgrades when the installation is ahead or the direction is uncertain.
- Track the upstream tree separately for pinned skills. Support root and nested manifests and flag legacy pins for review.

### Linking and configuration

- Respect an explicitly empty tool selection and reject malformed lock files before contacting upstream.
- Verify Windows cross-drive junctions. Report inactive links separately and preserve agent-specific folders.

### Verification

- Run offline CLI tests on Linux, macOS and Windows. Keep authenticated live upgrade checks separate.
