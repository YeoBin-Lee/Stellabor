---
type: research overview
study: ""
field: 
started: {{date:YYYY-MM-DD}}
status: Active
question: ""
hypothesis: ""
collaborators: []
tags: []
---

# {{title}}

> [!abstract] Summary
> One paragraph: what this study does, why, and how.

> [!info]- How to use (delete when done)
> - Give the file, folder and study the same name, so `[[study name]]` opens this overview.
> - **status**: `Planned` · `Active` · `Analyzed` · `Writing` · `Submitted` · `Done` · `On hold`

## 1. Question and hypothesis
- **Main question**: 
- **Hypothesis**: 
- **Primary outcome**: 
- **Secondary outcomes**: 

## 2. Background and need
- 

## 3. Data and methods
- Data source: 
- Sample or materials, and period: 
- Analysis plan: 
- Tools and environment: 

## 4. Milestones
- [ ] Data obtained
- [ ] Data prepared
- [ ] First analysis
- [ ] Results interpreted
- [ ] Abstract or manuscript
- [ ] Submitted or presented

## 5. Notes over time
> With the Dataview plugin, notes for this study are listed here.

```dataview
TABLE date, task, stage, status
FROM ""
WHERE type = "note" AND contains(study, this.file.link)
SORT date DESC
```

## 6. Related papers
```dataview
TABLE authors, year, design, importance
FROM "020_Papers"
WHERE type = "paper" AND contains(studies, this.file.link)
SORT importance DESC
```

## 7. Findings and conclusions so far
- 

## 8. Next
- [ ] 
