# Installing Stellabor

## You need
- Windows 10 or 11
- An AI agent: Claude Code with your own Claude account, or an Anthropic API key
- Python 3.10+, Git and Claude Code (the installer offers to install what is missing)
- Optional: Obsidian, to read the vault as a notes app

## Install
1. Download this repository (**Code → Download ZIP**) and unzip all of it.
2. Double-click **`install.bat`** and answer the questions. Windows may warn that the publisher is unknown, because the file is not signed; choose **Run** if you downloaded it from this repository. It creates a new vault folder (default: `Documents\Stellabor Vault`), installs the Python packages and adds shortcuts.
3. Stellabor opens in your browser at http://localhost:8765.

## First start
1. **Password**: choose one for the dashboard. Only a hash is stored, on this PC.
2. **Connect your AI agent**: run `claude auth login` in a terminal, or choose "My Anthropic API key" in Settings.
3. **Research profile**: fill in `030_Agents\runner\research_profile.md`. Paper collection follows it.
4. Optional: connect Google Calendar and Gmail with `030_Agents\runner\google_setup.md`.

## Using it
- Add a study: **New study** in the dashboard.
- Run a job: **Jobs → Run**. Jobs start manual; press **Edit** to change the instructions or run one on schedule.
- Make it yours: **Teams & agents** to add, edit or remove teams and agents; **Jobs → New job** to give an agent new work.
- Check a manuscript: **Manuscript check**, then drop a PDF, Word or Markdown file.
- Note what you did today: `000_Home\inbox.md`.

## Good to know
- Already running another Stellabor? Quit it first (right-click its tray icon). Two copies cannot share the same port.
- Forgot the password? Run `py auth.py set-password` in `030_Agents\runner`.
- Another port: set the environment variable `DASH_PORT`.
- To uninstall, delete the shortcuts and the vault folder (your notes in it are deleted too).
