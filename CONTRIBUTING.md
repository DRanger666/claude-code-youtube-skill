# Contributing

Keep this simple. Add code only for a need that has actually come up, and prefer
removing code to guarding it.

- `SKILL.md` is the workflow, `scripts/` is the behavior, `tests/` checks it.
- Never commit keys, downloaded data, or generated responses.
- The [web connector](https://github.com/DRanger666/claude-web-youtube-connector)
  runs the installed `scripts/gemini_video.py` and imports
  `scripts/youtube_video.mjs`, so their interfaces are shared with it: the
  Gemini script's options, its stderr (attempt lines, a summary line starting
  `request `, the error last), and the functions `youtube_video.mjs` exports.
  Changing one means changing the connector too. Its startup check and
  `npm test` run this script's option parsing, so a mismatch shows there.
- A video ID is read from a link by `store.py`'s `video_id` and by
  `youtube_video.mjs`'s `videoId`, one for each language the scripts are
  written in. They follow the same rules and are tested against the same
  cases, `tests/video_ids.json`: change both, and add the case there.
- Dependencies run one way: the connector uses the skill, never the reverse.
  Anything about YouTube, Gemini or the store belongs here, and the connector
  calls it.
- `youtube_video.mjs` uses the skill's own youtubei.js, pinned exactly in
  `scripts/package.json` and `scripts/package-lock.json`. Change the version
  only on purpose, in a commit of its own, and check a video's details and
  captions live afterwards: the script relies on youtubei.js's fields.

One change per commit, with an imperative subject. For anything non-trivial, the
message body says what changed, why, how it was validated, and its operational
impact, so the work can be understood a year later.
