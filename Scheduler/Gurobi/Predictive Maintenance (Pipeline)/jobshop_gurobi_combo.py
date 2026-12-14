"""
Scheduler with machine-job combinations  -  one schedule (makespan-first)
------------------------------------------------------------------------------
Reads the inputs, shows which machine-job combinations are predicted bad,
then lets Gurobi decide for every machine: maintain it or not.

Rule (min Cmax + MAINT_PENALTY x number of maintenances):
  a predicted-bad combination may only be used on a machine that is maintained.
  Maintenance is only chosen when an operation has no good alternative machine;
  otherwise the operation is moved to a good machine.

The round is solved once (makespan-first): the maintenance block goes wherever the
makespan is shortest; only operations predicted GOOD on that machine may run before
the block (with the worn tool).
Written to OUTPUT_FOLDER (dashboard's 6 columns; maintenance rows have job 0 and operation 0):
  R<round>_Plan.csv     : the schedule
  R<round>_Summary.json : makespan, maintenance, reasons
You send it from the dashboard's Scheduler page, which writes R<round>_Schedule.csv.

Inputs
  1. ft06_vdata.txt (in DATA_FOLDER) : which machines each operation may use (as before)
  2. ml_RN.csv (in PREDICTION_FOLDER)              : from the ML (by hand for now), one file per round.
                                N = the round the prediction is FOR
                                (made after round N-1), e.g. ml_R3.csv. Machine x job matrix:

        Machine,J1,J2,J3,J4,J5,J6
        1,0,1,0,0,1,0        <- M1 predicted bad for J2 and J5
        ...
        6,1,1,1,1,1,1        <- M6 predicted bad for every job

     The scheduler uses the file with the HIGHEST round number.

Rule
  operation (j, h) on machine k is predicted BAD if the matrix has a 1
  in row Mk, column Jj.
"""

from gurobipy import *
import argparse
import csv
import json
import os

# ----------------------------------------------------------------------
# SETTINGS
# ----------------------------------------------------------------------
DATA_FOLDER = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler\FT06 DataSet"
FILE = "ft06_vdata.txt"                     # instance to schedule
PREDICTION_FOLDER = DATA_FOLDER + r"\Machine Learning Output"   # the ML writes ml_R2.csv, ml_R3.csv ... here
PREDICTION_PREFIX = "ml_R"

MAINT_DURATION = 30                        # minutes per maintenance block  <- choose here
MAINT_PENALTY = 1000                       # 1000 = maintain only when there is no good alternative
TIME_LIMIT = 300                           # seconds per solve
OUTPUT_FOLDER = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler\output"

# Tolerance level of each job: the SAME as in Plant Sim's Init
# (tight 0.012, medium 0.018, loose 0.024).
# Only shown in the printout, for information: the matrix already says it all.
JOB_LEVEL = {1: "loose", 2: "tight", 3: "medium", 4: "loose", 5: "tight", 6: "medium"}


# ----------------------------------------------------------------------
# READ THE INSTANCE (same reader as jobshop_gurobi_maint.py)
# ----------------------------------------------------------------------
def read_file(filename):
    """Returns n (jobs), m (machines) and the job list:
        jobs["j1"]["op1"] = {"choices": {machine: duration, ...}}"""
    with open(os.path.join(DATA_FOLDER, filename), "r") as file:
        lines = [l for l in file.read().splitlines() if l.strip()]   # skip empty lines

    header = lines[0].split()
    n = int(header[0])                      # total no. of jobs
    m = int(header[1])                      # total no. of machines

    numbers = [int(v) for l in lines[1:] for v in l.split()]
    pos = 0

    jobs = {}
    for j in range(1, n + 1):
        job = {}
        jobs[f"j{j}"] = job
        n_ops = numbers[pos]                # no. of operations of this job
        pos += 1
        for h in range(1, n_ops + 1):
            k = numbers[pos]                # no. of machines this operation may use
            pos += 1
            choices = {}
            for _ in range(k):
                choices[numbers[pos]] = numbers[pos + 1]   # machine: duration
                pos += 2
            job[f"op{h}"] = {"choices": choices}
    return n, m, jobs


# ----------------------------------------------------------------------
# NEW: READ THE ML PREDICTION (newest round)
# ----------------------------------------------------------------------
def latest_prediction_file():
    """Returns (round number, file name) of the ml_RN.csv with the
    highest N in PREDICTION_FOLDER, or (None, None) if there is none."""
    best_round, best_name = None, None
    for name in os.listdir(PREDICTION_FOLDER):
        if name.startswith(PREDICTION_PREFIX) and name.lower().endswith(".csv"):
            number = name[len(PREDICTION_PREFIX):-4]        # "ml_R3.csv" -> "3"
            if number.isdigit() and (best_round is None or int(number) > best_round):
                best_round, best_name = int(number), name
    return best_round, best_name


def read_prediction(n, m, choice=None):
    """Returns (round number, file name, pred) with
        pred[k][j] = 1 if machine k is predicted bad for job j, else 0.
    A machine missing from the file counts as good for every job.
    choice: None = newest ml_RN.csv ; a file name (e.g. "ml_R3.csv") ;
            "NONE" = no prediction.
    No file -> round 1, every machine good for every job."""
    pred = {k: {j: 0 for j in range(1, n + 1)} for k in range(1, m + 1)}

    if choice is None:
        round_no, name = latest_prediction_file()
    elif choice.upper() == "NONE":
        round_no, name = None, None
    else:
        name = choice
        number = name[len(PREDICTION_PREFIX):-4]           # "ml_R3.csv" -> "3"
        if not (name.startswith(PREDICTION_PREFIX) and number.isdigit()):
            raise ValueError(f"{name}: expected a name like {PREDICTION_PREFIX}3.csv")
        round_no = int(number)
    if name is None:
        print(f"No prediction used: round 1, every combination counts as good.")
        return 1, None, pred

    with open(os.path.join(PREDICTION_FOLDER, name), newline="") as f:
        for row in csv.DictReader(f):
            row = {key.strip().upper(): v.strip() for key, v in row.items()}   # tolerate spaces / small letters
            k = int(row["MACHINE"])
            if not 1 <= k <= m:
                raise ValueError(f"{name}: machine {k} does not exist (1 ... {m})")
            for j in range(1, n + 1):
                pred[k][j] = int(row[f"J{j}"])             # column J1 ... J6
    return round_no, name, pred


# ----------------------------------------------------------------------
# NEW: WHICH COMBINATIONS ARE PREDICTED BAD
# ----------------------------------------------------------------------
def build_bad(jobs, pred):
    """bad[j, h, k] = 1 if operation (j, h) on machine k is predicted bad,
    for every ALLOWED machine k of that operation (0 = predicted good)."""
    bad = {}
    for jkey in jobs:
        j = int(jkey[1:])
        for hkey in jobs[jkey]:
            h = int(hkey[2:])
            for k in jobs[jkey][hkey]["choices"]:
                bad[j, h, k] = pred[k][j]       # row Mk, column Jj of the matrix
    return bad


# ----------------------------------------------------------------------
# PRINTOUT (to check the inputs by hand)
# ----------------------------------------------------------------------
def show_inputs(round_no, name, n, m, jobs, pred, bad):
    print("=== INPUTS ===")
    print(f"Instance   : {FILE} ({n} jobs x {m} machines)")
    print(f"Prediction : {name if name else 'none'}")
    print(f"Round      : {round_no}")
    print()
    print("ML prediction, machine x job (1 = predicted bad):")
    print("         " + "".join(f"J{j:<8}" for j in range(1, n + 1)))
    print("         " + "".join(f"{JOB_LEVEL[j]:<9}" for j in range(1, n + 1)))
    for k in range(1, m + 1):
        print(f"  M{k}     " + "".join(f"{pred[k][j]:<9}" for j in range(1, n + 1)))
    print()

    print("=== PREDICTED-BAD COMBINATIONS ===")
    print(f"{'Operation':<10} {'Tol':<7} {'Machine':<8} {'Other allowed machines':<30} Verdict")
    forced = set()                          # machines that MUST be maintained
    n_bad = 0
    for jkey in jobs:
        j = int(jkey[1:])
        for hkey in jobs[jkey]:
            h = int(hkey[2:])
            allowed = list(jobs[jkey][hkey]["choices"])
            for k in allowed:
                if bad[j, h, k] == 0:
                    continue
                n_bad += 1
                others = [o for o in allowed if o != k]
                text = ", ".join(f"M{o} {'BAD' if bad[j, h, o] else 'ok'}" for o in others) or "none"
                good_others = [o for o in others if bad[j, h, o] == 0]
                if good_others:
                    verdict = "can reroute"
                elif not others:
                    verdict = f"NO alternative -> M{k} must be maintained"
                    forced.add(k)
                else:
                    names = ", ".join(f"M{o}" for o in allowed)
                    verdict = f"all alternatives bad -> one of {names} must be maintained"
                print(f"J{j}-op{h:<5} {JOB_LEVEL[j]:<7} M{k:<7} {text:<30} {verdict}")
    if n_bad == 0:
        print("  none: every combination is predicted good")
    print()
    print("Machines that must be maintained (no alternative):",
          ", ".join(f"M{k}" for k in sorted(forced)) if forced else "none")


# ----------------------------------------------------------------------
# MODEL AND SOLVE
#   bad[j, h, k] = 1 : operation (j, h) on machine k is predicted bad
#   (all 0 = schedule without any prediction, for comparison)
#   maint_first = True : block at the start ; False : block anywhere
# ----------------------------------------------------------------------
def solve(n, m, jobs, bad, maint_first):
    ops = [(int(j[1:]), int(h[2:])) for j in jobs for h in jobs[j]]

    def ch(j, h):                            # allowed machines of operation (j, h)
        return jobs[f"j{j}"][f"op{h}"]["choices"]

    def last_op(j):                          # number of operations of job j
        return len(jobs[f"j{j}"])

    D = MAINT_DURATION

    # MODEL
    model = Model("JobShopCombo")
    model.Params.OutputFlag = 0              # 1 = show Gurobi's progress log
    model.Params.TimeLimit = TIME_LIMIT

    # DECISION VARIABLES
    # Start time of each operation
    x = model.addVars(ops, vtype=GRB.CONTINUOUS, lb=0, name="x")

    # Which machine each operation runs on: z[j, h, k] = 1 if on machine k
    z = {}
    for (j, h) in ops:
        for k in ch(j, h):
            z[j, h, k] = model.addVar(vtype=GRB.BINARY, name=f"z_{j}_{h}_M{k}")

    # Processing time = duration on the chosen machine
    p = {(j, h): quicksum(d * z[j, h, k] for k, d in ch(j, h).items()) for (j, h) in ops}

    # Order between 2 operations of different jobs that may use the same machine
    y = {}
    for a in range(len(ops)):
        j, h = ops[a]
        for b in range(a + 1, len(ops)):
            j2, h2 = ops[b]
            if j != j2 and set(ch(j, h)) & set(ch(j2, h2)):
                y[j, h, j2, h2] = model.addVar(vtype=GRB.BINARY, name=f"y_{j}_{h}_{j2}_{h2}")

    # NEW: maint[k] = 1 if machine k is maintained this round (Gurobi decides)
    maint = model.addVars(range(1, m + 1), vtype=GRB.BINARY, name="maint")

    # Big M: longer than any possible schedule
    M = sum(max(ch(j, h).values()) for (j, h) in ops) + D * m

    # CONSTRAINTS
    # 0. Every operation runs on exactly one of its allowed machines
    for (j, h) in ops:
        model.addConstr(quicksum(z[j, h, k] for k in ch(j, h)) == 1)

    # 1. Operation sequence within each job
    for (j, h) in ops:
        if h < last_op(j):
            model.addConstr(x[j, h + 1] >= x[j, h] + p[j, h])

    # 2. Operations on the same machine cannot overlap (only if both are on machine k)
    for (j, h, j2, h2), y_var in y.items():
        for k in set(ch(j, h)) & set(ch(j2, h2)):
            p1 = ch(j, h)[k]
            p2 = ch(j2, h2)[k]
            both_off = 2 - z[j, h, k] - z[j2, h2, k]
            model.addConstr(x[j, h] + p1 <= x[j2, h2] + M * (1 - y_var) + M * both_off)
            model.addConstr(x[j2, h2] + p2 <= x[j, h] + M * y_var + M * both_off)

    # 3. NEW: a predicted-bad combination only on a maintained machine
    #    bad = 1 : z can only be 1 if maint = 1
    for (j, h) in ops:
        for k in ch(j, h):
            if bad[j, h, k] == 1:
                model.addConstr(z[j, h, k] <= maint[k])

    # NEW: start time of the maintenance block on each machine (only used if maint = 1)
    s = model.addVars(range(1, m + 1), vtype=GRB.CONTINUOUS, lb=0, name="s")

    # 4. NEW: maintenance block on every maintained machine
    #    off = 0 only if the operation is on machine k AND k is maintained;
    #    otherwise the M * off terms switch the constraint off
    for (j, h) in ops:
        for k in ch(j, h):
            off = (1 - z[j, h, k]) + (1 - maint[k])
            if maint_first:
                # [1] block at the start: every operation on machine k starts after it
                model.addConstr(x[j, h] >= s[k] + D - M * off)
            else:
                # [2] block anywhere: it goes before OR after each operation on machine k
                #     w = 1: block before the operation ; w = 0: block after it
                w = model.addVar(vtype=GRB.BINARY, name=f"w_M{k}_{j}_{h}")
                if bad[j, h, k] == 1:
                    w.LB = 1                 # predicted bad -> only AFTER the block (new tool)
                model.addConstr(s[k] + D <= x[j, h] + M * (1 - w) + M * off)
                model.addConstr(x[j, h] + ch(j, h)[k] <= s[k] + M * w + M * off)
    if maint_first:
        for k in range(1, m + 1):
            model.addConstr(s[k] == 0)       # [1]: nothing before the block, so it starts at 0

    # 5. Makespan: after the last operation of every job, and after every block
    Cmax = model.addVar(vtype=GRB.CONTINUOUS, lb=0, name="Cmax")
    for j in range(1, n + 1):
        L = last_op(j)
        model.addConstr(Cmax >= x[j, L] + p[j, L])
    for k in range(1, m + 1):
        model.addConstr(Cmax >= s[k] + D - M * (1 - maint[k]))

    # OBJECTIVE: shortest makespan, but every maintenance "costs" MAINT_PENALTY
    model.setObjective(Cmax + MAINT_PENALTY * quicksum(maint[k] for k in range(1, m + 1)), GRB.MINIMIZE)
    model.optimize()

    if model.SolCount == 0:
        raise RuntimeError(f"no solution found (status {model.Status})")

    # RESULTS
    maintained = [k for k in range(1, m + 1) if maint[k].X > 0.5]
    rows = []                                # job, operation, machine, duration, start
    for (j, h) in ops:
        k = max(ch(j, h), key=lambda mach: z[j, h, mach].X)   # the machine with z = 1
        rows.append([j, h, k, ch(j, h)[k], round(x[j, h].X)])
    for k in maintained:
        rows.append([0, 0, k, D, round(s[k].X)])   # maintenance row: job 0, operation 0

    # order on each machine, by start time (maintenance first)
    for mach in range(1, m + 1):
        on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: (r[4], r[0] != 0))
        for i, r in enumerate(on_m, start=1):
            r.append(i)

    status = "optimal" if model.Status == GRB.OPTIMAL else f"time limit (gap {model.MIPGap:.1%})"
    makespan = max(r[4] + r[3] for r in rows)
    return {"rows": rows, "maintained": maintained, "makespan": makespan, "maint_first": maint_first,
            "status": status, "time": model.Runtime, "ops": ops, "last_op": last_op}


# ----------------------------------------------------------------------
# PRINTOUT OF ONE OPTION
# ----------------------------------------------------------------------
def block_of(res, k):
    """(start, end) of machine k's maintenance block in this schedule."""
    r = [r for r in res["rows"] if r[0] == 0 and r[2] == k][0]
    return r[4], r[4] + r[3]


def before_block(res, k):
    """Operations that run on machine k BEFORE its block (worn tool)."""
    start, _ = block_of(res, k)
    return [r for r in res["rows"] if r[0] != 0 and r[2] == k and r[4] < start]


def reason_of(jobs, bad, res, k):
    """Why machine k is maintained in this schedule (text)."""
    def allowed(j, h):
        return list(jobs[f"j{j}"][f"op{h}"]["choices"])
    risky = [(j, h) for (j, h) in res["ops"] if k in allowed(j, h) and bad[j, h, k] == 1]
    forced = [f"J{j}-op{h}" for (j, h) in risky if all(bad[j, h, o] == 1 for o in allowed(j, h))]
    return ("forced by " + ", ".join(forced) + ": no good machine") if forced else "chosen by Gurobi"


def show_option(title, n, m, jobs, bad, res):
    rows = res["rows"]
    where = {(r[0], r[1]): r[2] for r in rows if r[0] != 0}      # chosen machine per operation
    maintained = res["maintained"]

    def allowed(j, h):
        return list(jobs[f"j{j}"][f"op{h}"]["choices"])

    print()
    print("#" * 70)
    print(f"# {title}")
    print("#" * 70)
    print()
    print("=== MAINTENANCE DECISION ===")
    for k in range(1, m + 1):
        risky = [(j, h) for (j, h) in res["ops"] if k in allowed(j, h) and bad[j, h, k] == 1]
        if k in maintained:
            reason = reason_of(jobs, bad, res, k)
            start, end = block_of(res, k)
            print(f"  M{k} : MAINTAINED at {start}-{end} min  ({reason})")
            before = before_block(res, k)
            if before:
                text = ", ".join(f"J{r[0]}-op{r[1]} ({JOB_LEVEL[r[0]]})" for r in before)
                print(f"       at risk, worn tool before the block (predicted good): {text}")
        elif risky:
            print(f"  M{k} : not maintained  ({len(risky)} risky operations moved to good machines)")
        else:
            print(f"  M{k} : not needed")

    print()
    print("=== WHERE THE RISKY OPERATIONS WENT ===")
    for (j, h) in res["ops"]:
        bad_on = [k for k in allowed(j, h) if bad[j, h, k] == 1]
        if not bad_on:
            continue
        k = where[j, h]
        if bad[j, h, k] == 1:
            note = "after maintenance"
        else:
            note = "avoided " + ", ".join(f"M{b}" for b in bad_on)
        print(f"  J{j}-op{h:<3} -> M{k}   ({note})")

    print()
    print("=== SCHEDULE PER MACHINE ===")
    for mach in range(1, m + 1):
        on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: r[5])
        text = "  ".join("MAINT" if r[0] == 0 else f"J{r[0]}-{r[1]}" for r in on_m)
        print(f"  M{mach}: {text}")

    print()
    print(f"Makespan: {res['makespan']}   [{res['status']}, {res['time']:.1f} s]")

    # CHECKS
    problems = []
    for mach in range(1, m + 1):                                   # no overlaps
        on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: r[5])
        for a, b in zip(on_m, on_m[1:]):
            if a[4] + a[3] > b[4]:
                problems.append(f"overlap on M{mach}: {a} / {b}")
        if res["maint_first"] and mach in maintained and on_m[0][0] != 0:   # [1]: block first
            problems.append(f"M{mach}: maintenance is not first")
    start = {(r[0], r[1]): r for r in rows if r[0] != 0}           # job sequence
    for (j, h), r in start.items():
        if h < res["last_op"](j) and r[4] + r[3] > start[j, h + 1][4]:
            problems.append(f"job {j}: op {h + 1} starts before op {h} ends")
    for (j, h), k in where.items():                                # bad only after a block
        if bad[j, h, k] == 1:
            if k not in maintained:
                problems.append(f"J{j}-op{h} on M{k}: predicted bad, M{k} not maintained")
            elif start[j, h][4] < block_of(res, k)[1]:
                problems.append(f"J{j}-op{h} on M{k}: predicted bad, runs before the block")
    print("Checks  :", "all OK" if not problems else "")
    for pr in problems:
        print("   CHECK FAILED:", pr)


# ----------------------------------------------------------------------
# WRITE THE FILES FOR THE DASHBOARD
# ----------------------------------------------------------------------
def write_schedule(res, name):
    """One schedule in the dashboard's 6 columns, sorted by machine and order."""
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)
    path = os.path.join(OUTPUT_FOLDER, name)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["job", "operation", "machine", "duration", "start", "order"])
        w.writerows(sorted(res["rows"], key=lambda r: (r[2], r[5])))
    return path


def write_summary(round_no, pred_name, pred, jobs, bad, res0, res):
    """R<round>_Summary.json: what the dashboard shows next to the Gantt chart."""
    summary = {"round": round_no,
               "prediction_file": pred_name,
               "maint_duration": MAINT_DURATION,
               "makespan_without_prediction": res0["makespan"],
               "job_level": {f"J{j}": lvl for j, lvl in JOB_LEVEL.items()},
               "prediction": {},                 # machine x job matrix, filled below
               "schedule": {}}
    for k in sorted(pred):
        summary["prediction"][f"M{k}"] = [pred[k][j] for j in sorted(pred[k])]
    summary["schedule"] = {
        "makespan": res["makespan"],
        "status": res["status"],
        "maintained": {f"M{k}": {"start": block_of(res, k)[0],
                                 "end": block_of(res, k)[1],
                                 "reason": reason_of(jobs, bad, res, k),
                                 "before_block": [f"J{r[0]}-op{r[1]}" for r in before_block(res, k)]}
                       for k in res["maintained"]}}
    path = os.path.join(OUTPUT_FOLDER, f"R{round_no}_Summary.json")
    with open(path, "w") as f:
        json.dump(summary, f, indent=2)
    return path


# ----------------------------------------------------------------------
# RUN (only when this file is started directly, not when imported later)
# ----------------------------------------------------------------------
if __name__ == "__main__":
    # Optional settings from the command line (the dashboard's "Run scheduler" uses these).
    # Started from PyCharm without arguments, the SETTINGS above are used.
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, help="maintenance duration in minutes")
    parser.add_argument("--prediction", help='file name, e.g. ml_R3.csv, or NONE')
    args = parser.parse_args()
    if args.duration is not None:
        MAINT_DURATION = args.duration

    print(f"Settings: maintenance {MAINT_DURATION} min")
    n, m, jobs = read_file(FILE)
    round_no, name, pred = read_prediction(n, m, args.prediction)
    bad = build_bad(jobs, pred)
    show_inputs(round_no, name, n, m, jobs, pred, bad)

    print()
    print(f"Solving (maintenance {MAINT_DURATION} min) ...")
    no_bad = {key: 0 for key in bad}                       # same round WITHOUT any prediction
    res0 = solve(n, m, jobs, no_bad, False)
    res = solve(n, m, jobs, bad, False)                    # makespan-first: block anywhere

    show_option("SCHEDULE (makespan-first)", n, m, jobs, bad, res)

    blocks = ", ".join(f"M{k} {block_of(res, k)[0]}-{block_of(res, k)[1]}" for k in res["maintained"]) or "none"
    print()
    print("=" * 70)
    print(f"Without ML prediction : makespan {res0['makespan']}")
    print(f"With ML prediction    : makespan {res['makespan']}   maintenance: {blocks}")
    print()

    # FILES FOR THE DASHBOARD
    p1 = write_schedule(res, f"R{round_no}_Plan.csv")
    ps = write_summary(round_no, name, pred, jobs, bad, res0, res)
    print("Written:")
    for pth in (p1, ps):
        print("  " + os.path.abspath(pth))
    print("Send it from the dashboard's Scheduler page.")
