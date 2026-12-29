---
type: template collection
tags: [template]
---

# Analysis detail templates

Blocks to paste into section 6 of a research note.

## Experiment

```
- **Question**: 
- **Conditions**: (groups or settings, controls)
- **Materials and equipment**: (with versions, lots or settings)
- **Replicates**: n=___ (biological / technical / repeated runs)
- **Procedure**: 
- **Changes from the plan**: 

| Condition | n | Result (mean ± SD) | Difference (95% CI) |
|---|---|---|---|
| control | | | |
| | | | |

- **What went wrong**: 
- **Conclusion**: 
```

## Modeling and simulation

```
- **Software**: 
- **Data or inputs**: (file and version)
- **Model**: (equations or structure, assumptions)
- **Parameters**: (value, unit, source)
- **Fitting or solver settings**: 

| Model | Fit or error | Compared with reference | Notes |
|---|---|---|---|
| reference | | | |
| | | | |

- **Checks**: residuals [ ] / sensitivity [ ] / external data [ ]
- **Conclusion**: chosen model = ___ / next = ___
```

## Machine learning

```
- **Task**: (classification / regression / survival / time series)  **Target**: 
- **Data**: N=___, features=___ / split: (random, by time, by subject)
- **Class imbalance**: 
- **Preprocessing**: 
- **Models and hyperparameters**: 
- **Validation**: (k-fold / temporal / external)

| Model | AUROC | AUPRC | Sensitivity | Specificity | Brier |
|---|---|---|---|---|---|
| baseline | | | | | |
| proposed | | | | | |

- **Interpretation**: 
- **To reproduce**: seed=___ / code: `___` / commit: ___
```

## Statistics

```
- **Design**: 
- **Sample**: N=___ (___ vs ___)
- **Primary outcome**: ___  **Method**: ___
- **Confounding**: (covariates, matching, weighting)

| Comparison | Effect size (95% CI) | p |
|---|---|---|
| | | |

- **Assumptions checked**: 
- **Sensitivity analysis**: 
- **Conclusion**: 
```

## Literature review

```
- **Search**: database ___ / query ___ / period ___ / results ___
- **Screening**: included ___ / excluded ___ (reasons)
- **Read today**: [[ ]]
- **Takeaway**: 
- **For my study**: 
- **Still to find**: 
```
