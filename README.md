# ASTRA

**Automated Scientific Task Research Architecture**

A local research dashboard that you connect to your own AI agent. A team of agents helps you collect and summarize papers, keep daily notes, write weekly reports and check manuscripts, all inside an [Obsidian](https://obsidian.md)-style notes folder.

ASTRA is shared as an **empty shell**: it contains no research data. Connect an agent, add your own studies, and it fills up as you work.

![Dashboard](docs/dashboard.png)

## What is in this version

- **ASTRA dashboard**: jobs, agents, schedule, to-dos, token use and full-text search of your notes
- **Your own setup**: create, edit and remove teams, agents and jobs on screen (role, focus, AI model, permission, instructions, schedule)
- **Paper collection and summaries**, based on your research profile
- **Daily notes and weekly reports**, written from what actually changed
- **Manuscript Spider**: walks through a PDF, Word or Markdown manuscript, marks what is hard to read, and can run a mock review or a rewrite

![Manuscript Spider](docs/manuscript.png)

More research tools will be added in later updates.

## Install (Windows 10/11)

1. **Code → Download ZIP**, then unzip it.
2. Run `install.bat`.
3. Choose a password when http://localhost:8765 opens.

Details: [INSTALL.md](INSTALL.md)

## Connect your AI agent

Choose one:

- **Claude Code login**: run `claude auth login` in a terminal and sign in with your own account.
- **API key**: if you have an Anthropic API key, add it in ASTRA's Settings.

Usage is charged to your own account. All jobs start switched to manual; press **Run** on the Jobs screen to try one. The Ask ASTRA bar can also use Codex if you have it installed.

## Please read

- Agents edit files and run commands **without asking** (`--dangerously-skip-permissions`). Start with a new folder that holds nothing important. You can change the options with the environment variable `CLAUDE_ARGS`.
- Whatever an agent reads is sent to Anthropic. Do not put patient data or confidential material in the vault.
- Results are drafts. Check numbers and references against the source.

## License

MIT. ASTRA is a personal, unofficial project and is not affiliated with Anthropic, OpenAI or Obsidian.
