"""Generates a client's quarterly Performance Measurement Report from a folder of source documents.

Read the modules in the order a run uses them:

1. Entry        cli.py (the command line), pipeline.py (the stages below as one graph, with the review pause)
2. Find         discover.py (classify every file by its content and pick this client's and quarter's)
3. Read         flash.py, ic_log.py, prior_report.py, documents.py (one reader per kind of input)
                entities.py (decide when two labels name the same fund)
4. Compute      compute.py (selection, contributions, commitments, compliance, footing checks)
5. Draft        report.py (sections of blocks, every figure tied to a source claim), fmt.py (number formats)
                template.toml (section order, standing text, colours, rules, model names)
6. Narrate      narrative.py (write, check, judge; chart readings), llm.py (model calls), search.py (passages)
7. Render       render.py (the PDF)
8. Check        verify.py (every claim against its source and the printed page), consistency.py (between documents)
9. Review       review_app.py and review.html (the review page), assistant.py (questions about the run)

contracts.py holds the shared data shapes, such as Source, Claim and Issue.
"""
