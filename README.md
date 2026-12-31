# Galaxy Downloader

English | [简体中文](./README.zh-CN.md)

A local-first desktop media downloader. Paste a link — a video, a post, a whole profile or a collection — pick what you want, and Galaxy Downloader parses and downloads it on your own computer with yt-dlp and FFmpeg, signed in as you. Nothing is sent to a remote server.

![Task list](./docs/images/tasks-en.png)

![Parse result](./docs/images/result-en.png)

## Features

- **Parse locally.** yt-dlp and FFmpeg ship with the app; parsing, downloading, merging and conversion all run on your machine.
- **Your own sign-ins.** Sign in to platforms in the app's built-in browser (Settings → Browser). Parsing and downloads reuse that session, which is stored locally and survives restarts.
- **Whole profiles and collections.** A creator's uploads, a Bilibili collection or multi-part video, a Douyin collection or short-drama series, a YouTube channel or playlist, a WeChat article album — listed page by page, with select all, Shift-click ranges, keyword and publish-time filters, and a per-batch cap.
- **Creator subscriptions.** Follow Bilibili, Douyin and YouTube creators, filter updates by platform or creator, and receive local notifications. Checks default to every 24 hours and can be configured under Settings → Subscriptions. Existing works establish a quiet baseline. Click a work or Parse creator profile to parse it in the app, then choose quality and confirm the download. Separate external-link buttons open the original platform pages. Monitoring runs while the app is open, including in the tray.
- **Choose what to save.** Video at a chosen quality, audio only (kept as-is or converted to MP3/M4A/FLAC), cover images, subtitles (saved as SRT files). Showing only images turns every video into its cover.
- **Preview before downloading.** Open any item's page in a preview dialog, signed in, without leaving the app.
- **A real task manager.** Pause, resume, retry and cancel single tasks or whole batches; automatic resume after a broken transfer; speed limits; clear explanations when a download fails — sign-in, membership, purchase, encryption, expired link, network or disk — with the fix one click away.
- **Chinese and English.** Switch under Settings → Appearance.
- **Command line and agents.** The `galaxy` command drives the running app, so scripts and AI agents get the same sign-ins and queue. An agent skill is included.

## Supported platforms

| Platform | Single items | Listings | Sign-in |
| --- | --- | --- | --- |
| Bilibili | videos, multi-part videos, anime episodes | uploads, collections and series, the parts of a video | optional; needed for member-only quality |
| YouTube | videos, Shorts | channels (videos, Shorts), playlists, mixes (first 100) | optional |
| Douyin | videos, photo posts, short-drama episodes | profiles (posts, likes, recommended), collections, short-drama series and the series list | needed beyond the first page |
| Xiaohongshu | video notes and share links | creator profiles (video only) | may be required |
| Weibo | posts | profiles | needed for profiles |
| X | posts with video or images | a user's media timeline | needed |
| Instagram | reels, posts with images | profiles, reels | needed |
| WeChat Official Accounts | articles (images and video) | article albums | occasionally a verification |
| Anything else | whatever [yt-dlp supports](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md) | playlists yt-dlp can list | depends on the site |

Encrypted (DRM) content cannot be downloaded, and paid content needs an account that has bought it.

## Install

Download the latest build from [Releases](https://github.com/bhwa233/galaxy-downloader-client/releases):

- **Windows x64** — `galaxy-downloader_<version>_win_x64.exe`
- **macOS (Apple silicon, macOS 13 or later)** — `galaxy-downloader_<version>_mac_arm64.dmg`
- **Linux x64** — `galaxy-downloader_<version>_linux_x86_64.AppImage`

Everything it needs is inside: the yt-dlp engine (with its own Python), FFmpeg and a JavaScript runtime. There is nothing else to install.

The builds are not code-signed yet:

- **Windows** — SmartScreen warns on first run: choose *More info → Run anyway*. The app updates itself.
- **macOS** — the first launch is blocked: allow it under *System Settings → Privacy & Security*. Updates open the release page for a manual download.
- **Linux** — make the AppImage executable (`chmod +x`) and run it.

## Usage

1. Choose **New task**, paste a link (a share message with a link in it works too) and press Enter.
2. Tick the items you want, choose what to save and the quality, and download. Right-click an item for more: download just its audio or cover, preview it, copy its link.
3. Follow progress under **All tasks**; click a task for its files, activity log and, if it failed, what to do about it.

When a platform asks you to sign in or pass a check, the app says so and offers the sign-in window: do it there, close the window, and parse again.

## Command line and agents

Install the command from **Settings → Tools & updates → Install command line tool**, then open a new terminal. It talks to the running app over a local channel that only your user can reach (no network port), and starts the app in the background when it is not running. Turn it off with *Allow the command line and agents* in the same place.

```bash
galaxy status                                    # app version, engine, download folder
galaxy parse "https://www.bilibili.com/video/BV1XY411o7Cv/"
galaxy download "<url>" --items 1,3-5 --wait     # queue items and wait for the files
galaxy download "<url>" --all --kind audio       # audio only, every item on the page
galaxy jobs --status failed
galaxy retry <task-id>
galaxy login "<url>"                             # open the sign-in window
```

Add `--json` to any command for exactly one JSON object on stdout. Exit codes: `0` done, `1` failed, `2` a sign-in or verification is needed (`galaxy login`), `3` refused for a reason a sign-in does not lift (membership, purchase, encryption), `4` the app could not be reached.

### Standalone Xiaohongshu CLI

A separate entry accepts a share message and an output directory without starting or controlling the installed desktop app:

```bash
pnpm setup:xhs                 # after installing project dependencies
pnpm build:xhs
pnpm xhs "share message https://xhslink.com/o/xxx" -o ~/Downloads/xhs-videos
```

Defaults to the lowest available video quality; use `--quality best` for the highest. Batch input: `pnpm xhs --input links.txt -o ./videos`, with default concurrency 2 (adjustable using `--concurrency`); parsing remains serialized. It retains the browser runtime but shows no window during ordinary downloads. Use `pnpm xhs login` for its separate sign-in session. Also supports `parse`, `--format`, `--json`, `--timeout` and `--data-dir`; live-verified on macOS arm64 and in a temporary Linux x64 container (see the documented permission and sign-in limits). See the [standalone CLI guide (Chinese)](docs/xhs-cli.md) for setup, batch results, limits and cleanup, and the [server deployment guide (Chinese)](docs/xhs-server.md) for the image, detached jobs, persistent data and temporary Mac sign-in viewer. The deployment package still needs final-environment acceptance. The existing `galaxy` desktop-control command is unchanged.

The server workflow uses two repository entry points: the root `Dockerfile` and `./xhs`. After syncing the complete repository to the server, `./xhs deploy` builds/checks it. Mac callers can pass `XHS_SSH_HOST` and `XHS_SERVER_HOME` inline; no client config script or local download runtime is required. See the server deployment guide.

#### Server downloads from a Mac: single links and parallel batches

These examples assume the server is already deployed and verified using the [server deployment guide](docs/xhs-server.md). In a Mac terminal, open this repository and set your existing SSH alias and server deployment directory:

```bash
cd /path/to/galaxy-downloader-client
export XHS_SSH_HOST=your-ssh-alias
export XHS_SERVER_HOME=/absolute/server/xhs-cli
```

These variables affect only the current terminal; no config file is written. They are connection settings, not credentials: keep SSH passwords and private keys out of command arguments/environment values and continue using your existing SSH identity.

Submitting a download is the start button: `./xhs` sends the request over SSH, and the server starts a task container from its existing image. There is no separate always-on downloader service to start and no need to rebuild the image for each download. The container stops when the task finishes; videos and task results remain on the server. Once submission succeeds and returns a job ID, closing the Mac terminal does not actively cancel the server task.

Choose **one** submission method below and replace the share placeholders with content you have permission to save:

**One link or complete share message:**

```bash
./xhs download 'FIRST_SHARE_LINK_OR_MESSAGE'
```

**Several links in one batch:** quote each link/message separately. Downloads default to concurrency **2**; when a slot becomes available, the next ready item can download. Link parsing remains one at a time.

```bash
./xhs download \
  'FIRST_SHARE_LINK_OR_MESSAGE' \
  'SECOND_SHARE_LINK_OR_MESSAGE' \
  'THIRD_SHARE_LINK_OR_MESSAGE'
```

To download up to **3** items at once, submit the batch with an explicit limit (the default of 2 is a good starting point):

```bash
./xhs download --concurrency 3 \
  'FIRST_SHARE_LINK' 'SECOND_SHARE_LINK' 'THIRD_SHARE_LINK'
```

**A file with many links:** create `links.txt` on the Mac with one real share link per line. Empty lines and lines starting with `#` are ignored. Submit the file using:

```bash
./xhs download --input ./links.txt
```

This also defaults to concurrency 2; add `--concurrency 3` to change it. Video quality defaults to the lowest available; add `--quality best` for the highest. Files go directly into the configured **server** video directory unless `--output` selects a relative subdirectory.

**One batch uses one container**, not one container per link. The same CLI session allows only one active operation: do not open multiple terminals and submit separate download commands to get parallelism. A second active operation is rejected rather than queued; put the links in one batch instead.

Every submission returns a job ID. Replace `JOB_ID` below with that value:

```bash
./xhs jobs                # list tasks
./xhs status JOB_ID       # inspect status and the business result
./xhs logs JOB_ID         # inspect recent logs
./xhs wait JOB_ID         # wait for the final result
./xhs cancel JOB_ID       # explicitly request cancellation
./xhs remove JOB_ID       # remove a stopped container only
```

Ctrl+C during `wait` only ends the wait, not the server task. After `cancel`, use `wait` to confirm it has finished. `remove` does not delete videos, the CLI sign-in session or retained task inputs/results. These batch instructions do not replace the documented real-login and distinct-note acceptance checks.

### Agent skill

The [`galaxy-downloader`](./skills/galaxy-downloader/SKILL.md) skill teaches an agent (Claude Code, Codex, Cursor and others) to use the command:

```bash
npx skills add bhwa233/galaxy-downloader-client
```

## Development

Requires Node.js 24, pnpm 11 and Python 3.12 ([uv](https://docs.astral.sh/uv/) is used when installed).

```bash
pnpm install
pnpm engine:dev      # create .venv with yt-dlp for the local engine
pnpm dev             # run the app with hot reload
```

```bash
pnpm check           # typecheck, lint, unit tests and build
pnpm galaxy status   # build and run the command line against the development app
pnpm package         # bundle the engine and build installers for this platform
```

The code is organised as follows:

- `electron/main`, the main process: window, IPC and task control.
- `electron/services`, which covers parsing, the platform listing adapters (`listings/`), the in-app browser, the download queue and the command line channel.
- `electron/cli`, the `galaxy` command.
- `src`, the window, built with React and shadcn/ui.
- `shared`, the contracts between the processes and the Chinese and English dictionaries (`shared/locales`).
- `engine`, a thin Python wrapper around yt-dlp.

## Releases

Bump `version` in `package.json`, add the matching `docs/releases/<version>.md`, and merge to `main`. The notes file starts with a level-one heading used only as the release title; the remaining lines become the GitHub Release body. When no tag exists for that version yet, CI requires non-empty notes, builds Windows x64 (NSIS), macOS arm64 (dmg/zip) and Linux x64 (AppImage), then publishes them together as a GitHub Release tagged with the bare version (for example `0.7.0`). Pushes that leave the version unchanged only run the checks.

## Disclaimer

Download only what you have the right to download. Galaxy Downloader does not circumvent DRM, paywalls or platform checks; it uses the access your own accounts already have. Respect each platform's terms and the rights of creators.

## License

Galaxy Downloader is dual-licensed:

- **AGPL-3.0-only** — the default open-source track. Full text in [`LICENSE`](./LICENSE). Redistribution, modification and network use carry the AGPL's source-disclosure obligations.
- **Commercial license** — required for any use the AGPL does not permit, such as embedding this software in a closed-source product or offering a modified version as a hosted service without releasing the corresponding source.

See [`LICENSING.md`](./LICENSING.md) for the terms and how to obtain a commercial license. Third-party components keep their own licenses — see [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md).
