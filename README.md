# Claude Code YouTube Skill

The `work-with-youtube` skill lets Claude Code find and read YouTube videos. It
searches YouTube with Google's official API. For a video, it reads the captions
in the language spoken in it first. For a video with no usable captions, a
speech-to-text model transcribes the sound. For what is shown, such as a slide
or a board, the skill cuts still frames for Claude to look at itself, and
Gemini, which can watch video, says what happens in a clip. Both models are
reached through OpenRouter.

It is the third of three projects, each built for where it runs.
[`chatgpt-work-youtube-skill`](https://github.com/DRanger666/chatgpt-work-youtube-skill)
brought YouTube work into ChatGPT Work: it ran in ChatGPT Work's virtual
machine, installed a pinned YouTube MCP server there for captions, and kept its
Gemini material in a Google Drive folder.
[`codex-youtube-skill`](https://github.com/DRanger666/codex-youtube-skill) moved
it to Codex on the user's own computer and dropped Google Drive, but kept most
of the machinery the virtual machine had called for (the MCP server installed
and registered on each machine, a material index and request log per video, a
router between two Gemini keys) without asking whether a local computer needs
it. This skill shares that history, kept in its git log, and asked that
question: built for Claude Code on the user's computer, it keeps what that
setting needs and removed the rest, over-engineering included, so that it stays
maintainable. Captions come from its own script, everything it keeps is in one
store on the computer's disk, and each kind of request has one route. Claude on
the web uses the same skill through
[`claude-web-youtube-connector`](https://github.com/DRanger666/claude-web-youtube-connector),
its interface for claude.ai: a server on the same computer, reached from the
internet through a tunnel (Tailscale Funnel or ngrok), that runs this skill's
scripts on its store. The skill and the connector are one project.

Folder names given as evidence below, such as `2026-12-24-youtube-search`, refer
to the project's experiment records, which are kept in a separate, private
repository.

## Requirements

The skill runs in Claude Code on your own Linux computer. It uses no MCP
server. Each part needs only the programs and the key in its row:

| To | Programs | Key |
|---|---|---|
| read captions and video details | Node.js | none |
| search YouTube, look up views and likes | Python | YouTube Data API, free |
| read or manage what is saved | Python | none |
| cut still frames | Python, Node.js, yt-dlp, uv, ffmpeg | none |
| transcribe speech | the same | OpenRouter, paid |
| ask Gemini about a clip | the same | OpenRouter, paid; the account must have access to Google's models |

- **Python** 3.9 or later, with no packages. Searching also reads the system's
  time zone database (`tzdata`), which most systems have.
- **Node.js** 24 or later, as `node` on the PATH. It runs
  `scripts/youtube_video.mjs`, and yt-dlp uses it for YouTube's JavaScript
  challenges. Its `npm` installs the skill's one library,
  [youtubei.js](https://github.com/LuanRT/YouTube.js).
- **[yt-dlp](https://github.com/yt-dlp/yt-dlp)** with its challenge solvers
  (`yt-dlp[default]`), installed with [uv](https://docs.astral.sh/uv/), which
  also upgrades it when a download fails.
- **ffmpeg**, with `ffprobe`.
- **Network access** to YouTube, to Google's API for searching, and to
  OpenRouter for transcripts and Gemini.
- **Disk:** up to 5 GB of kept video and audio, and at least 5 GB left free, by
  default; both limits are in the store's `settings.json`. The file system must
  be case-sensitive, since video IDs that differ only in case are different
  videos.

[Keys](#keys) says how to get the two keys and where they go.

The skill writes to its store, `~/YouTube_store` (see [The store](#the-store)),
and to the system's temporary folder: clips, deleted after each request, and
still frames, left for the system to clear. It changes nothing in Claude Code's
own settings.

## Install

Install the programs that are missing. For yt-dlp and ffmpeg on Debian or
Ubuntu:

```sh
uv tool install 'yt-dlp[default]'   # its own environment; the command goes in ~/.local/bin
sudo apt install ffmpeg
```

Then the skill:

```sh
git clone https://github.com/DRanger666/claude-code-youtube-skill
cd claude-code-youtube-skill
skill=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/work-with-youtube
mkdir -p "$skill"
cp -R SKILL.md scripts "$skill/"
npm ci --prefix "$skill/scripts" --no-audit --no-fund
```

`npm ci` installs youtubei.js at the exact versions in
`scripts/package-lock.json`, in `scripts/node_modules` of the installed skill.
Then add the keys for the parts you want to use.

## Keys

Gemini and the speech-to-text model are both reached through
[OpenRouter](https://openrouter.ai), with one key in
`~/.claude/secrets/openrouter.env`, mode `0600`:

```text
OPENROUTER_API_KEY=...
```

An `OPENROUTER_API_KEY` in the environment takes its place. Each request's
record keeps the key's fingerprint, the first 8 hex digits of its SHA-256,
which tells keys apart without revealing them. To find which records used a key
you hold, compute its fingerprint the same way without printing the key, for
example `read -rs key; printf %s "$key" | sha256sum | cut -c1-8`.

Searching uses a YouTube Data API key, which is free: in the
[Google Cloud console](https://console.cloud.google.com/), enable "YouTube Data
API v3" for a project and create an API key. It goes in
`~/.claude/secrets/youtube.env`, mode `0600`, or in the environment:

```text
YOUTUBE_API_KEY=...
```

Without it, searching and looking up views and likes do not work; captions,
transcripts, stills and questions do not use it.

## Versions and updates

What the skill depends on is held in two opposite ways, by how it fails:

| | Version | Updated |
|---|---|---|
| youtubei.js, and the three packages it brings | locked exactly, in [`scripts/package.json`](scripts/package.json) and [`package-lock.json`](scripts/package-lock.json) | by hand |
| yt-dlp, with its challenge solvers | the newest, not locked | by the skill, when a download fails |
| Python, Node.js, ffmpeg, uv | the minimum under [Requirements](#requirements); tested with ffmpeg 6.1 | with the system |
| the models, and Google's YouTube Data API (v3) | named in the scripts | by hand |

- **youtubei.js is locked** because the script reads particular fields of its
  replies, and a new version can rename or move them, which could give wrong
  results rather than an error. Update it when captions or details fail for
  videos that have them, since YouTube's changes reach it too, and otherwise at
  a quiet time, one version at a time. Its major versions change the interface.
- **yt-dlp is not locked** because YouTube's changes regularly break older
  versions, and a failed download is plain to see. The skill then runs
  `uv tool upgrade yt-dlp` and tries once more, and the request's record names
  the old and the new version.
- **A model** is changed only after a comparison with the one in use, or when
  OpenRouter withdraws it. The scripts' `MODEL` names it.

To see whether a newer youtubei.js or a security notice exists, and to move to a
version:

```sh
npm outdated --prefix scripts
npm audit --prefix scripts
npm install --prefix scripts --save-exact youtubei.js@VERSION
```

Then run the tests, compare the details and the captions of a few videos before
and after, commit the change alone, and install the skill again. A new major
version does not read the YouTube session kept by an earlier one and starts a new
one, so restart anything that runs the skill's scripts for days, such as the
[connector](https://github.com/DRanger666/claude-web-youtube-connector), right
after installing: on different major versions the two would keep replacing each
other's session.

## Searching YouTube

`scripts/search.py` finds videos, channels and playlists by words, across
YouTube or inside one channel, and lists a channel's newest videos or a
playlist's. Given the links of up to 50 videos, it looks those up instead. Each
video comes with its length, views, likes and number of comments, which the
API's search leaves out and a second request fills in. Dislikes are shown by
YouTube only to the video's owner.

- **The official API, not youtubei.js.** youtubei.js, which reads captions and
  details here, can search without a key. Searching stays off that route because
  a bot check it set off would stop captions too. The official API also has
  exact dates, country and language.
- **100 searches a day,** Google's default for every project, however many
  results each asks for (up to 50). When they are used up, Google refuses, and
  the script says when they return. To give warning before that, every search
  ends with how many are left, and from 20 down it asks Claude to tell the user.
  Google does not report the number, so the script counts its own searches in
  `youtube-searches.json`, at the top of the store; searches that other programs
  make with the same key are not counted.
- **No results are saved.** They go out of date, and the store is arranged by
  video, not by topic.
- **A channel's newest videos come from its upload list,** which is complete
  and takes no search. The API can sort a search by date, but that left out 8
  of a channel's 20 newest videos, so the script does not offer it. Sorting by
  views leaves out one or two, and is offered with that warning.
- **Nothing about captions.** The API calls a video with automatic captions
  captionless. Which captions a video has is read from its own tracks, by
  `scripts/youtube_video.mjs`.
- **Comments are counted, not read.** Reading them is not built.

Evidence: `2026-12-24-youtube-search`.

## Captions

Captions come from the skill's own script, `scripts/youtube_video.mjs`, not from
an existing YouTube MCP server. The server tried,
[youtube-mcp-server](https://github.com/coyaSONG/youtube-mcp-server) 1.2.0,
chooses the caption track differently: with no language given, a dubbed video's
track can come back in another language, and with a language that has no track,
YouTube's machine translation comes back, unmarked. It also takes a reply from
YouTube that lacks the video, as when YouTube asks the client to sign in, for a
video without captions, which would lead Claude to pay for a transcript that the
captions already give. The script handles both cases, for Claude Code and for
the web connector.

## One route: OpenRouter, pinned to Google AI Studio

Every Gemini request goes to OpenRouter's Chat Completions with one key, and
every request is paid. Google's Gemini API called directly, with free keys rested
in turn when rate-limited, was left out: two routes in parallel would mean two
request and answer formats and a hand-over between them that needs its own
tests.

Requests are pinned to Google AI Studio's standard endpoint, with no fallback
(`provider: {only: ["google-ai-studio"], allow_fallbacks: false,
require_parameters: true}`). On Vertex, the other provider OpenRouter offers for
Gemini, a Bengali transcript's times fell behind by up to 16 seconds in 5
answers of 5, while AI Studio's held; `require_parameters` keeps out any
endpoint that would ignore a setting. Evidence: `2026-11-22-transcript-schema`
and `2026-11-23-schema-thinking`. When Gemini is overloaded or rate limited, the
script waits and retries; a 402 means the balance needs topping up (OpenRouter
refuses video below $1.00 of balance, whatever the request costs). OpenRouter
can also refuse Google's models to an account (a 403 naming the provider's
terms); then every Gemini request fails the same way, and the error says so.

## The store

Everything worth keeping goes in one folder, `~/YouTube_store` (or
`$YOUTUBE_STORE`), for Claude Code and the web connector alike. Its layout, file
names, settings and commands are described in
[`scripts/STORE_README.md`](scripts/STORE_README.md), which the skill writes into
the store as `README.md` when it makes the store, and again whenever the
skill's copy changes, so the folder itself says how to read it.

Kept are the media, every answer (Gemini's, the speech-to-text model's, and each
video's captions from YouTube) and the YouTube session (below); video details
are asked again each time, and clips and stills are cut again in a second.
Captions are kept too, so that a video's captions are read from YouTube once and
every result of a request lives in one place, under one policy. Every answer is
kept, one-off questions too, since each one was paid for. The store keeps one
copy of each answer; `store.py copy` gives the user a copy of one when they ask,
after it has been read. No request writes a copy of its own: a copy made when
the request is sent would be one the store knows nothing about, and deleting the
answer would leave it behind. The user's own files, copies included, live in the
store's `files/`, which Claude Code and the web connector share: one
application, one folder. The connector's file tools reach `files/` and nothing
else in the store, which also holds the YouTube session and every record. A
request identical to one in progress waits for it and uses its answer
(`--repeat` sends it anyway). The video ID is checked to be exactly 11
characters of `A-Z a-z 0-9 _ -` before any path is made from it; the `yt-`
prefix keeps a folder name from starting with `-`, and IDs go after `--` on
command lines.

Nothing is deleted on its own. Deleting a video removes its media and keeps its
answers; `--video-only` keeps the audio too, which is enough for transcripts.
An answer is deleted only on request. Media are not deleted while a request on
the video is running.

Disk is guarded before a download, with the size YouTube gives for the chosen
streams (it matched the files to the byte in a test), or, if it gives none, an
estimate from the length at 9 MB a minute (the highest rate seen: kept videos
ran from 2.4 to 8.6 MB a minute). If the kept media would pass `max_media_gb`,
the download does not start, and the error lists the kept videos least recently
used first, with their sizes and what deleting only the video stream would
free, marking any used in the last 24 hours and leaving out the requested video
and any with a request running. The caller asks the user; with the user's
agreement, `--allow-over-media-limit` allows that one download. The disk is
never left with less than `min_free_gb` free.

## The YouTube session

Before youtubei.js can ask YouTube about a video it starts a session: YouTube
gives it an anonymous visitor ID with some settings, and it fetches YouTube's
player script. Every request then carries that visitor ID, as a browser's
requests carry its cookie. A process that starts its own session is, to
YouTube, a first-time visitor asking for a video at once, and Claude Code
starts a process per command, the connector one per restart: a stream of
first-time visitors. Both refusals seen on 2026-12-03 ("Sign in to confirm
you're not a bot", once in a claude.ai chat, which made Claude pay for a
transcript the captions already gave) came on a fresh session.

So `scripts/youtube_video.mjs` keeps the session in the store's
`youtube-session/` (mode `0700`, files `0600`), and Claude Code and the
connector use the same one, so YouTube sees one returning visitor. A
long-running connector notices when another process has replaced it and takes
up the new one. It is not a sign-in: no Google account is involved. A kept
session starts in 0.2 seconds; a new one took 1.5 seconds, and 16 before
the refusals. The player script is kept under its version (70 KB); when
YouTube moves to a new one, all but the three newest are deleted, since
YouTube can serve two versions in turn while it changes over.

It has no age limit. It is replaced only when YouTube keeps refusing: a reply
with the bot check is asked again after 15 seconds; after two refusals the
session is deleted and the video asked for twice more with a new one, since a
new session's first request has been refused too. Four refusals, over about a
minute, end in an error that says it says nothing about the captions. Private
and age-restricted videos also ask for a sign-in, with their own reasons, and
are not asked again. The 15 seconds are an estimate and have not been tuned.

## Media: downloaded whole, never in sections

`scripts/media.py` downloads a video the first time a request needs it: its
video stream at 720p (the best below if it has no 720p), without sound, and its
audio track, kept in the store as `video.*` and `audio.*`. A transcript
downloads the audio track alone (`-f ba`): about 1 MB a minute, a tenth or less
of the video stream, which a transcript never uses. Every clip is cut from them
locally with ffmpeg. The download is two yt-dlp runs on one reading of YouTube's
page: `--dump-single-json` reads the details, with the chosen streams and their
sizes, and `--load-info-json` downloads from them, so the size can be checked in
between without asking YouTube twice.

This is deliberate. YouTube can serve sections of a video, but a section starts
at the keyframe before its time (up to 5 seconds earlier in a test), so its
first frame is the wrong picture; getting the right one needed ffmpeg-specific
handling, and a time past the end returned other seconds without an error. A
second download path would need the same testing and upkeep as the first, or it
would give wrong results unnoticed. A video whose first request is a question
or stills is downloaded from YouTube once, however many requests follow; one
transcribed first is downloaded a second time when a question or stills first
need the video. The cost is the first
request's wait (148 seconds for a 78-minute video at 720p) and disk until the
files are deleted (339 MB for that video). Evidence:
`2026-11-21-stills-fetch`.

Only one yt-dlp runs at a time, for Claude Code and the web connector alike: the
download holds a lock file in the store, and a request for a video that is being
downloaded waits and then uses those files. Parallel downloads risk YouTube's
bot checks, which would stop everything.

A download has no time limit while it is working. yt-dlp prints its progress
(`--progress-template`: the bytes downloaded so far, and a line when each of its
post-download steps starts and finishes), and `media.watch` stops it only when
that byte count has not changed for 2 minutes, or when one of yt-dlp's fix-ups
runs past 10 minutes. A fix-up is ffmpeg repackaging a downloaded file whose
container needs it (YouTube's `m4a_dash` audio, HLS pieces, segmented live
recordings): the streams are copied unchanged into a new local file, so nothing
downloads and the byte count stands still; 1 GB took 5 seconds in a test. A
stopped download is reported like a failed one, saying which limit it hit. A
fixed time limit was not used, because it cannot tell a slow download from a
stuck one: 600 seconds stopped a healthy download of a 2 h 21 min livestream
recording on claude.ai. The folder's size was not used as the signal: during the
1 GB fix-up it stood still for 3.2 seconds, then halved. Evidence:
`2026-12-05-download-progress`. The other programs (reading the details,
ffprobe, ffmpeg cutting clips) keep a fixed 600 seconds.

YouTube's changes break older versions of yt-dlp, so when a download fails the
script runs `uv tool upgrade yt-dlp` once and tries again; the request's record
notes the upgrade.

## Transcripts

`scripts/transcribe.py` sends a video's sound to Microsoft's MAI-Transcribe 2.5
through OpenRouter's `/audio/transcriptions`, with the same key: the sound cut
from the kept audio track (mono MP3, 32 kbps), Azure as the only provider,
speaker labels on, `verbose_json` with segment and word times. The whole video
goes in one request unless `--start` and `--end` are given. The readable answer
(`speech_START-ENDs_ID.md`) gives one line per stretch of speech with its time
and speaker number; a segment over 30 seconds is split at sentence ends by its
words' times. The whole reply is kept beside it (`NAME.reply.json`), with times
moved to the video's.

Transcripts have this one route. Gemini can transcribe too, and with the prompt
worked out in `2026-11-25-transcript-marking` it marks words whose sound is
doubtful, which MAI does not. It is not used, because it costs about
twelve times as much, was tested only on clips of 1 and 2 minutes, does not say
who speaks, and still wrote some guesses unmarked. MAI takes a whole video in
one request, numbers its speakers, and has been sufficient in use. The cost
accepted is having no doubt marks. Gemini transcripts already in a store stay
readable (`transcript_`), by span too.

It is cheap and fast: $0.10 an hour of audio (Microsoft's price until the end of
2026). Microsoft's own figures put it first among the models it compared on
Bengali and Hindi, ahead of Gemini 3.5 Transcribe and ElevenLabs Scribe v2; no
independent test of it on those languages was found. What the route relies on
was checked on 2026-12-05 (`2026-12-05-mai-transcribe`): 2 minutes of the
Bengali debate in 5.4 s for $0.0034, and the whole 45.5-minute debate in one
request, a 14.6 MB body, in 18.9 s for $0.076, with 5 speakers, no gap over 5
seconds, and times in order.

How it compares with YouTube's automatic captions
(`2026-12-05-mai-vs-youtube-asr`): on four hard videos with only automatic
captions, two Bengali and two Hindi (street interviews, two shouting TV debates;
28.5 minutes, $0.048), the two agreed on 85-88% of the words, and on 61% in a
shouting match, where MAI wrote 57% more words. Some of the disagreements that
changed the meaning were checked by ear. Neither was clearly better, but they
fail in different ways. In crosstalk MAI kept speech that YouTube dropped, and
it was real, but it put two men's words under one speaker. When it mishears, it
writes the sound (ক্যামেরাব্যান্ড, "dharm respect" for dharmnirpeksh), which
Claude can often undo from context. It writes some regional verb forms in the
standard language (পারব for the speaker's পারমু). SKILL.md tells Claude all of
this. The conclusion: about as good as YouTube's own automatic captions, which
makes it a usable transcript for a video that has none, at about a twelfth of
Gemini's price.

What it does not give: doubt. The reply has no confidence for words or segments,
so nothing marks an unclear word. The transcript says so in its header, and
SKILL.md has Claude judge it from what it can see (coherence, the language, and
whether each word could be what was said there, from its own understanding of
the language and the subject, with web searches for names and terms) and tell
the user it is unverified. That judgment is about which words fit, never about
whether the speaker is right: speakers are often wrong or misleading, and a
transcript keeps what they said. Speakers are numbers, not names, and hold only
within one request. Not built: a list of key terms to help with names and terms
(OpenRouter's `keyterms`, which this model supports), and splitting long audio;
neither has been tried. Choosing a video's terms would take Claude's and the
user's judgment, so it would need its own design. A prompt or a language hint is
untested: OpenRouter's list of this model's parameters does not include them. No
request has needed splitting so far: a 2 h 21 min livestream went through in one
request (2026-12-05), though only about 23 minutes of it had speech.

## Questions about a clip

OpenRouter passes a YouTube link to Gemini only whole, so for a question the
script cuts the clip from the kept files: 360p, x264 crf 30, with the kept
audio as mono AAC, about 0.7 MB a minute, sent inline as `video_url`. Gemini
hears the sound track too, and reads a 360p clip as well as a 720p one, since it
reads frames at a fixed size. A clip costs about 101 tokens a second (75 for
the frames, 26 for the sound). Evidence: `2026-11-20-video-clips` and
`2026-11-21-video-openrouter`.

## Stills

For text and other detail, `scripts/stills.py --times T1,T2,...` cuts the frames
at those times into picture files, and Claude looks at them itself. No second
model reads them: on frames made to be hard to read, Claude read text 6 px high
in a 720p frame about as well as Gemini does, and marked its doubt more often,
while a clip's frames, which Gemini reads at a fixed size, show text only about
18 px high or more. So a still costs nothing, and Gemini is kept for what Claude
cannot do, which is to watch video.

Each frame is cut from the kept 720p file with
`ffmpeg -threads 1 -ss T -i video -frames:v 1`; with more decoder threads,
ffmpeg 6.1.1 aborts on about 1 in 11 single frames of an AV1 video. Times past
the end are refused (ffmpeg writes nothing there without an error) and repeated
times merged. The pictures are JPEG at `-q:v 2`: small text read as well as in
PNG, which is 3 to 9 times larger. They are not answers, so they are not kept in
the store and no record is made. Evidence: `2026-12-22-claude-reads-frames`,
`2026-11-21-content-types` and `2026-11-21-stills-fetch`.

## Request records

Every Gemini request is recorded as one JSON line in the store's
`gemini-requests.jsonl` (mode `0600`), and a request that reached Gemini also
has its record beside its answer as `NAME.record.json`. Records are written by
Claude Code and by the [web
connector](https://github.com/DRanger666/claude-web-youtube-connector) alike,
since both run the same script. A record holds:

- the clip, the prompt, a SHA-256 of the prompt exactly as sent, the model and
  settings, who asked (`claude-code` or the connector), and the caller's note on
  why it chose those settings
- the media: whether it was downloaded or already kept, the yt-dlp version and
  any upgrade, the download's size (and whether it was estimated), and the kept
  files; and the clip: its size, and how many `[MM:SS]` times were moved to the
  video's time
- the key's fingerprint and each attempt (HTTP status, time, error, and for
  an attempt that failed, OpenRouter's whole reply, whose `error.metadata` can
  name the provider that refused and why)
- Gemini's finish reason (OpenRouter's `native_finish_reason`), OpenRouter's
  `usage` exactly as returned, with the cost in dollars, the provider and
  service tier that served it, and the thought summary (`message.reasoning`)
- the path of the saved answer, or the error;
  for a request that waited for an identical one, which one it waited for

The thought summary is Google's summary of the model's reasoning, not the
reasoning itself, which the API does not return; the thinking tokens are billed
in full regardless. For example, the tokens and cost of the last ten requests:

```sh
tail -n 10 ~/YouTube_store/gemini-requests.jsonl \
  | jq -c '{id, outcome, finish_reason, usage: .usage | {prompt_tokens, completion_tokens, cost}}'
```

Every request to YouTube for a video's details or captions is recorded too, as
one JSON line in the store's `youtube-requests.jsonl` (mode `0600`), by
`scripts/youtube_video.mjs`, which Claude Code and the connector both use.
Captions take two requests: `video` (the details and the list of caption tracks)
and `captions` (the chosen track's file); a process's first request also needs a
`session`, whose record says whether it was the `kept` one or a `new` one, with
`visitor`, a fingerprint of its visitor ID (not the ID). A `video` record's
`attempt` counts the tries (see The YouTube session). A record holds the
command's `id` (shared by its requests), the time, the request, the command, the
video, who asked and how long it took; its `outcome`: `ok`, `incomplete`
(YouTube replied, but the reply fails the checks, such as a reply without the
video or a caption file without text) or `error` (no usable reply), with the
error; for `video`, the HTTP status, YouTube's `status` and `reason`, the title,
length, spoken language, the caption tracks listed and the one chosen; for
`captions`, the track, the HTTP status, the size and how many caption lines had
text. YouTube's whole reply to a request that was not ok is kept in
`youtube-replies/` (mode `0600`), one file for each try, and `reply` names its
file; a reply that was ok is not kept, since it is large and its record holds
what was read from it. Recording never stops a request: if the store cannot be
written, a warning says the record is missing. For example, every request that
was not ok:

```sh
jq -c 'select(.outcome != "ok") | {time, request, video, outcome, status, reason, error, reply}' \
  ~/YouTube_store/youtube-requests.jsonl
```

Downloads are not in this file: each Gemini or speech-to-text record says
whether its media was downloaded, with the yt-dlp version. `stills.py` makes no
record, and says on stderr when it downloaded a video.

## Development

```sh
python3 -I -m unittest discover -s tests
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md).
