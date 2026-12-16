# UI snapshots to Teams

Screenshots every screen of the app and every section of the landing page, compares
them with the screenshots last sent, and posts the screens that changed to a Microsoft
Teams channel, with the before and after images side by side and a link to a diff that
marks the changed pixels in red.

What it captures, at desktop (1440 × 900) and mobile (390 × 844) sizes:

- the five app sections: Reference materials, Assessments & rubrics, Grade answers,
  Results & review (with a graded answer open), Connect your school. The `/api` calls are answered with fixed
  sample data from `fixtures.mjs`, so no backend, models or Ollama are needed.
- the landing page, one image per section, so a change in one section doesn't flag the
  whole page.

## One-time setup

1. **Create the Teams webhook.** In Teams, open the channel, then **⋯ → Workflows**, and
   pick the template **"Post to a channel when a webhook request is received"**. Name it
   (for example "UI updates"), choose the team and channel, and copy the URL it gives you.
   (Teams' older "Incoming Webhook" connector has been retired; this is its replacement.)
2. **Store the URL as a secret.** On GitHub, open the repository's
   **Settings → Secrets and variables → Actions → New repository secret**, name it
   `TEAMS_WEBHOOK_URL` and paste the URL.

## Sending an update

On GitHub: **Actions → ui-snapshots → Run workflow**. Pick the branch whose UI you want
to share, optionally write a note for the team, and run it.

- The first run records a starting point and posts a short message: there is nothing
  to compare with yet.
- Each later run posts only the screens that changed since the last update. When
  nothing changed it posts nothing and says so in the run's summary.

The images live on the `ui-snapshots` branch: `latest/` holds the last screenshots sent,
and `runs/<date>-run<n>/` holds each update's `before/`, `after/` and `diff/` images.
Teams loads them from there, which works because the repository is public. If it is made
private, the images need another public host.

## Running it locally

```sh
cd frontend && npm run build && cd ..
cd tools/ui-snapshots
npm ci
npx playwright install chromium

npm run capture   # screenshots into .out/current
npm run accept    # make them the baseline in .out/baseline
# ... change the UI and rebuild the frontend ...
npm run snap      # capture again and compare: report in .out/report
node notify-teams.mjs --image-base https://example.com/report --dry-run   # print the Teams card
```

Locally the baseline is your own `.out/baseline`; the workflow's baseline is the
`ui-snapshots` branch.

## Changing what is captured

- **A screen or section**: `APP_SCREENS` and `LANDING_SECTIONS` in `capture.mjs`.
- **Sample data**: `fixtures.mjs`. A request with no fixture gets a 404, and the
  capture prints a warning naming it.
- **Sensitivity**: `compare.mjs` ignores differences fainter than
  `UI_SNAPSHOT_PIXEL_THRESHOLD` (default 0.25) and screens with fewer than
  `UI_SNAPSHOT_MIN_PIXELS` (default 40) changed pixels. One changed word is several
  hundred pixels. Lowering the threshold brings back false alarms from anti-aliasing
  noise at the edges of letters.

## Adding WhatsApp later

`compare.mjs` writes `changes.json` and the images; `notify-teams.mjs` is only the Teams
sender. A WhatsApp sender would read the same report and send the `after/` and `diff/`
images through the WhatsApp Business Cloud API (or Twilio). That needs a Meta Business
account, a registered phone number, and an approved message template, because a
business may only start a conversation with a template.
