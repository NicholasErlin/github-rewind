#!/usr/bin/env python3
"""Add up the AI tokens that T3 Code has on record, for a rewind. Reads files on this computer only.

  tokens.py --out tokens.json                      this computer
  tokens.py --out tokens.json --add laptop.json    this computer and another one's tokens.json
  Options: --since 2026-01-01 --until 2026-12-31 --t3 ~/.t3/userdata

T3 Code keeps a record of every model call made by Claude Code, Codex and Antigravity, in T3 or in a
terminal. The result has totals per day and per model. It holds no prompts, file paths or project names.
"""
import argparse, collections as C, datetime as dt, glob, hashlib, json, os, sys

KINDS = ("input", "cached", "cacheWrite", "output")


def calls(root):
    """Every model call once: (provider, model, session, milliseconds, [input, cached, cacheWrite, output])."""
    found = sorted(glob.glob(os.path.join(root, "usage-scan-cache-v*.json")), key=lambda p: int(p.rsplit("-v", 1)[1].split(".")[0]))
    files, best = {}, {}
    if found:
        parts = [open(found[-1], encoding="utf-8").read()]
        if os.path.exists(found[-1] + ".changes"):
            parts += [l for l in open(found[-1] + ".changes", encoding="utf-8") if l.strip()]
        for part in map(json.loads, parts):  # a later part replaces the files it names
            for name, f in part["files"].items():
                files[name] = (f, part["models"], part["sessions"])

    def rows(name):
        f, models, sessions = files[name]
        for r in f["r"]:
            if not isinstance(r[0], str):
                yield r, models[r[1]], sessions[r[2]]
            elif r[0] in files:  # [file, start, count]: the same calls as in that file
                yield from list(rows(r[0]))[r[1]:r[1] + r[2]]

    for name, (f, _, _) in files.items():
        for r, model, session in rows(name):
            key = (f["p"], r[8] or (name, r[0], *r[3:7]))
            n = [x or 0 for x in r[3:7]]
            if key not in best or sum(n) > sum(best[key][4]):  # a streamed answer is logged more than once
                best[key] = (f["p"], model, session, r[0], n)
    path = os.path.join(root, "usage-antigravity-cache-v1.json")
    if os.path.exists(path):
        d = json.load(open(path, encoding="utf-8"))
        for db in d["databases"].values():
            for r in db["c"]:
                best[("antigravity", tuple(sorted(r[12] or [r[8]])))] = ("antigravity", d["strings"][r[1]], d["strings"][r[2]], r[0], [x or 0 for x in r[3:7]])
    return best.values()


def check(d):
    return hashlib.sha1(json.dumps({k: d[k] for k in ("days", "models", "sessions", "sample")}, sort_keys=True).encode()).hexdigest()[:12]


def main():
    today = dt.date.today()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=f"{today.year}-01-01")
    ap.add_argument("--until", default=str(today))
    ap.add_argument("--t3", default="~/.t3/userdata", help="T3 Code's data folder")
    ap.add_argument("--add", action="append", default=[], metavar="FILE", help="tokens.json from another computer")
    ap.add_argument("--out", default="tokens.json")
    a = ap.parse_args()

    days, models, sessions = C.defaultdict(lambda: C.defaultdict(lambda: [0] * 5)), C.defaultdict(lambda: [0] * 5), set()
    for provider, model, session, at, n in calls(os.path.expanduser(a.t3)):
        day = dt.datetime.fromtimestamp(at / 1000).strftime("%Y-%m-%d")
        if a.since <= day <= a.until:
            sessions.add(session)
            for t in (days[day][provider], models[model]):
                for i, x in enumerate(n + [1]):
                    t[i] += x
    if not days and not a.add:
        sys.exit(f"T3 Code has no token record in {a.t3} for {a.since} to {a.until}.")
    mark = sorted(h for h in (hashlib.sha1(s.encode()).hexdigest()[:8] for s in sessions) if h[0] == "0")
    out = {"computers": 1, "days": {d: dict(p) for d, p in sorted(days.items())}, "models": dict(sorted(models.items())), "sessions": len(sessions), "sample": mark}
    for path in a.add:
        o = json.load(open(path, encoding="utf-8"))
        if check(o) != o["check"]:
            sys.exit(f"{path} was changed or cut short: its check does not match.")
        both = set(out["sample"]) & set(o["sample"])
        if both:  # one session in sixteen is in the sample
            print(f"warning: {path} shares sessions with the others (about {16 * len(both)}). They are counted twice.", file=sys.stderr)
        for d, by in o["days"].items():
            for p, n in by.items():
                t = out["days"].setdefault(d, {}).get(p, [0] * 5)
                out["days"][d][p] = [x + y for x, y in zip(t, n)]
        for m, n in o["models"].items():
            out["models"][m] = [x + y for x, y in zip(out["models"].get(m, [0] * 5), n)]
        out["computers"] += o["computers"]
        out["sessions"] += o["sessions"]
        out["sample"] = sorted(set(out["sample"]) | set(o["sample"]))
    out["days"] = dict(sorted(out["days"].items()))
    out["check"] = check(out)
    every = [n for by in out["days"].values() for n in by.values()]
    assert sum(n[4] for n in every) == sum(n[4] for n in out["models"].values())
    # `card` goes into the share card as `tokens`
    out["card"] = {"total": sum(sum(n[:4]) for n in every), "cached": sum(n[1] for n in every), "output": sum(n[3] for n in every), "from": min(out["days"]), "to": max(out["days"])}
    json.dump(out, open(a.out, "w", encoding="utf-8"), separators=(",", ":"))
    print(json.dumps({"out": a.out, "computers": out["computers"], "sessions": out["sessions"], **out["card"], **{k: sum(n[i] for n in every) for i, k in enumerate(KINDS)}}))


if __name__ == "__main__":
    main()
