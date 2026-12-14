# Agent notes

## Device support

`access: keyboard` is **universal**: it runs on **iPhone and iPad** on iOS/iPadOS 18. `TARGETED_DEVICE_FAMILY = "1,2"` on both the app and the keyboard-extension targets. The keyboard adapts by size class — `LayoutClassResolver` returns the `.compact` board for the iPhone (phone) idiom and the `.iPad` / `.iPadPro` boards on iPad — so the same binary lays out correctly on a narrow phone and a wide tablet. Do **not** reintroduce an iPad-only device family. If iPhone testers still see "no builds available" after a universal binary is live, that is an App Store Connect availability flag, not a binary problem: an ASC admin (Mike) must enable iPhone availability for the app.

## TestFlight

Testers must only ever have the latest build. That is not optional.

Start the TestFlight workflow by pushing a `testflight-*` tag from current `main`:

```sh
git tag testflight-<short-reason>
git push origin testflight-<short-reason>
```

That is how this repo starts GitHub Actions. Do it. Do not tell the user you cannot start Actions. `gh` may be read-only; a tag push is not.

- `testflight-*` tag → archive a new build on `xcode-27` (newest Xcode 27, via `scripts/select_xcode.py`), then `latest-only`. Do not do this when you only need to fix testers. Repeated CI archives exhaust Apple Development certificates (`Choose a certificate to revoke`).
- `sync-testflight-*` tag → `latest-only` on Ubuntu, no archive. Use this to reinvite testers onto the live build.
- **Actions → TestFlight → Run workflow** → same as `sync-testflight-*`.
- `latest-only` waits until the build is **installable**, puts **every** app tester into every internal group and onto that build, then expires older builds. Do not expire if tester listing fails. `GET /v1/apps/{id}/betaTesters` can 403 this API key; also query `/v1/betaTesters?filter[apps]=`, each group's testers, and each build's individual testers. Installable means `VALID` and not expired. If Apple sends `internalBuildState`, treat `PROCESSING` / export-compliance states as not ready; if that field is missing (`VALID/no-internal-state`), `VALID` is enough. Do not wait 45 minutes for a field Apple never returns. App Store Connect JWTs expire after 20 minutes; refresh them during that wait. A 401 `NOT_AUTHORIZED` mid-wait is an expired token, not a revoked key.

Internal group **Alpha** auto-distributes. Apple returns `422 Cannot add internal group to a build` if you assign a build to it. Testers **in Alpha** with a live invite receive every unexpired build. `latest-only` logs a warning and continues when adding a tester to an internal group, or as an individual tester, returns `409 Tester(s) cannot be assigned` (that is what Apple says for someone who is not an App Store Connect user). Do not treat that 409 as success of the assignment, and do not fail the upload job for it. A failed archive, a build that never becomes installable, or any other App Store Connect error still fails the job.

A TestFlight row under **Previously Tested** that says “No TestFlight builds are available” and still shows 0.1.0 (1) is a tester without a live invite (`REVOKED` or `NOT_INVITED`), not a missing build. Adding them to Alpha is a no-op. `POST /v1/betaTesters` may include **only one** relationship. Creating on a build can return an id while Apple still reports `NOT_INVITED` — trust Apple’s `state`. App Store Connect **users** are only `admin@accesstechnology.co.uk` and `mike@accesstechnology.co.uk`. `grace@accesstechnology.co.uk` (GC avatar) is not a user, so Alpha returns `409 Tester(s) cannot be assigned`. `sync-testflight-asc-user-invite` sent her an App Store Connect **MARKETING** invite (`userInvitations` id `ea1208e6-72af-4d11-b923-59d13c5c4cd7`, this app only). She must accept that Apple email before internal TestFlight can work. The old TestFlight page will not update. Then push `sync-testflight-*` (no archive). `mike.thrussell@googlemail.com` is EMAIL `INVITED` without being a user. Live states are only `INVITED`, `ACCEPTED`, `INSTALLED`. Do not treat `409 Tester(s) cannot be assigned` as “already exists”. Do not push `testflight-*` until someone revokes spare Apple Development certificates.

When CI archives fail with `Choose a certificate to revoke. Your account has reached the maximum number of certificates.`, free a slot before pushing `testflight-*`: run **Actions → Revoke spare Development certs → Run workflow** (or `gh workflow run revoke-dev-certs.yml -f keep=1 -f execute=true`), which runs `python3 scripts/app_store_connect.py revoke-spare-development-certs --keep 1 --execute` to revoke the oldest Apple Development / `IOS_DEVELOPMENT` certs and keep the newest. Automatic signing recreates provisioning profiles on the next archive.

Do not expire older builds until the new one is installable **and** every emailed tester has a live invite. `latest-only` must fail if anyone is still `REVOKED` or `NOT_INVITED`.

Apple will not replace a binary already on a device (iPhone or iPad). After a new invite, the tester must accept the email and install. Force-quit TestFlight if the old revoked page is still showing.

GitHub’s TestFlight workflow **#5** is the 21 August upload of `e64d5ef` (typing gestures). Slack/GitHub “TestFlight #5 / e64d5ef / cursor bot” is that old run, not a new one. Check `gh run list --workflow=testflight.yml` for the live run number and SHA.

## App Store

`testflight-*` does **not** submit for App Review. Shipping is a separate pipeline, documented in `RELEASING.md`.

- `release-*` archives a new build and then submits that marketing version to the App Store. Do not push it unless someone asked to archive and submit. It spends a Development certificate, same as `testflight-*`.
- An already-uploaded build is submitted with **Actions → App Store → Run workflow** (`version` and `build`, `dry_run` off). There is no tag for that. Do not run the workflow unless someone asked to submit.
- What's New is `release-notes/<version>.txt` (en-GB only). Do not invent the text. Do not change any other App Store listing field from the submit script.
- 1.0.1 build 23 is already uploaded. The command, after this is on `main`, is `gh workflow run "App Store" --ref main -f version=1.0.1 -f build=23 -f dry_run=false`.

## External testers

External testers do **not** need an App Store Connect seat, so this is the path for people like `kit@accesstechnology.co.uk` — use it before ever inviting anyone as a MARKETING user. The external group **External Testers** (id `4d494793-b8c2-40c0-b5c1-3c261f654b40`) now exists with public link **https://testflight.apple.com/join/cCNnMmM6** (that URL is the "code" for an iPad). Kit is on it, Apple `state=INVITED`. Build 13 is `externalBuildState=IN_BETA_TESTING`, i.e. approved for external testing, so external testers can install now.

Do it from CI (the ASC key is only in Actions secrets; `gh` is read-only, tag pushes are not):

- `status-testflight-*` tag (or **Actions → TestFlight invite → Run workflow**, mode `status`) → `python3 scripts/app_store_connect.py status`. Prints each build's `externalBuildState`, `external-ready`, and every external group's `public_link`.
- `invite-tester-<email>` tag → invites `<email>` externally: creates the external group if missing, assigns the latest build, submits it for Beta App Review, emails the tester (one relationship), enables + prints the public link, and confirms the tester's Apple `state` via `GET /v1/betaTesters/{id}` (the create response can omit `state`). Re-runnable: 409 "already exists" **and** 409 "Tester(s) cannot be assigned" on an external group both mean already-invited, not a failure. To re-run the same email, delete then re-push the tag (`git push origin :refs/tags/invite-tester-<email>` then re-tag) since the email is the tag payload.
- Workflow dispatch exposes `--internal` too; internal still needs an ASC user and reports a blocker rather than issuing a Marketing invite.

External installs are gated on Beta App Review: a build stays `WAITING_FOR_BETA_REVIEW` / `IN_BETA_REVIEW` until Apple approves it, after which `externalBuildState` becomes `BETA_APPROVED` / `READY_FOR_BETA_TESTING` / `IN_BETA_TESTING`. Do not confuse this with internal `Alpha`.

Details: `TESTFLIGHT.md`, `scripts/app_store_connect.py`, `.github/workflows/testflight.yml`, `.github/workflows/testflight-invite.yml`.
