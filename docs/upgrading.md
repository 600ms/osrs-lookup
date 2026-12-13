# Upgrading osrs-lookup

The installed command and the optional companion skill are separate. Update the
command first, then refresh the skill for the **same release tag** and reconnect
your MCP host.

## 1. Update the command

Pick a published tag from [GitHub Releases](https://github.com/600ms/osrs-lookup/releases).
Stop any running `osrs-lookup` MCP process before replacing the tool, especially on
Windows where a running executable can be locked. Then replace `<tag>` with the
release tag, including the leading `v`:

```bash
uv tool install "git+https://github.com/600ms/osrs-lookup@<tag>"
uv tool list --show-paths
```

Run `uv tool install` again to change the saved Git pin. [`uv tool upgrade`](https://docs.astral.sh/uv/guides/tools/#upgrading-tools)
respects the original requirement, so it does not move a tag-pinned tool to a
new tag. A normal update does not require an uninstall, `--force` or clearing
the cache. Reinstall the previous tag to roll back, and restore its companion
skill as well.

Use the pinned `uv tool install` for a persistent CLI or MCP command. In a source
checkout, use `uv sync --locked` and `uv run osrs-lookup` to test that checkout
without replacing the installed release. The [contact configuration and cache](configuration.md)
are separate from the tool environment and stay in place.

## 2. Update the companion skill, if installed

Use the same installer, host and scope you used originally. Prefer project scope
when only one project needs the skill. Don't add another copy in a different
scope to get an update: the host may keep loading the older copy. Review any
local edits before replacing it.

- **Manually placed file:** write the skill bundled with the updated command
  into the existing location. In Bash, use
  `osrs-lookup skill > "path/to/osrs-wiki-lookup/SKILL.md"`. In PowerShell, use
  `osrs-lookup skill | Set-Content -Encoding utf8 -LiteralPath "path/to/osrs-wiki-lookup/SKILL.md"`.
- **[GitHub CLI](https://cli.github.com/manual/gh_skill_install):** reinstall the
  named skill in the same location, with the new tag. Replace the placeholders
  with the original host and scope (or use the original `--dir`):
  `gh skill install 600ms/osrs-lookup osrs-wiki-lookup --pin "<tag>" --agent "<host>" --scope "<project-or-user>" --force`.
  `--force` replaces the existing copy; pinned copies are skipped by a plain
  [`gh skill update`](https://cli.github.com/manual/gh_skill_update).
- **[Vercel skills CLI](https://github.com/vercel-labs/skills#readme):** point
  `npx skills add` at the tagged skill directory:
  `npx skills add "https://github.com/600ms/osrs-lookup/tree/<tag>/skills/osrs-wiki-lookup" --skill osrs-wiki-lookup`.
  Select the same agent and scope as before; add `--global` only for an existing
  global install.
- **[OpenClaw local install](https://docs.openclaw.ai/cli/skills):** reinstall
  the skill directory from a checkout at the matching tag, into the same
  workspace. If local installs are blocked, refresh the manually placed copy
  there instead. `openclaw skills update` does not track local directory copies.

Run `osrs-lookup skill --check "path/to/osrs-wiki-lookup/SKILL.md"` against the
copy your host actually loads. A manual copy should match the bundled skill.
The bundled skill lists its repository in `metadata.source`. This identifies
the project but does not register a manual copy for updates.
An installer may add tracking fields to the frontmatter, which can make the
text check differ. In that case, confirm the source tag and `metadata.version`,
and review the diff rather than stripping the installer's metadata.

## 3. Reconnect MCP and reload the skill

If the MCP entry invokes `osrs-lookup` on PATH, no config change is needed as
long as the host resolves the executable shown by `uv tool list --show-paths`.
If the entry pins a source URL or uses a different executable, update that
entry too. Restart or reconnect the MCP server from the host so it launches
the new version. Reload the skill or start a fresh session if the host caches
its skill catalog.
