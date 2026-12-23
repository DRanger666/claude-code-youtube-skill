---
name: work-with-youtube
description: Search YouTube for videos, channels and playlists, and work with YouTube videos, using the video's captions first, saved answers second, and something new (a speech-to-text transcript, still frames to look at, or Gemini) only for what is still missing. Use for requests to find videos or channels on YouTube, see what a channel posted, or inspect, summarize, query, compare, cite, translate, transcribe, or verify one or more YouTube URLs or videos.
compatibility: Claude Code on the user's own Linux computer only, not claude.ai, the API or any other sandbox. Its scripts download videos with yt-dlp, cut them with ffmpeg, send sound and clips to models through OpenRouter, search with Google's YouTube Data API, read keys from ~/.claude/secrets/, and keep media and answers in ~/YouTube_store. Everything it needs and writes is listed under Requirements in this file.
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
  Claude Code, for comments; the skill reads no captions through it.
- **Network:** YouTube, for downloads, for a video's details and captions
  (`scripts/youtube_video.mjs`); Google's YouTube Data API, for searching
  (`scripts/search.py`) and for the MCP server; OpenRouter, for Gemini and for
  the speech-to-text model.
- **Keys and accounts:** an OpenRouter key in
  `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/secrets/openrouter.env` (mode `0600`),
  or `OPENROUTER_API_KEY` in the environment. Every request to OpenRouter is
  paid, Gemini's and the speech-to-text model's, and OpenRouter refuses video
  while the balance is below $1.00. For searching: a YouTube Data API key,
  free, in `secrets/youtube.env` beside it (mode `0600`), or
  `YOUTUBE_API_KEY` in the environment. The optional MCP server reads its own
  copy, in the `youtube` server's `env` in `~/.claude.json`.
- **What it writes:**
  - the store, `~/YouTube_store` (or `$YOUTUBE_STORE`), made on first use with
    its `README.md` (the layout, rewritten when the skill's copy,
    `scripts/STORE_README.md`, changes) and `settings.json`;
  - in the store, each video's media and every answer, from Gemini or the
    speech-to-text model, and its record; a line for every request to Gemini,
    to the speech-to-text model and to YouTube; each video's captions, read
    from YouTube once; YouTube's whole reply to each request that was not
    ok; the YouTube session, shared with the web connector;
  - clips in the system's temporary folder, deleted after each request;
    stills in a new folder there for each command, left for the system to
    clear, or in the folder the command names;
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

## Finding videos: search

```sh
python3 -I "${CLAUDE_SKILL_DIR}/scripts/search.py" "WORDS"
```

It prints each video's title, link, channel with its ID, date, length, views,
likes, number of comments, and the start of its description. `--help` lists
every option. By what the user wants:

- **A topic, or a video half remembered:** words, as in YouTube's search box.
  Put them in the language the videos would use; `--language bn` only leans
  towards one. Narrow with `--length`, `--after`, `--before`, `--live`.
- **More from a channel that caught their attention:** the same with
  `--channel`, given the ID from a result, an @name or a link.
- **What a channel posted lately:** `--channel` alone. It lists the channel's
  newest videos completely, Shorts and streams included, and takes no search.
- **A channel's best known videos:** `--channel` with `--most-viewed`.
- **What is new on a topic:** words with `--after`.
- **A channel or a playlist itself:** `--type channel` or `--type playlist`.
  `--playlist` then lists a playlist's videos, and takes no search.
- **How a video already in hand is doing, or several side by side:** `--videos`
  with their links, up to 50, and nothing else. It takes no search. The numbers
  are of that moment; give the date with them.

Google gives 100 searches a day, shared with the MCP server's, and a further
page (`--page`) is another one; ask for more results at once with `--count`, up
to 50, rather than for pages. The last line of every result says how many are
left; when it says they are running low, tell the user, and keep the rest for
what matters most to them. Results are not saved anywhere: tell the user the
links worth keeping. Titles and views do not say whether a video is good or
right; say so when recommending one you have not read.

## Sources, in order

For each video, use these in order and stop once the task is answered:

1. The video's captions, in the language spoken in it: usually enough for
   what was said.
2. Saved answers: the speech-to-text transcripts, and Gemini's.
3. Something new, only for what is still missing:
   - **Speech:** a transcript from the speech-to-text model, when the video has
     no usable captions, or when it matters who said what, which captions do
     not tell.
   - **Anything visible** (a slide, a board, on-screen text): cut stills, the
     frames at the times you give, and look at them yourself. It costs nothing.
     - If you know the time, go straight to the stills.
     - If you do not, first find where to look. Ask Gemini for a visual
       overview of the stretch: it watches clips, which you cannot. If Gemini
       is not available, work the times out from what is said in the captions
       or the transcript, and cut a few frames around each.
     - What moves, or happens between frames, only Gemini can see. Without it,
       say that you saw only stills and what they cannot settle.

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
another language, translate them yourself. In automatic captions `>>` means
that YouTube noticed a change of speaker: it never says who, and it can miss a
change or put one inside a person's sentence. The first read of a video's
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
video. If the server is set up, use it only for what the skill does not do:
comments. Setting it up is optional and changes the user's Claude Code
configuration, so do it only with the user's permission, then ask them to exit
and resume the session:

```sh
sh "${CLAUDE_SKILL_DIR}/scripts/setup_youtube_mcp.sh"
```

## Saved answers: the store

Every answer is saved in the store, `~/YouTube_store` (or
`$YOUTUBE_STORE`), with the video's kept media, one folder per video; its
`README.md` describes the layout. `brief`, run when the video first came up,
says whether anything saved may cover the need; look closer before any paid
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
its span, settings, date and, for a request that reached a model, how long it
took, how it ended and its cost: `speech_START-ENDs_ID.md` from the
speech-to-text model, `question_START-ENDs_ID.md` from Gemini,
`captions_0-ENDs_ID.md` from YouTube, with times in seconds. `read` takes such
a NAME, whole, with its `.md`; or NAME.record.json for its record; or, for a
transcript or kept captions, NAME.reply.json for the service's whole reply
(every word's times, or the caption events), so
`speech_0-60s_ID.md.reply.json`. With `--start` and/or `--end` (seconds in the
video), `read` gives only the part of a timed answer in that span: a
transcript's or captions' lines, a Gemini transcript's segments, a reply's
words or caption events; questions, stills and records have no times and are
read whole. Read a long transcript, and any reply, by span: a whole one can run
past what a command's output shows. The store keeps one copy of each; when the
user wants a copy of an answer, `copy` puts one in the file they name, by
default in the store's `files/` folder (`~/YouTube_store/files/`, beside
`video_data/`), or outside the store if they name a place there (with
`--overwrite` to replace a file); nothing else makes copies. `files/` is the
user's folder, shared with claude.ai: notes or summaries the user asks you to
keep go there too, and files they put there are theirs to point you to. Never
delete anything in it. `read` with `NAME.record.json` gives the full record,
the prompt included. If an answer covers what you need, read it and send no
request. A `partial` answer was cut off and a `failed` one has only its record;
do not rely on either. A `running` request is still going: wait for it rather
than sending it again.

A saved `transcript_START-ENDs_ID.json` is a transcript of a clip by Gemini,
which new transcripts do not use. Read it like any other saved answer, and tell
the user it is unverified. `show` says of each whether it `marks doubt in its
text`: `{word?}` is a best reading of a poor sound, `[unclear]` a stretch whose
sound suggests no word, `[crosstalk]` overlapping voices that cannot be
followed. Pass those marks on rather than dropping them; unmarked words can
still be wrong. One that `does not mark doubt reliably` has an `audibility`
label per segment, which has called crosstalk clear. A saved
`stills_TIMESs_ID.md` is Gemini's reading of the frames at those times. Its
small codes and numbers can be wrong without a mark: for one that matters, cut
the same frames and look.

## Speech-to-text transcript

Transcripts are made by Microsoft's MAI-Transcribe 2.5, a speech-to-text model,
through OpenRouter:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/transcribe.py" --video-url URL
```

Without `--start` and `--end` (seconds) it sends the whole video's sound in one
request: a 45-minute Bengali debate took 19 seconds and cost $0.076. It costs
$0.10 an hour of audio, a price Microsoft gives until the end of 2026. No
length limit is known: a 2 h 21 min livestream (34 MB of audio, mostly silent)
went through in one request in 46 seconds for $0.24. If a long video is
refused, send it in parts with `--start` and `--end`. The first request on a
video downloads its audio track once, about 1 MB a minute.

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
- The model does not mark doubt: every word reads as certain, clear or not,
  even under background speech no one could make out. The same audio sent again
  came back with a few words different, some changing the meaning, so a second
  request is no check on the first.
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

When the video has captions, compare a doubtful spot with them. When it has
none, nothing checks the transcript but you, and the user may not be listening.
Judge it by what you can see:

- a language or script that does not fit the video's title, description or
  channel;
- sentences that do not follow from each other, or repeated segments;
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
  right.

This catches words that do not fit, not a wrong word that does. Tell the user
what looks misheard, with the likely word as your inference, and that the
transcript is unverified; never change the transcript. If one spot matters, you
can offer it for the user to check ("at 0:42 it is X or Y; listen if you want
to be sure") and carry on either way.

The whole reply, with every word's start and end time, is kept beside the
answer as `NAME.reply.json`, for finding the exact second a word was said. To
find one, read the timed transcript (by span if long) and find the passage,
which spelling or script differences cannot hide from you as they would from
a text search; then read the reply's words for those few seconds only.
Each request's record is `NAME.record.json`, and every request is one line in
the store's `speech-requests.jsonl`. The script retries when the service is
busy or unreachable; an error with "[OpenRouter's details: ...]" says what
OpenRouter said.

How good it is: on four hard Bengali and Hindi videos (street interviews, two
shouting TV debates) it agreed with YouTube's automatic captions on 85-88% of
the words, and on 61% in a shouting match, where it kept speech that YouTube's
dropped. Where the two disagreed and the owner listened, neither was clearly
better; they fail in different ways.

## Stills

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/stills.py" --video-url URL --times 2531,2532
```

This cuts the frames at those times (seconds from the start of the video,
decimals allowed) and prints each one's time and file, in time order. Open the
files with the Read tool and look. They come at the kept resolution, 720p for
most videos, in a new temporary folder, or in `--folder`. Times past the end of
the video are refused, and repeated times are cut once.

- In a 720p frame, text 6 pixels high or more reads almost always right, 5
  pixels only in part, and 4 hardly at all. Write `?` for a character you
  cannot make out, and say which readings are uncertain.
- No model is asked, so it is free and nothing is recorded; the same frames can
  be cut again in a second. What you found stays only in the chat: when the
  user wants it kept, write it to a note in the store's `files/`, with the
  video's ID and the times in it, since `brief` does not list notes.
- Every picture takes room in the chat, so cut the frames you need, not a
  whole stretch.

## Downloads and disk

Stills and questions to Gemini need the whole video, downloaded once and kept
in the store the first time it is needed, which can take minutes (about 2.5 for
a 78-minute video, 1.3 for a 34-minute one); later ones start at once. Run
such a first command on a long video in the background.

Kept media use disk until deleted: from 2.4 to 8.6 MB a minute of video so far.
Before a download, its size is checked against the two disk limits
(Requirements): kept media in all (`max_media_gb`), and disk left free
(`min_free_gb`). Over the first, the command stops before downloading
and lists the kept videos, least recently used first, with their sizes. Show
the user that list and ask what to do; never choose for them. They can delete
media:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" delete -- VIDEO_ID
python3 "${CLAUDE_SKILL_DIR}/scripts/store.py" delete --video-only -- VIDEO_ID
```

The first deletes a video's media, the second only its video stream, keeping
the audio for transcripts; answers always stay. Or, only if the user agrees,
run the command again with `--allow-over-media-limit`, which allows that one
download over the limit. The free-space limit is never passed. Delete an answer
only when the user asks: `store.py delete-answer -- VIDEO_ID NAME`. When the
user is done with a video, offer to delete its media.

## Gemini

Gemini watches a clip, with its sound, so ask it what happens on screen, or for
an overview of what is shown when. Ask it what is there, and do the reasoning
yourself. It is reached through OpenRouter, which can refuse Google's models to
an account (403, "violation of provider Terms Of Service"). Then every Gemini
request fails the same way: send no more, tell the user, and work from stills.

Every answer is saved in the store, and its first stderr line (`answer: PATH`)
names the file before anything is sent. The answer is also printed; for a copy
where the user wants one, use `store.py copy`.

The clip goes as video at 360p:

```sh
python3 "${CLAUDE_SKILL_DIR}/scripts/gemini_video.py" \
  --video-url URL --start 120 --end 180 --prompt "What is shown on screen, and when does it change?"
```

It shows motion and what happens on screen, but Gemini reads only large text in
it (about 18 pixels high or more in a 720p frame). Gemini's times for things
seen run up to 1 second early: to look at a moment it timed at T, cut stills at
T and T+1.

A request identical to one still running in another session (same video, span,
prompt and settings) waits for it and uses its answer instead of
paying twice. `--repeat` sends it anyway, for a second, independent answer, such
as when comparing two readings.

The defaults suit a first request: `google/gemini-4-hydrogen`, thinking level
`medium`, and no output limit below the model's maximum. Settings exist
so that you and the user can learn what each kind of request needs, so change
them for a reason, tell the user what you changed and why, and put the reason
in `--note`, which the record keeps:

- `--thinking-level` (`low`, `medium`, `high`, `xhigh`): how much Gemini
  reasons before answering. Thinking is billed as output and counts against
  the output limit. If an answer stops with
  `MAX_TOKENS`, look at its record: when thinking took much of the output, a
  lower level may fit; when the answer itself was long, use a smaller clip. If
  an answer misreads who is speaking or what is on screen, its thought summary
  may show why, and a higher level may help.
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
change the request. An error with "[OpenRouter's details: ...]" gives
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

For a question about a clip, send the shortest clip that covers what you need:
video costs about 100 tokens a second, and clips up to 5 minutes were tested.
A longer stretch goes in clips, one at a time: start with one and continue only
if it works. If a clip fails or returns an incomplete answer, change the request
(a smaller clip, or other settings) rather than sending the same one again. The
`[MM:SS]` times in an answer count from the start of the video: Gemini is asked
to use that form and the script moves them. A time written any other way counts
from the clip's start.

Each call costs money, so check the store first and do not repeat a call that
succeeded.

## Keys

Never display, log, or commit a key, and never ask the user to paste one (where
the keys are: Requirements). Do not run `claude mcp get youtube`, which prints `YOUTUBE_API_KEY`; use
`claude mcp list`.

## Answering

Cite captions with timestamped YouTube links. Label what came from Gemini or
the speech-to-text model, and what you saw yourself in stills, with their times.
Separate observation from inference, and say when only part of a video was
processed.
