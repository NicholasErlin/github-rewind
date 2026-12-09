#!/usr/bin/env python3
"""Collect the numbers for a GitHub rewind. Needs `gh` (logged in) and `git`.

  collect.py --org acme                      every active repo of an org
  collect.py --repo acme/api --repo acme/web a selection of repos
  collect.py --person octocat                one person, wherever they committed
  collect.py --org acme --person octocat     one person inside an org
  Options: --since 2026-01-01 --until 2026-12-31 --out ./rewind-data --keep name1,name2

Writes <out>/data.json (aggregates) and <out>/commits.jsonl, prs.jsonl, reviews.jsonl (raw rows).
Read-only: it clones into <out>/clones and only calls GitHub read APIs.
"""
import argparse, collections, fnmatch, datetime as dt, json, os, re, statistics, subprocess, sys

EXCLUDE = ["*.lock", "*lock.json", "*.lockb", "*lock.yaml", "*.snap", "*.svg", "*.min.*", "*.map",
           "*.gen.ts", "*.csv", "*.json", "generated/*", "**/generated/**", "**/vendor/**", "**/node_modules/**", "**/dist/**"]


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


def run(cmd, cwd=None, ok=False):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode and not ok:
        sys.exit(f"failed: {' '.join(cmd)}\n{p.stderr[:600]}")
    return p.stdout


def gql(query, **v):
    cmd = ["gh", "api", "graphql", "-f", "query=" + query]
    for k, val in v.items():
        if val is not None:
            cmd += ["-F" if isinstance(val, int) else "-f", f"{k}={val}"]
    return json.loads(run(cmd))["data"]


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


def commits_of(repo, since, until, out):
    d = os.path.join(out, "clones", repo.replace("/", "__") + ".git")
    if os.path.isdir(d):
        run(["git", "fetch", "-q", "origin", "+HEAD:refs/heads/_rewind"], cwd=d, ok=True)
    else:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        run(["gh", "repo", "clone", repo, d, "--", "--bare", "--single-branch", "-q"])
        run(["git", "update-ref", "refs/heads/_rewind", "HEAD"], cwd=d, ok=True)
    ref = "refs/heads/_rewind" if run(["git", "rev-parse", "-q", "--verify", "refs/heads/_rewind"], cwd=d, ok=True).strip() else "HEAD"
    # Every commit counts; only the line totals leave out lockfiles, data and generated files.
    log = run(["git", "log", ref, f"--since={since}T00:00:00", f"--until={until}T23:59:59", "--no-merges", "--numstat",
               "--format=@@%H\t%an\t%ae\t%aI\t%s"], cwd=d, ok=True)
    rows, cur = [], None
    for line in log.splitlines():
        if line.startswith("@@"):
            sha, an, ae, at, subj = (line[2:].split("\t", 4) + [""] * 5)[:5]
            cur = {"repo": repo, "sha": sha, "name": an, "email": ae, "at": at, "subject": subj, "add": 0, "del": 0, "files": []}
            rows.append(cur)
        elif cur and "\t" in line:
            a, r, f = line.split("\t", 2)
            f = new_path(f)
            cur["files"].append(f)
            if a.isdigit() and not excluded(f):
                cur["add"] += int(a); cur["del"] += int(r)
    return rows


def logins_for(commits):
    """Map each (name, email) to a GitHub login by asking GitHub about one commit of theirs."""
    sample = {}
    for c in commits:
        sample.setdefault((c["repo"], c["name"], c["email"]), c["sha"])
    by_repo = collections.defaultdict(list)
    for (repo, n, e), sha in sample.items():
        by_repo[repo].append((n, e, sha))
    who = {}
    for repo, items in by_repo.items():
        owner, name = repo.split("/")
        for i in range(0, len(items), 40):
            part = items[i:i + 40]
            body = " ".join(f'c{j}:object(oid:"{sha}"){{... on Commit{{author{{user{{login}}}}}}}}' for j, (_, _, sha) in enumerate(part))
            data = gql(f'query{{repository(owner:"{owner}",name:"{name}"){{{body}}}}}')["repository"]
            for j, (n, e, _) in enumerate(part):
                u = ((data.get(f"c{j}") or {}).get("author") or {}).get("user")
                if u:
                    who[(n, e)] = u["login"]
    return who


def prs_of(repo, since, until):
    owner, name = repo.split("/")
    q = """query($o:String!,$n:String!,$c:String){repository(owner:$o,name:$n){pullRequests(first:50,after:$c,orderBy:{field:CREATED_AT,direction:DESC}){
      pageInfo{hasNextPage endCursor} nodes{number title createdAt mergedAt state additions deletions baseRefName author{login __typename}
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
            prs.append({"repo": repo, "number": p["number"], "title": p["title"], "author": a["login"], "bot": a["__typename"] == "Bot",
                        "created": p["createdAt"], "merged": p["mergedAt"], "state": p["state"], "base": p["baseRefName"],
                        "add": p["additions"], "del": p["deletions"]})
            nodes = p["reviews"]["nodes"]
            if p["reviews"]["totalCount"] > 100:  # more than one page: ask the REST API for all of them
                rest = json.loads(run(["gh", "api", f"repos/{repo}/pulls/{p['number']}/reviews", "--paginate", "--slurp"], ok=True) or "[]")
                nodes = [{"author": {"login": (r["user"] or {}).get("login", "ghost"), "__typename": (r["user"] or {}).get("type", "User")},
                          "state": r["state"], "submittedAt": r.get("submitted_at")} for pg in rest for r in pg]
            for r in nodes:
                ra = r["author"] or {"login": "ghost", "__typename": "User"}
                revs.append({"repo": repo, "pr": p["number"], "prAuthor": a["login"], "reviewer": ra["login"],
                             "bot": ra["__typename"] == "Bot", "state": r["state"], "at": r["submittedAt"]})
        if not page["pageInfo"]["hasNextPage"]:
            return prs, revs
        cursor = page["pageInfo"]["endCursor"]


def top(counter, n=12):
    return [{"key": k, "n": v} for k, v in counter.most_common(n)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--org", action="append", default=[]); ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--person", action="append", default=[], help="GitHub login; repeat for several")
    year = dt.date.today().year
    ap.add_argument("--since", default=f"{year}-01-01"); ap.add_argument("--until", default=str(dt.date.today()))
    ap.add_argument("--out", default="./rewind-data"); ap.add_argument("--skip-prs", action="store_true")
    a = ap.parse_args()
    if not (a.org or a.repo or a.person):
        ap.error("give at least one of --org, --repo, --person")
    os.makedirs(a.out, exist_ok=True)

    repos = list(a.repo)
    for o in a.org:
        repos += org_repos(o, a.since)
    if a.person and not repos:  # a person on their own: every repo they touched
        for p in a.person:
            repos += person_repos(p, a.since, a.until)
    repos = sorted(set(repos))
    bad = [r for r in repos if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", r)]
    if bad:
        ap.error(f"not a GitHub owner/name: {', '.join(bad)}")
    people = {p.lower() for p in a.person}
    print(f"{len(repos)} repos", file=sys.stderr)

    commits, prs, revs, skipped = [], [], [], []
    for r in repos:
        print("·", r, file=sys.stderr)
        try:
            commits += commits_of(r, a.since, a.until, a.out)
            if not a.skip_prs:
                p, v = prs_of(r, a.since, a.until); prs += p; revs += v
        except SystemExit as e:
            skipped.append({"repo": r, "why": str(e)[:200]})
    who = logins_for(commits)
    for c in commits:
        c["login"] = who.get((c["name"], c["email"])) or c["name"]
        c["bot"] = c["login"].endswith("[bot]") or "bot" in c["email"].split("@")[0].lower()
    if people:  # keep only the chosen people's work; reviews keep both sides they were part of
        commits = [c for c in commits if c["login"].lower() in people]
        prs = [p for p in prs if p["author"].lower() in people]
        revs = [v for v in revs if v["reviewer"].lower() in people or v["prAuthor"].lower() in people]

    for name, rows in (("commits", commits), ("prs", prs), ("reviews", revs)):
        with open(os.path.join(a.out, name + ".jsonl"), "w") as f:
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
    data = {"scope": {"orgs": a.org, "repos": repos, "people": a.person, "since": a.since, "until": a.until, "skipped": skipped},
            "totals": {"commits": len(commits), "activeDays": len(day), "added": sum(c["add"] for c in commits), "removed": sum(c["del"] for c in commits),
                       "prsOpened": len(prs), "prsMerged": len(merged), "medianHoursToMerge": round(statistics.median(hours), 1) if hours else None,
                       "mergedWithinTheHour": sum(1 for h in hours if h <= 1), "botCommits": sum(1 for c in commits if c["bot"]),
                       "reviewsByBots": sum(1 for v in revs if v["bot"])},
            "byMonth": dict(sorted(month.items())), "byHour": [hour[h] for h in range(24)],
            "byWeekday": {d: wday[d] for d in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]},
            "busiestDays": top(day, 5), "byRepo": top(per_repo, 30), "topAreas": top(area, 15), "mostEditedFiles": top(files, 10),
            "repeatedSubjects": [x for x in top(subj, 15) if x["n"] > 1], "longestSubject": max((c["subject"] for c in commits), key=len, default=""),
            "bigCommits": sorted(({"repo": c["repo"], "sha": c["sha"][:10], "login": c["login"], "added": c["add"], "removed": c["del"], "subject": c["subject"][:120]}
                                  for c in commits if c["add"] - c["del"] > 20000), key=lambda c: c["removed"] - c["added"]),
            "biggestPrs": sorted(({"repo": p["repo"], "number": p["number"], "title": p["title"], "author": p["author"], "added": p["add"], "removed": p["del"]}
                                  for p in merged), key=lambda p: -(p["added"] + p["removed"]))[:8],
            "people": dict(sorted(person.items(), key=lambda kv: -kv[1]["commits"]))}
    with open(os.path.join(a.out, "data.json"), "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(json.dumps({"out": a.out, "repos": len(repos), "commits": len(commits), "prs": len(prs), "reviews": len(revs), "skipped": skipped}))


if __name__ == "__main__":
    main()
