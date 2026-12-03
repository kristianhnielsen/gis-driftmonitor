"""Reading Evidence: extracting what the Jobs leave behind.

One module per Job's Evidence format, built strictly on the samples
collected in ``samples/<job-key>/`` (their NOTE.md is the format's
evidence). These modules are the parsers' honest core: they extract the
facts a Run's Evidence states, fail loudly on anything the samples do
not document, and never touch the Jobs themselves (decision 0002 — passive
harvesting).
"""
