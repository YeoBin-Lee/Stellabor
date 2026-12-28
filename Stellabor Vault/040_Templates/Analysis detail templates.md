---
type: template collection
tags: [template]
---

# Analysis detail templates

Blocks to paste into section 6 of a research note.

## PK/PD modeling

```
- **Software**: 
- **Dataset**: (file and version, subjects, observations)
- **Structural model**: 
- **Estimation method**: 
- **Error model**: IIV / residual error
- **Covariates**: 

| Parameter | Estimate | RSE% | IIV (CV%) | Shrinkage |
|---|---|---|---|---|
| | | | | |

- **Fit**: ΔOFV = ___ (vs. reference model) | condition number ___
- **Diagnostics**: GOF [ ] / VPC [ ] / NPDE [ ] / bootstrap [ ]
- **Conclusion**: chosen model = ___ / next = ___
```

## Machine learning

```
- **Task**: (classification / regression / survival / time series)  **Target**: 
- **Data**: N=___, features=___ / split: (random, by time, by patient)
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

## Pharmacovigilance

```
- **Data source**: ___  Period: ___
- **Drug**: ___  **Event (PT/SMQ)**: ___
- **MedDRA version**: ___

| Measure | Value | Threshold | Signal |
|---|---|---|---|
| ROR (95% CI) | | lower bound > 1 | |
| PRR (χ²) | | ≥2, χ²≥4, n≥3 | |
| IC (IC025) | | IC025 > 0 | |
| EBGM (EB05) | | EB05 > 2 | |

- **2×2 table**: a=___ b=___ c=___ d=___
- **Confounding and sensitivity**: 
- **Interpretation**: a signal does not show incidence or causation
```

## Statistics (clinical and observational)

```
- **Design**: 
- **Population**: N=___ (___ vs ___)
- **Primary outcome**: ___  **Method**: ___
- **Confounding**: (covariates, PSM, IPTW)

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
