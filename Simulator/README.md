# PlantSim – FT06 job-shop simulation

Plant Simulation model of the FT06 job shop (6 jobs × 6 operations on 6 machines) with machine degradation, part quality and maintenance. One simulation run = one **round**: the model executes a given schedule and records the sensor data and the quality of every part.

## Files

| File | What it is |
|---|---|
| `FT06 Tol V1.spp` | The Plant Simulation model (frame `.Models.Model`) |
| `plantsim_control.py` | Python remote control for the model (open, reset, play, pause, set noise variant) via COM; used by the dashboard |
| `Data/FT06/schedule.txt` | Schedule the model runs: `Job, Operation, Machine, Duration, Start, Order` (tab-separated, minutes) |
| `Data/FT06/MachineState.txt` | Machine state at the start of the round: wear, temperature, wear rate, counters |
| `Data/FT06/control.txt` | Control value read at Reset (`0` = continue from `MachineState.txt`) |
| `Data/MachineState_start.txt` | Common start state (all machines new, wear 0) used for every closed-loop experiment |

## Model in short

- **Degradation:** every machine wears at its own rate, also while idle. Wear is reset to 0 by maintenance (30 min).
- **Quality:** part deviation = 0.030 mm × wear + noise, noise ~ N(0, 0.0015 mm).
- **Tolerances:** tight 0.012 mm (J2, J5), medium 0.018 mm (J3, J6), loose 0.024 mm (J1, J4). A part outside its tolerance is **bad**.
- **Noise:** set by the random numbers variant; the same variant gives the same noise (used to compare cases fairly).

## One round

1. Put the schedule in `Data/FT06/schedule.txt` and the start state in `Data/FT06/MachineState.txt`.
2. **Reset** (reads `control.txt` and `schedule.txt`), then **Start**.
3. When the round is done the model writes:
   - `Data/FT06/Rounds/RoundNN.xlsx` – sheets `MachineState`, `M1`–`M6` (sensor readings: temperature, load, vibration, sound), `Maintenance`, `Parts` (deviation, tolerance, bad/good for every operation)
   - an updated `MachineState.txt` (start state of the next round)
   - `status.txt` (`done`) and `live_*.txt` (for the live dashboard)

These outputs are created by the model and are not stored in the repository.

## Remote control

```
python plantsim_control.py "<path>\FT06 Tol V1.spp" ".Models.Model"
```
Commands (sent by the dashboard): `status`, `reset`, `play`, `pause`, `fast`, `normal`, `variant N`, `close`. Needs Windows, Plant Simulation and `pywin32`.

## Before running on another computer

The model reads and writes its txt/xlsx files in a fixed folder. Change that folder inside the model to the local path of `Data/FT06` before running.
