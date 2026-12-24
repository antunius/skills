---
name: update-skills
description: Updates the skills installed in ~/.claude/skills that come from the antunius/skills repository (observability, resilience and update-skills itself), with a backup, a rollback and a check for local edits. Use when the user asks to update, sync, reinstall or roll back "our" or "my" skills, asks whether an installed skill is outdated or which version is installed, or sees the "Skills with a new version" warning — e.g. "atualiza as skills", "sincroniza a observability", "volta a versão anterior da resilience". Do not use for plugins from a marketplace, for updating Claude Code itself, or for creating or editing a skill.
argument-hint: "[skill] [--check]"
---

# Update skills

The script does the work; do not copy, move or delete skill folders by hand.

```bash
python3 ~/.claude/skills/update-skills/scripts/update_skills.py [skill…] [--check]
```

Arguments received: `$ARGUMENTS`

1. **Update request:** run with the skills the user named, or none for all the installed ones. **Question** ("is it outdated?"): use `--check`, which changes nothing.
2. **Tell the user**, in their language, what changed in each skill, from the commits listed, and where the backup is. Do not paste the raw output.
3. **`kept` (exit code 1):** the copy has content that is not in `main`. Say which case it is and ask before using `--force`:
   - *branch that is not in main*: the installed version is probably **newer**; the usual fix is to merge the branch, not to force.
   - *matches no version*: someone edited the copy. Show what differs and suggest taking the edit to the repository.
4. **Not installed:** a skill in the repository that the user does not have is only installed when named.
5. The new version takes effect the next time the skill is used; one already loaded in this conversation stays as it was.

| Request | Command |
|---|---|
| undo the last update | `--rollback <skill>` (running it again undoes the rollback) |
| warn me about new versions | `--install-hook`: once a day, at the start of a session, one line; it never updates by itself. Changes `~/.claude/settings.json`, so only when the user asks |
| stop warning | `--remove-hook` |

The source is always `main` on GitHub: a commit that is only local, or in an open pull request, does not get installed. Exit code 2 is an error (network, git, permissions): report the message; nothing was replaced.

**First installation**, from a clone of the repository: `python3 skills/update-skills/scripts/update_skills.py update-skills`.
