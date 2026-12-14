
# Random Forest (RF)

## Overview
The Random Forest model predicts the maximum absolute product deviation of each machine in the subsequent production round using historical sensor measurements.

## Installation

Install the required Python packages:

```bash
pip install numpy pandas scikit-learn openpyxl joblib matplotlib jupyter
```

## Training
1. Download the Reactive Maintenance dataset.
2. Update the dataset path in the Jupyter notebook.
3. Run the notebook cells sequentially.
4. The trained model, evaluation results and quality prediction matrices are saved in the results folder.

## Prediction Using the Trained Model
1. Load the saved deployment model.
2. Place the new production round Excel file in the New_Data folder.
3. Update the input filename in the prediction code.
4. Run the prediction cells.

Retraining is not required for generating predictions using the saved model.

## Output
A 6 × 6 machine-job quality matrix is generated and saved as a CSV file.

- Rows: Machines (M1–M6)
- Columns: Jobs (J1–J6)
- 0: Predicted good quality
- 1: Predicted bad quality

The generated matrix is provided to the production scheduler.
