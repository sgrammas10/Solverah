---
name: pdf-text-extraction
description: On this machine the Read tool cannot render PDFs (no pdftoppm); use Git Bash pdftotext -enc UTF-8 for exact transcription of reflection_engine_docs PDFs
metadata:
  type: reference
---

The Read tool's `pages` parameter fails here with "pdftoppm is not installed". `/mingw64/bin/pdftotext`, from Git Bash, works.

- Use `pdftotext -enc UTF-8 in.pdf out.txt` without `-layout`. It keeps curly apostrophes and puts each paragraph on one line, which makes verbatim transcription and substring asserts easy.
- `-layout` or the default encoding mangles the en dashes and the table columns.
- Strip the page-footer lines and join paragraphs that run across a page break. In scenario4.pdf, the E4-11 closing and the E4-09 developer notes both do this.
- scenario4.pdf is only 9 pages and is fully text-extractable.

**How to apply:** for any later transcription wave (Entries 1-3 PDFs), extract into the scratchpad and assert each excerpt is a substring of the extraction. See [[reflection-engine-data-labeling]].
