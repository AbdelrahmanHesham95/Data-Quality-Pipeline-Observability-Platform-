"""Does the README alone get a new person started? Checks the README and the docs against the project.

It reads text files only, needs only Python 3 and no Docker. Run it on your computer, in the project folder:

    python3 scripts/check_project_docs.py

 1. the README names the three databases and has the sections a newcomer needs
 2. every command in the README, and in the demo script, names a script that exists
 3. every file and folder the README and the docs point to exists
 4. the start-up commands are in a workable order: settings, build, start, seed, prove
 5. .env.example holds every setting that the compose files need, and the Oracle passwords follow Oracle's rule
 6. the libraries for all three databases are in the requirements
 7. the architecture page has its diagram, and the demo script has the real numbers
 8. .gitignore keeps .env and the output folder out of Git
"""
import os
import re
import sys

results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {label}" + (f"\n       {detail}" if detail and not ok else ""))


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


if not os.path.exists("docker-compose.yml"):
    sys.exit("Run this in the project folder (the one that holds docker-compose.yml): cd ~/dq-platform")

readme, arch, demo = read("README.md"), read("docs/architecture.md"), read("docs/demo_script.md")

# ---- 1. the README
check("the README exists and names SQL Server, PostgreSQL and Oracle", all(n in readme for n in ("SQL Server", "PostgreSQL", "Oracle")))
sections = ["What you need", "Start it the first time", "Use the web page", "What is where", "Command line", "The tests"]
missing = [s for s in sections if f"## {s}" not in readme]
check("the README has the sections a newcomer needs", not missing, ", ".join(missing))

# ---- 2. the commands
named = sorted(set(re.findall(r"python3? -m scripts\.(\w+)", readme + demo)))
absent = [n for n in named if not os.path.exists(f"scripts/{n}.py")]
check(f"every command in the README and the demo script names a script that exists ({len(named)} scripts)", not absent, ", ".join(absent))

# ---- 3. the files
paths = set(re.findall(r"\]\(((?:docs|scripts|src)/[^)#\s]+)\)", readme + arch + demo))
paths |= set(re.findall(r"`((?:src|scripts|docs|mssql)/[A-Za-z0-9_./-]+)`", readme + arch + demo))
lost = sorted(p for p in paths if not os.path.exists(p.rstrip("/")) and "*" not in p and "<" not in p)
check(f"every file and folder the README and the docs point to exists ({len(paths)} paths)", not lost, ", ".join(lost))

# ---- 4. the order
start = readme.split("## Start it the first time")[-1].split("```")[1] if "## Start it the first time" in readme else ""
steps = [("cp .env.example .env", 0), ("docker compose build app", 1), (r"docker compose up -d(?! --wait)", 2),
         ("seed_mssql", 3), ("seed_postgres", 3), ("seed_oracle", 3), ("checkpoint7", 4)]
where = [(re.search(pattern, start), rank) for pattern, rank in steps]
found = all(m for m, _ in where)
in_order = found and all(max(m.start() for m, r in where if r == k) < min(m.start() for m, r in where if r == k + 1)
                         for k in range(4))
check("the start-up commands are all there, in order: settings, build, start, seed, prove", in_order)

# ---- 5. the settings
needed = set()
for name in ("docker-compose.yml", "docker-compose.override.yml"):
    needed |= set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)\}", read(name)))          # ${NAME} without a default
example = dict(re.findall(r"^([A-Z_][A-Z0-9_]*)=(.*)$", read(".env.example"), re.M))
absent = sorted(n for n in needed if not example.get(n))
check(f"the compose files need {len(needed)} settings and .env.example holds every one, none empty", needed and not absent, ", ".join(absent))
odd = [n for n in ("ORACLE_READER_PASSWORD", "ORACLE_WRITER_PASSWORD") if not re.fullmatch(r"[A-Za-z0-9_#$]+", example.get(n, ""))]
check("the Oracle reader and writer passwords in .env.example use only letters, digits and _ # $", not odd, ", ".join(odd))

# ---- 6. the libraries
reqs = read("app/requirements.txt").lower()
check("the requirements hold the driver of every database (pyodbc, psycopg2, oracledb)",
      all(lib in reqs for lib in ("pyodbc", "psycopg2", "oracledb")))

# ---- 7. the docs
check("the architecture page has its diagram", "```mermaid" in arch and "flowchart" in arch)
check("the demo script has the real numbers (7 tables, 15 defects, 444 bad rows)",
      all(t in demo for t in ("7 tables", "15 planted defects", "444")))

# ---- 8. Git
ignored = read(".gitignore").split()
check(".gitignore keeps .env and the output folder out of Git", ".env" in ignored and "output/" in ignored)

print(f"\n{sum(results)} of {len(results)} passed")
print("PROJECT DOCS OK" if all(results) else "PROJECT DOCS FAILED")
sys.exit(0 if all(results) else 1)
