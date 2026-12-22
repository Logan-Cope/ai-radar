# Radar setup, for Claude Code

A local web app. `radar.py` serves the page at http://localhost:4848 and runs until stopped. It needs Python 3.9 or newer and nothing from pip. Its scans and tests call the `claude` command.

## Set it up for someone

1. Get the code into the home folder, if it isn't there yet: from there, `git clone https://github.com/Logan-Cope/ai-radar.git`, then work in `ai-radar`. Not in the folder Claude Code was opened in: that's often the person's own project, and Radar's practice folder would pick up its CLAUDE.md.
2. Check Python: `python3 --version`, or on Windows `py --version`. It needs 3.9 or newer. On Windows, use `py` wherever this file says `python3`.
3. Check Python can reach the web: `python3 -c "import urllib.request; urllib.request.urlopen('https://github.com', timeout=15)"`
4. Check `claude --version` works.
5. Start Radar in this folder as a background task (the Bash tool's `run_in_background`): `python3 -u radar.py`. It opens the page in the browser.
6. Wait for `Radar is at http://localhost:4848` in its output, then give the person that address. Anything else there is one of the snags below.

Radar stops when this Claude Code session ends. To stop it sooner, stop the background task. To restart it, stop it and run step 5 again. To keep it running on its own, the person runs `python3 radar.py` in their own terminal, and Ctrl+C stops it.

## Snags

- `Port 4848 is taken by another program`: add `--port 4849` to step 5 and give that address.
- `Radar is already open at ...`: it's running. Give that address.
- Mac, `python3` or `git` says `No developer tools were found` and a window offers to install them: the person clicks Install and waits for it to finish. Then run the step again.
- Mac, `You have not agreed to the Xcode license agreements`: the person runs `sudo xcodebuild -license accept` in their own terminal. It needs their password, so it can't be done from here.
- Mac, step 3 fails with `CERTIFICATE_VERIFY_FAILED`: this Python came from python.org and has no certificates yet. Run `"/Applications/Python 3.X/Install Certificates.command"`, with 3.X from step 2, then step 3 again.
- Windows, no `py`, or the Microsoft Store opens: the person installs Python from python.org with "Add python.exe to PATH" ticked, then starts Claude Code again.
- Linux, no Python 3.9 or no git: the person installs them, for example `sudo apt install python3 git`.
- `claude --version` fails, or the page says Claude Code isn't installed: the person installs the `claude` command in their own terminal, then run step 4 again. Mac and Linux: `curl -fsSL https://claude.ai/install.sh | bash`. Windows PowerShell: `irm https://claude.ai/install.ps1 | iex`.
- The page says Claude Code isn't signed in: the person runs `claude` in their own terminal and signs in, then tries again.
