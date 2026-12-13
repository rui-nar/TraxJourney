# v1.0 launch QA

The release gate for v1.0 (issue #583). It is one pass on each platform, on production-like builds: the deployed web client, the Play build and the TestFlight build. Run it after every other v1.0 issue is closed. Unit tests and CI cover the code. This covers the parts that only fail on a real device or browser.

Trip ZIP import and the GPX share sheet on web and Android are checked separately, in #559.

## How to fill it in

- Record the builds under test in **Builds** before starting. A result only counts for the build it was run on. If a build changes mid-pass, rerun the rows it touches.
- In each cell write one of:
  - `✅`: passed.
  - `❌ #N`: failed, with the issue for that failure. Open it in the v1.0 milestone.
  - `n/a`: the platform does not have the feature. These are filled in already.
- Add short notes under the table, keyed by row id (e.g. `B3`).
- Commit the filled-in file. Its history is the record of the pass.

**Done when** every cell is `✅` or `n/a`, and every `❌` has its own v1.0 issue that has been fixed and rechecked.

## Builds

| Platform | Build | Device / browser | Date | Tester |
|---|---|---|---|---|
| Web (Chrome) | | | | |
| Web (Safari or Firefox) | | | | |
| Android (Play) | | | | |
| iOS (TestFlight) | | | | |

- **Play build:** install it from the internal track as a Play internal tester ([ANDROID.md](ANDROID.md)), not by sideloading the APK.
- **TestFlight build:** install it from the TestFlight app as an internal tester, after answering the build's export-compliance question ([IOS.md](IOS.md)).

## Accounts

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| A1 | Sign up with e-mail, verify the e-mail, log out, log back in | | | | |
| A2 | Google Sign-In: a new account | | | | |
| A3 | Google Sign-In: a returning account | | | | |
| A4 | Sign in with Apple, including "Hide my e-mail" (required on iOS; elsewhere only if offered) | | | | |
| A5 | Password reset | | | | |
| A6 | Delete the account from inside the app (Apple and Google both require it) | | | | |

## Billing

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| B1 | Stripe checkout | | | n/a | n/a |
| B2 | Plan change | | | | |
| B3 | Cancellation (from the store on mobile) | | | | |
| B4 | Withdrawal (14-day pro-rata refund) | | | n/a | n/a |
| B5 | In-app purchase | n/a | n/a | | |
| B6 | Restore purchases | n/a | n/a | | |
| B7 | A web subscriber opening the mobile app sees their plan and is not offered a second purchase | n/a | n/a | | |
| B8 | Free-plan limits show and are enforced | | | | |
| B9 | Sign up with a new account (billing on, trial on): the trips screen and the plan page show the trial and its end date ("is included until ... Nothing is charged when it ends"), and several long trips import | | | | |
| B10 | Buy a plan during the trial (Stripe on web, Play on Android, App Store on iOS): every paid plan has its buy button, the bought plan becomes the current card, and a plan weaker than the trial's changes nothing until the trial ends | | | | |
| B11 | Trial end with more than one trip: shorten the trial on val (set `ends_at` of the account's `plan_grant` row in the past, or sign up with `TRIAL_DAYS=1`), with `BILLING_ENFORCE_QUOTAS` on. The account is on Free, every trip stays viewable, shareable and exportable, adding is refused with a message that names the reason, and deleting down to the Free limits, or buying a plan, lifts it | | | | |
| B12 | The trial e-mails arrive (three days before the end, and at the end), say nothing is charged, and the "ended" one says adding is paused only when it is | | n/a | n/a | n/a |
| B13 | A Polarsteps import that fills storage (#716). On val, with `BILLING_ENFORCE_QUOTAS` on, use an account whose storage is nearly full (lower `FREE_MAX_STORAGE_MB`, or upload photos first, so that only a few more fit) and import a trip with more photos than fit. The import screen stays open with progress while photos are being fetched, then says how many memories were added and how many photos were left out, with no raw exception text, and opens the upgrade sheet once. When the account meets its trip or storage limit while memories are being created, the run stops: later steps are not started and are counted as not imported | | | | |
| B14 | Complete the import after B13 (#716). Buy a plan (or delete photos to make room), reopen the import screen, choose the same Polarsteps trip: "Complete the import" is offered. Run it: the left-out photos arrive, no step that was not imported before is imported by it (those stay selected for the Import button), and nothing is duplicated (no second memory, no second copy of a photo). Afterwards the action and the summary of left-out photos are gone | | | | |
| B15 | The banner on the trip screen (#716). After B13, close the import screen and open the trip: it says how many photos from the import were left out, with "Complete the import" and "See plans". Sign in as a viewer of the trip (not an editor): no banner. After B14 the banner is gone | | | | |
| B16 | A companion refused on an owner's trip (#716). Share a trip with a companion; make the owner's plan full (storage or trip length). The companion adds a memory: a dialog says the trip's owner has reached a limit of their plan and only they can change it, with no plan picker and no "your plan" wording. The memory dialog keeps its text | | | | |
| B17 | Refused saves keep their input (#716). On an account over its plan, try to create a memory, a transport segment and a person, and to move the trip's dates outwards in the trip settings. Each opens the upgrade sheet once, with no red error banner; the memory and segment dialogs stay open with what was typed; the trip dates go back to the ones the trip had | | | | |
| B18 | Recommended plan after a refused video (#716). On Free, ask for a 1080p video: it is refused and the upgrade sheet recommends Tier 1 (the cheapest plan with 1080p), not the most expensive | | | | |

## End-to-end encryption

E2EE was checked byte-for-byte on web and the Dart VM. There is no record of a check on a real Android or iOS device.

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| E1 | Enable encryption, create an encrypted memory and journal entry, read them back | | | | |
| E2 | Approve a second device and read the same content there, across platforms (for example web → iOS) | | | | |
| E3 | Recover with the recovery key on a fresh install | | | | |
| E4 | Share an encrypted memory and open the share link logged out | | | | |
| E5 | Encrypted account + travel companions (blocked in v1, #108): the app explains why instead of showing a raw 409 | | | | |

For E2, record which pair of platforms was used in the notes.

## Core flows

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| C1 | Create a trip | | | | |
| C2 | Import activities: Strava | | | | |
| C3 | Import activities: GPX | | | | |
| C4 | Import activities: Polarsteps | | | | |
| C5 | Edit a trip, view the map | | | | |
| C6 | Export a trip | | | | |
| C7 | Share and invite links open the app (App Links / Universal Links) | n/a | n/a | | |
| C8 | Offline: open a saved trip with no network | | | | |
| C9 | "Open in TraxJourney" for a `.gpx` from Mail and Files (declared in `Info.plist` and `AndroidManifest.xml`, never verified; moved from #559) | n/a | n/a | | |
| C10 | "Update required" opens the store: on val, set `MIN_CLIENT_VERSION` above the build, reopen the app, tap "Get the update"; Play opens on the app's listing, the App Store on the app's page (not a search: `kAppStoreId` is set). Set it back to `0.0.0` (#634) | n/a | n/a | | |

## Exports and the TraxJourney mark

The mark (`Made with TraxJourney · traxjourney.com`) is on by default and a paid account can turn it off per export (#713). A Free account is never offered the switch, and a trial counts as Free here. The map credit is always printed and has no switch. Use a Free account and a paid one (a subscriber, not a trial) on a server with `BILLING_ENABLED` on. The share image is drawn in the client, so the Free rows there check what the client offers.

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| X1 | Poster, Free account: the dialog has no "Show the TraxJourney mark" switch; the poster has the mark and `© Mapbox © OpenStreetMap` at the bottom right | | | | |
| X2 | Poster, paid account: the switch is there and on; with it on the mark and the credit are printed; with it off only the credit is | | | | |
| X3 | Poster, light and dark theme, with a title card dragged into the bottom-right corner: the footer is legible on both, and the title card is moved clear of it | | | | |
| X4 | Video, Free account: no switch; the end card has the mark above the credit | | | | |
| X5 | Video, paid account: the switch is there and on; with it off the end card has the credit only. Turning it on or off marks an existing preview out of date | | | | |
| X6 | Video in the mobile (portrait) format: both footer lines fit inside the end card and are legible | | | | |
| X7 | Share image (PNG export and social share), Free account: no switch; the image has the mark at the left and `© Esri` at the right, along the bottom of the map | | | | |
| X8 | Share image, paid account: the switch is there and on; with it off only `© Esri` is printed. With the elevation chart included, the strip sits above the chart and does not cover its axis | | | | |
| X9 | Free account on val: the paid plan cards list "Exports without the TraxJourney mark". On a self-hosted server with billing off the switch is offered to everyone | | | | |

## Home page

Run on the deployed production web client. Web only: the home page is a server-rendered page, so the app platforms are not part of this table.

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| H1 | Signed out: `/` shows the home page, with the Start free and Log in buttons working | | | n/a | n/a |
| H2 | Signed in: opening `/` lands in the app, on the trip last opened (a stale or expired session ends at the login screen) | | | n/a | n/a |
| H3 | On a phone (browser, narrow window): no sideways scroll, text readable, buttons reachable | | | n/a | n/a |
| H4 | Dark mode (system setting): the page follows it and stays readable | | | n/a | n/a |
| H5 | JavaScript disabled: the page is complete (title, text, links); no request leaves traxjourney.com and no cookie is set | | | n/a | n/a |
| H6 | `curl -sI` on `/` has no `X-Robots-Tag`; on `/login` it says `noindex, nofollow` (see [DEPLOYMENT_VPS.md](DEPLOYMENT_VPS.md)) | | n/a | n/a | n/a |
| H7 | Signed out: `/polarsteps-alternative` and `/import-from-polarsteps` both render, link to each other and to the home page, and their Start free buttons work | | | n/a | n/a |
| H8 | On a phone (browser, narrow window): both Polarsteps pages have no sideways scroll, text readable, buttons reachable | | | n/a | n/a |
| H9 | JavaScript disabled: both Polarsteps pages are complete (title, text, links); no request leaves traxjourney.com and no cookie is set | | | n/a | n/a |
| H10 | Every "Source" link on `/polarsteps-alternative` opens, and the Polarsteps page still says what the line beside it says; if one does not, the list in `src/web_pages/polarsteps_content.py` is wrong and `CHECKED_ON` must not be refreshed until it is fixed | | | n/a | n/a |
| H11 | On val, with a new account, follow the steps of `/import-from-polarsteps` one by one: every button, field and screen name matches the app word for word, and the limits listed are those of the Free plan | | | n/a | n/a |
| H12 | A screenshot dropped in (for example `polarsteps-connect.png` in `assets/site/`, see [DEPLOYMENT_VPS.md](DEPLOYMENT_VPS.md)) appears under its step on `/import-from-polarsteps`, at its own proportions and without sideways scroll on a phone; removed, the image is gone and the page is intact | | | n/a | n/a |
| H13 | `curl -sI` on `/polarsteps-alternative` and `/import-from-polarsteps` has no `X-Robots-Tag` on production; on val it says `noindex, nofollow` | | n/a | n/a | n/a |

## Share link previews

Paste a share link into a chat app and check what it shows. Web only for the paste checks, which run on the deployed production server; S6 runs on every platform. Use two chat apps (for example WhatsApp and Signal or iMessage) and record which in the notes. A chat app may keep an earlier preview of a link, so use a link that was not pasted before, or a different chat app, for S4.

| Id | Check | Web Chrome | Web Safari/Firefox | Android | iOS |
|---|---|---|---|---|---|
| S1 | Paste a share link in two chat apps: each shows the trip's name, its dates and a card with the route outline | | n/a | n/a | n/a |
| S2 | Paste the "without memories" link of the same trip: the same card, and no memory name anywhere | | n/a | n/a | n/a |
| S3 | Paste the link to one memory (with-memories link only): the title shows the memory's name, then the trip's | | n/a | n/a | n/a |
| S4 | Rename the trip, then paste its link again: the new name shows | | n/a | n/a | n/a |
| S5 | Revoke a link, then open the address of its picture (`/api/share/<token>/preview.png`): it answers 404 | | n/a | n/a | n/a |
| S6 | Open a shared trip as a guest (signed out): the banner has a "Create your own trip" button and it opens sign-up | | | | |
| S7 | Name a trip in Japanese and paste its link: the card has no name, the title shows the name correctly | | n/a | n/a | n/a |
| S8 | Open a shared trip's link signed out, then encrypt one of its tracks and reload the link: the track is gone from the map. The address of a tile (`/api/share/<token>/tiles/0/0/0.png`) answers 410 (share tiles are retired). Delete the trip: its link and its `/api/share/<token>/geo` answer 404 | | n/a | n/a | n/a |

## Notes

<!-- One line per note: `A4 (iOS): ...` -->
