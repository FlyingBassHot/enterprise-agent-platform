"""Read this run's workers once; optionally resume confirmed quota interruptions."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
QUOTA = re.compile(
    r"insufficient[_ ]quota|insufficient balance|quota (?:has been )?exhausted"
    r"|usage limit (?:reached|exceeded)|额度(?:已)?(?:用尽|耗尽|不足)|余额不足",
    re.I,
)


def herdr(*args):
    return subprocess.check_output(["herdr", *args], text=True, timeout=12)


def inspect(worker):
    name = worker["name"]
    live = json.loads(herdr("agent", "get", name))["result"]["agent"]
    if any(live.get(key) != value for key, value in worker.items()):
        return "identity changed", False
    if live.get("agent") != "omp" or Path(live.get("foreground_cwd") or "/").resolve() != ROOT:
        return "different program or repository", False
    title = live.get("terminal_title_stripped", "")
    status = live.get("agent_status", "")
    if status == "working" or re.search(r"[\u2801-\u28ff]", title):
        return "running", False
    if status not in {"done", "idle"} or not live.get("interactive_ready"):
        return status or "unknown", False
    # omp may report idle during a tool call. Only its settled title and a
    # current-screen quota error qualify for a recharge-triggered submission.
    if not title.startswith("π >"):
        return "inspect pane", False
    screen = herdr("agent", "read", name, "--source", "visible", "--lines", "15")
    if QUOTA.search(screen):
        return "quota interruption; verify latest report", True
    return "settled; collect report or inspect pane", False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume", action="append", default=[], metavar="WORKER",
                        help="After recharge, continue a named worker with a visible quota error.")
    args = parser.parse_args()
    if os.environ.get("HERDR_ENV") != "1":
        parser.error("Run in the task's Herdr session.")
    workers = json.loads((HERE / "herdr-run.json").read_text())["workers"]
    if set(args.resume) - {w["name"] for w in workers}:
        parser.error("Unknown worker. See herdr-run.json.")
    for worker in workers:
        name = worker["name"]
        try:
            status, eligible = inspect(worker)
            report = HERE / f"{name}.md"
            print(f"{name}  {worker['pane_id']}  {status}  "
                  f"{report.name if report.exists() else '(no checkpoint)'}", flush=True)
            if eligible and name in args.resume:
                # Never retry an ambiguous delivery. The next supervisor reads
                # the pane and the checkpoint before issuing another command.
                herdr("agent", "prompt", worker["pane_id"],
                      f"额度已恢复。先核对 reports/rag-delivery/{name}.md、派单快照与实际 diff，"
                      "只续做未交付的原任务。完成或受阻就写回证据并结束回合。")
                print("  resume submitted; verify activity before any further submission")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            print(f"{name}  inspection/delivery unconfirmed ({type(exc).__name__}); check pane")


if __name__ == "__main__":
    main()
