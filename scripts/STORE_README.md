# YouTube store

The work-with-youtube skill keeps here what took money or time to get: each
YouTube video's downloaded media and every answer Gemini gave about it. It
also records every request it makes to Gemini and to YouTube. The
skill writes this file and rewrites it when its own copy changes, so edits made
here are lost; the copy is `scripts/STORE_README.md` in the skill.

```text
YouTube_store/
  README.md                  this file
  settings.json              the disk limits, which you can change
  gemini-requests.jsonl      every Gemini request, one JSON record per line
  youtube-requests.jsonl     every request to YouTube, one JSON record per line
  youtube-replies/           YouTube's whole reply to each request that was not ok
  video_data/
    yt-VIDEO_ID/             one folder per video
      info.json              title, channel, length, and when it was last used
      media/
        video.EXT            the video stream, 720p or the best below, no sound
        audio.EXT            the audio track
      gemini/
        NAME                 an answer
        NAME.record.json     its record: what was asked, the settings, the cost
        NAME.partial         an answer that was cut off (no NAME then)
        NAME.running         a request still in progress
```

Folders are named `yt-` and the video's ID, 11 characters of `A-Z a-z 0-9 _ -`.
IDs that differ only in case are different videos.

An answer's NAME says what it is, where it is in the video, and when it was
asked (the request's ID, a UTC time and 4 random hex digits):

```text
transcript_START-ENDs_ID.json     a transcript of START to END seconds
question_START-ENDs_ID.md         an answer to a question about that clip
stills_TIMESs_ID.md               an answer about the frames at those times
```

A request that failed after reaching Gemini leaves only `NAME.record.json`.
Answers imported from earlier versions say so in their records.

Getting a video's captions takes two requests to YouTube: `video`, whose
reply gives the video's details and the list of its caption tracks, and
`captions`, which fetches the chosen track's file; a process's first request
also starts a `session`. Each request gets a line in `youtube-requests.jsonl`
with its outcome: `ok`; `incomplete`, when YouTube replied but the reply fails
the skill's checks, such as a reply without the video (its `status` and
`reason` say why YouTube sent it) or a caption file without text; or `error`,
when there was no usable reply. The requests of one command share an `id`.
The reply to a request that was not ok is kept whole in `youtube-replies/`,
named by the `id`, the video and the request, and its line's `reply` names the
file; a reply that was ok is not kept.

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
python3 store.py read -- VIDEO_ID NAME            an answer, or its NAME.record.json
python3 store.py delete -- VIDEO_ID               delete the video's media; answers stay
python3 store.py delete --video-only -- VIDEO_ID  delete only the video stream, keep the audio
python3 store.py delete-answer -- VIDEO_ID NAME   delete one answer and its record
```

An ID goes after `--`, since one can start with `-`. What the skill needs on
this computer is listed under Requirements in its `SKILL.md`.
