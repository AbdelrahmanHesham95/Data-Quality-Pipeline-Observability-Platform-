"""Phase 8: bring the README, the architecture page and the demo script up to date with the dashboard.

Usage: python3 scripts/patch_phase8_docs.py       (from ~/dq-platform, on your computer; it needs only Python 3, no Docker)

It changes three text files that already exist. For each file it replaces a few exact pieces of text,
then checks the result against a fingerprint. Run it twice and the second run changes nothing ("already done").
"""
import hashlib
import sys

EDITS = {
    "README.md": [
        ("The sidebar has six pages. Work through them in order the first time.",
         "The sidebar has seven pages. Work through them in order the first time."),
        ("6. **Analytics.** A quality score from 0 to 100 for every table, worked out from a saved run.\n",
         "6. **Analytics.** A quality score from 0 to 100 for every table, worked out from a saved run.\n"
         "7. **Dashboard.** The score of every table, the checks that keep failing and how they move from week to week, read from\n"
         "   the runs you saved. For a first look, fill it with a demo history: `python -m scripts.seed_demo_history`.\n"),
        ("| `src/jobs`, `src/analytics` | Saved jobs and the quality score |",
         "| `src/jobs`, `src/analytics` | Saved jobs, the quality score, and the history behind the dashboard |"),
        ("docker compose exec app python -m scripts.check_databases            # the same checks on all three databases, compared\n",
         "docker compose exec app python -m scripts.check_databases            # the same checks on all three databases, compared\n"
         "docker compose exec app python -m scripts.seed_demo_history          # eight weekly demo runs, so the dashboard has a trend\n"),
        ("Scheduling with Airflow, alerts and dashboards are planned for a later version. Airflow runs, but no job is\n"
         "scheduled in it yet.",
         "Scheduling with Airflow and alert emails are planned for a later version. Airflow runs, but no job is\n"
         "scheduled in it yet. The dashboard is page 7 of this tool; a Grafana dashboard is not part of this version."),
    ],
    "docs/architecture.md": [
        ('    SCORE["Quality score per table"]\n',
         '    SCORE["Quality score per table"]\n'
         '    DASH["Dashboard numbers: the history of saved runs"]\n'),
        ("  SCORE --> UI\n",
         "  SCORE --> UI\n  CHK --> DASH\n  OPS --> DASH\n  DASH --> UI\n"),
        ("7. **Score.** Analytics reads a saved run and scores each table by the weight of the checks that passed.\n",
         "7. **Score.** Analytics reads a saved run and scores each table by the weight of the checks that passed.\n"
         "8. **Watch.** The dashboard (page 7) reads the saved runs of one job with `src/analytics/history.py` and shows the score,\n"
         "   the failing checks and how both move over time. It never runs a check itself.\n"),
    ],
    "docs/demo_script.md": [
        ("# Demo script (about ten minutes)", "# Demo script (about twelve minutes)"),
        ("## 7. The same on another database (1 minute)",
         "## 7. The dashboard (2 minutes)\n\n"
         "Before the demo, run `docker compose exec app python -m scripts.seed_demo_history` once. Open **7. Dashboard** and choose the job\n"
         "`bankdemo_demo_history`. Say: the newest run is the real one (15 failed checks, 444 failing rows); the seven weeks before it\n"
         "are made up for the demo, which is why the job has a name of its own. Point at the chart of failing rows going down, at the\n"
         "tables with their scores, and at the list of checks at the bottom: it says which ones are fixed, better or still the same.\n\n"
         "## 8. The same on another database (1 minute)"),
    ],
}

EXPECTED = {
    "README.md": "9b06a79fb8e06c86ff2a9c91d849a97a",
    "docs/architecture.md": "09bdd3877b3169a4e8d7758da3a3b174",
    "docs/demo_script.md": "ddd107839d73544abe2fd449ee87d2ea",
}


def main() -> int:
    problems = 0
    for path, pairs in EDITS.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        changed = False
        for old, new in pairs:
            if new in text:
                continue                                  # this piece is already done
            if text.count(old) != 1:
                print(f"PROBLEM {path}: the text to replace is not there exactly once:\n{old[:90]}...")
                problems += 1
                break
            text = text.replace(old, new)
            changed = True
        else:
            if changed:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            fingerprint = hashlib.md5(text.encode("utf-8")).hexdigest()
            state = "OK" if fingerprint == EXPECTED[path] else f"DIFFERENT (fingerprint {fingerprint})"
            print(f"{'changed' if changed else 'already done':<13} {path}  {state}")
            problems += state != "OK"
    print("\nPATCH OK" if not problems else "\nPATCH FAILED: a file with a PROBLEM or DIFFERENT line needs a look. Send me this output")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
