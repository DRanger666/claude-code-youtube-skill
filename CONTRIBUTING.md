# Contributing

Keep this simple. Add code only for a need that has actually come up, and prefer
removing code to guarding it.

- `README.md` is for people: what the skill needs, how to install it, and why it
  works as it does. `SKILL.md` is for Claude while it works. `scripts/` is the
  behavior, and `tests/` checks it.
- A new program, key or folder goes in the README's Requirements, and in
  `SKILL.md` only as far as Claude has to know it.
- Never commit keys, downloaded data, or generated responses.
- The [web connector](https://github.com/DRanger666/claude-web-youtube-connector)
  runs the installed `scripts/search.py`, `scripts/stills.py`,
  `scripts/transcribe.py`, `scripts/gemini_video.py` and `scripts/store.py`, and
  imports `scripts/youtube_video.mjs`, so their
  interfaces are shared with it: the scripts' options, the request scripts'
  stderr (`answer: PATH` first, attempt lines, a summary line starting
  `request `, the error last), and the functions `youtube_video.mjs` exports.
  Changing one means changing the connector too. Its startup check and
  `npm test` run these scripts' option parsing, so a mismatch shows there.
- `scripts/openrouter.py` holds what every request to OpenRouter shares,
  whichever model it goes to: the key, sending a request, reading OpenRouter's
  errors. Anything about one model belongs in its own script; neither request
  script imports the other.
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
