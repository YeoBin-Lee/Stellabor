# Stellabor

**Scientific Team of Evidence-Linked LLM Agents for Better-Organized Research**

**Stellabor is a research assistant for graduate students and researchers that runs on your own PC.** You describe a study, and a small team of AI agents works on it: they read what you have, plan the next step, do it, check the result and write it down as notes. You review the notes and make the decisions.

You connect your own AI agent (Claude). Stellabor gives it a team, a schedule, a memory made of plain files, and rules against making things up.

![Dashboard](docs/dashboard.png)

## Who it is for

- You run several studies at once and lose track of where each one stands.
- You explain the same background to an AI chat again and again.
- You want AI help with papers, notes and drafts, but need to see where each statement came from.

It is written for research in general. Its author works in clinical pharmacy, so some note templates cover PK/PD modeling and machine learning.

## How it works

1. **Set up once.** Describe your research fields, then press **New study** and write its goal in one sentence.
2. **Pick a team.** A study gets a lead and one to six members, for example an analyst and a writer. You choose their roles and AI models.
3. **Run a cycle.** Press **Run**, or switch the study on to run once a day:
   - the lead reads the study folder and assigns goals
   - members analyze in parallel, then carry out their part and create files
   - a script checks their claims: do the files they mention exist, do line counts match, did new code produce results?
   - the lead writes the summary and updates the milestones, and anything that failed the check is marked *unverified*
4. **Decide.** Questions that need you appear under **Decisions**. Type your answer there, and the next cycle continues from it.

Everything is saved as Markdown in a normal folder, so you can open it in [Obsidian](https://obsidian.md) and edit it. What the agents and the dashboard change is recorded in a git history, so you can go back.

## What you can do with it

| Feature | What it does |
|---|---|
| **Automated study cycles** | A team moves a study forward one milestone at a time, as described above |
| **Papers** | Finds recent papers for your research profile and writes a summary note for each |
| **Daily note and weekly report** | Written from the files that actually changed, with links to the sources |
| **Manuscript Spider** | Reads a PDF, Word or Markdown manuscript sentence by sentence and marks long sentences, noun stacks, undefined acronyms and AI-style phrases. This runs on your PC only. A mock review and a rewrite by Claude are optional |
| **Quality audit** | Checks the latest output for numbers without a source and claims without evidence |
| **Your own jobs** | Tell an agent what to read, what to do and where to save it. Run it by hand or on a schedule |
| **Your own teams** | Create, edit and remove teams and agents on screen: role, focus, AI model, read-only or write |
| **Decisions** | Collects the questions that agents leave for you. Your answer is saved in the study folder, and the team follows it in the next cycle |
| **Overview** | Schedule, to-dos, full-text search, token use and cost, and a 3D map of your notes |

![Manuscript Spider](docs/manuscript.png)

Stellabor comes **empty**: it contains no research data. It does not replace your judgment, peer review or validated analysis software. Dedicated research tools will be added in later updates.

## Install (Windows 10/11)

1. **Code → Download ZIP**, then unzip it.
2. Run `install.bat`.
3. Choose a password when http://localhost:8765 opens.

Details: [INSTALL.md](INSTALL.md)

## Connect your AI agent

Choose one:

- **Claude Code login**: run `claude auth login` in a terminal and sign in with your own account.
- **API key**: if you have an Anthropic API key, add it in Stellabor's Settings.

Usage is charged to your own account. Nothing runs on its own until you switch it on. You can set a daily token budget for each study.

## Please read

- Agents edit files and run commands **without asking** (`--dangerously-skip-permissions`). Start with a new folder that holds nothing important. You can change the options with the environment variable `CLAUDE_ARGS`.
- Whatever an agent reads is sent to Anthropic. Do not put patient data or confidential material in the vault.
- Results are drafts. The checks catch missing files and unsupported claims, not wrong science. Compare numbers and references with the source, and follow your journal's rules on AI use.

## License

MIT, see [LICENSE](LICENSE). Third-party code is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Stellabor is a personal, unofficial project and is not affiliated with Anthropic, Google or Obsidian.
