#!/usr/bin/env python3
"""Collect the numbers for a GitHub rewind. Needs `gh` (logged in) and `git`.

  collect.py --org acme                      every active repo of an org
  collect.py --repo acme/api --repo acme/web a selection of repos
  collect.py --person octocat                one person, wherever they committed
  collect.py --org acme --person octocat     one person inside an org
  collect.py --person octocat --unmerged     also count work that is not merged yet
  Options: --since 2026-01-01 --until 2026-12-31 --out ./rewind-data --skip-prs

Writes <out>/data.json (aggregates) and <out>/commits.jsonl, prs.jsonl, reviews.jsonl (raw rows),
plus unmerged.jsonl with --unmerged.
Read-only: it clones into <out>/clones and only calls GitHub read APIs.
"""
import argparse, collections, concurrent.futures, fnmatch, datetime as dt, json, os, re, statistics, subprocess, sys, time

EXCLUDE = ["*.lock", "*lock.json", "*.lockb", "*lock.yaml", "*.snap", "*.svg", "*.min.*", "*.map",
           "*.gen.ts", "*.csv", "*.json", "generated/*", "**/generated/**", "**/vendor/**", "**/node_modules/**", "**/dist/**"]
GIT = ["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]  # gh's sign-in, so no SSH key is needed
DEFAULT = "refs/heads/_rewind"
LANGUAGES = {k: name for name, ext in {
    "TypeScript": "ts tsx mts cts", "JavaScript": "js jsx mjs cjs", "Python": "py", "HTML": "html htm", "CSS": "css scss sass less", "Kotlin": "kt kts", "Java": "java",
    "Swift": "swift", "Objective-C": "m mm", "C": "c h", "C++": "cpp cc cxx hpp", "C#": "cs", "Rust": "rs", "Go": "go", "Ruby": "rb", "PHP": "php", "Dart": "dart", "Scala": "scala",
    "Elixir": "ex exs", "Haskell": "hs", "Lua": "lua", "R": "r", "Shell": "sh bash zsh", "PowerShell": "ps1", "SQL": "sql", "Vue": "vue", "Svelte": "svelte", "Astro": "astro",
    "GLSL": "glsl vert frag", "GDScript": "gd", "Zig": "zig", "HCL": "tf", "Prisma": "prisma"}.items() for k in ext.split()}
NOT_WORK = ["gh-pages", "backup/*"]  # branches that hold build output or copies, not work waiting to be merged


def new_path(f):
    """numstat writes a rename as `dir/{old => new}/file` or `old => new`; keep the new path."""
    if " => " not in f:
        return f
    m = re.match(r"(.*)\{(.*) => (.*)\}(.*)", f)
    if m:
        return (m.group(1) + m.group(3) + m.group(4)).replace("//", "/")
    return f.split(" => ", 1)[1]


def excluded(path):
    return any(fnmatch.fnmatch(path, e) for e in EXCLUDE)


def run(cmd, cwd=None, ok=False, tries=1):
    for n in range(tries):
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if not p.returncode or n == tries - 1:
            break
        time.sleep(2)  # a dropped connection should not cost a whole repo
    if p.returncode and not ok:
        sys.exit(f"failed: {' '.join(cmd)}\n{p.stderr[:600]}")
    return p.stdout


def gql(query, **v):
    cmd = ["gh", "api", "graphql", "-f", "query=" + query]
    for k, val in v.items():
        if val is not None:
            cmd += ["-F" if isinstance(val, int) else "-f", f"{k}={val}"]
    return json.loads(run(cmd, tries=3))["data"]


def org_repos(org, since):
    out = json.loads(run(["gh", "repo", "list", org, "--limit", "500", "--json", "nameWithOwner,isArchived,isFork,pushedAt,isEmpty"]))
    return [r["nameWithOwner"] for r in out if not r["isArchived"] and not r["isFork"] and not r["isEmpty"] and r["pushedAt"][:10] >= since]


def person_repos(login, since, until):
    q = """query($l:String!,$f:DateTime!,$t:DateTime!){user(login:$l){contributionsCollection(from:$f,to:$t){
      commitContributionsByRepository(maxRepositories:100){repository{nameWithOwner isFork}}
      pullRequestContributionsByRepository(maxRepositories:100){repository{nameWithOwner isFork}}}}}"""
    found, start = set(), dt.date.fromisoformat(since)
    end = dt.date.fromisoformat(until)
    while start <= end:  # the API allows one year per call
        stop = min(end, start + dt.timedelta(days=364))
        c = gql(q, l=login, f=f"{start}T00:00:00Z", t=f"{stop}T23:59:59Z")["user"]["contributionsCollection"]
        for k in c.values():
            found |= {r["repository"]["nameWithOwner"] for r in k}
        start = stop + dt.timedelta(days=1)
    return sorted(found)


def clone_of(repo, out, branches):
    d = os.path.join(out, "clones", repo.replace("/", "__") + ".git")
    if not os.path.isdir(d):
        os.makedirs(os.path.dirname(d), exist_ok=True)
        part = f"{d}.{os.getpid()}.part"  # renamed when complete, so an interrupted clone is never read as a whole one
        run(GIT + ["clone", "--bare", "--single-branch", "-q", f"https://github.com/{repo}.git", part], tries=3)
        os.rename(part, d)
    refs = [f"+HEAD:{DEFAULT}"] + (["+refs/heads/*:refs/rewind/heads/*"] if branches else [])
    run(GIT + ["fetch", "-q", "--no-tags", "--prune", f"https://github.com/{repo}.git"] + refs, cwd=d, tries=3)
    return d


def log_rows(d, repo, revs, since, until):
    # Every commit counts; only the line totals leave out lockfiles, data and generated files.
    p = subprocess.run(["git", "log", "--stdin", f"--since={since}T00:00:00", f"--until={until}T23:59:59", "--no-merges", "--numstat",
                        "--format=@@%H\t%an\t%ae\t%aI\t%s"], cwd=d, input="\n".join(revs) + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        sys.exit(f"failed: git log\n{p.stderr[:600]}")
    rows, cur = [], None
    for line in p.stdout.split("\n"):
        if line.startswith("@@"):
            sha, an, ae, at, subj = (line[2:].split("\t", 4) + [""] * 5)[:5]
            cur = {"repo": repo, "sha": sha, "name": an, "email": ae, "at": at, "subject": subj, "add": 0, "del": 0, "binary": 0, "files": [], "languages": {}}
            rows.append(cur)
        elif cur and "\t" in line:
            a, r, f = line.split("\t", 2)
            f = new_path(f)
            cur["files"].append(f); cur["binary"] += a == "-"
            if a.isdigit() and not excluded(f):
                cur["add"] += int(a); cur["del"] += int(r)
                lang = LANGUAGES.get(f.rsplit(".", 1)[-1].lower()) if "." in f else None
                if lang and int(a): cur["languages"][lang] = cur["languages"].get(lang, 0) + int(a)
    return rows


PEOPLE = set()  # the logins given with --person, in lower case
ALSO = {}  # another login of the same person, in lower case -> the --person


def one(login):
    return ALSO.get(login.lower(), login)


def credited(p):
    """GitHub's search lists a pull request opened by its Copilot agent under the person who asked for it. Do the same for the chosen people."""
    login = (p["author"] or {"login": "ghost"})["login"]
    if login == "copilot-swe-agent":
        login = next((x["login"] for x in p["assignees"]["nodes"] if one(x["login"]).lower() in PEOPLE), login)
    return one(login)


def pr_heads(repo, since):
    """Every open pull request, and the ones merged or closed since the period began, each with the commit at its tip."""
    owner, name = repo.split("/")
    q = """query($o:String!,$n:String!,$s:[PullRequestState!],$c:String){repository(owner:$o,name:$n){defaultBranchRef{name}
      pullRequests(states:$s,first:100,after:$c,orderBy:{field:UPDATED_AT,direction:DESC}){pageInfo{hasNextPage endCursor}
      nodes{number title state isDraft createdAt updatedAt baseRefName headRefName headRefOid isCrossRepository author{login} assignees(first:10){nodes{login}}}}}}"""
    found, default = [], None
    for states in ("OPEN",), ("MERGED", "CLOSED"):
        cursor = None
        while True:
            cmd = ["gh", "api", "graphql", "-f", "query=" + q, "-f", "o=" + owner, "-f", "n=" + name]
            for st in states: cmd += ["-f", "s[]=" + st]
            r = json.loads(run(cmd + (["-f", "c=" + cursor] if cursor else []), tries=3))["data"]["repository"]
            default, page = (r["defaultBranchRef"] or {}).get("name"), r["pullRequests"]
            found += [p for p in page["nodes"] if states == ("OPEN",) or p["updatedAt"][:10] >= since]
            if not page["pageInfo"]["hasNextPage"] or (states != ("OPEN",) and page["nodes"][-1]["updatedAt"][:10] < since):
                break
            cursor = page["pageInfo"]["endCursor"]
    return default, found


def unmerged_of(repo, since, until, d):
    """Commits that are on a branch or an open pull request but not on the default branch.

    A squash or rebase merge leaves the original commits on the branch, so a branch that is "ahead" is often finished work.
    Those are left out: everything up to the tip of a merged pull request, copies of it, and branches that would change nothing if merged.
    Branches that mostly hold pictures (screenshots for a pull request's description) are marked "media" and not counted either.
    """
    default, prs = pr_heads(repo, since)
    git = lambda *c, given="": subprocess.run(["git", *c], cwd=d, input=given, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    tips = dict(x.split(" ", 1)[::-1] for x in git("for-each-ref", "--format=%(objectname) %(refname:lstrip=3)", "refs/rewind/heads").splitlines())
    tips = {b: oid for b, oid in tips.items() if b != default and not any(fnmatch.fnmatch(b, x) for x in NOT_WORK)}
    present = lambda: {x.split()[0] for x in git("cat-file", "--batch-check", given="\n".join({p["headRefOid"] for p in prs})).splitlines() if " commit " in x}
    here = present()
    # Branches of merged pull requests are usually deleted, but GitHub keeps their commits. They tell us which leftovers are copies of merged work.
    away = [p["number"] for p in prs if p["headRefOid"] not in here and (p["state"] == "OPEN" or p["state"] == "MERGED" and tips and (not PEOPLE or credited(p).lower() in PEOPLE))]
    if away:
        subprocess.run(GIT + ["fetch", "-q", "--no-tags", "--stdin", f"https://github.com/{repo}.git"], cwd=d, capture_output=True, text=True,
                       input="".join(f"+refs/pull/{n}/head:refs/rewind/pulls/{n}\n" for n in away))
        here = present()
    prs = [p for p in prs if p["state"] == "OPEN" or p["headRefOid"] in here]
    starts = sorted(set(tips.values()) | {p["headRefOid"] for p in prs if p["headRefOid"] in here})
    waiting = [{"repo": repo, "number": p["number"], "title": p["title"], "author": credited(p), "draft": p["isDraft"], "created": p["createdAt"],
                "base": p["baseRefName"]} for p in prs if p["state"] == "OPEN"]
    if not starts:
        return [], waiting

    # Two git calls for the whole repo, however many branches it has: the shape of everything off the default branch, and its commits.
    parents = {x[0]: x[1:] for x in map(str.split, git("rev-list", "--parents", "--stdin", given="\n".join(starts + ["^" + DEFAULT]) + "\n").splitlines())}
    rows = {c["sha"]: c for c in log_rows(d, repo, starts + ["^" + DEFAULT], since, until)}

    def reach(oid):
        out, todo = set(), [oid]
        while todo:
            x = todo.pop()
            if x in parents and x not in out:
                out.add(x); todo += parents[x]
        return out

    merged = [p for p in prs if p["state"] == "MERGED"]

    def landed(p, seen=()):  # merged into the default branch, directly or through the branch it was stacked on
        return p["baseRefName"] == default or any(landed(q, (*seen, q["number"])) for q in merged
                                                  if q["number"] not in seen and q["headRefName"] == p["baseRefName"] and not q["isCrossRepository"])

    done = set()
    for p in merged:
        if landed(p) or p["headRefOid"] not in reach(tips.get(p["baseRefName"])):
            done |= reach(p["headRefOid"])
    copies, found = {same(rows[x]) for x in done if x in rows}, []

    def take(oid, hide, **about):
        for sha in reach(oid) - hide:
            if sha in rows and same(rows[sha]) not in copies: found.append({**rows[sha], **about})

    opened = sorted((p for p in prs if p["state"] == "OPEN" and p["headRefOid"] in here), key=lambda p: p["number"])
    closed = [p for p in prs if p["state"] == "CLOSED"]
    seen = set(done)
    for p in opened:  # a stacked pull request only gets the commits the one below it lacks
        take(p["headRefOid"], seen, state="draft" if p["isDraft"] else "open", pr=p["number"], branch=p["headRefName"])
        seen |= reach(p["headRefOid"])
    after_open = set(seen)
    for p in closed: seen |= reach(p["headRefOid"])
    left = {b: oid for b, oid in sorted(tips.items()) if any(x in rows for x in reach(oid) - seen)}
    noop = changes_nothing(d, left.values()) if left else set()
    last = {p["headRefName"]: p for p in sorted(prs, key=lambda p: p["number"]) if not p["isCrossRepository"]}  # each branch's latest pull request
    for b, oid in left.items():
        if last.get(b, {}).get("state") == "CLOSED":  # by name too: a rewritten branch no longer holds the commits its pull request had
            take(oid, seen, state="closed", pr=last[b]["number"], branch=b)
            seen |= reach(oid)
        elif oid not in noop:
            new = [rows[x] for x in reach(oid) - seen if x in rows]
            media = sum(c["binary"] for c in new) * 2 > sum(len(c["files"]) for c in new)
            take(oid, seen, state="media" if media else "branch", pr=None, branch=b)
            seen |= reach(oid)
    for p in closed:
        take(p["headRefOid"], after_open, state="closed", pr=p["number"], branch=p["headRefName"])
        after_open |= reach(p["headRefOid"])
    return found, waiting


def changes_nothing(d, oids):
    """The branches whose merge would leave the default branch as it is: their work got there another way."""
    oids = list(oids)
    tree = run(["git", "rev-parse", DEFAULT + "^{tree}"], cwd=d).strip()
    p = subprocess.run(["git", "merge-tree", "--write-tree", "--allow-unrelated-histories", "--no-messages", "--name-only", "--stdin"], cwd=d, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", input="".join(f"{DEFAULT} {o}\n" for o in oids))
    trees = re.findall(r"(?:^|\0)[01]\0([0-9a-f]{40,64})\0", p.stdout)
    return {o for o, t in zip(oids, trees) if t == tree} if len(trees) == len(oids) else set()


def same(c):
    """A rebased copy has a new SHA but keeps its author date and subject. Not the e-mail: rewriting a repository's history often changes that."""
    return dt.datetime.fromisoformat(c["at"]).timestamp(), c["subject"]


def once(commits):
    """Repos that share history hold the same commits. Keep each one once, in the repo with most of them, and note the others."""
    size, kept = collections.Counter(c["repo"] for c in commits), {}
    for c in sorted(commits, key=lambda c: (-size[c["repo"]], c["repo"])):
        if c["sha"] in kept: kept[c["sha"]].setdefault("alsoIn", []).append(c["repo"])
        else: kept[c["sha"]] = c
    return list(kept.values())


def private_repos(repos):
    out = set()
    for i in range(0, len(repos), 50):
        body = " ".join(f'r{j}:repository(owner:"{r.split("/")[0]}",name:"{r.split("/")[1]}"){{nameWithOwner isPrivate}}' for j, r in enumerate(repos[i:i + 50]))
        for r, v in zip(repos[i:i + 50], json.loads(run(["gh", "api", "graphql", "-f", "query={" + body + "}"], ok=True) or "{}").get("data", {}).values()):
            if v is None or v["isPrivate"]: out.add(r)
    return out


def logins_for(commits):
    """Map each (name, email) to a GitHub login by asking GitHub about one commit of theirs."""
    sample = {}
    for c in commits:
        sample.setdefault((c["repo"], c["name"], c["email"]), c["sha"])
    who, items = {}, list(sample.items())
    for i in range(0, len(items), 60):  # one call covers several repositories
        by_repo = collections.defaultdict(list)
        for j, ((repo, _, _), sha) in enumerate(items[i:i + 60]):
            by_repo[repo].append(f'c{j}:object(oid:"{sha}"){{... on Commit{{author{{user{{login}}}}}}}}')
        body = " ".join(f'r{k}:repository(owner:"{r.split("/")[0]}",name:"{r.split("/")[1]}"){{{" ".join(q)}}}' for k, (r, q) in enumerate(by_repo.items()))
        found = {k: v for part in gql("query{" + body + "}").values() for k, v in (part or {}).items()}
        for j, ((_, n, e), _) in enumerate(items[i:i + 60]):
            u = ((found.get(f"c{j}") or {}).get("author") or {}).get("user")
            if u:
                who[(n, e)] = one(u["login"])
    return who


def prs_of(repo, since, until):
    owner, name = repo.split("/")
    q = """query($o:String!,$n:String!,$c:String){repository(owner:$o,name:$n){pullRequests(first:50,after:$c,orderBy:{field:CREATED_AT,direction:DESC}){
      pageInfo{hasNextPage endCursor} nodes{number title createdAt mergedAt state additions deletions baseRefName author{login __typename} assignees(first:10){nodes{login}}
      reviews(first:100){totalCount nodes{author{login __typename} state submittedAt}}}}}}"""
    prs, revs, cursor = [], [], None
    while True:
        page = gql(q, o=owner, n=name, c=cursor)["repository"]["pullRequests"]
        for p in page["nodes"]:
            if p["createdAt"][:10] > until:
                continue
            if p["createdAt"][:10] < since:
                return prs, revs
            a = p["author"] or {"login": "ghost", "__typename": "User"}
            who = credited(p)
            prs.append({"repo": repo, "number": p["number"], "title": p["title"], "author": who, "bot": a["__typename"] == "Bot" and who == a["login"],
                        **({"openedBy": a["login"]} if who != a["login"] else {}),
                        "created": p["createdAt"], "merged": p["mergedAt"], "state": p["state"], "base": p["baseRefName"],
                        "add": p["additions"], "del": p["deletions"]})
            nodes = p["reviews"]["nodes"]
            if p["reviews"]["totalCount"] > 100:  # more than one page: ask the REST API for all of them
                rest = json.loads(run(["gh", "api", f"repos/{repo}/pulls/{p['number']}/reviews", "--paginate", "--slurp"], ok=True) or "[]")
                nodes = [{"author": {"login": (r["user"] or {}).get("login", "ghost"), "__typename": (r["user"] or {}).get("type", "User")},
                          "state": r["state"], "submittedAt": r.get("submitted_at")} for pg in rest for r in pg]
            for r in nodes:
                ra = r["author"] or {"login": "ghost", "__typename": "User"}
                revs.append({"repo": repo, "pr": p["number"], "prAuthor": who, "reviewer": one(ra["login"]),
                             "bot": ra["__typename"] == "Bot", "state": r["state"], "at": r["submittedAt"]})
        if not page["pageInfo"]["hasNextPage"]:
            return prs, revs
        cursor = page["pageInfo"]["endCursor"]


def top(counter, n=12):
    return [{"key": k, "n": v} for k, v in counter.most_common(n)]


def languages_of(commits, n=12):
    """Lines added per programming language. Prose and data files (Markdown, JSON, YAML) are not in it."""
    t = collections.Counter()
    for c in commits: t.update(c["languages"])
    return top(t, n)


def lines_by_repo(commits, n=30):
    t = collections.defaultdict(lambda: [0, 0])
    for c in commits:
        t[c["repo"]][0] += c["add"]; t[c["repo"]][1] += c["del"]
    return [{"key": k, "added": x, "removed": y} for k, (x, y) in sorted(t.items(), key=lambda kv: -sum(kv[1]))[:n]]


WAITING = ("open", "draft", "branch")


def day_of(c):
    return c["at"][:10]


def unmerged_totals(commits, loose, waiting, since):
    """The work still on its way. Closed pull requests were dropped, not left waiting, so they are listed apart."""
    C, live = collections.Counter, [c for c in loose if c["state"] in WAITING]
    lines = lambda cs: {"commits": len(cs), "added": sum(c["add"] for c in cs), "removed": sum(c["del"] for c in cs)}
    by_pr, by_branch = collections.defaultdict(list), collections.defaultdict(list)
    for c in live:
        (by_pr[(c["repo"], c["pr"])] if c["pr"] else by_branch[(c["repo"], c["branch"])]).append(c)
    now = [w for w in waiting if w["created"][:10] >= since]
    return {**lines(live), "activeDays": len({day_of(c) for c in live}),
            "openPrs": len(now), "draftPrs": sum(1 for w in now if w["draft"]), "olderOpenPrs": len(waiting) - len(now),
            "inPullRequests": sum(1 for c in live if c["pr"]), "onBranchesOnly": sum(1 for c in live if not c["pr"]), "branches": len(by_branch),
            "leftOut": {"closedWithoutMerge": lines([c for c in loose if c["state"] == "closed"]),
                        "pictureBranches": sorted({c["repo"] + ":" + c["branch"] for c in loose if c["state"] == "media"})},
            "byMonth": dict(sorted(C(day_of(c)[:7] for c in live).items())), "byRepo": top(C(c["repo"] for c in live), 30),
            "prs": sorted(({**w, **lines(by_pr[(w["repo"], w["number"])])} for w in waiting), key=lambda w: -w["commits"]),
            "topBranches": sorted(({"repo": r, "branch": b, **lines(cs)} for (r, b), cs in by_branch.items()), key=lambda x: -x["commits"])[:20],
            "bigCommits": [{"repo": c["repo"], "sha": c["sha"][:10], "state": c["state"], "added": c["add"], "removed": c["del"], "subject": c["subject"][:120]}
                           for c in sorted(live, key=lambda c: c["del"] - c["add"]) if c["add"] - c["del"] > 20000],
            "withMerged": {**lines(commits + live), "activeDays": len({day_of(c) for c in commits + live}),
                           "byMonth": dict(sorted(C(day_of(c)[:7] for c in commits + live).items())),
                           "byRepo": top(C(c["repo"] for c in commits + live), 30), "linesByRepo": lines_by_repo(commits + live), "languages": languages_of(commits + live)}}


def card(data, commits, loose, a):
    """What the share slide draws. Private repos are marked so their names stay off the picture unless the person turns them on."""
    live = [c for c in loose if c["state"] in WAITING]
    start, end = dt.date.fromisoformat(a.since), dt.date.fromisoformat(a.until)
    dates = [str(start + dt.timedelta(days=i)) for i in range((end - start).days + 1)]
    hidden = private_repos(sorted({c["repo"] for c in commits + live}))

    mark = lambda r: {"private": True} if r in hidden else {}

    def part(cs):
        n, repos = collections.Counter(day_of(c) for c in cs), collections.Counter(c["repo"] for c in cs)
        return {"commits": len(cs), "added": sum(c["add"] for c in cs), "removed": sum(c["del"] for c in cs), "repoCount": len(repos),
                "days": [n[d] for d in dates],
                "repos": [{"name": r.split("/")[1], "commits": k, **mark(r)} for r, k in repos.most_common(6)],
                "lines": [{"name": x["key"].split("/")[1], "added": x["added"], "removed": x["removed"], **mark(x["key"])} for x in lines_by_repo(cs, 6)],
                "languages": [{"name": x["key"], "added": x["n"]} for x in languages_of(cs, 40)]}
    t = data["totals"]
    out = {"name": (a.person or [o for o in a.org] or [r.split("/")[1] for r in a.repo])[0], "from": a.since, "to": a.until, **part(commits), "prsMerged": t["prsMerged"]}
    if a.unmerged and live:
        out["unmerged"] = {**{k: v for k, v in part(live).items() if k in ("commits", "added", "removed")},
                           "prs": data["unmerged"]["openPrs"], "branches": data["unmerged"]["branches"],
                           "all": {k: v for k, v in part(commits + live).items() if k in ("repoCount", "days", "repos", "lines", "languages")}}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--org", action="append", default=[]); ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--person", action="append", default=[], help="GitHub login; repeat for several")
    ap.add_argument("--email", action="append", default=[], help="an address the --person also commits with but has not linked to GitHub; repeat for several")
    ap.add_argument("--also-login", action="append", default=[], help="another GitHub login of the --person, counted as the same person; repeat for several")
    year = dt.date.today().year
    ap.add_argument("--since", default=f"{year}-01-01"); ap.add_argument("--until", default=str(dt.date.today()))
    ap.add_argument("--out", default="./rewind-data"); ap.add_argument("--skip-prs", action="store_true")
    ap.add_argument("--import", dest="imports", action="append", default=[], metavar="SHA",
                    help="a commit that brought in code written elsewhere: it counts as a commit, its lines do not; repeat for several")
    ap.add_argument("--unmerged", action="store_true", help="also read open pull requests and branches that are not merged yet")
    a = ap.parse_args()
    if not (a.org or a.repo or a.person):
        ap.error("give at least one of --org, --repo, --person")
    if (a.email or a.also_login) and len(a.person) != 1:
        ap.error("--email and --also-login go with exactly one --person")
    ALSO.update({x.lower(): a.person[0] for x in a.also_login})
    os.makedirs(a.out, exist_ok=True)

    repos = list(a.repo)
    for o in a.org:
        repos += org_repos(o, a.since)
    if a.person and not repos:  # a person on their own: every repo they touched
        for p in a.person + a.also_login:
            repos += person_repos(p, a.since, a.until) + org_repos(p, a.since)  # GitHub's list leaves private repos out
    repos = sorted(set(repos))
    bad = [r for r in repos if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", r)]
    if bad:
        ap.error(f"not a GitHub owner/name: {', '.join(bad)}")
    people = {p.lower() for p in a.person}
    PEOPLE.update(people)
    print(f"{len(repos)} repos", file=sys.stderr)

    commits, prs, revs, loose, waiting, skipped = [], [], [], [], [], []

    def read(r):
        try:
            d = clone_of(r, a.out, a.unmerged)
            return (r, log_rows(d, r, [DEFAULT], a.since, a.until), ([], []) if a.skip_prs else prs_of(r, a.since, a.until),
                    unmerged_of(r, a.since, a.until, d) if a.unmerged else ([], []), None)
        except SystemExit as e:
            return r, [], ([], []), ([], []), str(e).split("\n", 1)[-1].strip()[:200]

    with concurrent.futures.ThreadPoolExecutor(6) as pool:  # a few at a time: kind to the disk and to GitHub's rate limit
        for r, c, (p, v), (u, w), why in pool.map(read, repos):
            print("-", r, "skipped" if why else len(c), file=sys.stderr)
            commits += c; prs += p; revs += v; loose += u; waiting += w
            if why: skipped.append({"repo": r, "why": why})
    commits = once(commits)
    seen, fresh = {c["sha"] for c in commits} | {same(c) for c in commits}, []
    for c in sorted(loose, key=lambda c: ["open", "draft", "branch", "media", "closed"].index(c["state"])):
        if c["sha"] not in seen and same(c) not in seen:
            seen |= {c["sha"], same(c)}; fresh.append(c)
    loose = fresh
    for c in commits + loose:
        if any(c["sha"].startswith(x) for x in a.imports):
            c["imported"] = {"add": c["add"], "del": c["del"]}; c["add"] = c["del"] = 0; c["languages"] = {}
    who = logins_for(commits + loose)
    extra = {e.lower() for e in a.email}
    who.update({(c["name"], c["email"]): a.person[0] for c in commits + loose if c["email"].lower() in extra})
    # Work under an address GitHub cannot place would vanish from a personal rewind without a word, so name those authors.
    unlinked = collections.Counter(f'{c["name"]} <{c["email"]}>' for c in commits + loose if (c["name"], c["email"]) not in who and "[bot]" not in c["name"])
    for c in commits + loose:
        c["login"] = who.get((c["name"], c["email"])) or c["name"]
        c["bot"] = c["login"].endswith("[bot]") or "bot" in c["email"].split("@")[0].lower()
    if people:  # keep only the chosen people's work; reviews keep both sides they were part of
        commits = [c for c in commits if c["login"].lower() in people]
        loose = [c for c in loose if c["login"].lower() in people]
        waiting = [w for w in waiting if w["author"].lower() in people]
        prs = [p for p in prs if p["author"].lower() in people]
        revs = [v for v in revs if v["reviewer"].lower() in people or v["prAuthor"].lower() in people]

    for name, rows in (("commits", commits), ("prs", prs), ("reviews", revs)) + ((("unmerged", loose),) if a.unmerged else ()):
        with open(os.path.join(a.out, name + ".jsonl"), "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    C = collections.Counter
    month, hour, wday, day, area, files, subj, per_repo = C(), C(), C(), C(), C(), C(), C(), C()
    ppl = collections.defaultdict(lambda: {"commits": 0, "add": 0, "del": 0, "days": set(), "night": 0, "early": 0, "weekend": 0,
                                           "tests": 0, "areas": C(), "repos": C(), "dayc": C()})
    for c in commits:
        t = dt.datetime.fromisoformat(c["at"])  # the author's own local time
        month[t.strftime("%Y-%m")] += 1; hour[t.hour] += 1; wday[t.strftime("%a")] += 1; day[t.date().isoformat()] += 1
        per_repo[c["repo"]] += 1; subj[c["subject"].strip().lower()] += 1
        m = re.match(r"\w+\(([^)]+)\)", c["subject"]); sc = m.group(1).lower() if m else None
        if sc: area[sc] += 1
        for f in c["files"]: files[c["repo"] + ":" + f] += 1
        if c["bot"]: continue
        p = ppl[c["login"]]
        p["commits"] += 1; p["add"] += c["add"]; p["del"] += c["del"]; p["days"].add(t.date().isoformat()); p["dayc"][t.date().isoformat()] += 1
        p["night"] += t.hour >= 21 or t.hour < 5; p["early"] += 5 <= t.hour < 8; p["weekend"] += t.weekday() >= 5
        p["tests"] += sum(1 for f in c["files"] if re.search(r"(\.|_|/)(test|spec)s?(\.|/)", f)); p["repos"][c["repo"]] += 1
        if sc: p["areas"][sc] += 1
    person = {}
    for k, p in ppl.items():
        best = p["dayc"].most_common(1)[0] if p["dayc"] else ("", 0)
        person[k] = {"commits": p["commits"], "added": p["add"], "removed": p["del"], "net": p["add"] - p["del"], "activeDays": len(p["days"]),
                     "nightCommits": p["night"], "earlyCommits": p["early"], "weekendCommits": p["weekend"], "testFilesTouched": p["tests"],
                     "biggestDay": {"date": best[0], "commits": best[1]}, "topAreas": top(p["areas"], 5), "topRepos": top(p["repos"], 5),
                     "prsOpened": 0, "prsMerged": 0, "approved": 0, "changesRequested": 0, "prsReviewed": 0, "changeRequestsReceived": 0}
    blank = lambda: {"commits": 0, "added": 0, "removed": 0, "net": 0, "prsOpened": 0, "prsMerged": 0, "approved": 0,
                     "changesRequested": 0, "prsReviewed": 0, "changeRequestsReceived": 0}
    hours = []
    for p in prs:
        if p["bot"]: continue
        q = person.setdefault(p["author"], blank()); q["prsOpened"] += 1
        if p["merged"]:
            q["prsMerged"] += 1
            hours.append((dt.datetime.fromisoformat(p["merged"].replace("Z", "+00:00")) - dt.datetime.fromisoformat(p["created"].replace("Z", "+00:00"))).total_seconds() / 3600)
    seen = collections.defaultdict(set)
    for v in revs:
        if v["bot"] or v["reviewer"] == v["prAuthor"] or v["state"] not in ("APPROVED", "CHANGES_REQUESTED"): continue
        q = person.setdefault(v["reviewer"], blank())
        q["approved" if v["state"] == "APPROVED" else "changesRequested"] += 1; seen[v["reviewer"]].add((v["repo"], v["pr"]))
        if v["state"] == "CHANGES_REQUESTED":
            person.setdefault(v["prAuthor"], blank())["changeRequestsReceived"] += 1
    for k, s in seen.items(): person[k]["prsReviewed"] = len(s)

    merged = [p for p in prs if p["merged"]]
    data = {"scope": {"orgs": a.org, "repos": repos, "people": a.person, "alsoLogins": a.also_login, "since": a.since, "until": a.until, "skipped": skipped,
                      "unlinkedAuthors": top(unlinked, 15)},
            "totals": {"commits": len(commits), "activeDays": len(day), "added": sum(c["add"] for c in commits), "removed": sum(c["del"] for c in commits),
                       "prsOpened": len(prs), "prsMerged": len(merged), "medianHoursToMerge": round(statistics.median(hours), 1) if hours else None,
                       "mergedWithinTheHour": sum(1 for h in hours if h <= 1), "botCommits": sum(1 for c in commits if c["bot"]),
                       "reviewsByBots": sum(1 for v in revs if v["bot"])},
            "byMonth": dict(sorted(month.items())), "byHour": [hour[h] for h in range(24)],
            "byWeekday": {d: wday[d] for d in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]},
            "busiestDays": top(day, 5), "byRepo": top(per_repo, 30), "linesByRepo": lines_by_repo(commits), "languages": languages_of(commits), "topAreas": top(area, 15), "mostEditedFiles": top(files, 10),
            "repeatedSubjects": [x for x in top(subj, 15) if x["n"] > 1], "longestSubject": max((c["subject"] for c in commits), key=len, default=""),
            "bigCommits": sorted(({"repo": c["repo"], "sha": c["sha"][:10], "login": c["login"], "added": c["add"], "removed": c["del"], "subject": c["subject"][:120]}
                                  for c in commits if c["add"] - c["del"] > 20000), key=lambda c: c["removed"] - c["added"]),
            "biggestPrs": sorted(({"repo": p["repo"], "number": p["number"], "title": p["title"], "author": p["author"], "added": p["add"], "removed": p["del"]}
                                  for p in merged), key=lambda p: -(p["added"] + p["removed"]))[:8],
            "people": dict(sorted(person.items(), key=lambda kv: -kv[1]["commits"]))}
    if a.unmerged:
        data["unmerged"] = unmerged_totals(commits, loose, waiting, a.since)
    data["card"] = card(data, commits, loose, a)
    with open(os.path.join(a.out, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(json.dumps({"out": a.out, "repos": len(repos), "commits": len(commits), "prs": len(prs), "reviews": len(revs),
                      "unmerged": data["unmerged"]["commits"] if a.unmerged else None, "skipped": skipped}))


if __name__ == "__main__":
    main()
