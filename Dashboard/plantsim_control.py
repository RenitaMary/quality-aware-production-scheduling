r"""
Plant Simulation remote control for the dashboard
--------------------------------------------------
Started by the dashboard's "Open Plant Simulation" button, with the Scheduler's
Python (that one has pywin32). It:
  1. opens Plant Simulation (visible) and loads the model,
  2. keeps it under control and waits for commands from the dashboard
     on localhost (port PORT), one command at a time:
        status   -> open / running or stopped
        reset    -> Reset   (runs Init: reads control.txt, schedule.txt)
        play     -> Start / continue
        pause    -> Stop (Play continues from there)
        fast     -> fast speed       (experimental, see SPEED_CODE)
        normal   -> watchable speed  (experimental, see SPEED_CODE)
        close    -> close Plant Simulation and end this helper

Usage (normally done by the dashboard):
    python plantsim_control.py "<model.spp>" "<frame, e.g. .Models.Model>"
"""

import sys
import time
from multiprocessing.connection import Listener

import win32com.client

PORT = 6017
AUTHKEY = b"ft06-dashboard"

# Speed switch: SimTalk sent to Plant Sim. The attribute names differ between
# Plant Sim versions; each line is tried in turn until one works.
SPEED_CODE = {
    "fast": ["{ev}.RealTime := false", "{ev}.Speed := 1000000"],
    "normal": ["{ev}.RealTime := true", "{ev}.RealTimeScale := 10"],
}


def main():
    model = sys.argv[1]
    frame = sys.argv[2] if len(sys.argv) > 2 else ".Models.Model"
    ev = frame + ".EventController"

    listener = Listener(("127.0.0.1", PORT), authkey=AUTHKEY)   # fails if a helper already runs

    ps = win32com.client.Dispatch("Tecnomatix.PlantSimulation.RemoteControl")
    ps.SetVisible(True)
    try:
        ps.SetTrustModels(True)
    except Exception:
        pass
    ps.LoadModel(model)
    print(f"Plant Simulation open, model {model}. Waiting for commands on port {PORT}.")

    def running():
        try:
            return bool(ps.IsSimulationRunning())
        except Exception:
            return False

    while True:
        try:
            conn = listener.accept()            # the dashboard's quick "is anyone there?" check
            cmd = conn.recv()                   # connects and closes at once: just ignore it
        except Exception:
            continue
        with conn:
            try:
                if cmd == "status":
                    answer = {"ok": True, "running": running()}
                elif cmd == "reset":
                    ps.ResetSimulation(ev)
                    answer = {"ok": True, "msg": "Reset done (Init ran)."}
                elif cmd == "play":
                    ps.StartSimulation(ev)
                    answer = {"ok": True, "msg": "Running."}
                elif cmd == "pause":
                    ps.StopSimulation()
                    answer = {"ok": True, "msg": "Paused. Play continues from here."}
                elif cmd in SPEED_CODE:
                    errors = []
                    for code in SPEED_CODE[cmd]:
                        try:
                            ps.ExecuteSimTalk(code.format(ev=ev))
                            answer = {"ok": True, "msg": f"Speed set to {cmd} ({code.format(ev=ev)})."}
                            break
                        except Exception as e:
                            errors.append(f"{code.format(ev=ev)}: {e}")
                    else:
                        answer = {"ok": False, "msg": "Speed could not be set:\n" + "\n".join(errors)}
                elif cmd == "close":
                    conn.send({"ok": True, "msg": "Plant Simulation closed."})
                    break
                else:
                    answer = {"ok": False, "msg": f"Unknown command {cmd!r}"}
            except Exception as e:
                answer = {"ok": False, "msg": f"{cmd} failed: {e}"}
            conn.send(answer)

    listener.close()
    try:
        if running():
            ps.StopSimulation()
        ps.CloseModel()
    except Exception:
        pass
    try:
        ps.Quit()
    except Exception:
        pass
    time.sleep(0.5)


if __name__ == "__main__":
    main()
