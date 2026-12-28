# CLAUDE.md: Stellabor vault

This folder is an **Obsidian vault and a git repository** that contains the **Stellabor multi-agent research assistant**. Claude Code reads and writes files in this vault as Stellabor's reasoning engine. Notes are stored on this PC; anything Claude reads is sent to Anthropic.

## Folders
`000_Home` (inbox) · `010_Research` (your own studies) · `015_Projects` (external and client projects) · `020_Papers` (inbox, summaries) · `025_Regulatory` · `030_Agents` (Stellabor itself, runner, run log) · `040_Templates` · `050_Reports` · `060_Schedule` · `070_Daily` · `090_Archive`

## Stellabor
- Dashboard: http://localhost:8765 (the tray app `030_Agents/runner/stellabor_tray.pyw` starts the runner). First time: set a password, then connect Claude in Settings.
- Agents and jobs: `runner/agents.json`, `runner/jobs.json`. Project on/sleep/off: `runner/projects.json`. New studies: **New study** in the dashboard.
- What to collect: `runner/research_profile.md`.
- Scripts that call the dashboard API send the header `X-Stellabor-Token` (get it with `py auth.py service-token` in the runner folder).

## Rules
- **Never make things up.** Do not invent numbers, references or conclusions; leave `[CHECK SOURCE]` instead.
- **Work inside the vault is approved in advance.** Finish the job, including the final file.
- **Outside the vault, a person decides.** Do not send email, submit anything, or **delete files**; list these under `## Decision needed` at the end of your report. The runner puts them on the Decisions screen (`000_Home/queue.md`), and answers for a study are in `decisions.md` in its folder: follow them.
- **When unsure, do not overwrite.** Shared masters (project hub note, `milestones.md`) are edited only by the lead, at the synthesis step.
- Use the templates in `040_Templates/` for new files and add one line to `030_Agents/run_log.md` afterwards.
- Start file names with the date (`YYMMDD_`) and move earlier versions to `_old/` in the same folder.
- Keep research (010) and external projects (015) apart.
- Write in English unless the user asks for another language.
