---
name: work-with-youtube
description: Work with YouTube in Claude Code on the user's own Linux computer, using the video's captions first, saved answers second, and new requests (a speech-to-text transcript, or Gemini) only for what is still missing. Use for requests to inspect, summarize, query, compare, cite, translate, transcribe, or verify one or more YouTube URLs or videos.
compatibility: Claude Code on the user's own Linux computer only, not claude.ai, the API or any other sandbox. Its scripts download videos with yt-dlp, cut them with ffmpeg, send clips to Gemini through OpenRouter, read a key from ~/.claude/secrets/, and keep media and answers in ~/YouTube_store. Everything it needs and writes is listed under Requirements in this file.
---

# Work with YouTube

## Requirements

Everything this skill needs, and everything it writes, is listed here and only
here; the web connector runs the same scripts on the same computer, so the same
holds for it. Change this list whenever the skill's needs change.

- **Where:** Claude Code on the user's own computer, running Linux. Not
  claude.ai, the API, or any sandbox, which lack the programs, the keys and a
  lasting home folder. The store needs a case-sensitive file system (IDs that
  differ only in case are different videos) and uses `flock` locks.
- **Programs:** `python3` 3.9 or later, standard library only; `yt-dlp` with
  its JavaScript challenge solvers (`yt-dlp[default]`), installed with `uv
  tool`, and `uv` itself, which upgrades yt-dlp when a download fails; `node`
  24 or later on the PATH, which yt-dlp uses for YouTube's challenges and
  which runs `scripts/youtube_video.mjs`; the youtubei.js library that script
  uses, pinned in `scripts/package.json` and installed beside it with `npm
  ci`; `ffmpeg` and `ffprobe`. Optional: the YouTube MCP server, which
  `scripts/setup_youtube_mcp.sh` installs with its own Node and registers in
  Claude Code, for searching YouTube and for statistics and comments; the
  skill reads no captions through it.
- **Network:** YouTube, for downloads, for a video's details and captions
  (`scripts/youtube_video.mjs`), and for the MCP server's YouTube Data API
  calls; OpenRouter, for Gemini and for the speech-to-text model.
- **Keys and accounts:** an OpenRouter key in
  `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/secrets/openrouter.env` (mode `0600`),
  or `OPENROUTER_API_KEY` in the environment. Every Gemini request is paid, and
  OpenRouter refuses video while the balance is below $1.00. Only for the
  optional MCP server: a YouTube Data API key, `YOUTUBE_API_KEY`, in the
  `youtube` server's `env` in `~/.claude.json`.
- **What it writes:**
  - the store, `~/YouTube_store` (or `$YOUTUBE_STORE`), made on first use with
    its `README.md` (the layout, rewritten when the skill's copy,
    `scripts/STORE_README.md`, changes) and `settings.json`;
  - in the store, each video's media and every answer, from Gemini or the
    speech-to-text model, and its record; a line for every request to Gemini,
    to the speech-to-text model and to YouTube; each video's captions, read
    from YouTube once; YouTube's whole reply to each request that was not
    ok; the YouTube session, shared with the web connector;
  - clips and stills in the system's temporary folder, deleted after each
    request;
  - only where the user asks: a copy of an answer (`store.py copy`), or
    notes you write for the user, in the store's `files/` unless they name
    another place;
  - at install only, `scripts/node_modules` in the installed skill;
  - at setup of the optional MCP server only, `~/.claude/mcp-servers/youtube`
    and the `youtube` entry in `~/.claude.json`.
- **Disk:** kept media up to `max_media_gb` in the store's `settings.json`
  (5 GB by default); a download never leaves less than `min_free_gb` free
  (5 GB by default).

If any of this is missing, as in a sandbox, do not run the scripts: tell the
user that this skill needs Claude Code on their own computer, and what is
missing.

## Sources, in order

For each video, use these in order and stop once the task is answered:

1. The video's captions, in the language spoken in it.
2. Saved answers: Gemini's, and the speech-to-text transcripts.
3. A new request, only for what is still missing: a transcript from the
   speech-to-text model (below), or Gemini for anything else.

## A video's details and captions

All of the skill's reading from YouTube goes through one script. When a video
first comes up, get its details and what the store has for it, once; there is
no need to ask again for the same video:

```sh
node "${CLAUDE_SKILL_DIR}/scripts/youtube_video.mjs" details VIDEO
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" brief -- VIDEO_ID
```

`VIDEO` is a link or an ID. The details give the title, channel, length, the
captions in the language spoken in the video ("Spoken-language captions"),
and the link. Read the captions for the part you need, in seconds from the
start of the video, `[start, end)`; leave both out for the whole video, which
is long for a talk:

```sh
node "${CLAUDE_SKILL_DIR}/scripts/youtube_video.mjs" captions VIDEO --start 60 --end 180
```

They come as paragraphs, each starting with a timestamped link to cite. They
are always in the spoken language, never a translation: if the user wants
another language, translate them yourself. The first read of a video's
captions keeps the whole track in the store (`captions_0-ENDs_ID.md`), and
later reads come from there without asking YouTube; the header says which,
and when they were read from YouTube. A video without captions keeps
nothing, since YouTube may add them later. To read kept captions from YouTube
again, as when the user expects them to have changed, delete them with
`store.py delete-answer` first.

Tell these answers apart:

- An error saying it "says nothing about" the captions means YouTube's reply
  was incomplete, not that the video lacks captions. When YouTube "refused 4
  times", the script has already asked again for about a minute, with a new
  session; tell the user, and try again later only if they want. Otherwise
  try again in a minute, and tell the user if it keeps happening. Never
  treat it as a video without captions, and never ask for a transcript
  because of it. Every request
  to YouTube is recorded in the store's `youtube-requests.jsonl`, and the
  whole reply to one that was not ok in `youtube-replies/` (the store's
  `README.md` describes them): read them when the user asks why.
- An error saying YouTube "does not give this video" (private,
  age-restricted, removed, blocked here, or for channel members only) is
  YouTube's answer: asking again will not change it. Do not try again, and
  tell the user.
- "no usable captions" in the details is YouTube's answer about the video: it
  has no captions, or none in the spoken language (the reason names the
  captions it has), or it does not report its spoken language and has several.
  Then the speech-to-text model can transcribe it (below); when other
  captions exist, ask the user whether to use them instead.
- "No captions from S to E seconds" means that range lies outside the
  captions; the message says where they are.


Do not read captions through the YouTube MCP server's tools
(`get-video-transcript`, `enhanced-transcript`, `get-key-moments`,
`get-segmented-transcript`, `research-video`, `research-videos`): they choose
the caption track differently, can return a dubbed track or a machine
translation, and report "no caption tracks" when YouTube's reply lacks the
video. If the server is set up, use it only for what the script does not do:
searching YouTube, and statistics and comments. Setting it up is optional and
changes the user's Claude Code configuration, so do it only with the user's
permission, then ask them to exit and resume the session:

```sh
sh "${CLAUDE_SKILL_DIR}/scripts/setup_youtube_mcp.sh"
```

## Saved answers: the store

Every answer is saved in the store, `~/YouTube_store` (or
`$YOUTUBE_STORE`), with the video's kept media, one folder per video; its
`README.md` describes the layout. `brief`, run when the video first came up,
says whether anything saved may cover the need; look closer before any Gemini
request (an ID goes after `--`, since one can start with `-`):

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" list
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" brief -- VIDEO_ID
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" show -- VIDEO_ID
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" read [--start S] [--end S] -- VIDEO_ID NAME
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" copy -- VIDEO_ID NAME FILE
```

`brief` sums up in one line what is saved for a video: each answer's kind and
span, its state when not ok, and the kept media. `show` lists each answer with
its span, settings, date and, for a request that reached Gemini, how long it
took, its finish reason, tokens and cost:
`transcript_START-ENDs_ID.json`, `question_START-ENDs_ID.md` or
`stills_TIMESs_ID.md` from Gemini, `speech_START-ENDs_ID.md` from the
speech-to-text model, `captions_0-ENDs_ID.md` from YouTube, with times in
seconds. `read` takes such a NAME, or NAME.record.json for its record, or,
for a transcript or kept captions, NAME.reply.json for the service's whole
reply (every word's times, or the caption events). With `--start` and/or
`--end` (seconds in the video), `read` gives only the part of a timed answer
in that span: a transcript's or captions' lines, a Gemini transcript's
segments, a reply's words or caption events; questions, stills and records
have no times and are read whole. Read a long transcript, and any reply, by
span: a whole one can run past what a command's output shows. The store keeps one copy of each; when the user wants a copy of an
answer, `copy` puts one in the file they name, by default in the store's
`files/` folder (`~/YouTube_store/files/`, beside `video_data/`), or outside
the store if they name a place there (with `--overwrite` to replace a file);
nothing else makes copies. `files/` is the user's folder, shared with
claude.ai: notes or summaries the user asks you to keep go there too, and
files they put there are theirs to point you to. Never delete anything in
it. `read` with `NAME.record.json`
gives the full record, the prompt included. If an answer covers what you need,
read it and do not call Gemini. A transcript marked `OLDER prompt` was made
with an earlier transcript prompt; it is still usable, but tell the user. A
`partial` answer was cut off and a `failed` one has only its record; do not rely
on either. A `running` request is still going: wait for it rather than sending
it again.

## Speech-to-text transcript

A video without usable captions is transcribed by Microsoft's MAI-Transcribe
2.5, a speech-to-text model, through the same OpenRouter key:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/transcribe.py" --video-url URL
```

Without `--start` and `--end` (seconds) it sends the whole video's sound in one
request: a 45-minute Bengali debate took 19 seconds and cost $0.076. It costs
$0.10 an hour of audio, a price Microsoft gives until the end of 2026. No
length limit is known: a 2 h 21 min livestream (34 MB of audio, mostly silent)
went through in one request in 46 seconds for $0.24. If a long video is
refused, send it in parts with `--start` and `--end`. The first request on a
video downloads only its audio track, about 1 MB a minute, never the video.

The answer is saved in the store as `speech_START-ENDs_ID.md`, named on the
first stderr line, and printed: a short header,
then one line per stretch of speech, `[MM:SS.mmm] S0: text`, with times in the
video. Read the header and pass on what it says:

- Speakers are numbered by the model (`S0`, `S1`, ...), not named, and the
  numbers hold only within one transcript. One person can get two numbers
  (in the debate's whole transcript the host was S0, then S3). Name speakers
  only from what is said (a host introducing a guest) or what the user tells
  you, and say so. Speaker changes can be missed: a short reply inside a long
  turn may be given to the wrong speaker. When two people talk at once, both
  can go under one number: in a shouting talk show, one man's accusation and
  the other man's denial came as one speaker's line, which reads as if the
  accuser denied it himself. Before you say who said a line in crosstalk,
  check that it fits that speaker's side.
- The model does not mark doubt: every word reads as certain, clear or not.
  Judge the words yourself as for a Gemini transcript (words that cannot be
  what was said, names to look up; see "Thinking level for a transcript"
  below), and tell the user that the transcript is unverified. The same audio
  sent again came back with a few words different, some changing the meaning,
  so a second request is no check on the first. It writes words even where
  background speech makes them impossible to make out.
- When it mishears, it mostly writes the sound it heard: often not a real word,
  or a near miss of the right one (ক্যামেরাব্যান্ড for ক্যামেরাম্যান,
  নাঈদ for নাহিদ, "dharm respect" for Hindi dharmnirpeksh). From the language
  and the subject you can usually tell the intended word. Give it as your
  inference, and keep the transcript's text as it is.
- It writes some regional word forms in the standard language (পারব where the
  speaker said the regional পারমু) and keeps others. It is right about what was
  said, not always about how it was said: say so when the user wants the
  speaker's own words or dialect.
- It writes what was said, fillers included, and in mixed speech often writes
  each language in its own script (English words in Latin letters inside
  Bengali). The language it detected is in the header.

The whole reply, with every word's start and end time, is kept beside the
answer as `NAME.reply.json`, for finding the exact second a word was said. To
find one, read the timed transcript (by span if long) and find the passage,
which spelling or script differences cannot hide from you as they would from
a text search; then read the reply's words for those few seconds only.
Each request's record is `NAME.record.json`, and every request is one line in
the store's `speech-requests.jsonl`. Errors are handled as for Gemini (below):
an error ending in "[OpenRouter's details: ...]" says what OpenRouter said.

How good it is: on four hard Bengali and Hindi videos (street interviews, two
shouting TV debates) it agreed with YouTube's automatic captions on 85-88% of
the words, and on 61% in a shouting match, where it kept speech that YouTube's
dropped. Where the two disagreed and the owner listened, neither was clearly
better; they fail in different ways.

Gemini's transcript (below) costs more and goes in clips, but marks doubt word
by word. Use it instead when the user asks, or for a stretch where knowing
which words were unclear matters.

## Gemini

Gemini is the eyes and ears for what captions lack, such as a board, a slide, or
a video without captions. Ask it what is visible or audible, and do the reasoning
yourself.

Transcript of a clip:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/gemini_video.py" \
  --video-url URL --start 0 --end 600 --transcript
```

Every answer, of any kind, is saved in the store, and its first stderr line
(`answer: PATH`) names the file before anything is sent. The answer is also
printed; for a copy where the user wants one, use `store.py copy`.

A transcript marks doubt inside each segment's text, by the quality of the
sound: `{word?}` is Gemini's best reading of a faint, masked, distorted or
cut-off word, `[unclear]` a stretch whose sound suggests no word, and
`[crosstalk]` overlapping voices that cannot be followed. Pass the markers on to
the user rather than dropping them. Unmarked words are not guaranteed: on hard
audio Gemini still writes some guesses unmarked, fluent words that fit the
context, so check what matters with the user or a second source.

### Thinking level for a transcript

Leave `--thinking-level` unset for the first transcript of a clip (`medium`),
and do not go lower: at `low`, Gemini sometimes did not think at all and then
marked no doubt. You asked Gemini because captions are missing or poor, so
there is nothing to check its answer against, and the user may not be checking
either. Judge the answer yourself, by what you can see:

- thinking tokens near 0 in the summary line;
- a language or script that does not fit the video's title, description or
  channel;
- many `{word?}` and `[unclear]` marks, or a thought summary that is unsure who
  is speaking, which language it is, or what is said;
- sentences that do not follow from each other, repeated segments, or times out
  of order or past the end of the clip;
- words that cannot be what was said at that point, judged from your own
  understanding of the language and the subject: a word that does not exist,
  one that breaks the sentence, a term from the wrong field, or a near miss of
  a name the discussion is about. This is about what the words can be, not
  whether what is said is true: speakers are often wrong, mislead on purpose,
  or argue from claims they know to be false, and the transcript must keep
  what they said, however wrong. Names, places, organisations and specialist
  terms are often outside standard vocabulary, so look up the ones the video's
  topic involves (from its title, description and the transcript) with a web
  search: that shows a misheard name, and also an odd word that is in fact
  right. A suspected mishearing is a sign to report, with the likely word given
  as your inference; never change the transcript for it. This catches words
  that do not fit; it cannot catch Gemini's fluent guesses, which fit by
  nature.

When you see such signs, tell the user which ones, and ask whether to send that
clip again at `high`, with a rough cost (at least what the first request cost:
thinking is billed as output). Say that `high` has not been tested on
transcripts: it may hear better, or it may guess more from the context and mark
less doubt. Do not resend until the user agrees. If they do, put the reason in
`--note` and compare the two answers: where they differ, give the user both
readings as doubtful; where they agree, that is still not proof. The video's
title or description, or what the user has said, may be a reason to ask about
`high` before the first request, but only as a hint, since you cannot hear the
audio.

At any level, tell the user what remains uncertain: the marked words, where two
answers differ, and that a Gemini transcript is unverified. If one spot
matters, you can offer it for the user to check ("at 0:42 it is X or Y; listen
if you want to be sure") and carry on either way.

The first question or stills request on a video downloads the whole video once
and keeps it in the store, so it can take minutes (about 2.5 for a 78-minute
video, 1.3 for a 34-minute one); later requests on that video start at once. Run
a first request on a long video in the background. A transcript, from either
route, downloads and needs only the audio track (about 1 MB a minute), so a
video whose video stream was deleted can still be transcribed; a later question
on a video kept as audio only downloads the video then.

Kept media use disk until deleted: from 2.4 to 8.6 MB a minute of video so far.
Before a download, its size is checked against the two disk limits
(Requirements): kept media in all (`max_media_gb`), and disk left free
(`min_free_gb`). Over the first, the request stops before downloading
and lists the kept videos, least recently used first, with their sizes. Show
the user that list and ask what to do; never choose for them. They can delete
media:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" delete -- VIDEO_ID
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" delete --video-only -- VIDEO_ID
```

The first deletes a video's media, the second only its video stream, keeping
the audio for transcripts; answers always stay. Or, only if the user agrees,
send the request again with `--allow-over-media-limit`, which allows that one
download over the limit. The free-space limit is never passed. Delete an answer
only when the user asks: `store.py delete-answer -- VIDEO_ID NAME`. When the
user is done with a video, offer to delete its media.

A one-off question is saved too, like every answer. Gemini gets the clip as
video at 360p with its sound, so it sees and hears it:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/gemini_video.py" \
  --video-url URL --start 120 --end 180 --prompt "What is written on the board?"
```

A clip at 360p shows motion and what happens on screen, but reads only large
text (about 18 pixels high or more in a 720p frame). For anything that needs
careful looking, such as a slide, code or a number on a board, ask about stills
instead: the frames at the times you give, at the kept resolution (720p for
most videos), each labelled with its time in the video:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/gemini_video.py" \
  --video-url URL --stills 2531,2532 --prompt "Copy the text on the slide exactly."
```

- Gemini's times for things seen run up to 1 second early: to look at a
  moment it timed at T, ask for stills at T and T+1.
- Text 6 pixels high or more in a 720p frame reads whole; 5 pixels is
  unreliable, and 4 or less is guesswork. Gemini is asked to write `?` for a
  character it cannot read, but most misreads at 6-7 pixels are silent swaps of
  look-alikes (5/S, 9/5, F/P, 8/B) with no `?`. For an isolated code or number
  that matters, ask two or three times and compare; agreement still does not
  prove a reading. Words and code in context were read right.
- `--detail` is `high` by default; `low` saves only a few percent, for many
  stills of large text. A still costs about 1,300 input tokens at `high`.
- Thinking defaults to `low` for stills: higher levels cost 3-4 times as much
  and read no better.
- Times past the end of the video are refused, and repeated times are sent
  once. Up to 10 stills go as PNG, more as high-quality JPEG (same tokens).
- Each still was tested alone in a request; several in one request, with their
  time labels, have not been checked against single ones yet.

A request identical to one still running in another session (same video, span
or stills, prompt and settings) waits for it and uses its answer instead of
paying twice. `--repeat` sends it anyway, for a second, independent answer, such
as when comparing two readings.

The defaults suit a first request: `google/gemini-4-hydrogen`, thinking level
`medium` (`low` for stills), and no output limit below the model's maximum. Settings exist
so that you and the user can learn what each kind of request needs, so change
them for a reason, tell the user what you changed and why, and put the reason
in `--note`, which the record keeps:

- `--thinking-level` (`low`, `medium`, `high`, `xhigh`): how much Gemini
  reasons before answering. Thinking is billed as output and counts against
  the output limit. If an answer stops with
  `MAX_TOKENS`, look at its record: when thinking took much of the output, a
  lower level may fit; when the answer itself was long, use a smaller clip. If
  an answer misreads who is speaking or what is on screen, its thought summary
  may show why, and a higher level may help. For transcripts, see "Thinking
  level for a transcript" above.
- `--max-output-tokens`: leave it unset unless the user wants to cap what one
  request can cost. Google advises lowering the thinking level rather than
  setting a small limit, which cuts the answer off but still bills the
  thinking.
- `--model`: an OpenRouter model ID; change it only with the user.

Requests go through OpenRouter, to Google AI Studio only. When Gemini is
overloaded or rate limited (429, 503) or unreachable, the script retries,
waiting about 75 seconds in all between tries; since each refusal can take a
minute, this can last several minutes. If it then reports "Gemini overloaded",
try again a few minutes later. "OpenRouter balance too low" means the user must
top up their OpenRouter balance (see Requirements); other errors repeat, so
change the request. An error ending in "[OpenRouter's details: ...]" gives
what OpenRouter said about the failure, such as which provider refused; pass
it on to the user.

Every request that reached Gemini has its record beside its answer
(`NAME.record.json`), and every request, including one that never reached
Gemini, is also recorded as one JSON line in the store's `gemini-requests.jsonl`:
the clip, the settings, a hash of the prompt sent, each attempt, Gemini's finish
reason, the token counts and cost, its summary of its own thinking, and where
the answer went. The script's last stderr line before any error summarizes it
and gives its id. Read the records when a request goes wrong or when choosing
settings for the next one.

Long videos go in clips, one at a time: 600 seconds with a 4-second overlap for
transcripts (only 60 and 120 seconds have been tested on this route, so start
smaller and grow). For a question, send the shortest clip that covers what you
need: video costs about 100 tokens a second, and clips up to 5 minutes were
tested. Start with one clip and continue only if it works. If a clip fails or
returns an incomplete answer, change the request (a smaller clip, or other
settings) rather than sending the same one again. Timestamps in transcripts
count from the start of the video. So do the `[MM:SS]` times in an answer to a
question, which Gemini is asked to use and the script moves; a time written any
other way counts from the clip's start. Gemini's times for things seen run up
to 1 second early.

Each call costs money, so check the store first and do not repeat a call that
succeeded.

## Keys

Never display, log, or commit a key, and never ask the user to paste one (where
the keys are: Requirements). Do not run `claude mcp get youtube`, which prints `YOUTUBE_API_KEY`; use
`claude mcp list`.

## Answering

Cite captions with timestamped YouTube links. Label what came from Gemini or
the speech-to-text model.
Separate observation from inference, and say when only part of a video was
processed.
