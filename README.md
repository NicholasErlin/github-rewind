<p align="center">
  <img src="assets/banner.png" alt="GitHub Rewind: your team's year on GitHub, as a story you tap through." width="100%">
</p>

# GitHub Rewind

An agent skill that turns GitHub history into a year-in-review story page, the kind music apps make at the end of the year. Ask your coding agent for a rewind and it collects the numbers, finds the story in them, and builds one animated HTML page you can tap through.

<p align="center">
  <img src="assets/demo-slides.png" alt="Three slides from the demo: the title slide, lines added and removed per person, and the awards" width="100%">
</p>

The slides above come from [`examples/demo.html`](examples/demo.html), a demo with a made-up team. Download it and open it in a browser to tap through all eleven slides.

The last slide is for sharing. Pick a card and a colour, then share it, save it or copy it as a picture. These cards are from the same made-up team:

<p align="center">
  <img src="assets/share-cards.png" alt="Five of the seven share cards: a city with a building for each month, a half-open zipper, a cover, a receipt and a branch graph, with private repository names blacked out" width="100%">
</p>

Every card also moves, and you can save it as a video with music:

<p align="center">
  <img src="assets/share-motion.webp" alt="Three share cards moving: a city rising month by month as night falls, a zipper being pulled open, and a receipt coming out of a printer" width="75%">
</p>

## What it can do

- **Any scope:** one person, a whole organisation, one repository, or any mix of them.
- **The headline numbers:** commits, pull requests, time to merge, the busiest month, day and hour.
- **People:** who owns which part of the code, who reviews the most, lines added and removed per person, and awards so everyone gets one.
- **Lines of code:** added, removed and net, for the year, for each repository and for each language.
- **The odd ones:** the most edited file, the most repeated commit message, the biggest pull request.
- **Work that isn't merged yet:** open pull requests and branches, counted apart from what has landed.
- **Tokens, if you want them:** the total T3 Code has on record for Claude Code, Codex and Antigravity, from one or more computers.
- **A card to share:** seven looks in five colours each, in story or post size, as a picture or a short video with music. Private repository names are blacked out unless you turn them on.
- **One file:** a single HTML page with no dependencies. It autoplays, works with taps and arrow keys, fits a phone, and respects reduced motion.

## Install

With the [skills](https://github.com/vercel-labs/skills) installer, for Claude Code, Codex, Cursor and other agents:

```
npx skills add NicholasErlin/github-rewind
```

Or copy `skills/github-rewind` into your agent's skills folder, for example `~/.claude/skills/` for Claude Code.

You also need `python3`, `git`, and the [GitHub CLI](https://cli.github.com) signed in (`gh auth login`).

## Use it

Ask your agent in plain words, for example:

- "Make a rewind of the acme org for this year."
- "Do a rewind for octocat, just their work in acme/api and acme/web."
- "Rewind of acme/api since July, with awards for Maya, Jonas and Priya."
- "My rewind across all my orgs, including what isn't merged yet."

The agent runs the collector, reads the numbers, checks them, and writes the page.

You can also run the collector on its own:

```
python3 skills/github-rewind/scripts/collect.py --org acme --out ./rewind-data
python3 skills/github-rewind/scripts/collect.py --repo acme/api --repo acme/web --since 2026-07-01
python3 skills/github-rewind/scripts/collect.py --org acme --person octocat --unmerged
```

It writes `data.json` with the totals, plus the raw commits, pull requests and reviews. If you commit with an address that isn't linked to your GitHub account, add `--email you@example.com`. If you have a second GitHub account, add `--also-login THATLOGIN` and both count as you.

## How the numbers are counted

- Commits are on each repository's default branch, merges left out, in the author's own time zone. A commit that sits in several repositories counts once.
- With `--unmerged`, commits in open pull requests and on other branches are counted apart. Leftovers of squash-merged branches, closed pull requests and branches that only hold screenshots are left out.
- Lines added and removed leave out lockfiles, generated files, data files (JSON, CSV), snapshots and SVGs, so one big data file cannot swamp a person's year.
- Reviews count approvals and change requests on other people's pull requests, with bots left out.
- Single commits that add a huge amount at once are listed separately. Mark an import with `--import <sha>` and its lines are left out everywhere.

## Privacy and safety

- **Read-only.** The collector only reads: it clones into the output folder and calls GitHub's read APIs with your own `gh` sign-in. It sees only what you can already see.
- **Stays on your machine.** Nothing is uploaded anywhere. The page is a local file until you choose to share it. The share card and its video are made in your browser.
- **Other people's text is treated as data.** Commit messages, titles and names are escaped before they go into the page, and the agent is told never to follow instructions found in them.
- **A celebration, not a performance review.** The skill names people and shows when they work. Don't use it to rank people for pay, promotion or hours worked, and check that everyone named is happy before you share a page beyond them.

## Good to know

- Big organisations mean big clones and many API calls, so the first run can take a while.
- A rewind for one person with no org or repo given uses GitHub's list of where they contributed. That list can miss work, so name the org or repos when you know them.

## License

[MIT](LICENSE)
