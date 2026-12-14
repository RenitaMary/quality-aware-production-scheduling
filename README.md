# Quality-Aware Production Scheduling from Machine Degradation Data

## Project Overview

This project investigates the integration of machine learning, machine degradation monitoring and production scheduling to improve product quality while considering production efficiency and maintenance requirements.

Historical sensor measurements are used to predict product-machine quality before processing. The predictions are integrated into the production scheduler to support machine allocation and maintenance decisions.

## Project Components

- Machine Degradation Simulator
- Machine Learning
  - Random Forest (RF)
  - Optimal Model Tree (OMT)
  - Recurrent Neural Network (RNN)
- Dashboard
- Production Scheduling
  - Gurobi (MILP)
  - CP-SAT
  - Z3
- Datasets and Results

## Datasets

Two datasets were generated using Siemens Tecnomatix Plant Simulation:

- Reactive Maintenance - 100 production rounds
- Run-to-Failure - 20 production rounds

## Installation

Install the Python dependencies using:

```bash
pip install -r requirements.txt
```

Gurobi Optimizer and a valid license are required for Gurobi-based optimization. Siemens Tecnomatix Plant Simulation is required to run the simulator.

## Execution

1. Generate or obtain the production round data.
2. Run the machine learning implementation.
3. Generate the machine-job quality prediction matrix.
4. Provide the prediction matrix to the scheduler.
5. Execute the generated schedule in the simulator.
6. Repeat the process for subsequent production rounds.

Refer to the README files in the respective folders for implementation-specific instructions.
