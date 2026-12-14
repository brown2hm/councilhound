#!/usr/bin/env python3
"""Ask a fixed list of questions against a running API and check the answers.

Sends X-Ask-Test-Token so the questions skip the person check (see
api/app/usage.py); they still cost money and count against the site's daily
budget. Standard library only.

  ASK_TEST_TOKEN=... python3 scripts/ask_check.py city
  ASK_TEST_TOKEN=... python3 scripts/ask_check.py county --api https://<county api host>
  python3 scripts/ask_check.py city --api http://localhost:8000   # local: no token needed

Any question, with follow-ups (each later --ask is sent with the earlier
turns as history, the way the Ask page does; prints answers and sources):

  ASK_TEST_TOKEN=... python3 scripts/ask_check.py city \
      --ask "What happened with Gallery at City Center?" --ask "How did each member vote?"

Each question passes when the answer cites at least one source and contains
every "expect" entry (case-insensitive; a|b means either). Exit code 1 if
any question fails. Add questions in scripts/ask_questions.json.
"""
import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent


def ask(api: str, question: str, token: str | None, timeout: int, history=()) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": "councilhound-ask-check"}
    if token:
        headers["X-Ask-Test-Token"] = token
    req = urllib.request.Request(f"{api.rstrip('/')}/ask/", method="POST", headers=headers,
                                 data=json.dumps({"question": question,
                                                  "history": list(history)}).encode())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def missing(answer: str, expect: list[str]) -> list[str]:
    low = answer.lower()
    return [e for e in expect if not any(alt.strip().lower() in low for alt in e.split("|"))]


# what the Ask page sends back with a follow-up (frontend/app/ask/page.tsx)
HISTORY_TURNS = 4
HISTORY_ANSWER_CHARS = 8000


def conversation(api: str, questions: list[str], token: str | None, timeout: int) -> int:
    history: list[dict] = []
    for q in questions:
        print(f"\nQ: {q}")
        try:
            result = ask(api, q, token, timeout, history[-HISTORY_TURNS:])
        except urllib.error.HTTPError as e:
            print(f"   HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
            return 1
        except Exception as e:  # timeout, connection refused
            print(f"   {e}")
            return 1
        answer = result.get("answer") or ""
        print("A: " + answer.replace("\n", "\n   "))
        for c in result.get("citations", []):
            print(f"   [{c['index']}] {c.get('date') or ''} {c['title']} {c.get('link') or ''}")
        history.append({"question": q, "answer": answer[:HISTORY_ANSWER_CHARS]})
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("site", help="a key in ask_questions.json, e.g. city or county")
    ap.add_argument("--api", help="API base URL; overrides the one in ask_questions.json")
    ap.add_argument("--questions", default=str(HERE / "ask_questions.json"))
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--show", action="store_true", help="print every answer in full")
    ap.add_argument("--ask", action="append", metavar="QUESTION",
                    help="ask this instead of the fixed list; repeat for follow-ups")
    args = ap.parse_args()

    sets = json.loads(pathlib.Path(args.questions).read_text())
    if args.site not in sets:
        sys.exit(f"no question set '{args.site}'; have: {', '.join(sets)}")
    api = args.api or sets[args.site].get("api")
    if not api:
        sys.exit(f"no API URL for '{args.site}': pass --api or set it in {args.questions}")
    token = os.environ.get("ASK_TEST_TOKEN")
    if not token and "localhost" not in api and "127.0.0.1" not in api:
        sys.exit("set ASK_TEST_TOKEN (the same value as the API's secret) to check a deployed site")

    if args.ask:
        return conversation(api, args.ask, token, args.timeout)

    failed = 0
    for item in sets[args.site]["questions"]:
        q = item["q"]
        try:
            result = ask(api, q, token, args.timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            print(f"FAIL  {q}\n      HTTP {e.code}: {body}")
            failed += 1
            if e.code in (403, 429):  # refused: the rest would be refused too
                break
            continue
        except Exception as e:  # timeout, connection refused
            print(f"FAIL  {q}\n      {e}")
            failed += 1
            continue
        answer = result.get("answer") or ""
        problems = [f"missing: {m}" for m in missing(answer, item.get("expect", []))]
        if not result.get("citations"):
            problems.append("no citations")
        print(f"{'FAIL' if problems else 'ok  '}  {q}")
        for p in problems:
            print(f"      {p}")
        if problems or args.show:
            print("      " + answer.replace("\n", "\n      ")[: None if args.show else 600])
        failed += bool(problems)
    print(f"\n{failed} failed" if failed else "\nall passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
