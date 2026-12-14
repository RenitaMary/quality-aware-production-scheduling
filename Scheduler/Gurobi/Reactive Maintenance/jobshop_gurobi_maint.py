"""
Job-shop scheduler WITH planned maintenance (Gurobi)
----------------------------------------------------
Built on jobshop_gurobi.py (same reader, same model: start times x,
machine choice z, order choices y, big-M, minimise Cmax).

New: reads flags.csv (written by the ML team, or by hand for now):

    Round,Machine,Maintenance
    3,1,0
    3,2,0
    3,3,1        <- M3 gets a maintenance block in round 3
    ...

Every machine with Maintenance = 1 gets one block of MAINT_DURATION minutes.
Where the block goes is set by MAINT_FIRST:

    True  -> a) before the machine's first part (start of the round).
                Every part on that machine gets the new tool (quality first).
    False -> b) anywhere Gurobi likes (shortest makespan).
                Parts drilled on it before the block still use the worn tool.

Output (in OUTPUT_FOLDER): <file>_R<round>_schedule.csv in the dashboard's
6 columns (job, operation, machine, duration, start, order). Maintenance
rows have job 0 and operation 0.
For comparison it also solves the same round WITHOUT maintenance and prints
both makespans, so you see what the maintenance costs in time.
"""

from gurobipy import *
import csv
import os

# ----------------------------------------------------------------------
# SETTINGS
# ----------------------------------------------------------------------
DATA_FOLDER = r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Scheduler\FT06 DataSet"
OUTPUT_FOLDER = "output"                    # schedules go here
FILE = "ft06_vdata.txt"                     # instance to schedule
FLAGS_FILE = "flags.csv"                    # in DATA_FOLDER, from the ML team
MAINT_DURATION = 30                         # minutes per maintenance block
MAINT_FIRST = True                          # True = a) quality first, False = b) makespan first
TIME_LIMIT = 300                            # seconds


# ----------------------------------------------------------------------
# READ AN INSTANCE (Hurink / fjsp format) - same as jobshop_gurobi.py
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
# NEW: READ flags.csv
# ----------------------------------------------------------------------
def read_flags(m):
    """Returns (round number, list of machines with Maintenance = 1).
    No flags file -> round 0, no maintenance."""
    path = os.path.join(DATA_FOLDER, FLAGS_FILE)
    if not os.path.exists(path):
        print(f"No {FLAGS_FILE} in {DATA_FOLDER}: scheduling without maintenance.")
        return 0, []

    round_no = 0
    flagged = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            row = {k.strip().lower(): v.strip() for k, v in row.items()}   # tolerate "Machine " / "machine"
            round_no = int(row["round"])
            machine = int(row["machine"])
            if int(row["maintenance"]) == 1:
                if not 1 <= machine <= m:
                    raise ValueError(f"{FLAGS_FILE}: machine {machine} does not exist (1 ... {m})")
                if machine not in flagged:  # at most one maintenance per machine per round
                    flagged.append(machine)
    return round_no, sorted(flagged)


# ----------------------------------------------------------------------
# MODEL AND SOLVE (flagged = machines that get a maintenance block)
# ----------------------------------------------------------------------
def solve(n, m, jobs, flagged, maint_first):
    ops = [(int(j[1:]), int(h[2:])) for j in jobs for h in jobs[j]]

    def ch(j, h):                            # allowed machines of operation (j, h)
        return jobs[f"j{j}"][f"op{h}"]["choices"]

    def last_op(j):                          # number of operations of job j
        return len(jobs[f"j{j}"])

    # MODEL
    model = Model("JobShopMaint")
    model.Params.TimeLimit = TIME_LIMIT
    model.Params.OutputFlag = 0              # 1 = show Gurobi's progress log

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

    # NEW: start time of the maintenance block on each flagged machine
    s = model.addVars(flagged, vtype=GRB.CONTINUOUS, lb=0, name="s")

    # Big M: longer than any possible schedule
    M = sum(max(ch(j, h).values()) for (j, h) in ops) + MAINT_DURATION * len(flagged)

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

    # 3. NEW: maintenance blocks
    for k in flagged:
        for (j, h) in ops:
            if k not in ch(j, h):
                continue                     # this operation can never be on machine k
            on_k = 1 - z[j, h, k]            # 0 if the operation is on machine k, 1 if not

            if maint_first:
                # a) block at the start: every operation on machine k starts after it
                model.addConstr(x[j, h] >= s[k] + MAINT_DURATION - M * on_k)
            else:
                # b) block anywhere: it goes before OR after each operation on machine k
                #    w = 1: block before the operation ; w = 0: block after it
                w = model.addVar(vtype=GRB.BINARY, name=f"w_M{k}_{j}_{h}")
                model.addConstr(s[k] + MAINT_DURATION <= x[j, h] + M * (1 - w) + M * on_k)
                model.addConstr(x[j, h] + ch(j, h)[k] <= s[k] + M * w + M * on_k)
        if maint_first:
            model.addConstr(s[k] == 0)       # nothing on the machine before it: start at 0

    # 4. Makespan: after the last operation of every job, and after every block
    Cmax = model.addVar(vtype=GRB.CONTINUOUS, lb=0, name="Cmax")
    for j in range(1, n + 1):
        L = last_op(j)
        model.addConstr(Cmax >= x[j, L] + p[j, L], name=f"makespan_{j}")
    for k in flagged:
        model.addConstr(Cmax >= s[k] + MAINT_DURATION, name=f"makespan_M{k}")

    model.setObjective(Cmax, GRB.MINIMIZE)
    model.optimize()

    if model.SolCount == 0:
        raise RuntimeError(f"no solution found (status {model.Status})")

    # SCHEDULE ROWS: job, operation, machine, duration, start
    rows = []
    for (j, h) in ops:
        k = max(ch(j, h), key=lambda mach: z[j, h, mach].X)   # the machine with z = 1
        rows.append([j, h, k, ch(j, h)[k], round(x[j, h].X)])
    for k in flagged:
        rows.append([0, 0, k, MAINT_DURATION, round(s[k].X)])  # maintenance row

    # order on each machine, by start time (maintenance included)
    for mach in range(1, m + 1):
        on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: (r[4], r[0] != 0))
        for i, r in enumerate(on_m, start=1):
            r.append(i)

    status = "optimal" if model.Status == GRB.OPTIMAL else f"time limit (gap {model.MIPGap:.1%})"
    return rows, status, model.Runtime, len(ops), last_op


# ----------------------------------------------------------------------
# CHECKS on the finished schedule
# ----------------------------------------------------------------------
def check(rows, m, n_ops, flagged, maint_first, last_op):
    problems = []
    if len(rows) != n_ops + len(flagged):
        problems.append(f"{len(rows)} rows, expected {n_ops + len(flagged)}")
    for mach in range(1, m + 1):                                   # no overlaps
        on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: r[5])
        for a, b in zip(on_m, on_m[1:]):
            if a[4] + a[3] > b[4]:
                problems.append(f"overlap on M{mach}: {a} / {b}")
        if maint_first and mach in flagged and on_m[0][0] != 0:    # block must be first
            problems.append(f"M{mach}: maintenance is not first")
    start = {(r[0], r[1]): r for r in rows if r[0] != 0}           # job sequence
    for (j, h), r in start.items():
        if h < last_op(j) and r[4] + r[3] > start[j, h + 1][4]:
            problems.append(f"job {j}: op {h + 1} starts before op {h} ends")
    return problems


# ----------------------------------------------------------------------
# RUN
# ----------------------------------------------------------------------
os.makedirs(OUTPUT_FOLDER, exist_ok=True)
n, m, jobs = read_file(FILE)
round_no, flagged = read_flags(m)
rule = "a) before the first part (quality first)" if MAINT_FIRST else "b) anywhere (makespan first)"

print(f"Instance : {FILE} ({n} jobs x {m} machines)")
print(f"Round    : {round_no}")
print(f"Flagged  : {', '.join('M' + str(k) for k in flagged) if flagged else 'none'}")
print(f"Placement: {rule}")

# schedule WITHOUT maintenance, only for comparison
rows0, status0, t0, _, _ = solve(n, m, jobs, [], MAINT_FIRST)
makespan0 = max(r[4] + r[3] for r in rows0)

# schedule WITH maintenance: this is the one that is written to file
rows, status, t, n_ops, last_op = solve(n, m, jobs, flagged, MAINT_FIRST)
makespan = max(r[4] + r[3] for r in rows)

base = FILE.replace(".txt", "")
path = os.path.join(OUTPUT_FOLDER, f"{base}_R{round_no}_schedule.csv")
with open(path, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["job", "operation", "machine", "duration", "start", "order"])
    w.writerows(sorted(rows, key=lambda r: (r[2], r[5])))

print()
print(f"Makespan without maintenance: {makespan0}  ({status0}, {t0:.2f} s)")
print(f"Makespan with maintenance   : {makespan}  ({status}, {t:.2f} s)")
print(f"Cost of maintenance         : +{makespan - makespan0} min")
print()
print("Operations per machine (with maintenance):")
for mach in range(1, m + 1):
    on_m = sorted([r for r in rows if r[2] == mach], key=lambda r: r[5])
    text = "  ".join("MAINT" if r[0] == 0 else f"J{r[0]}-{r[1]}" for r in on_m)
    print(f"  M{mach}: {text}")

problems = check(rows, m, n_ops, flagged, MAINT_FIRST, last_op)
print()
print("Checks:", "all OK" if not problems else "")
for pr in problems:
    print("   CHECK FAILED:", pr)
print(f"\nSchedule written to: {os.path.abspath(path)}")