# KNIFE 04 — Studio wiring review

Base 2cf030950b3acfee726b1c94020fc052b1bea3b4. Static sample of 36 frontend files and 54 backend router modules plus main.py. 132 literal URL occurrences yielded 115 distinct normalized paths after expanding the media asset/source conditional and stripping query strings. Each had a path match. This does not validate HTTP methods, schemas, permissions or reachability across the entire product.

The production client emitted matching GET status, task and retry-eligibility plus POST video, retry and cancel paths against a recording transport. No production jobs were created. Composition was traced to project-owned asset lookup. Browser export and ZIP downloads remain unverified.

Removed the competing model-library registration. Project polling now batches all distinct task IDs, isolates failed batches, avoids overlapping polls and discards stale node-only matches. Persisted terminal states outrank stale provider queue metadata. Cancellation acknowledgements check current task identity.

Focused checks from the respective frontend and backend directories

- node --test tests/knife04Polling.test.mjs (Node 24, 7 passed)
- python -m pytest -q tests/test_{auto_image,workflow_readiness,model_selection_policy,knife04_routes}.py -k 'not router_only' (43 passed, one router integration test excluded in partial checkout)

Release remains blocked pending full typecheck, application and PostgreSQL integration tests, browser coverage, live cancellation/retry/export and hardware inference checks.
