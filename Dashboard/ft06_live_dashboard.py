"""
FT06 Dashboard
--------------
Browser dashboard for the Plant Simulation FT06 model. Three pages (sidebar):

1. Scheduler
   "Run scheduler" starts jobshop_gurobi_combo.py as a separate program with
   the scheduler's own Python (SCHED_PYTHON, where Gurobi is installed), with
   the prediction file (ml_R<N>.csv) and maintenance duration chosen on the page.
   The page then shows the scheduler's files in SCHED_OUTPUT:
       R<N>_Summary.json  - prediction matrix, makespan, maintenance and reasons
       R<N>_Plan.csv      - the schedule (makespan-first: maintenance where it delays the jobs least)
   with the prediction (machine x job), the risky operations, the schedule
   (Gantt chart) and its automatic checks:
   every operation on one of its allowed machines (INSTANCE_FILE) with that
   machine's duration, no overlaps, job order, maintenance rows (job 0,
   operation 0), and no predicted-bad operation before its machine's maintenance.
   "Send schedule to Plant Simulation" (only if all checks pass) writes
   schedule.txt into the data folder (tab-separated, read by Init) and saves
   the sent schedule as R<N>_Schedule.csv.
   The dashboard itself needs no Gurobi.

2. Live monitor
   Plant Simulation writes two small files every simulated minute
   (from the method LogSensors):
       live_machines.txt - one row per machine: clock, machine, busy, Tmeas,
                           load, vib, sound, wnow, nGood, nBad, nextJob, nextOp,
                           roundNo, rate, runTime, idleTime, maintTime
                           (nextJob = -1: queue empty, 0: next is maintenance)
       live_jobs.txt     - one row per job: clock, job, status, machine, op
       live_sensor_M1.txt ... live_sensor_M6.txt
                         - the whole SensorLog_Mi table of this round so far
                           (time in s, busy, Tmeas, load, vib, sound, Tnow, wnow);
                           used for the sensor history chart
   The page reads both files every second and redraws.

3. History
   Bad holes, scrap parts and maintenance of the current campaign, round by
   round. Finished rounds come from Rounds/RoundNN.xlsx (sheets Parts and
   Maintenance); the round in progress comes live from live_parts.txt and
   live_maint.txt (written by Plant Simulation in OnExit / EndMaintenance).
   Files from an earlier campaign are ignored: only files written after the
   campaign started (control.txt is rewritten by Init at a fresh start) count.

Sidebar (all pages): "Reset data" writes control.txt = 1, so the next run in
Plant Simulation starts with new machines (round 1). Init sets it back to 0.
   Run Plant Simulation slowed down (for example 10x real time) to watch it.

Start with:   streamlit run ft06_live_dashboard.py
Needs:        pip install streamlit pandas plotly openpyxl
"""

import json
import os
import re
import socket
import subprocess
import threading
import time
from datetime import datetime
from multiprocessing.connection import Client
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# ----------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------
DEFAULT_FOLDER = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\Data\FT06"
# Instance the schedules are checked against (Hurink / fjsp format): which
# machines each operation may use, and for how long. vdata also accepts every
# sdata (classic ft06) assignment. If the file is not found, the built-in
# classic ft06 below is used instead.
INSTANCE_FILE = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler\FT06 DataSet\ft06_vdata.txt"
# Scheduler page. The scheduler runs with ITS OWN Python, where Gurobi is installed.
SCHED_FOLDER = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler"
SCHED_PYTHON = SCHED_FOLDER + r"\.venv\Scripts\python.exe"
SCHED_SCRIPT = "jobshop_gurobi_combo.py"
PRED_FOLDER = SCHED_FOLDER + r"\FT06 DataSet\Machine Learning Output"   # ml_R<N>.csv from the ML
# Folder where the scheduler writes R<N>_Plan.csv, R<N>_Summary.json
# and where the Scheduler page saves the sent schedule as R<N>_Schedule.csv
SCHED_OUTPUT = SCHED_FOLDER + r"\output"
REFRESH_S = 1.0          # live monitor: how often the files are re-read, in seconds

# Plant Simulation control (sidebar). plantsim_control.py runs with the Scheduler's
# Python (SCHED_PYTHON has pywin32); the dashboard only sends it commands.
PLANTSIM_MODEL = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\FT06 Base Model\FT06 Tol V1.spp"
PLANTSIM_FRAME = ".Models.Model"
PLANTSIM_HELPER = Path(__file__).with_name("plantsim_control.py")
PLANTSIM_PORT = 6017                       # same as in plantsim_control.py
PLANTSIM_KEY = b"ft06-dashboard"

MACHINE_COLS = ["clock", "machine", "busy", "Tmeas", "load", "vib",
                "sound", "wnow", "nGood", "nBad", "nextJob", "nextOp",
                "roundNo", "rate", "runTime", "idleTime", "maintTime"]
JOB_COLS = ["clock", "job", "status", "machine", "op"]
NUMERIC_MACHINE_COLS = ["clock", "busy", "Tmeas", "load", "vib",
                        "sound", "wnow", "nGood", "nBad", "nextJob", "nextOp",
                        "roundNo", "rate", "runTime", "idleTime", "maintTime"]

JOB_COLOURS = {          # job card colour per status
    "drilling": "#2e7d32",   # green
    "waiting":  "#f9a825",   # amber
    "good":     "#1565c0",   # blue
    "scrap":    "#c62828",   # red
}
MACHINE_STATE = {        # busy value -> (label, colour)
    0: ("Idle", "#607d8b"),
    1: ("Drilling", "#2e7d32"),
    2: ("Maintenance", "#c62828"),
}
LINE_COLOURS = ["#e53935", "#1e88e5", "#43a047", "#fdd835", "#8e24aa", "#fb8c00"]
MAINT_COLOUR = "#9e9e9e"

# ft06 instance: for each job, the (machine, duration) of operations 1..6.
# Machines numbered 1..6 (the ft06 file numbers them 0..5).
FT06 = {
    1: [(3, 1), (1, 3), (2, 6), (4, 7), (6, 3), (5, 6)],
    2: [(2, 8), (3, 5), (5, 10), (6, 10), (1, 10), (4, 4)],
    3: [(3, 5), (4, 4), (6, 8), (1, 9), (2, 1), (5, 7)],
    4: [(2, 5), (1, 5), (3, 5), (4, 3), (5, 8), (6, 9)],
    5: [(3, 9), (2, 3), (5, 5), (6, 4), (1, 3), (4, 1)],
    6: [(2, 3), (4, 3), (6, 9), (1, 10), (5, 4), (3, 1)],
}
SCHEDULE_COLS = ["job", "operation", "machine", "duration", "start", "order"]
SCHEDULE_HEADER = ["Job", "Operation", "Machine", "Duration", "Start", "Order"]

# ----------------------------------------------------------------------
# Page setup and sidebar
# ----------------------------------------------------------------------
st.set_page_config(page_title="FT06 Dashboard", layout="wide")

st.sidebar.header("FT06 Dashboard")
page = st.sidebar.radio("Page", ["Scheduler", "Live monitor", "History"])
folder = Path(st.sidebar.text_input("Data folder", DEFAULT_FOLDER))


# ----------------------------------------------------------------------
# Reset data (control.txt): 1 = next run starts fresh, 0 = next run continues
# ----------------------------------------------------------------------
def read_control(path: Path):
    """Value in control.txt (second line), or None if missing/unreadable."""
    try:
        lines = [l.strip() for l in path.read_text().splitlines() if l.strip()]
        return int(float(lines[1]))
    except Exception:
        return None


def write_control(path: Path, value: int) -> None:
    """Same layout as the hand-made file: header line, then the value."""
    path.write_text(f"Reset Data\n{value}\n")


control_path = folder / "control.txt"
st.sidebar.divider()
st.sidebar.subheader("Next run")
state = read_control(control_path)
if state == 1:
    st.sidebar.warning("Starts FRESH: new machines, degradation 0 %, round 1")
elif state == 0:
    st.sidebar.success("CONTINUES: degradation and counters carried forward")
else:
    st.sidebar.error("control.txt not found or unreadable")
if st.sidebar.button("Reset data", disabled=(state == 1),
                     help="Writes control.txt = 1. Takes effect when you press "
                          "Reset and Play in Plant Simulation."):
    write_control(control_path, 1)
    st.rerun()
if state == 1 and st.sidebar.button("Undo (continue instead)"):
    write_control(control_path, 0)
    st.rerun()


# ----------------------------------------------------------------------
# Plant Simulation control (sidebar, every page)
# ----------------------------------------------------------------------
def plantsim(cmd: str, wait_s: float = 30):
    """Send one command to plantsim_control.py.
    None = Plant Sim not open (no helper).
    {"busy": True, ...} = no answer within wait_s (Plant Sim busy, e.g. saving the round files).
    The question runs in a background thread, so a busy Plant Sim can never freeze the page."""
    # quick look first (0.2 s): on Windows a refused connection otherwise takes ~2 s,
    # which would block the page on every refresh
    try:
        socket.create_connection(("127.0.0.1", PLANTSIM_PORT), timeout=0.2).close()
    except OSError:
        return None
    result = {}

    def ask():
        try:
            with Client(("127.0.0.1", PLANTSIM_PORT), authkey=PLANTSIM_KEY) as conn:
                conn.send(cmd)
                if conn.poll(wait_s):
                    result["answer"] = conn.recv()
        except (ConnectionRefusedError, OSError, EOFError):
            result["closed"] = True

    t = threading.Thread(target=ask, daemon=True)
    t.start()
    t.join(wait_s + 0.5)
    if "answer" in result:
        return result["answer"]
    if result.get("closed"):
        return None
    return {"ok": False, "busy": True,
            "msg": f"Plant Simulation did not answer '{cmd}' within {wait_s:.0f} s (busy?)"}


def plantsim_button(col, label, cmd, help_text=None, disabled=False):
    if col.button(label, help=help_text, use_container_width=True, disabled=disabled):
        answer = plantsim(cmd)
        st.session_state["ps_msg"] = answer or {"ok": False, "msg": "Plant Simulation is not open."}
        st.rerun()


def read_run_status(path: Path):
    """status.txt written by Plant Sim: 'ready' (Init), 'saving' / 'done' (EndSim).
    Returns (word, seconds since it was written) or (None, None)."""
    try:
        lines = [l.strip() for l in path.read_text().splitlines() if l.strip()]
        return lines[1].lower(), time.time() - path.stat().st_mtime
    except Exception:
        return None, None


def status_word_time(path: Path):
    """(word, time it was written) from status.txt, or (None, None)."""
    try:
        lines = [l.strip() for l in path.read_text().splitlines() if l.strip()]
        return lines[1].lower(), path.stat().st_mtime
    except Exception:
        return None, None


def status_key(word, age):
    """'saving' older than 5 min counts as 'stuck' (Plant Sim was probably stopped)."""
    if word == "saving" and (age is None or age >= 300):
        return "stuck"
    return word


run_status, run_age = read_run_status(folder / "status.txt")
saving = run_status == "saving" and run_age < 300          # > 5 min: Plant Sim was probably stopped
st.session_state["status_at_load"] = status_key(run_status, run_age)


@st.fragment(run_every=1)
def plantsim_panel():
    """Plant Simulation box in the sidebar. Refreshes itself every second on every page.
    status.txt is read first and Plant Sim is not asked while it saves, so the
    saving message shows even when Plant Simulation is too busy to answer."""
    word, written = status_word_time(folder / "status.txt")
    age = time.time() - written if written else None
    key = status_key(word, age)
    if key != st.session_state.get("status_at_load"):
        st.rerun()                                          # whole page: banner and Send buttons follow
    now_saving = key == "saving"
    if now_saving:
        st.session_state["save_started"] = written          # time 'saving' was written

    st.divider()
    st.subheader("Plant Simulation")
    if key == "stuck":
        st.error("status.txt has said 'saving' for over 5 minutes: Plant Sim was probably "
                 "interrupted while saving. Check the last Round file.")

    if now_saving:
        st.warning(f"⏳ Saving the round's files, please wait ... ({age:.0f} s)")
        ps = {"ok": True, "busy": True}                     # do not ask Plant Sim while it saves
    else:
        ps = plantsim("status", wait_s=1)
        running = bool(ps and ps.get("running"))
        if word == "done" and not running:
            at = datetime.fromtimestamp(written).strftime("%H:%M:%S")
            started = st.session_state.get("save_started")
            if started and 0 < written - started < 600:
                st.success(f"✅ Round saved at {at} (took {written - started:.0f} s): "
                           "ready for Reset and the next round")
            else:
                st.success(f"✅ Round saved at {at}: ready for Reset and the next round")
        elif word == "ready" and not running:
            st.info("Reset done: ready to Play")

    if ps is None:
        st.info("Not open")
        if st.button("Open Plant Simulation", type="primary", use_container_width=True,
                     help="Starts Plant Simulation and loads the model. "
                          "Not during a run_campaign.py run."):
            subprocess.Popen([SCHED_PYTHON, str(PLANTSIM_HELPER), PLANTSIM_MODEL, PLANTSIM_FRAME],
                             cwd=str(PLANTSIM_HELPER.parent),
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            with st.spinner("Opening Plant Simulation and loading the model ..."):
                for _ in range(120):                       # up to 2 minutes
                    time.sleep(1)
                    if plantsim("status", wait_s=3) is not None:
                        break
            st.rerun()
    else:
        busy = bool(ps.get("busy"))
        if now_saving:
            pass                                            # the saving message above says it all
        elif busy:
            st.warning("Open: busy (not answering right now)")
        elif ps.get("running"):
            st.success("Open: RUNNING")
        else:
            st.warning("Open: stopped")
        c1, c2, c3 = st.columns(3)
        plantsim_button(c1, "Reset", "reset", "Runs Init: reads control.txt and schedule.txt",
                        disabled=now_saving or busy)
        plantsim_button(c2, "▶ Play", "play", "Start, or continue after Pause",
                        disabled=now_saving or busy)
        plantsim_button(c3, "⏸ Pause", "pause", "Stop here; Play continues", disabled=now_saving or busy)
        c4, c5 = st.columns(2)
        plantsim_button(c4, "⏩ Fast", "fast", "Fast speed (experimental)", disabled=now_saving or busy)
        plantsim_button(c5, "Normal speed", "normal", "Watchable speed (experimental)",
                        disabled=now_saving or busy)
        plantsim_button(st, "Close Plant Simulation", "close", "Closes it without saving the model",
                        disabled=now_saving or busy)
    if "ps_msg" in st.session_state:
        m = st.session_state["ps_msg"]
        (st.caption if m.get("ok") else st.error)(m.get("msg", ""))


with st.sidebar:
    plantsim_panel()


# ======================================================================
# Schedule page: helpers
# ======================================================================
def read_schedule_upload(uploaded) -> pd.DataFrame:
    """Read the scheduler's file (.csv / .txt with comma or tab, or .xlsx)."""
    name = uploaded.name.lower()
    if name.endswith((".xlsx", ".xls")):
        df = pd.read_excel(uploaded)
    else:
        df = pd.read_csv(uploaded, sep=None, engine="python")   # detects comma or tab
    return df


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case column names and keep the six schedule columns as integers."""
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    missing = [c for c in SCHEDULE_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing column(s): {', '.join(missing)}. "
                         f"Expected: {', '.join(SCHEDULE_HEADER)}")
    df = df[SCHEDULE_COLS]
    if df.isna().any().any():
        raise ValueError("The file has empty cells.")
    try:
        df = df.astype(float)
    except ValueError:
        raise ValueError("All values must be numbers.")
    if not (df == df.round()).all().all():
        raise ValueError("All values must be whole numbers.")
    return df.astype(int)


def load_instance(path: str):
    """Read an instance in the Hurink / fjsp format.
    Returns {(job, operation): {machine: duration}}, or None if not readable."""
    try:
        lines = [l for l in Path(path).read_text().splitlines() if l.strip()]
        n = int(lines[0].split()[0])                      # number of jobs
        numbers = [int(v) for l in lines[1:] for v in l.split()]
        allowed, pos = {}, 0
        for j in range(1, n + 1):
            n_ops = numbers[pos]; pos += 1
            for o in range(1, n_ops + 1):
                k = numbers[pos]; pos += 1                # machines this operation may use
                allowed[(j, o)] = {numbers[pos + 2 * a]: numbers[pos + 2 * a + 1] for a in range(k)}
                pos += 2 * k
        return allowed
    except Exception:
        return None


def instance_in_use():
    """(allowed machines, name) from INSTANCE_FILE, or the built-in classic ft06."""
    allowed = load_instance(INSTANCE_FILE)
    if allowed is not None:
        return allowed, Path(INSTANCE_FILE).stem
    classic = {(j, o + 1): {m: d} for j, ops in FT06.items() for o, (m, d) in enumerate(ops)}
    return classic, "ft06 classic (built-in; INSTANCE_FILE not found)"


def check_schedule(df: pd.DataFrame, pred=None, pred_name="") -> list[tuple[bool, str, str]]:
    """Run all checks. Returns a list of (passed, check name, detail).
    pred: the round's prediction {"M1": [0/1 for J1..J6], ...}, or None (check 7 skipped)."""
    results = []
    ops = df[df["job"] != 0]
    maint = df[df["job"] == 0]
    allowed, inst_name = instance_in_use()

    # 1. every operation of the instance is present exactly once
    expected = set(allowed)
    found = list(zip(ops["job"], ops["operation"]))
    dup = len(found) != len(set(found))
    missing = expected - set(found)
    extra = set(found) - expected
    ok = not dup and not missing and not extra
    if ok:
        detail = f"{len(ops)} operations, as in {inst_name}"
    else:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(f"J{j} op {o}" for j, o in sorted(missing)))
        if extra:
            parts.append("unknown " + ", ".join(f"J{j} op {o}" for j, o in sorted(extra)))
        if dup:
            parts.append("some operations appear twice")
        detail = "; ".join(parts)
    results.append((ok, f"All {len(expected)} operations present, none twice", detail))

    # 2. machine is one the operation may use, with that machine's duration
    wrong = []
    for _, r in ops.iterrows():
        key = (r["job"], r["operation"])
        if key in allowed:
            ch = allowed[key]
            if ch.get(r["machine"]) != r["duration"]:
                options = ", ".join(f"M{m} {d} min" for m, d in ch.items())
                wrong.append(f"J{r['job']} op {r['operation']} on M{r['machine']} "
                             f"{r['duration']} min (allowed: {options})")
    results.append((not wrong, f"Machines and durations allowed in {inst_name}",
                    "all allowed" if not wrong else "; ".join(wrong)))

    # 3. maintenance rows are valid: operation 0, a real machine, duration > 0
    #    (the duration comes from the scheduler, it is not fixed here)
    machines = sorted({m for ch in allowed.values() for m in ch})
    bad_m = maint[(maint["operation"] != 0) | (maint["duration"] <= 0)
                  | (~maint["machine"].isin(machines))]
    if len(maint) == 0:
        detail = "no maintenance planned"
    elif len(bad_m) == 0:
        detail = f"{len(maint)} maintenance(s): " + ", ".join(
            f"M{r['machine']} ({r['duration']} min)"
            for _, r in maint.sort_values("machine").iterrows())
    else:
        detail = (f"maintenance rows must have operation 0, a duration above 0 and a machine "
                  f"M{machines[0]}-M{machines[-1]} ({len(bad_m)} wrong)")
    results.append((len(bad_m) == 0, "Maintenance rows valid (job 0)", detail))

    # 4. order on each machine is 1, 2, 3, ... without gaps or repeats
    wrong = []
    for m, g in df.groupby("machine"):
        if sorted(g["order"]) != list(range(1, len(g) + 1)):
            wrong.append(f"M{m}: {sorted(g['order'])}")
    results.append((not wrong, "Order on each machine is 1, 2, 3, ...",
                    "all machines OK" if not wrong else "; ".join(wrong)))

    # 5. no overlaps on a machine (in the given order)
    wrong = []
    for m, g in df.sort_values(["machine", "order"]).groupby("machine"):
        rows = g.to_dict("records")
        for a, b in zip(rows, rows[1:]):
            if a["start"] + a["duration"] > b["start"]:
                wrong.append(f"M{m}: order {a['order']} ends {a['start'] + a['duration']}, "
                             f"order {b['order']} starts {b['start']}")
    results.append((not wrong, "No overlaps on any machine",
                    "no overlaps" if not wrong else "; ".join(wrong)))

    # 6. each job's operations in sequence
    wrong = []
    for j, g in ops.sort_values(["job", "operation"]).groupby("job"):
        rows = g.to_dict("records")
        for a, b in zip(rows, rows[1:]):
            if a["start"] + a["duration"] > b["start"]:
                wrong.append(f"J{j}: op {b['operation']} starts {b['start']} before "
                             f"op {a['operation']} ends {a['start'] + a['duration']}")
    results.append((not wrong, "Each job's operations in sequence",
                    "all jobs OK" if not wrong else "; ".join(wrong)))

    # 7. predicted-bad operations only after their machine's maintenance
    if pred is not None:
        wrong, n_bad = [], 0
        for _, r in ops.iterrows():
            row = pred.get(f"M{r['machine']}")
            if row is None or r["job"] > len(row) or row[r["job"] - 1] != 1:
                continue                                  # predicted good on this machine
            n_bad += 1
            blocks = maint[maint["machine"] == r["machine"]]
            if not len(blocks):
                wrong.append(f"J{r['job']} op {r['operation']} on M{r['machine']}: no maintenance on M{r['machine']}")
            elif r["start"] < (blocks["start"] + blocks["duration"]).min():
                wrong.append(f"J{r['job']} op {r['operation']} on M{r['machine']} starts {r['start']}, "
                             f"before the maintenance ends")
        if wrong:
            detail = "; ".join(wrong)
        elif n_bad:
            detail = f"{n_bad} predicted-bad operation(s), all after maintenance"
        else:
            detail = "no operation runs on a machine where it is predicted bad"
        results.append((not wrong, f"Predicted-bad operations only after maintenance ({pred_name})", detail))

    return results


def gantt(df: pd.DataFrame, height: int = 360) -> go.Figure:
    """Gantt chart of the plan: one row per machine, one bar per operation."""
    fig = go.Figure()
    for j in sorted(df["job"].unique()):
        d = df[df["job"] == j]
        is_maint = j == 0
        fig.add_trace(go.Bar(
            y=[f"M{m}" for m in d["machine"]],
            x=d["duration"],
            base=d["start"],
            orientation="h",
            name="Maintenance" if is_maint else f"J{j}",
            marker_color=MAINT_COLOUR if is_maint else LINE_COLOURS[(j - 1) % 6],
            text=["Maint." if is_maint else f"J{j}-{o}" for o in d["operation"]],
            textposition="inside",
            insidetextanchor="middle",
            hovertemplate=("%{y}: start %{base}, %{x} min<extra>"
                           + ("Maintenance" if is_maint else f"J{j}") + "</extra>"),
        ))
    makespan = int((df["start"] + df["duration"]).max())
    fig.add_vline(x=makespan, line_dash="dash", line_color="gray",
                  annotation_text=f"makespan {makespan}", annotation_position="top")
    fig.update_layout(
        barmode="overlay", height=height, margin=dict(l=10, r=10, t=30, b=40),
        xaxis_title="Time (min)",
        yaxis=dict(categoryorder="array",
                   categoryarray=[f"M{m}" for m in range(6, 0, -1)]),
        legend=dict(orientation="h", y=-0.25),
    )
    return fig


def write_schedule_txt(df: pd.DataFrame, path: Path) -> None:
    """Write schedule.txt in Plant Simulation's format: tab-separated,
    column names in the first line, sorted by machine and order."""
    df = df.sort_values(["machine", "order"])
    lines = ["\t".join(SCHEDULE_HEADER)]
    for _, r in df.iterrows():
        lines.append("\t".join(str(int(r[c])) for c in SCHEDULE_COLS))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def show_chart(fig: go.Figure, key=None) -> None:
    """key: needed when the same chart can appear twice on a page (Plan: two equal options)."""
    try:
        st.plotly_chart(fig, width="stretch", key=key)           # newer Streamlit
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, key=key)  # older Streamlit


# ======================================================================
# Scheduler page: helpers (reads the scheduler's files, no Gurobi)
# ======================================================================
def round_of(name: str):
    """'R3_Schedule.csv' -> 3 ; None if the name has no R<number>_."""
    m = re.search(r"R(\d+)_", name)
    return int(m.group(1)) if m else None


def pred_round(name: str) -> int:
    """'ml_R3.csv' -> 3 (0 if the name has no number)."""
    m = re.search(r"ml_R(\d+)\.csv$", name)
    return int(m.group(1)) if m else 0


def load_summary(round_no: int):
    """R<N>_Summary.json as a dict, or None."""
    path = Path(SCHED_OUTPUT) / f"R{round_no}_Summary.json"
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def risky_operations(pred: dict, job_level: dict) -> pd.DataFrame:
    """One row per predicted-bad combination (operation on a machine)."""
    allowed, _ = instance_in_use()
    rows = []
    for (j, o), ch in sorted(allowed.items()):
        for k in ch:
            if pred.get(f"M{k}", [0] * 6)[j - 1] != 1:
                continue
            others = [x for x in ch if x != k]
            status = {x: "BAD" if pred.get(f"M{x}", [0] * 6)[j - 1] == 1 else "ok" for x in others}
            if any(v == "ok" for v in status.values()):
                verdict = "can reroute"
            elif not others:
                verdict = f"no alternative: M{k} must be maintained"
            else:
                verdict = "all alternatives bad: one of " + ", ".join(f"M{x}" for x in ch) + " must be maintained"
            rows.append({"Operation": f"J{j}-op{o}",
                         "Tolerance": job_level.get(f"J{j}", "-"),
                         "Bad on": f"M{k}",
                         "Other machines": ", ".join(f"M{x} {v}" for x, v in status.items()) or "none",
                         "Verdict": verdict})
    return pd.DataFrame(rows)


def run_scheduler(prediction: str, duration: int):
    """Start jobshop_gurobi_combo.py with the scheduler's Python.
    Returns (finished OK?, console text)."""
    cmd = [SCHED_PYTHON, SCHED_SCRIPT, "--prediction", prediction, "--duration", str(duration)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(cmd, cwd=SCHED_FOLDER, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900, env=env)
    except FileNotFoundError:
        return False, f"Python not found: {SCHED_PYTHON}\n(set SCHED_PYTHON at the top of the dashboard)"
    except subprocess.TimeoutExpired:
        return False, "The scheduler did not finish within 15 minutes."
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def scheduler_panel() -> None:
    """Top of the Scheduler page: settings and the "Run scheduler" button."""
    with st.container(border=True):
        st.markdown("#### Run the scheduler")
        files = sorted(Path(PRED_FOLDER).glob("ml_R*.csv"),
                       key=lambda p: pred_round(p.name), reverse=True)
        names = [p.name for p in files] + ["none (no prediction, round 1)"]
        c1, c2 = st.columns([2, 1])
        pick = c1.selectbox("ML prediction", names,
                            help=f"ml_R<N>.csv files in {PRED_FOLDER}; the newest is first")
        duration = c2.number_input("Maintenance (min)", min_value=1, max_value=240, value=30, step=5)
        if st.button("Run scheduler", type="primary"):
            prediction = "NONE" if pick.startswith("none") else pick
            with st.spinner("Gurobi is solving ..."):
                ok, log = run_scheduler(prediction, int(duration))
            st.session_state["sched_log"] = log
            st.session_state["sched_ok"] = ok
            st.rerun()

        if "sched_log" in st.session_state:
            if st.session_state["sched_ok"]:
                st.success("Scheduler finished. The schedule below is the new result.")
            else:
                st.error("The scheduler stopped with an error (see the console output).")
            with st.expander("Scheduler console output", expanded=not st.session_state["sched_ok"]):
                st.code(st.session_state["sched_log"] or "(no output)", language=None)


def colour_bad(v):
    """Cell colour of the prediction matrix: 1 red, 0 green."""
    return "background-color:#c62828;color:white" if v == 1 else "background-color:#2e7d32;color:white"


# ======================================================================
# Scheduler page
# ======================================================================
def plan_page() -> None:
    st.title("Scheduler")
    st.caption("Run the scheduler, check the schedule and send it to Plant Simulation.")

    scheduler_panel()

    out = Path(SCHED_OUTPUT)
    rounds = sorted({round_of(p.name) for p in out.glob("R*_Summary.json")} - {None}, reverse=True)
    if not rounds:
        st.info(f"No R<N>_Summary.json in {out} yet. Press \"Run scheduler\" above.")
        return

    # always the LATEST scheduler run (newest R<N>_Summary.json), no manual choice
    r = max(rounds, key=lambda x: (out / f"R{x}_Summary.json").stat().st_mtime)
    summ = load_summary(r)
    if summ is None:
        st.error(f"Could not read R{r}_Summary.json")
        return
    base = summ["makespan_without_prediction"]

    made = datetime.fromtimestamp((out / f"R{r}_Summary.json").stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    st.markdown(
        f"<div style='background:#1565c0;color:white;border-radius:10px;padding:14px 18px;"
        f"font-size:20px'>Showing: <b>Round {r}</b> &nbsp;|&nbsp; prediction "
        f"<b>{summ['prediction_file'] or 'none'}</b> &nbsp;|&nbsp; maintenance "
        f"<b>{summ['maint_duration']} min</b> &nbsp;|&nbsp; scheduled {made}"
        f"</div>",
        unsafe_allow_html=True)
    st.write("")

    st.metric("Makespan without prediction (for comparison)", f"{base} min")

    # --- 1. prediction matrix --------------------------------------------
    st.subheader("ML prediction (red = predicted bad)")
    levels = summ["job_level"]
    jobs_ = sorted(levels, key=lambda x: int(x[1:]))
    matrix = pd.DataFrame({f"{j} ({levels[j]})": [summ["prediction"][m][int(j[1:]) - 1]
                                                   for m in sorted(summ["prediction"])]
                           for j in jobs_},
                          index=sorted(summ["prediction"]))
    styler = matrix.style
    styler = styler.map(colour_bad) if hasattr(styler, "map") else styler.applymap(colour_bad)
    st.dataframe(styler)

    # --- 2. risky operations ---------------------------------------------
    risky = risky_operations(summ["prediction"], levels)
    st.subheader(f"Risky operations ({len(risky)})")
    if len(risky):
        st.dataframe(risky, hide_index=True)
        forced = sorted({v.split(": M")[1].split(" ")[0] for v in risky["Verdict"]
                         if v.startswith("no alternative")})
        st.caption("Machines that must be maintained (no alternative): "
                   + (", ".join(f"M{k}" for k in forced) if forced else "none"))
    else:
        st.caption("Every combination is predicted good: no maintenance needed.")

    # --- 3. the schedule -------------------------------------------------
    st.subheader(f"Round {r} - schedule (makespan-first)")
    st.caption("maintenance where it delays the jobs least; operations predicted good "
               "may run on the machine before its maintenance")
    if "schedule" not in summ:
        st.info(f"R{r}_Summary.json is from the old two-option scheduler. Press \"Run scheduler\" above.")
        return
    o = summ["schedule"]
    extra = o["makespan"] - base
    st.metric("Makespan", f"{o['makespan']} min",
              delta=(f"+{extra} min vs no prediction" if extra else None), delta_color="inverse")
    if not extra:
        st.caption("same as without prediction")
    frame = None
    try:
        frame = normalise(pd.read_csv(out / f"R{r}_Plan.csv"))
        show_chart(gantt(frame, height=330), key="plan_gantt")
    except Exception as e:
        st.error(f"Could not read R{r}_Plan.csv: {e}")
    if not o["maintained"]:
        st.markdown("No maintenance.")
    for mach, info in o["maintained"].items():
        st.markdown(f"**{mach}** maintained {info['start']}-{info['end']} min  \n"
                    f"{info['reason']}")
        if info["before_block"]:
            st.markdown("Run before the maintenance (predicted good): "
                        + ", ".join(info["before_block"]))

    # --- 4. checks (details only if one fails) ----------------------------
    ok_all = False
    if frame is not None:
        checks = check_schedule(frame, summ["prediction"], summ["prediction_file"] or "")
        failed = [(name, detail) for ok, name, detail in checks if not ok]
        ok_all = not failed
        if ok_all:
            st.success("Checks OK")
        else:
            st.error(f"{len(failed)} check(s) failed")
            for name, detail in failed:
                st.markdown(f"❌ **{name}** — {detail}")

    # --- 5. send -----------------------------------------------------------
    st.subheader(f"Send the schedule for Round {r} to Plant Simulation")
    target = folder / "schedule.txt"
    if target.exists():
        try:
            sent = normalise(pd.read_csv(target, sep="\t")).sort_values(["machine", "order"]).reset_index(drop=True)
            same = frame is not None and sent.equals(frame.sort_values(["machine", "order"]).reset_index(drop=True))
        except Exception:
            same = False
        changed = datetime.fromtimestamp(target.stat().st_mtime).strftime("%H:%M:%S")
        if same:
            st.info(f"schedule.txt (written {changed}) = Round {r}'s schedule.")
        else:
            st.warning(f"schedule.txt (written {changed}) is **not** Round {r}'s schedule yet.")
    else:
        st.warning(f"No schedule.txt in {folder} yet.")

    if st.button("Send schedule to Plant Simulation", type="primary",
                 disabled=not ok_all or saving,
                 help=("Plant Sim is saving files: wait" if saving else
                       None if ok_all else "Fix the failed checks first")):
        try:
            frame.sort_values(["machine", "order"]).to_csv(out / f"R{r}_Schedule.csv", index=False)
            write_schedule_txt(frame, target)
            st.success(f"Schedule sent: schedule.txt written (and saved as R{r}_Schedule.csv). "
                       "Now Reset + Play (sidebar, or in Plant Simulation).")
        except Exception as e:
            st.error(f"Could not write schedule.txt: {e}")


# ======================================================================
# Live monitor page: helpers
# ======================================================================
def read_table(path: Path, cols: list[str]):
    """Read a tab-separated file written by Plant Simulation.
    Returns None if the file is missing, empty or being written."""
    try:
        df = pd.read_csv(path, sep="\t", header=None, engine="python")
    except Exception:
        return None
    df = df.iloc[:, :len(cols)]
    for k in range(df.shape[1], len(cols)):   # older file with fewer columns
        df[k] = float("nan")
    df.columns = cols
    df["clock"] = pd.to_numeric(df["clock"], errors="coerce")
    df = df.dropna(subset=["clock"])          # drops a header line, if any
    return df if len(df) else None


def fmt_clock(minutes: float) -> str:
    """5.5 -> '05:30'"""
    m = int(minutes)
    s = int(round((minutes - m) * 60))
    if s == 60:
        m, s = m + 1, 0
    return f"{m:02d}:{s:02d}"


def queue_text(machine_name: str, next_job, next_op, jobs_df) -> str:
    """Text for the 'next in queue' line of a machine tile."""
    if pd.isna(next_job) or int(next_job) < 0:
        return "Next: queue empty (all operations done)"
    if int(next_job) == 0:
        return "Next: <span style='color:#c62828'>maintenance</span>"
    nj, no = int(next_job), int(next_op)
    label = f"Next: J{nj} Op {no}"
    row = jobs_df[jobs_df["job"] == nj]
    if not len(row):
        return label
    r = row.iloc[0]
    if r["status"] == "waiting" and r["machine"] == machine_name and int(r["op"]) == no:
        return f"{label} - <span style='color:#2e7d32'>ready, waiting in Store</span>"
    if r["status"] == "drilling":
        return f"{label} - J{nj} still drilling on {r['machine']}"
    if r["status"] == "waiting":
        return f"{label} - J{nj} first needs {r['machine']} (Op {int(r['op'])})"
    return label


SENSOR_COLS = ["time", "busy", "Tmeas", "load", "vib", "sound", "Tnow", "wnow"]


def to_seconds(v):
    """Plant Simulation time column -> seconds.
    Accepts plain numbers ('60', '0.0000') and time text ('1:00.0000' = 1 min,
    '1:05:00.0000' = 1 h 5 min). Anything else (e.g. the header) -> NaN."""
    try:
        parts = str(v).strip().split(":")
        total = 0.0
        for p in parts:                 # hours : minutes : seconds
            total = total * 60 + float(p)
        return total
    except ValueError:
        return float("nan")


def read_history(folder: Path):
    """Read live_sensor_M1..M6.txt into one table (clock in minutes, machine).
    Returns None if a file is missing or being written at this moment."""
    parts = []
    for i in range(1, 7):
        path = folder / f"live_sensor_M{i}.txt"
        try:
            df = pd.read_csv(path, sep="\t", header=None, engine="python")
        except Exception:
            return None
        df = df.iloc[:, :len(SENSOR_COLS)]
        if df.shape[1] < len(SENSOR_COLS):
            return None
        df.columns = SENSOR_COLS
        df["time"] = df["time"].map(to_seconds)            # '1:00.0000' -> 60
        df = df.apply(pd.to_numeric, errors="coerce").dropna(subset=["time"])  # drops the header line
        df["clock"] = df["time"] / 60
        df["machine"] = f"M{i}"
        parts.append(df)
    return pd.concat(parts, ignore_index=True)


# ======================================================================
# Live monitor page
# ======================================================================
def live_page(paused: bool) -> None:
    machines = read_table(folder / "live_machines.txt", MACHINE_COLS)
    jobs = read_table(folder / "live_jobs.txt", JOB_COLS)

    if machines is not None:
        for c in NUMERIC_MACHINE_COLS:
            machines[c] = pd.to_numeric(machines[c], errors="coerce")
    if jobs is not None:
        jobs["job"] = pd.to_numeric(jobs["job"], errors="coerce")
        jobs["op"] = pd.to_numeric(jobs["op"], errors="coerce")
        jobs["status"] = jobs["status"].astype(str).str.strip().str.lower()
        jobs["machine"] = jobs["machine"].astype(str).str.strip()

    # history for the charts: read from the six sensor log files, so the
    # chart is complete even if this page was not open during the whole run
    hist = read_history(folder)
    if hist is None:
        hist = st.session_state.get("hist")              # file busy: keep last good copy
    else:
        st.session_state["hist"] = hist

    # header with the clock
    clock = machines["clock"].max() if machines is not None else None
    rnd = machines["roundNo"].max() if machines is not None else None
    rnd_txt = f"Round {int(rnd)}" if rnd is not None and pd.notna(rnd) else "Round -"
    left, mid, right = st.columns([3, 1, 1])
    left.title("Live monitor")
    left.caption("CNC drilling cell - 6 machines, 6 jobs - Plant Simulation")
    mid.markdown(
        f"<div style='text-align:right;font-size:56px;font-weight:700'>{rnd_txt}</div>"
        f"<div style='text-align:right;color:gray'>current round</div>",
        unsafe_allow_html=True,
    )
    right.markdown(
        f"<div style='text-align:right;font-size:56px;font-weight:700;"
        f"font-family:monospace'>{fmt_clock(clock) if clock is not None else '--:--'}</div>"
        f"<div style='text-align:right;color:gray'>simulation time (min:s)</div>",
        unsafe_allow_html=True,
    )

    if machines is None or jobs is None:
        st.info(f"Waiting for data in {folder} ... Start the simulation "
                "(the files live_machines.txt and live_jobs.txt appear after the first minute).")
        return

    # job cards
    st.subheader("Jobs")
    cols = st.columns(6)
    for col, (_, j) in zip(cols, jobs.sort_values("job").iterrows()):
        status = j["status"]
        colour = JOB_COLOURS.get(status, "#9e9e9e")
        if status == "drilling":
            text = f"Drilling on {j['machine']}<br>Operation {int(j['op'])} of 6"
        elif status == "waiting":
            text = f"Waiting for {j['machine']}<br>Operation {int(j['op'])} of 6"
        elif status == "good":
            text = "Finished<br>Good part"
        elif status == "scrap":
            text = "Finished<br>Scrap"
        else:
            text = status
        col.markdown(
            f"<div style='background:{colour};color:white;border-radius:12px;"
            f"padding:14px;text-align:center;min-height:110px'>"
            f"<div style='font-size:26px;font-weight:700'>J{int(j['job'])}</div>"
            f"<div style='font-size:15px'>{text}</div></div>",
            unsafe_allow_html=True,
        )

    # machine tiles
    st.subheader("Machines")
    cols = st.columns(6)
    for col, (_, m) in zip(cols, machines.sort_values("machine").iterrows()):
        label, colour = MACHINE_STATE.get(int(m["busy"]), ("?", "#9e9e9e"))
        on_it = jobs[(jobs["status"] == "drilling") & (jobs["machine"] == m["machine"])]
        current = (f"J{int(on_it.iloc[0]['job'])} - Op {int(on_it.iloc[0]['op'])}"
                   if len(on_it) else "&nbsp;")
        if int(m["busy"]) == 2:
            current = "Tool change, machine off"
        rate = (f"{100 * m['rate']:.2f} %/min" if pd.notna(m["rate"]) else "-")   # 0.0053 -> 0.53 %/min
        mins = lambda v: f"{v:.0f}" if pd.notna(v) else "-"
        times = f"{mins(m['runTime'])} / {mins(m['idleTime'])} / {mins(m['maintTime'])} min"
        col.markdown(
            f"<div style='border:2px solid {colour};border-radius:12px;padding:10px'>"
            f"<div style='font-size:24px;font-weight:700'>{m['machine']}</div>"
            f"<div style='background:{colour};color:white;border-radius:6px;"
            f"padding:2px 8px;display:inline-block'>{label}</div>"
            f"<div style='margin-top:6px;font-weight:600'>{current}</div>"
            f"<div style='margin-top:4px;font-size:13px;color:#9e9e9e'>"
            f"{queue_text(m['machine'], m['nextJob'], m['nextOp'], jobs)}</div>"
            f"<div style='margin-top:6px;font-size:14px;line-height:1.6'>"
            f"Temperature: <b>{m['Tmeas']:.1f} &deg;C</b><br>"
            f"Load: <b>{m['load']:.1f} %</b><br>"
            f"Vibration: <b>{m['vib']:.2f}</b><br>"
            f"Sound: <b>{m['sound']:.1f} dB</b><br>"
            f"Good / bad holes: <b>{int(m['nGood'])} / {int(m['nBad'])}</b><br>"
            f"Degradation rate: <b>{rate}</b><br>"
            f"Run / idle / maint: <b>{times}</b></div></div>",
            unsafe_allow_html=True,
        )
        col.progress(float(min(max(m["wnow"], 0.0), 1.0)),
                     text=f"Degradation {100 * m['wnow']:.1f} %")

    # live charts
    st.subheader("Sensor history")
    chart_choice = st.radio(
        "Show", ["Tmeas", "load", "vib", "sound", "wnow"], horizontal=True,
        format_func={"Tmeas": "Temperature", "load": "Load", "vib": "Vibration",
                     "sound": "Sound", "wnow": "Degradation (%)"}.get,
    )
    if hist is None or not len(hist):
        st.info("No sensor history yet (files live_sensor_M1.txt ... M6.txt).")
        return
    fig = go.Figure()
    for k, name in enumerate(sorted(hist["machine"].unique())):
        d = hist[hist["machine"] == name].sort_values("clock")
        y = d[chart_choice] * (100 if chart_choice == "wnow" else 1)   # degradation in %
        fig.add_trace(go.Scatter(x=d["clock"], y=y, mode="lines",
                                 name=name, line=dict(color=LINE_COLOURS[k % 6], width=2)))
    fig.update_layout(height=380, margin=dict(l=10, r=10, t=10, b=10),
                      xaxis_title="Simulation time (min)", legend_orientation="h")
    show_chart(fig)



# ======================================================================
# History page
# ======================================================================
PARTS_COLS = ["start", "end", "job", "op", "machine", "tol", "bad", "dev",
              "wear_start", "wear_end", "wear_avg"]
MAINT_COLS = ["round", "machine", "start", "end", "duration", "wear_before"]


def _clean_parts(df: pd.DataFrame) -> pd.DataFrame:
    """Columns by position (names in the files may differ), types fixed."""
    df = df.iloc[:, :len(PARTS_COLS)].copy()
    df.columns = PARTS_COLS[:df.shape[1]]
    for c in ["start", "end", "job", "op", "tol", "dev", "wear_start", "wear_end", "wear_avg"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["start", "job"])                      # drops a header line, if any
    df["bad"] = df["bad"].astype(str).str.strip().str.lower().isin(["true", "1", "1.0"])
    df["machine"] = df["machine"].astype(str).str.strip()
    return df


def _clean_maint(df: pd.DataFrame) -> pd.DataFrame:
    df = df.iloc[:, :len(MAINT_COLS)].copy()
    df.columns = MAINT_COLS[:df.shape[1]]
    for c in ["round", "start", "end", "duration", "wear_before"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["start"])
    df["machine"] = df["machine"].astype(str).str.strip()
    return df


@st.cache_data(show_spinner=False)
def read_round_file(path: str, mtime: float):
    """Parts and Maintenance sheets of one RoundNN.xlsx (cached until the file changes)."""
    sheets = pd.read_excel(path, sheet_name=None, header=None)
    parts = _clean_parts(sheets["Parts"]) if "Parts" in sheets else pd.DataFrame(columns=PARTS_COLS)
    maint = (_clean_maint(sheets["Maintenance"]) if "Maintenance" in sheets
             else pd.DataFrame(columns=MAINT_COLS))
    return parts, maint


def read_live_txt(path: Path, cleaner):
    try:
        return cleaner(pd.read_csv(path, sep="\t", header=None, engine="python"))
    except Exception:
        return None


def load_campaign(folder: Path):
    """All parts and maintenance of the current campaign.
    Returns (parts, maint, finished_rounds, live_round or None)."""
    control = folder / "control.txt"
    start = control.stat().st_mtime if control.exists() else 0.0   # campaign start
    parts, maint = [], []
    last_mtime, k = start, 1
    while True:                                                   # Round01, Round02, ... in order
        f = folder / "Rounds" / f"Round{k:02d}.xlsx"
        if not f.exists() or f.stat().st_mtime <= last_mtime:
            break                                                 # missing, or from an older campaign
        try:
            p, m = read_round_file(str(f), f.stat().st_mtime)
        except Exception:
            break                                                 # file being written right now
        p = p.assign(round=k, status="finished")
        m = m.assign(round=k)
        parts.append(p)
        maint.append(m)
        last_mtime, k = f.stat().st_mtime, k + 1
    finished = k - 1

    # the round in progress: live files newer than the last finished round
    live_round = None
    lp, lm = folder / "live_parts.txt", folder / "live_maint.txt"
    if lp.exists() and lp.stat().st_mtime > last_mtime:
        p = read_live_txt(lp, _clean_parts)
        if p is not None and len(p):
            live_round = finished + 1
            parts.append(p.assign(round=live_round, status="live"))
    if lm.exists() and lm.stat().st_mtime > last_mtime:
        m = read_live_txt(lm, _clean_maint)
        if m is not None and len(m):
            live_round = finished + 1
            maint.append(m.assign(round=finished + 1))

    parts = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=PARTS_COLS + ["round", "status"])
    maint = pd.concat(maint, ignore_index=True) if maint else pd.DataFrame(columns=MAINT_COLS)
    return parts, maint, finished, live_round


def history_page() -> None:
    st.title("History")
    st.caption("Bad holes, scrap parts and maintenance of the current campaign, round by round.")

    parts, maint, finished, live_round = load_campaign(folder)
    if not len(parts) and not len(maint):
        st.info("No rounds in this campaign yet. Finished rounds appear here from "
                "Rounds\\RoundNN.xlsx; the running round appears live once its first part is done.")
        return

    machines = ["All"] + [f"M{i}" for i in range(1, 7)]
    sel = st.selectbox("Machine", machines)
    if sel != "All":
        parts_f = parts[parts["machine"] == sel]
        maint_f = maint[maint["machine"] == sel]
    else:
        parts_f, maint_f = parts, maint

    # --- 1. round summary --------------------------------------------------
    st.subheader("Rounds")
    rows = []
    for r in sorted(set(parts["round"]) | set(maint["round"].dropna().astype(int))):
        p = parts_f[parts_f["round"] == r]
        pa = parts[parts["round"] == r]                       # makespan / scrap over all machines
        m = maint_f[maint_f["round"] == r]
        live = (r == live_round)
        rows.append({
            "Round": int(r),
            "Status": "running (live)" if live else "finished",
            "Makespan (min)": "-" if live or not len(pa) else str(int(round(pa["end"].max() / 60))),
            "Holes": len(p),
            "Bad holes": int(p["bad"].sum()),
            "Scrap parts": int(pa.loc[pa["bad"], "job"].nunique()) if sel == "All"
                           else int(p.loc[p["bad"], "job"].nunique()),
            "Maintenance": ", ".join(sorted(m["machine"])) or "-",
        })
    summary = pd.DataFrame(rows).sort_values("Round", ascending=False)
    st.dataframe(summary, hide_index=True)
    if sel != "All":
        st.caption(f"Holes, bad holes and scrap parts count only {sel}'s holes; makespan is the whole round.")

    # --- 2. chart: bad holes per machine per round --------------------------
    bad = parts_f[parts_f["bad"]]
    if len(parts_f):
        st.subheader("Bad holes per round")
        fig = go.Figure()
        rounds = sorted(parts["round"].unique())
        for k, name in enumerate([f"M{i}" for i in range(1, 7)]):
            if sel != "All" and name != sel:
                continue
            counts = [int(((bad["round"] == r) & (bad["machine"] == name)).sum()) for r in rounds]
            fig.add_trace(go.Bar(x=[f"R{int(r)}" for r in rounds], y=counts, name=name,
                                 marker_color=LINE_COLOURS[k % 6]))
        fig.update_layout(barmode="stack", height=300, margin=dict(l=10, r=10, t=10, b=10),
                          yaxis_title="Bad holes", legend_orientation="h")
        show_chart(fig)

    # --- 3. bad holes log -----------------------------------------------------
    st.subheader(f"Bad holes ({len(bad)})")
    if len(bad):
        log = bad.sort_values(["round", "end"], ascending=[False, False])
        st.dataframe(pd.DataFrame({
            "Round": log["round"].astype(int),
            "Machine": log["machine"],
            "Job": "J" + log["job"].astype(int).astype(str),
            "Op": log["op"].astype(int),
            "Start (min)": (log["start"] / 60).round(1),
            "End (min)": (log["end"] / 60).round(1),
            "Degradation (%)": (100 * log["wear_avg"]).round(1),
            "Dev (mm)": log["dev"],
            "Tol (mm)": log["tol"],
            "Over by (mm)": log["dev"].abs() - log["tol"],
            "Status": log["status"],
        }), hide_index=True,
            column_config={                      # 6 decimals, so a deviation just over the tolerance is visible
                "Dev (mm)": st.column_config.NumberColumn(format="%.6f"),
                "Tol (mm)": st.column_config.NumberColumn(format="%.3f"),
                "Over by (mm)": st.column_config.NumberColumn(format="%.6f"),
            })
    else:
        st.caption("No bad holes" + ("" if sel == "All" else f" on {sel}") + " in this campaign.")

    # --- 4. maintenance log ---------------------------------------------------
    st.subheader(f"Maintenance ({len(maint_f)})")
    if len(maint_f):
        ml = maint_f.sort_values(["round", "start"], ascending=[False, False])
        st.dataframe(pd.DataFrame({
            "Round": ml["round"].astype(int),
            "Machine": ml["machine"],
            "Start (min)": (ml["start"] / 60).round(1),
            "End (min)": (ml["end"] / 60).round(1),
            "Duration (min)": (ml["duration"] / 60).round(1),
            "Degradation before (%)": (100 * ml["wear_before"]).round(1),
        }), hide_index=True)
    else:
        st.caption("No maintenance" + ("" if sel == "All" else f" on {sel}") + " in this campaign.")


# ======================================================================
# Main
# ======================================================================
if saving:                                                  # on every page while EndSim writes
    st.warning(f"⏳ Plant Simulation is saving the round's files ({run_age:.0f} s). "
               "Please wait before pressing Reset or Play.")
if page == "Scheduler":
    plan_page()
elif page == "History":
    paused = st.sidebar.toggle("Pause updates", value=False)
    history_page()
    if not paused:                       # refresh, so the running round stays live
        time.sleep(2 * REFRESH_S)
        st.rerun()
else:
    paused = st.sidebar.toggle("Pause updates", value=False)
    live_page(paused)
    if not paused:                       # only the live page refreshes itself
        time.sleep(REFRESH_S)
        st.rerun()