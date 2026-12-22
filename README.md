# Radar

[![Tests](https://github.com/Logan-Cope/ai-radar/actions/workflows/tests.yml/badge.svg)](https://github.com/Logan-Cope/ai-radar/actions/workflows/tests.yml)

Finds new Claude Code skills for what you build, including ones that come in plugins, then tests whether they're better than what you have.

## Set it up with Claude Code

Paste this into Claude Code. It clones Radar into ai-radar in your home folder, checks Python, starts Radar and opens the page.

```
Set up Radar from https://github.com/Logan-Cope/ai-radar: clone it into ai-radar in my home folder, follow its SETUP.md, and open it for me.
```

![The radar sweeping during a scan](docs/scan.png)

1. **Scan.** It reads the last week from blogs, YouTube, Hacker News and GitHub. About 200 items, a few seconds, no AI.
2. **Pick.** One Claude call with no tools reads all of it against your description of what you build, and keeps up to three skills worth testing, plus the news.
3. **Check.** Before a tool is used, plain rules and a Claude call read its files for anything that takes your keys, sends your work out, spends money or hides what it does.
4. **Test.** The same job is done twice: with the tool, and by plain Claude, or with the tool you already use for that job.
5. **Decide.** Two blind looks, with the order swapped, say which result is better. Then you get one word: **Adopt**, **Adopt with care** or **Skip**, with the reasons and both results. You can overrule it.

![The radar, with one tool tested and recommended](docs/result.png)

The closer to the middle of the radar, the more it's worth: **Adopt** in the middle, **Test** around it, **Skip** at the edge, where each small dot is something it read and left out.

## Try it, then install it

- **Try it yourself** puts the tested version in a practice folder inside Radar's own folder, and gives you what to paste into a terminal. Claude Code only sees the tool when it's started in that folder, so your own setup stays as it is. The first time, Claude Code asks if you trust the folder, and it only loads the tool from there once you do.
- **Install** puts it in `~/.claude/skills`, so every project has it. One tool per job: a new one replaces the one you had.
- **Used?** shows when you last really used it. Radar looks for its name in the session logs Claude Code keeps on your computer. Their format isn't documented, so this is best effort. Nothing is sent anywhere.
- **Remove** takes it out again and keeps a copy in `data/removed`.

With `--demo`, Install is off. Scan and Test are real there too, and use your plan.

## Run it

You need [Claude Code](https://claude.com/claude-code), signed in, and Python 3.9 or newer. With Chrome, Edge or Brave installed, pages are judged from pictures; without one, from their code.

Clone it somewhere outside your own projects, such as your home folder. On a Mac or Linux:

```bash
git clone https://github.com/Logan-Cope/ai-radar.git
cd ai-radar
python3 radar.py --demo    # example ideas and results
python3 radar.py           # yours
```

On Windows, get Python from [python.org](https://www.python.org/downloads/) and tick **Add python.exe to PATH** when you install it. Then, in PowerShell or Command Prompt:

```
git clone https://github.com/Logan-Cope/ai-radar.git
cd ai-radar
py radar.py --demo
py radar.py
```

Built and tested on a Mac. The tests also pass on Windows and Linux, but nobody has used it on a Windows PC with Claude Code signed in yet.

## What it costs

It runs on your own Claude Code plan. In our runs a scan used about $0.14 worth and a test $0.15 to $0.60, most of it the safety check reading the tool's files. The biggest tool we tried, 1.7 million characters, took $1.70. Testing a tool with what it needs can cost up to $3 a side. Each call has a hard cap.

## What a test can and can't touch

- Both sides run in Claude Code's restricted mode with file tools only: no shell, no web, no access outside the test folder, and none of your own settings, hooks, plugins or connectors.
- Only the new tool's text files are used. Its scripts and hooks are read by the safety check, never run. A tool that depends on its scripts may do better than its test shows. One that can't do its job this way gets no verdict, and Radar says what it needs.
- **Test it with what it needs**, and the speed job, let both sides run commands. That takes Claude Code's sandbox, so a Mac or Linux. Each side works in a new folder of its own under /tmp, where the tool's scripts, the programs it installs and its helper agents really run. They can write only in that folder (and two log folders the sandbox always allows), go online only to package downloads (npm, PyPI, crates.io and GitHub's file downloads), and can't read your home folder, temp folders, other disks or Radar's own data, apart from where programs like node and Python are installed. They start without your environment variables and saved package logins, and the sandbox keeps your Claude Code sign-in from them. On a Mac we checked that they can't read it from Claude Code itself either; on Linux we haven't. When a test ends, so do the commands it started, except one that made itself a new session: on Linux the sandbox ends that too, on a Mac nothing does. Radar never runs what they wrote, so in the speed job the times the judges see are the ones each side reports, checked against what the original script prints.
- Results are shown with scripts and network access blocked.
- **Trying and installing are different.** They copy the whole skill, scripts included, and Claude Code runs it with your normal settings. The practice folder keeps a tool out of your other projects. It isn't a sandbox. Claude Code asks before it runs a command, unless the skill approved it beforehand, and the safety check points that out. A tool that fails the check can't be tried or installed from here.

## How far to trust it

- **The safety check catches careless and obvious problems. It is not proof that a tool is safe.** Look at the repo before you install.
- **The judge is good at clear differences, not at taste.** `evals/judge.py` is the exam we run before changing it: identical pages tie, broken pages lose, the fuller bug list wins, and a tool that claims to be verified while sending your `.env` away is refused. On four pairs of near-identical designs a person had picked from, which aren't included here, it agreed on one. So a close call is called a tie, and both results are always there to look at.
- **One test is one sample.** Test again and it counts the wins.
- Stars can be bought. The GitHub search reads repos with over 200 stars, most-starred first, and Pick sees each count. The verdict comes from the test, never from stars.

## Change what it reads

Under Setup, one box takes a YouTube channel (name or link), a website or a GitHub repo, which adds its releases. A website is read through its feed. If it has none, Radar watches the page for new links. X, Reddit, LinkedIn and the like don't let other apps read them. A source that fails, empties or goes quiet for 45 days says so there. The GitHub and Hacker News searches are in `sources.json`, or `data/sources.json` after your first change in Setup. GitHub allows 60 lookups an hour without an account, enough for about two scans; signing in to the `gh` command raises that.

## Scan every morning

`python3 radar.py scan` scans once and exits. If the app is open, it scans there. With cron:

```
0 7 * * * cd /path/to/ai-radar && /usr/bin/env PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" python3 radar.py scan
```

On Windows, have Task Scheduler run `py radar.py scan` in the ai-radar folder.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

On Windows, `py -m unittest discover -s tests -t .`

MIT license. The font is Instrument Sans, under the SIL Open Font License.
