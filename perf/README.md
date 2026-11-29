# Benchmark scripts

These are the scripts behind `PERFORMANCE.md`. They drive Chromium with Playwright
(`pip install playwright && playwright install chromium`) and expect a local server
on port 8765 with a fresh database (owner `owner` / `Owner-pass-12345`, one invite in
`/tmp/invite.txt`). The paths at the top of each file (`/tmp/...`, `/home/claude/...`)
are from the machine the numbers were taken on; change them to yours.
Never point them at a real deployment: they create users and thousands of messages.
