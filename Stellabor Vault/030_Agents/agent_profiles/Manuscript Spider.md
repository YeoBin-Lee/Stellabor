# Manuscript Spider

**Team:** QA Team

Reads a PDF, Word or Markdown manuscript paragraph by paragraph and marks what makes it hard to read.

## What it does
- Rule checks: long sentences, noun stacks, passive voice, vague emphasis, undefined acronyms and AI-style phrases. These run on your PC only.
- Number tracing: with evidence files given on the command line (`--trace`), lists numbers it cannot find in them.
- Optional: a mock review and a rewritten manuscript by Claude, following `040_Templates/Manuscript writing guide.md`.

## What it never does
- Invent numbers or references, change your claims, or overwrite the original.
- Replace real peer review. The mock review is a simulation, and the rules match patterns, so some findings are wrong.

## Where results go
`020_Papers/_manuscript_checks/`
