# Golden accuracy tests

Priority A of the project: recognition accuracy must be no worse than the original system.

## 1. Differential golden (runs everywhere; part of `tests/run_all.py`)
`scenario.py` replays 24 scripted recognitions (strong/weak match, 2-sighting confirmation and window expiry, margin rule, threshold edges at cosine 0.358 / 0.342, quality gates, no-face, multi-face, cooldown, snapshot upgrade, late rule edge 09:15:00 / 09:15:01, next day, deactivation) plus the enrolment rules (duplicate-face refusal, forced enrol, no face, two faces, unclear face), using a deterministic fake face engine whose cosine similarities are exactly controllable.
`baseline.json` was **recorded from the pristine original code** by `record_baseline.py` (legacy adapter). `tests/golden_test.py` / `test_golden.py` replay the same script on the current code with the production hooks attached and require identical decisions (similarity +-0.005). Mutation-checked: removing the margin rule, lowering the strong threshold, widening the vote window or the minimum face size each make it fail.

## 2. Real-face golden (must be recorded on a machine with Go + InsightFace)
`record_video_golden.py` enrols `tests/fixtures/enroll_photos`, runs `tests/fixtures/video.mp4` through the complete pipeline (`--fast`) and saves every decision. Run it on the ORIGINAL tree first, then on this one, then `compare`. **This has not been run** (the authoring sandbox had no InsightFace model); see the script's docstring.
