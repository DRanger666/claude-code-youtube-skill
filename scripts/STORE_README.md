# YouTube store

The work-with-youtube skill keeps here what took money or time to get: each
YouTube video's downloaded media, every answer Gemini gave about it, every
transcript a speech-to-text model made of it, and its captions from YouTube,
each kept once. It also records every request it makes to Gemini, to the
speech-to-text model and to YouTube, and keeps its YouTube session. `files/`
is yours. The
skill writes this file and rewrites it when its own copy changes, so edits made
here are lost; the copy is `scripts/STORE_README.md` in the skill.

```text
YouTube_store/
  README.md                  this file
  settings.json              the disk limits, which you can change
  gemini-requests.jsonl      every Gemini request, one JSON record per line
  speech-requests.jsonl      every speech-to-text request, one JSON record per line
  youtube-requests.jsonl     every request to YouTube, one JSON record per line (searches are not here)
  youtube-searches.json      how many of today's YouTube searches are used
  youtube-replies/           YouTube's whole reply to each request that was not ok
  youtube-session/           the YouTube session Claude Code and the connector share
  files/                     yours: Claude's notes, copies of answers, files you put here for Claude
  video_data/
    yt-VIDEO_ID/             one folder per video
      info.json              title, channel, length, and when it was last used
      media/
        video.EXT            the video stream, 720p or the best below, no sound
        audio.EXT            the audio track
      material/              the video's answers: Gemini's, the speech-to-text model's, and its captions
        NAME                 an answer
        NAME.record.json     its record: what was asked, the settings, the cost (for captions: the track, when read)
        NAME.reply.json      the service's whole reply: every word's times (speech-to-text), or the caption events
        NAME.partial         an answer that was cut off (no NAME then)
        NAME.running         a request still in progress
```

Folders are named `yt-` and the video's ID, 11 characters of `A-Z a-z 0-9 _ -`.
IDs that differ only in case are different videos.

An answer's NAME says what it is, where it is in the video, and when it was
asked (the request's ID, a UTC time and 4 random hex digits):

```text
speech_START-ENDs_ID.md           speech-to-text model: a transcript of START to END seconds
question_START-ENDs_ID.md         Gemini: an answer to a question about that clip
captions_0-ENDs_ID.md             YouTube: the video's captions in its spoken language, the whole track
transcript_START-ENDs_ID.json     Gemini: a transcript of START to END seconds (kept; new ones are speech_)
stills_TIMESs_ID.md               Gemini: an answer about the frames at those times (kept; no new ones are made)
```

The kind at the start of a NAME says which service made it, and this list is
the convention: `transcript_`, `question_` and `stills_` are Gemini's,
`speech_` is the speech-to-text model's (MAI-Transcribe 2.5; the record names
the exact model), and `captions_` is YouTube's. Both `transcript_` and `speech_` are transcripts; the kind,
not the word, says whose. A service added later gets a kind of its own, added
to this list.

A log line can still name an answer that was deleted later; deleting an
answer does not edit the logs.

A request that failed after reaching Gemini leaves only `NAME.record.json`.
Answers imported from files made before the store existed say so in their records.

Getting a video's captions takes two requests to YouTube: `video`, whose
reply gives the video's details and the list of its caption tracks, and
`captions`, which fetches the chosen track's file; a process's first request
also needs a `session`. Each request gets a line in `youtube-requests.jsonl`
with its outcome: `ok`; `incomplete`, when YouTube replied but the reply fails
the skill's checks, such as a reply without the video (its `status` and
`reason` say why YouTube sent it) or a caption file without text; or `error`,
when there was no usable reply. The requests of one command share an `id`.
The reply to a request that was not ok is kept whole in `youtube-replies/`,
named by the `id`, the video and the request (`video-1`, `video-2` and so on
for each try), and its line's `reply` names the file; a reply that was ok is
not kept.

A video's captions are kept as `captions_0-ENDs_ID.md`, the whole track
whatever part was asked for, with YouTube's reply as `NAME.reply.json` and
the track and the time it was read in `NAME.record.json`; `ID` is the
request's, as in `youtube-requests.jsonl`. Later reads of any part come from
here and ask YouTube nothing. A video without captions keeps nothing, since
YouTube may add them later. To read a video's captions from YouTube again,
delete the kept ones with `delete-answer`.

`youtube-searches.json` counts the skill's YouTube searches in Google's current
day (Pacific time), so that every search can say how many of the 100 are left.
`sent` counts each search as it is sent, a refused one included, as Google
does; `refused` is true once Google says the day's are used up. The next search
after midnight there starts a new day at 0. Searches made with the same key by
other programs are not in it. What was searched for and what was found are not
kept.

`files/` is your folder: notes and summaries Claude writes when you ask,
copies of answers you asked for (`store.py copy`), and anything you put there
for Claude to read. The skill and the web connector write there only when
asked and never delete anything there; the web connector's file tools
(`save_file`, `read_file`, `list_files`, `copy_answer`) reach this folder and
nothing else in the store. It does not count toward `max_media_gb`. Deleting
the whole store deletes it too.

`youtube-session/` holds the anonymous visitor ID YouTube gave the skill, with
its settings, and YouTube's player script. Claude Code and the connector use
the same session, so YouTube sees one returning visitor, not a new one for
every command; it is not a sign-in. A `session` line says whether the session
was the `kept` one or a `new` one, and `visitor` is a fingerprint of its
visitor ID. When YouTube refuses a video with its bot check ("Sign in to
confirm you're not a bot"), the skill asks again after a pause; after two
refusals it deletes the session and asks twice more with a new one. Of the
player scripts, named by their version, only the three newest are kept.
Deleting the folder only makes the next request start a new session.

`settings.json`:

- `max_media_gb` (5): kept media in all. A download that would pass it does
  not start, and the kept videos are listed so you can choose what to delete.
- `min_free_gb` (5): a download never leaves less than this free on the disk.

Nothing is deleted on its own. Deleting a video's media keeps its answers, and
an answer is deleted only when you ask. Use the skill's `store.py` (in its
`scripts/` folder, by default `~/.claude/skills/work-with-youtube/scripts/`):

```sh
python3 store.py list                             every video: title, answers, media, last use
python3 store.py brief -- VIDEO_ID                one line: a video's answers by kind and span, media
python3 store.py show -- VIDEO_ID                 one video's media and answers
python3 store.py read -- VIDEO_ID NAME            an answer, its NAME.record.json, or its NAME.reply.json
python3 store.py read --start S --end S -- VIDEO_ID NAME   only the part of a timed answer or reply in that span (seconds)
python3 store.py copy -- VIDEO_ID NAME FILE       copy an answer to FILE, in files/ or outside the store
python3 store.py delete -- VIDEO_ID               delete the video's media; answers stay
python3 store.py delete --video-only -- VIDEO_ID  delete only the video stream, keep the audio
python3 store.py delete-answer -- VIDEO_ID NAME   delete one answer and its record
```

An ID goes after `--`, since one can start with `-`. `copy` is the one way
to give you a copy of an answer: the store keeps its own, and the copy is
yours, in `files/` unless you want it elsewhere (`--overwrite` replaces an
existing FILE). What the skill needs on
this computer is listed under Requirements in its `SKILL.md`.
