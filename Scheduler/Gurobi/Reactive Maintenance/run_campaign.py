r"""
Dataset generation: one campaign, fully automatic
--------------------------------------------------
STRATEGY = "reactive" : reactive maintenance, as done by hand in a factory:
                        a machine that made at least one bad hole in round N
                        gets a maintenance block at the start of round N+1.
STRATEGY = "run_to_failure" : no maintenance at all; the tools wear up to 1.0,
                        so bad holes appear at every tolerance (tight, medium, loose).
No prediction, no machine-job combinations.

For every round N = 1 ... N_ROUNDS:
  1. flags.csv  (Round, Machine, Maintenance)
       reactive       : from Round<N-1>.xlsx (round 1: no maintenance)
       run_to_failure : always no maintenance
  2. Scheduler: jobshop_gurobi_maint.py (reads flags.csv, block at the start)
  3. schedule.txt into the Plant Sim data folder (same format as the dashboard)
  4. Plant Simulation by remote control: Reset, Start, wait until the round ends
  5. Copy everything of this round into the campaign folder, one line in the log

Campaign folder (in CAMPAIGN_ROOT), nothing is overwritten by the next campaign:
  Campaign_Reactive_<date>_<time>\  or  Campaign_RunToFailure_<date>_<time>\
     Rounds\        Round01.xlsx ...
     Flags\         flags_R01.csv ...
     Schedules\     R1_Schedule.csv, R1_console.txt ...
     MachineState\  MachineState_R01.txt ...   (machine state after each round, for resuming)
     campaign_log.csv
     settings.txt

Resume after an interruption: set RESUME to the campaign folder name and run again.

Before running: close Plant Simulation.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import win32com.client

# ----------------------------------------------------------------------
# SETTINGS
# ----------------------------------------------------------------------
STRATEGY = "reactive"             # "reactive" or "run_to_failure"
N_ROUNDS = 10                     # rounds in this campaign
# maintenance duration (30 min) and placement (start of the round) are set in jobshop_gurobi_maint.py
FRESH_START = False                # True: new machines (new random wear rates) in round 1
RESUME = None                     # e.g. "Campaign_Reactive_2026-12-06_1400" to continue that campaign

# Plant Simulation
MODEL = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\FT06 Base Model\FT06 Tol V1.spp"
FRAME = ".Models.Model"
PLANT_DATA = Path(r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\Data\FT06")
ROUND_TIMEOUT_S = 600             # stop if one round takes longer than this

# Scheduler
SCHED_FOLDER = Path(r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler")
SCHED_SCRIPT = "jobshop_gurobi_maint.py"
FLAGS_FILE = SCHED_FOLDER / "FT06 DataSet" / "flags.csv"          # read by jobshop_gurobi_maint.py
SCHED_OUTPUT = SCHED_FOLDER / "output"                            # it writes ft06_vdata_R<N>_schedule.csv here

# Where the campaign folders go
CAMPAIGN_ROOT = Path(r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\Data\Data To ML")

SCHEDULE_HEADER = ["Job", "Operation", "Machine", "Duration", "Start", "Order"]
LOG_HEADER = ["round", "time", "maintained", "makespan_plan", "makespan_sim",
              "bad_holes", "scrapped_parts", "bad_holes_per_machine"]


# ----------------------------------------------------------------------
# 1. REACTIVE RULE: flags.csv for round N from Round<N-1>.xlsx
# ----------------------------------------------------------------------
def bad_holes_per_machine(round_file: Path) -> dict:
    parts = pd.read_excel(round_file, sheet_name="Parts")
    return {k: int(parts[(parts["Machine"] == f"M{k}") & (parts["Bad"] == True)].shape[0])
            for k in range(1, 7)}


def write_flags(n: int, flagged: list, camp: Path) -> None:
    """flags.csv: Maintenance = 1 for every flagged machine."""
    rows = [[n, k, int(k in flagged)] for k in range(1, 7)]
    with open(FLAGS_FILE, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Round", "Machine", "Maintenance"])
        w.writerows(rows)
    shutil.copy(FLAGS_FILE, camp / "Flags" / f"flags_R{n:02d}.csv")


# ----------------------------------------------------------------------
# 2. SCHEDULER (jobshop_gurobi_maint.py reads flags.csv)
# ----------------------------------------------------------------------
def run_scheduler(n: int, sched_dir: Path) -> Path:
    """Runs jobshop_gurobi_maint.py. Returns the schedule (copied as R<N>_Schedule.csv)."""
    p = subprocess.run([sys.executable, SCHED_SCRIPT], cwd=SCHED_FOLDER, capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    (sched_dir / f"R{n}_console.txt").write_text((p.stdout or "") + (p.stderr or ""), encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError(f"Scheduler failed in round {n}, see R{n}_console.txt")
    made = SCHED_OUTPUT / f"ft06_vdata_R{n}_schedule.csv"
    if not made.exists():
        raise RuntimeError(f"Scheduler did not write {made.name}, see R{n}_console.txt")
    target = sched_dir / f"R{n}_Schedule.csv"
    shutil.copy(made, target)
    return target


# ----------------------------------------------------------------------
# 3. schedule.txt for Plant Simulation (same format as the dashboard's Send)
# ----------------------------------------------------------------------
def write_schedule_txt(schedule_csv: Path) -> None:
    df = pd.read_csv(schedule_csv).sort_values(["machine", "order"])
    lines = ["\t".join(SCHEDULE_HEADER)]
    for _, r in df.iterrows():
        lines.append("\t".join(str(int(r[c])) for c in
                               ["job", "operation", "machine", "duration", "start", "order"]))
    (PLANT_DATA / "schedule.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_control(value: int) -> None:
    (PLANT_DATA / "control.txt").write_text(f"Reset Data\n{value}\n")


# ----------------------------------------------------------------------
# 4. PLANT SIMULATION
# ----------------------------------------------------------------------
def open_plant_sim():
    ps = win32com.client.Dispatch("Tecnomatix.PlantSimulation.RemoteControl")
    ps.SetVisible(True)
    try:
        ps.SetTrustModels(True)
    except Exception:
        pass
    ps.LoadModel(MODEL)
    return ps


def run_round(ps, n: int) -> Path:
    """Reset + Start, wait for the end. Returns the new Round<N>.xlsx."""
    f = PLANT_DATA / "Rounds" / f"Round{n:02d}.xlsx"
    before = f.stat().st_mtime if f.exists() else 0
    ev = FRAME + ".EventController"
    ps.ResetSimulation(ev)
    ps.StartSimulation(ev)
    t0 = time.time()
    while ps.IsSimulationRunning():
        if time.time() - t0 > ROUND_TIMEOUT_S:
            ps.StopSimulation()
            raise RuntimeError(f"Round {n} did not finish within {ROUND_TIMEOUT_S} s")
        time.sleep(0.5)
    for _ in range(30):                                       # wait until EndSim has written the file
        if f.exists() and f.stat().st_mtime > before:
            time.sleep(1)
            return f
        time.sleep(1)
    raise RuntimeError(f"Round{n:02d}.xlsx was not written. Does Plant Sim's round number match?")


# ----------------------------------------------------------------------
# 5. LOG LINE FOR ONE ROUND
# ----------------------------------------------------------------------
def round_results(round_file: Path):
    parts = pd.read_excel(round_file, sheet_name="Parts")
    state = pd.read_excel(round_file, sheet_name="MachineState")
    bad = parts[parts["Bad"] == True]
    return {"round_in_file": int(state["roundNo"].iloc[0]),
            "makespan_sim": round(float(parts["End Time"].max()) / 60, 1),
            "bad_holes": len(bad),
            "scrapped_parts": bad["Job"].nunique()}


# ----------------------------------------------------------------------
# RUN
# ----------------------------------------------------------------------
def main():
    # campaign folder
    if RESUME:
        camp = CAMPAIGN_ROOT / RESUME
        if not camp.exists():
            raise SystemExit(f"Campaign folder not found: {camp}")
        done = len(list((camp / "Rounds").glob("Round*.xlsx")))
        start_round = done + 1
        if done:                                              # put the machines back as after the last round
            shutil.copy(camp / "MachineState" / f"MachineState_R{done:02d}.txt", PLANT_DATA / "MachineState.txt")
            write_control(0)
        print(f"Resuming {camp.name} at round {start_round}")
    else:
        if STRATEGY not in ("reactive", "run_to_failure"):
            raise SystemExit(f'STRATEGY must be "reactive" or "run_to_failure", not "{STRATEGY}"')
        prefix = "Reactive" if STRATEGY == "reactive" else "RunToFailure"
        camp = CAMPAIGN_ROOT / f"Campaign_{prefix}_{datetime.now():%Y-%m-%d_%H%M}"
        for sub in ("Rounds", "Flags", "Schedules", "MachineState"):
            (camp / sub).mkdir(parents=True, exist_ok=True)
        (camp / "settings.txt").write_text(
            f"strategy: {STRATEGY}\nstarted: {datetime.now():%Y-%m-%d %H:%M}\n"
            f"rounds: {N_ROUNDS}\nfresh start: {FRESH_START}\nmodel: {MODEL}\n"
            + ("rule: machine with >= 1 bad hole in round N -> maintenance at the start of round N+1\n"
               if STRATEGY == "reactive" else "rule: no maintenance (run to failure)\n")
            + f"scheduler: {SCHED_SCRIPT} (duration and placement set there)\n")
        with open(camp / "campaign_log.csv", "w", newline="") as f:
            csv.writer(f).writerow(LOG_HEADER)
        write_control(1 if FRESH_START else 0)
        start_round = 1
        print(f"New campaign: {camp}")

    ps = open_plant_sim()
    print("Plant Simulation ready.\n")
    try:
        for n in range(start_round, N_ROUNDS + 1):
            t0 = time.time()

            # 1. flags: machines with a bad hole last round (reactive), none (run to failure)
            if n == 1 or STRATEGY == "run_to_failure":
                flagged = []
            else:
                bad = bad_holes_per_machine(camp / "Rounds" / f"Round{n - 1:02d}.xlsx")
                flagged = [k for k, b_ in bad.items() if b_ > 0]
            write_flags(n, flagged, camp)

            # 2. scheduler
            sched = run_scheduler(n, camp / "Schedules")
            df = pd.read_csv(sched)
            makespan_plan = int((df["start"] + df["duration"]).max())

            # 3. send
            write_schedule_txt(sched)

            # 4. simulate
            round_file = run_round(ps, n)

            # 5. collect
            shutil.copy(round_file, camp / "Rounds" / round_file.name)
            shutil.copy(PLANT_DATA / "MachineState.txt", camp / "MachineState" / f"MachineState_R{n:02d}.txt")
            res = round_results(round_file)
            if res["round_in_file"] != n:
                raise RuntimeError(f"Plant Sim ran round {res['round_in_file']}, expected {n}")
            per_machine = bad_holes_per_machine(round_file)
            row = [n, datetime.now().strftime("%H:%M:%S"), " ".join(f"M{k}" for k in flagged) or "-",
                   makespan_plan, res["makespan_sim"], res["bad_holes"], res["scrapped_parts"],
                   " ".join(f"M{k}:{v}" for k, v in per_machine.items() if v) or "-"]
            with open(camp / "campaign_log.csv", "a", newline="") as f:
                csv.writer(f).writerow(row)
            print(f"Round {n:>3}: maintained {row[2]:<12} makespan {makespan_plan}/{res['makespan_sim']:g}, "
                  f"bad holes {res['bad_holes']} ({row[7]})   ({time.time() - t0:.0f} s)")
    finally:
        try:
            ps.CloseModel()
        except Exception:
            pass
        try:
            ps.Quit()
        except Exception:
            pass
    print(f"\nDone. Campaign saved in {camp}")


if __name__ == "__main__":
    main()
