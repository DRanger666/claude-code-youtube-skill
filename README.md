# Claude Code YouTube Skill

The `work-with-youtube` skill lets Claude Code read YouTube videos. It reads a
video's captions in the language spoken in it first. For a video with no
usable captions, a speech-to-text model transcribes the sound; Gemini answers
what captions cannot supply, such as a slide or a board. Both go through
OpenRouter.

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
setting needs and removed the rest, over-engineering included, so that it
stays maintainable. Captions come from its own script, everything it keeps is
in one store on the computer's disk, and each kind of request has one route.
Claude on the web uses the same skill through
[`claude-web-youtube-connector`](https://github.com/DRanger666/claude-web-youtube-connector),
its interface for claude.ai: a server on the same computer, reached from the
internet through Tailscale Funnel, that runs this skill's scripts on its store.
The skill and the connector are one project.

## Requirements

The skill is for Claude Code on your own Linux computer. Everything it needs
(programs, network, keys) and everything it writes on the computer is listed in
one place, the Requirements section of [`SKILL.md`](SKILL.md#requirements),
which Claude reads too; the web connector, which runs the same scripts, needs
the same. `SKILL.md` also declares this in its `compatibility` field, from the
[Agent Skills specification](https://agentskills.io/specification), for other
places that load skills; Claude Code ignores that field.

## Install

First whichever programs from Requirements are missing; for
[yt-dlp](https://github.com/yt-dlp/yt-dlp) and ffmpeg:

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

`npm ci` installs the one library `scripts/youtube_video.mjs` uses,
[youtubei.js](https://github.com/LuanRT/YouTube.js), at the exact versions in
`scripts/package-lock.json`, in `scripts/node_modules` of the installed skill.
The script asks YouTube for a video's details and captions with it.

### Optional: the YouTube MCP server

For searching YouTube, and for statistics and comments, which need a YouTube
Data API key, the skill can use a
[YouTube MCP server](https://github.com/coyaSONG/youtube-mcp-server):

```sh
sh "$skill/scripts/setup_youtube_mcp.sh"
```

It installs the pinned server (version 1.2.0, commit `06d5e7a`, Node v24.14.0)
under `~/.claude/mcp-servers/youtube` and registers it at user scope. Exit and
resume the session to load it. Its `YOUTUBE_API_KEY` goes in the `env` block of
the `youtube` server in `~/.claude.json`; edit the file directly, because
`claude mcp add --env` would put the key in a command line.

The skill reads no captions through this server. Its
caption tools pick the track in their own way: with no language a dubbed
video's track can come back in another language, and with a language that has
no track YouTube's machine translation comes back, unmarked. They
also take a reply from YouTube that lacks the video, as when YouTube asks the
client to sign in, for a video without captions, which sends Claude to pay
Gemini for a transcript the captions would have given. The skill's `scripts/youtube_video.mjs` fixes both, so
captions come from it alone, in Claude Code and in the web connector alike.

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

## One route: OpenRouter, pinned to Google AI Studio

Every request goes to OpenRouter's Chat Completions with one key, and every
request is paid. Google's Gemini API called directly, with free keys rested
in turn when rate-limited, was left out: two routes in parallel would mean two
request and answer formats and a hand-over between them that needs its own
tests.

Requests are pinned to Google AI Studio's standard endpoint, with no fallback
(`provider: {only: ["google-ai-studio"], allow_fallbacks: false,
require_parameters: true}`). On Vertex, the other provider OpenRouter offers
for Gemini, a Bengali transcript's times fell behind by up to 16 seconds in
5 answers of 5, while AI Studio's held; `require_parameters` keeps out any
endpoint that would ignore the transcript schema. Evidence:
`2026-11-22-transcript-schema` and `2026-11-23-schema-thinking` in the
experiments. When Gemini is overloaded or rate limited, the script waits and
retries; a 402 means the balance needs topping up (OpenRouter refuses video
below $1.00 of balance, whatever the request costs).

## The store

Everything worth keeping goes in one folder, `~/YouTube_store` (or
`$YOUTUBE_STORE`), for Claude Code and the web connector alike. Its layout, file
names, settings and commands are described in
[`scripts/STORE_README.md`](scripts/STORE_README.md), which the skill writes into
the store as `README.md` when it makes the store, and again whenever the
skill's copy changes, so the folder itself says how to read it.

Kept are the media, every answer (Gemini's, the speech-to-text model's, and
each video's captions from YouTube) and the YouTube session (below); video
details are asked again each time, and clips and stills are cut again in a
second. Captions are kept too, so that a video's captions are read from
YouTube once and every result of a request lives in one place, under one
policy. Every answer is kept, one-off questions too, since each one was paid
for. The store keeps one copy of each answer; `store.py copy` gives the user a
copy of one when they ask, after it has been read. No request writes a copy
of its own: a copy made when the request is sent would be one the store knows
nothing about, and deleting the answer would leave it behind. The user's own
files, copies included, live in the store's `files/`, which Claude Code and
the web connector share: one application, one folder. The connector's file tools reach `files/` and nothing else in the
store, which also holds the YouTube session and every record. A request
identical to one in progress waits for it and uses its answer (`--repeat` sends
it anyway). The video ID is checked to be exactly 11 characters of
`A-Z a-z 0-9 _ -` before any path is made from it; the `yt-` prefix keeps a
folder name from starting with `-`, and IDs go after `--` on command lines.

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
you're not a bot", once in a claude.ai chat, which made Claude pay Gemini for
a transcript the captions already gave) came on a fresh session.

So `scripts/youtube_video.mjs` keeps the session in the store's
`youtube-session/` (mode `0700`, files `0600`), and Claude Code and the
connector use the same one: one returning visitor, which this computer is. A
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
are not asked again. The 15 seconds are a guess, to be checked against the
records.

## Media: downloaded whole, never in sections

`scripts/media.py` downloads a video the first time a request needs it: its
video stream at 720p (the best below if it has no 720p), without sound, and its
audio track, kept in the store as `video.*` and `audio.*`. A transcript, from
either route, downloads the audio track alone (`-f ba`): about 1 MB a minute,
a tenth or less of the video stream, which a transcript never uses. Every clip is cut
from them locally with ffmpeg. The download is two yt-dlp runs on one reading
of YouTube's page: `--dump-single-json` reads the details, with the chosen
streams and their sizes, and `--load-info-json` downloads from them, so the
size can be checked in between without asking YouTube twice.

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
`2026-11-21-stills-fetch` in the experiments.

Only one yt-dlp runs at a time, for Claude Code and the web connector alike: the
download holds a lock file in the store, and a request for a video that is being
downloaded waits and then uses those files. Parallel downloads risk YouTube's
bot checks, which would stop everything.

A download has no time limit while it is working. yt-dlp prints its progress
(`--progress-template`: the bytes downloaded so far, and a line when each of
its post-download steps starts and finishes), and `media.watch` stops it only
when that byte count has not changed for 2 minutes, or when one of yt-dlp's
fix-ups runs past 10 minutes. A fix-up is ffmpeg repackaging a downloaded file
whose container needs it (YouTube's `m4a_dash` audio, HLS pieces, segmented
live recordings): the streams are copied unchanged into a new file on this
disk, so nothing downloads and the byte count stands still; 1 GB took 5
seconds here. A stopped download is reported like a failed one, saying which
limit it hit. A fixed time limit was not used, because it cannot tell a slow
download from a stuck one: 600 seconds stopped a healthy download of a 2 h 21
min livestream recording on claude.ai. The folder's size was not used as the signal: during the 1 GB fix-up it stood
still for 3.2 seconds, then halved. Evidence: `2026-12-05-download-progress`
in the experiments. The other programs (reading the details, ffprobe, ffmpeg
cutting clips) keep a fixed 600 seconds.

YouTube's changes break older versions of yt-dlp, so when a download fails the
script runs `uv tool upgrade yt-dlp` once and tries again; the request's record
notes the upgrade.

## Transcripts

A Gemini transcript needs only the sound, so the script cuts the clip from the
kept audio track, sends it as mono MP3 (`input_audio`), and moves the answer's
timestamps from the start of the clip to the start of the video. The schema
goes as a strict `response_format`.

Doubt is marked inside the text, word by word, by the quality of the sound:
`{word?}`, `[unclear]` and `[crosstalk]`. A per-segment `audibility` label
(clear, uncertain, inaudible) is not used: it marked a Bengali debate's
crosstalk clear in most of 8 answers. The
prompt also tells Gemini that YouTube audio is often harder than it sounds and
to reason more carefully where it notices that. With both, at thinking
`medium`, each of 3 debate answers marked doubt at the places Gemini on the web
marked [unclear], and clear speech stayed unmarked; each request cost about 1.6
times as much as before. Not solved: some guesses that fit the context are still
written unmarked. Evidence: `2026-11-25-transcript-marking` (version v3) in the
experiments.

Thinking stays `medium` unless the user agrees to more. `high` and `xhigh` have
not been tried on transcripts, and more reasoning might mean more guesses from
the context rather than fewer. In real use Gemini is asked for a transcript
because captions are missing or poor, so the experiments' way of judging an
answer, against captions or another transcript, is not available. SKILL.md
therefore has Claude judge the answer from what it can see (the thinking
tokens, the doubt marks, the thought summary, coherence, the language, and
whether each word could be what was said there, from its own understanding of
the language and the subject, with web searches for names and terms) and ask
the user before resending a clip at `high`. That last judgment is about which
words fit, never about whether the speaker is right: speakers are often wrong
or misleading, and a transcript keeps what they said.

On 2026-11-20 the same 60-second clip took 7,202 input tokens as video and
2,813 as audio, with transcripts that matched: video frames cost 75 tokens a
second and the audio 30.

## Speech-to-text transcripts

`scripts/transcribe.py` sends a video's sound to Microsoft's MAI-Transcribe 2.5
through OpenRouter's `/audio/transcriptions`, with the same key: the clip cut
from the kept audio track as for a Gemini transcript (mono MP3, 32 kbps), Azure
as the only provider, speaker labels on, `verbose_json` with segment and word
times. The whole video goes in one request unless `--start` and `--end` are
given. The readable answer (`speech_START-ENDs_ID.md`) gives one line per
stretch of speech with its time and speaker number; a segment over 30 seconds
is split at sentence ends by its words' times. The whole reply is kept beside
it (`NAME.reply.json`), with times moved to the video's.

It gives the skill a way to transcribe that does not depend on Gemini being
reachable through OpenRouter, and it is cheap and fast: $0.10 an hour of audio (Microsoft's price until
the end of 2026), against Gemini's clips. Microsoft's own figures put it first
among the models it compared on Bengali and Hindi, ahead of Gemini 3.5
Transcribe and ElevenLabs Scribe v2; no independent test of it on those
languages was found. What the route relies on was checked on 2026-12-05
(`2026-12-05-mai-transcribe` in the experiments): 2 minutes of the Bengali
debate in 5.4 s for $0.0034, and the whole 45.5-minute debate in one request,
a 14.6 MB body, in 18.9 s for $0.076, with 5 speakers, no gap over 5 seconds,
and times in order.

How it compares with YouTube's automatic captions (`2026-12-05-mai-vs-youtube-asr`
in the experiments): on four hard videos with only automatic captions, two
Bengali and two Hindi (street interviews, two shouting TV debates; 28.5 minutes,
$0.048), the two agreed on 85-88% of the words, and on 61% in a shouting match,
where MAI wrote 57% more words. The owner listened to the disagreements that
changed the meaning. Neither was clearly better, but they fail in different
ways. In crosstalk MAI kept speech that YouTube dropped, and it was real, but it
put two men's words under one speaker. When it mishears, it writes the sound
(ক্যামেরাব্যান্ড, "dharm respect" for dharmnirpeksh), which Claude can often
undo from context. It writes some regional verb forms in the standard language
(পারব for the speaker's পারমু). SKILL.md tells Claude all of this. The conclusion:
about as good as YouTube's own automatic captions, which makes it a usable
transcript for a video that has none, at about a twelfth of Gemini's price.

What it does not give: doubt. The reply has no confidence for words or
segments, so nothing marks an unclear word, unlike Gemini's `{word?}`. The
transcript says so in its header, and SKILL.md has Claude judge the words and
tell the user it is unverified; Gemini's transcript stays available for a
stretch where doubt matters. Speakers are numbers, not names, and hold only
within one request. Not built: a list of key terms to help with names and
terms (OpenRouter's `keyterms`, which this model supports), and splitting long
audio; neither has been tried. Choosing a video's terms would take Claude's and
the user's judgment, so it would need its own design. A prompt or a language
hint is untested: OpenRouter's list of this model's parameters does not
include them. No request has needed splitting so far: a 2 h 21 min
livestream went through in one request (2026-12-05), though only about 23
minutes of it had speech.

## Questions about a clip

OpenRouter passes a YouTube link to Gemini only whole, so for a question the
script cuts the clip from the kept files: 360p, x264 crf 30, with the kept
audio as mono AAC, about 0.7 MB a minute, sent inline as `video_url`. Gemini
hears the sound track too, and reads a 360p clip as well as a 720p one, since it
reads frames at a fixed size. A clip costs about 101 tokens a second (75 for
the frames, 26 for the sound). Evidence: `2026-11-20-video-clips` and
`2026-11-21-video-openrouter` in the experiments.

## Stills

For text and other detail, `--stills T1,T2,...` with `--prompt` sends the frames
at those times instead of a clip: cut from the kept 720p file with
`ffmpeg -ss T -i video -frames:v 1`, each after a line giving its time in the
video, with `detail: high` and thinking `low`. A clip's frames are read at a
fixed size, so a 720p clip reads text only about 18 px high or more; a still at
`high` reads 6 px. Times past the end are refused (ffmpeg writes nothing there
without an error) and repeated times merged. Up to 10 stills go as PNG, more as
JPEG at `-q:v 2`: the tokens are the same (1,300 for a 720p still), and PNG is
lossless but three times larger. `detail: original` is not offered: twice the
image tokens with no reliable gain. Evidence: `2026-11-21-content-types`,
`2026-11-21-claims-audit`, `2026-11-21-png-vs-jpeg` and
`2026-11-21-stills-fetch` in the experiments, where each still was sent alone.

## Request records

Every Gemini request is recorded as one JSON line in the store's
`gemini-requests.jsonl` (mode `0600`), and a request that reached Gemini also
has its record beside its answer as `NAME.record.json`. Records are written by
Claude Code and by the [web connector](https://github.com/DRanger666/claude-web-youtube-connector)
alike, since both run the same script. A record holds:

- the clip, the prompt, a SHA-256 of the prompt (and schema) exactly as sent,
  for a transcript the prompt's version (`v3`), the model and settings, who asked (`claude-code` or the
  connector), and the caller's note on why it chose those settings
- the media: whether it was downloaded or already kept, the yt-dlp version and
  any upgrade, the download's size (and whether it was estimated), and the kept
  files; and the clip: its size, and for a transcript
  whether the timestamps were moved to the video's time (not when the answer
  was cut off), for a question how many `[MM:SS]` times were moved; or the
  stills: the times asked and sent, the detail, the image format and size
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
in full all the same. For example, the tokens and cost of the last ten requests:

```sh
tail -n 10 ~/YouTube_store/gemini-requests.jsonl \
  | jq -c '{id, outcome, finish_reason, usage: .usage | {prompt_tokens, completion_tokens, cost}}'
```

Every request to YouTube for a video's details or captions is recorded too,
as one JSON line in the store's `youtube-requests.jsonl` (mode `0600`), by
`scripts/youtube_video.mjs`, which Claude Code and the connector both use.
Captions take two requests: `video` (the details and the list of caption
tracks) and `captions` (the chosen track's file); a process's first request
also needs a `session`, whose record says whether it was the `kept` one or a
`new` one, with `visitor`, a fingerprint of its visitor ID (not the ID).
A `video` record's `attempt` counts the tries (see The YouTube session). A record holds the command's `id` (shared by its
requests), the time, the request, the command, the video, who asked and how
long it took; its `outcome`: `ok`, `incomplete` (YouTube replied, but the reply
fails the checks, such as a reply without the video or a caption file without
text) or `error` (no usable reply), with the error; for `video`, the HTTP
status, YouTube's `status` and `reason`, the title, length, spoken language,
the caption tracks listed and the one chosen; for `captions`, the track, the
HTTP status, the size and how many caption lines had text. YouTube's whole
reply to a request that was not ok is kept in `youtube-replies/` (mode
`0600`), one file for each try, and `reply` names its file; a reply that was ok is not kept, since it
is large and its record holds what was read from it. Recording never stops a
request: if the store cannot be written, a warning says the record is
missing. For example, every request that was not ok:

```sh
jq -c 'select(.outcome != "ok") | {time, request, video, outcome, status, reason, error, reply}' \
  ~/YouTube_store/youtube-requests.jsonl
```

The downloads that Gemini requests need are not in this file: each Gemini
record says whether its media was downloaded, with the yt-dlp version.

## Development

```sh
python3 -I -m unittest discover -s tests
```

See [`CONTRIBUTING.md`](CONTRIBUTING.md).
