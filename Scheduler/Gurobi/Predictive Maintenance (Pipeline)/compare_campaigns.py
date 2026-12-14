"""
compare_campaigns.py
--------------------
Compares closed-loop campaigns (Reactive maintenance, OMT predictions, RF predictions)
from the Round files that Plant Simulation saves. Works for any number of rounds.

Input : one folder per strategy, each holding that campaign's Round01.xlsx, Round02.xlsx, ...
        (sheets Parts and Maintenance, as saved by Plant Sim's EndSim).
Output: in OUTPUT_FOLDER
        Campaign_Comparison.xlsx         Summary, Per round, Bad operations
        1_cumulative_bad_operations.png / .pdf
        2_bad_operations_by_cause.png / .pdf
        3_makespan_per_round.png / .pdf
        4_cumulative_maintenances.png / .pdf
        Charts are sized for one IEEE column (8.9 cm wide) and have no title
        (the title goes in the figure caption). Use the .pdf files in Overleaf.

Cause of a bad operation (same rule as in the report):
    degradation part = WEAR_COEF x average degradation ; noise = deviation - degradation part
    degradation limit = tolerance / WEAR_COEF
    Degradation : average degradation >= limit (bad even without noise)
    Noise       : average degradation <  limit (good without noise)
Expected noise defects = sum over operations below their degradation limit of
    P(noise > tolerance - degradation part), noise ~ N(0, NOISE_SD)

Needs: pandas, openpyxl, matplotlib
"""

import math
import re
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# ----------------------------------------------------------------------
# SETTINGS
# ----------------------------------------------------------------------
BASE = Path(r"C:\Users\Daniver\OneDrive\Desktop\Y2_SP2\SSY226\Plant Sim\Data\Campaigns")

# name : folder with that campaign's Round files. The FIRST one is the baseline
# that the others are compared with. Add more lines for more strategies (e.g. RNN).
STRATEGIES = {
    "Reactive": BASE / "Campaign_Reactive",
    "OMT":      BASE / "Campaign_OMT",
    "RF":       BASE / "Campaign_RF",
}
OUTPUT_FOLDER = BASE / "Comparison"

WEAR_COEF = 0.030          # mm per unit degradation (Plant Sim OnExit)
NOISE_SD = 0.0015          # mm (Plant Sim OnExit)
MAX_ROUNDS = None          # e.g. 50 = use only rounds 1..50 of every campaign; None = all

COLOURS = {"Reactive": "#555555", "OMT": "#0072B2", "RF": "#E69F00"}   # others: matplotlib default

FIG_SIZE = (3.5, 2.4)      # inches: one IEEE column wide
plt.rcParams.update({"font.size": 8, "axes.labelsize": 8, "legend.fontsize": 7,
                     "xtick.labelsize": 7, "ytick.labelsize": 7, "lines.linewidth": 1.5,
                     "lines.markersize": 3, "pdf.fonttype": 42})


# ----------------------------------------------------------------------
# READ
# ----------------------------------------------------------------------
def read_campaign(folder: Path):
    """Parts and Maintenance of every Round file in the folder, with a Round column."""
    files = sorted(folder.glob("Round*.xlsx"), key=lambda f: int(re.findall(r"\d+", f.stem)[0]))
    if not files:
        raise FileNotFoundError(f"No Round*.xlsx in {folder}")
    parts, maint = [], []
    for f in files:
        r = int(re.findall(r"\d+", f.stem)[0])
        if MAX_ROUNDS and r > MAX_ROUNDS:
            continue
        p = pd.read_excel(f, sheet_name="Parts")
        p["Round"] = r
        parts.append(p)
        m = pd.read_excel(f, sheet_name="Maintenance")
        m["Round"] = r
        maint.append(m)
    parts = pd.concat(parts, ignore_index=True)
    maint = pd.concat(maint, ignore_index=True)
    parts["Bad"] = parts["Bad"].astype(bool)
    parts["Limit"] = parts["Tol"] / WEAR_COEF
    parts["WearPart"] = WEAR_COEF * parts["WearAvg"]
    parts["Noise"] = parts["Dev"] - parts["WearPart"]
    parts["Cause"] = ["Degradation" if w >= l else "Noise" for w, l in zip(parts["WearAvg"], parts["Limit"])]
    below = parts["WearAvg"] < parts["Limit"]
    margin = (parts["Tol"] - parts["WearPart"]) / NOISE_SD
    parts["pNoiseBad"] = [0.5 * math.erfc(x / math.sqrt(2)) if b else 0.0 for x, b in zip(margin, below)]
    return parts, maint


def analyse(parts, maint):
    rounds = sorted(parts["Round"].unique())
    bad = parts[parts["Bad"]]
    per = pd.DataFrame(index=rounds)
    per.index.name = "Round"
    per["Bad"] = bad.groupby("Round").size().reindex(rounds, fill_value=0)
    per["Maint"] = maint.groupby("Round").size().reindex(rounds, fill_value=0) if len(maint) else 0
    per["Makespan"] = parts.groupby("Round")["End Time"].max() / 60
    summary = {
        "Rounds": len(rounds),
        "Operations": len(parts),
        "Bad operations": len(bad),
        "  caused by degradation": int((bad["Cause"] == "Degradation").sum()),
        "  caused by noise": int((bad["Cause"] == "Noise").sum()),
        "Expected noise defects (chance)": round(parts["pNoiseBad"].sum(), 1),
        "Bad operations per round": round(len(bad) / len(rounds), 2),
        "Scrapped jobs": int(parts.groupby(["Round", "Job"])["Bad"].any().sum()),
        "Maintenances": int(per["Maint"].sum()),
        "Mean makespan (min)": round(per["Makespan"].mean(), 1),
        "Total makespan (min)": round(per["Makespan"].sum(), 1),
    }
    return per, summary, bad


# ----------------------------------------------------------------------
# EXCEL
# ----------------------------------------------------------------------
F = "Arial"
SIDE = Side(style="thin", color="BFBFBF")
BOX = Border(left=SIDE, right=SIDE, top=SIDE, bottom=SIDE)
HEAD = PatternFill("solid", fgColor="D9D9D9")


def header(ws, row, names, widths=None):
    for j, h in enumerate(names, 1):
        c = ws.cell(row, j, h)
        c.font = Font(name=F, bold=True)
        c.fill = HEAD
        c.border = BOX
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[row].height = 30
    for j, w in enumerate(widths or [], 1):
        ws.column_dimensions[ws.cell(1, j).column_letter].width = w


def cell(ws, row, col, value, fmt=None, left=False):
    c = ws.cell(row, col, value)
    c.font = Font(name=F)
    c.border = BOX
    c.alignment = Alignment(horizontal="left" if left else "center")
    if fmt:
        c.number_format = fmt
    return c


def write_excel(results, path):
    names = list(results)
    base = names[0]
    wb = Workbook()

    # Summary: metrics x strategies, then change vs the baseline (formulas)
    ws = wb.active
    ws.title = "Summary"
    others = names[1:]
    header(ws, 1, ["Metric"] + names + [f"{o} vs {base}" for o in others],
           [34] + [11] * len(names) + [14] * len(others))
    metrics = list(results[base][1])
    no_change = {"Rounds", "Operations", "Expected noise defects (chance)"}
    for i, mname in enumerate(metrics, start=2):
        cell(ws, i, 1, mname, left=True)
        for j, n in enumerate(names, start=2):
            v = results[n][1][mname]
            cell(ws, i, j, v, "0.0" if isinstance(v, float) else "0")
        bcol = ws.cell(1, 2).column_letter
        for k, o in enumerate(others):
            col = 2 + len(names) + k
            ocol = ws.cell(1, 2 + names.index(o)).column_letter
            if mname in no_change:
                cell(ws, i, col, "")
            else:
                cell(ws, i, col, f'=IF({bcol}{i}=0,"",({ocol}{i}-{bcol}{i})/{bcol}{i})', "+0%;-0%;0%")
    ws.freeze_panes = "B2"

    # Per round
    ws = wb.create_sheet("Per round")
    cols = ["Round"] + [f"{n} bad" for n in names] + [f"{n} maint." for n in names] + \
           [f"{n} makespan (min)" for n in names]
    header(ws, 1, cols, [8] + [10] * len(names) * 2 + [12] * len(names))
    all_rounds = sorted(set().union(*[set(results[n][0].index) for n in names]))
    for i, r in enumerate(all_rounds, start=2):
        cell(ws, i, 1, int(r))
        for g, key in enumerate(["Bad", "Maint", "Makespan"]):
            for j, n in enumerate(names):
                per = results[n][0]
                v = per.at[r, key] if r in per.index else None
                cell(ws, i, 2 + g * len(names) + j, None if v is None else float(v), "0" if key != "Makespan" else "0.0")
    ws.freeze_panes = "B2"

    # Bad operations (wear part and noise as formulas)
    ws = wb.create_sheet("Bad operations")
    header(ws, 1, ["Strategy", "Round", "Operation", "Machine", "Tolerance (mm)", "Avg degradation", "Degradation limit",
                   "Degradation part (mm)", "Noise (mm)", "Deviation (mm)", "Cause"],
           [10, 7, 10, 9, 11, 9, 9, 13, 12, 13, 8])
    i = 2
    for n in names:
        b = results[n][2].sort_values(["Round", "Start Time"])
        for _, x in b.iterrows():
            vals = [n, int(x["Round"]), f"J{int(x['Job'])}-{int(x['Operation'])}", x["Machine"],
                    float(x["Tol"]), float(x["WearAvg"]), f"=E{i}/{WEAR_COEF}", f"={WEAR_COEF}*F{i}",
                    f"=J{i}-H{i}", float(x["Dev"]), f'=IF(F{i}>=G{i},"Degradation","Noise")']
            fmts = [None, "0", None, None, "0.000", "0.0000", "0.0", "0.000000", "0.000000", "0.000000", None]
            for j, (v, fm) in enumerate(zip(vals, fmts), start=1):
                cell(ws, i, j, v, fm)
            i += 1
    ws.freeze_panes = "A2"
    wb.save(path)


# ----------------------------------------------------------------------
# CHARTS
# ----------------------------------------------------------------------
def style(ax, xlabel, ylabel):
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.grid(axis="y", color="#e5e5e5", linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def save(fig, path):
    """Same chart as .png (to look at) and .pdf (for Overleaf)."""
    fig.tight_layout(pad=0.3)
    fig.savefig(path.with_suffix(".png"), dpi=300)
    fig.savefig(path.with_suffix(".pdf"))
    plt.close(fig)


def line_chart(results, key, cumulative, ylabel, path):
    fig, ax = plt.subplots(figsize=FIG_SIZE)
    many = max(len(results[n][0]) for n in results) > 20
    for n, (per, summ, _) in results.items():
        y = per[key].cumsum() if cumulative else per[key]
        label = f"{n} (total {y.iloc[-1]:.0f})" if cumulative else f"{n} (mean {y.mean():.1f})"
        ax.plot(per.index, y, label=label, color=COLOURS.get(n),
                marker=None if many else "o")
    style(ax, "Round", ylabel)
    if cumulative:
        ax.legend(frameon=False)
    else:                      # lines cross everywhere: legend above the plot
        ax.legend(frameon=False, ncol=len(results), loc="lower center",
                  bbox_to_anchor=(0.5, 1.0), handlelength=1.5, columnspacing=1.0)
    if not many:
        ax.set_xticks(sorted(set().union(*[set(results[n][0].index) for n in results])))
    save(fig, path)


def cause_chart(results, path):
    names = list(results)
    wear = [results[n][1]["  caused by degradation"] for n in names]
    noise = [results[n][1]["  caused by noise"] for n in names]
    fig, ax = plt.subplots(figsize=FIG_SIZE)
    x = list(range(len(names)))
    ax.bar(x, wear, width=0.55, color="#C0392B", label="Caused by degradation")
    ax.bar(x, noise, width=0.55, bottom=wear, color="#F1A9A0", label="Caused by noise",
           edgecolor="white", linewidth=1.5)
    top = max(w + nz for w, nz in zip(wear, noise)) or 1
    for i, (w, nz) in enumerate(zip(wear, noise)):
        if w >= 0.08 * top:                       # number inside each part, if it fits
            ax.text(i, w / 2, f"{w}", ha="center", va="center", color="white", fontsize=7)
        if nz >= 0.08 * top:
            ax.text(i, w + nz / 2, f"{nz}", ha="center", va="center", color="black", fontsize=7)
        ax.text(i, w + nz + 0.02 * top, f"{w + nz}", ha="center", va="bottom",
                fontsize=8, fontweight="bold")
    ax.set_ylim(0, top * 1.2)
    ax.set_xticks(x, names)
    style(ax, "", "Bad operations")
    from matplotlib.patches import Patch       # legend boxes without the white gap line
    ax.legend(handles=[Patch(color="#C0392B", label="Caused by degradation"),
                       Patch(color="#F1A9A0", label="Caused by noise")], frameon=False)
    save(fig, path)


# ----------------------------------------------------------------------
# RUN
# ----------------------------------------------------------------------
if __name__ == "__main__":
    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, folder in STRATEGIES.items():
        parts, maint = read_campaign(Path(folder))
        results[name] = analyse(parts, maint)
        print(f"{name:<10} {results[name][1]['Rounds']} rounds read from {folder}")

    print()
    table = pd.DataFrame({n: results[n][1] for n in results})
    print(table.to_string())

    write_excel(results, OUTPUT_FOLDER / "Campaign_Comparison.xlsx")
    line_chart(results, "Bad", True, "Total bad operations so far",
               OUTPUT_FOLDER / "1_cumulative_bad_operations.png")
    cause_chart(results, OUTPUT_FOLDER / "2_bad_operations_by_cause.png")
    line_chart(results, "Makespan", False, "Makespan (min)",
               OUTPUT_FOLDER / "3_makespan_per_round.png")
    line_chart(results, "Maint", True, "Total maintenances so far",
               OUTPUT_FOLDER / "4_cumulative_maintenances.png")
    print(f"\nWritten to {OUTPUT_FOLDER}")